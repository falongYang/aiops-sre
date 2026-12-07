"""Stage 40-B — 智能运维助手真实环回 HTTP 测试。

Mirror test_sre_knowledge_http.py: instance-level Pilot.handle patch routes
assistant actions to AssistantService.handle. Central wiring owned by lead.
Only local SQLite + loopback HTTP, no real network/production.
"""
import json
import unittest

try:
    import test_sre_integration as integration
except ImportError:
    from tests import test_sre_integration as integration

from service import sre_assistant as sa

NOW = 1_800_000_000.0


class AssistantHTTPTests(unittest.TestCase):
    ROUTES = {"assistant_ask", "assistant_sources"}

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = sa.AssistantService(self.fx.pilot, platform=self.fx.platform,
                                       clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()
        self.seed()

    def seed(self):
        self.fx.pilot.put("hq", "incident", "inc-http", {
            "code": "inc-http", "ref": "INC-HTTP", "service": "checkout",
            "state": "已关闭", "severity": "P1", "summary": "配置漂移导致超时",
        }, "admin")
        self.fx.pilot.put("hq", "postmortem", "pm-INC-HTTP", {
            "ref": "pm-INC-HTTP", "incident_ref": "INC-HTTP", "service": "checkout",
            "fields": {"root_cause": {"value": "配置漂移导致接口超时",
                                      "status": "recorded", "source": "postmortem"}},
        }, "admin")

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

    def test_answer_with_evidence_reference_only(self):
        result = self.request("POST", "assistant_ask", {
            "question": "checkout 配置漂移 超时",
        }, self.fx.writer)
        self.assertEqual(result["status"], "recorded")
        self.assertTrue(result["answer"])
        self.assertTrue(result["evidence"])
        for fact in result["facts"]:
            ev = fact["evidence"]
            self.assertEqual(ev["tenant"], "hq")
            self.assertIn(ev["source"], ("service", "incident", "postmortem",
                                         "report_snapshot", "remediation_action",
                                         "knowledge"))
            self.assertIs(fact["executed"], False)
        self.assertIs(result["follow_up"]["executed"], False)
        self.assertIs(result["follow_up"]["external_writes"], False)

    def test_no_evidence_unknown_viewer_read_only_tenant_isolated(self):
        unknown = self.request("POST", "assistant_ask", {
            "question": "完全无关 zzzz qqqq",
        }, self.fx.writer)
        self.assertEqual(unknown["status"], "unknown")
        self.assertIsNone(unknown["answer"])
        self.assertEqual(unknown["evidence"], [])

        # 只读 viewer 可读（GET 经 coarse ext:read 门禁）。
        view = self.request("GET", "assistant_sources", None, self.fx.viewer)
        self.assertIn(view["status"], ("recorded", "unknown"))

        # 助手自身不提供任何写动作：契约层断言（WRITE_ACTIONS 为空、
        # ACTIONS 全为只读），并直接对自己的服务实例验证——不经中央 dispatch，
        # 不依赖/不触碰中央已接线的 knowledge_feedback 等写动作的状态。
        self.assertEqual(sa.WRITE_ACTIONS, ())
        self.assertTrue(set(sa.ACTIONS) <= set(sa.READ_ACTIONS))
        with self.assertRaises(sa.AssistantError) as caught:
            self.svc.handle("POST", "knowledge_feedback", "hq", "admin",
                            {"ref": "x", "useful": True})
        self.assertEqual(caught.exception.status, 404)

        # 其他租户看不到 hq 的 INC-HTTP 证据。
        other = self.request("POST", "assistant_ask", {
            "question": "checkout 配置漂移",
        }, self.fx.other)
        refs = [f["evidence"]["ref"] for f in other["facts"]]
        self.assertNotIn("INC-HTTP", refs)
        self.assertNotIn("pm-INC-HTTP", refs)


if __name__ == "__main__":
    unittest.main()
