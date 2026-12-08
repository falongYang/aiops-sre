"""阶段39 开放 API 与生态集成 —— 专项单测。"""
import json
import unittest

import test_sre_integration as integration
from service import sre_diagnostics as diag
from service import sre_openapi as openapi

NOW = 1_760_000_000.0


class OpenApiUnitTests(unittest.TestCase):
    def setUp(self):
        self.fx = integration.SREIntegrationTests("test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        self.fx.register()
        self.svc = openapi.OpenApiService(self.fx.pilot, platform=self.fx.platform, clock=lambda: NOW)

    def test_01_endpoint_register_read_only_default_and_catalog(self):
        out = self.svc.endpoint_register("hq", {
            "path": "/api/v1/sre/health", "method": "GET", "version": "v1",
            "permission": "sre_health:read", "scopes": ["tenant:read"]}, NOW, "admin")
        self.assertEqual(out["status"], "ok")
        self.assertTrue(out["read_only"])
        self.assertTrue(out["requires_explicit_grant"])
        cat = self.svc.catalog("hq", {}, NOW)
        self.assertEqual(cat["count"], 1)
        self.assertTrue(cat["items"][0]["read_only"])
        other = self.svc.catalog("prov-a", {}, NOW)
        self.assertEqual(other["count"], 0)

    def test_02_explain_unknown_without_fabrication(self):
        out = self.svc.explain("hq", {"key": "get:v1:/api/v1/absent"}, NOW)
        self.assertEqual(out["status"], "unknown")
        self.assertIn("未登记", out["reason"])

    def test_03_subscription_idempotent_replay_and_drift(self):
        p = {"service": "checkout", "url": "https://hooks.example.com/sre",
             "events": ["incident"], "request_id": "sub-1"}
        first = self.svc.webhook_subscribe("hq", p, NOW, "admin")
        self.assertFalse(first["replayed"])
        same = self.svc.webhook_subscribe("hq", dict(p, user="attacker"), NOW + 10, "admin")
        self.assertTrue(same["replayed"])
        self.assertEqual(same["subscription_id"], first["subscription_id"])
        with self.assertRaises(openapi.OpenApiError) as e:
            self.svc.webhook_subscribe("hq", dict(p, url="https://evil.example.com"), NOW, "admin")
        self.assertEqual(e.exception.code, "idempotency_conflict")
        self.assertEqual(e.exception.status, 409)

    def test_04_receipt_check_signature_and_source(self):
        sub = self.svc.webhook_subscribe("hq", {
            "service": "checkout", "url": "https://hooks.example.com/sre"}, NOW, "admin")
        sid = sub["subscription_id"]
        sig = "v1=" + "a" * 64
        missing = self.svc.webhook_receipt_check("hq", {
            "subscription_id": sid, "receipt_id": "r1", "signature": sig}, NOW)
        self.assertEqual(missing["status"], "unknown")
        self.assertEqual(missing["signature_reference"], "sre_notifications.receive")
        self.fx.pilot.put("hq", "openapi_receipt", "r1", {
            "delivery_id": "d1", "signature": sig, "status": "accepted", "created": NOW}, "admin")
        ok = self.svc.webhook_receipt_check("hq", {
            "subscription_id": sid, "receipt_id": "r1", "signature": sig}, NOW)
        self.assertEqual(ok["status"], "ok")
        bad = self.svc.webhook_receipt_check("hq", {
            "subscription_id": sid, "receipt_id": "r1", "signature": "v1=" + "b" * 64}, NOW)
        self.assertEqual(bad["status"], "invalid")

    def test_05_credential_rotation_revokes_old(self):
        rot = self.svc.credential_rotate("hq", {"credential_id": "cred-1", "version": 2}, NOW, "admin")
        self.assertEqual(rot["status"], "ok")
        active = self.svc.credential_check("hq", {"credential_id": "cred-1"}, NOW)
        self.assertEqual(active["status"], "ok")
        self.svc.credential_revoke("hq", {"credential_id": "cred-1"}, NOW, "admin")
        revoked = self.svc.credential_check("hq", {"credential_id": "cred-1"}, NOW)
        self.assertEqual(revoked["status"], "revoked")
        unknown = self.svc.credential_check("hq", {"credential_id": "cred-absent"}, NOW)
        self.assertEqual(unknown["status"], "unknown")

    def test_06_credential_idempotency(self):
        p = {"credential_id": "cred-2", "version": 3, "request_id": "rot-2"}
        a = self.svc.credential_rotate("hq", p, NOW, "admin")
        b = self.svc.credential_rotate("hq", dict(p), NOW + 5, "admin")
        self.assertTrue(b["replayed"])
        self.assertFalse(a["replayed"])

    def test_07_tenant_isolation_all_kinds(self):
        self.svc.endpoint_register("hq", {
            "path": "/api/v1/x", "permission": "sre_health:read"}, NOW, "admin")
        self.svc.webhook_subscribe("hq", {"service": "checkout",
                                          "url": "https://h.example.com/x"}, NOW, "admin")
        self.svc.credential_rotate("hq", {"credential_id": "cred-iso", "version": 1}, NOW, "admin")
        for action, payload in (
            ("openapi_catalog", {}),
            ("openapi_explain", {"key": "get:v1:/api/v1/x"}),
            ("openapi_credential_check", {"credential_id": "cred-iso"}),
        ):
            out = self.svc.handle("GET", action, "prov-a", "admin", payload, NOW)
            self.assertIn(out["status"], ("unknown", "ok"))
            if action == "openapi_catalog":
                self.assertEqual(out["count"], 0)
            if action == "openapi_credential_check":
                self.assertEqual(out["status"], "unknown")

    def test_08_redaction_and_audit_string(self):
        payload = {"path": "/api/v1/redact", "permission": "sre_health:read",
                   "api_key": "supersecret", "token": "srec.abc123"}
        out = self.svc.endpoint_register("hq", payload, NOW, "admin")
        blob = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("supersecret", blob)
        self.assertNotIn("srec.abc123", blob)
        row = self.fx.pilot.get("hq", "openapi_endpoint", "get:v1:/api/v1/redact")
        self.assertIsInstance(row["audit_detail"], str)
        self.assertNotIn("supersecret", row["audit_detail"])
        self.assertNotIn("srec.abc123", row["audit_detail"])

    def test_09_permissions_and_identity_override(self):
        with self.assertRaises(openapi.OpenApiError) as e:
            self.svc.handle("POST", "openapi_endpoint_register", "hq", "viewer_wang",
                            {"path": "/api/v1/x", "permission": "sre_health:read"}, NOW)
        self.assertEqual(e.exception.status, 403)
        bare = openapi.OpenApiService(self.fx.pilot, platform=type("P", (), {"iam": None})(),
                                      clock=lambda: NOW)
        with self.assertRaises(openapi.OpenApiError) as e2:
            bare.handle("GET", "openapi_catalog", "hq", "admin", {}, NOW)
        self.assertEqual(e2.exception.status, 403)
        p = {"path": "/api/v1/user", "permission": "sre_health:read", "user": "attacker"}
        out = self.svc.handle("POST", "openapi_endpoint_register", "hq", "admin", p, NOW)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(p["user"], "attacker")  # 不篡改调用方对象

    def test_10_explicit_grant_required(self):
        self.svc.endpoint_register("hq", {
            "path": "/api/v1/write", "method": "POST",
            "permission": "sre_source:configure"}, NOW, "admin")
        key = "post:v1:/api/v1/write"
        denied = self.svc.authorized_write("hq", {"key": key}, NOW, "admin")
        self.assertEqual(denied["status"], "denied")
        self.assertIn("只读", denied["reason"])
        row = self.fx.pilot.get("hq", "openapi_endpoint", key)
        row.update(read_only=False)
        self.fx.pilot.put("hq", "openapi_endpoint", key, row, "admin")
        granted = self.svc.authorized_write("hq", {"key": key, "grants": ["admin"]}, NOW, "admin")
        self.assertEqual(granted["status"], "ok")
        refused = self.svc.authorized_write("hq", {"key": key, "grants": ["viewer_wang"]}, NOW, "admin")
        self.assertEqual(refused["status"], "denied")

    def test_11_deterministic_and_unknown(self):
        p = {"path": "/api/v1/det", "permission": "sre_health:read"}
        a = self.svc.endpoint_register("hq", p, NOW, "admin")
        b = self.svc.explain("hq", {"key": "get:v1:/api/v1/det"}, NOW)
        self.assertEqual(a["status"], "ok")
        self.assertEqual(b["status"], "ok")
        self.assertEqual(diag.redact({"secret": "x"})["secret"], "[已脱敏]")


if __name__ == "__main__":
    unittest.main()
