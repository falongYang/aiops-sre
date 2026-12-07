"""Stage 26 unit tests — bounded queries, index plan, load model, CAS, report.

Only temporary SQLite is used. No MySQL/Prometheus/production/real-browser I/O.
"""
import os
import shutil
import tempfile
import unittest

from service import sre_performance as perf
from service.iam import IAM
from service.sre_pilot import Pilot

NOW = 1_760_000_000.0


class FakePilot:
    def __init__(self, rows):
        self._rows = list(rows)
        self.calls = []

    def rows(self, tenant, kind, service, since, until):
        self.calls.append((tenant, kind, service, since, until))
        return list(self._rows)


class PerformanceUnitTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        from service.db import Repo
        from service.ext import PlatformService
        self.repo = Repo("sqlite:///" + self.dir + "/perf.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW, sender=lambda _: "accepted")
        self.svc = perf.PerformanceService(self.pilot, platform=self.platform, clock=lambda: NOW)

    def test_bounded_rows_caps_and_flags_truncation(self):
        rows = [{"id": str(i)} for i in range(10)]
        pilot = FakePilot(rows)
        out, truncated = perf.bounded_rows(pilot, "hq", "sample", "checkout", limit=4)
        self.assertEqual(len(out), 4)
        self.assertTrue(truncated)
        self.assertEqual(pilot.calls, [("hq", "sample", "checkout", None, None)])

    def test_bounded_rows_no_truncation_and_max_limit(self):
        pilot = FakePilot([{"id": "1"}, {"id": "2"}])
        out, truncated = perf.bounded_rows(pilot, "hq", "sample", "checkout", limit=10, max_limit=2)
        self.assertEqual(len(out), 2)
        self.assertFalse(truncated)
        out2, truncated2 = perf.bounded_rows(pilot, "hq", "sample", "checkout", limit=10, max_limit=5)
        self.assertEqual(len(out2), 2)
        self.assertFalse(truncated2)

    def test_bounded_rows_rejects_bad_limits(self):
        pilot = FakePilot([])
        for bad in (0, -1, 1.5, perf.MAX_LIMIT + 1):
            with self.assertRaises(perf.PerformanceError):
                perf.bounded_rows(pilot, "hq", "sample", "checkout", limit=bad)
        with self.assertRaises(perf.PerformanceError):
            perf.bounded_rows(pilot, "hq", "sample", "checkout", limit=10, max_limit=0)

    def test_percentile_linear_interpolation_known_arrays(self):
        values = list(range(1, 101))
        report = perf.measure("hq", "checkout", samples=values,
                              target_p95_ms=95, target_p99_ms=99, now=NOW)
        self.assertEqual(report["p50_ms"], 50.5)
        self.assertEqual(report["p95_ms"], 95.05)
        self.assertEqual(report["p99_ms"], 99.01)
        self.assertEqual(report["sample_count"], 100)
        single = perf.measure("hq", "checkout", samples=[42],
                              target_p95_ms=1, target_p99_ms=1, now=NOW)
        self.assertEqual((single["p50_ms"], single["p95_ms"], single["p99_ms"]), (42.0, 42.0, 42.0))
        self.assertEqual(single["status"], "fail")

    def test_measure_operations_and_pass_fail(self):
        report = perf.measure("hq", "checkout",
                              samples=[("write", 10), ("read", 20), ("read", 30)],
                              target_p95_ms=28.9, target_p99_ms=28.9, now=NOW)
        self.assertEqual(report["distinct_operations"], ["read", "write"])
        self.assertEqual(report["distinct_operation_count"], 2)
        self.assertFalse(report["pass_p95"])
        self.assertEqual(report["status"], "fail")
        passing = perf.measure("hq", "checkout", samples=[1, 2, 3],
                               target_p95_ms=100, target_p99_ms=100, now=NOW)
        self.assertEqual(passing["status"], "ok")
        self.assertEqual(passing["environment"], "local-substitute")
        self.assertEqual(passing["hardware"], "unknown")
        self.assertEqual(passing["os"], "unknown")
        self.assertEqual(passing["data_volume"], "unknown")
        self.assertIn("真实环境", passing["environment_note"])

    def test_memory_cap_rejection(self):
        with self.assertRaises(perf.PerformanceError) as ctx:
            perf.measure("hq", "checkout", samples=[1] * (perf.MAX_SAMPLES + 1),
                         target_p95_ms=1, target_p99_ms=1, now=NOW)
        self.assertEqual(ctx.exception.code, "sample_limit_exceeded")
        self.assertEqual(ctx.exception.status, 400)

    def test_index_plan_structure(self):
        plan = perf.index_plan()
        names = {e["name"] for e in plan}
        self.assertEqual(len(plan), 3)
        self.assertIn("idx_perf_ext_entities_tenant_kind_name", names)
        self.assertIn("idx_perf_ext_events_tenant_ts", names)
        self.assertIn("idx_perf_audit_actor_ts", names)
        for entry in plan:
            self.assertTrue(entry["table"])
            self.assertTrue(entry["columns"])
            self.assertTrue(entry["query_path"])
            self.assertTrue(entry["reason"])
            self.assertIn("mysql_ddl", entry)
            self.assertIn("sqlite_ddl", entry)
        events = next(e for e in plan if e["table"] == "ext_events")
        self.assertEqual(events["sqlite_ddl"], None)
        self.assertEqual(events["local_table"], None)

    def test_apply_local_indexes_sqlite_only(self):
        result = perf.apply_local_indexes(self.repo)
        self.assertEqual(result["status"], "ok")
        applied = {a["name"] for a in result["applied"]}
        self.assertIn("idx_perf_ext_entities_tenant_kind_name", applied)
        self.assertIn("idx_perf_audit_actor_ts", applied)
        self.assertEqual(len(result["errors"]), 0)
        idx_rows = self.repo._q("SELECT name FROM sqlite_master WHERE type='index'")
        names = {r["name"] for r in idx_rows}
        self.assertIn("idx_perf_ext_entities_tenant_kind_name", names)
        self.assertIn("idx_perf_audit_actor_ts", names)
        again = perf.apply_local_indexes(self.repo)
        self.assertEqual(again["status"], "ok")
        denied = perf.apply_local_indexes(object())
        self.assertEqual(denied["status"], "unknown")
        self.assertTrue(denied["errors"])

    def test_cas_update_success_stale_conflict_replay(self):
        payload = {"value": 7, "request_id": "req-cas-1"}
        first = perf.cas_update(self.pilot, "hq", "perf_probe", "probe-1", payload,
                                "admin", expected_version=1, request_id="req-cas-1", now=NOW)
        self.assertEqual(first["status"], "ok")
        self.assertFalse(first["replayed"])
        self.assertEqual(first["version"], 2)
        with self.assertRaises(perf.PerformanceError) as ctx:
            perf.cas_update(self.pilot, "hq", "perf_probe", "probe-1",
                            {"value": 8, "request_id": "req-cas-2"}, "admin",
                            expected_version=1, request_id="req-cas-2", now=NOW)
        self.assertEqual(ctx.exception.code, "version_conflict")
        self.assertEqual(ctx.exception.details["current_version"], 2)
        replay = perf.cas_update(self.pilot, "hq", "perf_probe", "probe-1", payload,
                                 "admin", expected_version=2, request_id="req-cas-1", now=NOW)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["version"], 2)
        with self.assertRaises(perf.PerformanceError) as ctx2:
            perf.cas_update(self.pilot, "hq", "perf_probe", "probe-1",
                            {"value": 999}, "admin", expected_version=2,
                            request_id="req-cas-1", now=NOW)
        self.assertEqual(ctx2.exception.code, "idempotency_conflict")

    def test_report_combines_evidence_and_limitations(self):
        report = perf.report("hq", {
            "service": "checkout", "source": "local-sample", "sample_scale": "100",
            "samples": [10, 20, 30], "target_p95_ms": 100, "target_p99_ms": 100,
            "query_limit": 5,
        }, now=NOW, pilot=self.pilot)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["measurement"]["p95_ms"], 29.0)
        self.assertEqual(report["bounded_queries"]["status"], "ok")
        self.assertEqual(report["index_count"], 3)
        self.assertEqual(report["environment"], "local-substitute")
        self.assertGreaterEqual(len(report["limitations"]), 5)
        self.assertTrue(any("硬件" in line for line in report["limitations"]))
        unknown = perf.report("hq", {}, now=NOW, pilot=self.pilot)
        self.assertEqual(unknown["status"], "unknown")
        self.assertEqual(unknown["measurement"]["status"], "unknown")
        self.assertEqual(unknown["service"], "unknown")

    def test_service_permission_checks(self):
        admin = self.svc.handle("GET", "perf_index_plan", "hq", "admin", {}, NOW)
        self.assertEqual(admin["status"], "ok")
        with self.assertRaises(perf.PerformanceError) as ctx:
            self.svc.handle("POST", "perf_indexes_apply", "hq", "outsider", {}, NOW)
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(perf.PerformanceError):
            self.svc.handle("POST", "perf_unknown", "hq", "admin", {}, NOW)


if __name__ == "__main__":
    unittest.main()
