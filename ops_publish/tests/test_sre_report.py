"""阶段24：SRE 报告与快照 —— 失败先行单元测试 + 固定时钟/临时 SQLite。

验收映射：
- 历史月份不补造      -> test_historical_month_no_fabrication
- 同快照导出一致      -> test_export_byte_identical / test_snapshot_digest_stability
- 字段脱敏            -> test_export_redacts_secrets
- 证据与统计口径追踪  -> test_generate_aggregates_real_records_with_evidence
- 权限 / 幂等 / CAS / 租户隔离 / 坏输入 覆盖其余测试。
"""
import base64
import hashlib
import json
import tempfile
import unittest

from service import sre_report as r
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

NOW = 1_760_000_000.0
YEAR, MONTH = 2025, 10


def _month_ts(year, month, day=15, hour=12):
    import datetime as dt
    return dt.datetime(year, month, day, hour, tzinfo=dt.timezone.utc).timestamp()


TARGET_TS = _month_ts(YEAR, MONTH)
PRIOR_TS = _month_ts(YEAR, MONTH - 1)


class ReportServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/report.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW, sender=lambda p: "accepted")
        self.platform.sre_pilot = self.pilot
        self.service = r.ReportService(self.pilot, platform=self.platform, clock=lambda: NOW)
        # 管理员拥有 "*"，只读访客仅有 "sre:*"（不匹配 sre_report:export）。
        self.admin = self.iam.sessions.create("admin", "hq")
        self.viewer = self.iam.sessions.create("viewer_wang", "hq")
        self.other = self.iam.sessions.create("admin", "prov-a")
        self.pilot.put("hq", "service", "checkout",
                       {"code": "checkout", "name": "Checkout", "status": "启用"}, "admin")

    # ---------- helpers ----------

    def _seed_real_records(self):
        """当月真实记录 + 上月记录（用于验证月份隔离）。"""
        self.pilot.put("hq", "incident", "inc-1", {
            "code": "inc-1", "ref": "INC-1", "service": "checkout",
            "state": "已关闭", "severity": "P1", "created": TARGET_TS,
            "password": "super-secret-value",  # 敏感字段，导出须脱敏
        }, "admin")
        self.pilot.put("hq", "incident", "inc-2", {
            "code": "inc-2", "ref": "INC-2", "service": "checkout",
            "state": "处理中", "severity": "P2", "created": TARGET_TS,
            "actions": [{
                "action_id": "a1", "owner": "day", "action": "修复",
                "due": TARGET_TS + 3600, "completed_at": TARGET_TS + 1800,
                "created_at": TARGET_TS,
            }, {
                "action_id": "a2", "owner": "lead", "action": "复盘",
                "due": NOW - 100, "created_at": TARGET_TS,
            }],
        }, "admin")
        self.pilot.put("hq", "pilot_ci_delivery", "d1", {
            "code": "d1", "ref": "CI-1", "service": "checkout",
            "status": "success", "result": "success", "created": TARGET_TS,
        }, "admin")
        self.pilot.put("hq", "pilot_ci_delivery", "d2", {
            "code": "d2", "ref": "CI-2", "service": "checkout",
            "status": "failed", "result": "failure", "created": TARGET_TS,
        }, "admin")
        self.pilot.put("hq", "pilot_remediation_action", "rem-1", {
            "code": "rem-1", "ref": "REM-1", "service": "checkout",
            "completed_at": TARGET_TS + 1800, "due": TARGET_TS + 3600,
            "created": TARGET_TS,
        }, "admin")
        # 上月记录：不应进入目标月报告。
        self.pilot.put("hq", "incident", "old-1", {
            "code": "old-1", "ref": "OLD-1", "service": "checkout",
            "state": "已关闭", "severity": "P3", "created": PRIOR_TS,
        }, "admin")

    def _generate(self, year=YEAR, month=MONTH, user="admin", **extra):
        payload = {"year": year, "month": month}
        payload.update(extra)
        return self.service.handle("POST", "report_generate", "hq", user, payload)

    def _save(self, report, user="admin", **extra):
        payload = {"report": report, "snapshot_id": "snap-test-1"}
        payload.update(extra)
        return self.service.handle("POST", "report_snapshot_save", "hq", user, payload)

    # ---------- acceptance tests ----------

    def test_generate_aggregates_real_records_with_evidence(self):
        self._seed_real_records()
        report = self._generate()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["record_count"], 5)  # 2 incident + 2 delivery + 1 remediation
        incidents = report["metrics"]["incidents"]
        self.assertEqual(incidents["value"], 2)
        self.assertEqual(incidents["status"], "ok")
        refs = {e["ref"] for e in incidents["evidence"]}
        self.assertEqual(refs, {"INC-1", "INC-2"})
        self.assertEqual(incidents["details"]["by_severity"].get("P1"), 1)
        # 交付变更失败率分母可追踪。
        delivery = report["metrics"]["delivery"]
        self.assertAlmostEqual(delivery["value"], 0.5)
        self.assertEqual(delivery["denominator_value"], 2)
        self.assertEqual(delivery["denominator_window"]["label"], report["window"]["label"])
        self.assertEqual(len(delivery["evidence"]), 2)
        # 整改 done/overdue 可追踪。
        remediation = report["metrics"]["remediation"]
        self.assertEqual(remediation["details"]["done"], 2)
        self.assertEqual(remediation["details"]["overdue"], 1)
        # 上月记录未进入本月。
        all_refs = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("OLD-1", all_refs)

    def test_historical_month_no_fabrication(self):
        # 目标月没有任何源记录。
        report = self._generate(2022, 3)
        self.assertEqual(report["status"], "empty")
        self.assertEqual(report["record_count"], 0)
        for name, metric in report["metrics"].items():
            self.assertIsNone(metric["value"], name)
            self.assertIn(metric["status"], ("empty", "unknown"), name)
            self.assertEqual(metric["source"], "missing", name)
            self.assertEqual(metric["evidence"], [], name)

    def test_snapshot_digest_stability(self):
        self._seed_real_records()
        report = self._generate()
        snap1 = self._save(report, request_id="snap-req-1")
        snap2 = self._save(report, request_id="snap-req-2")
        self.assertEqual(snap1["digest"], snap2["digest"])
        self.assertEqual(snap1["canonical_base64"], snap2["canonical_base64"])
        self.assertEqual(snap1["version"], 1)
        # volatile generated_at 不进入规范化内容。
        report2 = dict(report)
        report2["generated_at"] = NOW + 99999
        snap3 = self._save(report2, request_id="snap-req-3")
        self.assertEqual(snap1["digest"], snap3["digest"])
        # get 后回算 digest 仍一致。
        fetched = self.service.handle("GET", "report_snapshot_get", "hq", "admin",
                                      {"snapshot_id": "snap-test-1"})
        self.assertTrue(fetched["digest_valid"])
        stored = base64.b64decode(fetched["canonical_base64"])
        self.assertEqual(hashlib.sha256(stored).hexdigest(), fetched["digest"])

    def test_export_byte_identical(self):
        self._seed_real_records()
        report = self._generate()
        self._save(report, request_id="snap-req")
        e1 = self.service.handle("POST", "report_export", "hq", "admin",
                                 {"snapshot_id": "snap-test-1"})
        e2 = self.service.handle("POST", "report_export", "hq", "admin",
                                 {"snapshot_id": "snap-test-1"})
        self.assertEqual(e1["bytes_base64"], e2["bytes_base64"])
        self.assertEqual(e1["digest"], e2["digest"])
        self.assertEqual(e1["byte_count"], e2["byte_count"])
        raw = base64.b64decode(e1["bytes_base64"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), e1["digest"])

    def test_export_redacts_secrets(self):
        self._seed_real_records()
        report = self._generate()
        self._save(report, request_id="snap-req")
        result = self.service.handle("POST", "report_export", "hq", "admin",
                                     {"snapshot_id": "snap-test-1"})
        raw = base64.b64decode(result["bytes_base64"]).decode("utf-8")
        self.assertIn("[已脱敏]", raw)
        self.assertNotIn("super-secret-value", raw)
        # 敏感键的值必须被替换为脱敏标记。
        self.assertIn('"password":"[已脱敏]"', raw)

    def test_export_redacts_bearer_and_jwt_values(self):
        self.pilot.put("hq", "incident", "inc-jwt", {
            "code": "inc-jwt", "ref": "INC-JWT", "service": "checkout",
            "state": "处理中", "severity": "P2", "created": TARGET_TS,
            "authorization": "Bearer abcdefghijklmnop",
            "detail": "token=eyJhbGciOiJIUzI1NiJ9.abcdefghijklmnopqrstuvwxyz",
            "endpoint": "https://srec.example.com/alert",
        }, "admin")
        report = self._generate()
        self._save(report, request_id="snap-req")
        result = self.service.handle("POST", "report_export", "hq", "admin",
                                     {"snapshot_id": "snap-test-1"})
        raw = base64.b64decode(result["bytes_base64"]).decode("utf-8")
        self.assertNotIn("Bearer abcdefghijklmnop", raw)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", raw)
        self.assertNotIn("srec.example.com", raw)
        self.assertIn("[已脱敏]", raw)

    def test_export_permission_viewer_denied_admin_ok(self):
        self._seed_real_records()
        report = self._generate()
        self._save(report, request_id="snap-req")
        with self.assertRaises(r.ReportError) as ctx:
            self.service.handle("POST", "report_export", "hq", "viewer_wang",
                                {"snapshot_id": "snap-test-1"})
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)
        # 给只读访客角色显式授权 sre_report:export。
        self.repo.save_role("viewer-with-export", ["sre:*", "sre_report:export"])
        self.repo.save_user("viewer_wang", "unused", "hq", ["viewer-with-export"])
        self.iam._load()
        ok = self.service.handle("POST", "report_export", "hq", "viewer_wang",
                                 {"snapshot_id": "snap-test-1"})
        self.assertEqual(ok["snapshot_id"], "snap-test-1")

    def test_idempotency_and_cas_on_snapshot_save(self):
        self._seed_real_records()
        report = self._generate()
        first = self._save(report, request_id="req-1")
        self.assertEqual(first["version"], 1)
        # 同 request_id 重放 -> 幂等，返回同一版本与摘要。
        replay = self._save(report, request_id="req-1")
        self.assertEqual(replay["version"], 1)
        self.assertEqual(replay["digest"], first["digest"])
        # 同 request_id 不同载荷 -> idempotency_conflict。
        altered = dict(report)
        altered["record_count"] = 999
        with self.assertRaises(r.ReportError) as ctx:
            self._save(altered, request_id="req-1")
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        # CAS：expected_version 错误 -> version_conflict。
        with self.assertRaises(r.ReportError) as ctx:
            self._save(report, request_id="req-2", expected_version=99)
        self.assertEqual(ctx.exception.code, "version_conflict")
        # 正确 CAS -> version 递增。
        updated = self._save(report, request_id="req-2", expected_version=1)
        self.assertEqual(updated["version"], 2)

    def test_tenant_isolation_get_and_export(self):
        self._seed_real_records()
        report = self._generate()
        self._save(report, request_id="snap-req")
        with self.assertRaises(r.ReportError) as ctx:
            self.service.handle("GET", "report_snapshot_get", "prov-a", "admin",
                                {"snapshot_id": "snap-test-1"})
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(r.ReportError) as ctx:
            self.service.handle("POST", "report_export", "prov-a", "admin",
                                {"snapshot_id": "snap-test-1"})
        self.assertEqual(ctx.exception.code, "snapshot_not_found")

    def test_bad_inputs_rejected(self):
        with self.assertRaises(r.ReportError) as ctx:
            self._generate(2025, 13)
        self.assertEqual(ctx.exception.code, "bad_period")
        with self.assertRaises(r.ReportError) as ctx:
            self._generate("not-a-year", 1)
        self.assertEqual(ctx.exception.code, "bad_period")
        with self.assertRaises(r.ReportError) as ctx:
            self.service.handle("GET", "report_snapshot_get", "hq", "admin", {})
        self.assertEqual(ctx.exception.code, "missing_snapshot_id")
        with self.assertRaises(r.ReportError) as ctx:
            self.service.handle("POST", "no_such_action", "hq", "admin", {})
        self.assertEqual(ctx.exception.code, "unknown_action")
        with self.assertRaises(r.ReportError) as ctx:
            self.service.handle("POST", "report_snapshot_save", "hq", "admin", {})
        self.assertEqual(ctx.exception.code, "missing_report")

    def test_snapshots_list(self):
        self._seed_real_records()
        self._save(self._generate(), request_id="snap-req")
        result = self.service.handle("GET", "report_snapshots_list", "hq", "admin", {})
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["snapshots"][0]["snapshot_id"], "snap-test-1")
        self.assertEqual(result["snapshots"][0]["period"], "%04d-%02d" % (YEAR, MONTH))

    def test_export_rejects_tampered_snapshot(self):
        self._seed_real_records()
        snap = self._save(self._generate(), request_id="snap-req")
        row = self.pilot.get("hq", "report_snapshot", "snap-test-1")
        row["digest"] = "0" * 64
        self.pilot.put("hq", "report_snapshot", "snap-test-1", row, "admin")
        with self.assertRaises(r.ReportError) as ctx:
            self.service.handle("POST", "report_export", "hq", "admin",
                                {"snapshot_id": "snap-test-1"})
        self.assertEqual(ctx.exception.code, "digest_mismatch")


if __name__ == "__main__":
    unittest.main()
