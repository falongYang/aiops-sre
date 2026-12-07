"""阶段32 异常检测动作的**真实 loopback HTTP** 测试。

沿用 test_sre_drill_http.py 口径：真实 ThreadingHTTPServer + api.Handler +
SQLite 临时库；仅在实例级打桩 platform.api_get/api_post，把 anomaly 动作
派发到 AnomalyService.handle。中央接线由 lead 统一做，本测试不改共享文件。
"""

import unittest

import test_sre_integration as integration
import service.sre_anomaly as anomaly

NOW = 1_760_000_000.0
ACTIONS = {"anomaly_detect", "anomaly_trend", "anomaly_report"}


class AnomalyHttpTests(unittest.TestCase):
    def setUp(self):
        self.fx = integration.SREIntegrationTests("test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        self.svc = anomaly.AnomalyService(self.fx.pilot, platform=self.fx.platform, clock=lambda: NOW)
        self.orig_get = self.fx.platform.api_get
        self.orig_post = self.fx.platform.api_post

        def api_get(path, qs, session):
            action = path.rsplit("/", 1)[-1]
            if action in ACTIONS:
                try:
                    return 200, self.svc.handle("GET", action, session["tenant"], session["user"], qs, NOW)
                except anomaly.AnomalyError as exc:
                    return exc.status, {"error": str(exc), "code": exc.code}
            return self.orig_get(path, qs, session)

        def api_post(path, p, session):
            action = path.rsplit("/", 1)[-1]
            if action in ACTIONS:
                try:
                    return 200, self.svc.handle("POST", action, session["tenant"], session["user"], p, NOW)
                except anomaly.AnomalyError as exc:
                    return exc.status, {"error": str(exc), "code": exc.code}
            return self.orig_post(path, p, session)

        self.fx.platform.api_get = api_get
        self.fx.platform.api_post = api_post
        self.fx.register()

    def _seed(self, n=14, tenant="hq"):
        for d in range(n):
            self.fx.pilot.ingest("sample", tenant, {"code": "checkout"},
                                 dict(source="probe", event_id="anom-%d" % d, sli="availability",
                                      ts=NOW - d * 86400, total=100, good=99), NOW, "admin")

    def test_http_01_detect_no_history_unknown_not_fabricated(self):
        out = self.fx.request("POST", "anomaly_detect", {"service": "checkout"}, self.fx.writer)
        self.assertEqual(out["status"], "unknown")
        self.assertEqual(out["anomalies"], [])
        self.assertIn("样本数", out["reason"])

    def test_http_02_writer_detect_viewer_report_tenant_isolation(self):
        self._seed(n=14)
        out = self.fx.request("POST", "anomaly_detect", {"service": "checkout"}, self.fx.writer)
        self.assertEqual(out["status"], "ok")
        report = self.fx.request("GET", "anomaly_report?service=checkout", None, self.fx.viewer)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["detect"]["status"], "ok")
        # 另一租户看不到 hq 样本 → unknown
        other = self.fx.request("POST", "anomaly_report", {"service": "checkout"}, self.fx.other)
        self.assertEqual(other["status"], "unknown")
        self.assertEqual(other["detect"]["sample_count"], 0)

    def test_http_03_anonymous_401_and_viewer_write_403(self):
        self.fx.request("GET", "anomaly_report?service=checkout", None, expected=401)
        self.fx.request("POST", "anomaly_detect", {"service": "checkout"},
                        self.fx.viewer, expected=403)


if __name__ == "__main__":
    unittest.main()
