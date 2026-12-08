"""Stage 20 — sandbox-first controlled execution, idempotency, rollback."""
import unittest

from service import sre_execution as ex


class FakeRunbooks:
    def __init__(self, book):
        self.book = book

    def validate_plan(self, tenant, plan):
        if plan.get("fingerprint") != self.book["fingerprint"]:
            raise ex.ExecutionError("手册版本失效")
        return self.book


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.book = {"id": "restart", "version": 1, "fingerprint": "fp-1",
                     "risk": "high", "allowed_targets": ["checkout"]}
        self.rb = FakeRunbooks(self.book)
        self.executors = ex.Executors()
        self.calls = []
        # Both executors are available in both environments by default;
        # individual tests narrow them to exercise the environment gate.
        self.executors.register("http_get", self.ok, environments=(ex.SANDBOX, ex.PRODUCTION))
        self.executors.register("restart", self.ok, environments=(ex.SANDBOX, ex.PRODUCTION))
        self.controller = ex.ExecutionController(self.rb, self.executors, clock=lambda: 1000)
        self.plan = {"plan_id": "plan-1", "fingerprint": "fp-1", "required_approvals": 2,
                     "steps": [{"id": "drain", "executor": "http_get", "params": {"url": "/a"},
                                "timeout_seconds": 5, "rollback": "undo-drain"},
                               {"id": "restart", "executor": "restart", "params": {"x": 1},
                                "timeout_seconds": 5, "rollback": "undo-restart"}]}

    def ok(self, params, timeout):
        self.calls.append(("ok", params))
        return {"done": True, "params": params}

    def failing(self, params, timeout):
        self.calls.append(("fail", params))
        if "rollback" in params:
            raise RuntimeError("rollback-down")
        raise RuntimeError("exec-down")

    def failing_rollback(self, params, timeout):
        """Succeeds normally, but its rollback action fails."""
        self.calls.append(("fail_rb", params))
        if "rollback" in params:
            raise RuntimeError("rollback-down")
        return {"done": True, "params": params}

    def test_sandbox_runs_and_idempotency(self):
        result = self.controller.execute("hq", self.plan, None, ex.SANDBOX, ["a"],
                                         idempotency_key="key-1")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["steps"]), 2)
        self.assertEqual(len(self.calls), 2)
        replay = self.controller.execute("hq", self.plan, None, ex.SANDBOX, ["a"],
                                         idempotency_key="key-1")
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.calls), 2)  # no second execution
        self.assertEqual(replay["run_id"], result["run_id"])

    def test_production_requires_target_and_approvals(self):
        with self.assertRaises(ex.ExecutionError):
            self.controller.execute("hq", self.plan, "ghost", ex.PRODUCTION, ["a", "b"],
                                    idempotency_key="key1")
        with self.assertRaises(ex.ExecutionError):
            self.controller.execute("hq", self.plan, "checkout", ex.PRODUCTION, ["a"],
                                    idempotency_key="key2")
        with self.assertRaises(ex.ExecutionError):
            self.controller.execute("hq", self.plan, "checkout", ex.PRODUCTION, ["a", "a"],
                                    idempotency_key="key3")
        result = self.controller.execute("hq", self.plan, "checkout", ex.PRODUCTION, ["a", "b"],
                                         idempotency_key="key4")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["mode"], ex.PRODUCTION)

    def test_executor_environment_gate_and_stale_plan(self):
        # Narrow http_get to sandbox only; production execution must fail at drain.
        self.executors.register("http_get", self.ok, environments=(ex.SANDBOX,))
        result = self.controller.execute("hq", self.plan, "checkout", ex.PRODUCTION, ["a", "b"],
                                         idempotency_key="gate1")
        # drain fails at the environment gate; no completed step exists to roll back,
        # so status stays partial_failure (not a rollback failure).
        self.assertEqual(result["status"], "partial_failure")
        self.assertIn("执行器不允许", result["error"])
        self.book["fingerprint"] = "revised"
        with self.assertRaises(ex.ExecutionError):
            self.controller.execute("hq", self.plan, None, ex.SANDBOX, ["a"],
                                    idempotency_key="gate2")

    def test_partial_failure_rollback_and_escalation(self):
        # drain succeeds forward but its rollback fails; restart fails forward.
        self.executors.register("http_get", self.failing_rollback,
                                environments=(ex.SANDBOX, ex.PRODUCTION))
        self.executors.register("restart", self.failing, environments=(ex.SANDBOX, ex.PRODUCTION))
        plan = {"plan_id": "plan-2", "fingerprint": "fp-1", "required_approvals": 1,
                "steps": [{"id": "drain", "executor": "http_get", "params": {"url": "/a"},
                           "timeout_seconds": 5, "rollback": "undo-drain"},
                          {"id": "restart", "executor": "restart", "params": {"x": 1},
                           "timeout_seconds": 5, "rollback": "undo-restart"}]}
        result = self.controller.execute("hq", plan, "checkout", ex.PRODUCTION, ["a"],
                                         idempotency_key="rb-01")
        self.assertEqual(result["status"], "rollback_failed")
        self.assertEqual(result["escalation"], "manual_intervention_required")
        self.assertEqual(result["steps"][1]["status"], "failed")
        self.assertEqual(len(result["rollback"]), 1)
        self.assertEqual(result["rollback"][0]["status"], "failed")

    def test_get_missing_run(self):
        with self.assertRaises(ex.ExecutionError):
            self.controller.get("nope")


if __name__ == "__main__":
    unittest.main()
