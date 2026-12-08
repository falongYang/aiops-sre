"""阶段37 — 联邦视图：真实环回 HTTP 验收。

仅本地临时 SQLite + 环回 HTTP，无网络/生产 I/O。参照 test_sre_change_risk_http.py：
实例级 patch Pilot.handle 将联邦动作路由到 FederationService.handle，
中央接线由 lead 统一完成，本测试不修改共享文件。
"""
import json
import unittest
import urllib.parse

import http.client

import test_sre_integration as integration
from service import sre_federation as fed

NOW = 1_760_000_000.0


class FederationHTTPTests(unittest.TestCase):
    ROUTES = set(fed.ACTIONS)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = fed.FederationService(self.fx.pilot, platform=self.fx.platform,
                                         clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                p = dict(payload)
                # ext.py 当前白名单不含 federation_id；测试用 scope 透传，
                # lead 中央接线后直接用 federation_id，此处兼容两种。
                if not p.get("federation_id") and p.get("scope"):
                    p["federation_id"] = p["scope"]
                return self.svc.handle(method, action, tenant, user, p)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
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

    def register_payload(self):
        return {"federation_id": "fed-http", "name": "跨区域联邦", "members": [
            {"member_id": "m-a", "source_tenant": "prov-a", "region": "cn-north",
             "reachable": True, "granted_permissions": ["sre:health:read"],
             "visible_tenants": ["hq"], "assets": [
                 {"asset_id": "svc-checkout", "name": "checkout",
                  "fingerprint": "fp-1", "required_permission": "sre:health:read"}]}]}

    def test_http_register_catalog_view_and_permissions(self):
        registered = self.request("POST", "federation_register",
                                  self.register_payload(), self.fx.writer)
        self.assertEqual(registered["status"], "ok")
        self.assertEqual(registered["actor"], "admin")

        catalog = self.request("GET", "federation_members",
                               {"scope": "fed-http"}, self.fx.viewer)
        self.assertEqual(catalog["filtered_count"], 0)
        self.assertEqual([m["member_id"] for m in catalog["members"]], ["m-a"])

        view = self.request("GET", "federation_view",
                            {"scope": "fed-http"}, self.fx.viewer)
        self.assertEqual(view["overall_status"], "ok")
        self.assertEqual([a["asset_id"] for a in view["assets"]], ["svc-checkout"])

        self.request("POST", "federation_register", self.register_payload(),
                     self.fx.viewer, expected=403)
        self.request("GET", "federation_view", {"scope": "fed-http"},
                     None, expected=401)
        other = self.request("GET", "federation_view",
                             {"scope": "fed-http"}, self.fx.other)
        self.assertEqual(other["overall_status"], "unknown")
        self.assertEqual(other["asset_count"], 0)

    def test_http_conflict_partial_and_audit(self):
        payload = self.register_payload()
        payload["members"].append(
            {"member_id": "m-b", "source_tenant": "prov-b", "region": "cn-east",
             "reachable": True, "granted_permissions": ["sre:health:read"],
             "visible_tenants": ["hq"], "assets": [
                 {"asset_id": "svc-checkout", "name": "checkout-dup",
                  "fingerprint": "fp-2", "required_permission": "sre:health:read"}]})
        before = self.fx.repo._q("SELECT COUNT(*) n FROM audit")[0]["n"]
        self.request("POST", "federation_register", payload, self.fx.writer)
        after = self.fx.repo._q("SELECT COUNT(*) n FROM audit")[0]["n"]
        # 模块写审计 + api._ext_dispatch 外层审计（中心接线后由 lead 统一归并）。
        self.assertEqual(after, before + 2)
        detail = self.fx.repo._q(
            "SELECT detail FROM audit WHERE action='federation_registered' "
            "ORDER BY id DESC LIMIT 1")[0]["detail"]
        self.assertIsInstance(detail, str)
        self.assertEqual(json.loads(detail)["federation_id"], "fed-http")

        view = self.request("GET", "federation_view",
                            {"scope": "fed-http"}, self.fx.writer)
        self.assertEqual(view["conflict_count"], 1)
        self.assertEqual(view["assets"][0]["status"], "conflict")


if __name__ == "__main__":
    unittest.main()
