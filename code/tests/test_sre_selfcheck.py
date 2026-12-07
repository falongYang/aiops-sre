"""阶段40-A — 平台自检：专项单测（TDD 红灯先行）。

固定时钟 + 临时 SQLite；无真实网络/生产 I/O。自检只读，
唯一副作用是 selfcheck_run 的审计留痕。
"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_lifecycle import Lifecycle
from service.sre_compliance import ComplianceService
from service.sre_pilot import Pilot
from service import sre_selfcheck as sc

NOW = 1_760_000_000.0


class SelfCheckTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = "sqlite:///" + self.directory.name + "/selfcheck.db"
        self.repo = Repo(self.path)
        self.addCleanup(lambda: self.repo.conn.close())
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = sc.SelfCheckService(self.pilot, platform=self.platform,
                                       clock=lambda: NOW)
        self.chain = Lifecycle(self.pilot)
        self.chain.audit_append("hq", "lifecycle", "admin", "login", "u1", {}, NOW)
        self.pilot.handle("POST", "services", "hq", "admin",
                          {"service": "checkout", "name": "Checkout",
                           "owner": "payments", "primary": "day", "backup": "lead"})

    def call(self, action="selfcheck_run", tenant="hq", user="admin",
             method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload, now=NOW)

    def audits(self):
        return self.repo._q("SELECT * FROM audit ORDER BY id")

    @staticmethod
    def check(result, name):
        return next(c for c in result["checks"] if c["name"] == name)

    def test_run_returns_four_checks_with_shape_and_is_read_only(self):
        before = self.repo._q("SELECT * FROM ext_entities ORDER BY id")
        result = self.call()
        after = self.repo._q("SELECT * FROM ext_entities ORDER BY id")
        self.assertEqual(before, after)
        self.assertEqual(result["tenant"], "hq")
        self.assertEqual(result["actor"], "admin")
        self.assertFalse(result["auto_remediate"])
        self.assertEqual([c["name"] for c in result["checks"]],
                         ["config", "dependencies", "permissions", "data_integrity"])
        for c in result["checks"]:
            self.assertIn(c["status"], ("ok", "unknown", "failed"))
            self.assertTrue(set(("name", "status", "evidence", "source", "details")) <= set(c))
            self.assertIsInstance(c["evidence"], dict)
            self.assertIsInstance(c["source"], str)
            self.assertIsInstance(c["details"], list)
        self.assertIn(result["overall_status"], ("ok", "unknown", "failed"))

    def test_config_traces_clock_environment_and_ports_without_secrets(self):
        with patch.dict(os.environ, {"OPS_SRE_WEBHOOK_URL": "https://secret.invalid/hook",
                                     "OPS_SRE_EXEC_TARGETS": "prod-1"}):
            result = self.call()
        cfg = self.check(result, "config")
        self.assertEqual(cfg["evidence"]["clock"]["now"], NOW)
        self.assertEqual(cfg["evidence"]["environment"]["OPS_SRE_WEBHOOK_URL"], "set")
        self.assertNotIn("secret.invalid", json.dumps(result, ensure_ascii=False))
        self.assertIn("ports", cfg["evidence"])

    def test_config_failed_when_clock_breaks(self):
        with patch.object(self.svc, "clock", side_effect=RuntimeError("clock broken")):
            result = self.call()
        cfg = self.check(result, "config")
        self.assertEqual(cfg["status"], "failed")
        self.assertIn("clock broken", " ".join(cfg["details"]))
        self.assertEqual(result["overall_status"], "failed")

    def test_dependencies_probe_repo_and_modules(self):
        result = self.call()
        dep = self.check(result, "dependencies")
        self.assertEqual(dep["evidence"]["repo_probe"], "ok")
        self.assertIn("iam", dep["evidence"]["modules"])
        self.assertIn("lifecycle", dep["evidence"]["modules"])
        self.assertIn("compliance", dep["evidence"]["modules"])

    def test_dependency_failure_is_failed_and_locatable(self):
        with patch.object(self.repo, "_q", side_effect=RuntimeError("db down")):
            result = self.call()
        dep = self.check(result, "dependencies")
        self.assertEqual(dep["status"], "failed")
        self.assertIn("db down", " ".join(dep["details"]))
        self.assertEqual(result["overall_status"], "failed")

    def test_permissions_probe_detects_ineffective_gate(self):
        result = self.call()
        perm = self.check(result, "permissions")
        self.assertEqual(perm["status"], "ok")
        self.assertFalse(perm["evidence"]["probe_user_write_allowed"])
        original = self.iam.check

        def permissive(user, need):
            if user == "__selfcheck_probe__":
                return True
            return original(user, need)

        with patch.object(self.iam, "check", side_effect=permissive):
            result = self.call()
        perm = self.check(result, "permissions")
        self.assertEqual(perm["status"], "failed")
        self.assertIn("probe_user_write_allowed", " ".join(perm["details"]))
        self.assertEqual(result["overall_status"], "failed")

    def test_data_integrity_reuses_chain_and_compliance(self):
        result = self.call()
        di = self.check(result, "data_integrity")
        self.assertTrue(di["evidence"]["pilot_rows"]["ok"])
        self.assertIn("audit_chain", di["evidence"])
        self.assertIn("compliance", di["evidence"])
        self.assertIn("service.sre_lifecycle", di["source"])
        self.assertIn("service.sre_compliance", di["source"])

    def test_data_integrity_failed_when_chain_tampered(self):
        with patch.object(Lifecycle, "verify_chain",
                          return_value={"scope": "lifecycle", "count": 1,
                                        "tail_seq": 1, "head": None, "complete": False,
                                        "issues": [{"seq": 1, "reason": "hash_mismatch"}]}), \
             patch.object(ComplianceService, "compliance_verify",
                          return_value={"status": "non_compliant", "first_bad_seq": 1}):
            result = self.call()
        di = self.check(result, "data_integrity")
        self.assertEqual(di["status"], "failed")
        self.assertIn("hash_mismatch", json.dumps(di, ensure_ascii=False))
        self.assertEqual(result["overall_status"], "failed")

    def test_missing_data_is_unknown_not_healthy(self):
        with patch.object(self.svc, "check_data_integrity",
                          return_value={"name": "data_integrity", "status": "unknown",
                                        "evidence": {"pilot_rows": {"ok": True}},
                                        "source": "test", "details": ["缺数据"]}), \
             patch.object(self.svc, "check_config",
                          return_value={"name": "config", "status": "ok",
                                        "evidence": {}, "source": "test", "details": []}), \
             patch.object(self.svc, "check_dependencies",
                          return_value={"name": "dependencies", "status": "ok",
                                        "evidence": {}, "source": "test", "details": []}), \
             patch.object(self.svc, "check_permissions",
                          return_value={"name": "permissions", "status": "ok",
                                        "evidence": {}, "source": "test", "details": []}):
            result = self.call()
        self.assertEqual(result["overall_status"], "unknown")
        self.assertIsNone(result["health_conclusion"])

    def test_overall_status_priority_and_all_ok_path(self):
        def checked(name, status):
            return {"name": name, "status": status, "evidence": {},
                    "source": "test", "details": []}

        names = ("config", "dependencies", "permissions", "data_integrity")
        with patch.object(self.svc, "check_config", return_value=checked("config", "failed")), \
             patch.object(self.svc, "check_dependencies", return_value=checked("dependencies", "unknown")), \
             patch.object(self.svc, "check_permissions", return_value=checked("permissions", "ok")), \
             patch.object(self.svc, "check_data_integrity", return_value=checked("data_integrity", "ok")):
            self.assertEqual(self.call()["overall_status"], "failed")
        with patch.object(self.svc, "check_config", return_value=checked("config", "ok")), \
             patch.object(self.svc, "check_dependencies", return_value=checked("dependencies", "unknown")), \
             patch.object(self.svc, "check_permissions", return_value=checked("permissions", "ok")), \
             patch.object(self.svc, "check_data_integrity", return_value=checked("data_integrity", "ok")):
            self.assertEqual(self.call()["overall_status"], "unknown")
        with patch.object(self.svc, "check_config", return_value=checked("config", "ok")), \
             patch.object(self.svc, "check_dependencies", return_value=checked("dependencies", "ok")), \
             patch.object(self.svc, "check_permissions", return_value=checked("permissions", "ok")), \
             patch.object(self.svc, "check_data_integrity", return_value=checked("data_integrity", "ok")):
            result = self.call()
        self.assertEqual(result["overall_status"], "ok")
        self.assertEqual(result["health_conclusion"], "配置、依赖、权限与数据完整性四项均通过自检")

    def test_audit_detail_is_json_string_and_identity_override_ignored(self):
        before = len(self.audits())
        result = self.call(user="admin", tenant_override="prov-a", user_override="fake")
        after = self.audits()
        self.assertEqual(len(after), before + 1)
        self.assertEqual(result["actor"], "admin")
        row = after[-1]
        self.assertEqual(row["action"], "selfcheck_run")
        self.assertEqual(row["module"], "sre_selfcheck")
        self.assertEqual(row["tenant"], "hq")
        self.assertEqual(json.loads(row["detail"])["overall_status"], result["overall_status"])

    def test_session_tenant_not_payload_tenant(self):
        result = self.call(tenant="hq", tenant_override="prov-a")
        self.assertEqual(result["tenant"], "hq")
        self.assertNotIn("prov-a", json.dumps(result, ensure_ascii=False))

    def test_deterministic_recompute(self):
        first = self.call()
        second = self.call()
        self.assertEqual(first, second)

    def test_report_action_has_no_audit_and_read_permission(self):
        before = len(self.audits())
        viewer = self.call(action="selfcheck_report", method="GET", user="viewer_wang")
        admin = self.call(action="selfcheck_report", method="GET", user="admin")
        self.assertEqual(len(self.audits()), before)
        self.assertEqual(viewer["overall_status"], admin["overall_status"])
        self.assertEqual(viewer["actor"], "viewer_wang")

    def test_permissions_and_fail_closed_iam(self):
        with self.assertRaises(sc.SelfCheckError) as ctx:
            self.call(user="viewer_wang")
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(sc.SelfCheckError) as ctx:
            self.call(method="GET")
        self.assertEqual(ctx.exception.code, "invalid_method")
        with self.assertRaises(sc.SelfCheckError) as ctx:
            self.call(action="unknown_action", method="GET")
        self.assertEqual(ctx.exception.code, "unknown_action")
        self.assertEqual(ctx.exception.status, 404)
        self.platform.iam = None
        with self.assertRaises(sc.SelfCheckError) as ctx:
            self.call(action="selfcheck_report", method="GET")
        self.assertEqual(ctx.exception.code, "permission_denied")


if __name__ == "__main__":
    unittest.main()
