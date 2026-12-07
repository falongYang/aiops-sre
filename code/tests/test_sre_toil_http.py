"""Stage 22 — Toil 真实环回 HTTP 测试。

Mirror test_sre_review_ops.py: patch the fixture Pilot.handle at the instance
level so toil actions dispatch to ToilService.handle. Central wiring is owned
by the lead and deliberately untouched. No MySQL / Prometheus / production /
real-browser I/O — only a loopback HTTP server over temporary SQLite.
"""
import json
import unittest

import test_sre_integration as integration
from service import sre_toil as toil

NOW = 1_760_000_000.0


class ToilHTTPTests(unittest.TestCase):
    ROUTES = {
        "toil_entry_add", "toil_entry_list", "toil_automation_add",
        "toil_automation_list", "toil_summary", "toil_snapshot",
    }

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        original = self.fx.pilot.handle
        self.svc = toil.ToilService(self.fx.pilot, platform=self.fx.platform,
                                    clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
        import http.client
        connection = http.client.HTTPConnection(*self.fx.server.server_address, timeout=5)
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

    def test_summary_separate_hours_estimate_label_and_viewer_cannot_write(self):
        self.request("POST", "toil_entry_add", {
            "service": "checkout", "task": "manual-runbook", "category": "manual",
            "duration_seconds": 3600, "request_id": "e-http-manual",
        }, self.fx.writer)
        self.request("POST", "toil_entry_add", {
            "service": "checkout", "task": "measured-runbook", "category": "measured",
            "duration_seconds": 7200, "evidence": "run://http/measured",
            "request_id": "e-http-measured",
        }, self.fx.writer)
        self.request("POST", "toil_automation_add", {
            "service": "checkout", "name": "auto-est", "category": "manual",
            "estimated_savings_seconds": 5400, "request_id": "a-http-est",
        }, self.fx.writer)

        summary = self.request("GET", "toil_summary", {"window_days": 30},
                               self.fx.viewer)
        self.assertAlmostEqual(summary["manual_hours"], 1.0)
        self.assertAlmostEqual(summary["measured_hours"], 2.0)
        self.assertNotAlmostEqual(summary["manual_hours"], summary["measured_hours"])
        self.assertIn("估算", summary["estimate_label"])
        self.assertIn("非节省事实", summary["estimate_label"])
        self.assertIs(summary["estimate_is_fact"], False)
        self.assertAlmostEqual(summary["automation_estimated_saved_hours"], 5400 / 3600)
        self.assertIsNone(summary["automation_measured_saved_hours"])

        # 只读访客 GET 汇总允许（成功已于上面验证），POST 写入必须 403。
        denied = self.request("POST", "toil_entry_add", {
            "service": "checkout", "task": "viewer-attempt", "category": "manual",
            "duration_seconds": 10, "request_id": "e-http-viewer",
        }, self.fx.viewer, expected=403)
        self.assertIn("权限", denied.get("error", ""))

    def test_other_tenant_isolated_and_measured_requires_evidence(self):
        self.request("POST", "toil_entry_add", {
            "service": "checkout", "task": "hq-only", "category": "measured",
            "duration_seconds": 60, "evidence": "run://http/hq",
            "request_id": "e-http-hq",
        }, self.fx.writer)
        other = self.request("GET", "toil_summary", {"window_days": 30},
                             self.fx.other)
        self.assertEqual(other["status"], "unknown")
        self.assertIsNone(other["manual_hours"])
        self.assertIsNone(other["measured_hours"])

        denied = self.request("POST", "toil_entry_add", {
            "service": "checkout", "task": "no-evidence", "category": "measured",
            "duration_seconds": 60, "request_id": "e-http-no-evidence",
        }, self.fx.writer, expected=400)
        self.assertIn("证据", denied.get("error", ""))


if __name__ == "__main__":
    unittest.main()
