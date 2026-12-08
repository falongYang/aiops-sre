"""阶段35 — 容量规划与成本视角单元验收。

固定时钟 + 临时 SQLite。实测利用率回源阶段21（真实 sample），成本为估算，
不臆造单价/账单；只读 what-if、不自动扩缩容、不写任何外部系统。
"""
import tempfile
import unittest

from service import sre_capacity_cost as cc
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

TENANT = "hq"
OTHER = "prov-a"
NOW = 1_760_000_000.0
DAY = 86400


class CapacityCostTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/capacity_cost.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = cc.CapacityCostService(self.pilot, platform=self.platform,
                                          clock=lambda: NOW)

    def call(self, action, tenant=TENANT, user="admin", method="GET", **payload):
        return self.svc.handle(method, action, tenant, user, payload, NOW)

    def add_service(self, service="checkout", tenant=TENANT):
        self.pilot.put(tenant, "service", service,
                       {"code": service, "name": service,
                        "lifecycle": "active", "catalog_revision": 1,
                        "created": NOW - 100}, "tester")

    def add_samples(self, days=20, per_day=24, total=100,
                    service="checkout", tenant=TENANT):
        rows = []
        for d in range(days):
            for h in range(per_day):
                ts = NOW - days * DAY + d * DAY + h * (DAY // per_day) + 1
                rows.append({"id": "smp-%s-%s-%d-%d" % (tenant, service, d, h),
                             "tenant": tenant, "kind": "pilot_sample",
                             "code": service, "name": "%s-%d-%d" % (service, d, h),
                             "service": service, "ts": ts, "total": total + d,
                             "good": total + d - 1, "sli": "availability",
                             "event_id": "%s-%d-%d" % (service, d, h),
                             "created": ts})
        for row in rows:
            self.platform.save_entity(tenant, "pilot_sample", row, "tester")

    def seeded(self, unit_cost=None, **extra):
        self.add_service()
        self.add_samples()
        payload = {"service": "checkout", "days": 20,
                   "bucket_seconds": 3600, "capacity": 1.0, "forecast_days": 7}
        if unit_cost is not None:
            payload["unit_cost_per_request"] = unit_cost
        payload.update(extra)
        return payload

    # ---------- 实测 / 估算分栏 ----------

    def test_measured_and_estimated_columns_are_separated(self):
        payload = self.seeded(unit_cost=0.002)
        result = self.call("capacity_cost_view", method="GET", **payload)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["service"], "checkout")
        self.assertEqual(result["action"], "analysis_only")
        self.assertFalse(result["auto_scaling"])
        self.assertFalse(result["estimate_is_fact"])
        self.assertIn("estimated", result)
        self.assertIn("measured", result)
        # 实测栏来自阶段21，不含估算标记
        self.assertIn("water_level", result["measured"])
        self.assertIn("trend", result["measured"])
        self.assertNotIn("estimate_is_fact", result["measured"])
        # 成本栏是估算，且明示非事实
        cost = result["estimated"]["cost"]
        self.assertFalse(cost["estimate_is_fact"])
        self.assertIn("估算，非事实", cost["note"])
        self.assertGreater(cost["value"], 0)
        self.assertEqual(cost["factor"]["source"], "caller_supplied")

    def test_missing_cost_factor_is_unknown_not_fabricated(self):
        result = self.call("capacity_cost_view", method="GET", **self.seeded())
        self.assertEqual(result["status"], "partial")
        cost = result["estimated"]["cost"]
        self.assertEqual(cost["status"], "unknown")
        self.assertEqual(cost["source"], "missing")
        self.assertIsNone(cost["value"])
        self.assertFalse(cost["estimate_is_fact"])
        self.assertIn("估算，非事实", cost["note"])
        self.assertIsNone(result["estimated"]["unit_cost_per_request"])
        self.assertIn("cost", result["excluded_columns"])

    def test_confidence_band_reuses_stage21_verbatim(self):
        payload = self.seeded(unit_cost=0.001)
        baseline = self.pilot.capacity_analysis(
            TENANT, {k: v for k, v in payload.items() if k != "unit_cost_per_request"}, NOW)
        result = self.call("capacity_cost_view", method="GET", **payload)
        self.assertEqual(result["measured"]["trend"], baseline["trend"])
        trend = result["measured"]["trend"]
        self.assertIsNotNone(trend["prediction"])
        self.assertEqual(trend["confidence_z"], 1.96)
        self.assertEqual(trend["method"], "ordinary_least_squares")
        self.assertTrue(trend["recomputable"])
        for point in trend["prediction"]:
            self.assertLessEqual(point["low"], point["predicted_total"])
            self.assertLessEqual(point["predicted_total"], point["high"])

    def test_no_prediction_without_history_still_no_fabrication(self):
        self.add_service()
        result = self.call("capacity_cost_view", method="GET", service="checkout",
                           days=20, bucket_seconds=3600, unit_cost_per_request=0.01)
        self.assertIsNone(result["measured"]["trend"]["prediction"])
        self.assertIn("历史不足", result["measured"]["trend"]["reason"])
        cost = result["estimated"]["cost"]
        self.assertEqual(cost["basis"]["source"], "stage21_water_level.mean_rate_per_second")
        self.assertFalse(cost["estimate_is_fact"])

    # ---------- what-if 场景 ----------

    def test_scenario_requires_explicit_parameters_and_is_marked_what_if(self):
        payload = self.seeded(unit_cost=0.001)
        with self.assertRaises(cc.CapacityCostError) as ctx:
            self.call("capacity_cost_scenario", method="POST", **payload)
        self.assertEqual(ctx.exception.code, "missing_scenario_parameter")
        self.assertEqual(ctx.exception.status, 400)

        result = self.call("capacity_cost_scenario", method="POST",
                           traffic_multiplier=2, **payload)
        self.assertEqual(result["scenario"], "what_if_estimate")
        self.assertFalse(result["estimate_is_fact"])
        self.assertFalse(result["auto_scaling"])
        self.assertEqual(result["action"], "analysis_only")
        cost = result["estimated"]["cost"]
        self.assertFalse(cost["estimate_is_fact"])
        self.assertEqual(cost["scenario"], "what_if_estimate")
        self.assertIn("估算，非事实", cost["note"])
        self.assertEqual(cost["parameters"]["traffic_multiplier"], 2.0)
        self.assertGreater(cost["value"], 0)
        # 输入参数必须显式提供；不同乘数得到不同估算
        doubled = self.call("capacity_cost_scenario", method="POST",
                            traffic_multiplier=4, **payload)
        self.assertGreater(doubled["estimated"]["cost"]["value"], cost["value"])

    def test_scenario_never_writes_external_state(self):
        payload = self.seeded(unit_cost=0.001)
        before = self.repo._q("SELECT count(*) AS n FROM ext_entities", ())[0]["n"]
        self.call("capacity_cost_scenario", method="POST", traffic_multiplier=3, **payload)
        after = self.repo._q("SELECT count(*) AS n FROM ext_entities", ())[0]["n"]
        self.assertEqual(before, after)

    # ---------- 确定性 ----------

    def test_deterministic_same_input_same_result(self):
        payload = self.seeded(unit_cost=0.003)
        first = self.call("capacity_cost_view", method="GET", **payload)
        second = self.call("capacity_cost_view", method="GET", **payload)
        self.assertEqual(first, second)
        scenario_payload = dict(payload, traffic_multiplier=2)
        s1 = self.call("capacity_cost_scenario", method="POST", **scenario_payload)
        s2 = self.call("capacity_cost_scenario", method="POST", **scenario_payload)
        self.assertEqual(s1, s2)

    # ---------- 权限与身份 ----------

    def test_permissions_read_ok_viewer_write_denied_iam_none_fail_closed(self):
        payload = self.seeded(unit_cost=0.001)
        # viewer 持 sre:*，读显式放行
        self.assertEqual(self.call("capacity_cost_view", user="viewer_wang",
                                   method="GET", **payload)["status"], "ok")
        # 写动作需要 sre_source:configure
        with self.assertRaises(cc.CapacityCostError) as ctx:
            self.call("capacity_cost_scenario", user="viewer_wang", method="POST",
                      traffic_multiplier=2, **payload)
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, "permission_denied")
        # iam 缺失一律拒绝
        self.platform.iam = None
        with self.assertRaises(cc.CapacityCostError) as ctx2:
            self.call("capacity_cost_view", method="GET", **payload)
        self.assertEqual(ctx2.exception.status, 403)

    def test_payload_user_cannot_override_session_identity(self):
        payload = self.seeded(unit_cost=0.001)
        # 载荷伪造 admin，会话是 viewer -> 仍然拒绝
        with self.assertRaises(cc.CapacityCostError):
            self.call("capacity_cost_scenario", user="viewer_wang", method="POST",
                      user_override="admin", traffic_multiplier=2, **payload)
        # 会话 admin，载荷 user=viewer -> 结果 actor 被会话身份覆盖
        spoofed = dict(payload, user="viewer_wang", traffic_multiplier=2)
        result = self.svc.handle("POST", "capacity_cost_scenario", TENANT,
                                 "admin", spoofed, NOW)
        self.assertEqual(result["actor"], "admin")

    # ---------- 跨租户隔离 ----------

    def test_tenant_isolation_uses_session_tenant_not_payload(self):
        payload = self.seeded(unit_cost=0.001)
        with self.assertRaises(cc.CapacityCostError) as ctx:
            self.call("capacity_cost_view", tenant=OTHER, method="GET", **payload)
        self.assertEqual(ctx.exception.code, "service_not_found")
        self.assertEqual(ctx.exception.status, 404)
        # 载荷 tenant 伪装成 hq 不改变会话租户 prov-a
        with self.assertRaises(cc.CapacityCostError):
            self.call("capacity_cost_view", tenant=OTHER, method="GET",
                      tenant_override=TENANT, **payload)
        report = self.call("capacity_cost_report", tenant=OTHER, method="GET")
        self.assertEqual(report["services"], [])

    # ---------- 说明与错误输入 ----------

    def test_explain_discloses_method_and_missing_policy(self):
        explained = self.call("capacity_cost_explain", method="GET")
        self.assertEqual(explained["status"], "ok")
        self.assertEqual(explained["confidence_z"], 1.96)
        self.assertEqual(explained["forecast_method"], "stage21:ordinary_least_squares")
        self.assertIn("missing", explained["missing_policy"])
        self.assertIn("估算，非事实", explained["estimate_policy"])
        self.assertFalse(explained["auto_scaling"])

    def test_bad_inputs_rejected(self):
        self.add_service()
        with self.assertRaises(cc.CapacityCostError) as e1:
            self.call("capacity_cost_view", method="GET", service="ghost", days=20)
        self.assertEqual(e1.exception.code, "service_not_found")
        with self.assertRaises(cc.CapacityCostError) as e2:
            self.call("capacity_cost_view", method="GET", service="checkout", days=0)
        self.assertEqual(e2.exception.code, "invalid_days")
        with self.assertRaises(cc.CapacityCostError) as e3:
            self.call("capacity_cost_view", method="GET", service="checkout",
                      days=20, bucket_seconds=7)
        self.assertEqual(e3.exception.code, "invalid_bucket_seconds")
        with self.assertRaises(cc.CapacityCostError) as e4:
            self.call("capacity_cost_view", method="GET", service="checkout",
                      days=20, unit_cost_per_request=-1)
        self.assertEqual(e4.exception.code, "invalid_cost_factor")
        with self.assertRaises(cc.CapacityCostError) as e5:
            self.call("no_such_action", method="GET")
        self.assertEqual(e5.exception.code, "unknown_action")
        with self.assertRaises(cc.CapacityCostError) as e6:
            self.call("capacity_cost_view", method="DELETE")
        self.assertEqual(e6.exception.code, "invalid_method")
        with self.assertRaises(cc.CapacityCostError) as e7:
            self.call("capacity_cost_view", method="POST", service="checkout")
        self.assertEqual(e7.exception.code, "invalid_method")

    def test_exported_action_constants(self):
        self.assertEqual(set(cc.ACTIONS),
                         set(cc.READ_ACTIONS) | set(cc.WRITE_ACTIONS))
        self.assertIn("capacity_cost_scenario", cc.WRITE_ACTIONS)
        self.assertIn("capacity_cost_view", cc.READ_ACTIONS)


if __name__ == "__main__":
    unittest.main()
