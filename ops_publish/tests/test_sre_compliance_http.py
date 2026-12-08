"""阶段38 — 合规与等保审计增强：真实环回 HTTP 验收。

Mirror test_sre_change_risk_http.py: patch the fixture Pilot.handle at the
instance level so compliance actions dispatch to ComplianceService.handle.
Central wiring is owned by the lead and deliberately untouched. No real
network / production I/O — only a loopback HTTP server over temporary SQLite.
"""
import http.client
import json
import unittest
import urllib.parse

import test_sre_integration as integration
from service import sre_compliance as compliance
from service.sre_lifecycle import Lifecycle

NOW = 1_760_000_000.0


class ComplianceHTTPTests(unittest.TestCase):
    ROUTES = set(compliance.ACTIONS)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = compliance.ComplianceService(self.fx.pilot, platform=self.fx.platform,
                                                clock=lambda: NOW)
        self.lc = Lifecycle(self.fx.pilot)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload)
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

    def seed(self):
        self.lc.audit_append("hq", "lifecycle", "admin", "login", "u1", {}, NOW)
        self.fx.pilot.put("hq", "deletion_tombstone", "req-1", {
            "request_id": "req-1", "kind": "deletion_request", "external": "x",
            "target_kind": "sample", "status": "tombstoned"}, "admin")
        self.fx.pilot.put("hq", "deletion_request", "req-1", {
            "request_id": "req-1", "kind": "sample", "external": "x"}, "admin")
        self.lc.register_credential("hq", {"credential_id": "cred-1", "scope": "ci"},
                                    NOW, "admin")
        self.lc.rotate_credential("hq", {"credential_id": "cred-1",
                                         "request_id": "rot-1"}, NOW, "admin")
        self.lc.archive("hq", {"kind": "sample", "service": "checkout",
                               "window": {"from": NOW - 100, "to": NOW},
                               "archive_id": "arc-1"}, NOW, "admin")

    def test_verify_report_permissions_tenant_and_anonymous(self):
        self.seed()
        # Writer POST verify：四项留痕完整 → compliant。
        result = self.request("POST", "compliance_verify", {"scope": "lifecycle"},
                              self.fx.writer)
        self.assertEqual(result["status"], "compliant")
        self.assertEqual(result["checks"]["audit_chain"]["status"], "intact")
        self.assertIsNotNone(result["compliance_conclusion"])

        # Viewer GET report → 200；结论一致。
        report = self.request("GET", "compliance_report", {}, self.fx.viewer)
        self.assertEqual(report["status"], "compliant")
        self.assertEqual(report["report"]["status"], "compliant")

        # Viewer POST verify → 403；匿名 GET → 401。
        self.request("POST", "compliance_verify", {}, self.fx.viewer, expected=403)
        self.request("GET", "compliance_report", {}, None, expected=401)

        # 跨租户隔离：prov-a 无留痕记录 → unknown，且检查计数为 0。
        other = self.request("POST", "compliance_verify", {"scope": "lifecycle"},
                             self.fx.other)
        self.assertEqual(other["status"], "unknown")
        self.assertEqual(other["checks"]["audit_chain"]["checked_count"], 0)

    def test_reader_does_not_write_audit_and_writer_does(self):
        self.seed()
        before = self.fx.repo._q("SELECT id FROM audit WHERE module=? ORDER BY id",
                                 ("sre_compliance",))
        self.request("GET", "compliance_report", {}, self.fx.viewer)
        after = self.fx.repo._q("SELECT id FROM audit WHERE module=? ORDER BY id",
                                ("sre_compliance",))
        self.assertEqual(before, after, "读取操作不得写合规审计")

        self.request("POST", "compliance_verify", {"scope": "lifecycle"},
                     self.fx.writer)
        rows = self.fx.repo._q("SELECT * FROM audit WHERE module=? ORDER BY id",
                               ("sre_compliance",))
        self.assertEqual(len(rows), len(before) + 1)
        self.assertEqual(rows[-1]["username"], "admin")
        self.assertEqual(rows[-1]["tenant"], "hq")
        detail = json.loads(rows[-1]["detail"])
        self.assertEqual(detail["action"], "compliance_verify")
        self.assertIsInstance(rows[-1]["detail"], str)

    def test_tampered_chain_over_http_is_non_compliant(self):
        self.seed()
        rows = self.fx.pilot.rows("hq", "audit_event", None)
        target = sorted(rows, key=lambda r: r["seq"])[0]
        self.fx.pilot.put("hq", "audit_event",
                          "hq/lifecycle/login/%012d" % target["seq"],
                          dict(target, detail={"k": 999}), "admin")
        result = self.request("POST", "compliance_verify", {"scope": "lifecycle"},
                              self.fx.writer)
        self.assertEqual(result["status"], "non_compliant")
        self.assertEqual(result["first_bad_seq"], target["seq"])
        self.assertIsNone(result["compliance_conclusion"])


if __name__ == "__main__":
    unittest.main()
