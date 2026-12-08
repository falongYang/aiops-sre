"""Stage 21 — capacity analysis over real history; no prediction without coverage."""
import math
import unittest

from service import sre_capacity as cap


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.now = 10 * 86400

    def samples(self, days=30, per_day=24, total=100):
        rows = []
        for d in range(days):
            for h in range(per_day):
                # Anchor inside (now - days*86400, now]; each day has `per_day`
                # evenly spaced buckets so coverage is complete.
                ts = self.now - days * 86400 + d * 86400 + h * (86400 // per_day) + 1
                rows.append({"ts": ts, "total": total + d, "good": total + d - 1})
        return rows

    def test_water_level_recomputable_and_saturation(self):
        agg = cap.bucketize(self.samples(days=20), now=self.now, days=20,
                            bucket_seconds=3600)
        level = cap.water_level(agg, capacity=50)
        self.assertAlmostEqual(level["peak_rate_per_second"], (100 + 19) / 3600, places=6)
        self.assertEqual(level["saturated"], False)
        self.assertAlmostEqual(level["coverage"], 1.0)
        self.assertEqual(level["observed_buckets"], 20 * 24)
        saturated = cap.water_level(agg, capacity=0.001)
        self.assertTrue(saturated["saturated"])
        with self.assertRaises(cap.CapacityError):
            cap.water_level(agg, capacity=-1)

    def test_forecast_from_real_history_with_confidence_band(self):
        result = cap.analyze(self.samples(days=30), now=self.now, days=30,
                             bucket_seconds=3600, capacity=1.0, forecast_days=7)
        self.assertIsNotNone(result["trend"]["prediction"])
        self.assertEqual(len(result["trend"]["prediction"]), 7)
        for point in result["trend"]["prediction"]:
            self.assertLessEqual(point["low"], point["predicted_total"])
            self.assertLessEqual(point["predicted_total"], point["high"])
        self.assertEqual(result["trend"]["method"], "ordinary_least_squares")
        self.assertTrue(result["trend"]["recomputable"])
        self.assertFalse(result["auto_scaling"])
        self.assertEqual(result["action"], "analysis_only")

    def test_insufficient_history_returns_no_prediction(self):
        short = cap.analyze(self.samples(days=5), now=self.now, days=30,
                            bucket_seconds=3600, forecast_days=7)
        self.assertIsNone(short["trend"]["prediction"])
        self.assertIn("历史不足", short["trend"]["reason"])
        sparse = self.samples(days=30, per_day=1)
        sparse_result = cap.analyze(sparse, now=self.now, days=30,
                                    bucket_seconds=3600, forecast_days=7)
        self.assertIsNone(sparse_result["trend"]["prediction"])

    def test_bad_inputs_and_invalid_rows_skipped(self):
        with self.assertRaises(cap.CapacityError):
            cap.bucketize([], now=self.now, days=0, bucket_seconds=3600)
        with self.assertRaises(cap.CapacityError):
            cap.bucketize([], now=self.now, days=30, bucket_seconds=7)
        rows = [{"ts": "bad", "total": 10}, {"ts": 100, "total": -5},
                {"ts": self.now - 1, "total": 10, "good": 8}]
        agg = cap.bucketize(rows, now=self.now, days=1, bucket_seconds=86400)
        self.assertEqual(sum(b["total"] for b in agg["series"]), 10)
        with self.assertRaises(cap.CapacityError):
            cap.analyze([], now=self.now, forecast_days=0)


if __name__ == '__main__':
    unittest.main()
