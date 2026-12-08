"""阶段36 混沌工程编排单元验收。

固定时钟 + 临时 SQLite；执行器为注入替身（默认无害）；沙箱优先、生产外部
阻塞、双人审批、停止条件触发回滚、快照可比性、全程审计、租户隔离。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from service import sre_chaos as chaos
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

TENANT = "hq"
OTHER = "prov-a"
NOW = 1_760_000_000.0
BEFORE = {"orders": {"count": 100, "fingerprint": "fp-before"}}


class ChaosTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/chaos.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = chaos.ChaosService(self.pilot, platform=self.platform,
                                      clock=lambda: NOW)

    def call(self, action, tenant=TENANT, user="admin", method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload, NOW)

    def seed_template(self, template_id="tpl-1", category="failure_injection",
                      conditions=None, tenant=TENANT, user="admin"):
        payload = {"template_id": template_id, "category": category,
                   "fault_type": "network_loss",
                   "steps": [{"id": "inject", "timeout_seconds": 30},
                             {"id": "verify", "timeout_seconds": 10}],
                   "before_snapshot": BEFORE}
        if conditions is not None:
            payload["stop_conditions"] = conditions
        return self.call("chaos_template", tenant=tenant, user=user, **payload)

    def test_template_destructive_requires_two_approvers_flag(self):
        result = self.seed_template()
        self.assertEqual(result["status"], "template_ready")
        self.assertEqual(result["required_approvers"], 2)
        self.assertEqual(result["category"], "failure_injection")
        self.assertEqual(len(result["steps"]), 2)
        read_only = self.call("chaos_template", template_id="tpl-ro",
                              category="read_only_probe")
        self.assertEqual(read_only["required_approvers"], 0)

    def test_approval_rejects_self_approval(self):
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_approve", scenario_id="scn-1", approver="alice",
                      requester="alice")
        self.assertEqual(ctx.exception.code, "self_approval")
        self.assertEqual(ctx.exception.status, 403)

    def test_execute_destructive_without_two_approvers_rejected(self):
        self.seed_template()
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_execute", scenario_id="scn-1", template_id="tpl-1",
                      requester="alice", approvals=["bob"],
                      before_snapshot=BEFORE)
        self.assertEqual(ctx.exception.code, "approval_required")
        self.assertEqual(ctx.exception.status, 409)

    def test_execute_self_approval_via_approvals_rejected(self):
        self.seed_template(category="read_only_probe")
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_execute", scenario_id="scn-2", template_id="tpl-1",
                      requester="alice", approvals=["alice"],
                      before_snapshot=BEFORE)
        self.assertEqual(ctx.exception.code, "self_approval")

    def test_production_without_configured_target_is_external_blocker(self):
        self.seed_template()
        with patch.dict(os.environ, {}, clear=True):
            result = self.call("chaos_execute", scenario_id="scn-prod",
                               template_id="tpl-1", target_environment="production",
                               requester="alice", approvals=["bob", "carol"],
                               before_snapshot=BEFORE)
        self.assertEqual(result["status"], "external_blocker")
        self.assertFalse(result["executed"])
        self.assertFalse(result["real_injection"])
        self.assertEqual(result["environment"], "production")
        self.assertEqual(result["required_env"], chaos.TARGET_ENV)
        self.assertTrue(result["limitations"])

    def test_production_with_configured_target_still_local_substitute(self):
        self.seed_template()
        seen = []
        self.svc.executor = lambda phase, ctx, now=None: (
            seen.append((phase, ctx["scenario_id"])) or
            {"status": "ok", "phase": phase, "environment": "local-substitute"})
        with patch.dict(os.environ, {chaos.TARGET_ENV: "prod-checkout,prod-pay"}, clear=True):
            result = self.call("chaos_execute", scenario_id="scn-prod-ok",
                               template_id="tpl-1", target_environment="production",
                               target="prod-checkout", requester="alice",
                               approvals=["bob", "carol"], before_snapshot=BEFORE,
                               after_snapshot={"orders": {"count": 100,
                                                          "fingerprint": "fp-before"}})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["environment"], chaos.LOCAL)
        self.assertFalse(result["real_injection"])
        self.assertEqual([p for p, _ in seen], ["inject", "inject"])
        self.assertTrue(result["comparison"]["comparable"])

    def test_sandbox_execute_deterministic_with_injected_executor(self):
        self.seed_template(category="read_only_probe")
        calls = []

        def executor(phase, context, now=None):
            calls.append((phase, context.get("step")))
            return {"status": "ok", "phase": phase, "environment": "local-substitute"}

        self.svc.executor = executor
        self.seed_template(template_id="tpl-ro", category="read_only_probe")
        first = self.call("chaos_execute", scenario_id="scn-det", template_id="tpl-ro",
                          requester="alice", before_snapshot=BEFORE)
        second = self.call("chaos_execute", scenario_id="scn-det", template_id="tpl-ro",
                           requester="alice", before_snapshot=BEFORE,
                           request_id="rq-det")
        self.assertEqual(first["status"], "completed")
        self.assertEqual(first["step_results"], second["step_results"])
        self.assertEqual([p for p, _ in calls], ["inject", "inject", "inject", "inject"])
        self.assertFalse(first["real_injection"])

    def test_stop_condition_triggers_rollback(self):
        self.seed_template(conditions=[{"metric": "error_rate", "op": ">",
                                        "threshold": 5.0}])
        phases = []

        def executor(phase, context, now=None):
            phases.append(phase)
            if phase == "inject":
                return {"status": "ok", "observation": {"error_rate": 9.0}}
            return {"status": "ok", "phase": "rollback"}

        self.svc.executor = executor
        result = self.call("chaos_execute", scenario_id="scn-stop", template_id="tpl-1",
                           requester="alice", approvals=["bob", "carol"],
                           before_snapshot=BEFORE)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["triggered_stop_conditions"][0]["metric"], "error_rate")
        self.assertEqual(result["rollback_status"], "completed")
        self.assertEqual(phases.count("rollback"), 2)  # 两个已完成步骤均回滚
        self.assertIsNone(result["escalation"])

    def test_partial_rollback_failure_escalates(self):
        self.seed_template(conditions=[{"metric": "latency_ms", "op": ">=",
                                        "threshold": 100}])
        mode = {"n": 0}

        def executor(phase, context, now=None):
            if phase == "inject":
                return {"status": "ok", "observation": {"latency_ms": 120}}
            mode["n"] += 1
            if mode["n"] == 1:
                return {"status": "failed", "error": "rollback refused"}
            return {"status": "ok"}

        self.svc.executor = executor
        result = self.call("chaos_execute", scenario_id="scn-rb-fail",
                           template_id="tpl-1", requester="alice",
                           approvals=["bob", "carol"], before_snapshot=BEFORE)
        self.assertEqual(result["status"], "rollback_failed")
        self.assertEqual(result["rollback_status"], "rollback_failed")
        self.assertEqual(result["escalation"], "manual_intervention_required")

    def test_comparison_only_with_complete_snapshots(self):
        self.seed_template(category="read_only_probe")
        self.seed_template(template_id="tpl-ro", category="read_only_probe")
        missing = self.call("chaos_execute", scenario_id="scn-missing",
                            template_id="tpl-ro", requester="alice",
                            before_snapshot=BEFORE, after_snapshot=None)
        self.assertFalse(missing["comparison"]["comparable"])
        self.assertEqual(missing["comparison"]["status"], "unknown")
        self.assertIsNone(missing["comparison"]["conclusion"])
        self.assertEqual(missing["comparison"]["no_leak"], "unknown")
        full = self.call("chaos_execute", scenario_id="scn-full",
                         template_id="tpl-ro", requester="alice",
                         before_snapshot=BEFORE,
                         after_snapshot={"orders": {"count": 101,
                                                    "fingerprint": "fp-after"}},
                         evidence={"event_ids": ["a", "b", "a"]})
        self.assertTrue(full["comparison"]["comparable"])
        self.assertEqual(full["comparison"]["diff"]["orders"]["count_delta"], 1)
        self.assertFalse(full["comparison"]["no_double_execution"])
        self.assertIsNone(full["comparison"]["conclusion"])

    def test_report_counts_limitations_and_tenant_isolation(self):
        self.seed_template()
        self.call("chaos_approve", scenario_id="scn-x", approver="bob",
                  requester="alice")
        with patch.dict(os.environ, {}, clear=True):
            self.call("chaos_execute", scenario_id="scn-x", template_id="tpl-1",
                      target_environment="production", requester="alice",
                      approvals=["bob", "carol"], before_snapshot=BEFORE)
        report = self.call("chaos_report", method="GET")
        self.assertEqual(report["counts"]["templates"], 1)
        self.assertEqual(report["counts"]["approvals"], 1)
        self.assertEqual(report["counts"]["experiments"], 1)
        self.assertEqual(report["counts"]["external_blockers"], 1)
        self.assertEqual(len(report["limitations"]), 4)
        self.assertTrue(any("生产" in item for item in report["limitations"]))
        other = self.call("chaos_report", method="GET", tenant=OTHER)
        self.assertEqual(other["counts"]["templates"], 0)
        self.assertEqual(other["counts"]["experiments"], 0)

    def test_viewer_cannot_write_but_can_read(self):
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_template", template_id="tpl-v", user="viewer_wang")
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)
        report = self.call("chaos_report", method="GET", user="viewer_wang")
        self.assertEqual(report["status"], "ok")

    def test_iam_none_fail_closed(self):
        self.platform.iam = None
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_template", template_id="tpl-none")
        self.assertEqual(ctx.exception.code, "permission_denied")
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_report", method="GET")
        self.assertEqual(ctx.exception.status, 403)

    def test_payload_user_overridden_by_session(self):
        self.call("chaos_template", template_id="tpl-user", user="admin",
                  payload_user="viewer_wang")
        row = self.pilot.get(TENANT, chaos.K_TEMPLATE, "tpl-user")
        self.assertEqual(row["actor"], "admin")

    def test_audit_detail_is_json_string(self):
        self.seed_template()
        audits = self.repo.list_audit(limit=200, module="sre_chaos")
        self.assertTrue(audits)
        self.assertTrue(all(isinstance(row["detail"], str) for row in audits))
        self.assertIn("chaos_template", audits[0]["detail"])

    def test_idempotency_replay_and_conflict(self):
        self.seed_template()
        first = self.call("chaos_template", template_id="tpl-idem",
                          request_id="rq-idem")
        replay = self.call("chaos_template", template_id="tpl-idem",
                           request_id="rq-idem")
        self.assertEqual(first["version"], replay["version"])
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_template", template_id="tpl-idem",
                      request_id="rq-idem", category="ddos")
        self.assertEqual(ctx.exception.code, "idempotency_conflict")

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(chaos.ChaosError):
            self.call("chaos_template", template_id="tpl-bad",
                      category="unknown_category")
        with self.assertRaises(chaos.ChaosError):
            self.call("chaos_execute", scenario_id="scn-bad",
                      target_environment="staging")
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.svc.handle("PUT", "chaos_report", TENANT, "admin", {}, NOW)
        self.assertEqual(ctx.exception.code, "invalid_method")
        with self.assertRaises(chaos.ChaosError) as ctx:
            self.call("chaos_unknown")
        self.assertEqual(ctx.exception.code, "unknown_action")


if __name__ == "__main__":
    unittest.main()
