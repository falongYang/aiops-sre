"""Backend contracts: budget parity, gates, lifecycle and routing."""
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from service.db import Repo
from service.ext import PlatformService
from service.sre_pilot import Pilot, evaluate


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo('sqlite:///' + self.tmp.name + '/backend.db')
        self.platform = PlatformService(self.repo, None)
        self.now = 1796198400
        self.sent = []
        self.pilot = Pilot(self.platform, clock=lambda: self.now,
                           sender=lambda payload: self.sent.append(payload) or 'accepted')
        self.service = self.post('services', name='Checkout', owner='sre', primary='day', backup='lead')

    def tearDown(self):
        self.repo.conn.close()
        self.tmp.cleanup()

    def post(self, endpoint, **payload):
        return self.pilot.handle('POST', endpoint, 'hq', 'tester', dict(service='checkout', **payload))

    def healthy(self):
        for sli in ('availability', 'latency'):
            self.post('sample', source='probe', event_id=sli, ts=self.now,
                      sli=sli, total=10000, good=10000)

    def test_gate_binds_version_scope_and_expires(self):
        self.healthy()
        gate = self.post('deployment_check', source='ci', event_id='gate', version='v1')
        self.assertTrue(gate['allowed'])
        self.assertEqual(gate['slo_version'], self.service['slo_version'])
        for values in ({'version': 'v2'}, {'gate_id': 'missing'}):
            payload = dict(source='ci', event_id='release', version='v1', failed=False,
                           ts=self.now, gate_id=gate['id'])
            payload.update(values)
            with self.assertRaises(ValueError):
                self.post('deployment', **payload)
        self.post('services', name='Checkout', owner='sre', primary='day', backup='lead', availability=99)
        with self.assertRaises(ValueError):
            self.post('deployment', source='ci', event_id='release', version='v1', failed=False,
                      ts=self.now, gate_id=gate['id'])
        self.assertEqual(len(self.pilot.read('deployment_checks', 'hq', {'code':'checkout'}, self.now)['checks']), 1)

    def test_budget_validation_and_second_default_page_window(self):
        for target in (100, 0, float('nan'), True):
            with self.assertRaises(ValueError):
                evaluate([], 'checkout', 'availability', target, self.now)
        rows = [dict(service='checkout', sli='availability', ts=self.now - 600, total=100, good=99)]
        self.assertEqual(evaluate(rows, 'checkout', 'availability', 99.9, self.now)['severity'], 'page')

    def test_legacy_uses_service_scoped_pilot_counts(self):
        self.post('sample', source='probe', event_id='a', ts=self.now,
                  sli='availability', total=1000, good=990)
        self.platform.sre_pilot = self.pilot
        slo = dict(id='legacy', name='Checkout', service='checkout', sli_type='availability',
                   metric_key='availability', target=99.9, window_days=30)
        with patch('service.ext_sre._now', return_value=self.now):
            old = self.platform._slo_status('hq', slo)
        new = self.pilot.status('hq', self.service, self.now)['slos']['availability']
        self.assertAlmostEqual(old['burn_rate'], new['windows']['1h']['burn'])
        self.assertAlmostEqual(old['error_budget_remaining'], new['remaining'])
        self.assertLess(old['error_budget_remaining'], 0)

    def test_recovery_stops_notification_and_unknown_does_not_rearm(self):
        self.post('sample', source='probe', event_id='bad', ts=self.now,
                  sli='availability', total=100, good=0)
        self.post('evaluate')
        incident = self.pilot.incidents('hq', 'checkout')[0]
        self.now += 901
        self.post('evaluate')
        current = self.pilot.incidents('hq', 'checkout')[0]
        self.assertTrue(current['burn_active'])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(current['state'], 'open')

    def test_run_idempotency_rejects_different_context(self):
        original = self.post('run', playbook='collect_diagnostics', source='manual', event_id='one')
        self.assertEqual(original['execution_mode'], 'read_only')
        self.assertEqual(self.post('run', playbook='collect_diagnostics', source='manual', event_id='one')['id'], original['id'])
        with self.assertRaises(ValueError):
            self.post('run', playbook='collect_diagnostics', source='manual', event_id='one', ref='missing')

    def test_oncall_cross_midnight_and_override(self):
        # 00:00 UTC is 08:00 Asia/Shanghai, inside 22:00-09:00.
        self.now = datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp()
        self.post('services', name='Checkout', owner='sre', primary='day', backup='lead',
                  timezone='Asia/Shanghai', shifts=[dict(start='22:00', end='09:00', primary='night', backup='lead')],
                  overrides=[dict(start=self.now, end=self.now+60, primary='substitute')])
        service = self.pilot.get('hq', 'service', 'checkout')
        self.assertEqual(self.pilot.read('oncall', 'hq', service, self.now)['primary'], 'substitute')
        self.now += 61
        self.assertEqual(self.pilot.read('oncall', 'hq', service, self.now)['primary'], 'night')

    def test_recovery_preview_silence_and_retry_bounds(self):
        self.post('sample', source='probe', event_id='bad', ts=self.now,
                  sli='availability', total=100, good=0)
        self.post('preview')
        self.assertFalse(self.pilot.incidents('hq', 'checkout'))
        self.assertFalse(self.sent)
        self.post('services', name='Checkout', owner='sre', primary='day', backup='lead', silence_until=self.now+10)
        self.post('evaluate')
        self.assertFalse(self.sent)
        self.now += 11
        self.post('evaluate')
        self.assertEqual(len(self.sent), 1)
        # New traffic makes both long and short burn windows healthy.
        self.post('sample', source='probe', event_id='healthy', ts=self.now,
                  sli='availability', total=10000000, good=10000000)
        self.post('evaluate')
        incident = self.pilot.incidents('hq', 'checkout')[0]
        self.assertFalse(incident['burn_active'])
        self.now += 300
        self.post('evaluate')
        self.assertEqual(len(self.sent), 1)

    def test_notes_do_not_shift_restoration_metrics_and_updates_conflict(self):
        self.post('sample', source='probe', event_id='bad', ts=self.now,
                  sli='availability', total=100, good=0)
        self.post('evaluate')
        incident = self.pilot.incidents('hq', 'checkout')[0]
        ref = incident['ref']
        self.now += 10
        self.post('incident', ref=ref, state='acknowledged', note='investigating')
        with self.assertRaises(ValueError):
            self.post('timeline', ref=ref, event_id='stale', note='stale update', expected_version=incident['version'])
        self.now += 10
        self.post('timeline', ref=ref, event_id='note', note='still investigating')
        self.now += 10
        self.post('incident', ref=ref, state='resolved', note='restored')
        self.now += 10
        self.post('timeline', ref=ref, event_id='later', note='confirmed recovery')
        self.now += 1
        report = self.pilot.review('hq', self.service, self.now, None)['incidents']
        self.assertEqual(report['mean_ack_seconds'], 10)
        self.assertEqual(report['mean_restore_seconds'], 30)

    def test_window_boundary_and_legacy_service_isolation(self):
        rows = [dict(service='checkout', sli='availability', ts=self.now-86400*30, total=100, good=0),
                dict(service='checkout', sli='availability', ts=self.now, total=100, good=100),
                dict(service='other', sli='availability', ts=self.now, total=100, good=0)]
        self.assertEqual(evaluate(rows, 'checkout', 'availability', 99.9, self.now)['total'], 100)
        for ts, obj, value in ((self.now, 'checkout', 100), (self.now, 'other', 0)):
            self.repo._exec('INSERT INTO ext_metric_samples (tenant, object_id, metric_key, ts, value) VALUES (?,?,?,?,?)',
                            ('hq', obj, 'availability', ts, value))
        # Unregistered metric-backed SLO is scoped to its own object id.
        slo = dict(service='other', sli_type='availability', metric_key='availability', target=99.9,
                   window_days=30, min_events=1)
        with patch('service.ext_sre._now', return_value=self.now):
            result = self.platform._slo_status('hq', slo)
        self.assertEqual(result['actual'], 0)
        self.assertAlmostEqual(result['burn_rate'], 1000)

    def test_delivery_retry_limit_ack_and_routing_snapshot(self):
        def broken(payload):
            self.sent.append(payload)
            raise OSError('provider unavailable')
        self.pilot.sender = broken
        self.post('sample', source='probe', event_id='bad', ts=self.now,
                  sli='availability', total=100, good=0)
        for _ in range(5):
            self.post('evaluate')
            self.now += 61
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(len({p['delivery_id'] for p in self.sent}), 1)
        self.post('services', name='Checkout', owner='sre', primary='new-day', backup='new-lead')
        # Explicitly verify an existing incident's notification uses its original route version.
        incident = self.pilot.incidents('hq', 'checkout')[0]
        service = self.pilot.get('hq', 'service', 'checkout')
        self.pilot.notify('hq', service, incident, self.now, 'tester')
        self.assertEqual(self.sent[-1]['recipient'], 'lead')
        self.post('incident', ref=incident['ref'], state='acknowledged', note='taken')
        count = len(self.sent)
        self.now += 61
        self.pilot.notify('hq', service, self.pilot.get('hq', 'incident', incident['ref']), self.now, 'tester')
        self.assertEqual(len(self.sent), count)

    def test_action_add_remains_idempotent_after_due_date(self):
        self.post('sample', source='probe', event_id='bad', ts=self.now,
                  sli='availability', total=100, good=0)
        self.post('evaluate')
        incident = self.pilot.incidents('hq', 'checkout')[0]
        payload = dict(ref=incident['ref'], action_id='fix', owner='sre', action='fix', due=self.now+1)
        first = self.post('action_add', **payload)
        self.now += 2
        self.assertEqual(self.post('action_add', **payload)['version'], first['version'])

    def test_preview_replays_without_side_effects(self):
        self.post('sample', source='probe', event_id='bad', ts=self.now-60,
                  sli='availability', total=100, good=0)
        before = self.post('preview', at=self.now-61)
        self.assertEqual(before['slos']['availability']['total'], 0)
        after = self.post('preview', at=self.now)
        self.assertEqual(after['slos']['availability']['total'], 100)
        self.assertFalse(self.pilot.incidents('hq', 'checkout'))
        self.assertFalse(self.sent)

    def test_legacy_queued_notification_is_not_delivery_success(self):
        class Queued:
            def on_alert(self, tenant, alerts):
                return 1
        self.platform.notify = Queued()
        run = self.platform._run_playbook('hq', {'id': 'pb', 'name':'test',
            'actions':[{'type':'notify'}]}, {}, 'tester')['run']
        self.assertEqual(run['status'], 'queued')
        self.assertEqual(run['steps'][0]['status'], 'queued')

    def test_gate_rejects_registered_other_tenant_and_other_service(self):
        self.healthy()
        gate = self.post('deployment_check', source='ci', event_id='gate', version='v1')
        for tenant, service in (('other', 'checkout'), ('hq', 'another')):
            self.pilot.handle('POST', 'services', tenant, 'tester',
                              dict(service=service, name='Other', owner='sre', primary='day', backup='lead'))
            with self.assertRaises(ValueError):
                self.pilot.handle('POST', 'deployment', tenant, 'tester', dict(service=service,
                    source='ci', event_id='release', version='v1', failed=False, ts=self.now, gate_id=gate['id']))

    def test_gate_invalidated_by_policy_change(self):
        self.healthy()
        gate = self.post('deployment_check', source='ci', event_id='gate', version='v1')
        self.post('services', name='Checkout', owner='sre', primary='changed', backup='lead')
        with self.assertRaises(ValueError):
            self.post('deployment', source='ci', event_id='release', version='v1', failed=False,
                      ts=self.now, gate_id=gate['id'])

    def test_fresh_recovery_then_retrigger_creates_one_new_active_incident(self):
        self.post('sample', source='probe', event_id='bad', ts=self.now,
                  sli='availability', total=100, good=0)
        self.post('evaluate')
        self.post('sample', source='probe', event_id='good', ts=self.now,
                  sli='availability', total=10000000, good=10000000)
        self.post('evaluate')
        old = self.pilot.incidents('hq', 'checkout')[0]
        self.assertEqual(old['state'], 'resolved')
        self.now += 1
        self.post('sample', source='probe', event_id='bad-again', ts=self.now,
                  sli='availability', total=10000000, good=0)
        self.post('evaluate')
        self.post('evaluate')
        active = [row for row in self.pilot.incidents('hq', 'checkout') if row['state'] == 'open']
        self.assertEqual(len(active), 1)
        self.assertNotEqual(active[0]['ref'], old['ref'])
        self.assertEqual(len(self.sent), 2)

    def test_legacy_policy_requires_quality_and_both_windows(self):
        self.platform.save_entity('hq', 'slo_alert_policy', {
            'id':'policy', 'enabled':1, 'burn_threshold':14.4}, 'tester')
        for quality in ('stale', 'fresh'):
            burn = dict(id='slo', actual=50, quality=quality, burn_rate=500,
                        error_budget_remaining=-100, windows={
                            '1h':{'burn':500}, '5m':{'burn':None}})
            with patch.object(self.platform, 'config_seed'), patch.object(self.platform, 'sre_burn', return_value={'burns':[burn]}):
                self.assertEqual(self.platform.sre_policy_evaluate('hq')['triggered'], 0)


if __name__ == '__main__':
    unittest.main()
