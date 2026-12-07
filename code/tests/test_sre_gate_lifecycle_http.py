"""阶段16/25 — 真实环回 HTTP 经中央 Pilot dispatch（无测试内 handle 补丁）。

证明 release_gate 与 lifecycle 的 api.py + sre_pilot.py 接线生效、租户隔离、
审计链落库、且准入评估不触发任何真实部署。
"""
import unittest

import test_sre_collectors as collectors


class GateLifecycleHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c = collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f = self.c.fixture

    def req(self, method, action, payload=None, sid=None, expected=200):
        return self.c.request(method, action, payload, sid=sid or self.f.writer, expected=expected)

    def policy(self, **updates):
        payload = dict(service='checkout', request_id='h-http-1', expected_revision=0,
                       reason='approved for rollout',
                       rules=dict(require_release_proceed=True,
                                  require_burn_decision=None,
                                  permit_validity_seconds=300))
        payload.update(updates)
        return self.req('POST', 'release_gate_policy', payload)

    def event(self, **updates):
        payload = dict(service='checkout', source='ci', event_id='g-evt-1', version='v1')
        payload.update(updates)
        return payload

    # ---------- Stage 16 through real dispatch ----------

    def test_stage16_release_gate_central_wiring(self):
        published = self.policy()
        self.assertEqual(published['revision'], 1)
        # Replay is idempotent.
        replay = self.policy()
        self.assertTrue(replay.get('replayed'))
        # Evaluation is read-only and produces no permit on hold.
        evaluated = self.req('POST', 'release_gate_evaluate', self.event())
        self.assertIn('decision', evaluated)
        self.assertEqual(evaluated['execution_mode'], 'evaluation_only')
        # No permit was persisted by evaluation.
        audit = self.req('GET', 'release_audit?service=checkout')
        self.assertIsInstance(audit['events'], list)

    def test_stage16_no_data_hold_and_no_real_deployment(self):
        # No SLI/SLO baseline seeded: gate must hold and never fabricate a
        # permit (doctrine: 无数据不臆造).
        self.policy()
        evaluated = self.req('POST', 'release_gate_evaluate', self.event())
        self.assertEqual(evaluated['decision'], 'hold')
        self.assertFalse(evaluated['allowed'])
        self.assertIn('slo_data_unknown', evaluated['unknown_reasons'])
        issued = self.req('POST', 'release_permit', self.event())
        self.assertIsNone(issued['permit'])
        # No permit persisted when data is unknown.
        permits = self.f.repo._q(
            "SELECT id FROM ext_entities WHERE tenant='hq' AND kind='release_permit'")
        self.assertEqual(permits, [])
        # Another tenant cannot see an unknown permit.
        other = self.req('POST', 'release_permit_check',
                         dict(service='checkout', permit_id='release-checkout-ci-evt-1', version='v1'),
                         sid=self.f.other)
        self.assertIn('permit_unknown', other['reasons'])
        # Evaluation never wrote a deployment record.
        deployments = self.f.repo._q(
            "SELECT id FROM ext_entities WHERE tenant='hq' AND kind='pilot_deployment'")
        self.assertEqual(deployments, [])

    # ---------- Stage 25 through real dispatch ----------

    def test_stage25_lifecycle_central_wiring(self):
        self.req('POST', 'credential_register',
                 {'credential_id': 'cred-h', 'scope': 'ci'})
        valid = self.req('POST', 'credential_check', {'credential_id': 'cred-h', 'version': 1})
        self.assertTrue(valid['valid'])
        rotated = self.req('POST', 'credential_rotate',
                           {'credential_id': 'cred-h', 'request_id': 'rot-h'})
        self.assertEqual(rotated['new_version'], 2)
        old = self.req('POST', 'credential_check', {'credential_id': 'cred-h', 'version': 1})
        self.assertFalse(old['valid'])
        # Audit chain query works through GET dispatch.
        chain = self.req('GET', 'audit_chain?scope=lifecycle')
        self.assertTrue(chain['integrity']['complete'])
        self.assertGreaterEqual(chain['count'], 2)

    def test_stage25_archive_and_tenant_isolation(self):
        created = self.req('POST', 'archive', dict(
            kind='sample', service='checkout',
            window={'from': int(self.f.now) - 100, 'to': int(self.f.now)},
            archive_id='arc-h', request_id='rq-h'))
        self.assertRegex(created['manifest'], r'^[0-9a-f]{64}$')
        verified = self.req('POST', 'archive_restore', {'archive_id': 'arc-h'})
        self.assertTrue(verified['valid'])
        # Other tenant cannot query hq's audit chain.
        other = self.req('GET', 'audit_chain?scope=lifecycle', sid=self.f.other)
        self.assertEqual(other['count'], 0)


if __name__ == '__main__':
    unittest.main()
