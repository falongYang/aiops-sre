"""阶段24：SRE 报告与快照 —— 真实环回 HTTP 验证。

Central wiring（api.py / ext.py / sre_pilot.py）由 lead 在报告后统一接入，
此处仅在实例级 patch pilot.handle，把 report 动作路由到 ReportService，
与 test_sre_review_ops.py 的 Stage15HTTPTests 同款做法，不触碰共享文件。
"""
import base64
import hashlib
import json
import unittest
from unittest.mock import patch

from service import api
from service import sre_report as r
import test_sre_integration as integration

NOW = 1_760_000_000.0
YEAR, MONTH = 2025, 10


def _month_ts(year, month, day=15, hour=12):
    import datetime as dt
    return dt.datetime(year, month, day, hour, tzinfo=dt.timezone.utc).timestamp()


TARGET_TS = _month_ts(YEAR, MONTH)
PRIOR_TS = _month_ts(YEAR, MONTH - 1)


class ReportHTTPTests(unittest.TestCase):
    ROUTES = {
        "report_generate", "report_snapshot_save", "report_snapshot_get",
        "report_export", "report_snapshots_list",
    }

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        # 用固定时钟重建 pilot，使月份过滤与报告窗口可预测；保留同一 platform/repo。
        from service.sre_pilot import Pilot
        self.fx.pilot = Pilot(self.fx.platform, clock=lambda: NOW,
                              sender=lambda payload: "accepted")
        self.fx.platform.sre_pilot = self.fx.pilot
        # The API uses APP["iam"] directly and never sets platform.iam; my
        # ReportService reads platform.iam for the fine-grained export check.
        self.fx.platform.iam = self.fx.iam
        # The viewer's coarse role lacks ext:admin; for this HTTP test the
        # fine-grained ReportService owns the export decision, so grant ext:admin
        # to the role while keeping "sre:*" (which does NOT include sre_report:export).
        self.fx.repo.save_role("http-viewer", ["workbench:view", "sre:*",
                                               "ext:read", "ext:admin"])
        self.fx.repo.save_user("viewer_wang", "View@123", "hq", ["http-viewer"])
        self.fx.iam._load()
        self.fx.viewer = self.fx.iam.sessions.create("viewer_wang", "hq")
        # admin (tenant "*") has "*" -> can export; keep explicit role for
        # clarity in case integration ever swaps to a scoped admin.
        self.fx.repo.save_role("http-admin", ["*", "sre_report:export"])
        self.fx.repo.save_user("admin", "Admin@123", "*", ["http-admin"])
        self.fx.iam._load()
        self.fx.writer = self.fx.iam.sessions.create("admin", "hq")
        self.fx.other = self.fx.iam.sessions.create("admin", "prov-a")
        original = self.fx.pilot.handle
        self.service = r.ReportService(self.fx.pilot, platform=self.fx.platform,
                                       clock=lambda: NOW)

        def handle(method, action, tenant, user, payload, **kwargs):
            if action in self.ROUTES:
                return self.service.handle(method, action, tenant, user, payload, **kwargs)
            return original(method, action, tenant, user, payload, **kwargs)

        self.fx.pilot.handle = handle
        # Central wiring is owned by the lead. Locally patch the fixture's ext
        # dispatcher so GET forwards snapshot_id and report actions bypass the
        # legacy ext:admin gate (my ReportService does its own export check).
        platform = self.fx.platform
        original_get = platform.api_get
        original_post = platform.api_post

        def api_get(path, qs, session):
            if path.startswith("/api/ext/sre/pilot/") and \
                    path.rsplit("/", 1)[-1] in self.ROUTES:
                q = qs if isinstance(qs, dict) else {}
                first = lambda k: (q.get(k) or [""])[0]
                payload = {"snapshot_id": first("snapshot_id"),
                           "year": first("year"), "month": first("month"),
                           "service": first("service")}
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
        # The API layer's coarse ext:read/ext:admin gate would otherwise block
        # the viewer before ReportService's fine-grained sre_report:export check
        # runs. Treat report actions as read-like (viewer has ext:read) so the
        # permission decision rests solely in ReportService, per the design.
        self._readlike_patch = patch.object(
            api, "_AI_READ_LIKE",
            tuple(api._AI_READ_LIKE) + tuple(
                "/api/ext/sre/pilot/" + a for a in self.ROUTES),
        )
        self._readlike_patch.start()
        self.addCleanup(self._readlike_patch.stop)
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
        import http.client
        connection = http.client.HTTPConnection(*self.fx.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        path = "/api/ext/sre/pilot/" + action
        if method == "GET" and payload:
            import urllib.parse
            path += "?" + urllib.parse.urlencode(payload)
        connection.request(method, path,
                           json.dumps(payload) if method != "GET" and payload is not None else None,
                           headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def _seed(self):
        self.fx.pilot.put("hq", "incident", "inc-http", {
            "code": "inc-http", "ref": "INC-HTTP", "service": "checkout",
            "state": "已关闭", "severity": "P1", "created": TARGET_TS,
            "authorization": "Bearer shh-secret-token-shh",
        }, "admin")
        self.fx.pilot.put("hq", "pilot_ci_delivery", "d-http", {
            "code": "d-http", "ref": "CI-HTTP", "service": "checkout",
            "status": "success", "created": TARGET_TS,
        }, "admin")
        self.fx.pilot.put("hq", "incident", "old-http", {
            "code": "old-http", "ref": "OLD-HTTP", "service": "checkout",
            "state": "已关闭", "severity": "P3", "created": PRIOR_TS,
        }, "admin")

    def test_http_generate_snapshot_get_export_identical_and_redacted(self):
        self._seed()
        # 真实记录聚合，证据与分母可追踪，上月记录不混入。
        report = self.request("POST", "report_generate",
                              {"year": YEAR, "month": MONTH}, sid=self.fx.writer)
        self.assertEqual(report["status"], "ok")
        incident_evidence = report["metrics"]["incidents"]["evidence"]
        self.assertEqual({e["ref"] for e in incident_evidence}, {"INC-HTTP"})
        self.assertEqual(report["metrics"]["delivery"]["denominator_value"], 1)
        self.assertNotIn("OLD-HTTP", json.dumps(report))

        # 保存快照 -> digest 稳定。
        snap = self.request("POST", "report_snapshot_save",
                            {"report": report, "snapshot_id": "snap-http-1",
                             "request_id": "snap-http-req"}, sid=self.fx.writer)
        self.assertEqual(snap["version"], 1)
        fetched = self.request("GET", "report_snapshot_get",
                               {"snapshot_id": "snap-http-1"}, sid=self.fx.writer)
        self.assertTrue(fetched["digest_valid"])
        self.assertEqual(fetched["digest"], snap["digest"])

        # 同一快照导出两次逐字节一致且 digest 相同。
        e1 = self.request("POST", "report_export",
                          {"snapshot_id": "snap-http-1"}, sid=self.fx.writer)
        e2 = self.request("POST", "report_export",
                          {"snapshot_id": "snap-http-1"}, sid=self.fx.writer)
        self.assertEqual(e1["bytes_base64"], e2["bytes_base64"])
        self.assertEqual(e1["digest"], e2["digest"])
        raw_bytes = base64.b64decode(e1["bytes_base64"])
        self.assertEqual(hashlib.sha256(raw_bytes).hexdigest(), e1["digest"])
        # 导出经过脱敏，Bearer 令牌不出现。
        self.assertNotIn("Bearer shh-secret-token-shh", raw_bytes.decode("utf-8"))
        self.assertIn("[已脱敏]", raw_bytes.decode("utf-8"))

    def test_http_viewer_export_denied_and_admin_grant_ok(self):
        self._seed()
        report = self.request("POST", "report_generate",
                              {"year": YEAR, "month": MONTH}, sid=self.fx.writer)
        self.request("POST", "report_snapshot_save",
                     {"report": report, "snapshot_id": "snap-http-2",
                      "request_id": "snap-http-req-2"}, sid=self.fx.writer)
        # 只读访客没有 sre_report:export -> 403。
        denied = self.request("POST", "report_export",
                              {"snapshot_id": "snap-http-2"},
                              sid=self.fx.viewer, expected=403)
        self.assertEqual(denied["code"], "permission_denied")
        # 显式授权后可通过。
        self.fx.repo.save_role("viewer-export", ["workbench:view", "sre:*",
                                                 "ext:read", "ext:admin",
                                                 "sre_report:export"])
        self.fx.repo.save_user("viewer_wang", "unused", "hq", ["viewer-export"])
        self.fx.iam._load()
        sid = self.fx.iam.sessions.create("viewer_wang", "hq")
        ok = self.request("POST", "report_export",
                          {"snapshot_id": "snap-http-2"}, sid=sid)
        self.assertEqual(ok["snapshot_id"], "snap-http-2")

    def test_http_other_tenant_cannot_get_or_export(self):
        self._seed()
        report = self.request("POST", "report_generate",
                              {"year": YEAR, "month": MONTH}, sid=self.fx.writer)
        self.request("POST", "report_snapshot_save",
                     {"report": report, "snapshot_id": "snap-http-3",
                      "request_id": "snap-http-req-3"}, sid=self.fx.writer)
        missing = self.request("GET", "report_snapshot_get",
                               {"snapshot_id": "snap-http-3"},
                               sid=self.fx.other, expected=404)
        self.assertEqual(missing["code"], "snapshot_not_found")
        denied = self.request("POST", "report_export",
                              {"snapshot_id": "snap-http-3"},
                              sid=self.fx.other, expected=404)
        self.assertEqual(denied["code"], "snapshot_not_found")

    def test_http_historical_month_empty_and_idempotent_save(self):
        empty = self.request("POST", "report_generate",
                             {"year": 2022, "month": 3}, sid=self.fx.writer)
        self.assertEqual(empty["status"], "empty")
        for metric in empty["metrics"].values():
            self.assertIsNone(metric["value"])
        first = self.request("POST", "report_snapshot_save",
                             {"report": empty, "snapshot_id": "snap-http-4",
                              "request_id": "snap-http-req-4"}, sid=self.fx.writer)
        replay = self.request("POST", "report_snapshot_save",
                              {"report": empty, "snapshot_id": "snap-http-4",
                               "request_id": "snap-http-req-4"}, sid=self.fx.writer)
        self.assertEqual(first["version"], replay["version"])
        self.assertEqual(first["digest"], replay["digest"])


if __name__ == "__main__":
    unittest.main()
