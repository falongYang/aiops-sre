"""Real HTTP tests for scoped, revocable machine collection credentials."""
import http.client
import json
import os
import secrets
import threading
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from service import api
from service.iam import IAM
import test_sre_integration as integration

SECRET_A = secrets.token_urlsafe(48)
SECRET_B = secrets.token_urlsafe(48)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.fixture=integration.SREIntegrationTests('test_authentication_read_only_and_tenant_scope')
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.register()
        self.manager=self.fixture.writer

    def request(self,method,path,payload=None,sid=None,token=None,expected=200):
        if not path.startswith('/'):
            path='/api/ext/sre/pilot/'+path
        headers={'Content-Type':'application/json'}
        if sid:
            headers['Cookie']='sid='+sid
        if token:
            headers['Authorization']='Bearer '+token
        connection=http.client.HTTPConnection(*self.fixture.server.server_address,timeout=5)
        connection.request(method,path,json.dumps(payload) if payload is not None else None,headers)
        response=connection.getresponse()
        body=json.loads(response.read())
        connection.close()
        self.assertEqual(response.status,expected,body)
        self.assertNotIn(SECRET_A,json.dumps(body))
        self.assertNotIn(SECRET_B,json.dumps(body))
        return body

    def create(self,name='agent-one',actions=None):
        return self.request('POST','collector_identities',dict(collector=name,services=['checkout'],
            actions=actions or ['sample','collect','health']),sid=self.manager)

    def activate(self,row,secret=SECRET_A):
        environment=patch.dict(os.environ,{row['credential_env']:secret})
        environment.start()
        self.addCleanup(environment.stop)
        result=self.request('POST','collector_activate',{'collector':row['collector']},sid=self.manager)
        self.assertNotIn('credential_digest',json.dumps(result))
        return 'srec.'+row['id']+'.'+secret

    def sample(self,**overrides):
        result=dict(service='checkout',source='probe',event_id='one',sli='availability',
                    ts=self.fixture.now,good=100,total=100)
        result.update(overrides)
        return result

    def test_pending_activate_scoped_sample_health_and_secret_redaction(self):
        row=self.create()
        self.assertEqual(row['state'],'pending_credential')
        token=self.activate(row)
        sample=self.request('POST','sample',self.sample(),token=token)
        self.assertTrue(sample['created_by'].startswith('collector:'))
        self.request('GET','observation_health?service=checkout',token=token)
        identities=self.request('GET','collector_identities',sid=self.manager)
        self.assertNotIn('credential_digest',json.dumps(identities))
        generic=self.request('GET','/api/ext/entities?kind=pilot_collector_identity',sid=self.manager)
        self.assertNotIn('credential_digest',json.dumps(generic))
        raw=json.dumps(self.fixture.repo._q('SELECT data FROM ext_entities'))
        audit=json.dumps(self.fixture.repo._q('SELECT detail,target FROM audit'))
        self.assertNotIn(SECRET_A,raw+audit)
        self.assertNotIn('credential_digest',raw)

    def test_allowed_services_tenant_and_payload_spoofing(self):
        row=self.create()
        token=self.activate(row)
        self.request('POST','services',dict(service='other',name='Other',owner='sre',primary='day',backup='lead'),sid=self.manager)
        self.request('POST','sample',self.sample(service='other'),token=token,expected=403)
        self.request('GET','observation_health?service=other',token=token,expected=403)
        for key,value in (('tenant','prov-a'),('user','admin'),('actor','admin'),('data',{'enabled':True})):
            self.request('POST','sample',self.sample(**{key:value}),token=token,expected=400)
        self.request('GET','observation_health?service=checkout&tenant=prov-a',token=token,expected=400)
        self.assertEqual(self.fixture.pilot.rows('hq','sample','checkout'),[])

    def test_token_cannot_escape_to_entities_sources_incidents_or_admin_cookie(self):
        token=self.activate(self.create())
        routes=[('/api/ext/entity',{'kind':'pilot_collector_identity','data':{'enabled':True}}),
                ('/api/ext/entity/delete',{'id':'anything'}),
                ('/api/ext/sre/pilot/observation_sources',{'service':'checkout','source':'x'}),
                ('/api/ext/sre/pilot/incident',{'service':'checkout','state':'closed'}),
                ('/api/ext/sre/pilot/deployment_check',{'service':'checkout','version':'v1'}),
                ('/api/ext/sys/user',{'username':'injected'}),
                ('/api/tenant/switch',{'tenant':'prov-a'}),
                ('/api/login',{'username':'admin','password':'bad'})]
        for path,payload in routes:
            self.request('POST',path,payload,token=token,sid=self.manager,expected=403)
        self.request('GET','collector_identities',token=token,sid=self.manager,expected=403)

    def test_action_scope_rotation_revoke_and_restart(self):
        row=self.create(actions=['sample'])
        old=self.activate(row)
        self.request('GET','observation_health?service=checkout',token=old,expected=403)
        new=self.activate(row,SECRET_B)
        self.request('POST','sample',self.sample(),token=old,expected=401)
        self.request('POST','sample',self.sample(),token=new)
        self.request('POST','collector_revoke',{'collector':row['collector']},sid=self.manager)
        self.request('POST','sample',self.sample(event_id='two'),token=new,expected=401)
        self.fixture.repo.conn.close()
        self.fixture.open_repo()
        self.fixture.iam=IAM(self.fixture.repo)
        api.APP['iam']=self.fixture.iam
        api.APP['ext']=self.fixture.platform
        self.request('POST','sample',self.sample(event_id='two'),token=new,expected=401)

    def test_legacy_writer_reader_and_new_granular_role(self):
        operator=self.fixture.iam.sessions.create('operator_li','hq')
        self.request('POST','sample',self.sample(),sid=operator)
        self.request('POST','sample',self.sample(event_id='visitor'),sid=self.fixture.viewer,expected=403)
        self.request('POST','collector_identities',dict(collector='not-manager',services=['checkout'],actions=['sample']),sid=operator,expected=403)
        self.fixture.repo.save_role('sample-only',['sre_sample:write'])
        self.fixture.repo.save_user('limited','unused','hq',['sample-only'])
        self.fixture.iam._load()
        sid=self.fixture.iam.sessions.create('limited','hq')
        self.request('POST','sample',self.sample(event_id='scoped'),sid=sid)
        self.request('POST','services',dict(service='new'),sid=sid,expected=403)

    def test_identity_scope_and_credentials_not_accepted_in_payload(self):
        for payload in (dict(collector='bad',services=['missing'],actions=['sample']),
                        dict(collector='bad',services=['checkout'],actions=['incident']),
                        dict(collector='bad',services=['checkout'],actions=['sample'],secret=SECRET_A)):
            self.request('POST','collector_identities',payload,sid=self.manager,expected=400)
        row=self.create()
        self.request('POST','collector_activate',{'collector':row['collector']},sid=self.manager,expected=400)
        self.request('POST','sample',self.sample(),token='srec.'+row['id']+'.'+SECRET_A,expected=401)

    def test_unknown_bearer_never_falls_back_to_admin_cookie(self):
        for token in ('unknown','srec.invalid','srec.'+'x'*64+'.'+SECRET_A):
            self.request('POST','/api/ext/entity',{'kind':'some_kind','name':'must-not-save'},
                         sid=self.manager,token=token,expected=401)
        self.assertEqual(self.fixture.platform.entities('hq','some_kind'),[])

    def test_identity_and_secret_are_bound_to_canonical_tenant(self):
        hq=self.create()
        token=self.activate(hq)
        self.fixture.register(self.fixture.other)
        other=self.request('POST','collector_identities',dict(collector=hq['collector'],services=['checkout'],actions=['sample']),sid=self.fixture.other)
        self.assertNotEqual(hq['id'],other['id'])
        self.assertNotEqual(hq['credential_env'],other['credential_env'])
        self.request('POST','sample',self.sample(),token=token)
        self.assertEqual(len(self.fixture.pilot.rows('hq','sample','checkout')),1)
        self.assertEqual(self.fixture.pilot.rows('prov-a','sample','checkout'),[])
        self.request('POST','sample',self.sample(event_id='forged'),
                     token='srec.'+other['id']+'.'+SECRET_A,sid=self.manager,expected=401)

    def test_identity_rejects_non_string_actions_without_server_error(self):
        for actions in ([{}], [[]], [True], 'sample', [], ['*']):
            with self.subTest(actions=actions):
                self.request('POST','collector_identities',dict(collector='invalid-actions',
                             services=['checkout'],actions=actions),sid=self.manager,expected=400)
        self.assertEqual(self.request('GET','collector_identities',sid=self.manager)['identities'],[])

    def test_legacy_entity_writer_cannot_forge_reserved_identity_kind(self):
        operator=self.fixture.iam.sessions.create('operator_li','hq')
        for kind in ('pilot_collector_identity',' pilot_collector_identity','\tpilot_collector_identity '):
            self.request('POST','/api/ext/entity',dict(kind=kind,name='forged',
                         data={'services':['checkout'],'actions':['sample'],'credential_bound':True}),
                         sid=operator,expected=400)
        self.assertEqual(self.request('GET','collector_identities',sid=self.manager)['identities'],[])

    def test_active_identity_survives_restart_and_cannot_reactivate_revoked_secret(self):
        row=self.create()
        token=self.activate(row)
        self.fixture.repo.conn.close()
        self.fixture.open_repo()
        self.fixture.iam=IAM(self.fixture.repo)
        api.APP['iam']=self.fixture.iam
        api.APP['ext']=self.fixture.platform
        self.request('POST','sample',self.sample(),token=token)
        self.request('POST','collector_revoke',{'collector':row['collector']},sid=self.manager)
        self.request('POST','collector_activate',{'collector':row['collector']},sid=self.manager,expected=400)
        self.request('POST','collector_identities',dict(collector=row['collector'],services=['checkout'],
                     actions=['sample'],enabled=True),sid=self.manager)
        self.request('POST','sample',self.sample(event_id='after-reenable'),token=token,expected=401)

    def test_fine_permissions_do_not_inherit_menu_wildcard_or_identity_management(self):
        for role,permissions in (('menu-only',['sre:*']),('health-only',['sre_health:read']),
                                 ('source-only',['sre_source:configure']),('collect-only',['sre_source:collect'])):
            self.fixture.repo.save_role(role,permissions)
            self.fixture.repo.save_user(role,'unused','hq',[role])
        self.fixture.iam._load()
        for role in ('menu-only','health-only','source-only','collect-only'):
            sid=self.fixture.iam.sessions.create(role,'hq')
            self.request('POST','collector_identities',dict(collector='forbidden',services=['checkout'],
                         actions=['sample']),sid=sid,expected=403)
            self.request('POST','sample',self.sample(event_id=role),sid=sid,expected=403)
            self.request('GET','observation_health?service=checkout',sid=sid,
                         expected=200 if role=='health-only' else 403)
            self.request('GET','observation_sources?service=checkout',sid=sid,
                         expected=200 if role=='source-only' else 403)

    def upstream(self):
        entered, release = threading.Event(), threading.Event()
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                params=parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
                entered.set()
                release.wait(5)
                start,end,step=(int(params[k][0]) for k in ('start','end','step'))
                body=json.dumps({'status':'success','data':{'resultType':'matrix','result':[
                    {'metric':{'tenant':'hq','service':'checkout','outcome':outcome},
                     'values':[[ts,count] for ts in range(start,end+1,step)]}
                    for outcome,count in (('good','99'),('total','100'))]}}).encode()
                self.send_response(200)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError,ConnectionResetError):
                    pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Upstream)
        self.addCleanup(server.server_close)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        config=self.request('POST','observation_sources',dict(service='checkout',source='prom',
                            value_semantics='bucket_counts',queries={'availability':'fixture_counts'},
                            timeout_seconds=5),sid=self.manager)
        environment=patch.dict(os.environ,{config['environment']['url']:
                               'http://127.0.0.1:'+str(server.server_port),
                               config['environment']['token']:secrets.token_urlsafe(32)})
        environment.start()
        self.addCleanup(environment.stop)
        return entered,release

    def test_collect_and_health_expose_only_restricted_projection(self):
        entered,release=self.upstream()
        release.set()
        row=self.create(actions=['collect','health'])
        token=self.activate(row)
        result=self.request('POST','observation_collect',dict(service='checkout',source='prom'),token=token)
        self.assertTrue(entered.is_set())
        self.assertEqual(result['health']['status'],'healthy')
        self.assertNotIn('environment',result)
        self.assertNotIn('queries',result)
        report=self.request('GET','observation_health?service=checkout',token=token)
        self.assertEqual(len(report['samples']),5)
        self.assertEqual(set(report['sources'][0]),{'service','source','provider','version','enabled','health'})
        digest=self.fixture.repo.collector_digest(row['id'])
        responses=json.dumps([result,report,self.request('GET','collector_identities',sid=self.manager),
            self.request('GET','/api/ext/entities?kind=pilot_collector_identity',sid=self.manager)])
        audit=json.dumps(self.fixture.repo._q('SELECT detail,target FROM audit'))
        self.assertNotIn(digest,responses+audit)
        self.assertNotIn(SECRET_A,responses+audit)
        self.request('POST','sample',self.sample(),token=token,expected=403)

    def test_inflight_revoke_rotation_and_scope_changes_block_final_commit(self):
        entered,release=self.upstream()
        self.request('POST','services',dict(service='other',name='Other',owner='sre',primary='day',backup='lead'),sid=self.manager)
        for mutation in ('revoke','rotate','actions','services'):
            with self.subTest(mutation=mutation):
                entered.clear()
                release.clear()
                row=self.create(name='race-'+mutation)
                token=self.activate(row)
                with ThreadPoolExecutor(max_workers=1) as executor:
                    pending=executor.submit(self.request,'POST','observation_collect',
                                            dict(service='checkout',source='prom'),token=token,
                                            expected=401 if mutation in ('revoke','rotate') else 403)
                    try:
                        self.assertTrue(entered.wait(2),'upstream did not receive real HTTP request')
                        if mutation=='revoke':
                            self.request('POST','collector_revoke',{'collector':row['collector']},sid=self.manager)
                        elif mutation=='rotate':
                            self.activate(row,SECRET_B)
                        else:
                            self.request('POST','collector_identities',dict(collector=row['collector'],
                                         services=['other'] if mutation=='services' else ['checkout'],
                                         actions=['health'] if mutation=='actions' else ['collect','health']),sid=self.manager)
                    finally:
                        release.set()
                    pending.result(timeout=5)
                source=self.fixture.pilot.get('hq','observation_source','checkout/prom')
                self.assertIsNone(source.get('cursor'))
                self.assertEqual(source['health']['total_samples'],0)
                self.assertGreater(source['health']['next_due'],self.fixture.now)
                self.assertEqual(self.fixture.pilot.rows('hq','sample','checkout'),[])
                self.assertEqual(self.fixture.pilot.rows('hq','observation_attempt','checkout'),[])
                self.fixture.now+=61


if __name__ == '__main__':
    unittest.main()
