"""Catalog permissions and archival barriers through the real HTTP Handler."""
import unittest
from concurrent.futures import ThreadPoolExecutor

import test_sre_collectors as collectors


class CatalogHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c=collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f=self.c.fixture

    def request(self,*args,**kwargs):return self.c.request(*args,**kwargs)

    def archive(self,revision=1,**kwargs):
        return self.request('POST','service_archive',dict(service='checkout',expected_revision=revision,
            request_id='retire',reason='retired'),**kwargs)

    def test_permissions_legacy_warnings_and_archive_replay(self):
        operator=self.f.iam.sessions.create('operator_li','hq')
        self.request('GET','service_catalog',sid=self.f.viewer)
        self.archive(sid=operator,expected=403)
        self.archive(sid=self.f.viewer,expected=403)
        row=self.request('POST','services',dict(service='checkout',name='Checkout',owner='new-owner',primary='day',backup='lead'),sid=operator)
        self.assertIn('catalog_revision_not_provided',row['warnings'])
        archived=self.archive(revision=row['catalog_revision'],sid=self.c.manager)
        replay=self.archive(revision=row['catalog_revision'],sid=self.c.manager)
        self.assertEqual(archived['id'],replay['id'])
        self.assertTrue(replay['replayed'])
        audit=self.f.repo._q('SELECT * FROM audit WHERE action=?',('ext:service_archive',))
        self.assertEqual(len(audit),1)
        self.assertEqual(self.request('GET','services',sid=self.f.viewer)['services'],[])
        self.assertEqual(len(self.request('GET','services?include_archived=1',sid=self.f.viewer)['services']),1)
        self.assertEqual(len(self.request('GET','service_catalog?lifecycle=archived',sid=self.f.viewer)['services']),1)

    def test_granular_role_conflict_and_cross_tenant(self):
        self.f.repo.save_role('catalog-only',['sre_catalog:read','sre_catalog:manage'])
        self.f.repo.save_user('catalog-user','unused','hq',['catalog-only'])
        self.f.iam._load()
        sid=self.f.iam.sessions.create('catalog-user','hq')
        self.request('POST','services',dict(service='checkout',name='Checkout',owner='sre',primary='day',backup='lead',availability=90),
                     sid=sid,expected=403)
        row=self.request('POST','service_update',dict(service='checkout',expected_revision=1,patch={'owner':''}),sid=sid)
        self.assertEqual(row['owner_state'],'missing')
        error=self.request('POST','service_update',dict(service='checkout',expected_revision=1,patch={'owner':'stale'}),sid=sid,expected=409)
        self.assertEqual(error['code'],'catalog_revision_conflict')
        self.request('GET','service_detail?service=checkout',sid=self.f.other,expected=404)
        self.request('GET','service_catalog?limit=0',sid=sid,expected=400)
        self.request('POST','service_update',dict(service='checkout',expected_revision=2,patch={'tenant':'prov-a'}),sid=sid,expected=400)

    def test_inflight_backfill_archive_preserves_source_job_and_identity(self):
        entered,release=self.c.upstream()
        identity=self.c.create(actions=['collect','health'])
        token=self.c.activate(identity)
        end=int(self.f.now//60)*60
        job=self.request('POST','observation_backfill',{'service':'checkout','source':'prom','event_id':'past',
            'from':end-120,'to':end-60},sid=self.c.manager)
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending=executor.submit(self.request,'POST','observation_collect',{'service':'checkout','source':'prom'},
                                    token=token,expected=403)
            try:
                self.assertTrue(entered.wait(2))
                self.archive(sid=self.c.manager)
            finally:release.set()
            pending.result(timeout=5)
        source=self.f.pilot.get('hq','observation_source','checkout/prom')
        self.assertTrue(source['enabled'])
        self.assertIsNone(source.get('cursor'))
        self.assertEqual(self.f.pilot.rows('hq','sample','checkout'),[])
        self.assertEqual(self.f.pilot.rows('hq','observation_attempt','checkout'),[])
        stored=self.f.platform.entity('hq','pilot_observation_backfill',job['id'])
        self.assertEqual(stored['status'],'pending')
        self.assertIsNone(stored['cursor'])
        self.assertEqual(self.f.pilot.collectors.find('hq',identity['collector'])['services'],['checkout'])
        health=self.request('GET','observation_health?service=checkout',token=token)
        self.assertEqual(health['sources'][0]['health']['reason'],'service_archived')
        tasks=self.request('GET','observation_tasks?service=checkout',sid=self.c.manager)
        self.assertEqual(tasks['tasks'][0]['state'],'archived')
        self.request('POST','observation_control',{'service':'checkout','source':'prom','operation':'resume'},sid=self.c.manager,expected=409)
        self.request('POST','observation_backfill',{'service':'checkout','source':'prom','event_id':'new',
            'from':end-120,'to':end-60},sid=self.c.manager,expected=409)
        self.f.pilot.tick('hq')

    def test_archived_bindings_new_sources_and_machine_catalog_escape(self):
        row=self.c.create()
        token=self.c.activate(row)
        self.archive(sid=self.c.manager)
        self.request('POST','sample',self.c.sample(),token=token,expected=403)
        self.request('POST','service_update',dict(service='checkout',expected_revision=2,patch={'owner':'bad'}),
                     token=token,sid=self.c.manager,expected=403)
        self.request('POST','collector_identities',dict(collector='new',services=['checkout'],actions=['sample']),sid=self.c.manager,expected=400)
        self.request('POST','observation_sources',dict(service='checkout',source='prom',value_semantics='bucket_counts',
            queries={'availability':'counts'}),sid=self.c.manager,expected=409)


if __name__=='__main__':unittest.main()
