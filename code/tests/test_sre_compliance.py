"""阶段38 合规与等保审计增强 —— 失败先行单测。

固定时钟 + 临时 SQLite；回源阶段25 Lifecycle 的哈希链/归档/删除/凭证记录，
本阶段只做只读复算与结论判定，不写回、不冒称真实等测评测。
"""
import unittest

import test_sre_budget as budget
from service import sre_compliance as compliance
from service.iam import IAM
from service.sre_lifecycle import Lifecycle, LifecycleError


class ComplianceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = budget.BudgetTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f = self.fixture.f
        self.pilot = self.f.pilot
        self.iam = IAM(self.f.repo)
        self.f.platform.iam = self.iam
        self.lc = Lifecycle(self.pilot)
        self.svc = compliance.ComplianceService(self.pilot, platform=self.f.platform,
                                                 clock=lambda: self.f.now)

    def handle(self, method, action, payload, user="admin", tenant="hq"):
        return self.svc.handle(method, action, tenant, user, payload, self.f.now)

    def _seed_clean_chain(self):
        self.lc.audit_append("hq", "lifecycle", "admin", "login", "u1", {}, self.f.now)
        self.lc.audit_append("hq", "lifecycle", "admin", "change", "u1", {"k": 1}, self.f.now)

    def _seed_evidence(self):
        self.pilot.put("hq", "deletion_tombstone", "req-1", {
            "request_id": "req-1", "kind": "deletion_request", "external": "x",
            "target_kind": "sample", "status": "tombstoned"}, "admin")
        self.pilot.put("hq", "deletion_request", "req-1", {
            "request_id": "req-1", "kind": "sample", "external": "x"}, "admin")

    def _seed_credential(self, rotate=True, cred_id="cred-1"):
        self.lc.register_credential("hq", {"credential_id": cred_id, "scope": "ci"},
                                    self.f.now, "admin")
        if rotate:
            self.lc.rotate_credential("hq", {"credential_id": cred_id,
                                             "request_id": "rot-" + cred_id},
                                      self.f.now, "admin")

    def _seed_archive(self):
        return self.lc.archive("hq", {"kind": "sample", "service": "checkout",
                                      "window": {"from": self.f.now - 100,
                                                 "to": self.f.now},
                                      "archive_id": "arc-1"}, self.f.now, "admin")

    def _audit_rows(self, module="sre_compliance"):
        return self.f.repo._q("SELECT * FROM audit WHERE module=? ORDER BY id", (module,))

    # ---------- 1. 哈希链逐条复算 ----------

    def test_verify_chain_intact_and_tampered_with_first_bad_seq(self):
        self._seed_clean_chain()
        result = self.svc.verify_chain("hq", "lifecycle")
        self.assertEqual(result["status"], "intact")
        self.assertEqual(result["checked_count"], 2)
        self.assertIsNone(result["first_bad_seq"])
        self.assertTrue(result["complete"])

        rows = self.pilot.rows("hq", "audit_event", None)
        target = sorted(rows, key=lambda r: r["seq"])[0]
        tampered = dict(target, detail={"k": 999})
        self.pilot.put("hq", "audit_event", "hq/lifecycle/change/%012d" % target["seq"],
                       tampered, "admin")
        result = self.svc.verify_chain("hq", "lifecycle")
        self.assertEqual(result["status"], "tampered")
        self.assertEqual(result["first_bad_seq"], target["seq"])
        self.assertTrue(result["checked_count"] >= 2)

    def test_verify_chain_unknown_when_no_events(self):
        result = self.svc.verify_chain("hq", "empty_scope")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["checked_count"], 0)
        self.assertIsNone(result["first_bad_seq"])

    def test_compliance_verify_reports_non_compliant_on_tampered_chain(self):
        self._seed_clean_chain()
        self._seed_evidence()
        self._seed_credential()
        self._seed_archive()
        clean = self.handle("POST", "compliance_verify", {"scope": "lifecycle"})
        self.assertEqual(clean["status"], "compliant")
        self.assertEqual(clean["checks"]["audit_chain"]["status"], "intact")
        self.assertGreaterEqual(clean["checked_count"], 2)
        self.assertIsNotNone(clean["compliance_conclusion"])

        rows = self.pilot.rows("hq", "audit_event", None)
        target = sorted(rows, key=lambda r: r["seq"])[0]
        self.pilot.put("hq", "audit_event", "hq/lifecycle/login/%012d" % target["seq"],
                       dict(target, detail={"k": 999}), "admin")
        bad = self.handle("POST", "compliance_verify", {"scope": "lifecycle"})
        self.assertEqual(bad["status"], "non_compliant")
        self.assertEqual(bad["chain_status"], "tampered")
        self.assertEqual(bad["first_bad_seq"], target["seq"])
        self.assertIsNone(bad["compliance_conclusion"])

    # ---------- 2. 删除不破坏必留证据 ----------

    def test_evidence_retection_detects_destroyed_protected_kind(self):
        self._seed_clean_chain()
        self._seed_evidence()
        self.pilot.put("hq", "evidence", "ev-1",
                       {"id": "ev-1", "code": "checkout", "deleted": True}, "admin")
        result = self.svc.check_evidence("hq", {}, self.f.now)
        self.assertEqual(result["status"], "tampered")
        self.assertTrue(any(item["kind"] == "evidence" for item in result["destroyed"]))
        overall = self.handle("POST", "compliance_verify", {"scope": "lifecycle"})
        self.assertEqual(overall["status"], "non_compliant")

    def test_evidence_retention_unknown_without_tombstone_evidence(self):
        self._seed_clean_chain()
        result = self.svc.check_evidence("hq", {}, self.f.now)
        self.assertEqual(result["status"], "unknown")
        self.assertIn("deletion_tombstone", result["missing"])
        overall = self.handle("POST", "compliance_verify", {"scope": "lifecycle"})
        self.assertEqual(overall["status"], "unknown")
        self.assertIsNone(overall["compliance_conclusion"])

    def test_evidence_retention_detects_missing_tombstone_for_deletion_request(self):
        self._seed_clean_chain()
        self.pilot.put("hq", "deletion_request", "req-2",
                       {"request_id": "req-2", "kind": "sample", "external": "y"}, "admin")
        result = self.svc.check_evidence("hq", {}, self.f.now)
        self.assertEqual(result["status"], "unknown")
        self.assertTrue(any(item["request_id"] == "req-2"
                            for item in result["missing_tombstones"]))

    # ---------- 3. 凭证轮换留痕 ----------

    def test_credential_rotation_old_version_revoked_and_upstream_invalid(self):
        self._seed_credential()
        result = self.svc.check_credentials("hq", {}, self.f.now)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["old_credentials_invalid"])
        self.assertEqual(result["credentials"][0]["versions"]["1"]["status"], "revoked")

    def test_credential_rotation_unknown_and_tampered(self):
        self.assertEqual(self.svc.check_credentials("hq", {}, self.f.now)["status"], "unknown")
        self._seed_credential(rotate=False)
        self.assertEqual(self.svc.check_credentials("hq", {}, self.f.now)["status"], "unknown")
        self._seed_credential(cred_id="cred-2")
        record = self.pilot.get("hq", "credential", "cred-2")
        versions = dict(record["versions"])
        versions["1"] = {"status": "active", "issued_at": self.f.now}
        self.pilot.put("hq", "credential", "cred-2", dict(record, versions=versions), "admin")
        result = self.svc.check_credentials("hq", {}, self.f.now)
        self.assertEqual(result["status"], "tampered")
        self.assertTrue(any("revoked" in issue or "active" in issue
                            for issue in result["issues"]))

    # ---------- 4. 归档恢复只读比对 ----------

    def test_verify_restore_is_read_only_and_detects_tampered_manifest(self):
        self._seed_archive()
        before = self.f.repo._q("SELECT id,data FROM ext_entities ORDER BY id")
        result = self.svc.verify_restore("hq", {"archive_id": "arc-1"}, self.f.now, "admin")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["valid"])
        self.assertEqual(result["expected"], result["actual"])
        self.assertEqual(result["restored"], [])
        after = self.f.repo._q("SELECT id,data FROM ext_entities ORDER BY id")
        self.assertEqual(before, after)

        record = self.pilot.get("hq", "archive", "arc-1")
        self.pilot.put("hq", "archive", "arc-1",
                       dict(record, manifest="0" * 64), "admin")
        result = self.svc.verify_restore("hq", {"archive_id": "arc-1"}, self.f.now, "admin")
        self.assertEqual(result["status"], "tampered")
        self.assertFalse(result["valid"])

    def test_verify_restore_unknown_for_missing_archive(self):
        result = self.svc.verify_restore("hq", {"archive_id": "missing"}, self.f.now, "admin")
        self.assertEqual(result["status"], "unknown")

    # ---------- 5/6. 结论、确定性、租户、权限、审计 ----------

    def test_overall_status_unknown_when_any_check_unknown(self):
        self._seed_clean_chain()
        self._seed_evidence()
        self._seed_archive()
        # 凭证缺项 → unknown
        result = self.handle("POST", "compliance_verify", {"scope": "lifecycle"})
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["compliance_conclusion"])

    def test_deterministic_and_tenant_isolated(self):
        self._seed_clean_chain()
        self._seed_evidence()
        self._seed_credential()
        self._seed_archive()
        first = self.handle("POST", "compliance_verify", {"scope": "lifecycle"})
        second = self.handle("POST", "compliance_verify", {"scope": "lifecycle"})
        self.assertEqual(first, second)
        other = self.handle("POST", "compliance_verify", {"scope": "lifecycle",
                                                           "tenant": "prov-a"},
                            tenant="prov-a")
        self.assertEqual(other["status"], "unknown")
        self.assertEqual(other["checks"]["audit_chain"]["checked_count"], 0)

    def test_permissions_identity_override_and_json_audit(self):
        # 读动作在 viewer（持 sre:*）下放行；写动作拒绝。
        report = self.handle("GET", "compliance_report", {})
        self.assertEqual(report["status"], "unknown")
        with self.assertRaises(compliance.ComplianceError) as ctx:
            self.handle("POST", "compliance_verify", {}, user="viewer_wang")
        self.assertEqual(ctx.exception.status, 403)

        # 载荷 user/tenant 不被采信，审计身份为会话身份。
        result = self.handle("POST", "compliance_verify",
                             {"scope": "lifecycle", "user": "spoofed", "tenant": "prov-a"})
        self.assertEqual(result["actor"], "admin")
        self.assertEqual(result["tenant"], "hq")
        audits = self._audit_rows()
        self.assertEqual(audits[-1]["username"], "admin")
        self.assertEqual(audits[-1]["tenant"], "hq")
        import json
        detail = json.loads(audits[-1]["detail"])
        self.assertEqual(detail["action"], "compliance_verify")
        self.assertIsInstance(audits[-1]["detail"], str)

        # iam None 失败关闭；未知动作 404。
        bare = compliance.ComplianceService(self.pilot, platform=object(), clock=lambda: self.f.now)
        with self.assertRaises(compliance.ComplianceError) as ctx:
            bare.handle("GET", "compliance_report", "hq", "admin", {})
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(compliance.ComplianceError) as ctx:
            self.handle("GET", "not_an_action", {})
        self.assertEqual(ctx.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
