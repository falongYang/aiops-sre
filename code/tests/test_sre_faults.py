"""Stage 29 — 故障注入与发布回滚（本地替身）单元验收。

固定时钟 + 临时 SQLite；不执行真实断网/超时/重启/数据库中断/生产 I/O。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from service import sre_faults as faults
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

TENANT = "hq"
OTHER = "prov-a"
NOW = 1_760_000_000.0


class FaultTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/faults.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = faults.FaultService(self.pilot, platform=self.platform,
                                       clock=lambda: NOW)

    def call(self, action, tenant=TENANT, user="admin", method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload, NOW)

    def inject_payload(self, **extra):
        payload = {
            "scenario_id": "scn-1",
            "fault_type": "network_loss",
            "before_snapshot": {"service": {"count": 3, "fingerprint": "fp-before"}},
            "target_environment": "sandbox",
            "request_id": "rq-inject-1",
        }
        payload.update(extra)
        return payload

    def artifact(self, version=1, tenant=TENANT):
        entity = {
            "id": "artifact-1", "tenant": tenant, "kind": "artifact",
            "name": "checkout", "code": "checkout", "version": version,
            "status": "启用", "enabled": 1,
        }
        self.platform.save_entity(tenant, "artifact", entity, "tester")

    # ---------- inject ----------
    def test_inject_rejects_missing_before_snapshot(self):
        payload = self.inject_payload()
        payload.pop("before_snapshot")
        with self.assertRaises(faults.FaultError) as ctx:
            self.call("fault_inject", **payload)
        self.assertEqual(ctx.exception.code, "before_snapshot_required")

    def test_inject_production_without_target_is_external_blocker(self):
        with patch.dict(os.environ, {}, clear=True):
            result = self.call("fault_inject", **self.inject_payload(
                target_environment="production"))
        self.assertEqual(result["status"], "external_blocker")
        self.assertIs(result["executed"], False)
        self.assertEqual(result["environment"], "production")
        self.assertIn("OPS_SRE_FAULT_TARGETS", result["required_env"])
        self.assertEqual(result["limitations"], faults.LIMITATIONS)

    def test_inject_production_with_explicit_target_records_local_substitute(self):
        with patch.dict(os.environ, {faults.TARGET_ENV: "prod-checkout,prod-pay"}, clear=True):
            result = self.call("fault_inject", **self.inject_payload(
                target_environment="production", target="prod-checkout"))
        self.assertEqual(result["status"], "recorded")
        self.assertEqual(result["environment"], faults.LOCAL)
        self.assertIs(result["real_injection"], False)
        self.assertIs(result["executed"], False)

    def test_inject_is_idempotent_by_request_id(self):
        first = self.call("fault_inject", **self.inject_payload())
        second = self.call("fault_inject", **self.inject_payload())
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["version"], second["version"])
        self.assertEqual(self.svc.report(TENANT, {})["counts"]["experiments"], 1)

    # ---------- simulate ----------
    def test_simulate_duplicate_event_shows_duplicated_step_deterministically(self):
        payload = {
            "scenario_id": "sim-dup",
            "fault_type": "duplicate_event",
            "fault_at": 1,
            "target_environment": "sandbox",
            "operations": [
                {"id": "step-a", "duration_ms": 10},
                {"id": "step-b", "duration_ms": 20},
                {"id": "step-c", "duration_ms": 30},
            ],
        }
        first = self.call("fault_simulate", **payload)
        second = self.call("fault_simulate", **payload)
        statuses = [o["status"] for o in first["outcomes"]]
        self.assertEqual(statuses, ["succeeded", "succeeded", "duplicated", "succeeded"])
        self.assertEqual(first["duplicated_steps"], ["step-b"])
        self.assertEqual(first["outcomes"], second["outcomes"])
        self.assertEqual(first["environment"], faults.LOCAL)
        self.assertIs(first["deterministic"], True)
        self.assertIs(first["real_io"], False)

    def test_simulate_other_fault_types_mark_failed_step(self):
        payload = {
            "scenario_id": "sim-timeout",
            "fault_type": "timeout",
            "fault_at": 0,
            "operations": [{"id": "step-a", "duration_ms": 10}],
        }
        result = self.call("fault_simulate", **payload)
        self.assertEqual(result["outcomes"][0]["status"], "failed")
        self.assertEqual(result["outcomes"][0]["reason"], "timeout")
        self.assertEqual(result["duplicated_steps"], [])

    # ---------- compare ----------
    def test_compare_derives_no_leak_and_no_double_execution_from_evidence(self):
        payload = {
            "before_snapshot": {"service": {"count": 2, "fingerprint": "fp1"}},
            "after_snapshot": {"service": {"count": 2, "fingerprint": "fp1"}},
            "evidence": {"leak_signals": [], "event_ids": ["e1", "e2", "e3"]},
        }
        result = self.call("fault_compare", **payload)
        self.assertTrue(result["comparable"])
        self.assertEqual(result["diff"]["service"]["count_delta"], 0)
        self.assertIs(result["no_leak"], True)
        self.assertIs(result["no_double_execution"], True)
        self.assertEqual(result["duplicate_event_ids"], [])

    def test_compare_duplicate_event_ids_detected(self):
        payload = {
            "before_snapshot": {"service": {"count": 1}},
            "after_snapshot": {"service": {"count": 1}},
            "evidence": {"event_ids": ["e1", "e2", "e1"]},
        }
        result = self.call("fault_compare", **payload)
        self.assertIs(result["no_double_execution"], False)
        self.assertEqual(result["duplicate_event_ids"], ["e1"])

    def test_compare_missing_evidence_reports_unknown(self):
        result = self.call("fault_compare", before_snapshot={"service": {"count": 1}})
        self.assertFalse(result["comparable"])
        self.assertEqual(result["status"], faults.UNKNOWN)
        self.assertEqual(result["no_leak"], "unknown")
        self.assertEqual(result["no_double_execution"], "unknown")
        self.assertIsNone(result["diff"])

    # ---------- rollback ----------
    def _rollback_payload(self, **extra):
        payload = {
            "artifact_id": "artifact-1",
            "from_version": 1,
            "target_version": 2,
            "reason": "注入后健康检查异常，回退版本",
            "evidence_ref": "evidence://fault/rollback-1",
            "request_id": "rq-rollback-1",
            "expected_version": 1,
            "post_check": {"health": "healthy", "integrity": "intact"},
        }
        payload.update(extra)
        return payload

    def test_rollback_cas_success_and_stale_rejection(self):
        self.artifact(version=1)
        success = self.call("fault_rollback", **self._rollback_payload())
        self.assertEqual(success["status"], "rolled_back")
        self.assertEqual(success["post_check"]["health"], "healthy")
        self.assertEqual(success["post_check"]["integrity"], "intact")
        self.assertIs(success["post_check"]["verified_by_module"], False)
        self.assertEqual(
            self.platform.entity(TENANT, "artifact", "artifact-1")["version"], 2)
        # 第二次仍以 from_version=1 / expected_version=1，应被 CAS 拒绝。
        with self.assertRaises(faults.FaultError) as ctx:
            self.call("fault_rollback", **self._rollback_payload(
                request_id="rq-rollback-2"))
        self.assertEqual(ctx.exception.code, "version_conflict")
        self.assertEqual(ctx.exception.status, 409)

    def test_rollback_artifact_missing_rejected(self):
        with self.assertRaises(faults.FaultError) as ctx:
            self.call("fault_rollback", **self._rollback_payload())
        self.assertEqual(ctx.exception.code, "artifact_not_found")

    def test_rollback_production_without_target_is_blocker(self):
        self.artifact(version=1)
        with patch.dict(os.environ, {}, clear=True):
            result = self.call("fault_rollback", **self._rollback_payload(
                target_environment="production"))
        self.assertEqual(result["status"], "external_blocker")
        self.assertEqual(
            self.platform.entity(TENANT, "artifact", "artifact-1")["version"], 1)

    # ---------- report / isolation / permission ----------
    def test_report_aggregates_with_limitations(self):
        self.call("fault_inject", **self.inject_payload())
        self.call("fault_simulate", scenario_id="sim-report",
                  fault_type="restart", fault_at=0,
                  operations=[{"id": "s1"}])
        result = self.call("fault_report", method="GET")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["environment"], faults.LOCAL)
        self.assertEqual(result["counts"], {"experiments": 1,
                                            "simulations": 1, "rollbacks": 0})
        self.assertEqual(len(result["limitations"]), 4)
        self.assertTrue(any("未执行真实网络" in item for item in result["limitations"]))
        self.assertTrue(any("production" in item for item in result["limitations"]))

    def test_tenant_isolation(self):
        self.call("fault_inject", **self.inject_payload())
        other_report = self.call("fault_report", tenant=OTHER, method="GET")
        self.assertEqual(other_report["counts"]["experiments"], 0)
        self.call("fault_inject", tenant=OTHER, **self.inject_payload(
            scenario_id="scn-other", request_id="rq-other"))
        self.assertEqual(self.call("fault_report", tenant=OTHER,
                                   method="GET")["counts"]["experiments"], 1)
        self.assertEqual(self.call("fault_report", tenant=TENANT,
                                   method="GET")["counts"]["experiments"], 1)

    def test_viewer_cannot_write_but_can_read(self):
        with self.assertRaises(faults.FaultError) as ctx:
            self.call("fault_inject", user="viewer_wang", **self.inject_payload())
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)
        report = self.call("fault_report", method="GET", user="viewer_wang")
        self.assertEqual(report["status"], "ok")

    def test_invalid_fault_type_and_method_rejected(self):
        with self.assertRaises(faults.FaultError) as ctx:
            self.call("fault_inject", **self.inject_payload(fault_type="magical"))
        self.assertEqual(ctx.exception.code, "invalid_fault_type")
        with self.assertRaises(faults.FaultError) as ctx:
            self.call("fault_report", method="PUT")
        self.assertEqual(ctx.exception.code, "invalid_method")


if __name__ == "__main__":
    unittest.main()
