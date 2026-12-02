import unittest
from datetime import datetime, timezone

from service.sre_review import month_window, release_at, review_incidents, review_slis


def at(day):
    return datetime(2026, 11, day, tzinfo=timezone.utc).timestamp()


class ReliabilityReviewTests(unittest.TestCase):
    def test_month_window_and_future_rejection(self):
        self.assertEqual(month_window("2026-11", at(20)), ("2026-11", at(1), at(20)))
        with self.assertRaises(ValueError):
            month_window("2026-12", at(20))
        with self.assertRaises(ValueError):
            month_window("2026-13", at(20))

    def test_period_metrics_ignore_later_events_keep_older_overdue_items(self):
        incidents = [
            {"ref": "new", "timeline": [
                {"state": "open", "ts": at(3)}, {"state": "acknowledged", "ts": at(4)},
                {"state": "resolved", "ts": at(20)}], "actions": []},
            {"ref": "older", "timeline": [
                {"state": "open", "ts": at(1)-20}, {"state": "closed", "ts": at(2)}],
             "actions": [{"due": at(10), "completed_at": at(21), "owner": "sre", "action": "fix"}]},
        ]
        result = review_incidents(incidents, at(1), at(20))
        self.assertEqual(result["opened"], 1)
        self.assertEqual(result["mean_ack_seconds"], 86400)
        self.assertIsNone(result["mean_restore_seconds"])
        self.assertEqual(result["overdue"], 1)
        self.assertEqual(result["pending_actions"][0]["incident"], "older")

    def test_release_failure_and_recovery_have_separate_cutoffs(self):
        event = {"failed": False, "outcome": {"failed": True, "recovery_seconds": 13},
                 "failed_at": at(10), "recovered_at": at(25)}
        self.assertFalse(release_at(event, at(10))["failed"])
        self.assertTrue(release_at(event, at(20))["failed"])
        self.assertNotIn("recovery_seconds", release_at(event, at(20)))
        self.assertEqual(release_at(event, at(26))["recovery_seconds"], 13)

    def test_small_sample_preserves_counts_without_attainment(self):
        summary = review_slis([{"sli": "availability", "good": 1, "total": 2}],
                              {"availability": 99.9}, 10)["availability"]
        self.assertEqual(summary["bad"], 1)
        self.assertIsNone(summary["actual"])
