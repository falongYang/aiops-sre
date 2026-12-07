"""阶段36 混沌工程编排：真实环回 HTTP 验收。

Mirror test_sre_change_risk_http.py: patch the fixture Pilot.handle at the
instance level so chaos actions dispatch to ChaosService.handle. Central wiring
is owned by the lead and deliberately untouched. No real network / production
I/O — only a loopback HTTP server over temporary SQLite.
"""
import json
import unittest
from unittest.mock import patch

import test_sre_integration as integration
from service import sre_chaos as chaos

NOW = 1_760_000_000.0
BEFORE = {"orders": {"count": 100, "fingerprint": "fp-before"}}


class ChaosHTTPTests(unittest.TestCase):
    ROUTES = set(chaos.ACTIONS)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = chaos.ChaosService(self.fx.pilot, platform=self.fx.platform,
                                      clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
        import http.client
        import urllib.parse
        connection = http.client.HTTPConnection(*self.fx.server.server_address,
                                                timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        path = "/api/ext/sre/pilot/" + action
        body = None
        if method == "GET" and payload:
            path += "?" + urllib.parse.urlencode(payload)
        elif payload is not None:
            body = json.dumps(payload)
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        data = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, data)
        return data

    def seed_template(self, template_id="tpl-http"):
        return self.request("POST", "chaos_template", {
            "template_id": template_id, "category": "failure_injection",
            "fault_type": "network_loss",
            "steps": [{"id": "inject"}, {"id": "verify"}],
            "before_snapshot": BEFORE,
        }, self.fx.writer)

    def test_production_blocker_viewer_report_writer_post_and_unauthorized(self):
        self.seed_template()
        # Writer POST production inject without target → 200 but external_blocker.
        with patch.dict("os.environ", {chaos.TARGET_ENV: ""}, clear=False):
            blocked = self.request("POST", "chaos_execute", {
                "scenario_id": "scn-http-prod", "template_id": "tpl-http",
                "target_environment": "production", "requester": "alice",
                "approvals": ["bob", "carol"], "before_snapshot": BEFORE,
            }, self.fx.writer)
        self.assertEqual(blocked["status"], "external_blocker")
        self.assertFalse(blocked["executed"])
        self.assertFalse(blocked["real_injection"])

        # Viewer GET report → 200 (sre:* explicitly allowed).
        reported = self.request("GET", "chaos_report", {}, self.fx.viewer)
        self.assertEqual(reported["status"], "ok")
        self.assertEqual(reported["counts"]["templates"], 1)
        self.assertEqual(reported["counts"]["external_blockers"], 1)
        self.assertTrue(reported["limitations"])

        # Writer POST sandbox with injected executor → 200 completed.
        calls = []
        self.svc.executor = lambda phase, ctx, now=None: (
            calls.append(phase) or {"status": "ok", "phase": phase})
        done = self.request("POST", "chaos_execute", {
            "scenario_id": "scn-http-sandbox", "template_id": "tpl-http",
            "requester": "alice", "approvals": ["bob", "carol"],
            "before_snapshot": BEFORE,
            "after_snapshot": {"orders": {"count": 100, "fingerprint": "fp-before"}},
        }, self.fx.writer)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["environment"], chaos.LOCAL)
        self.assertFalse(done["real_injection"])
        self.assertTrue(done["comparison"]["comparable"])
        self.assertEqual(calls, ["inject", "inject"])

        # Viewer POST → 403 (outer ext:admin gate); anonymous GET → 401.
        self.request("POST", "chaos_template", {"template_id": "tpl-v"},
                     self.fx.viewer, expected=403)
        self.request("GET", "chaos_report", {}, None, expected=401)

        # Tenant isolation: other tenant sees none.
        other = self.request("GET", "chaos_report", {}, self.fx.other)
        self.assertEqual(other["counts"]["templates"], 0)
        self.assertEqual(other["counts"]["experiments"], 0)

    def test_stop_condition_rollback_and_determinism_over_http(self):
        self.request("POST", "chaos_template", {
            "template_id": "tpl-stop", "category": "failure_injection",
            "fault_type": "latency",
            "steps": [{"id": "inject"}, {"id": "verify"}],
            "stop_conditions": [{"metric": "error_rate", "op": ">",
                                 "threshold": 5.0}],
            "before_snapshot": BEFORE,
        }, self.fx.writer)
        phases = []

        def executor(phase, context, now=None):
            phases.append(phase)
            if phase == "inject":
                return {"status": "ok", "observation": {"error_rate": 9.0}}
            return {"status": "ok", "phase": "rollback"}

        self.svc.executor = executor
        payload = {"scenario_id": "scn-http-stop", "template_id": "tpl-stop",
                   "requester": "alice", "approvals": ["bob", "carol"],
                   "before_snapshot": BEFORE}
        stopped = self.request("POST", "chaos_execute", payload, self.fx.writer)
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(stopped["rollback_status"], "completed")
        self.assertEqual(phases.count("rollback"), 2)
        replay = self.request("POST", "chaos_execute", payload, self.fx.writer)
        self.assertEqual(replay["step_results"], stopped["step_results"])
        self.assertEqual(replay["triggered_stop_conditions"],
                         stopped["triggered_stop_conditions"])


if __name__ == "__main__":
    unittest.main()
