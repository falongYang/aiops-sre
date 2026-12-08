"""Stage 20 — controlled automation execution.

Executors are injected; this module never performs I/O itself.  Execution is
sandbox-first, bound to an exact approved plan, target-whitelisted, idempotent
and auditable.  Production targets without an executor configuration are
blocked, and a failed rollback is escalated explicitly (never claimed clean).
"""
import hashlib
import json
import time


class ExecutionError(ValueError):
    """Unsafe or malformed execution request."""


SANDBOX = "sandbox"
PRODUCTION = "production"


class Executors:
    """Named executor functions, each declared with its allowed environments."""

    def __init__(self):
        self._fns = {}

    def register(self, name, fn, environments=(SANDBOX,)):
        if not isinstance(name, str) or not name:
            raise ExecutionError("执行器名称不合法")
        if not callable(fn):
            raise ExecutionError("执行器必须可调用")
        if not environments or not all(e in (SANDBOX, PRODUCTION) for e in environments):
            raise ExecutionError("执行环境不合法")
        self._fns[name] = {"fn": fn, "environments": tuple(environments)}

    def invoke(self, name, environment, params, timeout_seconds):
        entry = self._fns.get(name)
        if entry is None:
            raise ExecutionError("执行器未登记：" + str(name))
        if environment not in entry["environments"]:
            raise ExecutionError("执行器不允许在该环境执行：" + name)
        return entry["fn"](dict(params), timeout_seconds)


class ExecutionController:
    def __init__(self, runbooks, executors, clock=time.time):
        self.runbooks = runbooks
        self.executors = executors
        self.clock = clock
        self._runs = {}          # run_id -> record
        self._idempotency = {}   # key -> run_id

    def _run_id(self, tenant, plan_id, target, mode):
        raw = json.dumps([tenant, plan_id, target, mode], ensure_ascii=False,
                         sort_keys=True, separators=(",", ":")).encode()
        return "run-" + hashlib.sha256(raw).hexdigest()[:32]

    def validate(self, tenant, plan, target, mode, approvals):
        """Re-check every gate immediately before execution."""
        book = self.runbooks.validate_plan(tenant, plan)
        if mode not in (SANDBOX, PRODUCTION):
            raise ExecutionError("执行环境不合法")
        if mode == PRODUCTION:
            if not target or target not in book["allowed_targets"]:
                raise ExecutionError("生产目标不在白名单或未指定")
            if book["risk"] in ("high", "critical") and len(approvals) < plan["required_approvals"]:
                raise ExecutionError("审批人数不足")
        if not isinstance(approvals, (list, tuple)):
            raise ExecutionError("审批记录不合法")
        if len(set(approvals)) < len(approvals):
            raise ExecutionError("审批人重复")
        return book

    def execute(self, tenant, plan, target, mode, approvals, *, idempotency_key):
        book = self.validate(tenant, plan, target, mode, approvals)
        if not isinstance(idempotency_key, str) or not 4 <= len(idempotency_key) <= 160:
            raise ExecutionError("幂等键不合法")
        key = (tenant, idempotency_key)
        if key in self._idempotency:
            run_id = self._idempotency[key]
            record = dict(self._runs[run_id])
            record["replayed"] = True
            return record
        run_id = self._run_id(tenant, plan["plan_id"], target, mode)
        started = self.clock()
        record = {
            "run_id": run_id, "tenant": tenant, "plan_id": plan["plan_id"],
            "book": book["id"], "version": book["version"],
            "fingerprint": book["fingerprint"], "target": target,
            "mode": mode, "approvals": list(approvals),
            "started_at": started, "status": "completed",
            "steps": [], "replayed": False,
            "execution_mode": "controlled_execution",
        }
        self._runs[run_id] = record
        self._idempotency[key] = run_id
        completed = []
        try:
            for step in plan["steps"]:
                step_record = {"id": step["id"], "executor": step["executor"], "status": "ok",
                               "result": None, "error": None}
                try:
                    result = self.executors.invoke(
                        step["executor"], mode, step["params"], step["timeout_seconds"])
                    step_record["result"] = result
                    completed.append(step)
                except Exception as exc:
                    step_record["status"] = "failed"
                    step_record["error"] = str(exc)[:300]
                    record["status"] = "partial_failure"
                    record["error"] = step_record["error"]
                    # Roll back in reverse order; a failed rollback escalates.
                    rollback = []
                    for done in reversed(completed):
                        if not done.get("rollback"):
                            continue
                        try:
                            outcome = self.executors.invoke(
                                done["executor"], mode,
                                {"rollback": done["rollback"], "step": done["id"]},
                                done["timeout_seconds"])
                            rollback.append({"step": done["id"], "status": "ok", "result": outcome})
                        except Exception as rb_exc:
                            rollback.append({"step": done["id"], "status": "failed",
                                             "error": str(rb_exc)[:300]})
                            record["status"] = "rollback_failed"
                            record["escalation"] = "manual_intervention_required"
                    record["rollback"] = rollback
                    break
                finally:
                    record["steps"].append(step_record)
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = str(exc)[:300]
        record["finished_at"] = self.clock()
        return dict(record)

    def get(self, run_id):
        record = self._runs.get(run_id)
        if record is None:
            raise ExecutionError("执行记录不存在")
        return dict(record)
