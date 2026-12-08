"""Stage 29 — 故障注入与发布回滚：真实环回 HTTP 验收。

Mirror test_sre_toil_http.py: patch the fixture Pilot.handle at the instance
level so fault actions dispatch to FaultService.handle. Central wiring is
owned by the lead and deliberately untouched. No real network / DB fault /
production I/O — only a loopback HTTP server over temporary SQLite.
"""
import json
import os
import unittest
from unittest.mock import patch

import test_sre_integration as integration
from service import sre_faults as faults

NOW = 1_760_000_000.0


class FaultHTTPTests(unittest.TestCase):
    ROUTES = set(faults.ACTIONS)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = faults.FaultService(self.fx.pilot, platform=self.fx.platform,
                                       clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
        import http.client
        connection = http.client.HTTPConnection(*self.fx.server.server_address,
                                                timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        connection.request(method, "/api/ext/sre/pilot/" + action,
                           json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def test_production_inject_blocker_viewer_report_writer_post_and_unauthorized(self):
        # Writer POST：生产无目标 → 200 + status=external_blocker（不伪造成功）。
        with patch.dict(os.environ, {}, clear=True):
            blocked = self.request("POST", "fault_inject", {
                "scenario_id": "scn-http-prod",
                "fault_type": "network_loss",
                "before_snapshot": {"service": {"count": 1, "fingerprint": "fp"}},
                "target_environment": "production",
                "request_id": "rq-http-prod",
            }, self.fx.writer)
        self.assertEqual(blocked["status"], "external_blocker")
        self.assertIs(blocked["executed"], False)
        self.assertEqual(blocked["environment"], "production")

        # Viewer GET report → 200（只读权限 sre_health:read / ext:read）。
        report = self.request("GET", "fault_report", {}, self.fx.viewer)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["environment"], faults.LOCAL)
        self.assertEqual(report["counts"]["experiments"], 1)
        self.assertTrue(report["limitations"])

        # Writer POST simulate → 200，并计入报告。
        simulated = self.request("POST", "fault_simulate", {
            "scenario_id": "sim-http",
            "fault_type": "duplicate_event",
            "fault_at": 0,
            "operations": [{"id": "s1", "duration_ms": 5}],
        }, self.fx.writer)
        self.assertEqual(simulated["status"], "simulated")
        self.assertEqual(simulated["environment"], faults.LOCAL)
        self.assertEqual(
            self.request("GET", "fault_report", {}, self.fx.writer)["counts"]["simulations"], 1)

        # Viewer POST → 403（外层 ext:admin 与模块 sre_source:configure 均拒绝）。
        denied = self.request("POST", "fault_inject", {
            "scenario_id": "scn-http-viewer",
            "fault_type": "timeout",
            "before_snapshot": {"service": {"count": 1}},
            "target_environment": "sandbox",
        }, self.fx.viewer, expected=403)
        self.assertIn("权限", denied.get("error", ""))

        # 无会话 → 401。
        self.request("GET", "fault_report", {}, None, expected=401)

    def test_tenant_isolation_over_http(self):
        payload = {
            "scenario_id": "scn-http-hq",
            "fault_type": "restart",
            "before_snapshot": {"service": {"count": 1, "fingerprint": "fp-hq"}},
            "target_environment": "sandbox",
            "request_id": "rq-http-hq",
        }
        self.request("POST", "fault_inject", payload, self.fx.writer)
        other = self.request("GET", "fault_report", {}, self.fx.other)
        self.assertEqual(other["counts"]["experiments"], 0)
        hq = self.request("GET", "fault_report", {}, self.fx.writer)
        self.assertEqual(hq["counts"]["experiments"], 1)


if __name__ == "__main__":
    unittest.main()
