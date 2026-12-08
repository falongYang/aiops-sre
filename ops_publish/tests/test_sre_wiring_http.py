"""Stage 15/17 — real loopback HTTP through the CENTRAL Pilot dispatch
(no test-internal handle patch). Proves api.py + sre_pilot.py wiring is live."""
import unittest

import test_sre_collectors as collectors
from service.sre_review_ops import DEFAULT_SECTIONS


class WiringHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c = collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f = self.c.fixture

    def req(self, method, action, payload=None, sid=None, expected=200):
        return self.c.request(method, action, payload, sid=sid or self.f.writer, expected=expected)

    def test_stage15_central_wiring(self):
        # Save template + write through real dispatch (no patched handle).
        tpl = self.req('POST', 'postmortem_template_save',
                       {"template": "default", "name": "Standard",
                        "sections": DEFAULT_SECTIONS, "request_id": "w-tpl"})
        self.assertEqual(tpl["version"], 1)
        self.req('GET', 'postmortem_template_list', {}, sid=self.f.viewer)
        summary = self.req('GET', 'review_summary', {}, sid=self.f.viewer)
        self.assertIn("incidents_closed", summary)
        # Viewer may not write.
        self.req('POST', 'postmortem_template_save',
                 {"template": "x", "name": "x", "sections": DEFAULT_SECTIONS},
                 sid=self.f.viewer, expected=403)
        # Other tenant isolated.
        other = self.req('GET', 'review_summary', {}, sid=self.f.other)
        self.assertEqual(other.get("incidents_closed"), 0)

    def test_stage17_central_wiring(self):
        event = {"service": "checkout", "source": "ci", "event_id": "w-e1",
                 "event_type": "deployment", "ts": int(self.f.now) - 10,
                 "version": "v1", "duration_seconds": 60, "outcome": "success"}
        created = self.req('POST', 'delivery_ingest', event)
        self.assertIn("event_id", created)
        metrics = self.req('GET', 'delivery_metrics?service=checkout&days=7', sid=self.f.viewer)
        self.assertIn("deployment_frequency_per_week", metrics)
        # viewer_wang has sre:* but not sre_delivery:write -> 403.
        event2 = dict(event, event_id="w-e2")
        self.req('POST', 'delivery_ingest', event2, sid=self.f.viewer, expected=403)
        # event_import cannot masquerade as a real deployment.
        self.req('POST', 'delivery_ingest', dict(event2, event_id="w-e3",
                 execution_mode="event_import"), expected=400)


if __name__ == '__main__':
    unittest.main()
