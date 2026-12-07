"""Stage 29 故障注入与发布回滚 —— 本地替身（记录 + 确定性模拟）。

本模块**不是**真实故障注入器：不执行断网、超时、重启、数据库中断、
生产发布或任何外部 I/O。它只在本地 SQLite fixture 上记录实验、对调用方
提供的操作列表做确定性模拟、比对快照证据，并记录版本回滚。

生产环境只有在显式配置 OPS_SRE_FAULT_TARGETS（逗号分隔）且请求目标命中
时才允许进入"记录"流程；未配置目标一律返回 status="external_blocker"，
绝不伪造成功。所有输出均带 environment="local-substitute" 与 limitations。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading

UNKNOWN = "unknown"
LOCAL = "local-substitute"
PRODUCTION = "production"
SANDBOX = "sandbox"
TARGET_ENV = "OPS_SRE_FAULT_TARGETS"

FAULT_TYPES = (
    "network_loss", "timeout", "restart", "duplicate_event", "db_interruption",
)

K_EXPERIMENT = "fault_experiment"   # entity kind = pilot_fault_experiment
K_SIMULATION = "fault_simulation"   # entity kind = pilot_fault_simulation
K_ROLLBACK = "fault_rollback"       # entity kind = pilot_fault_rollback

WRITE_ACTIONS = ("fault_inject", "fault_simulate", "fault_compare", "fault_rollback")
READ_ACTIONS = ("fault_report",)
ACTIONS = WRITE_ACTIONS + READ_ACTIONS

LIMITATIONS = [
    "未执行真实网络断网/超时/重启/数据库中断：仅本地确定性模拟，无外部 I/O",
    "未在生产环境执行真实注入或回滚：production 仅在显式配置目标后记录，仍为本地替身",
    "before/after 快照与回滚后健康/完整性证据由调用方提供，模块只比对与标注，不验证其真实性",
    "unknown 表示缺少证据，不等于通过或失败",
]

_IDENT = re.compile(r"[A-Za-z0-9_.:/@-]{1,120}\Z")


class FaultError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise FaultError("invalid_" + field, "%s 必须为 1–120 位合法标识" % field)
    return value


def _integer(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise FaultError("invalid_" + field, "%s 必须为整数" % field)
    return int(value)


def _fingerprint(action, tenant, payload):
    body = {k: v for k, v in payload.items()
            if k not in ("expected_version", "request_id")}
    raw = json.dumps({"action": action, "tenant": tenant, "body": body},
                     sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _history(row, action, now, actor, details):
    history = list(row.get("history") or [])
    history.append({"action": action, "ts": now, "actor": actor, "details": details})
    return history


class FaultService:
    """故障注入实验记录器与本地模拟器；所有写操作带 request_id 幂等。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = threading.RLock()

    # ---------- 内部：租户隔离 / 幂等 / CAS / 写入 ----------
    def _get(self, tenant, kind, external):
        row = self.pilot.get(tenant, kind, external)
        if row and row.get("tenant") != tenant:
            return None
        return row

    def _replay(self, row, payload, action, tenant):
        request_id = payload.get("request_id")
        if not row or not request_id or row.get("request_id") != request_id:
            return None
        if row.get("request_fingerprint") != _fingerprint(action, tenant, payload):
            raise FaultError("idempotency_conflict", "相同 request_id 的请求内容不同", 409)
        return row

    def _audit(self, user, action, tenant, target):
        iam = self.platform.iam
        if iam:
            iam.audit(user, action, "", tenant=tenant,
                      module="sre_faults", target=target)

    def _write(self, tenant, kind, external, data, user, action, request_id,
               expected_version=None, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            previous = self._get(tenant, kind, external)
            if (expected_version is not None and previous and
                    int(expected_version) != int(previous.get("version", 1))):
                raise FaultError("version_conflict", "记录已更新，请刷新后重试", 409,
                                 {"current_version": previous.get("version", 1)})
            body = {"request_id": request_id, **data}
            replay = self._replay(previous, body, action, tenant)
            if replay is not None:
                return replay
            version = int(previous.get("version") or 0) + 1 if previous else 1
            record = dict(previous or {})
            record.update(data)
            record.update({
                "version": version,
                "actor": user,
                "ts": now,
                "request_id": request_id,
                "request_fingerprint": _fingerprint(action, tenant, body),
                "history": _history(previous or {}, action, now, user,
                                    {"version": version}),
            })
            with self.platform.repo.transaction():
                self.pilot.put(tenant, kind, external, record, user)
                self._audit(user, action, tenant, external)
            return self._get(tenant, kind, external) or record

    # ---------- 生产目标门禁 ----------
    def _configured_targets(self):
        raw = os.environ.get(TARGET_ENV, "") or ""
        return {part.strip() for part in raw.split(",") if part.strip()}

    def _production_blocker(self, payload):
        if payload.get("target_environment") != PRODUCTION:
            return None
        targets = self._configured_targets()
        requested = str(payload.get("target") or PRODUCTION).strip()
        if not targets or requested not in targets:
            reason = "no_target_configured" if not targets else "target_not_configured"
            return {
                "status": "external_blocker",
                "reason": reason,
                "message": "生产环境未配置显式目标，拒绝伪造故障注入/回滚",
                "required_env": TARGET_ENV,
                "requested_target": requested,
                "environment": PRODUCTION,
                "executed": False,
                "limitations": LIMITATIONS,
            }
        return None

    # ---------- 业务动作 ----------
    def inject(self, tenant, payload, now=None, user="tester"):
        """记录一次故障注入实验；不执行任何真实故障。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        scenario_id = _ident(payload.get("scenario_id"), "scenario_id")
        fault_type = payload.get("fault_type")
        if fault_type not in FAULT_TYPES:
            raise FaultError("invalid_fault_type",
                             "fault_type 必须是 %s 之一" % ", ".join(FAULT_TYPES))
        before = payload.get("before_snapshot")
        if not isinstance(before, dict) or not before:
            raise FaultError("before_snapshot_required",
                             "before_snapshot 必须为非空 dict（entity_kind→count/fingerprint）")
        target_environment = payload.get("target_environment")
        if not isinstance(target_environment, str) or not target_environment.strip():
            raise FaultError("target_environment_required", "必须提供 target_environment")
        request_id = str(payload.get("request_id") or scenario_id)

        blocker = self._production_blocker(payload)
        data = {
            "scenario_id": scenario_id,
            "fault_type": fault_type,
            "before_snapshot": before,
            "target_environment": target_environment,
            "requested_target": str(payload.get("target") or ""),
        }
        if blocker:
            data.update(blocker)
        else:
            data.update({
                "status": "recorded",
                "environment": LOCAL,
                "executed": False,
                "real_injection": False,
                "note": "仅记录实验；模拟请用 fault_simulate，未执行真实 I/O",
                "configured_targets": sorted(self._configured_targets()),
                "limitations": LIMITATIONS,
            })
        return self._write(tenant, K_EXPERIMENT, scenario_id, data, user,
                           "fault_inject", request_id, now=now)

    def simulate(self, tenant, payload, now=None, user="tester"):
        """对调用方给出的操作列表做确定性本地模拟，无 sleep / 网络 / DB 中断。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        fault_type = payload.get("fault_type", "duplicate_event")
        if fault_type not in FAULT_TYPES:
            raise FaultError("invalid_fault_type", "未知 fault_type")
        operations = payload.get("operations")
        if not isinstance(operations, list) or not operations:
            raise FaultError("operations_required", "operations 必须为非空列表")
        fault_at = _integer(payload.get("fault_at", payload.get("fault_step", 0)), "fault_at")
        if fault_at < 0 or fault_at >= len(operations):
            raise FaultError("invalid_fault_at", "fault_at 超出 operations 范围")
        scenario_id = _ident(payload.get("scenario_id", "sim-local"), "scenario_id")
        request_id = str(payload.get("request_id") or scenario_id)

        outcomes = []
        duplicated = []
        for index, operation in enumerate(operations):
            op = operation if isinstance(operation, dict) else {"id": str(operation)}
            op_id = str(op.get("id", index))
            duration = op.get("duration_ms", op.get("duration", 0))
            base = {
                "step": index,
                "id": op_id,
                "duration_ms": duration,
                "injected": index == fault_at,
            }
            if index != fault_at:
                outcomes.append(dict(base, status="succeeded"))
                continue
            if fault_type == "duplicate_event":
                outcomes.append(dict(base, status="succeeded"))
                duplicate = dict(base, status="duplicated", step=index + 0.5,
                                 duplicate_of=op_id, reason="duplicate_event")
                outcomes.append(duplicate)
                duplicated.append(op_id)
            else:
                outcomes.append(dict(base, status="failed", reason=fault_type))
        # 保持输入顺序，不使用随机数，因此同一输入必然得到同一结果。
        data = {
            "scenario_id": scenario_id,
            "fault_type": fault_type,
            "fault_at": fault_at,
            "target_environment": payload.get("target_environment", SANDBOX),
            "outcomes": outcomes,
            "duplicated_steps": duplicated,
            "status": "simulated",
            "environment": LOCAL,
            "deterministic": True,
            "real_io": False,
            "limitations": LIMITATIONS,
        }
        return self._write(tenant, K_SIMULATION, scenario_id, data, user,
                           "fault_simulate", request_id, now=now)

    def compare(self, tenant, payload, now=None, user="tester"):
        """仅依据调用方证据比对；缺证据时各项为 unknown，绝不臆造通过。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        before = payload.get("before_snapshot")
        after = payload.get("after_snapshot")
        evidence = payload.get("evidence")
        result = {
            "status": UNKNOWN,
            "comparable": False,
            "comparable_status": UNKNOWN,
            "diff": None,
            "no_leak": UNKNOWN,
            "no_double_execution": UNKNOWN,
            "duplicate_event_ids": [],
            "environment": LOCAL,
            "limitations": LIMITATIONS,
            "ts": now,
        }
        if isinstance(before, dict) and before and isinstance(after, dict) and after:
            result["status"] = "ok"
            result["comparable"] = True
            result["comparable_status"] = "ok"
            diff = {}
            for kind in sorted(set(before) | set(after)):
                b, a = before.get(kind), after.get(kind)
                b_count = b.get("count") if isinstance(b, dict) else UNKNOWN
                a_count = a.get("count") if isinstance(a, dict) else UNKNOWN
                b_fp = b.get("fingerprint") if isinstance(b, dict) else UNKNOWN
                a_fp = a.get("fingerprint") if isinstance(a, dict) else UNKNOWN
                delta = (a_count - b_count) if (isinstance(b_count, (int, float))
                         and isinstance(a_count, (int, float))) else UNKNOWN
                diff[kind] = {
                    "before": b, "after": a,
                    "count_delta": delta,
                    "fingerprint_changed": (b_fp != a_fp) if (b_fp != UNKNOWN
                                            and a_fp != UNKNOWN) else UNKNOWN,
                }
            result["diff"] = diff

        if isinstance(evidence, dict):
            signals = evidence.get("leak_signals")
            if isinstance(signals, (list, tuple)):
                result["no_leak"] = len(signals) == 0
            elif isinstance(evidence.get("no_leak"), bool):
                result["no_leak"] = evidence["no_leak"]

            ids = evidence.get("event_ids")
            duplicates = []
            if isinstance(ids, (list, tuple)):
                seen = set()
                for event_id in ids:
                    key = str(event_id)
                    if key in seen and event_id not in duplicates:
                        duplicates.append(event_id)
                    seen.add(key)
                result["duplicate_event_ids"] = duplicates
                result["no_double_execution"] = not duplicates
            elif isinstance(evidence.get("duplicate_event_ids"), (list, tuple)):
                duplicates = list(evidence["duplicate_event_ids"])
                result["duplicate_event_ids"] = duplicates
                result["no_double_execution"] = not duplicates
            elif isinstance(evidence.get("no_double_execution"), bool):
                result["no_double_execution"] = evidence["no_double_execution"]
        return result

    def rollback(self, tenant, payload, now=None, user="tester"):
        """记录版本回滚：对 artifact 实体做 CAS，并保存调用方提供的回滚后证据。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        target_version = _integer(payload.get("target_version"), "target_version")
        from_version = _integer(payload.get("from_version"), "from_version")
        reason = payload.get("reason")
        evidence_ref = payload.get("evidence_ref")
        if not isinstance(reason, str) or not reason.strip():
            raise FaultError("reason_required", "回滚必须提供 reason")
        if not isinstance(evidence_ref, str) or not evidence_ref.strip():
            raise FaultError("evidence_ref_required", "回滚必须提供 evidence_ref")
        artifact_id = _ident(payload.get("artifact_id") or payload.get("artifact"),
                             "artifact_id")
        request_id = str(payload.get("request_id") or artifact_id)

        blocker = self._production_blocker(payload)
        if blocker:
            data = {
                "artifact_id": artifact_id,
                "from_version": from_version,
                "target_version": target_version,
                "reason": reason,
                "evidence_ref": evidence_ref,
            }
            data.update(blocker)
            return self._write(tenant, K_ROLLBACK, artifact_id, data, user,
                               "fault_rollback", request_id, now=now)

        artifact = self.platform.entity(tenant, "artifact", artifact_id)
        if artifact is None:
            raise FaultError("artifact_not_found", "回滚目标 artifact 不存在", 404)
        current = artifact.get("version")
        if current != from_version:
            raise FaultError("version_conflict", "artifact 版本与 from_version 不一致", 409,
                             {"current_version": current, "from_version": from_version})
        expected = payload.get("expected_version")
        if expected is not None and _integer(expected, "expected_version") != current:
            raise FaultError("version_conflict", "expected_version 已过期", 409,
                             {"current_version": current})

        post = payload.get("post_check")
        if not isinstance(post, dict):
            post = {
                "health": payload.get("post_check_health", UNKNOWN),
                "integrity": payload.get("post_check_integrity", UNKNOWN),
            }
        data = {
            "artifact_id": artifact_id,
            "from_version": from_version,
            "target_version": target_version,
            "reason": reason,
            "evidence_ref": evidence_ref,
            "expected_version": expected,
            "status": "rolled_back",
            "environment": LOCAL,
            "executed": False,
            "real_production_rollback": False,
            "post_check": {
                "health": post.get("health", UNKNOWN),
                "integrity": post.get("integrity", UNKNOWN),
                "source": "payload_provided",
                "verified_by_module": False,
                "label": "调用方提供的回滚后健康/完整性证据；模块未独立验证",
            },
            "limitations": LIMITATIONS,
        }
        with self.lock:
            previous = self._get(tenant, K_ROLLBACK, artifact_id)
            body = {"request_id": request_id, **data}
            replay = self._replay(previous, body, "fault_rollback", tenant)
            if replay is not None:
                return replay
            version = int(previous.get("version") or 0) + 1 if previous else 1
            record = dict(previous or {})
            record.update(data)
            record.update({
                "version": version,
                "actor": user,
                "ts": now,
                "request_id": request_id,
                "request_fingerprint": _fingerprint("fault_rollback", tenant, body),
                "history": _history(previous or {}, "fault_rollback", now, user,
                                    {"version": version}),
            })
            updated = dict(artifact)
            updated["version"] = target_version
            updated["rollback_reason"] = reason
            updated["rollback_evidence_ref"] = evidence_ref
            with self.platform.repo.transaction():
                self.platform.save_entity(tenant, "artifact", updated, user)
                self.pilot.put(tenant, K_ROLLBACK, artifact_id, record, user)
                self._audit(user, "fault_rollback", tenant, artifact_id)
            return self._get(tenant, K_ROLLBACK, artifact_id) or record

    def report(self, tenant, payload, now=None, user="tester"):
        """聚合本地实验/模拟/回滚记录，并列出真实环境的限制。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        try:
            limit = max(1, min(500, int(payload.get("limit") or 50)))
        except (TypeError, ValueError):
            limit = 50
        experiments = self.pilot.rows(tenant, K_EXPERIMENT)
        simulations = self.pilot.rows(tenant, K_SIMULATION)
        rollbacks = self.pilot.rows(tenant, K_ROLLBACK)
        return {
            "status": "ok",
            "environment": LOCAL,
            "tenant": tenant,
            "counts": {
                "experiments": len(experiments),
                "simulations": len(simulations),
                "rollbacks": len(rollbacks),
            },
            "experiments": experiments[:limit],
            "simulations": simulations[:limit],
            "rollbacks": rollbacks[:limit],
            "limitations": LIMITATIONS,
            "ts": now,
        }

    # ---------- 分发 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise FaultError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise FaultError("unknown_action", "未知故障动作", 404)
        iam = self.platform.iam
        if action in WRITE_ACTIONS:
            if iam and not iam.check(user, "sre_source:configure"):
                raise FaultError("permission_denied", "无故障实验写入权限", 403)
        else:
            # sre_health:read 是细粒度读权限；sre:* 是只读访客实际持有的宽泛
            # SRE 通配（IAM 前缀规则下 sre:* 不匹配 sre_health:read），故显式放行。
            if iam and not (iam.check(user, "sre_health:read") or
                            iam.check(user, "sre:*")):
                raise FaultError("permission_denied", "无故障实验读取权限", 403)
        when = self.clock() if now is None else now
        if action == "fault_inject":
            return self.inject(tenant, payload, when, user=user)
        if action == "fault_simulate":
            return self.simulate(tenant, payload, when, user=user)
        if action == "fault_compare":
            return self.compare(tenant, payload, when, user=user)
        if action == "fault_rollback":
            return self.rollback(tenant, payload, when, user=user)
        if action == "fault_report":
            return self.report(tenant, payload, when, user=user)
        raise FaultError("unknown_action", "未知故障动作", 404)
