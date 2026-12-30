# -*- coding: utf-8 -*-
"""R6 重保模式单测：状态流转 / 升档矩阵 / 战报 / in_window / API 路由。"""
import os
import tempfile
import unittest
from types import SimpleNamespace

from service.assurance import AssuranceError, AssuranceService, sev_boost
from service.db import Repo

TENANT = "hq"
BASE_TS = 1796522400.0  # 2026-12-06 02:00:00 UTC
HOUR = 3600.0
DAY = 86400.0


class Clock:
    def __init__(self, now=BASE_TS):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class FakeAlertGov:
    """模拟告警治理服务：recent_alerts 数据源。"""

    def __init__(self, alerts=None):
        self.alerts = list(alerts or [])
        self.calls = []

    def recent_alerts(self, tenant, start_ts, end_ts):
        self.calls.append((tenant, float(start_ts), float(end_ts)))
        return [dict(a) for a in self.alerts
                if float(start_ts) <= float(a.get("ts") or 0) <= float(end_ts)]


class _NoTableRepo:
    """模拟无 ext_alert_events 表的 repo：查询直接抛错。"""

    def _q(self, sql, params=()):
        raise RuntimeError("no such table: ext_alert_events")


class AssuranceTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo("sqlite:///" + os.path.join(self.tmp.name, "assurance.db"))
        self.clock = Clock()
        self.platform = SimpleNamespace(repo=self.repo, alertgov=None)
        self.svc = AssuranceService(self.repo, platform=self.platform,
                                    clock=self.clock)

    def mk_payload(self, **overrides):
        payload = {
            "name": "国庆重保", "level": "特级",
            "start_ts": BASE_TS + HOUR, "end_ts": BASE_TS + 3 * DAY,
            "systems": ["pay", "crm"], "owner": "ops",
        }
        payload.update(overrides)
        return payload

    def create(self, user="root", **overrides):
        return self.svc.create_plan(TENANT, self.mk_payload(**overrides), user)

    def insert_ext_alert(self, id, ts, level="SEV2", system="pay"):
        self.repo._upsert(
            "ext_alert_events",
            ["id", "tenant", "ts", "source", "system", "dept", "level",
             "title", "message", "fingerprint", "labels", "value", "state",
             "cluster_id", "level_final", "created"],
            (id, TENANT, float(ts), "test", system, "", level, "t", "m",
             "", "", 0, "firing", "", level, float(ts)))


class SevBoostMatrixTests(unittest.TestCase):
    """升档矩阵纯函数。"""

    def test_sev_boost_matrix(self):
        cases = [
            ("特级", "SEV4", "SEV3", True),
            ("特级", "SEV3", "SEV2", True),
            ("特级", "SEV2", "SEV1", True),
            ("特级", "SEV1", "SEV1", False),  # SEV1 封顶
            ("一级", "SEV2", "SEV1", True),
            ("一级", "SEV3", "SEV3", False),  # 一级仅 SEV2→SEV1
            ("一级", "SEV1", "SEV1", False),
            ("二级", "SEV4", "SEV4", False),  # 二级不升档只标记
        ]
        for level, sev, expected, boosted in cases:
            new_sev, got_boost = sev_boost(level, sev)
            self.assertEqual(new_sev, expected, "%s %s" % (level, sev))
            self.assertEqual(got_boost, boosted, "%s %s" % (level, sev))

    def test_sev_boost_non_sev_unchanged(self):
        new_sev, boosted = sev_boost("特级", "严重")
        self.assertEqual(new_sev, "严重")
        self.assertFalse(boosted)
        new_sev, boosted = sev_boost("特级", "")
        self.assertEqual(new_sev, "")
        self.assertFalse(boosted)


class CreatePlanTests(AssuranceTestBase):
    def test_ensure_idempotent(self):
        self.assertIs(self.svc.ensure(), self.svc)
        self.assertIs(self.svc.ensure(), self.svc)
        self.assertEqual(
            self.repo._q("SELECT * FROM assurances WHERE tenant=?", (TENANT,)), [])
        self.assertEqual(
            self.repo._q("SELECT * FROM assurance_logs WHERE tenant=?", (TENANT,)), [])

    def test_create_plan_basics(self):
        plan = self.create()
        self.assertEqual(plan["status"], "draft")
        self.assertTrue(plan["id"].startswith("as-hq-"))
        self.assertEqual(plan["systems"], ["pay", "crm"])
        self.assertEqual(plan["baseline"].get("daily_avg"), 0)  # 空库无历史告警
        detail = self.svc.get_plan(TENANT, plan["id"])
        self.assertEqual(detail["plan"]["name"], "国庆重保")
        self.assertIn("created", [l["action"] for l in detail["logs"]])

    def test_create_validation_missing_name(self):
        with self.assertRaises(AssuranceError) as ctx:
            self.create(name="  ")
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(ctx.exception.code, "missing_name")

    def test_create_validation_invalid_level(self):
        with self.assertRaises(AssuranceError) as ctx:
            self.create(level="三级")
        self.assertEqual(ctx.exception.status, 400)

    def test_create_validation_time_window(self):
        with self.assertRaises(AssuranceError):
            self.create(start_ts=BASE_TS + DAY, end_ts=BASE_TS)  # 时间窗倒置
        with self.assertRaises(AssuranceError):
            self.create(start_ts=0)  # start_ts 必须 > 0
        with self.assertRaises(AssuranceError):
            self.create(end_ts=BASE_TS)  # end == start
        with self.assertRaises(AssuranceError):
            self.create(systems="pay")  # systems 必须为数组


class BaselineTests(AssuranceTestBase):
    def test_baseline_from_alertgov(self):
        alerts = [{"id": "a%d" % i, "ts": BASE_TS - i * HOUR, "sev": "SEV3"}
                  for i in range(21)]
        self.platform.alertgov = FakeAlertGov(alerts)
        plan = self.create(start_ts=BASE_TS + HOUR)
        self.assertEqual(plan["baseline"]["alerts_total"], 21)
        self.assertEqual(plan["baseline"]["daily_avg"], 3.0)
        self.assertEqual(self.platform.alertgov.calls,
                         [(TENANT, BASE_TS + HOUR - 7 * DAY, BASE_TS + HOUR)])

    def test_baseline_from_ext_alert_events(self):
        for i in range(7):
            self.insert_ext_alert("e%d" % i, BASE_TS - (i + 1) * HOUR)
        plan = self.create(start_ts=BASE_TS + HOUR)
        self.assertEqual(plan["baseline"]["alerts_total"], 7)
        self.assertEqual(plan["baseline"]["daily_avg"], 1.0)

    def test_baseline_empty_when_no_source(self):
        svc = AssuranceService(
            self.repo, platform=SimpleNamespace(repo=_NoTableRepo()),
            clock=self.clock)
        plan = svc.create_plan(TENANT, self.mk_payload(), "root")
        self.assertEqual(plan["baseline"], {})


class StateFlowTests(AssuranceTestBase):
    def test_tick_draft_to_active_to_closed(self):
        plan = self.create()
        self.assertEqual(self.svc.tick(TENANT, now=BASE_TS), 0)  # 未到开始
        self.assertEqual(self.svc.tick(TENANT, now=BASE_TS + HOUR), 1)
        detail = self.svc.get_plan(TENANT, plan["id"])
        self.assertEqual(detail["plan"]["status"], "active")
        self.assertIn("activated", [l["action"] for l in detail["logs"]])
        self.assertEqual(self.svc.tick(TENANT, now=BASE_TS + HOUR), 0)  # 幂等
        # 窗口结束 → 自动关单并生成战报
        self.assertEqual(self.svc.tick(TENANT, now=BASE_TS + 3 * DAY + 1), 1)
        detail = self.svc.get_plan(TENANT, plan["id"])
        self.assertEqual(detail["plan"]["status"], "closed")
        self.assertEqual(detail["plan"]["report"]["level"], "特级")
        self.assertEqual(self.svc.tick(TENANT, now=BASE_TS + 3 * DAY + 2), 0)

    def test_active_returns_current_plan(self):
        self.assertIsNone(self.svc.active(TENANT))
        plan = self.create()
        self.assertIsNone(self.svc.active(TENANT))  # draft 不算活跃
        self.clock.advance(HOUR)
        self.assertEqual(self.svc.tick(TENANT), 1)
        active = self.svc.active(TENANT)
        self.assertIsNotNone(active)
        self.assertEqual(active["id"], plan["id"])
        self.assertEqual(self.svc.active(TENANT, now=BASE_TS + 2 * DAY)["id"],
                         plan["id"])
        self.assertIsNone(self.svc.active(TENANT, now=BASE_TS + 3 * DAY + 1))


class ListPlansTests(AssuranceTestBase):
    def test_list_plans_in_window_and_filter(self):
        self.create()
        plans = self.svc.list_plans(TENANT)
        self.assertEqual(len(plans), 1)
        self.assertFalse(plans[0]["in_window"])  # 窗口未开始
        self.clock.advance(HOUR)
        self.assertTrue(self.svc.list_plans(TENANT)[0]["in_window"])
        self.assertEqual(self.svc.list_plans(TENANT, status="active"), [])
        self.assertEqual(len(self.svc.list_plans(TENANT, status="draft")), 1)

    def test_list_plans_desc_order(self):
        self.create(name="A")
        self.clock.advance(10)
        self.create(name="B", level="一级")
        plans = self.svc.list_plans(TENANT)
        self.assertEqual([p["name"] for p in plans], ["B", "A"])


class AnnotateTests(AssuranceTestBase):
    def tick_active(self, **overrides):
        plan = self.create(**overrides)
        self.clock.advance(HOUR)  # 进入保障窗口
        self.svc.tick(TENANT)
        return plan

    def test_annotate_matrix_special(self):
        self.tick_active(level="特级")
        cases = [("SEV4", "SEV3", True), ("SEV3", "SEV2", True),
                 ("SEV2", "SEV1", True), ("SEV1", "SEV1", False)]
        for sev, expected, boosted in cases:
            alert = self.svc.annotate({"system": "pay", "sev": sev}, TENANT)
            self.assertEqual(alert["sev"], expected, sev)
            self.assertIs(alert["assurance"]["boosted"], boosted, sev)

    def test_annotate_level1_only_sev2(self):
        plan = self.tick_active(level="一级")
        alert = self.svc.annotate({"system": "pay", "sev": "SEV2"}, TENANT)
        self.assertEqual(alert["sev"], "SEV1")
        self.assertTrue(alert["assurance"]["boosted"])
        self.assertEqual(alert["assurance"]["id"], plan["id"])
        alert3 = self.svc.annotate({"system": "pay", "sev": "SEV3"}, TENANT)
        self.assertEqual(alert3["sev"], "SEV3")
        self.assertFalse(alert3["assurance"]["boosted"])

    def test_annotate_level2_mark_only(self):
        self.tick_active(level="二级")
        alert = self.svc.annotate({"system": "pay", "sev": "SEV4"}, TENANT)
        self.assertEqual(alert["sev"], "SEV4")
        self.assertFalse(alert["assurance"]["boosted"])
        self.assertEqual(alert["assurance"]["level"], "二级")

    def test_annotate_systems_match(self):
        self.tick_active(systems=["pay"])
        hit = self.svc.annotate({"system": "pay", "sev": "SEV4"}, TENANT)
        self.assertIn("assurance", hit)
        miss = self.svc.annotate({"system": "crm", "sev": "SEV4"}, TENANT)
        self.assertNotIn("assurance", miss)

    def test_annotate_empty_systems_means_all(self):
        self.tick_active(systems=[])
        alert = self.svc.annotate({"system": "anything", "sev": "SEV2"}, TENANT)
        self.assertEqual(alert["sev"], "SEV1")
        self.assertTrue(alert["assurance"]["boosted"])

    def test_annotate_draft_not_marked(self):
        self.create()  # draft 未激活
        alert = self.svc.annotate({"system": "pay", "sev": "SEV4"}, TENANT)
        self.assertNotIn("assurance", alert)


class CloseReportTests(AssuranceTestBase):
    def test_close_report_structure(self):
        for i in range(3):
            self.insert_ext_alert("r%d" % i, BASE_TS + 2 * HOUR, level="SEV2")
        self.insert_ext_alert("r9", BASE_TS + 3 * HOUR, level="SEV1")
        plan = self.create()
        result = self.svc.close(TENANT, plan["id"], "root")
        self.assertEqual(result["plan"]["status"], "closed")
        report = result["report"]
        self.assertEqual(report["alerts_total"], 4)
        self.assertEqual(report["by_sev"]["SEV2"], 3)
        self.assertEqual(report["by_sev"]["SEV1"], 1)
        self.assertEqual(report["level"], "特级")
        self.assertEqual(report["owner"], "ops")
        self.assertEqual(report["logs"], 2)  # created + closed
        self.assertEqual(report["boosted"], 0)
        self.assertIn("baseline_daily_avg", report)
        self.assertIn("vs_baseline_pct", report)
        self.assertTrue(report["timeline"])
        self.assertGreaterEqual(report["closed_at"], BASE_TS)

    def test_close_report_from_alertgov(self):
        alerts = [
            {"id": "g1", "ts": BASE_TS + 2 * HOUR, "sev": "SEV2",
             "assurance": {"id": "x", "name": "n", "level": "特级",
                           "boosted": True}},
            {"id": "g2", "ts": BASE_TS + 3 * HOUR, "sev": "SEV3"},
        ]
        self.platform.alertgov = FakeAlertGov(alerts)
        plan = self.create()
        report = self.svc.close(TENANT, plan["id"], "root")["report"]
        self.assertEqual(report["alerts_total"], 2)
        self.assertEqual(report["boosted"], 1)
        self.assertEqual(report["by_sev"]["SEV2"], 1)

    def test_close_vs_baseline_pct(self):
        for i in range(70):  # 开始前 7 天 70 条 → 日均 10
            self.insert_ext_alert("b%d" % i, BASE_TS - (i % 7 + 1) * HOUR)
        plan = self.create()
        self.assertEqual(plan["baseline"]["daily_avg"], 10.0)
        self.insert_ext_alert("w1", BASE_TS + 2 * HOUR, level="SEV4")
        report = self.svc.close(TENANT, plan["id"], "root")["report"]
        self.assertEqual(report["baseline_daily_avg"], 10.0)
        self.assertEqual(report["alerts_total"], 1)
        self.assertLess(report["vs_baseline_pct"], 0)

    def test_close_not_found_and_idempotent(self):
        with self.assertRaises(AssuranceError) as ctx:
            self.svc.close(TENANT, "as-hq-none", "root")
        self.assertEqual(ctx.exception.status, 404)
        plan = self.create()
        first = self.svc.close(TENANT, plan["id"], "root")
        second = self.svc.close(TENANT, plan["id"], "root")
        self.assertEqual(first["report"]["closed_at"],
                         second["report"]["closed_at"])


class AddLogTests(AssuranceTestBase):
    def test_add_log_appends(self):
        plan = self.create()
        self.clock.advance(60)
        log = self.svc.add_log(TENANT, plan["id"], "巡检", "核心链路巡检正常", "alice")
        self.assertEqual(log["action"], "巡检")
        self.assertEqual(log["actor"], "alice")
        detail = self.svc.get_plan(TENANT, plan["id"])
        self.assertEqual(len(detail["logs"]), 2)
        self.assertEqual(detail["logs"][-1]["detail"], "核心链路巡检正常")

    def test_add_log_not_found(self):
        with self.assertRaises(AssuranceError) as ctx:
            self.svc.add_log(TENANT, "as-hq-none", "x", "", "root")
        self.assertEqual(ctx.exception.status, 404)


class ApiRouteTests(AssuranceTestBase):
    def test_api_get_plans(self):
        self.create()
        code, body = self.svc.api_get(TENANT, "plans", {})
        self.assertEqual(code, 200)
        self.assertEqual(len(body["plans"]), 1)
        self.assertIn("in_window", body["plans"][0])
        code, body = self.svc.api_get(TENANT, "plans", {"status": "active"})
        self.assertEqual(code, 200)
        self.assertEqual(body["plans"], [])

    def test_api_get_plan(self):
        plan = self.create()
        code, body = self.svc.api_get(TENANT, "plan", {"id": plan["id"]})
        self.assertEqual(code, 200)
        self.assertEqual(body["plan"]["id"], plan["id"])
        self.assertIn("logs", body)

    def test_api_get_plan_missing_id(self):
        code, body = self.svc.api_get(TENANT, "plan", {})
        self.assertEqual(code, 400)
        self.assertIn("error", body)

    def test_api_get_plan_not_found(self):
        code, body = self.svc.api_get(TENANT, "plan", {"id": "as-hq-none"})
        self.assertEqual(code, 404)
        self.assertIn("error", body)

    def test_api_get_unknown_route(self):
        code, body = self.svc.api_get(TENANT, "nope", {})
        self.assertEqual(code, 404)

    def test_api_post_full_lifecycle(self):
        code, body = self.svc.api_post(TENANT, "plan", self.mk_payload(), "root")
        self.assertEqual(code, 200)
        pid = body["plan"]["id"]
        code, body = self.svc.api_post(
            TENANT, "log", {"id": pid, "action": "巡检", "detail": "ok"}, "root")
        self.assertEqual(code, 200)
        code, body = self.svc.api_post(TENANT, "plan/close", {"id": pid}, "root")
        self.assertEqual(code, 200)
        self.assertEqual(body["plan"]["status"], "closed")
        self.assertIn("report", body)

    def test_api_post_plan_validation_400(self):
        code, body = self.svc.api_post(
            TENANT, "plan", self.mk_payload(name=""), "root")
        self.assertEqual(code, 400)
        self.assertIn("error", body)

    def test_api_post_close_errors(self):
        code, body = self.svc.api_post(TENANT, "plan/close", {}, "root")
        self.assertEqual(code, 400)
        code, body = self.svc.api_post(
            TENANT, "plan/close", {"id": "as-hq-none"}, "root")
        self.assertEqual(code, 404)

    def test_api_post_log_missing_action(self):
        plan = self.create()
        code, body = self.svc.api_post(TENANT, "log", {"id": plan["id"]}, "root")
        self.assertEqual(code, 400)

    def test_api_post_unknown_route(self):
        code, body = self.svc.api_post(TENANT, "nope", {}, "root")
        self.assertEqual(code, 404)

    def test_api_full_path_routing(self):
        self.create()
        code, body = self.svc.api_get(TENANT, "/api/ext/assurance/plans", {})
        self.assertEqual(code, 200)
        self.assertEqual(len(body["plans"]), 1)


if __name__ == "__main__":
    unittest.main()
