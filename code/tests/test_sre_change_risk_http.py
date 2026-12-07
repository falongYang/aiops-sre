"""阶段33 — 变更风险评分：真实环回 HTTP 验收。

Mirror test_sre_faults_http.py: patch the fixture Pilot.handle at the instance
level so risk actions dispatch to ChangeRiskService.handle. Central wiring is
owned by the lead and deliberately untouched. No real network / production I/O
— only a loopback HTTP server over temporary SQLite.
"""
import json
import unittest

import test_sre_integration as integration
from service import sre_change_risk as risk

NOW = 1_760_000_000.0


class ChangeRiskHTTPTests(unittest.TestCase):
    ROUTES = set(risk.ACTIONS)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = risk.ChangeRiskService(self.fx.pilot, platform=self.fx.platform,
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

    def seed_service(self):
        row = {"id": "svc-hq-checkout", "tenant": "hq", "kind": "service",
               "code": "checkout", "name": "checkout", "dependencies": ["auth", "db"],
               "lifecycle": "active", "catalog_revision": 1, "created": NOW - 100}
        self.fx.platform.save_entity("hq", "pilot_service", row, "tester")

    def test_score_explain_report_permissions_tenant_and_anonymous(self):
        self.seed_service()
        # Writer POST score：服务在册、但缺交付/整改/快照因子 → status=scored，缺因子 unknown 不计入。
        scored = self.request("POST", "risk_score", {"service": "checkout"},
                              self.fx.writer)
        self.assertEqual(scored["status"], "scored")
        self.assertEqual(scored["action"], "analysis_only")
        self.assertEqual(scored["admission_gate"], "stage16_release_gate")
        self.assertIsNone(scored["admission_decision"])
        unknown = [f["key"] for f in scored["factors"] if f["status"] == "unknown"]
        self.assertEqual(len(unknown), 3)
        self.assertTrue(all(key not in scored["included_factors"] for key in unknown))

        # Viewer GET explain → 200；公式与缺数据因子可追溯。
        explained = self.request("GET", "risk_explain", {"service": "checkout"},
                                 self.fx.viewer)
        self.assertEqual(explained["status"], "ok")
        self.assertEqual(len(explained["formula"]["factors"]), 4)
        self.assertEqual(explained["score"], scored["score"])

        # Viewer GET report → 200；服务因有拓扑因子整体 scored，但其余三因子 unknown 不计入。
        reported = self.request("GET", "risk_report", {}, self.fx.viewer)
        self.assertEqual(reported["status"], "ok")
        self.assertEqual(reported["counts"]["scored"], 1)
        self.assertEqual(len(reported["items"][0]["excluded_factors"]), 3)

        # Viewer POST score → 403；匿名 GET → 401；租户隔离（prov-a 无服务）。
        self.request("POST", "risk_score", {"service": "checkout"},
                     self.fx.viewer, expected=403)
        self.request("GET", "risk_report", {}, None, expected=401)
        other = self.request("GET", "risk_report", {}, self.fx.other)
        self.assertEqual(other["service_count"], 0)

    def test_deterministic_over_http(self):
        self.seed_service()
        first = self.request("POST", "risk_score", {"service": "checkout"},
                             self.fx.writer)
        second = self.request("POST", "risk_score", {"service": "checkout"},
                              self.fx.writer)
        self.assertEqual(first["score"], second["score"])
        self.assertEqual(first["factors"], second["factors"])


if __name__ == "__main__":
    unittest.main()
