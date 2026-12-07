"""SLI management boundaries through the real local API Handler."""
import unittest
import http.client
import json
from concurrent.futures import ThreadPoolExecutor

import test_sre_collectors as collectors
import test_sre_sources as sources


class SLIHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c=collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.f=self.c.fixture

    def request(self,*args,**kwargs):return self.c.request(*args,**kwargs)

    def define(self):
        return self.request('POST','sli_definition',dict(service='checkout',sli='custom.jobs',
            kind='custom_count',name='Jobs',numerator='successful jobs',denominator='eligible jobs',
            unit='job',description='fixed counts',expected_version=0),sid=self.c.manager)

    def target(self,**updates):
        payload=dict(service='checkout',sli='availability',request_id='request',expected_version=1,
                     target=98,min_events=10,window_days=30,reason='approved')
        payload.update(updates)
        return payload

    def test_permissions_preview_no_writes_and_bearer_whitelist(self):
        before=self.f.repo._q('SELECT id,data FROM ext_entities ORDER BY id')
        audits=self.f.repo._q('SELECT * FROM audit')
        self.request('POST','sli_target',self.target(),sid=self.f.viewer,expected=403)
        preview=self.request('POST','sli_preview',dict(service='checkout',sli='availability',
            window_mode='rolling',days=1,target=95,min_events=1),sid=self.f.viewer)
        self.assertTrue(preview['counterfactual'])
        self.request('GET','sli_definitions?service=checkout',sid=self.f.viewer)
        self.assertEqual(self.f.repo._q('SELECT id,data FROM ext_entities ORDER BY id'),before)
        self.assertEqual(self.f.repo._q('SELECT * FROM audit'),audits)
        token=self.c.activate(self.c.create())
        for endpoint in ('sli_target','sli_definition','sli_preview'):
            self.request('POST',endpoint,self.target(),token=token,sid=self.c.manager,expected=403)
        self.request('GET','sli_history?service=checkout&sli=availability',token=token,expected=403)

    def test_scoped_zero_sample_definition_reference_and_cross_tenant(self):
        definition=self.define()
        token=self.c.activate(self.c.create(actions=['sample']))
        reread=self.request('GET','sli_definitions?service=checkout&sli=custom.jobs',sid=self.f.viewer)['definitions'][0]
        payload=self.c.sample(sli='custom.jobs',good=0,total=0,definition_ref=reread['definition_ref'])
        self.request('POST','sample',payload,token=token)
        wrong=dict(definition['definition_ref'],id='foreign-definition')
        self.request('POST','sample',dict(payload,event_id='forged',definition_ref=wrong),token=token,expected=400)
        wrong=dict(definition['definition_ref'],version=True)
        self.request('POST','sample',dict(payload,event_id='boolean',definition_ref=wrong),token=token,expected=400)
        self.f.now+=1
        report=self.request('GET','sli_history?service=checkout&sli=custom.jobs',sid=self.f.viewer)
        self.assertEqual(report['summary']['quality'],'zero_traffic')
        self.request('GET','sli_definitions?service=checkout',sid=self.f.other,expected=404)

    def test_concurrent_publish_conflict_idempotency_and_archival(self):
        self.f.now+=1
        def publish(event):
            connection=http.client.HTTPConnection(*self.f.server.server_address,timeout=5)
            try:
                connection.request('POST','/api/ext/sre/pilot/sli_target',json.dumps(self.target(request_id=event)),
                    {'Content-Type':'application/json','Cookie':'sid='+self.c.manager})
                response=connection.getresponse()
                return response.status,json.loads(response.read()),event
            finally:connection.close()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(publish,('first','second')))
        self.assertEqual(sorted(r[0] for r in results),[200,409])
        _,first,event=next(r for r in results if r[0]==200)
        self.assertEqual(next(r[1] for r in results if r[0]==409)['code'],'target_version_conflict')
        audit=self.f.repo._q('SELECT * FROM audit WHERE action=?',('ext:sli_target',))
        replay=self.request('POST','sli_target',self.target(request_id=event),sid=self.c.manager)
        self.assertEqual(replay['id'],first['id'])
        self.assertEqual(self.f.repo._q('SELECT * FROM audit WHERE action=?',('ext:sli_target',)),audit)
        versions=self.request('GET','sli_versions?service=checkout&sli=availability&limit=1',sid=self.f.viewer)
        self.assertEqual(len(versions['versions']),1)
        self.assertEqual(versions['next_cursor'],1)
        self.request('POST','sli_target',dict(self.target(),effective_at=self.f.now-1),sid=self.c.manager,expected=400)
        self.request('POST','service_archive',dict(service='checkout',expected_revision=1,
            request_id='retire',reason='retired'),sid=self.c.manager)
        self.request('POST','sli_target',self.target(expected_version=2,request_id='after'),sid=self.c.manager,expected=409)


class CustomSourceSLITests(unittest.TestCase):
    def test_custom_definitions_do_not_expand_per_source_query_budget(self):
        f=sources.SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(f.doCleanups)
        f.setUp()
        for name in ('a','b','c'):
            f.post('sli_definition',sli='custom.'+name,kind='custom_count',name=name,
                   numerator='good',denominator='total',unit='job',description='count',expected_version=0)
        with self.assertRaises(ValueError):
            f.configure(queries={'custom.a':'a','custom.b':'b','custom.c':'c'})
        self.assertEqual(f.calls,[])

    def test_custom_source_count_binding_and_old_status_compatibility(self):
        f=sources.SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.post('sli_definition',sli='custom.jobs',kind='custom_count',name='Jobs',
               numerator='success jobs',denominator='all jobs',unit='job',description='count',expected_version=0)
        f.post('sli_target',sli='custom.jobs',expected_version=0,request_id='first',target=99,
               min_events=1,window_days=30,reason='approved')
        f.configure(queries={'custom.jobs':'fixture_counts'})
        rejected=f.collect()
        self.assertEqual(rejected['health']['reason'],'definition_unknown')
        self.assertEqual(f.pilot.rows('hq','sample','checkout'),[])
        f.now+=300
        result=f.collect()
        self.assertEqual(result['health']['status'],'healthy')
        rows=f.pilot.rows('hq','sample','checkout')
        # Four pre-definition historical buckets must not be mislabeled as
        # current custom semantics; an unsafe batch is rejected atomically.
        self.assertTrue(all(row['definition_ref']['version']==1 for row in rows))
        f.pilot.handle('GET','status','hq','tester',{'service':'checkout'})


if __name__=='__main__':unittest.main()
