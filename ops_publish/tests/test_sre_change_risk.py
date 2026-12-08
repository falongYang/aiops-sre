"""阶段33 — 变更风险智能评分单元验收。

固定时钟 + 临时 SQLite；四因子全部回源真实既有记录；缺因子 unknown 不计入；
确定性纯计算、只评估不执行、跨租户隔离。
"""
import tempfile
import unittest
from datetime import datetime

from service import sre_change_risk as risk
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

TENANT = "hq"
OTHER = "prov-a"
NOW = 1_760_000_000.0
LABEL = datetime.utcfromtimestamp(NOW).strftime("%Y-%m")


class ChangeRiskTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/change_risk.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = risk.ChangeRiskService(self.pilot, platform=self.platform,
                                         clock=lambda: NOW)

    def call(self, action, tenant=TENANT, user="admin", method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload, NOW)

    def add_service(self, service="checkout", tenant=TENANT, deps=None):
        row = {"id": "svc-%s-%s" % (tenant, service), "tenant": tenant,
               "kind": "service", "code": service, "name": service,
               "dependencies": deps or [], "lifecycle": "active",
               "catalog_revision": 1, "created": NOW - 100}
        self.platform.save_entity(tenant, "pilot_service", row, "tester")

    def add_delivery(self, service="checkout", tenant=TENANT, failed=False,
                     event_id="deploy-1", code="risk-v1"):
        event = {"id": "del-%s-%s" % (tenant, event_id), "tenant": tenant,
                 "kind": "pilot_ci_delivery", "code": service, "name": event_id,
                 "service": service, "source": "ci", "event_id": event_id,
                 "event_type": "deployment", "failed": failed,
                 "ts": NOW - 100, "execution_mode": "ci_event",
                 "created": NOW - 100,
                 "fingerprint": "%s:%s:ci:%s" % (tenant, service, event_id)}
        self.platform.save_entity(tenant, "pilot_ci_delivery", event, "tester")

    def add_action(self, tenant=TENANT, action_id="a1", status="open"):
        row = {"id": "act-%s-%s" % (tenant, action_id), "tenant": tenant,
               "kind": "pilot_remediation_action", "code": "remediation",
               "name": action_id, "action_id": action_id, "status": status,
               "created": NOW - 100}
        self.platform.save_entity(tenant, "pilot_remediation_action", row, "tester")

    def add_snapshot(self, tenant=TENANT, snapshot_id="snap-1", digest="sha256:aaa"):
        row = {"id": "snp-%s-%s" % (tenant, snapshot_id), "tenant": tenant,
               "kind": "pilot_report_snapshot", "code": "report", "name": snapshot_id,
               "snapshot_id": snapshot_id, "digest": digest, "created": NOW - 100}
        self.platform.save_entity(tenant, "pilot_report_snapshot", row, "tester")

    # ---------- 回源与评分 ----------
    def test_all_factors_traceable_and_scored(self):
        self.add_service(deps=["auth", "db"])
        self.add_delivery(failed=True)
        self.add_delivery(failed=False, event_id="deploy-2", code="risk-v2")
        self.add_action(status="open")
        self.add_snapshot()
        result = self.call("risk_score", service="checkout")
        self.assertEqual(result["status"], "scored")
        self.assertIsInstance(result["score"], int)
        self.assertEqual(result["action"], "analysis_only")
        self.assertEqual(result["admission_gate"], "stage16_release_gate")
        self.assertIsNone(result["admission_decision"])
        self.assertEqual(len(result["factors"]), 4)
        for factor in result["factors"]:
            self.assertEqual(factor["status"], "ok")
            self.assertTrue(factor["evidence"])
        topology = result["factors"][0]
        self.assertEqual(topology["value"]["dependency_count"], 2)
        delivery = result["factors"][1]
        self.assertEqual(delivery["value"]["change_failure_rate"], 50.0)
        remediation = result["factors"][2]
        self.assertEqual(remediation["value"]["pending"], 1)
        snapshot = result["factors"][3]
        self.assertEqual(snapshot["risk"], 0.0)

    def test_missing_factor_unknown_not_zero_and_not_counted(self):
        self.add_service(deps=["auth"])
        result = self.call("risk_score", service="checkout")
        self.assertEqual(result["status"], "scored")
        self.assertIn("delivery_failure_rate", result["excluded_factors"])
        delivery = next(f for f in result["factors"]
                        if f["key"] == "delivery_failure_rate")
        self.assertEqual(delivery["status"], "unknown")
        self.assertIsNone(delivery["value"])
        self.assertIsNone(delivery["risk"])
        self.assertEqual(delivery["source"], "missing")
        self.assertNotIn("delivery_failure_rate", result["included_factors"])

    def test_all_factors_missing_yields_unknown_score(self):
        result = self.call("risk_score", service="checkout")
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["score"])
        self.assertEqual(result["grade"], "unknown")
        self.assertEqual(len(result["excluded_factors"]), 4)
        self.assertEqual(result["included_factors"], [])

    def test_deterministic_same_inputs_same_score(self):
        self.add_service(deps=["auth", "db"])
        self.add_delivery(failed=True)
        self.add_action()
        self.add_snapshot()
        first = self.call("risk_score", service="checkout", days=30)
        second = self.call("risk_score", service="checkout", days=30)
        self.assertEqual(first["score"], second["score"])
        self.assertEqual(first["factors"], second["factors"])

    def test_no_tenant_leak_in_factors(self):
        self.add_service(tenant=TENANT)
        self.add_delivery(tenant=TENANT)
        self.add_action(tenant=TENANT)
        self.add_snapshot(tenant=TENANT)
        self.add_service(tenant=OTHER, service="payment", deps=["a", "b", "c"])
        self.add_delivery(tenant=OTHER, service="payment", event_id="deploy-x")
        self.svc.risk_score(OTHER, {"service": "payment", "user": "admin"}, NOW)
        result = self.call("risk_score", service="checkout")
        evidence = [e for f in result["factors"] for e in f["evidence"]]
        self.assertTrue(all("prov-a" not in str(e.get("ref", "")) for e in evidence))
        other = self.call("risk_score", tenant=OTHER, service="payment")
        self.assertEqual(other["factors"][0]["value"]["dependency_count"], 3)

    # ---------- explain / report ----------
    def test_explain_shows_formula_and_missing_sources(self):
        self.add_service(deps=["auth"])
        result = self.call("risk_explain", method="GET", service="checkout")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["formula"]["factors"]), 4)
        self.assertIn("不计入", result["formula"]["missing_policy"])
        delivery = next(f for f in result["factors"]
                        if f["key"] == "delivery_failure_rate")
        self.assertEqual(delivery["status"], "unknown")
        self.assertEqual(delivery["source"], "missing")

    def test_report_aggregates_services(self):
        self.add_service(deps=["auth"])
        self.add_service(service="payment", deps=[])
        result = self.call("risk_report", method="GET")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["service_count"], 2)
        # 两个服务都只有依赖拓扑一个可回源因子 → 整体 scored，但其余三因子 unknown 不计入。
        self.assertEqual(result["counts"]["scored"], 2)
        self.assertEqual(result["counts"]["unknown"], 0)
        self.assertEqual(len(result["items"]), 2)
        for item in result["items"]:
            self.assertEqual(len(item["excluded_factors"]), 3)

    # ---------- 权限与方法 ----------
    def test_viewer_cannot_score_but_can_read(self):
        self.add_service()
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_score", user="viewer_wang", service="checkout")
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(self.call("risk_explain", method="GET",
                                   user="viewer_wang", service="checkout")["status"], "ok")

    def test_iam_none_fail_closed(self):
        self.platform.iam = None
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_score", service="checkout")
        self.assertEqual(ctx.exception.status, 403)

    def test_payload_user_identity_overridden_by_session(self):
        self.add_service()
        result = self.call("risk_score", service="checkout", user="admin",
                           payload_user="viewer_wang")
        self.assertEqual(result["actor"], "admin")

    def test_invalid_method_and_action(self):
        self.add_service()
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_explain", method="POST", service="checkout")
        self.assertEqual(ctx.exception.code, "invalid_method")
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_unknown", service="checkout")
        self.assertEqual(ctx.exception.code, "unknown_action")

    def test_limitations_explicit(self):
        result = self.call("risk_report", method="GET")
        self.assertEqual(len(result["limitations"]), 4)
        self.assertTrue(any("不执行" in item for item in result["limitations"]))
        self.assertTrue(any("release gate" in item for item in result["limitations"]))

    def test_invalid_ident_days_limit_rejected(self):
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_score", service="bad service!")
        self.assertEqual(ctx.exception.code, "invalid_service")
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_score", service="checkout", days="30abc")
        self.assertEqual(ctx.exception.code, "invalid_days")
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_score", service="checkout", days="0")
        self.assertEqual(ctx.exception.code, "invalid_days")
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_report", method="GET", limit="x")
        self.assertEqual(ctx.exception.code, "invalid_limit")
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_report", method="GET", limit="999")
        self.assertEqual(ctx.exception.code, "invalid_limit")

    def test_high_grade_and_non_list_dependencies(self):
        # 无依赖 + 全失败交付 + 5 个待整改 + 无 digest 快照 → 高风险。
        self.add_service(deps="not-a-list")
        self.add_delivery(failed=True)
        for i in range(5):
            self.add_action(action_id="a%d" % i)
        self.add_snapshot(digest=None)
        result = self.call("risk_score", service="checkout")
        self.assertEqual(result["status"], "scored")
        self.assertEqual(result["grade"], "high")
        self.assertEqual(result["factors"][0]["value"]["dependency_count"], 0)
        self.assertEqual(result["factors"][3]["risk"], 0.5)

    def test_report_service_filter(self):
        self.add_service(service="checkout")
        self.add_service(service="payment")
        result = self.call("risk_report", method="GET", service="payment")
        self.assertEqual(result["service_count"], 1)
        self.assertEqual(result["items"][0]["service"], "payment")

    def test_invalid_method_global_and_score_get(self):
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.svc.handle("PUT", "risk_score", TENANT, "admin", {}, NOW)
        self.assertEqual(ctx.exception.code, "invalid_method")
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_score", method="GET", service="checkout")
        self.assertIn("POST", str(ctx.exception))

    def test_read_permission_denied_for_unknown_user(self):
        with self.assertRaises(risk.ChangeRiskError) as ctx:
            self.call("risk_explain", method="GET", user="nobody", service="checkout")
        self.assertEqual(ctx.exception.code, "permission_denied")


if __name__ == "__main__":
    unittest.main()
