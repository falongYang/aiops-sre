"""Stage 21 — real loopback HTTP: capacity analysis from real samples, ACL,
no prediction without history, tenant isolation."""
import unittest

import test_sre_collectors as collectors


class CapacityHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c = collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f = self.c.fixture

    def request(self, method, path, payload=None, sid=None, expected=200):
        return self.c.request(method, path, payload, sid=sid or self.f.writer, expected=expected)

    def seed(self, days=20, per_day=24, total=100):
        # Register sample events directly through the real API using a collector token.
        token = self.c.activate(self.c.create())
        for d in range(days):
            for h in range(per_day):
                ts = int(self.f.now) - days * 86400 + d * 86400 + h * (86400 // per_day) + 1
                event = self.c.sample(event_id="cap%d_%d" % (d, h), ts=ts,
                                      good=total, total=total)
                self.c.request('POST', 'sample', event, token=token, expected=200)

    def test_capacity_from_real_history_and_acl(self):
        self.seed(days=20)
        # Viewer can read analysis (ext:read), no ext:admin needed.
        result = self.request('POST', 'capacity_analysis',
                              {"service": "checkout", "days": 20, "bucket_seconds": 3600,
                               "capacity": 1.0, "forecast_days": 7}, sid=self.f.viewer)
        self.assertEqual(result["service"], "checkout")
        self.assertEqual(result["tenant"], "hq")
        self.assertGreater(result["sample_count"], 0)
        self.assertFalse(result["auto_scaling"])
        self.assertEqual(result["action"], "analysis_only")
        self.assertIsNotNone(result["water_level"]["peak_rate_per_second"])
        self.assertIsNotNone(result["trend"]["prediction"])
        self.assertEqual(len(result["trend"]["prediction"]), 7)

    def test_no_prediction_without_history_and_tenant_isolation(self):
        result = self.request('POST', 'capacity_analysis',
                              {"service": "checkout", "days": 30, "bucket_seconds": 3600})
        self.assertIsNone(result["trend"]["prediction"])
        self.request('POST', 'capacity_analysis',
                     {"service": "checkout", "days": 30}, sid=self.f.other, expected=400)
        self.request('POST', 'capacity_analysis',
                     {"service": "ghost", "days": 30}, expected=400)


if __name__ == '__main__':
    unittest.main()
