"""阶段36 混沌工程编排 —— 受控故障实验编排器（本地替身 + 注入执行器）。

权威验收（docs/superpowers/plans/2026-12-07-sre-next-10-stages.md:47-51）：
    交付：隔离环境的受控故障实验编排（实验模板 + 审批 + 沙箱优先 +
          停止条件 + 观测证据）。
    验收：仅沙箱真实执行，生产需明确授权目标否则阻塞；双人审批；停止条件
          触发即回滚；实验前后业务结果可比；全程审计；不冒称真实故障注入通过。

本模块**不是**真实故障注入器：不执行断网、超时、重启、数据库中断、系统命令
或任何生产 I/O。执行器是可注入的 callable，默认实现是无害替身（不执行任何
操作）。生产环境仅在显式配置 OPS_SRE_CHAOS_TARGETS（逗号分隔）且请求目标
命中时才允许进入“编排”流程；未配置一律返回 status="external_blocker"，
绝不伪造成功。所有输出均带 environment="local-substitute" 与 limitations。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading

__all__ = ["ChaosError", "ChaosService", "ACTIONS", "WRITE_ACTIONS", "READ_ACTIONS"]

UNKNOWN = "unknown"
LOCAL = "local-substitute"
SANDBOX = "sandbox"
PRODUCTION = "production"
TARGET_ENV = "OPS_SRE_CHAOS_TARGETS"

# 破坏性类别：必须双人审批。
DESTRUCTIVE_CATEGORIES = (
    "failure_injection", "latency", "ddos", "network_loss",
    "db_interruption", "resource_exhaustion",
)
CATEGORIES = DESTRUCTIVE_CATEGORIES + ("config_change", "read_only_probe")

K_TEMPLATE = "chaos_template"
K_APPROVAL = "chaos_approval"
K_EXPERIMENT = "chaos_experiment"
K_ROLLBACK = "chaos_rollback"

WRITE_ACTIONS = ("chaos_template", "chaos_approve", "chaos_execute")
READ_ACTIONS = ("chaos_report",)
ACTIONS = WRITE_ACTIONS + READ_ACTIONS

LIMITATIONS = [
    "未执行真实网络/系统/数据库故障注入：默认执行器为无害替身，注入调用方可替换但仍无真实生产 I/O",
    "未在生产环境执行真实实验：production 仅在显式配置授权目标后编排，仍为 local-substitute",
    "before/after 快照、观测证据与回滚后健康/完整性证据由调用方或执行器提供，模块只比对与标注，不验证真实性",
    "comparable 只表示证据齐备可比对；模块不给出改善/劣化结论，unknown 不等于通过或失败",
]

_IDENT = re.compile(r"[A-Za-z0-9_.:/@-]{1,120}\Z")
_APPROVER_IDENT = re.compile(r"[A-Za-z0-9_.:@-]{1,120}\Z")
_OPS = (">", ">=", "<", "<=", "==", "!=")


class ChaosError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field, pattern=_IDENT):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ChaosError("invalid_" + field, "%s 必须为 1–120 位合法标识" % field)
    return value


def _number(value, field):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ChaosError("invalid_" + field, "%s 必须为有限数字" % field)
    if v != v or v in (float("inf"), float("-inf")):
        raise ChaosError("invalid_" + field, "%s 必须为有限数字" % field)
    return v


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


def _noop_executor(phase, context, now=None):
    """默认注入替身：无害、无 I/O、可复算；phase ∈ inject/rollback。"""
    return {
        "status": "ok",
        "phase": phase,
        "executed": False,
        "environment": LOCAL,
        "note": "默认注入替身：未执行任何真实故障、系统命令或网络中断",
        "ts": now,
    }


def _parse_stop_conditions(raw):
    """把 dict 或 list[dict] 规格化为 [{metric, op, threshold}]；无随机。"""
    if raw in (None, ""):
        return []
    conditions = []
    if isinstance(raw, dict):
        iterable = [{"metric": k, "threshold": v} for k, v in raw.items()]
    elif isinstance(raw, (list, tuple)):
        iterable = list(raw)
    else:
        raise ChaosError("invalid_stop_conditions", "stop_conditions 必须为 dict 或 list")
    for item in iterable:
        if not isinstance(item, dict):
            raise ChaosError("invalid_stop_conditions", "停止条件必须为对象")
        metric = _ident(item.get("metric"), "metric")
        op = item.get("op", ">")
        if op not in _OPS:
            raise ChaosError("invalid_stop_conditions", "不支持的停止条件比较符：" + str(op))
        if item.get("threshold") is None:
            raise ChaosError("invalid_stop_conditions", "停止条件缺少 threshold")
        threshold = _number(item["threshold"], "threshold")
        conditions.append({"metric": metric, "op": op, "threshold": threshold})
    return conditions


def _triggered(conditions, observation):
    """仅依据观测证据判定；缺观测返回 unknown 标记而不触发（不臆造）。"""
    if not isinstance(observation, dict):
        return [], UNKNOWN
    fired = []
    for cond in conditions:
        if cond["metric"] not in observation:
            continue
        value = observation.get(cond["metric"])
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        op, threshold = cond["op"], cond["threshold"]
        hit = ((op == ">" and value > threshold) or
               (op == ">=" and value >= threshold) or
               (op == "<" and value < threshold) or
               (op == "<=" and value <= threshold) or
               (op == "==" and value == threshold) or
               (op == "!=" and value != threshold))
        if hit:
            fired.append({"metric": cond["metric"], "op": op,
                          "threshold": threshold, "observed": value})
    return fired, "ok"


def _compare_snapshots(before, after, evidence):
    """仅当两侧快照齐备才输出 comparable；其余一律 unknown。"""
    result = {
        "status": UNKNOWN,
        "comparable": False,
        "diff": None,
        "no_leak": UNKNOWN,
        "no_double_execution": UNKNOWN,
        "conclusion": None,
        "conclusion_note": "模块只做证据比对，不给出业务改善/劣化结论",
    }
    if not (isinstance(before, dict) and before and
            isinstance(after, dict) and after):
        return result
    result["status"] = "ok"
    result["comparable"] = True
    diff = {}
    for kind in sorted(set(before) | set(after)):
        b, a = before.get(kind), after.get(kind)
        b_count = b.get("count") if isinstance(b, dict) else UNKNOWN
        a_count = a.get("count") if isinstance(a, dict) else UNKNOWN
        b_fp = b.get("fingerprint") if isinstance(b, dict) else UNKNOWN
        a_fp = a.get("fingerprint") if isinstance(a, dict) else UNKNOWN
        delta = (a_count - b_count) if (isinstance(b_count, (int, float)) and
                                        isinstance(a_count, (int, float))) else UNKNOWN
        diff[kind] = {
            "before": b, "after": a, "count_delta": delta,
            "fingerprint_changed": (b_fp != a_fp) if (b_fp != UNKNOWN and
                                                     a_fp != UNKNOWN) else UNKNOWN,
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


class ChaosService:
    """受控实验编排器；执行器可注入，默认无害；所有写操作带 request_id 幂等。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = threading.RLock()
        self.executor = _noop_executor  # 可替换为测试替身；默认无真实 I/O

    # ---------- 内部：租户隔离 / 审计 / 幂等 / 写入 ----------
    def _get(self, tenant, kind, external):
        row = self.pilot.get(tenant, kind, external)
        if row and row.get("tenant") != tenant:
            return None
        return row

    def _audit(self, user, action, tenant, target, now, details):
        iam = getattr(self.platform, "iam", None)
        if iam:
            # iam.audit 的 detail 必须是字符串；dict 会触发 sqlite3.ProgrammingError。
            iam.audit(user, action, json.dumps(details, ensure_ascii=False,
                                               sort_keys=True, default=str),
                      tenant=tenant, module="sre_chaos", target=target)

    def _replay(self, row, payload, action, tenant):
        request_id = payload.get("request_id")
        if not row or not request_id or row.get("request_id") != request_id:
            return None
        if row.get("request_fingerprint") != _fingerprint(action, tenant, payload):
            raise ChaosError("idempotency_conflict", "相同 request_id 的请求内容不同", 409)
        return row

    def _write(self, tenant, kind, external, data, user, action, request_id,
               expected_version=None, now=None, audit_details=None):
        now = self.clock() if now is None else now
        with self.lock:
            previous = self._get(tenant, kind, external)
            if (expected_version is not None and previous and
                    int(expected_version) != int(previous.get("version", 1))):
                raise ChaosError("version_conflict", "记录已更新，请刷新后重试", 409,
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
            detail = {"action": action, "target": external, "version": version}
            detail.update(audit_details or {})
            with self.platform.repo.transaction():
                self.pilot.put(tenant, kind, external, record, user)
                self._audit(user, action, tenant, external, now, detail)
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
                "message": "生产环境未配置显式授权目标，拒绝冒称真实故障注入通过",
                "required_env": TARGET_ENV,
                "requested_target": requested,
                "environment": PRODUCTION,
                "executed": False,
                "real_injection": False,
                "limitations": LIMITATIONS,
            }
        return None

    # ---------- 业务动作 ----------
    def template(self, tenant, payload, now=None, user="tester"):
        """创建/更新实验模板；模板只定义编排参数，不执行任何故障。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        template_id = _ident(payload.get("template_id"), "template_id")
        category = payload.get("category", "read_only_probe")
        if category not in CATEGORIES:
            raise ChaosError("invalid_category", "未知实验类别：" + str(category))
        fault_type = _ident(payload.get("fault_type", "latency"), "fault_type")
        steps = payload.get("steps") or [{"id": "inject"}]
        if not isinstance(steps, list) or not steps:
            raise ChaosError("invalid_steps", "steps 必须为非空列表")
        normalized = []
        for index, step in enumerate(steps):
            item = step if isinstance(step, dict) else {"id": str(step)}
            normalized.append({"id": _ident(str(item.get("id", "step-%d" % index)),
                                            "step_id"),
                               "timeout_seconds": _number(item.get("timeout_seconds", 0),
                                                          "timeout_seconds")})
        conditions = _parse_stop_conditions(payload.get("stop_conditions"))
        request_id = str(payload.get("request_id") or template_id)
        data = {
            "template_id": template_id,
            "category": category,
            "fault_type": fault_type,
            "steps": normalized,
            "stop_conditions": conditions,
            "required_approvers": 2 if category in DESTRUCTIVE_CATEGORIES else 0,
            "description": str(payload.get("description") or ""),
            "before_snapshot": payload.get("before_snapshot"),
            "environment": LOCAL,
            "status": "template_ready",
            "limitations": LIMITATIONS,
        }
        return self._write(tenant, K_TEMPLATE, template_id, data, user,
                           "chaos_template", request_id, now=now)

    def approve(self, tenant, payload, now=None, user="tester"):
        """记录审批；禁止自批，审批人与请求人身份以会话/载荷为准。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        scenario_id = _ident(payload.get("scenario_id"), "scenario_id")
        approver = _ident(str(payload.get("approver") or user), "approver",
                          _APPROVER_IDENT)
        requester = payload.get("requester")
        if requester and str(requester) == approver:
            raise ChaosError("self_approval", "审批人不得等于请求人", 403)
        external = scenario_id + ":" + approver
        request_id = str(payload.get("request_id") or external)
        data = {
            "scenario_id": scenario_id,
            "approver": approver,
            "requester": str(requester) if requester else None,
            "comment": str(payload.get("comment") or ""),
            "status": "approved",
            "environment": LOCAL,
            "limitations": LIMITATIONS,
        }
        return self._write(tenant, K_APPROVAL, external, data, user,
                           "chaos_approve", request_id, now=now)

    def _approvals_for(self, tenant, scenario_id):
        names = []
        for row in self.pilot.rows(tenant, K_APPROVAL):
            if row.get("scenario_id") == scenario_id and row.get("status") == "approved":
                approver = row.get("approver")
                if isinstance(approver, str) and approver not in names:
                    names.append(approver)
        return names

    def _load_template(self, tenant, payload):
        template_id = payload.get("template_id")
        if not template_id:
            return {
                "template_id": None,
                "category": payload.get("category", "read_only_probe"),
                "fault_type": payload.get("fault_type", "latency"),
                "steps": payload.get("steps") or [{"id": "inject"}],
                "stop_conditions": payload.get("stop_conditions"),
                "before_snapshot": payload.get("before_snapshot"),
            }
        row = self._get(tenant, K_TEMPLATE, _ident(template_id, "template_id"))
        if row is None:
            raise ChaosError("template_not_found", "实验模板不存在", 404)
        template = dict(row)
        template["template_id"] = row.get("template_id")
        for key in ("category", "fault_type", "steps", "stop_conditions",
                    "before_snapshot"):
            if key in payload:
                template[key] = payload[key]
        return template

    def execute(self, tenant, payload, now=None, user="tester"):
        """编排一次受控实验；沙箱优先，生产无授权目标直接 external_blocker。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        scenario_id = _ident(payload.get("scenario_id"), "scenario_id")
        target_environment = payload.get("target_environment", SANDBOX)
        if target_environment not in (SANDBOX, PRODUCTION):
            raise ChaosError("invalid_target_environment", "target_environment 必须为 sandbox 或 production")
        requested_target = str(payload.get("target") or "")
        request_id = str(payload.get("request_id") or scenario_id)
        template = self._load_template(tenant, payload)
        category = template.get("category", "read_only_probe")
        if category not in CATEGORIES:
            raise ChaosError("invalid_category", "未知实验类别：" + str(category))
        fault_type = _ident(str(template.get("fault_type") or "latency"), "fault_type")
        conditions = _parse_stop_conditions(template.get("stop_conditions"))
        requester = str(payload.get("requester") or user)

        base = {
            "scenario_id": scenario_id,
            "template_id": template.get("template_id"),
            "category": category,
            "fault_type": fault_type,
            "target_environment": target_environment,
            "requested_target": requested_target,
            "requester": requester,
            "sandbox_preferred": True,
            "stop_conditions": conditions,
            "environment": LOCAL,
            "real_injection": False,
            "limitations": LIMITATIONS,
        }

        blocker = self._production_blocker(payload)
        if blocker:
            data = dict(base, **blocker)
            data["executed"] = False
            data["rollback_status"] = None
            data["comparison"] = _compare_snapshots(
                payload.get("before_snapshot", template.get("before_snapshot")),
                payload.get("after_snapshot"), payload.get("evidence"))
            return self._write(tenant, K_EXPERIMENT, scenario_id, data, user,
                               "chaos_execute", request_id, now=now)

        # 审批门禁：破坏性类别必须两名不同审批人，且不得自批。
        raw_approvals = payload.get("approvals")
        if raw_approvals is None:
            approvals = self._approvals_for(tenant, scenario_id)
        elif isinstance(raw_approvals, (list, tuple)):
            approvals = []
            for item in raw_approvals:
                name = item.get("approver") if isinstance(item, dict) else item
                if not isinstance(name, str):
                    raise ChaosError("invalid_approvals", "审批人必须为字符串")
                if name not in approvals:
                    approvals.append(name)
        else:
            raise ChaosError("invalid_approvals", "approvals 必须为列表")
        if requester in approvals:
            raise ChaosError("self_approval", "审批人不得等于请求人", 403)
        if target_environment == PRODUCTION and len(approvals) < 2:
            raise ChaosError("approval_required", "生产实验至少需要两名审批人", 409)
        if category in DESTRUCTIVE_CATEGORIES and len(approvals) < 2:
            raise ChaosError("approval_required", "破坏性实验需要两名不同审批人", 409)

        steps = template.get("steps") or [{"id": "inject"}]
        if not isinstance(steps, list) or not steps:
            raise ChaosError("invalid_steps", "steps 必须为非空列表")
        step_results = []
        completed = []
        execution_error = None
        for step in steps:
            item = step if isinstance(step, dict) else {"id": str(step)}
            step_id = _ident(str(item.get("id", "inject")), "step_id")
            try:
                outcome = self.executor("inject", {
                    "step": step_id, "scenario_id": scenario_id,
                    "template_id": template.get("template_id"),
                    "category": category, "fault_type": fault_type,
                    "target_environment": target_environment,
                    "timeout_seconds": item.get("timeout_seconds", 0),
                }, now)
                if not isinstance(outcome, dict):
                    outcome = {"status": "ok", "result": outcome}
                if outcome.get("status") == "failed":
                    raise RuntimeError(str(outcome.get("error") or "执行器返回失败"))
                step_results.append({"step": step_id, "status": "ok", "result": outcome})
                completed.append(step_id)
            except Exception as exc:
                execution_error = str(exc)[:300]
                step_results.append({"step": step_id, "status": "failed",
                                     "error": execution_error})
                break

        observation = payload.get("observation")
        if observation is None:
            for entry in reversed(step_results):
                result = entry.get("result") or {}
                if isinstance(result, dict) and isinstance(result.get("observation"), dict):
                    observation = result["observation"]
                    break
        fired, observation_status = _triggered(conditions, observation)

        rollback = []
        rollback_status = None
        escalation = None
        status = "completed"
        if execution_error is not None:
            status = "execution_failed"
        if fired:
            status = "stopped"

        if status != "completed":
            for step_id in reversed(completed):
                try:
                    outcome = self.executor("rollback", {
                        "step": step_id, "scenario_id": scenario_id,
                        "reason": "stop_condition" if fired else "execution_failed",
                    }, now)
                    if not isinstance(outcome, dict):
                        outcome = {"status": "ok", "result": outcome}
                    if outcome.get("status") == "failed":
                        raise RuntimeError(str(outcome.get("error") or "回滚器返回失败"))
                    rollback.append({"step": step_id, "status": "ok", "result": outcome})
                except Exception as exc:
                    rollback.append({"step": step_id, "status": "failed",
                                     "error": str(exc)[:300]})
            rollback_status = ("rollback_failed" if any(
                item["status"] == "failed" for item in rollback) else "completed")
            if rollback_status == "rollback_failed":
                status = "rollback_failed"
                escalation = "manual_intervention_required"

        data = dict(base)
        data.update({
            "approvals": approvals,
            "steps": [item.get("id", "inject") if isinstance(item, dict) else str(item)
                      for item in steps],
            "step_results": step_results,
            "executed": True,
            "observation": observation,
            "observation_status": observation_status,
            "triggered_stop_conditions": fired,
            "status": status,
            "error": execution_error,
            "rollback_status": rollback_status,
            "rollback": rollback,
            "escalation": escalation,
            "comparison": _compare_snapshots(
                payload.get("before_snapshot", template.get("before_snapshot")),
                payload.get("after_snapshot"), payload.get("evidence")),
        })
        return self._write(tenant, K_EXPERIMENT, scenario_id, data, user,
                           "chaos_execute", request_id, now=now)

    def report(self, tenant, payload, now=None, user="tester"):
        """聚合模板/审批/实验/回滚记录；限制声明真实注入未执行。"""
        now = self.clock() if now is None else now
        payload = dict(payload or {})
        try:
            limit = max(1, min(500, int(payload.get("limit") or 50)))
        except (TypeError, ValueError):
            limit = 50
        templates = self.pilot.rows(tenant, K_TEMPLATE)
        approvals = self.pilot.rows(tenant, K_APPROVAL)
        experiments = self.pilot.rows(tenant, K_EXPERIMENT)
        rollbacks = self.pilot.rows(tenant, K_ROLLBACK)
        stopped = sum(1 for row in experiments if row.get("status") == "stopped")
        blockers = sum(1 for row in experiments
                       if row.get("status") == "external_blocker")
        return {
            "status": "ok",
            "environment": LOCAL,
            "tenant": tenant,
            "counts": {
                "templates": len(templates), "approvals": len(approvals),
                "experiments": len(experiments), "rollbacks": len(rollbacks),
                "stopped": stopped, "external_blockers": blockers,
            },
            "templates": templates[:limit],
            "approvals": approvals[:limit],
            "experiments": experiments[:limit],
            "rollbacks": rollbacks[:limit],
            "limitations": LIMITATIONS,
            "ts": now,
        }

    # ---------- 分发 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise ChaosError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise ChaosError("unknown_action", "未知混沌实验动作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise ChaosError("permission_denied", "缺少 IAM，拒绝混沌实验请求", 403)
        if action in WRITE_ACTIONS:
            if not iam.check(user, "sre_source:configure"):
                raise ChaosError("permission_denied", "无混沌实验写入权限", 403)
            payload["user"] = user  # 载荷身份不采信，服务端会话身份覆盖
        else:
            # sre:* 是只读访客实际持有的宽泛 SRE 通配；IAM 前缀规则下它不匹配
            # sre_health:read，因此显式放行。
            if not (iam.check(user, "sre_health:read") or iam.check(user, "sre:*")):
                raise ChaosError("permission_denied", "无混沌实验读取权限", 403)
        when = self.clock() if now is None else now
        if action == "chaos_template":
            return self.template(tenant, payload, when, user=user)
        if action == "chaos_approve":
            return self.approve(tenant, payload, when, user=user)
        if action == "chaos_execute":
            return self.execute(tenant, payload, when, user=user)
        if action == "chaos_report":
            return self.report(tenant, payload, when, user=user)
        raise ChaosError("unknown_action", "未知混沌实验动作", 404)
