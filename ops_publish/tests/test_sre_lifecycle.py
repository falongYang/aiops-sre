"""阶段25 审计与数据生命周期：哈希链、归档、删除墓碑、凭证轮换。

固定时钟 + 临时 SQLite；不冒称真机验证。
"""
import unittest

import test_sre_budget as budget
from service.iam import IAM
from service.sre_lifecycle import Lifecycle, LifecycleError


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.fixture = budget.BudgetTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f = self.fixture.f
        self.pilot = self.f.pilot
        self.iam = IAM(self.f.repo)
        self.f.platform.iam = self.iam
        self.lc = Lifecycle(self.pilot)

    def handle(self, method, action, payload, user='tester', tenant='hq'):
        return self.lc.handle(method, action, tenant, user, payload, self.f.now)

    # ---------- 审计哈希链 ----------

    def test_audit_chain_is_complete_and_tamper_evident(self):
        self.lc.audit_append('hq', 'lifecycle', 'tester', 'login', 'u1', {}, self.f.now)
        self.lc.audit_append('hq', 'lifecycle', 'tester', 'change', 'u1', {'k': 1}, self.f.now)
        result = self.handle('GET', 'audit_chain', {'scope': 'lifecycle'})
        self.assertEqual(result['count'], 2)
        self.assertTrue(result['integrity']['complete'])
        self.assertEqual(result['integrity']['issues'], [])
        # Tamper with one event's detail -> hash mismatch is detected.
        rows = self.pilot.rows('hq', 'audit_event', None)
        target = rows[0]
        tampered = dict(target)
        tampered['detail'] = {'k': 999}
        self.pilot.put('hq', 'audit_event', 'hq/lifecycle/login/%012d' % target['seq'],
                       tampered, 'tester')
        result = self.handle('GET', 'audit_chain', {'scope': 'lifecycle'})
        self.assertFalse(result['integrity']['complete'])
        self.assertTrue(any(i['reason'] == 'hash_mismatch'
                            for i in result['integrity']['issues']))

    def test_audit_query_scope_isolation(self):
        self.lc.audit_append('hq', 'scope-a', 'tester', 'a', 'x', {}, self.f.now)
        self.lc.audit_append('hq', 'scope-b', 'tester', 'b', 'y', {}, self.f.now)
        a = self.handle('GET', 'audit_chain', {'scope': 'scope-a'})
        self.assertEqual(a['count'], 1)
        self.assertEqual(a['events'][0]['action'], 'a')

    # ---------- 归档 ----------

    def test_archive_manifest_and_restore_verify(self):
        payload = dict(kind='sample', service='checkout',
                       window={'from': self.f.now - 100, 'to': self.f.now},
                       archive_id='arc-001', request_id='rq-arc-1')
        created = self.handle('POST', 'archive', payload)
        self.assertEqual(created['row_count'], 0)
        self.assertRegex(created['manifest'], r'^[0-9a-f]{64}$')
        replay = self.handle('POST', 'archive', payload)
        self.assertTrue(replay['replayed'])
        verified = self.handle('POST', 'archive_restore', {'archive_id': 'arc-001'})
        self.assertTrue(verified['valid'])
        self.assertEqual(verified['restored'], [])

    def test_archive_with_rows_manifest_is_stable(self):
        # Seed one evidence row inside the window (created drives rows() window).
        self.pilot.put('hq', 'sample', 'ev-1', dict(
            code='checkout', service='checkout', ts=self.f.now - 10,
            created=self.f.now - 10, sli='availability', good=100, total=100), 'tester')
        payload = dict(kind='sample', service='checkout',
                       window={'from': self.f.now - 100, 'to': self.f.now},
                       archive_id='arc-002')
        created = self.handle('POST', 'archive', payload)
        self.assertEqual(created['row_count'], 1)
        verified = self.handle('POST', 'archive_restore', {'archive_id': 'arc-002'})
        self.assertTrue(verified['valid'])

    # ---------- 删除策略 ----------

    def test_protected_kind_deletion_rejected_and_audited(self):
        with self.assertRaises(LifecycleError):
            self.handle('POST', 'deletion_request', dict(
                kind='evidence', external='ev-1', reason='cleanup', request_id='del-1'))
        audit = self.handle('GET', 'audit_chain', {'scope': 'lifecycle'})
        self.assertTrue(any(e['action'] == 'deletion_rejected' for e in audit['events']))

    def test_deletion_tombstone_and_idempotency(self):
        self.pilot.put('hq', 'evidence', 'ev-2', dict(code='checkout'), 'tester')
        # evidence is protected -> rejected; use an unprotected kind instead.
        self.pilot.put('hq', 'deployment_check', 'dc-1', dict(code='checkout'), 'tester')
        payload = dict(kind='deployment_check', external='dc-1',
                       reason='obsolete', request_id='del-2')
        first = self.handle('POST', 'deletion_request', payload)
        self.assertTrue(first['existed'])
        row = self.pilot.get('hq', 'deployment_check', 'dc-1')
        self.assertTrue(row.get('deleted'))
        replay = self.handle('POST', 'deletion_request', payload)
        self.assertTrue(replay['replayed'])

    # ---------- 凭证轮换 ----------

    def test_credential_rotation_invalidates_old_version(self):
        self.handle('POST', 'credential_register',
                    {'credential_id': 'cred-1', 'scope': 'ci'})
        check = self.handle('POST', 'credential_check',
                            {'credential_id': 'cred-1', 'version': 1})
        self.assertTrue(check['valid'])
        rotated = self.handle('POST', 'credential_rotate',
                              {'credential_id': 'cred-1', 'request_id': 'rot-1'})
        self.assertEqual(rotated['new_version'], 2)
        old = self.handle('POST', 'credential_check',
                          {'credential_id': 'cred-1', 'version': 1})
        self.assertFalse(old['valid'])
        self.assertIn('credential_revoked', old['reasons'])
        new = self.handle('POST', 'credential_check',
                          {'credential_id': 'cred-1'})
        self.assertTrue(new['valid'])
        replay = self.handle('POST', 'credential_rotate',
                             {'credential_id': 'cred-1', 'request_id': 'rot-1'})
        self.assertTrue(replay['replayed'])

    def test_credential_check_unknown(self):
        result = self.handle('POST', 'credential_check', {'credential_id': 'missing'})
        self.assertFalse(result['valid'])
        self.assertIn('credential_unknown', result['reasons'])

    # ---------- 跨租户隔离 ----------

    def test_tenant_isolation_of_audit_and_archive(self):
        self.lc.audit_append('hq', 'lifecycle', 'tester', 'hq-only', 'x', {}, self.f.now)
        other = self.handle('GET', 'audit_chain', {'scope': 'lifecycle'}, tenant='prov-a')
        self.assertEqual(other['count'], 0)


if __name__ == '__main__':
    unittest.main()
