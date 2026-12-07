"""Stage 19 — versioned automation runbooks, input schema, precheck,
approval plans and side-effect-free dry runs.

A runbook is inert data: it never executes anything.  Execution is stage 20's
job and requires an approval bound to the *exact* runbook version and inputs.
"""
import hashlib
import json
import re


class RunbookError(ValueError):
    """Invalid runbook, inputs or plan request."""


IDENTIFIER = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
RISKS = ("low", "medium", "high", "critical")
RISK_APPROVALS = {"low": 1, "medium": 1, "high": 2, "critical": 2}

# Conservative denylist for parameters that must never reach an executor.
DANGEROUS = (
    re.compile(r"(?i)(?:^|[;&|`])\s*(?:rm\s+-r[f]?|dd\s+if=|mkfs|shutdown|reboot|halt)\b"),
    re.compile(r"(?i)\b(?:drop\s+table|truncate\s+table|delete\s+from\s+\w+\s*(?:;|$))"),
    re.compile(r"(?i)(?:curl|wget)\s+[^\s|]+\s*\|\s*(?:sh|bash)\b"),
    re.compile(r"(?i)(?:--force|-f)\b[^\n]{0,20}\b(?:--yes|--no-verify)\b"),
)


def identifier(value, field="标识"):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise RunbookError(field + "不合法")
    return value


def _check(value, spec, field):
    """Validate one input value against a compact schema."""
    kind = spec.get("type", "str")
    if kind == "str":
        if not isinstance(value, str) or len(value) > spec.get("max_len", 240):
            raise RunbookError(field + "必须是短文本")
    elif kind == "int":
        if type(value) is not int or not spec.get("min", -10**9) <= value <= spec.get("max", 10**9):
            raise RunbookError(field + "整数超出范围")
    elif kind == "number":
        if type(value) not in (int, float) or not spec.get("min", -1e12) <= value <= spec.get("max", 1e12):
            raise RunbookError(field + "数值超出范围")
    elif kind == "bool":
        if type(value) is not bool:
            raise RunbookError(field + "必须是布尔值")
    elif kind == "enum":
        if value not in spec.get("values", []):
            raise RunbookError(field + "不在允许取值内")
    elif kind == "identifier":
        identifier(value, field)
    else:
        raise RunbookError(field + "schema 类型不支持")
    if "pattern" in spec and isinstance(value, str) and not re.search(spec["pattern"], value):
        raise RunbookError(field + "格式不匹配")


class Runbooks:
    """Tenant-scoped, in-memory runbook registry with strict versioning."""

    def __init__(self):
        self._books = {}

    def _key(self, tenant, book_id):
        return (tenant, identifier(book_id, "手册 ID"))

    def register(self, tenant, book, actor):
        """Register a new version; a changed runbook must bump its version."""
        if not isinstance(book, dict):
            raise RunbookError("手册必须是对象")
        book_id = identifier(book.get("id"), "手册 ID")
        version = book.get("version")
        if type(version) is not int or version < 1:
            raise RunbookError("手册版本必须为正整数")
        name = book.get("name")
        if not isinstance(name, str) or not 1 <= len(name) <= 120:
            raise RunbookError("手册名称不合法")
        risk = book.get("risk", "low")
        if risk not in RISKS:
            raise RunbookError("风险等级不合法")
        steps = book.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            raise RunbookError("手册必须包含 1–20 个步骤")
        seen = set()
        cleaned = []
        for step in steps:
            if not isinstance(step, dict):
                raise RunbookError("步骤必须是对象")
            sid = identifier(step.get("id"), "步骤 ID")
            if sid in seen:
                raise RunbookError("步骤 ID 重复")
            seen.add(sid)
            executor = identifier(step.get("executor"), "执行器")
            schema = step.get("schema") or {}
            if not isinstance(schema, dict):
                raise RunbookError("步骤 schema 不合法")
            for key, spec in schema.items():
                if not isinstance(key, str) or not isinstance(spec, dict):
                    raise RunbookError("步骤 schema 不合法")
            timeout = step.get("timeout_seconds", 30)
            if type(timeout) is not int or not 1 <= timeout <= 3600:
                raise RunbookError("步骤超时必须在 1–3600 秒")
            cleaned.append({"id": sid, "executor": executor, "schema": dict(schema),
                            "rollback": step.get("rollback") or None,
                            "timeout_seconds": timeout,
                            "description": str(step.get("description", ""))[:240]})
        targets = book.get("allowed_targets") or []
        if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
            raise RunbookError("目标白名单不合法")
        required = book.get("approver_roles") or ["sre-lead"]
        if not isinstance(required, list) or not required or not all(
                isinstance(r, str) and 1 <= len(r) <= 40 for r in required):
            raise RunbookError("审批角色不合法")
        record = {
            "id": book_id, "version": version, "name": name, "risk": risk,
            "description": str(book.get("description", ""))[:500],
            "steps": cleaned, "allowed_targets": list(dict.fromkeys(targets)),
            "approver_roles": list(dict.fromkeys(required)),
            "auto_remediation": bool(book.get("auto_remediation", False)),
            "registered_by": actor, "registered_at": book.get("now", 0),
        }
        key = self._key(tenant, book_id)
        previous = self._books.get(key)
        if previous:
            if version <= previous["version"]:
                raise RunbookError("手册版本必须递增")
            if previous.get("fingerprint") == self.fingerprint(record):
                raise RunbookError("手册内容未变更，无需新版本")
        record["fingerprint"] = self.fingerprint(record)
        self._books[key] = record
        return dict(record)

    @staticmethod
    def fingerprint(record):
        core = {k: record[k] for k in ("id", "version", "name", "risk", "steps",
                                       "allowed_targets", "approver_roles", "auto_remediation")}
        raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()

    def get(self, tenant, book_id, version=None):
        record = self._books.get(self._key(tenant, book_id))
        if record is None:
            raise RunbookError("手册不存在")
        if version is not None and record["version"] != version:
            raise RunbookError("手册版本不存在或已被新版本取代")
        return dict(record)

    def list(self, tenant):
        return [dict(r) for r in sorted(
            (v for (t, _), v in self._books.items() if t == tenant),
            key=lambda r: (r["id"], r["version"]))]

    def precheck(self, tenant, book_id, version, inputs, target=None):
        """Validate inputs and reject dangerous parameters; never executes."""
        book = self.get(tenant, book_id, version)
        if not isinstance(inputs, dict):
            raise RunbookError("手册输入必须是对象")
        checks = []
        resolved = {}
        for step in book["steps"]:
            values = inputs.get(step["id"], {})
            if not isinstance(values, dict):
                raise RunbookError("步骤输入必须是对象：" + step["id"])
            spec = dict(step["schema"])
            for key in values:
                if key not in spec:
                    raise RunbookError("步骤输入含未声明字段：" + key)
            for key, rule in spec.items():
                if key not in values:
                    if rule.get("required", False):
                        raise RunbookError("缺少必填输入：" + key)
                    continue
                value = values[key]
                _check(value, rule, key)
                if isinstance(value, str) and any(p.search(value) for p in DANGEROUS):
                    raise RunbookError("危险参数被拒绝：" + key)
            resolved[step["id"]] = dict(values)
        allowed = book["allowed_targets"]
        if allowed and target is not None and target not in allowed:
            raise RunbookError("目标不在手册白名单内")
        checks.append({"name": "input_schema", "status": "pass"})
        checks.append({"name": "dangerous_params", "status": "pass"})
        checks.append({"name": "target_whitelist", "status": "pass"})
        checks.append({"name": "version_binding",
                       "status": "pass", "fingerprint": book["fingerprint"]})
        return {"ok": True, "book": book["id"], "version": book["version"],
                "fingerprint": book["fingerprint"], "risk": book["risk"],
                "checks": checks, "resolved": resolved, "target": target,
                "auto_remediation": book["auto_remediation"]}

    def approval_plan(self, tenant, book_id, version, inputs, requester, target=None, now=0):
        """Build a plan that is invalidated if the runbook is ever revised."""
        checked = self.precheck(tenant, book_id, version, inputs, target)
        book = self.get(tenant, book_id, version)
        core = {"book": book["id"], "version": book["version"],
                "fingerprint": book["fingerprint"], "inputs": checked["resolved"],
                "target": target, "requester": requester, "risk": book["risk"]}
        raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        plan_id = "plan-" + hashlib.sha256(raw).hexdigest()[:32]
        return {"plan_id": plan_id, "book": book["id"], "version": book["version"],
                "fingerprint": book["fingerprint"], "risk": book["risk"],
                "target": target, "requester": requester,
                "required_approvals": RISK_APPROVALS[book["risk"]],
                "approver_roles": list(book["approver_roles"]),
                "resolve_requester": requester, "inputs": checked["resolved"],
                "precheck": checked["checks"], "created_at": now,
                "auto_remediation": book["auto_remediation"],
                "execution_mode": "approval_required"}

    def dry_run(self, tenant, book_id, version, inputs, target=None, now=0):
        """Produce a plan with zero side effects; no executor is called."""
        checked = self.precheck(tenant, book_id, version, inputs, target)
        book = self.get(tenant, book_id, version)
        steps = []
        for step in book["steps"]:
            steps.append({"id": step["id"], "executor": step["executor"],
                          "params": checked["resolved"][step["id"]],
                          "timeout_seconds": step["timeout_seconds"],
                          "rollback": step["rollback"]})
        core = {"fingerprint": book["fingerprint"], "inputs": checked["resolved"], "target": target}
        raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        return {"plan_id": "dry-" + hashlib.sha256(raw).hexdigest()[:32],
                "book": book["id"], "version": book["version"],
                "fingerprint": book["fingerprint"], "target": target,
                "steps": steps, "execution_mode": "dry_run",
                "external_writes": False, "executor_calls": 0,
                "auto_remediation": book["auto_remediation"],
                "rollback_plan": [s["rollback"] for s in reversed(steps) if s["rollback"]],
                "created_at": now}

    def validate_plan(self, tenant, plan, force_version=None):
        """Reject a plan whose runbook has been revised (old approvals die)."""
        if not isinstance(plan, dict) or not plan.get("book"):
            raise RunbookError("审批计划不合法")
        current = self.get(tenant, plan["book"])
        if current["fingerprint"] != plan.get("fingerprint"):
            raise RunbookError("手册已改版，原审批计划失效")
        if force_version is not None and current["version"] != force_version:
            raise RunbookError("手册版本已变更")
        return current
