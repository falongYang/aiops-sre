import time
import unittest

from service.sre_pilot import evaluate, delivery, transition


class PilotTests(unittest.TestCase):
    def test_budget_uses_total_events_and_service_scope(self):
        now = time.time()
        samples = [
            dict(service='a', sli='availability', ts=now-1, good=9, total=10),
            dict(service='a', sli='availability', ts=now-2, good=990, total=990),
            dict(service='b', sli='availability', ts=now-1, good=0, total=1000),
        ]
        result = evaluate(samples, 'a', 'availability', 99, now)
        self.assertAlmostEqual(result['actual'], 99.9)
        self.assertAlmostEqual(result['windows']['1h']['burn'], .1)
        self.assertIsNone(evaluate(samples, 'c', 'availability', 99, now)['actual'])

    def test_multisignal_burn_and_missing_recent_data(self):
        now = time.time()
        events = [dict(service='a', sli='latency', ts=now-1, good=0, total=20)]
        self.assertEqual(evaluate(events, 'a', 'latency', 99, now)['severity'], 'page')
        events[0]['ts'] = now-2000
        self.assertIsNone(evaluate(events, 'a', 'latency', 99, now)['severity'])

    def test_incident_transitions(self):
        self.assertEqual(transition('open', 'acknowledged'), 'acknowledged')
        with self.assertRaises(ValueError):
            transition('open', 'closed')

    def test_delivery_distinguishes_failure_recovery(self):
        events = [dict(ts=100, failed=True, lead_seconds=10, recovery_seconds=50),
                  dict(ts=200, failed=False, lead_seconds=30)]
        result = delivery(events, 300, 1)
        self.assertEqual(result['change_failure_rate'], 50)
        self.assertEqual(result['failure_recovery_seconds'], 50)
        self.assertEqual(result['lead_seconds'], 20)

    def test_persisted_workflow(self):
        import tempfile
        from service.db import Repo
        from service.ext import PlatformService
        from service.sre_pilot import Pilot

        with tempfile.TemporaryDirectory() as directory:
            repo = Repo("sqlite:///" + directory + "/test.db")
            platform = PlatformService(repo, None)
            clock = [time.time()]
            receipts = []
            def send(payload):
                receipts.append(payload["route"])
                return "accepted"
            pilot = Pilot(platform, clock=lambda: clock[0], sender=send)
            def post(endpoint, tenant="hq", **values):
                return pilot.handle("POST", endpoint, tenant, "tester", dict(service="checkout", **values))

            post("services", name="Checkout", owner="payments", primary="day", backup="lead",
                 escalate_seconds=60)
            sample = dict(source="agent", event_id="sample-1", sli="availability",
                          good=0, total=100, ts=clock[0])
            row = post("sample", **sample)
            self.assertEqual(post("sample", **sample)["id"], row["id"])
            with self.assertRaises(ValueError):
                post("sample", **dict(sample, good=1))
            with self.assertRaises(ValueError):
                post("sample", "different-tenant", **sample)

            self.assertEqual(post("evaluate")["release"], "hold")
            clock[0] += 61
            post("evaluate")
            self.assertEqual(receipts, ["primary", "backup"])
            incident, = pilot.incidents("hq", "checkout")
            self.assertEqual(incident["state"], "open")
            for state in ("acknowledged", "resolved", "closed"):
                post("incident", ref=incident["ref"], state=state, note="exercise",
                     owner="payments", action="follow up", due=clock[0] + 60)
            self.assertEqual(pilot.incidents("hq", "checkout")[0]["actions"][0]["owner"], "payments")

            post("deployment", source="ci", event_id="release-1", version="v1", failed=True,
                 ts=clock[0], lead_seconds=20, recovery_seconds=40)
            post("evidence", source="logs", event_id="log-1", kind="log",
                 summary="failed dependency", reference="log-query-1", ts=clock[0])
            run = post("run", playbook="collect_diagnostics")
            self.assertEqual(len(run["result"]["evidence"]), 2)
            self.assertEqual(pilot.read("delivery", "hq", {"code": "checkout"}, clock[0])[
                "failure_recovery_seconds"], 40)
            repo.conn.close()
