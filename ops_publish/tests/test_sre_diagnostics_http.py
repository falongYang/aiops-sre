"""Stage 18 — real loopback HTTP: read-only evidence package, ACL, redaction, no writes."""
import json
import unittest

import test_sre_collectors as collectors


class DiagnosticsHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c = collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f = self.c.fixture

    def request(self, method, path, payload=None, sid=None, expected=200, token=None):
        return self.c.request(method, path, payload, sid=sid or self.f.viewer, expected=expected, token=token)

    def payload(self, **overrides):
        end = int(self.f.now)
        body = {"service": "checkout",
                "window": {"from": end - 3600, "to": end},
                "adapters": ["metrics", "logs", "topology", "observation_sources"],
                "metric_links": [{"url": "/grafana/d/abc?token=secret-x", "title": "QPS", "notes": "Bearer srec.abc.secret"}]}
        body.update(overrides)
        return body

    def test_readonly_package_deterministic_redaction_acl_and_zero_writes(self):
        # Read-only account can call it; no ext:admin required.
        first = self.request('POST', 'diagnostic_package', self.payload())
        second = self.request('POST', 'diagnostic_package', self.payload())
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(first['execution_mode'], 'read_only')
        self.assertEqual(first['causality'], 'unverified')
        self.assertEqual(first['tenant'], 'hq')
        self.assertEqual([x['adapter'] for x in first['adapter_results']],
                         ['metrics', 'logs', 'topology', 'observation_sources'])
        self.assertTrue(all(x['status'] == 'ok' for x in first['adapter_results']))
        self.assertEqual(first['metric_links'][0]['url'], '/grafana/d/abc?token=[已脱敏]')
        self.assertEqual(first['metric_links'][0]['notes'], '[已脱敏]')
        self.assertEqual(first['metric_links'][0]['title'], 'QPS')
        # Topology adapter returns real service facts, but owner is not secret.
        topo = next(x for x in first['adapter_results'] if x['adapter'] == 'topology')['data']
        self.assertEqual(topo['code'], 'checkout')
        # No writes: only the two service-registration rows from fixture setup exist.
        audits = self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n']
        entities = self.f.repo._q('SELECT * FROM ext_entities ORDER BY id')
        self.request('POST', 'diagnostic_package', self.payload(adapters=['logs']))
        self.assertEqual(self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n'], audits)
        self.assertEqual(self.f.repo._q('SELECT * FROM ext_entities ORDER BY id'), entities)

    def test_bad_inputs_whitelist_and_tenant_isolation(self):
        self.request('POST', 'diagnostic_package', self.payload(adapters=['metrics', 'drop_all']), expected=400)
        self.request('POST', 'diagnostic_package', self.payload(window={'from': 10, 'to': 20}), expected=400)
        self.request('POST', 'diagnostic_package', self.payload(window={'from': 'x', 'to': 20}), expected=400)
        self.request('POST', 'diagnostic_package', self.payload(metric_links=[{'url': '/x'}] * 51), expected=400)
        self.request('POST', 'diagnostic_package', {'service': 'checkout'}, expected=400)
        self.request('POST', 'diagnostic_package', self.payload(service='ghost'), expected=400)
        # Other tenant cannot see this service.
        self.request('POST', 'diagnostic_package', self.payload(), sid=self.f.other, expected=400)
        # Machine token must never authorize diagnostics.
        token = self.c.activate(self.c.create())
        self.request('POST', 'diagnostic_package', self.payload(), token=token, expected=403)


if __name__ == '__main__':
    unittest.main()
