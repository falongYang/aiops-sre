"""阶段26/27/29 — 真实环回 HTTP 经中央 Pilot dispatch（无测试内 handle 补丁）。

证明 performance / drill / faults 的 api.py + sre_pilot.py 接线生效：
- 权限粗层（ext:admin / ext:read + _AI_READ_LIKE）与细层（_SRE_ACCESS +
  模块内 iam.check）都基于会话身份，载荷伪造 user 不能越权；
- 生产/真机缺目标一律 external_blocker / unknown，不伪造成功；
- 租户隔离；机器凭证不能替代管理员 Cookie 写操作。
"""
import unittest

import test_sre_collectors as collectors

ENV = {"os": "Ubuntu 22.04", "version": "1.0.0",
       "host": "node-1", "mysql_version": "8.0.36"}
STEPS = [
    {"step": "install", "command": "bash install.sh",
     "expected_checks": ["exit=0"], "timeout_seconds": 60},
    {"step": "upgrade", "command": "bash upgrade.sh",
     "expected_checks": ["exit=0"], "timeout_seconds": 60},
    {"step": "stop_start", "command": "systemctl restart sre",
     "expected_checks": ["healthy"], "timeout_seconds": 30},
    {"step": "recovery", "command": "bash restore.sh",
     "expected_checks": ["rows>0"], "timeout_seconds": 120},
]
BEFORE = {"service": {"count": 1, "fingerprint": "fp"}}


class PerfDrillFaultHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c = collectors.CollectorTests(
            'test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f = self.c.fixture
        # Real app binds platform.iam (server.py:153); fixture's PlatformService
        # starts with iam=None. Drill fails closed when iam is absent, so mirror
        # the production binding here to exercise the real permission path.
        self.f.platform.iam = self.f.iam

    _NO_SID = object()

    def req(self, method, action, payload=None, sid=_NO_SID, expected=200):
        # sid=_NO_SID means default writer; sid=None means deliberately
        # unauthenticated (to assert 401).
        resolved = self.f.writer if sid is self._NO_SID else sid
        return self.c.request(method, action, payload,
                              sid=resolved, expected=expected)

    # ---------- Stage 26 — performance through real dispatch ----------

    def test_stage26_perf_central_wiring_and_permissions(self):
        plan = self.req('GET', 'perf_index_plan', sid=self.f.viewer)
        self.assertEqual(plan['status'], 'ok')
        self.assertGreaterEqual(plan['count'], 1)
        self.assertEqual(plan['environment'], 'local-substitute')
        measured = self.req('POST', 'perf_measure', {
            'service': 'checkout', 'samples': list(range(1, 101)),
            'target_p95_ms': 900, 'target_p99_ms': 950})
        self.assertEqual(measured['environment'], 'local-substitute')
        self.assertIn('p95_ms', measured)
        # Viewer cannot apply local indexes (mutation needs configure).
        self.req('POST', 'perf_indexes_apply', {}, sid=self.f.viewer, expected=403)
        applied = self.req('POST', 'perf_indexes_apply', {})
        self.assertEqual(applied['status'], 'ok')

    # ---------- Stage 33 — change-risk scoring through real dispatch ----------

    def test_stage33_risk_central_wiring_and_permissions(self):
        self.f.platform.save_entity("hq", "pilot_service", {
            "id": "svc-hq-risk", "tenant": "hq", "kind": "service",
            "code": "checkout", "name": "checkout",
            "dependencies": ["auth", "db"], "lifecycle": "active",
            "catalog_revision": 1, "created": self.f.now - 100}, "tester")
        scored = self.req('POST', 'risk_score', {'service': 'checkout'})
        self.assertEqual(scored['status'], 'scored')
        self.assertEqual(scored['action'], 'analysis_only')
        self.assertEqual(scored['admission_gate'], 'stage16_release_gate')
        self.assertIsNone(scored['admission_decision'])
        explained = self.req('GET', 'risk_explain?service=checkout', sid=self.f.viewer)
        self.assertEqual(explained['status'], 'ok')
        self.assertEqual(len(explained['formula']['factors']), 4)
        self.assertEqual(explained['score'], scored['score'])
        report = self.req('GET', 'risk_report', sid=self.f.viewer)
        self.assertEqual(report['counts']['scored'], 1)
        # Viewer cannot score (write), anonymous cannot read, tenant isolated.
        self.req('POST', 'risk_score', {'service': 'checkout'}, sid=self.f.viewer, expected=403)
        self.req('GET', 'risk_report', sid=None, expected=401)
        other = self.req('GET', 'risk_report', sid=self.f.other)
        self.assertEqual(other['service_count'], 0)

    def test_stage26_perf_tenant_isolation_and_no_fake_load_test(self):
        created = self.req('POST', 'perf_cas_probe', {
            'kind': 'perf_probe', 'external': 'cas-hq',
            'request_id': 'perf-cas-hq',
            'expected_version': 1, 'data': {'value': 'v1'}})
        self.assertEqual(created['status'], 'ok')
        other = self.req('POST', 'perf_report', {'service': 'checkout'},
                         sid=self.f.other)
        self.assertEqual(other['tenant'], 'prov-a')
        # Report limitations must disclose no real load/explain analysis.
        report = self.req('POST', 'perf_report', {'service': 'checkout'})
        self.assertTrue(any('unknown' in str(x).lower() for x in report['limitations']))

    # ---------- Stage 27 — drill through real dispatch ----------

    def test_stage27_drill_central_wiring_blocker_and_permissions(self):
        blocked = self.req('POST', 'drill_plan', {
            'plan_id': 'drill-hq-missing', 'steps': STEPS})
        self.assertEqual(blocked['status'], 'external_blocker')
        self.assertEqual(blocked['blockers'], ['os', 'version', 'host', 'mysql_version'])
        posted = self.req('POST', 'drill_plan', {
            'plan_id': 'drill-hq-full', 'environment': ENV, 'steps': STEPS})
        self.assertEqual(posted['status'], 'ok')
        report = self.req('GET', 'drill_plan_get?plan_id=drill-hq-full')
        self.assertEqual(report['status'], 'ok')
        summary = self.req('GET', 'drill_report')
        self.assertEqual(summary['environment_status'], 'external_blocker')
        self.assertFalse(summary['real_machine_drill_executed'])
        # Viewer reads, cannot write; unauthenticated denied.
        self.req('GET', 'drill_report', sid=self.f.viewer)
        self.req('POST', 'drill_plan', {'plan_id': 'drill-denied', 'steps': STEPS},
                 sid=self.f.viewer, expected=403)
        self.req('GET', 'drill_report', sid=None, expected=401)

    def test_stage27_drill_tenant_isolation_and_payload_user_spoof(self):
        self.req('POST', 'drill_plan', {
            'plan_id': 'drill-hq-iso', 'environment': ENV, 'steps': STEPS})
        other = self.req('GET', 'drill_report', sid=self.f.other)
        self.assertEqual(other['counts']['plans'], 0)
        # Payload cannot forge session identity: viewer with user=admin still denied.
        self.req('POST', 'drill_plan', {
            'plan_id': 'drill-spoof', 'environment': ENV, 'steps': STEPS,
            'user': 'admin'}, sid=self.f.viewer, expected=403)

    # ---------- Stage 29 — fault injection through real dispatch ----------

    def test_stage29_fault_central_wiring_blocker_and_permissions(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {}, clear=True):
            blocked = self.req('POST', 'fault_inject', {
                'scenario_id': 'scn-hq-prod', 'fault_type': 'db_interruption',
                'before_snapshot': BEFORE, 'request_id': 'rq-hq-prod',
                'target_environment': 'production',
                'target': 'prod-db-1', 'description': 'kill primary'})
        self.assertEqual(blocked['status'], 'external_blocker')
        self.assertIs(blocked.get('executed'), False)
        self.assertEqual(blocked['environment'], 'production')
        simulated = self.req('POST', 'fault_simulate', {
            'scenario_id': 'scn-hq-sim', 'fault_type': 'duplicate_event',
            'fault_at': 0, 'operations': [{'id': 's1', 'duration_ms': 5}]})
        self.assertEqual(simulated['environment'], 'local-substitute')
        self.req('GET', 'fault_report', sid=self.f.viewer)
        self.req('POST', 'fault_inject', {
            'scenario_id': 'scn-denied', 'fault_type': 'db_interruption',
            'before_snapshot': BEFORE, 'target_environment': 'production',
            'target': 'prod-db-1'}, sid=self.f.viewer, expected=403)
        self.req('GET', 'fault_report', sid=None, expected=401)

    def test_stage29_fault_tenant_isolation(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {}, clear=True):
            self.req('POST', 'fault_inject', {
                'scenario_id': 'scn-hq-iso', 'fault_type': 'db_interruption',
                'before_snapshot': BEFORE, 'request_id': 'rq-hq-iso',
                'target_environment': 'production',
                'target': 'prod-db-1', 'description': 'x'})
        hq = self.req('GET', 'fault_report')
        other = self.req('GET', 'fault_report', sid=self.f.other)
        self.assertEqual(hq['counts']['experiments'], 1)
        self.assertEqual(other['counts']['experiments'], 0)


if __name__ == '__main__':
    unittest.main()
