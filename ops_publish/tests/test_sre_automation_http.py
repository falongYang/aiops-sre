"""Stage 19/20 — real loopback HTTP: inert runbooks, side-effect-free dry run,
sandbox-first controlled execution, idempotency, tenant isolation."""
import unittest

import test_sre_collectors as collectors


class AutomationHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c = collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f = self.c.fixture
        self.book = {"id": "restart-svc", "version": 1, "name": "安全重启",
                     "risk": "high", "allowed_targets": ["checkout"],
                     "approver_roles": ["sre-lead"], "auto_remediation": False,
                     "steps": [{"id": "drain", "executor": "noop",
                                "schema": {"url": {"type": "str", "required": True}},
                                "timeout_seconds": 5, "rollback": "undo-drain"}]}

    def request(self, method, path, payload=None, sid=None, expected=200):
        return self.c.request(method, path, payload, sid=sid or self.f.writer, expected=expected)

    def register(self):
        return self.request('POST', 'runbook_register', {"book": self.book})

    def test_runbook_lifecycle_dry_run_and_approval(self):
        book = self.register()
        self.assertEqual(book["version"], 1)
        self.assertEqual(book["risk"], "high")
        fp = book["fingerprint"]
        # Viewer can read and precheck, but cannot register a runbook (fine needs configure).
        self.request('GET', 'runbook_list', sid=self.f.viewer)
        self.request('GET', 'runbook_get?book=restart-svc', sid=self.f.viewer)
        self.request('POST', 'runbook_register', {"book": self.book}, sid=self.f.viewer, expected=403)
        # Precheck + dry run are side-effect free.
        inputs = {"drain": {"url": "/health"}}
        pre = self.request('POST', 'runbook_precheck',
                           {"book": "restart-svc", "version": 1, "inputs": inputs})
        self.assertTrue(pre["ok"])
        dry = self.request('POST', 'runbook_dry_run',
                           {"book": "restart-svc", "version": 1, "inputs": inputs})
        self.assertEqual(dry["execution_mode"], "dry_run")
        self.assertEqual(dry["executor_calls"], 0)
        self.assertFalse(dry["external_writes"])
        plan = self.request('POST', 'approval_plan',
                            {"book": "restart-svc", "version": 1, "inputs": inputs})
        self.assertEqual(plan["required_approvals"], 2)
        self.assertEqual(plan["fingerprint"], fp)
        # Dangerous parameter rejected at precheck.
        self.request('POST', 'runbook_precheck',
                     {"book": "restart-svc", "version": 1,
                      "inputs": {"drain": {"url": "rm -rf /"}}}, expected=400)
        # Version bump invalidates the old plan.
        self.book["version"] = 2
        self.book["name"] = "安全重启 v2"
        self.request('POST', 'runbook_register', {"book": self.book})
        self.request('POST', 'runbook_dry_run',
                     {"book": "restart-svc", "version": 1, "inputs": inputs}, expected=400)

    def test_sandbox_execution_idempotency_and_production_gate(self):
        self.register()
        plan = self.request('POST', 'approval_plan',
                            {"book": "restart-svc", "version": 1,
                             "inputs": {"drain": {"url": "/health"}}})
        # Sandbox runs the injected noop executor; target whitelist not enforced in sandbox.
        result = self.request('POST', 'automation_execute',
                              {"plan": plan, "mode": "sandbox", "idempotency_key": "exec-1"})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["mode"], "sandbox")
        self.assertEqual(len(result["steps"]), 1)
        # Same idempotency key replays without re-executing.
        replay = self.request('POST', 'automation_execute',
                              {"plan": plan, "mode": "sandbox", "idempotency_key": "exec-1"})
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["run_id"], result["run_id"])
        # Production target is not configured -> blocked.
        self.request('POST', 'automation_execute',
                     {"plan": plan, "mode": "production", "target": "checkout",
                      "approvals": ["a", "b"], "idempotency_key": "exec-2"}, expected=400)
        # Run record is retrievable only with a valid ID.
        self.request('GET', 'runbook_get?book=restart-svc', sid=self.f.viewer)
        self.request('GET', 'automation_run?run_id=' + result["run_id"])
        self.request('GET', 'automation_run?run_id=nope', expected=400)

    def test_tenant_isolation_and_machine_token(self):
        self.register()
        self.request('GET', 'runbook_list', sid=self.f.other)
        self.request('GET', 'runbook_get?book=restart-svc', sid=self.f.other, expected=400)
        self.request('POST', 'runbook_dry_run',
                     {"book": "restart-svc", "version": 1,
                      "inputs": {"drain": {"url": "/health"}}}, sid=self.f.other, expected=400)
        token = self.c.activate(self.c.create())
        self.c.request('POST', 'runbook_dry_run',
                       {"book": "restart-svc", "version": 1,
                        "inputs": {"drain": {"url": "/health"}}}, token=token, expected=403)


if __name__ == '__main__':
    unittest.main()
