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

    # ---------- Stage 31/32/34/35/36 — smoke wiring through real dispatch ----------

    def test_stage31_32_34_35_36_central_wiring(self):
        # Stage 31 — quota through central dispatch.
        usage = self.req('GET', 'quota_usage', sid=self.f.viewer)
        self.assertEqual(usage['status'], 'unknown')  # no policy yet, honest
        self.req('POST', 'quota_policy_set', {
            'limits': {'sample': 3}, 'request_id': 'rq-hq-stage31'}, sid=self.f.viewer,
            expected=403)  # viewer cannot write
        policy = self.req('POST', 'quota_policy_set', {
            'limits': {'sample': 3}, 'request_id': 'rq-hq-stage31'})
        self.assertEqual(policy['status'], 'ok')
        usage = self.req('GET', 'quota_usage', sid=self.f.viewer)
        self.assertEqual(usage['status'], 'ok')
        other_usage = self.req('GET', 'quota_usage', sid=self.f.other)
        self.assertEqual(other_usage['status'], 'unknown')  # tenant isolated

        # Stage 32 — anomaly detection through central dispatch (POST read).
        detected = self.req('POST', 'anomaly_detect', {'service': 'checkout'})
        self.assertEqual(detected['action'], 'anomaly_detect')
        self.assertIn(detected['status'], ('ok', 'unknown'))
        self.req('GET', 'anomaly_report?service=checkout', sid=self.f.viewer)

        # Stage 34 — knowledge via central dispatch (read-only).
        sources = self.req('GET', 'knowledge_sources', sid=self.f.viewer)
        self.assertIn(sources['status'], ('ok', 'unknown'))  # no sources yet -> unknown, honest
        self.req('GET', 'knowledge_recommend?service=checkout', sid=self.f.viewer)

        # Stage 35 — capacity/cost view through central dispatch.
        view = self.req('GET', 'capacity_cost_view?service=checkout&days=30', sid=self.f.viewer)
        self.assertEqual(view['action'], 'analysis_only')  # evaluate-only, never auto-scaling
        self.assertEqual(view['auto_scaling'], False)
        self.assertIn(view['status'], ('ok', 'unknown', 'partial', 'error'))
        self.req('POST', 'capacity_cost_scenario', {
            'service': 'checkout'}, sid=self.f.viewer, expected=403)

        # Stage 36 — chaos template/approval/execute through central dispatch.
        tmpl = self.req('POST', 'chaos_template', {
            'template_id': 'chaos-hq-1', 'category': 'read_only_probe',
            'request_id': 'rq-chaos-1'})
        self.assertEqual(tmpl['status'], 'template_ready')
        self.req('GET', 'chaos_report', sid=self.f.viewer)
        self.req('POST', 'chaos_template', {
            'template_id': 'chaos-hq-spoof', 'request_id': 'rq-chaos-spoof',
            'user': 'admin'}, sid=self.f.viewer, expected=403)


    # ---------- Stage 37/38/39 — federation/compliance/openapi ----------

    def test_stage37_38_39_central_wiring(self):
        # Stage 37 — federation register + member/view through real dispatch.
        registered = self.req('POST', 'federation_register', {
            'federation_id': 'fed-hq', 'name': 'hq-fed',
            'members': [{'member_id': 'm-a', 'source_tenant': 'prov-a',
                         'region': 'cn-north', 'reachable': True,
                         'granted_permissions': ['sre:health:read'],
                         'visible_tenants': ['hq'],
                         'assets': [{'asset_id': 'svc-checkout', 'name': 'checkout',
                                     'fingerprint': 'fp-1',
                                     'required_permission': 'sre:health:read'}]}]})
        self.assertEqual(registered['status'], 'ok')
        members = self.req('GET', 'federation_members?federation_id=fed-hq', sid=self.f.viewer)
        self.assertEqual([m['member_id'] for m in members['members']], ['m-a'])
        view = self.req('GET', 'federation_view?federation_id=fed-hq', sid=self.f.viewer)
        self.assertIn(view['overall_status'], ('ok', 'partial', 'unknown'))
        self.req('POST', 'federation_register', {}, sid=self.f.viewer, expected=403)
        other = self.req('GET', 'federation_view?federation_id=fed-hq', sid=self.f.other)
        self.assertEqual(other['asset_count'], 0)

        # Stage 38 — compliance verify/report (unknown when no lifecycle evidence).
        verified = self.req('POST', 'compliance_verify', {'scope': 'lifecycle'})
        self.assertIn(verified['status'], ('compliant', 'unknown', 'non_compliant'))
        report = self.req('GET', 'compliance_report', sid=self.f.viewer)
        self.assertEqual(report['status'], verified['status'])
        self.req('POST', 'compliance_verify', {}, sid=self.f.viewer, expected=403)

        # Stage 39 — openapi register/catalog/read, viewer write 403.
        reg = self.req('POST', 'openapi_endpoint_register', {
            'path': '/api/v1/health', 'permission': 'sre_health:read'})
        self.assertEqual(reg['status'], 'ok')
        self.assertTrue(reg['read_only'])
        catalog = self.req('GET', 'openapi_catalog', sid=self.f.viewer)
        self.assertEqual(catalog['count'], 1)
        self.req('POST', 'openapi_endpoint_register', {
            'path': '/api/v1/spoof', 'permission': 'sre_health:read'},
            sid=self.f.viewer, expected=403)
        other_cat = self.req('GET', 'openapi_catalog', sid=self.f.other)
        self.assertEqual(other_cat['count'], 0)

    # ---------- Stage 40-B — evidence-backed assistant via real dispatch ----------

    def test_stage40b_assistant_central_wiring_and_read_only(self):
        # Seed a real fact so the answer is traceable to stored evidence.
        self.f.pilot.put('hq', 'incident', 'inc-stage40b', {
            'code': 'inc-stage40b', 'ref': 'INC-STAGE40B', 'service': 'checkout',
            'state': '已关闭', 'severity': 'P2', 'summary': '配置漂移导致超时',
        }, 'admin')
        asked = self.req('POST', 'assistant_ask', {'question': 'checkout 配置漂移 超时'})
        self.assertIn(asked['status'], ('recorded', 'unknown'))
        if asked['status'] == 'recorded':
            self.assertTrue(asked['facts'])
            for fact in asked['facts']:
                self.assertTrue(fact['evidence']['ref'])
                self.assertEqual(fact['evidence']['tenant'], 'hq')
                self.assertFalse(fact['executed'])
        # Read-only viewer may read sources; the assistant exposes no write action.
        sources = self.req('GET', 'assistant_sources', sid=self.f.viewer)
        self.assertIn(sources['status'], ('recorded', 'unknown'))
        # Unknown assistant action never reaches the assistant service; the
        # outer permission gate denies the viewer before action resolution.
        self.req('POST', 'assistant_feedback', {'ref': 'x'}, sid=self.f.viewer, expected=403)

    # ---------- Stage 40-A — platform self-check via real dispatch ----------

    def test_stage40a_selfcheck_central_wiring_and_permissions(self):
        # selfcheck_run is a write (audits); only configure holders may run it.
        result = self.req('POST', 'selfcheck_run', {})
        self.assertEqual(result['actor'], 'admin')
        self.assertEqual(result['tenant'], 'hq')
        self.assertIn(result['overall_status'], ('ok', 'unknown', 'failed'))
        self.assertEqual([c['name'] for c in result['checks']],
                         ['config', 'dependencies', 'permissions', 'data_integrity'])
        self.assertFalse(result.get('auto_remediate', False))
        # Report is read-only: viewer may read it, but may not run a check.
        report = self.req('GET', 'selfcheck_report', sid=self.f.viewer)
        self.assertIn('overall_status', report)
        self.req('POST', 'selfcheck_run', {}, sid=self.f.viewer, expected=403)
        self.req('POST', 'selfcheck_run', {}, sid=None, expected=401)
        # Session tenant wins over a forged payload override.
        other = self.req('POST', 'selfcheck_run', {'tenant_override': 'hq'},
                         sid=self.f.other)
        self.assertEqual(other['tenant'], 'prov-a')


if __name__ == '__main__':
    unittest.main()
