"""阶段32 异常检测与趋势告警 —— 专项单测（真实样本回源、确定性、权限）。"""
import unittest

import test_sre_integration as integration
from service import sre_anomaly as anomaly

NOW = 1_760_000_000.0


class AnomalyUnitTests(unittest.TestCase):
    def setUp(self):
        self.fx = integration.SREIntegrationTests("test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        self.fx.register()
        self.svc = anomaly.AnomalyService(self.fx.pilot, platform=self.fx.platform, clock=lambda: NOW)

    def _seed(self, tenant="hq", service="checkout", sli="availability", n=14, base=99.0, spikes=None):
        """写入 n 天真实样本；spikes 为 {day_offset_ago: quality_pct}。"""
        spikes = spikes or {}
        for d in range(n):
            pct = spikes.get(d, base)
            good = int(round(pct))
            self.fx.pilot.ingest("sample", tenant, {"code": service},
                                 dict(source="probe", event_id="anom-%d" % d, sli=sli,
                                      ts=NOW - d * 86400, total=100, good=good),
                                 NOW, "admin")

    def test_01_detect_no_history_unknown(self):
        out = self.svc.detect("hq", {"service": "checkout"}, NOW)
        self.assertEqual(out["status"], "unknown")
        self.assertEqual(out["anomalies"], [])
        self.assertIn("样本数", out["reason"])
        self.assertEqual(out["source"], "pilot_sample")

    def test_02_detect_sparse_history_unknown(self):
        self._seed(n=3)
        out = self.svc.detect("hq", {"service": "checkout"}, NOW)
        self.assertEqual(out["status"], "unknown")
        self.assertEqual(out["anomalies"], [])
        self.assertIn("样本数", out["reason"])

    def test_03_detect_real_spike(self):
        self._seed(n=14, base=99.0, spikes={0: 60.0})
        out = self.svc.detect("hq", {"service": "checkout", "z_threshold": 2.0}, NOW)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(len(out["anomalies"]), 1)
        a = out["anomalies"][0]
        self.assertEqual(a["value"], 60.0)
        self.assertAlmostEqual(a["baseline"], 99.0, places=4)
        self.assertGreater(a["score"], 2.0)  # sigma=0 时退化为绝对偏差
        self.assertIn("sigma=0", out["formula"])

    def test_04_detect_deterministic_and_no_fabrication(self):
        self._seed(n=14, base=99.0)
        p = {"service": "checkout", "z_threshold": 2.0}
        a = self.svc.detect("hq", p, NOW)
        b = self.svc.detect("hq", p, NOW)
        self.assertEqual(a, b)
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        self.assertEqual(a["anomalies"], [])

    def test_05_trend_real_degradation(self):
        # 今天=99，最老=86：spikes 的 key 是距今天数，故 value=86+d
        self._seed(n=14, spikes={d: 86.0 + d for d in range(14)})
        out = self.svc.trend("hq", {"service": "checkout", "slope_threshold": 0.5}, NOW)
        self.assertEqual(out["status"], "ok")
        self.assertAlmostEqual(out["slope"], -1.0, places=4)
        self.assertTrue(out["change"])
        self.assertEqual(out["direction"], "degrading")
        self.assertIn("y=a+b*t", out["formula"])

    def test_06_trend_stable_no_change(self):
        self._seed(n=14, base=99.0)
        out = self.svc.trend("hq", {"service": "checkout"}, NOW)
        self.assertEqual(out["status"], "ok")
        self.assertFalse(out["change"])
        self.assertEqual(out["direction"], "stable")

    def test_07_report_side_by_side_and_tenant_isolation(self):
        self._seed(n=14, base=99.0, spikes={0: 60.0})
        out = self.svc.report("hq", {"service": "checkout"}, NOW)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["detect"]["status"], "ok")
        self.assertEqual(out["trend"]["status"], "ok")
        self.assertIn("阶段10燃尽", out["stage10_burn_comparison"]["note"])
        miss = self.svc.report("prov-a", {"service": "checkout"}, NOW)
        self.assertEqual(miss["status"], "unknown")
        self.assertEqual(miss["detect"]["sample_count"], 0)

    def test_08_handle_permissions_fail_closed(self):
        with self.assertRaises(anomaly.AnomalyError) as e:
            self.svc.handle("POST", "anomaly_detect", "hq", "viewer_wang", {"service": "checkout"}, NOW)
        self.assertEqual(e.exception.status, 403)
        out = self.svc.handle("GET", "anomaly_report", "hq", "viewer_wang", {"service": "checkout"}, NOW)
        self.assertEqual(out["status"], "unknown")
        bare = anomaly.AnomalyService(self.fx.pilot, platform=type("P", (), {"iam": None})(), clock=lambda: NOW)
        with self.assertRaises(anomaly.AnomalyError) as e2:
            bare.handle("POST", "anomaly_trend", "hq", "admin", {"service": "checkout"}, NOW)
        self.assertEqual(e2.exception.status, 403)

    def test_09_handle_overrides_payload_identity(self):
        payload = {"service": "checkout", "user": "attacker", "tenant": "prov-a"}
        out = self.svc.handle("POST", "anomaly_detect", "hq", "admin", dict(payload), NOW)
        self.assertEqual(out["tenant"], "hq")
        # handle 必须在自己的 payload 副本上覆盖 user，不得篡改调用方对象；
        # 下游 analyze 收到的身份为会话 user（见指纹不含 user）。
        self.assertEqual(payload["user"], "attacker")

    def test_10_invalid_inputs(self):
        for field, value in (("window", 3), ("z_threshold", -1), ("slope_threshold", 0)):
            with self.assertRaises(anomaly.AnomalyError):
                method = "trend" if field == "slope_threshold" else "detect"
                getattr(self.svc, method)("hq", {"service": "checkout", field: value}, NOW)
        with self.assertRaises(anomaly.AnomalyError) as e:
            self.svc.handle("POST", "unknown_action", "hq", "admin", {}, NOW)
        self.assertEqual(e.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
