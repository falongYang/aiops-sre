"""Stage 27 真机演练计划/证据记录：自包含单元测试。

本环境无真实主机/容器/MySQL；所有测试均断言 external_blocker / unknown /
local-substitute 口径，绝不断言真机演练通过。
"""

import json
import unittest

import test_sre_integration as integration

import service.sre_drill as drill

NOW = 1_760_000_000.0
ENV = {"os": "Ubuntu 22.04", "version": "1.0.0", "host": "node-1", "mysql_version": "8.0.36"}
STEPS = [
    {"step": "install", "command": "bash install.sh", "expected_checks": ["exit=0"], "timeout_seconds": 60},
    {"step": "upgrade", "command": "bash upgrade.sh", "expected_checks": ["exit=0"], "timeout_seconds": 60},
    {"step": "stop_start", "command": "systemctl restart sre", "expected_checks": ["healthy"], "timeout_seconds": 30},
    {"step": "recovery", "command": "bash restore.sh", "expected_checks": ["rows>0"], "timeout_seconds": 120},
]


class DrillUnitTests(unittest.TestCase):
    def setUp(self):
        self.fx = integration.SREIntegrationTests("test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self._grant_drill_roles()
        # IAM 在初始化时缓存用户/角色，重新加载使新授予的角色生效。
        import service.iam as iam_mod
        self.fx.iam = iam_mod.IAM(self.fx.repo)
        self.fx.platform.iam = self.fx.iam
        self.fx.register()
        self.svc = drill.DrillService(self.fx.pilot, platform=self.fx.platform, clock=lambda: NOW)

    def _grant_drill_roles(self):
        """按任务口径注入细粒度权限：admin 的 '*' 天然满足；viewer 仅读。"""
        for name, perms in (("drill_writer", ["sre_source:configure", "sre_health:read"]),
                            ("drill_viewer", ["sre_health:read"])):
            self.fx.repo.save_role(name, perms)
        for username, role in (("admin", "drill_writer"), ("viewer_wang", "drill_viewer")):
            row = self.fx.repo.get_user(username)
            roles = json.loads(row["roles"])
            if role not in roles:
                roles.append(role)
            self.fx.repo.save_user(username, row["password"], row["tenant"], roles)

    def test_01_plan_without_environment_is_external_blocker(self):
        out = self.svc.plan("hq", {"plan_id": "p-missing", "user": "admin", "steps": STEPS}, NOW)
        self.assertEqual(out["status"], "external_blocker")
        self.assertEqual(out["blockers"], ["os", "version", "host", "mysql_version"])
        self.assertIn("external_blocker", out["plan"]["status"])

    def test_02_plan_with_incomplete_environment_lists_missing_fields(self):
        out = self.svc.plan("hq", {"plan_id": "p-partial", "user": "admin",
                                  "environment": {"os": "Ubuntu", "version": "1"}, "steps": STEPS}, NOW)
        self.assertEqual(out["blockers"], ["host", "mysql_version"])

    def test_03_plan_with_complete_environment_is_ok(self):
        out = self.svc.plan("hq", {"plan_id": "p-full", "user": "admin",
                                  "environment": ENV, "steps": STEPS}, NOW)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["blockers"], [])
        self.assertEqual(len(out["plan"]["steps"]), 4)
        self.assertTrue(out["plan"]["fingerprint"])

    def test_04_record_validation_bad_times_duration_missing_evidence(self):
        base = {"record_id": "r-bad", "user": "admin", "environment": ENV,
                "started_at": 100, "finished_at": 99, "log_ref": "log://1",
                "recovery_point": "rp-1", "recovery_duration_seconds": 1, "result": "success"}
        with self.assertRaises(drill.DrillError):
            self.svc.record("hq", base, NOW)
        with self.assertRaises(drill.DrillError):
            self.svc.record("hq", dict(base, record_id="r-neg", finished_at=200,
                                       recovery_duration_seconds=-1), NOW)
        with self.assertRaises(drill.DrillError):
            self.svc.record("hq", dict(base, record_id="r-miss", log_ref="", finished_at=200), NOW)

    def test_05_record_never_claims_real_drill(self):
        out = self.svc.record("hq", {"record_id": "r-local", "user": "admin",
                                    "environment": ENV, "started_at": 100, "finished_at": 160,
                                    "log_ref": "log://1", "recovery_point": "rp-1",
                                    "recovery_duration_seconds": 60, "result": "success"}, NOW)
        self.assertEqual(out["status"], "unknown")
        self.assertEqual(out["record"]["mode"], "local-substitute")
        self.assertIsNone(out["record"]["measured_recovery_duration_seconds"])
        self.assertEqual(out["record"]["derived_duration_seconds"], 60)

    def test_06_record_idempotent_replay_by_request_id(self):
        payload = {"record_id": "r-replay", "request_id": "req-1", "user": "admin",
                   "environment": ENV, "started_at": 100, "finished_at": 130,
                   "log_ref": "log://2", "recovery_point": "rp-2",
                   "recovery_duration_seconds": 30, "result": "success"}
        first = self.svc.record("hq", payload, NOW)
        again = self.svc.record("hq", payload, NOW + 100)
        self.assertFalse(first["idempotent"])
        self.assertTrue(again["idempotent"])
        self.assertEqual(first["record"]["fingerprint"], again["record"]["fingerprint"])
        with self.assertRaises(drill.DrillError) as ctx:
            self.svc.record("hq", dict(payload, log_ref="log://changed"), NOW + 200)
        self.assertEqual(ctx.exception.status, 409)

    def test_07_snapshot_fingerprint_deterministic(self):
        entries = [{"entity_kind": "slo", "entity_id": "a", "fingerprint": "f1"},
                   {"entity_kind": "deployment", "entity_id": "b", "fingerprint": "f2"}]
        a = self.svc.snapshot("hq", {"snapshot_id": "s-a", "user": "admin", "side": "before",
                                    "entries": list(reversed(entries))}, NOW)
        b = self.svc.snapshot("hq", {"snapshot_id": "s-b", "user": "admin", "side": "after",
                                    "entries": entries}, NOW)
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        self.assertEqual(a["entry_count"], 2)

    def test_08_verify_identical_and_diff(self):
        entries = [{"entity_kind": "slo", "entity_id": "a", "fingerprint": "f1"}]
        self.svc.snapshot("hq", {"snapshot_id": "s1", "user": "admin", "side": "before", "entries": entries}, NOW)
        self.svc.snapshot("hq", {"snapshot_id": "s2", "user": "admin", "side": "after", "entries": entries}, NOW)
        same = self.svc.verify("hq", {"verify_id": "v1", "user": "admin",
                                     "before_snapshot_id": "s1", "after_snapshot_id": "s2"}, NOW)
        self.assertTrue(same["identical"])
        self.assertEqual(same["diff"], [])
        self.svc.snapshot("hq", {"snapshot_id": "s3", "user": "admin", "side": "after",
                                "entries": [{"entity_kind": "slo", "entity_id": "a", "fingerprint": "changed"}]}, NOW)
        diff = self.svc.verify("hq", {"verify_id": "v2", "user": "admin",
                                     "before_snapshot_id": "s1", "after_snapshot_id": "s3"}, NOW)
        self.assertFalse(diff["identical"])
        self.assertEqual(len(diff["diff"]), 1)

    def test_09_report_limitations_environment_status_and_tenant_isolation(self):
        self.svc.plan("hq", {"plan_id": "p-hq", "user": "admin", "environment": ENV, "steps": STEPS}, NOW)
        report = self.svc.report("hq", {"user": "admin"}, NOW)
        self.assertEqual(report["environment_status"], "external_blocker")
        self.assertFalse(report["real_machine_drill_executed"])
        self.assertTrue(any("MySQL" in x for x in report["limitations"]))
        self.assertEqual(report["counts"]["plans"], 1)
        other = self.svc.report("prov-a", {"user": "admin"}, NOW)
        self.assertEqual(other["counts"]["plans"], 0)

    def test_10_permission_and_handle_dispatch(self):
        with self.assertRaises(drill.DrillError) as ctx:
            self.svc.plan("hq", {"plan_id": "p-x", "user": "viewer_wang"}, NOW)
        self.assertEqual(ctx.exception.status, 403)
        out = self.svc.handle("POST", "drill_plan", "hq", "admin",
                              {"plan_id": "p-handle", "steps": STEPS}, NOW)
        self.assertEqual(out["status"], "external_blocker")
        rep = self.svc.handle("GET", "drill_report", "hq", "viewer_wang", {}, NOW)
        self.assertEqual(rep["environment_status"], "external_blocker")
        with self.assertRaises(drill.DrillError):
            self.svc.handle("POST", "unknown", "hq", "admin", {}, NOW)


if __name__ == "__main__":
    unittest.main(verbosity=2)
