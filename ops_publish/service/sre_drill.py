"""Stage 27 —— 部署与恢复真机演练的「演练计划 + 证据记录」服务。

权威验收（docs/superpowers/plans/2026-12-04-sre-30-stages.md）：
    交付：在实际可用主机/容器/MySQL运行安装、升级、停启与恢复。
    验收：记录设备OS/版本/命令/时间/日志；恢复点与恢复耗时实测；
          缺目标环境明确外部阻塞。

本沙箱没有真实主机/容器/MySQL。本模块**不**执行真机操作，也不伪造真机结果：
它把计划、执行结果、前后快照与校验结果作为证据数据落库；在缺少显式且完整的
environment 信息时，plan 返回 status="external_blocker" 并列出 blockers；
report 的 environment_status 缺省为 "external_blocker"，limitations 明确声明
真机/容器/MySQL 未在本环境执行。本地 SQLite 夹具仅用于逻辑演练
（mode="local-substitute"），不得当作真机演练结果。
"""

import hashlib
import json
import threading
from datetime import datetime, timezone

__all__ = ["DrillError", "DrillService"]

STEPS = ("install", "upgrade", "stop_start", "recovery")
ENV_FIELDS = ("os", "version", "host", "mysql_version")
EVIDENCE_FIELDS = ("started_at", "finished_at", "log_ref", "recovery_point",
                   "recovery_duration_seconds", "result")

# 固定口径声明：本环境无法进行真机/容器/MySQL 演练。
LIMITATIONS = [
    "本环境未提供真实主机/容器/MySQL，未执行真机安装/升级/停启/恢复操作",
    "record/snapshot/verify 的证据若来自本地 SQLite 夹具，仅为 local-substitute 逻辑演练，不代表真机演练通过",
    "恢复点与恢复耗时必须来自真实目标环境的实测证据；本模块只记录并校验，不生成实测值",
]

KINDS = {
    "plan": "pilot_drill_plan",
    "result": "pilot_drill_result",
    "snapshot": "pilot_drill_snapshot",
    "verify": "pilot_drill_verify",
}


def _digest(obj):
    """与 sre_lifecycle/sre_delivery 一致：稳定、保真的 SHA-256。"""
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _number(value, field, low=None, high=None):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise DrillError("invalid_number", "%s 必须是数字" % field)
    if v != v or v in (float("inf"), float("-inf")):
        raise DrillError("invalid_number", "%s 必须是有限数字" % field)
    if low is not None and v < low:
        raise DrillError("invalid_number", "%s 不得小于 %s" % (field, low))
    if high is not None and v > high:
        raise DrillError("invalid_number", "%s 不得大于 %s" % (field, high))
    return v


def _parse_time(value, field):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _number(value, field)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            raise DrillError("invalid_time", "%s 时间格式无效" % field)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    raise DrillError("invalid_time", "%s 时间格式无效" % field)


class DrillError(ValueError):
    """演练服务的可预期错误；code/status 供上层转换为 HTTP 状态。"""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}


class DrillService:
    """真机演练计划与证据记录；所有操作均带细粒度权限与租户隔离。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ 权限
    def _require(self, user, perm):
        iam = getattr(self.platform, "iam", None)
        if iam is None or not iam.check(user, perm):
            raise DrillError("permission_denied", "无权限：%s" % perm, status=403)

    def _write(self, user):
        self._require(user, "sre_source:configure")

    def _read(self, user):
        iam = getattr(self.platform, "iam", None)
        if iam is None or not (iam.check(user, "sre_health:read") or
                               iam.check(user, "sre:*")):
            raise DrillError("permission_denied", "无权限：sre_health:read", status=403)

    # ------------------------------------------------------------ 环境口径
    @staticmethod
    def _env_issues(env):
        """返回缺失/非法的 environment 字段列表。"""
        if not isinstance(env, dict):
            return list(ENV_FIELDS)
        missing = []
        for field in ENV_FIELDS:
            value = env.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                missing.append(field)
        return missing

    def _environment_status(self, tenant):
        """仅当存在带完整环境信息且有实测恢复证据的结果，才认为环境已覆盖。"""
        for row in self.pilot.rows(tenant, KINDS["result"]):
            data = row.get("data") or {}
            if data.get("real_environment") is True and not self._env_issues(data.get("environment")):
                return "real_environment"
        return "external_blocker"

    # ---------------------------------------------------------------- plan
    def plan(self, tenant, payload, now):
        self._write(payload.get("user"))
        p = payload or {}
        external = p.get("plan_id")
        if not external:
            raise DrillError("invalid_plan", "plan_id 不能为空")
        env = p.get("environment")
        blockers = self._env_issues(env)
        steps_in = p.get("steps")
        if not isinstance(steps_in, (list, tuple)):
            steps_in = []
        steps = []
        for step in steps_in:
            if not isinstance(step, dict):
                continue
            name = str(step.get("step") or step.get("name") or "").strip()
            if name not in STEPS:
                raise DrillError("invalid_plan", "未知演练步骤：%s" % name)
            steps.append({
                "step": name,
                "command": str(step.get("command") or ""),
                "expected_checks": list(step.get("expected_checks") or []),
                "timeout_seconds": _number(step.get("timeout_seconds", 0), "timeout_seconds", low=0),
            })
        seen = {s["step"] for s in steps}
        if seen and set(STEPS) - seen:
            raise DrillError("invalid_plan", "步骤必须覆盖 install/upgrade/stop_start/recovery")
        status = "external_blocker" if blockers else "ok"
        data = {
            "plan_id": str(external),
            "environment": env if isinstance(env, dict) else {},
            "steps": steps,
            "status": status,
            "blockers": blockers,
            "limitations": list(LIMITATIONS),
            "mode": "plan-only" if blockers else "planned",
            "created": now,
            "updated": now,
        }
        data["fingerprint"] = _digest({"tenant": tenant, "kind": "plan", "external": external, "data": data})
        with self.lock:
            result = self.pilot.put(tenant, KINDS["plan"], external, data, p.get("user"))
        return {"status": status, "blockers": blockers, "plan": result, "plan_id": external}

    def get_plan(self, tenant, payload, now):
        self._read(payload.get("user"))
        external = payload.get("plan_id")
        if not external:
            raise DrillError("invalid_plan", "plan_id 不能为空")
        row = self.pilot.get(tenant, KINDS["plan"], external)
        if row is None:
            raise DrillError("not_found", "演练计划不存在", status=404)
        return {"status": row.get("status", "unknown"), "plan": row}

    # -------------------------------------------------------------- record
    def record(self, tenant, payload, now):
        self._write(payload.get("user"))
        p = payload or {}
        external = p.get("record_id") or p.get("request_id")
        if not external:
            raise DrillError("invalid_record", "record_id/request_id 不能为空")
        if p.get("tenant") not in (None, tenant):
            raise DrillError("tenant_mismatch", "载荷租户与会话租户不一致", status=403)
        env = p.get("environment")
        blockers = self._env_issues(env)
        missing = [f for f in EVIDENCE_FIELDS if p.get(f) in (None, "")]
        if missing:
            raise DrillError("invalid_record", "缺少证据字段：%s" % ",".join(missing), details={"missing": missing})
        started = _parse_time(p["started_at"], "started_at")
        finished = _parse_time(p["finished_at"], "finished_at")
        if finished < started:
            raise DrillError("invalid_record", "finished_at 不得早于 started_at")
        duration = _number(p["recovery_duration_seconds"], "recovery_duration_seconds", low=0)
        derived = finished - started
        real = p.get("real_environment") is True
        status = "ok" if (real and not blockers and p.get("result") == "success") else "unknown"
        data = {
            "record_id": str(external),
            "request_id": p.get("request_id"),
            "plan_id": p.get("plan_id"),
            "environment": env if isinstance(env, dict) else {},
            "real_environment": real,
            "status": status,
            "started_at": p["started_at"],
            "finished_at": p["finished_at"],
            "log_ref": p["log_ref"],
            "recovery_point": p["recovery_point"],
            "recovery_duration_seconds": duration,
            "derived_duration_seconds": derived,
            "measured_recovery_duration_seconds": duration if real else None,
            "result": p["result"],
            "mode": "real-machine" if real else "local-substitute",
            "limitations": list(LIMITATIONS),
            "created": now,
            "updated": now,
        }
        # request_id 幂等：同租户、同 request_id、同指纹直接返回既有记录，不重复落库。
        request_id = p.get("request_id")
        # 幂等指纹只覆盖与演练事实有关的字段，不含 created/updated 等时间戳，
        # 这样同一 request_id 的重放（即使 now 不同）也能命中。
        idem_core = {
            "tenant": tenant, "plan_id": data["plan_id"], "environment": data["environment"],
            "real_environment": real, "started_at": data["started_at"], "finished_at": data["finished_at"],
            "log_ref": data["log_ref"], "recovery_point": data["recovery_point"],
            "recovery_duration_seconds": duration, "result": data["result"],
        }
        idem_hash = _digest(idem_core)
        if request_id:
            # 幂等键固定为 request_id，重放直接读回，不产生新记录。
            existing = self.pilot.get(tenant, KINDS["result"], external)
            if existing is not None:
                if existing.get("request_hash") == idem_hash:
                    return {"status": existing.get("status", "unknown"), "record": existing, "idempotent": True}
                raise DrillError("conflict", "request_id 已用于不同内容", status=409)
        data["request_hash"] = idem_hash
        data["fingerprint"] = _digest({"tenant": tenant, "kind": "result", "external": external, "data": data})
        with self.lock:
            result = self.pilot.put(tenant, KINDS["result"], external, data, p.get("user"))
        return {"status": status, "record": result, "idempotent": False}

    # ------------------------------------------------------------ snapshot
    def snapshot(self, tenant, payload, now):
        self._write(payload.get("user"))
        p = payload or {}
        external = p.get("snapshot_id")
        if not external:
            raise DrillError("invalid_snapshot", "snapshot_id 不能为空")
        if p.get("tenant") not in (None, tenant):
            raise DrillError("tenant_mismatch", "载荷租户与会话租户不一致", status=403)
        entries_in = p.get("entries")
        if not isinstance(entries_in, (list, tuple)):
            entries_in = []
        entries = []
        for item in entries_in:
            if not isinstance(item, dict):
                raise DrillError("invalid_snapshot", "snapshot 条目必须是对象")
            kind = str(item.get("entity_kind") or "").strip()
            eid = str(item.get("entity_id") or "").strip()
            if not kind or not eid:
                raise DrillError("invalid_snapshot", "entity_kind/entity_id 不能为空")
            fingerprint = item.get("fingerprint")
            if fingerprint in (None, ""):
                row = self.pilot.get(tenant, kind, eid)
                fingerprint = (row or {}).get("fingerprint") or _digest(row or {})
            entries.append({"entity_kind": kind, "entity_id": eid, "fingerprint": str(fingerprint)})
        # 允许以 kind/id 清单从 pilot.rows 采集影子快照（不访问真实主机）。
        for item in p.get("from_pilot") or []:
            if isinstance(item, dict) and item.get("kind") and item.get("id"):
                row = self.pilot.get(tenant, str(item["kind"]), str(item["id"]))
                entries.append({"entity_kind": str(item["kind"]), "entity_id": str(item["id"]),
                                "fingerprint": _digest(row or {})})
        entries = sorted(entries, key=lambda e: (e["entity_kind"], e["entity_id"], e["fingerprint"]))
        side = str(p.get("side") or "before")
        if side not in ("before", "after"):
            raise DrillError("invalid_snapshot", "side 必须是 before 或 after")
        digest = _digest(entries)
        data = {
            "snapshot_id": str(external),
            "side": side,
            "entries": entries,
            "entry_count": len(entries),
            "fingerprint": digest,
            "mode": "local-substitute",
            "limitations": list(LIMITATIONS),
            "created": now,
            "updated": now,
        }
        with self.lock:
            result = self.pilot.put(tenant, KINDS["snapshot"], external, data, p.get("user"))
        return {"status": "ok", "snapshot": result, "fingerprint": digest, "entry_count": len(entries)}

    # -------------------------------------------------------------- verify
    def verify(self, tenant, payload, now):
        self._write(payload.get("user"))
        p = payload or {}
        verify_id = p.get("verify_id") or p.get("request_id")
        before_id, after_id = p.get("before_snapshot_id"), p.get("after_snapshot_id")
        if not all([verify_id, before_id, after_id]):
            raise DrillError("invalid_verify", "verify_id/before_snapshot_id/after_snapshot_id 不能为空")
        if p.get("tenant") not in (None, tenant):
            raise DrillError("tenant_mismatch", "载荷租户与会话租户不一致", status=403)
        before = self.pilot.get(tenant, KINDS["snapshot"], before_id)
        after = self.pilot.get(tenant, KINDS["snapshot"], after_id)
        if before is None or after is None:
            raise DrillError("not_found", "快照不存在", status=404)
        b = {(e["entity_kind"], e["entity_id"]): e["fingerprint"] for e in (before.get("entries") or [])}
        a = {(e["entity_kind"], e["entity_id"]): e["fingerprint"] for e in (after.get("entries") or [])}
        diff = []
        for key in sorted(set(b) | set(a)):
            if b.get(key) != a.get(key):
                diff.append({"entity_kind": key[0], "entity_id": key[1],
                             "before": b.get(key), "after": a.get(key)})
        identical = not diff
        data = {
            "verify_id": str(verify_id),
            "before_snapshot_id": before_id,
            "after_snapshot_id": after_id,
            "identical": identical,
            "diff": diff,
            "status": "ok",
            "mode": "local-substitute",
            "limitations": list(LIMITATIONS),
            "created": now,
            "updated": now,
        }
        data["fingerprint"] = _digest({"tenant": tenant, "kind": "verify", "external": verify_id, "data": data})
        with self.lock:
            result = self.pilot.put(tenant, KINDS["verify"], verify_id, data, p.get("user"))
        return {"status": "ok", "identical": identical, "diff": diff, "verify": result}

    # -------------------------------------------------------------- report
    def report(self, tenant, payload, now):
        self._read(payload.get("user"))
        p = payload or {}
        plans = self.pilot.rows(tenant, KINDS["plan"])
        results = self.pilot.rows(tenant, KINDS["result"])
        snapshots = self.pilot.rows(tenant, KINDS["snapshot"])
        verifies = self.pilot.rows(tenant, KINDS["verify"])
        environment_status = self._environment_status(tenant)
        # 环境缺失时即便有 local-substitute 证据，也不得写成真机通过。
        return {
            "status": "ok",
            "tenant": tenant,
            "environment_status": environment_status,
            "real_machine_drill_executed": environment_status == "real_environment",
            "limitations": list(LIMITATIONS),
            "counts": {"plans": len(plans), "results": len(results),
                       "snapshots": len(snapshots), "verifies": len(verifies)},
            "plans": plans,
            "results": results,
            "snapshots": snapshots,
            "verifies": verifies,
            "generated_at": now,
        }

    # -------------------------------------------------------------- handle
    def handle(self, method, action, tenant, user, payload, now=None):
        if now is None:
            now = self.clock()
        p = dict(payload or {})
        p["user"] = user
        if action == "drill_plan" and method == "POST":
            return self.plan(tenant, p, now)
        if action == "drill_plan_get" and method == "GET":
            return self.get_plan(tenant, p, now)
        if action == "drill_record" and method == "POST":
            return self.record(tenant, p, now)
        if action == "drill_snapshot" and method == "POST":
            return self.snapshot(tenant, p, now)
        if action == "drill_verify" and method == "POST":
            return self.verify(tenant, p, now)
        if action == "drill_report" and method in ("GET", "POST"):
            return self.report(tenant, p, now)
        raise DrillError("unknown_action", "未知的演练动作：%s" % action, status=404)
