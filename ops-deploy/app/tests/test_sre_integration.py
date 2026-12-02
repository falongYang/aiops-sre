"""Exercise the real HTTP dispatcher and SQLite lifecycle without external services."""
import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from service import api
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot


class SREIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = 'sqlite:///' + self.directory.name + '/integration.db'
        self.now = time.time()
        self.open_repo()
        self.addCleanup(lambda: self.repo.conn.close())
        self.iam = IAM(self.repo)
        self.context = patch.object(api, 'APP', {'iam': self.iam, 'ext': self.platform})
        self.context.start()
        self.addCleanup(self.context.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), api.Handler)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.writer = self.iam.sessions.create('admin', 'hq')
        self.viewer = self.iam.sessions.create('viewer_wang', 'hq')
        self.other = self.iam.sessions.create('admin', 'prov-a')

    def open_repo(self):
        self.repo = Repo(self.path)
        self.platform = PlatformService(self.repo, None)
        self.pilot = Pilot(self.platform, clock=lambda: self.now, sender=lambda payload: 'accepted')
        self.platform.sre_pilot = self.pilot

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()

    def request(self, method, action, payload=None, sid=None, expected=200):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {'Content-Type': 'application/json'}
        if sid:
            headers['Cookie'] = 'sid=' + sid
        connection.request(method, '/api/ext/sre/pilot/' + action,
                           json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def register(self, sid=None):
        return self.request('POST', 'services', dict(service='checkout', name='Checkout',
                            owner='payments', primary='day', backup='lead'), sid or self.writer)

    def test_authentication_read_only_and_tenant_scope(self):
        self.request('GET', 'services', expected=401)
        self.request('GET', 'services', sid='expired', expected=401)
        self.request('POST', 'services', {}, self.viewer, expected=403)
        self.register()
        self.assertEqual(len(self.request('GET', 'services', sid=self.viewer)['services']), 1)
        self.assertEqual(self.request('GET', 'services', sid=self.other)['services'], [])
        self.request('GET', 'status?service=checkout', sid=self.other, expected=400)
        # A tenant in the body must never override the authenticated session.
        self.request('POST', 'sample', dict(service='checkout', tenant='hq', source='probe',
                     event_id='isolation', ts=self.now, sli='availability', good=0, total=10),
                     self.other, expected=400)

    def test_empty_budget_invalid_events_and_immutable_retries(self):
        self.register()
        empty = self.request('GET', 'status?service=checkout', sid=self.writer)
        self.assertEqual(empty['release'], 'insufficient_data')
        self.assertIsNone(empty['slos']['availability']['actual'])
        event = dict(service='checkout', source='probe', event_id='one', ts=self.now,
                     sli='availability', good=0, total=100)
        original = self.request('POST', 'sample', event, self.writer)
        self.assertEqual(self.request('POST', 'sample', event, self.writer)['id'], original['id'])
        self.request('POST', 'sample', dict(event, good=1), self.writer, expected=400)
        for values in ({'good': True}, {'total': 0}, {'ts': self.now + 60}, {'sli': 'unknown'}):
            self.request('POST', 'sample', dict(event, event_id='invalid', **values),
                         self.writer, expected=400)
        status = self.request('POST', 'evaluate', {'service': 'checkout'}, self.writer)
        self.assertEqual(status['release'], 'hold')
        self.assertEqual(status['slos']['availability']['bad_events'], 100)

    def test_restart_preserves_events_incidents_runs_and_review(self):
        self.register()
        event = dict(service='checkout', source='probe', event_id='one', ts=self.now,
                     sli='availability', good=0, total=100)
        self.request('POST', 'sample', event, self.writer)
        self.request('POST', 'evaluate', {'service': 'checkout'}, self.writer)
        incident = self.request('GET', 'incidents?service=checkout', sid=self.writer)['incidents'][0]
        self.request('POST', 'incident', dict(service='checkout', ref=incident['ref'],
                     state='closed', note='invalid'), self.writer, expected=400)
        run = self.request('POST', 'run', dict(service='checkout', playbook='collect_diagnostics',
                           ref=incident['ref']), self.writer)
        self.request('POST', 'run', dict(service='checkout', playbook='restart_service'),
                     self.writer, expected=400)
        self.now += 1
        self.repo.conn.close()
        self.open_repo()
        self.iam = IAM(self.repo)
        api.APP['iam'] = self.iam
        api.APP['ext'] = self.platform
        self.assertEqual(self.request('GET', 'status?service=checkout', sid=self.writer)
                         ['slos']['availability']['bad_events'], 100)
        incidents = self.request('GET', 'incidents?service=checkout', sid=self.writer)['incidents']
        self.assertEqual(incidents[0]['ref'], incident['ref'])
        runs = self.request('GET', 'runs?service=checkout', sid=self.writer)['runs']
        self.assertEqual(runs[0]['id'], run['id'])
        self.assertEqual(runs[0]['actor'], 'admin')
        report = self.request('GET', 'review?service=checkout', sid=self.writer)
        self.assertEqual(report['slos']['availability']['bad'], 100)
        self.assertEqual(report['incidents']['opened'], 1)

    def test_http_gate_permission_scope_and_expiry(self):
        self.register()
        self.register(self.other)
        for sli in ('availability', 'latency'):
            self.request('POST', 'sample', dict(service='checkout', source='probe',
                         event_id=sli, ts=self.now, sli=sli, good=10000, total=10000), self.writer)
        payload = dict(service='checkout', source='ci', event_id='gate', version='v1')
        self.request('POST', 'deployment_check', payload, self.viewer, expected=403)
        gate = self.request('POST', 'deployment_check', payload, self.writer)
        self.assertTrue(gate['allowed'])
        self.assertEqual(gate['execution_mode'], 'evaluation_only')
        release = dict(service='checkout', source='ci', event_id='deploy', version='v1',
                       failed=False, ts=self.now, gate_id=gate['id'])
        self.request('POST', 'deployment', release, self.other, expected=400)
        self.request('POST', 'deployment', dict(release, version='v2'), self.writer, expected=400)
        original = self.request('POST', 'deployment', release, self.writer)
        self.assertEqual(original['execution_mode'], 'event_import')
        self.now += 301
        self.assertEqual(self.request('POST', 'deployment_check', payload, self.writer)['expires_at'],
                         gate['expires_at'])
        self.request('POST', 'deployment', dict(release, event_id='late', ts=self.now),
                     self.writer, expected=400)
        self.assertEqual(self.request('POST', 'deployment', release, self.writer)['id'], original['id'])
        checks = self.request('GET', 'deployment_checks?service=checkout', sid=self.viewer)['checks']
        self.assertEqual([row['id'] for row in checks], [gate['id']])

    def test_http_notes_actions_conflict_and_run_retries(self):
        self.register()
        self.request('POST', 'sample', dict(service='checkout', source='probe', event_id='bad',
                     ts=self.now, sli='availability', good=0, total=100), self.writer)
        self.request('POST', 'evaluate', {'service': 'checkout'}, self.writer)
        incident = self.request('GET', 'incidents?service=checkout', sid=self.writer)['incidents'][0]
        scope = dict(service='checkout', ref=incident['ref'])
        note = dict(scope, event_id='note', note='investigation evidence')
        self.request('POST', 'timeline', note, self.viewer, expected=403)
        updated = self.request('POST', 'timeline', note, self.writer)
        self.request('POST', 'timeline', dict(note, event_id='conflict',
                     expected_version=incident['version']), self.writer, expected=400)
        self.assertEqual(self.request('POST', 'timeline', note, self.writer)['version'], updated['version'])
        for key in ('a', 'b'):
            self.request('POST', 'action_add', dict(scope, action_id=key, owner='sre',
                         action='repair ' + key, due=self.now + 60), self.writer)
        completed = self.request('POST', 'action_complete', dict(scope, action_id='b', note='verified'),
                                 self.writer)
        self.assertNotIn('completed_at', completed['actions'][0])
        self.assertEqual(completed['actions'][1]['completed_by'], 'admin')
        run_payload = dict(scope, playbook='collect_diagnostics', source='manual', event_id='run')
        run = self.request('POST', 'run', run_payload, self.writer)
        self.assertEqual(self.request('POST', 'run', run_payload, self.writer)['id'], run['id'])
        self.assertEqual(run['execution_mode'], 'read_only')
        self.assertEqual(run['status'], 'completed')

    def test_frontend_api_workflow(self):
        """One-shot real HTTP flow; unittest cleanups stop the private server."""
        self.request('GET', 'services', expected=401)
        self.register()
        self.assertEqual(self.request('GET', 'services', sid=self.viewer)['services'][0]['code'], 'checkout')
        scope = dict(service='checkout')
        self.request('POST', 'deployment_check', dict(scope, source='ui', event_id='empty',
                     version='v1'), self.viewer, expected=403)
        denied = self.request('POST', 'deployment_check', dict(scope, source='ui', event_id='empty',
                              version='v1'), self.writer)
        self.assertFalse(denied['allowed'])
        for sli in ('availability', 'latency'):
            self.request('POST', 'sample', dict(scope, source='probe', event_id=sli,
                         sli=sli, ts=self.now, good=10000, total=10000), self.writer)
        gate = self.request('POST', 'deployment_check', dict(scope, source='ui', event_id='healthy',
                            version='v1'), self.writer)
        self.assertTrue(gate['allowed'])
        release = self.request('POST', 'deployment', dict(scope, source='ci', event_id='release',
                               version='v1', ts=self.now, failed=False, gate_id=gate['id']), self.writer)
        self.assertEqual(release['execution_mode'], 'event_import')
        self.request('POST', 'deployment_outcome', dict(scope, source='ci', event_id='release',
                     recovery_seconds=40), self.writer)
        self.request('GET', 'oncall?service=checkout', sid=self.viewer)
        self.request('POST', 'sample', dict(scope, source='probe', event_id='bad', sli='availability',
                     ts=self.now, good=0, total=10000), self.writer)
        self.request('POST', 'evaluate', scope, self.writer)
        incident = self.request('GET', 'incidents?service=checkout', sid=self.writer)['incidents'][0]
        scope['ref'] = incident['ref']
        incident = self.request('POST', 'timeline', dict(scope, event_id='note', note='investigating',
                                expected_version=incident['version']), self.writer)
        for state in ('acknowledged', 'resolved', 'closed'):
            incident = self.request('POST', 'incident', dict(scope, state=state, note='review evidence',
                                    expected_version=incident['version'], impact='checkout unavailable',
                                    root_cause='dependency failure', recovery='dependency restored',
                                    improvement='add retry limit', owner='sre', action='fix dependency',
                                    due=self.now + 3600), self.writer)
        incident = self.request('POST', 'action_add', dict(scope, action_id='followup', owner='sre',
                                action='verify retry limit', due=self.now + 3600,
                                expected_version=incident['version']), self.writer)
        for action_id in ('initial', 'followup'):
            incident = self.request('POST', 'action_complete', dict(scope, action_id=action_id,
                                    note='verification evidence', expected_version=incident['version']), self.writer)
        self.assertTrue(all(item.get('completed_at') for item in incident['actions']))
        run = self.request('POST', 'run', dict(scope, playbook='collect_diagnostics',
                           source='ui', event_id='diagnostic'), self.writer)
        self.assertEqual(run['execution_mode'], 'read_only')
        self.now += 1
        report = self.request('GET', 'review?service=checkout', sid=self.viewer)
        self.assertEqual(report['incidents']['pending'], 0)
        self.assertEqual(report['delivery']['failed'], 1)
        self.assertEqual(self.request('GET', 'runs?service=checkout', sid=self.viewer)['runs'][0]['id'], run['id'])
        self.request('GET', 'incidents?service=checkout', sid=self.other, expected=400)
