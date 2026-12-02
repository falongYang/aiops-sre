"""Regression coverage for the durable SRE reliability loop."""
import tempfile
import time
import unittest

from service.db import Repo
from service.ext import PlatformService
from service.sre_pilot import Pilot


class ClosedLoopTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.url = 'sqlite:///' + self.directory.name + '/sre.db'
        self.now = time.time()
        self.open()
        self.post('services', name='Checkout', owner='payments', primary='day', backup='lead')

    def open(self):
        self.repo = Repo(self.url)
        self.platform = PlatformService(self.repo, None)
        self.pilot = Pilot(self.platform, clock=lambda: self.now, sender=lambda p: 'accepted')
        self.platform.sre_pilot = self.pilot

    def tearDown(self):
        self.repo.conn.close()
        self.directory.cleanup()

    def post(self, endpoint, tenant='hq', **payload):
        return self.pilot.handle('POST', endpoint, tenant, 'tester', dict(service='checkout', **payload))

    def healthy(self):
        for sli in ('availability', 'latency'):
            self.post('sample', source='agent', event_id=sli, sli=sli, good=10000,
                      total=10000, ts=self.now)

    def gate(self, event='gate-1', **values):
        return self.post('deployment_check', source='ci', event_id=event, version='v1', **values)

    def test_gate_no_data_fresh_stale_and_durable_idempotency(self):
        empty = self.gate()
        self.assertFalse(empty['allowed'])
        self.assertEqual(empty['decision'], 'insufficient_data')
        self.healthy()
        self.assertEqual(self.gate()['id'], empty['id'])
        allowed = self.gate('gate-2')
        self.assertTrue(allowed['allowed'])
        self.repo.conn.close()
        self.open()
        self.assertEqual(self.gate('gate-2')['id'], allowed['id'])
        self.now += 901
        self.assertFalse(self.gate('stale')['allowed'])
        with self.assertRaises(ValueError):
            self.gate('gate-2', tenant='other')

    def test_gate_rejects_exhaustion_and_enforces_matching_fresh_approval(self):
        self.healthy()
        gate = self.gate()
        release = dict(source='ci', event_id='deploy-1', version='v1', failed=False, ts=self.now)
        row = self.post('deployment', gate_id=gate['id'], **release)
        self.assertEqual(row['gate_id'], gate['id'])
        self.now += 301
        with self.assertRaises(ValueError):
            self.post('deployment', gate_id=gate['id'], **dict(release, event_id='deploy-2', ts=self.now))
        # An identical historical event stays idempotent even after the gate expires.
        self.assertEqual(self.post('deployment', gate_id=gate['id'], **release)['id'], row['id'])
        self.post('sample', source='agent', event_id='bad', sli='availability', good=0,
                  total=10000, ts=self.now)
        self.assertEqual(self.gate('bad')['decision'], 'hold')

    def incident(self):
        self.post('sample', source='agent', event_id='bad', sli='availability', good=0,
                  total=100, ts=self.now)
        self.post('evaluate')
        return self.pilot.incidents('hq', 'checkout')[0]

    def test_multiple_actions_notes_and_run_idempotency_survive_restart(self):
        incident = self.incident()
        ref = incident['ref']
        for state in ('acknowledged', 'resolved', 'closed'):
            self.post('incident', ref=ref, state=state, note='investigated', owner='sre',
                      action='fix', due=self.now + 60)
        action = dict(ref=ref, action_id='fix-2', owner='payments', action='add guard', due=self.now + 30)
        self.post('action_add', **action)
        self.assertEqual(len(self.post('action_add', **action)['actions']), 2)
        done = self.post('action_complete', ref=ref, action_id='fix-2', note='verified')
        self.assertNotIn('completed_at', done['actions'][0])
        self.assertEqual(done['actions'][1]['completed_by'], 'tester')
        note = dict(ref=ref, event_id='note-1', note='root cause confirmed')
        self.post('timeline', **note)
        self.assertEqual(len(self.post('timeline', **note)['timeline']), 5)
        run = self.post('run', ref=ref, playbook='collect_diagnostics', source='manual', event_id='run-1')
        self.assertEqual(run['execution_mode'], 'read_only')
        self.assertEqual(run['status'], 'completed')
        self.repo.conn.close()
        self.open()
        self.assertEqual(self.post('run', ref=ref, playbook='collect_diagnostics', source='manual', event_id='run-1')['id'], run['id'])
        self.assertEqual(self.pilot.read('incidents', 'hq', {'code': 'checkout'}, self.now)['mean_restore_seconds'], 0)

    def test_sender_exception_is_persisted_and_retried(self):
        def broken(payload):
            raise OSError('offline')
        self.pilot.sender = broken
        incident = self.incident()
        self.assertEqual(incident['notifications'][0]['result'], 'failed')
        self.now += 61
        self.pilot.sender = lambda p: 'accepted'
        self.post('evaluate')
        self.assertEqual(self.pilot.incidents('hq', 'checkout')[0]['notifications'][-1]['result'], 'accepted')

    def test_legacy_simulation_does_not_report_success(self):
        result = self.platform._run_playbook('hq', {'id': 'pb', 'name': 'test', 'actions': [
            {'type': 'script', 'command': 'echo hello'}]}, {}, 'tester')['run']
        self.assertEqual(result['status'], 'simulated')
        self.assertEqual(result['execution_mode'], 'simulated')


if __name__ == '__main__':
    unittest.main()
