"""Real local HTTP fixtures for the Prometheus observation adapter."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
from unittest.mock import patch

from service.db import Repo
from service.ext import PlatformService
from service.sre_pilot import Pilot


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.url = 'sqlite:///' + self.tmp.name + '/sources.db'
        self.now = 1796256000
        self.open()
        self.addCleanup(lambda: self.repo.conn.close())
        self.calls = []
        self.mode = 'normal'
        outer = self

        class Prometheus(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                values = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
                outer.calls.append((self.path, values, self.headers.get('Authorization')))
                if outer.mode == 'timeout':
                    time.sleep(.2)
                if outer.mode == 'unauthorized':
                    self.send_response(401)
                    self.end_headers()
                    return
                if outer.mode == 'redirect':
                    self.send_response(302)
                    self.send_header('Location', 'https://example.invalid/secret')
                    self.end_headers()
                    return
                if outer.mode == 'retry' and len(outer.calls) == 1:
                    self.send_response(503)
                    self.end_headers()
                    return
                start, end, step = (int(values[key][0]) for key in ('start', 'end', 'step'))
                times = list(range(start, end+1, step))
                series = []
                for outcome, count in (('good', '99'), ('total', '100')):
                    points = [[ts, count] for ts in times]
                    if outer.mode == 'partial' and outcome == 'good':
                        points.pop()
                    if outer.mode == 'reverse':
                        points.reverse()
                    if outer.mode == 'zero':
                        points = [[ts, '0'] for ts in times]
                    if outer.mode == 'fraction':
                        points[0][1] = '0.5'
                    if outer.mode == 'conflict':
                        points[0][1] = '90'
                    series.append({'metric': {'tenant': 'other' if outer.mode == 'tenant' else 'hq',
                        'service':'checkout', 'outcome':outcome}, 'values':points})
                response = {'status':'success', 'data':{'resultType':'matrix',
                    'result':[] if outer.mode == 'empty' else series}}
                if outer.mode == 'warning':
                    response['warnings'] = ['potential secret payload must not be persisted']
                data = json.dumps(response).encode()
                if outer.mode == 'oversize':
                    data = b'x' * (1024*1024+1)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Prometheus)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.post('services', name='Checkout', owner='sre', primary='day', backup='lead')
        self.config = self.configure()
        self.environment = patch.dict(os.environ, {
            self.config['environment']['url']: 'http://127.0.0.1:%d' % self.server.server_port,
            self.config['environment']['token']: 'fixture-secret-token'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def open(self):
        self.repo = Repo(self.url)
        self.platform = PlatformService(self.repo, None)
        self.pilot = Pilot(self.platform, clock=lambda:self.now)
        self.platform.sre_pilot = self.pilot

    def stop(self):
        self.server.shutdown()
        self.thread.join()

    def post(self, endpoint, **payload):
        return self.pilot.handle('POST', endpoint, 'hq', 'tester', dict(service='checkout', **payload))

    def configure(self, **payload):
        values = dict(source='prom', value_semantics='bucket_counts',
                      queries={'availability':'sre_bucket_events{service="checkout"}'},
                      step_seconds=60, timeout_seconds=1, max_attempts=2)
        values.update(payload)
        return self.post('observation_sources', **values)

    def collect(self):
        return self.post('observation_collect', source='prom')

    def test_real_http_auth_counts_labels_and_health(self):
        result = self.collect()
        self.assertEqual(result['health']['status'], 'healthy')
        self.assertEqual(result['health']['sample_count'], 5)
        self.assertEqual(result['health']['last_success'], self.now)
        self.assertEqual(self.calls[0][0], '/api/v1/query_range')
        self.assertEqual(self.calls[0][2], 'Bearer fixture-secret-token')
        samples = self.pilot.rows('hq', 'sample', 'checkout')
        self.assertEqual(sum(row['total'] for row in samples), 500)
        self.assertEqual(sum(row['good'] for row in samples), 495)
        self.assertTrue(all(row['tenant'] == 'hq' for row in samples))
        raw = json.dumps(self.repo._q('SELECT data FROM ext_entities'))
        self.assertNotIn('fixture-secret-token', raw)
        self.assertNotIn('127.0.0.1', raw)

    def test_rate_limit_duplicate_reverse_and_restart(self):
        self.collect()
        self.assertEqual(self.collect()['health']['reason'], 'rate_limited')
        self.assertEqual(len(self.calls), 1)
        self.now += 60
        self.mode = 'reverse'
        self.collect()
        self.assertEqual(len(self.pilot.rows('hq', 'sample', 'checkout')), 6)
        self.repo.conn.close()
        self.open()
        self.assertEqual(self.collect()['health']['reason'], 'rate_limited')
        self.now += 60
        result = self.collect()
        self.assertEqual(result['health']['status'], 'healthy')
        self.assertEqual(len(self.pilot.rows('hq', 'sample', 'checkout')), 7)

    def test_missing_configuration_no_samples_and_degraded(self):
        with patch.dict(os.environ, {self.config['environment']['url']:''}):
            result = self.collect()
        self.assertEqual(result['health']['reason'], 'missing_configuration')
        self.assertEqual(result['health']['status'], 'degraded')
        self.assertFalse(self.calls)
        self.assertFalse(self.pilot.rows('hq', 'sample', 'checkout'))

    def test_empty_and_zero_never_fabricate_samples(self):
        for mode in ('empty', 'zero'):
            self.now += 60
            self.mode = mode
            result = self.collect()
            self.assertEqual(result['health']['status'], 'degraded')
            self.assertEqual(result['health']['sample_count'], 0)
        self.assertFalse(self.pilot.rows('hq', 'sample', 'checkout'))

    def test_partial_counts_only_real_complete_buckets(self):
        self.mode = 'partial'
        result = self.collect()
        self.assertEqual(result['health']['status'], 'degraded')
        self.assertEqual(result['health']['sample_count'], 4)
        self.assertEqual(len(self.pilot.rows('hq', 'sample', 'checkout')), 4)

    def test_report_filter_and_live_source_quality_blocks_release(self):
        self.collect()
        report = self.pilot.handle('GET', 'observation_health', 'hq', 'tester',
                                  {'service':'checkout', 'source':'prom', 'from':self.now-60, 'to':self.now})
        self.assertEqual(len(report['samples']), 2)
        self.assertEqual(len(report['attempts']), 1)
        self.assertTrue(all(row['source_ref'] == 'prom' for row in report['samples']))
        self.mode = 'unauthorized'
        self.now += 60
        self.collect()
        status = self.pilot.handle('GET', 'status', 'hq', 'tester', {'service':'checkout'})
        self.assertEqual(status['slos']['availability']['quality'], 'insufficient')
        self.assertEqual(status['slos']['availability']['source_quality'], 'degraded')

    def test_warning_and_disabled_configuration_are_not_healthy(self):
        self.mode = 'warning'
        result = self.collect()
        self.assertEqual(result['health']['status'], 'degraded')
        self.assertIn('upstream_warning', result['health']['errors'])
        self.assertNotIn('potential secret', json.dumps(result))
        self.configure(enabled=False)
        count = len(self.calls)
        self.assertEqual(self.collect()['health']['status'], 'disabled')
        self.assertEqual(len(self.calls), count)

    def test_redirects_and_oversized_payloads_are_rejected(self):
        for mode, reason in (('redirect', 'redirect_rejected'), ('oversize', 'response_too_large')):
            self.mode = mode
            self.now += 60
            result = self.collect()
            self.assertEqual(result['health']['status'], 'degraded')
            self.assertEqual(result['health']['reason'], reason)
        self.assertFalse(self.pilot.rows('hq', 'sample', 'checkout'))

    def test_fixed_server_url_policy_and_missing_authentication(self):
        for url in ('http://example.com', 'https://user:password@example.com',
                    'https://example.com/?token=secret', 'https://example.com/#secret'):
            # Each validation must reach upstream preflight, respecting the
            # persisted exponential retry schedule after earlier failures.
            self.now = max(self.now+60, self.pilot.get('hq','observation_source','checkout/prom')
                           .get('health',{}).get('next_due',0))
            with patch.dict(os.environ, {self.config['environment']['url']:url}):
                result = self.collect()
            self.assertEqual(result['health']['reason'], 'invalid_configuration')
        self.now = max(self.now+60, self.pilot.get('hq','observation_source','checkout/prom')['health']['next_due'])
        with patch.dict(os.environ, {self.config['environment']['token']:''}):
            self.assertEqual(self.collect()['health']['reason'], 'missing_credentials')
        self.assertFalse(self.calls)

    def test_http_permission_filter_and_tenant_environment_scope(self):
        import http.client
        from service import api
        from service.iam import IAM
        iam = IAM(self.repo)
        writer = iam.sessions.create('admin', 'hq')
        viewer = iam.sessions.create('viewer_wang', 'hq')
        other = iam.sessions.create('admin', 'prov-a')
        app = patch.object(api, 'APP', {'iam':iam, 'ext':self.platform})
        app.start()
        self.addCleanup(app.stop)
        server = ThreadingHTTPServer(('127.0.0.1', 0), api.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def stop_api():
            server.shutdown()
            thread.join()
            server.server_close()
        self.addCleanup(stop_api)
        def request(method, path, sid=None, payload=None, expected=200):
            conn = http.client.HTTPConnection(*server.server_address, timeout=5)
            headers = {'Content-Type':'application/json'}
            if sid:
                headers['Cookie'] = 'sid='+sid
            conn.request(method, '/api/ext/sre/pilot/'+path, json.dumps(payload) if payload else None, headers)
            response = conn.getresponse()
            result = json.loads(response.read())
            conn.close()
            self.assertEqual(response.status, expected, result)
            return result
        request('GET', 'observation_sources?service=checkout', expected=401)
        request('POST', 'observation_collect', viewer, {'service':'checkout', 'source':'prom'}, 403)
        request('POST', 'observation_collect', writer, {'service':'checkout', 'source':'prom'})
        report = request('GET', 'observation_health?service=checkout&source=prom&from=%s&to=%s' % (self.now,self.now), viewer)
        self.assertEqual(len(report['samples']), 1)
        request('GET', 'observation_health?service=checkout', other, expected=400)
        request('POST', 'services', other, dict(service='checkout', name='Other', owner='sre', primary='day', backup='lead'))
        self.assertEqual(request('GET', 'observation_sources?service=checkout', other)['sources'], [])
        request('POST', 'observation_collect', other, {'service':'checkout','source':'prom','tenant':'hq'}, 400)

    def test_scheduler_and_configured_source_cursor_catchup(self):
        self.pilot.tick('hq')
        self.assertEqual(len(self.calls), 1)
        self.pilot.tick('hq')
        self.assertEqual(len(self.calls), 1)
        self.now += 1200
        self.collect()
        self.now += 60
        self.collect()
        self.now += 60
        result = self.collect()
        self.assertEqual(result['health']['status'], 'healthy')
        self.assertEqual(result['cursor'], self.now)

    def test_inflight_configuration_is_rejected_and_other_pilot_reads_do_not_block(self):
        from service.sre_sources import fetch
        entered, release = threading.Event(), threading.Event()
        results = []
        def waiting(*args):
            entered.set()
            if not release.wait(2):
                raise RuntimeError('test worker did not release')
            return fetch(*args)
        with patch('service.sre_sources.fetch', side_effect=waiting):
            thread = threading.Thread(target=lambda:results.append(self.collect()), daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                status = self.pilot.handle('GET', 'status', 'hq', 'tester', {'service':'checkout'})
                self.assertEqual(status['slos']['availability']['quality'], 'insufficient')
                with self.assertRaises(ValueError):
                    self.configure(enabled=False)
            finally:
                release.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]['health']['status'], 'healthy')

    def test_legacy_registered_slo_obeys_source_quality(self):
        self.collect()
        self.mode = 'unauthorized'
        self.now += 60
        self.collect()
        slo = dict(service='checkout', sli_type='availability', metric_key='availability', target=99.9, window_days=30)
        with patch('service.ext_sre._now', return_value=self.now):
            result = self.platform._slo_status('hq', slo)
        self.assertEqual(result['quality'], 'insufficient')

    def test_report_caps_at_200_and_avoids_unbounded_rows_reader(self):
        self.collect()
        original = self.pilot.rows
        def bounded(tenant, kind, *args):
            if kind in ('sample', 'observation_attempt'):
                raise AssertionError('health API must query a bounded result')
            return original(tenant, kind, *args)
        with patch.object(self.pilot, 'rows', side_effect=bounded):
            report = self.pilot.handle('GET', 'observation_health', 'hq', 'tester',
                                      {'service':'checkout', 'source':'prom'})
        self.assertEqual(len(report['samples']), 5)
        self.assertEqual(len(report['attempts']), 1)
        internal = 'obs.'+self.config['id'][6:30]
        for index in range(205):
            ts = self.now-index
            self.pilot.put('hq', 'sample', 'checkout/%s/bound-%s' % (internal,index),
                dict(code='checkout', service='checkout', source=internal, source_ref='prom',
                     ts=ts, created=ts, sli='availability', good=99, total=100), 'test-fixture')
        report = self.pilot.handle('GET', 'observation_health', 'hq', 'tester', {'service':'checkout','source':'prom'})
        self.assertEqual(len(report['samples']), 200)
        self.assertTrue(report['truncated'])

    def test_observation_source_namespace_cannot_be_forged_by_manual_push(self):
        with self.assertRaises(ValueError):
            self.post('sample', source='obs.fake', event_id='forged', sli='availability',
                      ts=self.now, good=10, total=10)

    def test_source_filter_is_case_sensitive_for_attempts(self):
        self.collect()
        other = self.configure(source='PROM', queries={'latency':'sre_bucket_events'})
        with patch.dict(os.environ, {
            other['environment']['url']:os.environ[self.config['environment']['url']],
            other['environment']['token']:'other-fixture-token'}):
            self.post('observation_collect', source='PROM')
        report = self.pilot.handle('GET', 'observation_health', 'hq', 'tester',
                                  {'service':'checkout', 'source':'prom'})
        self.assertEqual(len(report['attempts']), 1)
        self.assertEqual(report['attempts'][0]['source'], 'prom')

    def test_upstream_tenant_mismatch_and_fraction_are_rejected(self):
        for mode in ('tenant', 'fraction'):
            self.mode = mode
            self.now += 60
            result = self.collect()
            self.assertEqual(result['health']['status'], 'degraded')
        self.assertFalse(self.pilot.rows('hq', 'sample', 'checkout'))

    def test_transient_retry_and_auth_no_retry(self):
        self.mode = 'retry'
        result = self.collect()
        self.assertEqual(result['health']['status'], 'healthy')
        self.assertEqual(result['health']['attempts'], 2)
        self.now += 60
        before = len(self.calls)
        self.mode = 'unauthorized'
        result = self.collect()
        self.assertEqual(result['health']['reason'], 'authentication_failed')
        self.assertEqual(len(self.calls)-before, 1)

    def test_timeout_is_bounded_and_sanitized(self):
        self.configure(timeout_seconds=.05)
        self.mode = 'timeout'
        started = time.monotonic()
        result = self.collect()
        self.assertLess(time.monotonic()-started, 1)
        self.assertEqual(result['health']['reason'], 'timeout')
        self.assertNotIn('fixture-secret-token', json.dumps(result))

    def test_config_rejects_secrets_and_duplicate_sli_sources(self):
        for values in ({'token':'secret'}, {'url':'http://example.com'}, {'queries':{}},
                       {'value_semantics':'counter'}, {'step_seconds':1}):
            with self.assertRaises(ValueError):
                self.configure(**values)
        with self.assertRaises(ValueError):
            self.configure(source='another')

    def test_conflicting_replays_do_not_overwrite(self):
        self.collect()
        self.now += 60
        self.mode = 'conflict'
        result = self.collect()
        self.assertEqual(result['health']['status'], 'degraded')
        self.assertEqual(len(self.pilot.rows('hq', 'sample', 'checkout')), 5)


if __name__ == '__main__':
    unittest.main()
