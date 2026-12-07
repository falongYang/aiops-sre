"""阶段35 — 容量规划与成本视角：真实环回 HTTP 验证。

Central wiring 由 lead 在报告后统一接入；此处仅在实例级 patch pilot.handle /
platform.api_get/api_post，把 capacity_cost 动作路由到 CapacityCostService，
与 test_sre_report_http.py 同款做法，不触碰共享文件。
证明：实测/估算分栏、what-if 显式参数、权限/身份、租户隔离、只读分析。
"""
import json
import unittest
from unittest.mock import patch

from service import api
from service import sre_capacity_cost as cc
import test_sre_integration as integration

NOW = 1_760_000_000.0
DAY = 86400


class CapacityCostHTTPTests(unittest.TestCase):
    ROUTES = {
        "capacity_cost_view", "capacity_cost_scenario",
        "capacity_cost_explain", "capacity_cost_report",
    }

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        from service.sre_pilot import Pilot
        self.fx.pilot = Pilot(self.fx.platform, clock=lambda: NOW,
                              sender=lambda payload: "accepted")
        self.fx.platform.sre_pilot = self.fx.pilot
        # API uses APP["iam"] directly; module reads platform.iam for fine-grained checks.
        self.fx.platform.iam = self.fx.iam
        # viewer keeps sre:* but not sre_health:read explicitly, nor sre_source:configure;
        # grant ext:read so the coarse ext gate lets the request reach the module.
        self.fx.repo.save_role("http-viewer", ["workbench:view", "sre:*", "ext:read"])
        self.fx.repo.save_user("viewer_wang", "View@123", "hq", ["http-viewer"])
        self.fx.iam._load()
        self.fx.viewer = self.fx.iam.sessions.create("viewer_wang", "hq")
        self.fx.writer = self.fx.iam.sessions.create("admin", "hq")
        self.fx.other = self.fx.iam.sessions.create("admin", "prov-a")

        original = self.fx.pilot.handle
        self.service = cc.CapacityCostService(self.fx.pilot,
                                              platform=self.fx.platform,
                                              clock=lambda: NOW)

        def handle(method, action, tenant, user, payload, **kwargs):
            if action in self.ROUTES:
                return self.service.handle(method, action, tenant, user, payload, **kwargs)
            return original(method, action, tenant, user, payload, **kwargs)

        self.fx.pilot.handle = handle
        platform = self.fx.platform
        original_get = platform.api_get
        original_post = platform.api_post

        def api_get(path, qs, session):
            if path.startswith("/api/ext/sre/pilot/") and \
                    path.rsplit("/", 1)[-1] in self.ROUTES:
                q = qs if isinstance(qs, dict) else {}
                first = lambda k: (q.get(k) or [""])[0]
                payload = {}
                for key in ("service", "days", "bucket_seconds", "forecast_days",
                            "capacity", "unit_cost_per_request", "limit"):
                    value = first(key)
                    if value not in ("", None):
                        try:
                            payload[key] = float(value) if key in (
                                "capacity", "unit_cost_per_request") else int(value)
                        except (TypeError, ValueError):
                            payload[key] = value
                return 200, self.service.handle(
                    "GET", path.rsplit("/", 1)[-1],
                    session["tenant"], session["user"], payload)
            return original_get(path, qs, session)

        def api_post(path, p, session):
            if path.startswith("/api/ext/sre/pilot/") and \
                    path.rsplit("/", 1)[-1] in self.ROUTES:
                return 200, self.service.handle(
                    "POST", path.rsplit("/", 1)[-1],
                    session["tenant"], session["user"], p or {})
            return original_post(path, p, session)

        platform.api_get = api_get
        platform.api_post = api_post
        # coarse gate: read-like for viewer; POST scenario needs ext:admin gate —
        # writer (admin/*) has it, viewer is expected to be denied by module.
        self._readlike_patch = patch.object(
            api, "_AI_READ_LIKE",
            tuple(api._AI_READ_LIKE) + tuple(
                "/api/ext/sre/pilot/" + a for a in self.ROUTES),
        )
        self._readlike_patch.start()
        self.addCleanup(self._readlike_patch.stop)
        self.fx.register()
        self._seed()

    def _seed(self):
        self.fx.pilot.put("hq", "service", "checkout", {
            "code": "checkout", "name": "checkout",
            "lifecycle": "active", "catalog_revision": 1,
            "created": NOW - 100}, "admin")
        for d in range(20):
            for h in range(24):
                ts = NOW - 20 * DAY + d * DAY + h * (DAY // 24) + 1
                self.fx.pilot.put("hq", "sample", "smp-%d-%d" % (d, h), {
                    "code": "checkout", "ts": ts, "total": 100 + d,
                    "good": 99 + d, "sli": "availability",
                    "event_id": "smp-%d-%d" % (d, h), "created": ts}, "admin")

    def request(self, method, action, payload=None, sid=None, expected=200):
        import http.client
        import urllib.parse
        connection = http.client.HTTPConnection(*self.fx.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        path = "/api/ext/sre/pilot/" + action
        if method == "GET" and payload:
            path += "?" + urllib.parse.urlencode(payload)
        connection.request(method, path,
                           json.dumps(payload) if method != "GET" and payload is not None else None,
                           headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def test_http_measured_estimated_separate_and_estimated_not_fact(self):
        result = self.request("GET", "capacity_cost_view",
                              {"service": "checkout", "days": 20,
                               "bucket_seconds": 3600,
                               "unit_cost_per_request": 0.002},
                              sid=self.fx.writer)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["action"], "analysis_only")
        self.assertFalse(result["auto_scaling"])
        self.assertFalse(result["estimate_is_fact"])
        self.assertIn("water_level", result["measured"])
        self.assertIn("trend", result["measured"])
        cost = result["estimated"]["cost"]
        self.assertFalse(cost["estimate_is_fact"])
        self.assertIn("估算，非事实", cost["note"])
        self.assertGreater(cost["value"], 0)
        # 置信区间回源阶段21 OLS
        self.assertEqual(result["measured"]["trend"]["confidence_z"], 1.96)
        self.assertEqual(result["measured"]["trend"]["method"], "ordinary_least_squares")

    def test_http_viewer_read_ok_but_scenario_denied_and_missing_factor_unknown(self):
        viewer_view = self.request("GET", "capacity_cost_view",
                                   {"service": "checkout", "days": 20,
                                    "bucket_seconds": 3600},
                                   sid=self.fx.viewer)
        self.assertEqual(viewer_view["status"], "partial")
        self.assertEqual(viewer_view["estimated"]["cost"]["source"], "missing")
        self.assertIsNone(viewer_view["estimated"]["cost"]["value"])
        self.assertIn("cost", viewer_view["excluded_columns"])
        # Viewer cannot run what-if (needs sre_source:configure).
        self.request("POST", "capacity_cost_scenario",
                     {"service": "checkout", "days": 20, "bucket_seconds": 3600,
                      "unit_cost_per_request": 0.001, "traffic_multiplier": 2},
                     sid=self.fx.viewer, expected=403)
        # No explicit traffic multiplier -> rejected even for admin.
        body = self.request("POST", "capacity_cost_scenario",
                            {"service": "checkout", "days": 20,
                             "bucket_seconds": 3600, "unit_cost_per_request": 0.001},
                            sid=self.fx.writer, expected=400)
        self.assertEqual(body["code"], "missing_scenario_parameter")

    def test_http_what_if_scenario_is_read_only_and_tenant_isolated(self):
        before = self.fx.repo._q("SELECT count(*) AS n FROM ext_entities", ())[0]["n"]
        scenario = self.request("POST", "capacity_cost_scenario",
                                {"service": "checkout", "days": 20,
                                 "bucket_seconds": 3600,
                                 "unit_cost_per_request": 0.001,
                                 "traffic_multiplier": 3},
                                sid=self.fx.writer)
        after = self.fx.repo._q("SELECT count(*) AS n FROM ext_entities", ())[0]["n"]
        self.assertEqual(before, after)  # no external writes
        self.assertEqual(scenario["scenario"], "what_if_estimate")
        self.assertFalse(scenario["estimate_is_fact"])
        self.assertEqual(scenario["actor"], "admin")
        self.assertEqual(scenario["estimated"]["cost"]["parameters"]["traffic_multiplier"], 3.0)
        # Other tenant cannot see hq services/cost.
        other = self.request("GET", "capacity_cost_report", sid=self.fx.other)
        self.assertEqual(other["services"], [])
        self.assertEqual(other["tenant"], "prov-a")
        other_view = self.request("GET", "capacity_cost_view",
                                  {"service": "checkout", "days": 20},
                                  sid=self.fx.other, expected=404)
        self.assertEqual(other_view["code"], "service_not_found")

    def test_http_explain_never_auto_scales(self):
        explained = self.request("GET", "capacity_cost_explain", sid=self.fx.viewer)
        self.assertEqual(explained["status"], "ok")
        self.assertFalse(explained["auto_scaling"])
        self.assertIn("估算，非事实", explained["estimate_policy"])
        self.assertEqual(explained["forecast_method"], "stage21:ordinary_least_squares")


if __name__ == "__main__":
    unittest.main()
