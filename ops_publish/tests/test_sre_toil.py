"""Stage 22 — Toil 与可靠性改进：人工/实测分离、估算非事实、统一分母。

TDD first: this file is written before sre_toil.py exists.
All evidence is produced against a temporary SQLite database and a fixed clock;
no MySQL / Prometheus / vendor / production endpoint is contacted.
"""
import tempfile
import unittest

from service import sre_toil as toil
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

TENANT = "hq"
OTHER = "prov-a"
NOW = 1_760_000_000.0  # fixed clock
DAY = 86400.0


class ToilTests(unittest.TestCase):
    """Direct module tests: fixed clock + temporary SQLite, no external I/O."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/toil.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = toil.ToilService(self.pilot, platform=self.platform,
                                    clock=lambda: NOW)

    def call(self, action, tenant=TENANT, user="admin", method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload)

    def entry(self, task, category="manual", duration_seconds=3600, **extra):
        payload = {
            "service": "checkout", "task": task, "category": category,
            "duration_seconds": duration_seconds, "request_id": "e-" + task,
        }
        if category == "measured":
            payload["evidence"] = "run://ops/entry/" + task
        payload.update(extra)
        return self.call("toil_entry_add", **payload)

    def automation(self, name, category="measured", **extra):
        payload = {
            "service": "checkout", "name": name, "category": category,
            "request_id": "a-" + name,
        }
        if category == "measured":
            payload.update({"book": "restart", "version": 1,
                            "execution_id": "exec-" + name,
                            "before_seconds": 3600, "after_seconds": 1000,
                            "evidence": "run://ops/exec/" + name})
        payload.update(extra)
        return self.call("toil_automation_add", **payload)

    def seed_action(self, action_id, status="pending", completed_at=None,
                    due=None, owner="sre", tenant=TENANT):
        data = {
            "action_id": action_id, "service": "checkout", "owner": owner,
            "status": status, "completed_at": completed_at, "due": due,
            "action": "improve " + action_id,
        }
        self.pilot.put(tenant, "remediation_action", action_id, data, "tester")
        return data

    def summary(self, tenant=TENANT, **payload):
        return self.call("toil_summary", tenant=tenant, method="GET", **payload)

    # ---------- acceptance point 1: manual vs measured ----------
    def test_measured_entry_requires_evidence_manual_does_not(self):
        with self.assertRaises(toil.ToilError) as ctx:
            self.call("toil_entry_add", service="checkout", task="bad",
                      category="measured", duration_seconds=60,
                      request_id="bad-measured")
        self.assertEqual(ctx.exception.code, "evidence_required")
        manual = self.entry("m1", category="manual")
        self.assertEqual(manual["category"], "manual")
        self.assertIsNone(manual.get("evidence"))
        measured = self.entry("x1", category="measured", evidence="ref://x1")
        self.assertEqual(measured["category"], "measured")
        self.assertEqual(measured["evidence"], "ref://x1")

    def test_manual_vs_measured_hours_stored_and_summed_separately(self):
        self.entry("m1", category="manual", duration_seconds=3600)
        self.entry("m2", category="manual", duration_seconds=1800)
        self.entry("x1", category="measured", duration_seconds=7200)
        result = self.summary()
        self.assertAlmostEqual(result["manual_hours"], 1.5)
        self.assertAlmostEqual(result["measured_hours"], 2.0)
        self.assertNotAlmostEqual(result["manual_hours"], result["measured_hours"])

    # ---------- acceptance point 3: estimate is never a measured fact ----------
    def test_measured_savings_from_before_after_estimate_separate_and_labeled(self):
        self.automation("auto-1")  # 3600 -> 1000 => 2600 s measured
        self.automation("auto-2", category="manual",
                        estimated_savings_seconds=7200)  # estimate only
        result = self.summary()
        self.assertAlmostEqual(result["automation_measured_saved_hours"], 2600 / 3600)
        self.assertAlmostEqual(result["automation_estimated_saved_hours"], 7200 / 3600)
        self.assertIn("估算", result["estimate_label"])
        self.assertIn("非节省事实", result["estimate_label"])
        self.assertIs(result["estimate_is_fact"], False)
        with self.assertRaises(toil.ToilError) as ctx:
            self.automation("auto-bad", before_seconds=100, after_seconds=300)
        self.assertEqual(ctx.exception.code, "invalid_savings")

    def test_measured_automation_requires_both_values_and_evidence(self):
        with self.assertRaises(toil.ToilError) as ctx:
            self.call("toil_automation_add", service="checkout", name="nb",
                      category="measured", before_seconds=100,
                      request_id="a-nb")
        self.assertEqual(ctx.exception.code, "invalid_automation")
        with self.assertRaises(toil.ToilError) as ctx:
            self.call("toil_automation_add", service="checkout", name="ne",
                      category="measured", before_seconds=100, after_seconds=10,
                      request_id="a-ne")
        self.assertEqual(ctx.exception.code, "evidence_required")

    # ---------- acceptance point 2: one consistent denominator ----------
    def test_per_week_rate_uses_seven_day_denominator_for_any_window(self):
        self.entry("m1", category="manual", duration_seconds=60)
        self.entry("x1", category="measured", duration_seconds=60)
        r14 = self.summary(window_days=14)
        r30 = self.summary(window_days=30)
        self.assertEqual(r14["rate_denominator_days"], 14)
        self.assertEqual(r30["rate_denominator_days"], 30)
        self.assertEqual(r14["week_seconds"], 7 * DAY)
        self.assertEqual(r30["week_seconds"], 7 * DAY)
        self.assertAlmostEqual(r14["entry_rate_per_week"], 2 * 7 / 14)
        self.assertAlmostEqual(r30["entry_rate_per_week"], 2 * 7 / 30)
        self.assertAlmostEqual(r14["remediation_rate_per_week"], 0.0)

    # ---------- remediation trend from real rows ----------
    def test_remediation_trend_from_real_rows_and_unknown_when_empty(self):
        self.seed_action("A1", status="done", completed_at=NOW - 2 * DAY)
        self.seed_action("A2", status="done", completed_at=NOW - 9 * DAY)
        result = self.summary(window_days=30)
        trend = result["remediation_trend"]
        self.assertEqual(trend["status"], "recorded")
        self.assertEqual(sum(b["completed"] for b in trend["buckets"]), 2)
        self.assertTrue(all(b["week_seconds"] == 7 * DAY for b in trend["buckets"]))
        empty = self.summary(tenant=OTHER)
        self.assertEqual(empty["remediation_trend"]["status"], "unknown")
        self.assertEqual(empty["remediation_trend"]["buckets"], [])

    def test_responsibility_overdue_detection(self):
        self.seed_action("A1", status="pending", due=NOW - DAY, owner="alice")
        self.seed_action("A2", status="pending", due=NOW + DAY, owner="bob")
        self.seed_action("A3", status="done", due=NOW - 2 * DAY, owner="carol")
        result = self.summary()
        resp = result["responsibility"]
        self.assertEqual(resp["open"], 2)
        self.assertEqual(resp["overdue"], 1)
        self.assertEqual(resp["status"], "recorded")
        self.assertEqual(resp["items"][0]["owner"], "alice")
        self.assertTrue(resp["items"][0]["overdue"])

    # ---------- idempotency / CAS ----------
    def test_idempotency_replay_and_cas_version_conflict(self):
        first = self.entry("m1")
        self.assertEqual(first["version"], 1)
        replay = self.entry("m1")  # same request_id
        self.assertEqual(replay["id"], first["id"])
        self.assertEqual(replay["version"], 1)
        self.assertEqual(len(replay["history"]), 1)
        with self.assertRaises(toil.ToilError) as ctx:
            self.entry("m1", duration_seconds=99)  # same request_id, different body
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        with self.assertRaises(toil.ToilError) as ctx:
            self.call("toil_entry_add", service="checkout", task="m1",
                      category="manual", duration_seconds=60,
                      request_id="different", expected_version=99)
        self.assertEqual(ctx.exception.code, "version_conflict")

    # ---------- tenant isolation + snapshot ----------
    def test_tenant_isolation_and_snapshot_digest_stability(self):
        self.entry("m1", category="manual", duration_seconds=3600)
        other = self.summary(tenant=OTHER)
        self.assertEqual(other["status"], "unknown")
        self.assertIsNone(other["manual_hours"])
        snap1 = self.call("toil_snapshot", window_days=30)
        snap2 = self.call("toil_snapshot", window_days=30,
                          request_id="snap-2")
        self.assertEqual(snap1["digest"], snap2["digest"])
        self.assertEqual(len(snap1["digest"]), 64)
        self.assertEqual(snap1["summary"]["manual_hours"], 1.0)
        # 快照通过 Pilot.get 以 digest 派生的外部键持久化。
        snap_key = "snap-" + snap1["digest"][:32]
        self.assertIsNotNone(self.pilot.get(TENANT, "toil_snapshot", snap_key))

    # ---------- history / actor / ts and bad inputs ----------
    def test_write_records_actor_ts_history(self):
        row = self.entry("m1")
        self.assertEqual(row["actor"], "admin")
        self.assertIsInstance(row["ts"], float)
        self.assertEqual(row["history"][0]["action"], "toil_entry_add")
        self.assertEqual(row["history"][0]["actor"], "admin")

    def test_bad_inputs_rejected(self):
        bad_entries = [
            dict(service="checkout", task="bad space", category="manual",
                 duration_seconds=60),
            dict(service="checkout", task="ok", category="guess",
                 duration_seconds=60),
            dict(service="checkout", task="neg", category="manual",
                 duration_seconds=-1),
            dict(service="", task="svc", category="manual", duration_seconds=1),
        ]
        for index, payload in enumerate(bad_entries):
            with self.assertRaises(toil.ToilError, msg=str(index)):
                self.call("toil_entry_add", request_id="bad-%d" % index, **payload)
        for days in (0, -1, 400, "abc"):
            with self.assertRaises(toil.ToilError):
                self.summary(window_days=days)
        with self.assertRaises(toil.ToilError):
            self.call("unknown_action", {})

    def test_empty_summary_is_unknown_not_zero(self):
        result = self.summary()
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["source"], "missing")
        self.assertIsNone(result["manual_hours"])
        self.assertIsNone(result["measured_hours"])
        self.assertIsNone(result["automation_measured_saved_hours"])
        self.assertIsNone(result["entry_rate_per_week"])


if __name__ == "__main__":
    unittest.main()
