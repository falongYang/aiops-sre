"""阶段16：发布准入策略、短期许可、受限紧急豁免与审计。

设计边界：
- 版本化策略以 request_id + expected_revision CAS 发布，请求重放幂等；
- 缺少数据 / 字段一律保持 unknown，不以默认值臆造结论；
- 许可与豁免都是短期凭据，过期或策略变更后失效；
- 没有真实部署适配器，本模块只做“评估”，不执行任何部署动作；
- 所有状态通过 Pilot.get/put/rows 存取，租户由 key(tenant,...) 隔离；
- 并发用 Pilot 的可重入锁 + Repo.transaction 串行化，审批与豁免逐条留痕。
"""
import copy
import uuid

from service.sre_catalog import CatalogError
from service.sre_pilot import identifier, label, number

# 审批权限由 sre:* 覆盖；独立豁免权限不以 sre 开头，仅超级管理员 '*' 持有。
APPROVE_PERMISSION = "sre:release_gate_approve"
EXEMPTION_PERMISSION = "release_gate:emergency"

DEFAULT_RULES = {
    "require_release_proceed": True,
    "require_burn_decision": None,
    "permit_validity_seconds": 300,
}
DEFAULT_EXEMPTION = {"approvals_required": 2, "max_validity_seconds": 600}

_POLICY_KEYS = {"service", "request_id", "expected_revision", "reason",
                "rules", "exemption", "effective_at"}
_EVENT_KEYS = {"service", "source", "event_id", "version", "reason"}


def _rules(value):
    if value is None:
        value = DEFAULT_RULES
    if not isinstance(value, dict) or set(value) != set(DEFAULT_RULES):
        raise ValueError("须完整提交准入规则")
    if not isinstance(value["require_release_proceed"], bool):
        raise ValueError("require_release_proceed 须为布尔值")
    if value["require_burn_decision"] not in (None, "clear", "no_breach"):
        raise ValueError("require_burn_decision 仅支持 None/clear/no_breach")
    seconds = value["permit_validity_seconds"]
    if type(seconds) is not int or not 1 <= seconds <= 86400:
        raise ValueError("许可有效期须为 1–86400 秒")
    return dict(value)


def _exemption(value):
    if value is None:
        value = {}
    if not isinstance(value, dict) or not set(value) <= set(DEFAULT_EXEMPTION):
        raise ValueError("豁免配置字段不合法")
    approvals = value.get("approvals_required", DEFAULT_EXEMPTION["approvals_required"])
    seconds = value.get("max_validity_seconds", DEFAULT_EXEMPTION["max_validity_seconds"])
    if type(approvals) is not int or not 1 <= approvals <= 4:
        raise ValueError("审批人数须为 1–4")
    if type(seconds) is not int or not 1 <= seconds <= 86400:
        raise ValueError("豁免有效期须为 1–86400 秒")
    return {"approvals_required": approvals, "max_validity_seconds": seconds}


class ReleaseGate:
    """发布准入模块：可独立使用，也可由 Pilot  inject 后经其路由调用。"""

    def __init__(self, pilot):
        self.pilot = pilot

    # ---------- 版本化策略 ----------

    @staticmethod
    def ref(row):
        return {"id": row["id"], "revision": row["revision"]}

    def policies(self, tenant, service):
        rows = self.pilot.rows(tenant, "release_gate_policy", service)
        return sorted(rows, key=lambda row: (row["effective_at"], row["revision"]))

    def at(self, tenant, service, when):
        return next((row for row in reversed(self.policies(tenant, service))
                     if row["effective_at"] <= when), None)

    def publish(self, tenant, service, payload, now, user):
        if not isinstance(payload, dict) or set(payload) - _POLICY_KEYS:
            raise ValueError("发布准入策略字段不合法")
        if "request_id" not in payload:
            raise ValueError("须提供 request_id")
        code = service["code"]
        request_id = identifier(payload["request_id"])
        request = copy.deepcopy(payload)
        key = code + "/" + request_id
        expected = payload.get("expected_revision")
        if type(expected) is not int or expected < 0:
            raise ValueError("expected_revision 须为非负整数")
        effective_at = number(payload.get("effective_at", now), 0, 1e18)
        rules = _rules(payload.get("rules"))
        exemption = _exemption(payload.get("exemption"))
        reason = label(payload.get("reason", "release gate policy"))

        with self.pilot.platform.repo.transaction():
            previous = self.pilot.get(tenant, "release_gate_policy_request", key)
            if previous:
                if previous["request"] != request:
                    raise CatalogError("release_gate_request_conflict",
                                       "请求ID已用于不同载荷", 409)
                return dict(previous["policy"], replayed=True)
            rows = self.policies(tenant, code)
            if expected != len(rows):
                raise CatalogError("release_gate_revision_conflict",
                                   "准入策略版本已变化", 409)
            if rows and effective_at <= rows[-1]["effective_at"]:
                raise CatalogError("release_gate_effective_at_conflict",
                                   "策略生效时刻须递增", 409)
            revision = expected + 1
            external = code + "/" + str(revision)
            row = self.pilot.put(tenant, "release_gate_policy", external, dict(
                code=code, service=code, revision=revision, effective_at=effective_at,
                created_at=now, actor=user, reason=reason, rules=rules,
                exemption=exemption), user)
            self.pilot.put(tenant, "release_gate_policy_request", key, dict(
                code=code, request=request, policy=row), user)
            return dict(row, replayed=False)

    # ---------- 审计（iam.audit + 模块自有审计记录） ----------

    def _audit(self, tenant, actor, action, target, service, detail, now):
        iam = getattr(self.pilot.platform, "iam", None)
        if iam is not None and hasattr(iam, "audit"):
            iam.audit(actor, action, detail=detail, tenant=tenant,
                      module="sre_release_gate", target=target)
        external = "%s/%s/%s/%s" % (target, action, now, uuid.uuid4().hex[:8])
        self.pilot.put(tenant, "release_audit", external, dict(
            code=service, service=service, tenant=tenant, actor=actor,
            action=action, detail=detail, created_at=now, target=target), actor)

    def _has_perm(self, actor, perm):
        iam = getattr(self.pilot.platform, "iam", None)
        if iam is None or not hasattr(iam, "check"):
            return False
        return bool(iam.check(actor, perm))

    # ---------- 评估：只评估，不执行 ----------

    def evaluate(self, tenant, service, payload, now):
        code = service["code"]
        source = payload.get("source")
        event_id = payload.get("event_id")
        version = payload.get("version")
        if source is not None:
            source = identifier(source)
        if event_id is not None:
            event_id = identifier(event_id)
        if version is not None:
            version = identifier(version)

        unknown = []
        reasons = []
        if source is None:
            unknown.append("missing_source")
        if event_id is None:
            unknown.append("missing_event_id")
        if version is None:
            unknown.append("missing_version")

        policy = self.at(tenant, code, now)
        if not policy:
            unknown.append("gate_policy_unknown")

        status = self.pilot.status(tenant, service, now)
        slo_version = status["slo_version"]
        policy_version = status["policy_version"]
        if status["release"] != "proceed":
            reasons.append("release_" + status["release"])
        if any(row["quality"] != "fresh" for row in status["slos"].values()):
            unknown.append("slo_data_unknown")
        unknown.extend(status.get("reasons", []))

        if policy and policy["rules"]["require_burn_decision"] is not None:
            point = self.pilot.burns.point(tenant, service, now, now)
            if point["quality"] != "fresh":
                unknown.extend(point.get("unknown_reasons") or ["burn_unknown"])
            else:
                needed = policy["rules"]["require_burn_decision"]
                if needed == "clear" and point["decision"] != "clear":
                    reasons.append("burn_not_clear")
                if needed == "no_breach" and point["decision"] == "breach":
                    reasons.append("burn_breach")

        allowed = not unknown and not reasons
        result = dict(
            service=code, source=source, event_id=event_id, version=version,
            at=now, decision="proceed" if allowed else "hold", allowed=allowed,
            quality="fresh" if not unknown else "unknown",
            unknown_reasons=list(dict.fromkeys(unknown)), reasons=reasons,
            policy_ref=self.ref(policy) if policy else None,
            policy_revision=policy["revision"] if policy else None,
            slo_version=slo_version, policy_version=policy_version,
            execution_mode="evaluation_only", permit=None,
        )
        return result

    # ---------- 短期许可 ----------

    def issue_permit(self, tenant, service, payload, now, user):
        if not isinstance(payload, dict) or set(payload) - _EVENT_KEYS:
            raise ValueError("发布许可字段不合法")
        evaluation = self.evaluate(tenant, service, payload, now)
        if not evaluation["allowed"]:
            return dict(evaluation, permit=None, replayed=False)
        code = service["code"]
        source = payload["source"]
        event_id = payload["event_id"]
        version = identifier(payload["version"])
        request = copy.deepcopy(payload)
        key = code + "/" + source + "/" + event_id
        permit_id = "release-%s-%s-%s" % (code, source, event_id)

        with self.pilot.platform.repo.transaction():
            previous = self.pilot.get(tenant, "release_permit_request", key)
            if previous:
                if previous["request"] != request:
                    raise CatalogError("release_permit_request_conflict",
                                       "许可请求ID已用于不同载荷", 409)
                return dict(previous["result"], replayed=True)
            policy = self.at(tenant, code, now)
            validity = policy["rules"]["permit_validity_seconds"]
            permit = dict(evaluation, code=code, permit_id=permit_id,
                          created_at=now, expires_at=now + validity, actor=user)
            self.pilot.put(tenant, "release_permit", permit_id, permit, user)
            result = dict(evaluation,
                          permit=self.pilot.get(tenant, "release_permit", permit_id),
                          replayed=False)
            self.pilot.put(tenant, "release_permit_request", key, dict(
                code=code, request=request, result=result), user)
            self._audit(tenant, user, "release_permit_issued", permit_id, code,
                        "issued evaluation-only release permit for " + event_id, now)
            return result

    def check_permit(self, tenant, payload, now):
        permit_id = identifier(payload.get("permit_id"))
        permit = self.pilot.get(tenant, "release_permit", permit_id)
        if not permit:
            return dict(valid=False, decision="hold", reasons=["permit_unknown"],
                        execution_mode="evaluation_only", permit=None)
        reasons = []
        if payload.get("version") is not None and payload["version"] != permit["version"]:
            reasons.append("version_mismatch")
        if now >= permit["expires_at"]:
            reasons.append("permit_expired")
        code = permit["code"]
        policy = self.at(tenant, code, now)
        if not policy or policy["revision"] != permit["policy_revision"]:
            reasons.append("policy_changed")
        service = self.pilot.get(tenant, "service", code) or {"code": code}
        if service.get("slo_version", 1) != permit["slo_version"]:
            reasons.append("slo_version_changed")
        if service.get("policy_version", 1) != permit["policy_version"]:
            reasons.append("policy_version_changed")
        return dict(valid=not reasons, decision=permit["decision"] if not reasons else "hold",
                    reasons=reasons, execution_mode="evaluation_only", permit=permit)

    # ---------- 受限紧急豁免 ----------

    def _exemption_by_event(self, tenant, code, source, event_id):
        rows = [row for row in self.pilot.rows(tenant, "release_exemption", code)
                if row.get("source") == source and row.get("event_id") == event_id]
        return rows[0] if rows else None

    def grant_exemption(self, tenant, service, payload, now, user):
        if not isinstance(payload, dict) or set(payload) - _EVENT_KEYS - {"approvals"}:
            raise ValueError("紧急豁免字段不合法")
        evaluation = self.evaluate(tenant, service, payload, now)
        if evaluation["allowed"]:
            raise CatalogError("release_exemption_not_needed",
                               "正常准入已通过，无需紧急豁免", 409)
        code = service["code"]
        policy = self.at(tenant, code, now)
        if not policy:
            raise CatalogError("release_gate_policy_unknown",
                               "缺少准入策略，无法定义豁免边界", 409)
        source = identifier(payload["source"])
        event_id = identifier(payload["event_id"])
        version = identifier(payload["version"])
        reason = label(payload["reason"])
        approvals = payload.get("approvals", [])
        if not isinstance(approvals, list):
            raise ValueError("approvals 须为列表")

        key = code + "/" + source + "/" + event_id
        request = copy.deepcopy(payload)

        # 授权判定为纯读操作，放在事务外：拒绝审计不会被随后的回滚抹掉。
        independent = self._has_perm(user, EXEMPTION_PERMISSION)
        approvers = []
        granted_by = None
        if independent:
            mode = "independent_permission"
            granted_by = user
        else:
            for item in approvals:
                if not isinstance(item, dict) or set(item) - {"actor", "decision", "at"}:
                    raise ValueError("审批记录字段不合法")
                actor = identifier(item.get("actor"))
                if actor == user or actor in approvers or not self._has_perm(actor, APPROVE_PERMISSION):
                    self._reject_exemption(tenant, user, code, key, reason, now)
                approvers.append(actor)
            if len(approvers) < policy["exemption"]["approvals_required"]:
                self._reject_exemption(tenant, user, code, key, reason, now)
            mode = "dual_person"

        with self.pilot.platform.repo.transaction():
            previous = self.pilot.get(tenant, "release_exemption_request", key)
            if previous:
                if previous["request"] != request:
                    raise CatalogError("release_exemption_request_conflict",
                                       "豁免请求ID已用于不同载荷", 409)
                return dict(previous["result"], replayed=True)

            exemption_id = "exempt-%s-%s-%s" % (code, source, event_id)
            validity = policy["exemption"]["max_validity_seconds"]
            row = dict(code=code, service=code, source=source, event_id=event_id,
                       version=version, exemption_id=exemption_id, mode=mode,
                       actor=user, approvers=approvers, granted_by=granted_by,
                       reason=reason, decision="exempted", allowed=True,
                       quality="unknown", policy_ref=self.ref(policy),
                       policy_revision=policy["revision"],
                       slo_version=evaluation["slo_version"],
                       policy_version=evaluation["policy_version"],
                       unknown_reasons=evaluation["unknown_reasons"],
                       reasons=evaluation["reasons"], created_at=now,
                       expires_at=now + validity, execution_mode="evaluation_only")
            self.pilot.put(tenant, "release_exemption", exemption_id, row, user)
            result = dict(row, replayed=False)
            self.pilot.put(tenant, "release_exemption_request", key, dict(
                code=code, request=request, result=result), user)
            self._audit(tenant, user, "release_exemption_granted", exemption_id, code,
                        "emergency exemption (%s) for %s: %s" % (mode, event_id, reason), now)
            for approver in approvers:
                self._audit(tenant, approver, "release_exemption_approval", exemption_id,
                            code, "approved emergency exemption for " + event_id, now)
            return result

    def _reject_exemption(self, tenant, actor, code, target, reason, now):
        self._audit(tenant, actor, "release_exemption_rejected", target, code,
                    "emergency exemption rejected: " + reason, now)
        raise CatalogError("release_exemption_unauthorized",
                           "紧急豁免未获授权", 409)

    def read_exemption(self, tenant, payload, now):
        code = identifier(payload.get("service"))
        source = identifier(payload.get("source"))
        event_id = identifier(payload.get("event_id"))
        exemption = self._exemption_by_event(tenant, code, source, event_id)
        if not exemption:
            return dict(valid=False, decision="hold", reasons=["exemption_unknown"],
                        execution_mode="evaluation_only", exemption=None)
        reasons = []
        if now >= exemption["expires_at"]:
            reasons.append("exemption_expired")
        policy = self.at(tenant, code, now)
        if not policy or policy["revision"] != exemption["policy_revision"]:
            reasons.append("policy_changed")
        return dict(valid=not reasons,
                    decision=exemption["decision"] if not reasons else "hold",
                    reasons=reasons, execution_mode="evaluation_only",
                    exemption=exemption)

    # ---------- 路由 ----------

    def handle(self, method, action, tenant, user, payload, now):
        code = identifier(payload.get("service"))
        service = self.pilot.get(tenant, "service", code)
        lenient = (method, action) in (
            ("POST", "release_permit_check"), ("GET", "release_exemption"),
            ("GET", "release_audit"), ("GET", "release_gate_policy"),
            ("GET", "release_gate_policies"))
        if not service:
            if not lenient:
                raise CatalogError("service_not_found", "服务不存在", 404)
            service = {"code": code}

        with self.pilot.lock:
            if action == "release_gate_policy" and method == "POST":
                return self.publish(tenant, service, payload, now, user)
            if action == "release_gate_policy" and method == "GET":
                when = number(payload["as_of"], 0, 1e18) if "as_of" in payload else now
                policy = self.at(tenant, code, when)
                return dict(service=code, as_of=when, policy=policy,
                            quality="fresh" if policy else "unknown",
                            unknown_reasons=[] if policy else ["gate_policy_unknown"])
            if action == "release_gate_policies" and method == "GET":
                rows = self.policies(tenant, code)
                return dict(service=code, policies=rows if payload.get("history") == "1" else rows[-1:])
            if action == "release_gate_evaluate" and method == "POST":
                return self.evaluate(tenant, service, payload, now)
            if action == "release_permit" and method == "POST":
                return self.issue_permit(tenant, service, payload, now, user)
            if action == "release_permit_check" and method == "POST":
                return self.check_permit(tenant, payload, now)
            if action == "release_exemption" and method == "POST":
                return self.grant_exemption(tenant, service, payload, now, user)
            if action == "release_exemption" and method == "GET":
                return self.read_exemption(tenant, payload, now)
            if action == "release_audit" and method == "GET":
                return dict(service=code, events=self.pilot.rows(tenant, "release_audit", code))
            raise ValueError("未知发布准入操作")
