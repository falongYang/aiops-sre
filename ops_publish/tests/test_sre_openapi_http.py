"""阶段39 开放 API —— 真实环回 HTTP 验收（仅模块自身打桩，中央接线由 lead 收口）。"""
import json
import unittest

import test_sre_integration as integration
from service import sre_openapi as openapi

NOW = 1_760_000_000.0
ROUTES = set(openapi.ACTIONS)


class OpenApiHttpTests(unittest.TestCase):
    def setUp(self):
        self.fx = integration.SREIntegrationTests("test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = openapi.OpenApiService(self.fx.pilot, platform=self.fx.platform, clock=lambda: NOW)

        def handle(method, action, tenant, user, payload, now=None):
            if action in ROUTES:
                try:
                    return self.svc.handle(method, action, tenant, user, payload, now)
                except openapi.OpenApiError as exc:
                    return exc.status, {"error": str(exc), "code": exc.code}
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
        import http.client
        import urllib.parse
        connection = http.client.HTTPConnection(*self.fx.server.server_address, timeout=5)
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

    def test_http_01_register_catalog_viewer_read_writer_write(self):
        reg = self.request("POST", "openapi_endpoint_register", {
            "path": "/api/v1/health", "permission": "sre_health:read"}, self.fx.writer)
        self.assertEqual(reg["status"], "ok")
        self.assertTrue(reg["read_only"])
        cat = self.request("GET", "openapi_catalog", {}, self.fx.viewer)
        self.assertEqual(cat["count"], 1)
        other = self.request("GET", "openapi_catalog", {}, self.fx.other)
        self.assertEqual(other["count"], 0)

    def test_http_02_unknown_receipt_permissions_and_anonymous(self):
        unknown = self.request("GET", "openapi_credential_check",
                               {"credential_id": "cred-absent"}, self.fx.viewer)
        self.assertEqual(unknown["status"], "unknown")
        self.request("POST", "openapi_endpoint_register",
                     {"path": "/api/v1/x", "permission": "sre_health:read"},
                     self.fx.viewer, expected=403)
        self.request("GET", "openapi_catalog", {}, None, expected=401)

    def test_http_03_idempotent_replay_and_credential_revocation(self):
        body = {"credential_id": "cred-h1", "version": 1, "request_id": "rot-h1"}
        a = self.request("POST", "openapi_credential_rotate", body, self.fx.writer)
        b = self.request("POST", "openapi_credential_rotate", dict(body), self.fx.writer)
        self.assertFalse(a["replayed"])
        self.assertTrue(b["replayed"])
        self.request("POST", "openapi_credential_revoke",
                     {"credential_id": "cred-h1"}, self.fx.writer)
        state = self.request("GET", "openapi_credential_check",
                             {"credential_id": "cred-h1"}, self.fx.viewer)
        self.assertEqual(state["status"], "revoked")


if __name__ == "__main__":
    unittest.main()
