"""Stage 34 — 知识库与 Runbook 智能推荐真实环回 HTTP 测试。

Mirror test_sre_toil_http.py: instance-level Pilot.handle patch routes
knowledge actions to KnowledgeService.handle. Central wiring is owned by lead
and untouched. Only local SQLite + loopback HTTP, no real network/production.
"""
import json
import unittest

try:
    import test_sre_integration as integration
except ImportError:
    from tests import test_sre_integration as integration

from service import sre_knowledge as kn

NOW = 1_796_400_000.0


class KnowledgeHTTPTests(unittest.TestCase):
    ROUTES = {"knowledge_recommend", "knowledge_sources", "knowledge_feedback"}

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        # fixture 把 iam 放在 api.APP 但 platform.iam 未设；补上供服务做细层权限判定。
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = kn.KnowledgeService(self.fx.pilot, platform=self.fx.platform,
                                       clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()
        self.seed()

    def seed(self):
        book = {
            "id": "restart", "version": 1, "name": "安全重启", "risk": "medium",
            "description": "checkout config drift 配置漂移恢复",
            "allowed_targets": ["checkout"], "approver_roles": ["sre-lead"],
            "steps": [{"id": "drain", "executor": "http_get", "timeout_seconds": 15,
                       "schema": {"url": {"type": "str", "required": True, "max_len": 120}}}],
        }
        self.fx.pilot.runbooks.register("hq", book, "admin")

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

    def test_recommend_from_registered_runbook_with_evidence_and_no_execution(self):
        result = self.request("POST", "knowledge_recommend", {
            "service": "checkout", "reason": "config drift 配置漂移导致 checkout 异常",
        }, self.fx.writer)
        self.assertEqual(result["status"], "recorded")
        self.assertTrue(result["recommendations"])
        rec = result["recommendations"][0]
        self.assertEqual(rec["evidence"]["kind"], "runbook")
        self.assertEqual(rec["evidence"]["id"], "restart")
        self.assertIn("similarity", rec)
        self.assertIn("total", rec["similarity"])
        self.assertIs(rec["reference_only"], True)
        self.assertIs(rec["executed"], False)
        self.assertEqual(rec["follow_up"]["execution_mode"], "dry_run")
        self.assertIs(rec["follow_up"]["external_writes"], False)

    def test_no_match_unknown_and_viewer_read_only_other_tenant_isolated(self):
        unknown = self.request("POST", "knowledge_recommend", {
            "service": "unknown-svc", "reason": "完全不相关的随机内容 zzzz",
        }, self.fx.writer)
        self.assertEqual(unknown["status"], "unknown")
        self.assertEqual(unknown["recommendations"], [])

        # 只读 viewer 可读 recommend（GET 经 coarse ext:read 门禁）。
        view = self.request("GET", "knowledge_recommend", {"service": "checkout"},
                            self.fx.viewer)
        self.assertIn(view["status"], ("recorded", "unknown"))

        # viewer 写 feedback 必须 403。
        denied = self.request("POST", "knowledge_feedback", {
            "ref": "rec-1", "useful": True, "request_id": "fb-viewer",
        }, self.fx.viewer, expected=403)
        self.assertIn("权限", denied.get("error", ""))

        # 其他租户看不到 hq 的 runbook。
        other = self.request("POST", "knowledge_recommend", {
            "service": "checkout", "reason": "config drift 配置漂移",
        }, self.fx.other)
        self.assertEqual(other["status"], "unknown")
        self.assertEqual(other["recommendations"], [])


if __name__ == "__main__":
    unittest.main()
