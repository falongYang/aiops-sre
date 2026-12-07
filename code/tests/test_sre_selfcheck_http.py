"""阶段40-A — 平台自检：真实环回 HTTP 验收。

仅本地临时 SQLite + ThreadingHTTPServer；实例级 patch platform.api_get/api_post
将自检动作派发到 SelfCheckService.handle，中央接线由 lead 统一完成。
"""
import http.client
import json
import unittest

import test_sre_integration as integration
from service import sre_selfcheck as sc

NOW = 1_760_000_000.0


class SelfCheckHTTPTests(unittest.TestCase):
    ACTIONS = set(sc.ACTIONS)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        self.svc = sc.SelfCheckService(self.fx.pilot, platform=self.fx.platform,
                                       clock=lambda: NOW)
        original_get = self.fx.platform.api_get
        original_post = self.fx.platform.api_post

        def api_get(path, qs, session):
            action = path[len("/api/ext/sre/pilot/"):] if path.startswith(
                "/api/ext/sre/pilot/") else None
            if action in self.ACTIONS:
                return 200, self.svc.handle("GET", action, session["tenant"],
                                            session["user"], dict(qs), now=NOW)
            return original_get(path, qs, session)

        def api_post(path, payload, session):
            action = path[len("/api/ext/sre/pilot/"):] if path.startswith(
                "/api/ext/sre/pilot/") else None
            if action in self.ACTIONS:
                return 200, self.svc.handle("POST", action, session["tenant"],
                                            session["user"], dict(payload or {}), now=NOW)
            return original_post(path, payload, session)

        self.fx.platform.api_get = api_get
        self.fx.platform.api_post = api_post
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
        connection = http.client.HTTPConnection(*self.fx.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        path = "/api/ext/sre/pilot/" + action
        connection.request(method, path, json.dumps(payload) if payload is not None else None,
                           headers)
        response = connection.getresponse()
        data = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, data)
        return data

    def test_http_run_report_and_permissions(self):
        result = self.request("POST", "selfcheck_run", {}, self.fx.writer)
        # 夹具未写入审计链/合规留痕 → 缺数据必须 unknown，不臆造 ok
        self.assertEqual(result["overall_status"], "unknown")
        self.assertIsNone(result["health_conclusion"])
        self.assertEqual(result["actor"], "admin")
        self.assertEqual([c["name"] for c in result["checks"]],
                         ["config", "dependencies", "permissions", "data_integrity"])
        integrity = next(c for c in result["checks"] if c["name"] == "data_integrity")
        self.assertEqual(integrity["status"], "unknown")
        report = self.request("GET", "selfcheck_report", None, self.fx.viewer)
        self.assertEqual(report["overall_status"], "unknown")
        self.assertIn("checks", report)
        self.assertIsNone(report["health_conclusion"])
        self.request("POST", "selfcheck_run", {}, self.fx.viewer, expected=403)
        self.request("POST", "selfcheck_run", {}, None, expected=401)

    def test_http_session_tenant_and_json_audit(self):
        other = self.request("POST", "selfcheck_run",
                             {"tenant_override": "hq"}, self.fx.other)
        self.assertEqual(other["tenant"], "prov-a")
        rows = self.fx.repo._q(
            "SELECT detail FROM audit WHERE action='selfcheck_run' ORDER BY id DESC LIMIT 1")
        self.assertTrue(rows)
        self.assertIsInstance(rows[0]["detail"], str)
        self.assertEqual(json.loads(rows[0]["detail"])["overall_status"], "unknown")


if __name__ == "__main__":
    unittest.main()
