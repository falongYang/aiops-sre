"""阶段16 发布准入与豁免：版本化策略、短期许可、受限紧急豁免与审计。

固定时钟 + 临时 SQLite；仅评估、不执行任何真实部署。
"""
import unittest
from concurrent.futures import ThreadPoolExecutor

import test_sre_budget as budget
from service.iam import IAM
from service.sre_catalog import CatalogError

# 权限名特意不以 sre 开头，避免被角色的 sre:* 通配命中：
# 独立豁免权限仅超级管理员 '*' 持有；审批权限由 sre:* 覆盖。
from service.sre_release_gate import (
    APPROVE_PERMISSION,
    EXEMPTION_PERMISSION,
    ReleaseGate,
)


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.fixture = budget.BudgetTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f = self.fixture.f
        self.pilot = self.f.pilot
        self.iam = IAM(self.f.repo)
        self.f.platform.iam = self.iam
        self.gate = ReleaseGate(self.pilot)
        self.service = self.pilot.get('hq', 'service', 'checkout')
        self.sent = []
        self.pilot.sender = lambda payload: self.sent.append(payload) or 'accepted'
        for sli in ('availability', 'latency'):
            self.fixture.definition(sli)
        self.pilot.slis.baseline('hq', self.service, 'tester')
        for sli in ('availability', 'latency'):
            self.fixture.target(sli, target=99)
        self.f.now += 1
        self.fresh_samples()

    # ---------- helpers ----------

    def fresh_samples(self, ts=None):
        ts = self.f.now - 1 if ts is None else ts
        for sli in ('availability', 'latency'):
            self.fixture.sample(sli, 'gate-sample-' + sli, 100, 100, ts=ts)

    def policy(self, event='p1', expected=0, **updates):
        payload = dict(
            service='checkout',
            request_id=event,
            expected_revision=expected,
            reason='approved for rollout',
            rules=dict(
                require_release_proceed=True,
                require_burn_decision=None,
                permit_validity_seconds=300,
            ),
        )
        payload.update(updates)
        return self.handle('POST', 'release_gate_policy', 'tester', payload)

    def handle(self, method, action, user, payload, tenant='hq'):
        return self.gate.handle(method, action, tenant, user, payload, self.f.now)

    def event(self, **updates):
        payload = dict(service='checkout', source='ci', event_id='evt-1', version='v1')
        payload.update(updates)
        return payload

    def rows(self, kind):
        return self.pilot.rows('hq', kind, 'checkout')

    def audit_events(self):
        return self.rows('release_audit')

    def exemption_policy(self, event='pe', approvals_required=2, max_validity_seconds=600):
        # 燃尽决策要求 clear 且无燃尽策略 -> 正常准入为 hold，才允许走豁免分支
        return self.policy(event=event, rules=dict(
            require_release_proceed=True, require_burn_decision='clear',
            permit_validity_seconds=300),
            exemption=dict(approvals_required=approvals_required,
                           max_validity_seconds=max_validity_seconds))

    # ---------- versioned policy ----------

    def test_policy_publish_cas_request_replay_and_no_fabrication(self):
        row = self.policy()
        self.assertEqual(row['revision'], 1)
        self.assertTrue(row['replayed'] is False)
        self.assertEqual(row['effective_at'], self.f.now)
        self.assertEqual(row['actor'], 'tester')
        # 相同 request_id + 相同载荷 -> 幂等重放，不新增版本
        replay = self.policy()
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['revision'], 1)
        self.assertEqual(len(self.rows('release_gate_policy')), 1)
        # 载荷变化 / 过期版本 / 时间倒退 -> 冲突，不写库
        with self.assertRaises(CatalogError):
            self.policy(event='p1', reason='different reason')
        with self.assertRaises(CatalogError):
            self.policy(event='p2', expected=0)
        with self.assertRaises(CatalogError):
            self.policy(event='p3', expected=1, effective_at=self.f.now - 10)
        self.assertEqual(len(self.rows('release_gate_policy')), 1)
        self.f.now += 1
        second = self.policy(event='p2', expected=1)
        self.assertEqual(second['revision'], 2)
        self.assertEqual(len(self.gate.policies('hq', 'checkout')), 2)

    def test_get_policy_as_of_and_history_never_fabricates(self):
        self.handle('GET', 'release_gate_policy', 'tester', dict(service='checkout'))
        unknown = self.handle('GET', 'release_gate_policy', 'tester', dict(service='checkout'))
        self.assertIsNone(unknown['policy'])
        self.assertEqual(unknown['quality'], 'unknown')
        self.assertIn('gate_policy_unknown', unknown['unknown_reasons'])
        self.policy()
        current = self.handle('GET', 'release_gate_policy', 'tester', dict(service='checkout'))
        self.assertEqual(current['policy']['revision'], 1)
        history = self.handle('GET', 'release_gate_policies', 'tester',
                              dict(service='checkout', history='1'))
        self.assertEqual(len(history['policies']), 1)

    # ---------- evaluate ----------

    def test_evaluate_no_data_is_unknown_hold_and_no_permit(self):
        result = self.handle('POST', 'release_gate_evaluate', 'tester', self.event())
        self.assertEqual(result['decision'], 'hold')
        self.assertFalse(result['allowed'])
        self.assertEqual(result['quality'], 'unknown')
        self.assertIn('gate_policy_unknown', result['unknown_reasons'])
        self.assertIsNone(result['permit'])
        self.assertEqual(self.rows('release_permit'), [])

    def test_evaluate_missing_fields_stay_unknown_not_fabricated(self):
        self.policy()
        result = self.handle('POST', 'release_gate_evaluate', 'tester',
                             dict(service='checkout'))
        self.assertEqual(result['decision'], 'hold')
        self.assertFalse(result['allowed'])
        self.assertEqual(result['quality'], 'unknown')
        self.assertIsNone(result['source'])
        self.assertIsNone(result['event_id'])
        self.assertIsNone(result['version'])
        self.assertTrue(any('missing_' in r for r in result['unknown_reasons']))
        self.assertEqual(self.rows('release_permit'), [])

    def test_evaluate_fresh_data_proceeds_evaluation_only(self):
        self.policy(rules=dict(require_release_proceed=True,
                               require_burn_decision=None,
                               permit_validity_seconds=300))
        result = self.handle('POST', 'release_gate_evaluate', 'tester', self.event())
        self.assertEqual(result['decision'], 'proceed')
        self.assertTrue(result['allowed'])
        self.assertEqual(result['quality'], 'fresh')
        self.assertEqual(result['execution_mode'], 'evaluation_only')
        self.assertEqual(result['policy_ref']['revision'], 1)
        self.assertEqual(result['slo_version'],
                         self.pilot.get('hq', 'service', 'checkout')['slo_version'])
        # 评估只评估，不触发部署、通知或事件写入
        self.assertEqual(self.sent, [])
        self.assertEqual(self.pilot.rows('hq', 'deployment', 'checkout'), [])
        self.assertEqual(self.rows('release_permit'), [])

    def test_evaluate_burn_breach_holds(self):
        self.policy(rules=dict(require_release_proceed=True,
                               require_burn_decision='clear',
                               permit_validity_seconds=300))
        # 燃尽无策略 -> 未配置/未知，不允许臆造为 clear
        result = self.handle('POST', 'release_gate_evaluate', 'tester', self.event())
        self.assertFalse(result['allowed'])
        self.assertEqual(result['quality'], 'unknown')

    # ---------- short-term permit ----------

    def test_permit_issued_with_expiry_and_idempotent(self):
        self.policy()
        first = self.handle('POST', 'release_permit', 'tester', self.event())
        self.assertTrue(first['allowed'])
        permit = first['permit']
        self.assertFalse(first['replayed'])
        self.assertEqual(permit['expires_at'], self.f.now + 300)
        self.assertEqual(permit['created_at'], self.f.now)
        self.assertEqual(permit['actor'], 'tester')
        self.assertEqual(permit['execution_mode'], 'evaluation_only')
        replay = self.handle('POST', 'release_permit', 'tester', self.event())
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['permit']['permit_id'], permit['permit_id'])
        self.assertEqual(len(self.rows('release_permit')), 1)
        self.assertEqual(len(self.audit_events()), 1)

    def test_permit_hold_does_not_persist(self):
        # 没有策略 -> hold，许可不落库、不审计
        result = self.handle('POST', 'release_permit', 'tester', self.event())
        self.assertFalse(result['allowed'])
        self.assertIsNone(result['permit'])
        self.assertEqual(self.rows('release_permit'), [])
        self.assertEqual(self.audit_events(), [])

    def test_concurrent_permit_issue_is_idempotent(self):
        self.policy()
        barrier = __import__('threading').Barrier(2)

        def issue(index):
            barrier.wait()
            return self.handle('POST', 'release_permit', 'tester',
                               self.event(event_id='race-' + index))

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(issue, ('a', 'b')))
        self.assertTrue(all(r['allowed'] for r in results))
        self.assertEqual(len(self.rows('release_permit')), 2)  # 两个不同 event_id
        self.assertEqual(len(self.audit_events()), 2)
        # 真正同一 event_id 并发 -> 只有一个许可、一条审计
        barrier2 = __import__('threading').Barrier(2)

        def same(index):
            barrier2.wait()
            return self.handle('POST', 'release_permit', 'tester', self.event())

        with ThreadPoolExecutor(max_workers=2) as pool:
            duplicates = list(pool.map(same, ('a', 'b')))
        self.assertEqual(len({r['permit']['permit_id'] for r in duplicates}), 1)
        self.assertEqual(len(self.rows('release_permit')), 3)
        self.assertEqual(len(self.audit_events()), 3)

    def test_permit_check_rejects_expiry_and_version_mismatch(self):
        self.policy()
        issued = self.handle('POST', 'release_permit', 'tester', self.event())
        permit_id = issued['permit']['permit_id']
        ok = self.handle('POST', 'release_permit_check', 'tester',
                         dict(service='checkout', permit_id=permit_id, version='v1'))
        self.assertTrue(ok['valid'])
        self.assertEqual(ok['decision'], 'proceed')
        self.assertEqual(ok['execution_mode'], 'evaluation_only')
        bad = self.handle('POST', 'release_permit_check', 'tester',
                          dict(service='checkout', permit_id=permit_id, version='v2'))
        self.assertFalse(bad['valid'])
        self.assertIn('version_mismatch', bad['reasons'])
        self.f.now += 301
        expired = self.handle('POST', 'release_permit_check', 'tester',
                              dict(service='checkout', permit_id=permit_id, version='v1'))
        self.assertFalse(expired['valid'])
        self.assertIn('permit_expired', expired['reasons'])

    def test_permit_invalidated_by_policy_change(self):
        self.policy()
        issued = self.handle('POST', 'release_permit', 'tester', self.event())
        permit_id = issued['permit']['permit_id']
        self.f.now += 1
        self.policy(event='p2', expected=1)
        checked = self.handle('POST', 'release_permit_check', 'tester',
                              dict(service='checkout', permit_id=permit_id, version='v1'))
        self.assertFalse(checked['valid'])
        self.assertIn('policy_changed', checked['reasons'])

    def test_permit_tenant_isolation(self):
        self.policy()
        issued = self.handle('POST', 'release_permit', 'tester', self.event())
        permit_id = issued['permit']['permit_id']
        self.assertEqual(self.rows('release_permit'), [issued['permit']])
        # 其他租户看不到许可，也不能用该许可通过检查
        other = self.handle('POST', 'release_permit_check', 'tester',
                            dict(service='checkout', permit_id=permit_id, version='v1'),
                            tenant='prov-a')
        self.assertFalse(other['valid'])
        self.assertIn('permit_unknown', other['reasons'])
        self.assertEqual(self.pilot.rows('prov-a', 'release_permit', 'checkout'), [])

    # ---------- emergency exemption ----------

    def exemption_payload(self, approvals=None, **updates):
        payload = dict(service='checkout', source='ci', event_id='evt-ex',
                       version='v1', reason='production incident SEV1',
                       approvals=approvals if approvals is not None else [])
        payload.update(updates)
        return payload

    def test_exemption_dual_person_requires_two_distinct_approvers(self):
        self.exemption_policy(max_validity_seconds=3600)
        payload = self.exemption_payload(approvals=[
            dict(actor='viewer_wang'), dict(actor='admin')])
        result = self.handle('POST', 'release_exemption', 'ops_admin', payload)
        self.assertEqual(result['mode'], 'dual_person')
        self.assertEqual(result['approvers'], ['viewer_wang', 'admin'])
        self.assertEqual(result['expires_at'], self.f.now + 3600)
        self.assertEqual(result['actor'], 'ops_admin')
        self.assertTrue(any('release_exemption_granted' == e['action']
                            for e in self.audit_events()))
        # 每个审批人单独留痕
        approvals = [e for e in self.audit_events() if e['action'] == 'release_exemption_approval']
        self.assertEqual(len(approvals), 2)

    def test_exemption_independent_permission_single_actor(self):
        self.exemption_policy(max_validity_seconds=600)
        result = self.handle('POST', 'release_exemption', 'admin',
                             self.exemption_payload())
        self.assertEqual(result['mode'], 'independent_permission')
        self.assertEqual(result['granted_by'], 'admin')
        self.assertEqual(result['expires_at'], self.f.now + 600)
        self.assertEqual(len(self.rows('release_exemption')), 1)

    def test_exemption_insufficient_authorization_rejected_and_audited(self):
        self.exemption_policy(max_validity_seconds=600)
        # 单人审批
        with self.assertRaises(CatalogError):
            self.handle('POST', 'release_exemption', 'ops_admin',
                        self.exemption_payload(approvals=[dict(actor='viewer_wang')]))
        # 自审批 + 重复审批
        with self.assertRaises(CatalogError):
            self.handle('POST', 'release_exemption', 'ops_admin',
                        self.exemption_payload(approvals=[
                            dict(actor='ops_admin'), dict(actor='ops_admin')]))
        self.assertEqual(self.rows('release_exemption'), [])
        self.assertTrue(any(e['action'] == 'release_exemption_rejected'
                            for e in self.audit_events()))

    def test_exemption_rejected_when_normal_gate_would_proceed(self):
        # 正常准入可 proceed 的场合不允许申请紧急豁免
        self.policy()
        with self.assertRaises(CatalogError):
            self.handle('POST', 'release_exemption', 'admin', self.exemption_payload())
        self.assertEqual(self.rows('release_exemption'), [])

    def test_exemption_expiry_invalidation(self):
        self.exemption_policy(max_validity_seconds=60)
        result = self.handle('POST', 'release_exemption', 'admin',
                             self.exemption_payload())
        valid = self.handle('GET', 'release_exemption', 'tester',
                            dict(service='checkout', source='ci', event_id='evt-ex'))
        self.assertTrue(valid['valid'])
        self.f.now += 61
        expired = self.handle('GET', 'release_exemption', 'tester',
                              dict(service='checkout', source='ci', event_id='evt-ex'))
        self.assertFalse(expired['valid'])
        self.assertIn('exemption_expired', expired['reasons'])

    def test_exemption_tenant_isolation_and_audit_completeness(self):
        self.exemption_policy(max_validity_seconds=600)
        result = self.handle('POST', 'release_exemption', 'admin',
                             self.exemption_payload())
        self.assertEqual(self.pilot.rows('prov-a', 'release_exemption', 'checkout'), [])
        other = self.handle('GET', 'release_exemption', 'tester',
                            dict(service='checkout', source='ci', event_id='evt-ex'),
                            tenant='prov-a')
        self.assertFalse(other['valid'])
        self.assertIn('exemption_unknown', other['reasons'])
        audit = self.audit_events()[0]
        for key in ('actor', 'action', 'detail', 'created_at', 'service'):
            self.assertIn(key, audit)
        self.assertEqual(audit['service'], 'checkout')

    # ---------- audit listing ----------

    def test_audit_list_is_tenant_scoped_and_append_only(self):
        self.policy()
        self.handle('POST', 'release_permit', 'tester', self.event())
        self.assertEqual(len(self.audit_events()), 1)
        other = self.gate.handle('GET', 'release_audit', 'tester', 'prov-a',
                                 dict(service='checkout'), self.f.now)
        self.assertEqual(other['events'], [])


if __name__ == '__main__':
    unittest.main()
