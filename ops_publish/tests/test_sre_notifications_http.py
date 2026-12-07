"""Actual loopback provider and public signed callback HTTP contracts."""
import http.client
import json
import os
import secrets
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from unittest.mock import patch
import test_sre_notifications as notifications
import test_sre_collectors as collectors


class ProviderHTTPTests(unittest.TestCase):
    def setUp(self):
        self.t=notifications.NotificationTests();self.addCleanup(self.t.doCleanups);self.t.setUp()
        self.n=self.t.n;self.f=self.t.f;self.pilot=self.t.pilot;self.mode='accepted';self.calls=[]
        outer=self
        self.entered=threading.Event();self.release=threading.Event()
        class Provider(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.calls.append((body,self.headers.get('Authorization')))
                if outer.mode=='pause':outer.entered.set();outer.release.wait(5)
                if outer.mode=='timeout':time.sleep(2.2)
                status=503 if outer.mode=='failure' else 401 if outer.mode=='unauthorized' else 302 if outer.mode=='redirect' else 200
                data=b'x'*65537 if outer.mode=='oversize' else json.dumps({'accepted':True,'provider_message_id':'message-1'}).encode()
                self.send_response(status)
                if status==302:self.send_header('Location','https://example.invalid')
                self.send_header('Content-Length',str(len(data)));self.end_headers()
                try:self.wfile.write(data)
                except (BrokenPipeError,ConnectionResetError):pass
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Provider)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(lambda:(self.server.shutdown(),self.thread.join()))
        os.environ[self.t.provider['environment']['url']]='http://127.0.0.1:'+str(self.server.server_port)+'/send'

    def queue(self):return self.n.queue('hq',self.t.payload(),self.f.now,'tester')

    def test_http_acceptance_receipt_and_no_network_under_pilot_lock(self):
        self.queue()
        def probe(payload):
            acquired=[]
            def worker():
                with self.pilot.lock:acquired.append(True)
            thread=threading.Thread(target=worker);thread.start();thread.join(timeout=.5)
            self.assertTrue(acquired)
            return original(payload)
        original=self.n.http_send
        with patch.object(self.n,'http_send',side_effect=probe):self.n.drain('hq',self.f.now,'tester')
        self.assertEqual(len(self.calls),1)
        row=self.n.delivery('hq',self.t.payload()['delivery_id']);self.assertEqual(row['state'],'accepted')
        self.assertIsNone(row['delivered_at'])
        attempt=self.pilot.rows('hq','notification_attempt','checkout')[0]
        self.t.receive(self.t.receipt(row,attempt))
        self.assertEqual(self.n.delivery('hq',row['delivery_id'])['state'],'delivered')
        self.assertNotIn(os.environ[self.t.provider['environment']['token']],json.dumps(self.t.b.snapshot()))

    def test_backoff_and_three_attempt_limit_survive_restart(self):
        row=self.queue();self.mode='failure'
        self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),1)
        self.n.drain('hq',self.f.now+59,'tester');self.assertEqual(len(self.calls),1)
        self.f.now+=60;self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),2)
        self.f.repo.conn.close();self.f.open();self.pilot=self.f.pilot;self.n=self.pilot.notifications
        self.f.now+=119;self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),2)
        self.f.now+=1;self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),3)
        self.f.now+=1000;self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),3)
        self.assertEqual({c[0]['delivery_id'] for c in self.calls},{row['delivery_id']})

    def test_held_recovery_http_error_and_timeout_are_not_delivery(self):
        row=self.queue()
        self.pilot.put('hq','incident','checkout:fixture',dict(state='resolved',burn_active=False),'tester')
        self.n.drain('hq',self.f.now,'tester');self.assertFalse(self.calls)
        self.assertEqual(self.n.delivery('hq',row['delivery_id'])['attempt_count'],0)
        self.pilot.put('hq','incident','checkout:fixture',dict(state='open',burn_active=True),'tester')
        self.f.now+=60
        self.mode='timeout';self.n.drain('hq',self.f.now,'tester')
        record=self.n.delivery('hq',row['delivery_id']);self.assertEqual(record['transport_state'],'unknown')
        self.assertIsNone(record['delivered_at'])

    def test_inflight_revoke_preserves_transport_observation_but_rejects_receipt(self):
        row=self.queue();self.mode='pause'
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(self.n.drain,'hq',self.f.now,'tester')
            try:
                self.assertTrue(self.entered.wait(2))
                self.t.post('notification_key_revoke',provider='bridge',key_version=1,
                    expected_generation=self.t.provider['generation'],request_id='inflight-revoke',reason='retired')
            finally:self.release.set()
            future.result(5)
        record=self.n.delivery('hq',row['delivery_id'])
        self.assertEqual(record['state'],'accepted');self.assertIsNone(record['delivered_at'])
        outcome=self.pilot.rows('hq','notification_attempt_result','checkout')[0]
        self.assertTrue(outcome['configuration_changed_in_flight'])
        attempt=self.pilot.rows('hq','notification_attempt','checkout')[0]
        with self.assertRaises(notifications.CatalogError):self.t.receive(self.t.receipt(row,attempt))

    def test_response_limit_redirect_and_authentication_failure_never_accept(self):
        row=self.queue();self.mode='oversize';self.n.drain('hq',self.f.now,'tester')
        self.assertEqual(self.n.delivery('hq',row['delivery_id'])['state'],'unknown')
        self.mode='redirect';self.f.now+=60;self.n.drain('hq',self.f.now,'tester')
        self.assertEqual(self.n.delivery('hq',row['delivery_id'])['state'],'blocked')
        self.f.now+=300;backup=self.n.queue('hq',self.t.payload('backup'),self.f.now,'tester')
        self.mode='unauthorized';self.n.drain('hq',self.f.now,'tester')
        self.assertEqual(self.n.delivery('hq',backup['delivery_id'])['state'],'blocked')
        self.f.now+=120;self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),3)

    def test_round_budget_dispatches_two_records_then_remaining_one(self):
        for index in range(3):
            reference='fixture:'+str(index)
            self.pilot.put('hq','incident',reference,dict(code='checkout',service='checkout',ref=reference,
                state='open',burn_active=True,sli='availability',notifications=[],
                timeline=[{'state':'open','ts':self.f.now}]),'tester')
            payload=dict(self.t.payload(),incident=reference,delivery_id=reference+':primary')
            self.n.queue('hq',payload,self.f.now,'tester')
        self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),2)
        self.n.drain('hq',self.f.now,'tester');self.assertEqual(len(self.calls),3)


class ReceiptHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c=collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups);self.c.setUp();self.f=self.c.fixture
        self.n=self.f.pilot.notifications

    def setup_receipt(self):
        provider=self.c.request('POST','notification_provider',dict(provider='bridge',services=['checkout'],
            adapter='http_json_v1',enabled=True,token_required=True,capabilities=['accepted','delivered','read'],
            expected_revision=0,request_id='provider',reason='fixture'),sid=self.c.manager)
        self.secret=secrets.token_urlsafe(32)
        environment=patch.dict(os.environ,{self.n.key_env(provider['id'],1):self.secret})
        environment.start();self.addCleanup(environment.stop)
        provider=self.c.request('POST','notification_key_activate',dict(provider='bridge',expected_generation=1,
            request_id='activate',reason='fixture'),sid=self.c.manager)
        self.f.pilot.put('hq','incident','fixture',dict(code='checkout',service='checkout',ref='fixture',sli='availability',
            state='open',burn_active=True,notifications=[],timeline=[{'state':'open','ts':self.f.now}]),'tester')
        payload=dict(tenant='hq',service='checkout',incident='fixture',sli='availability',route='primary',recipient='day',delivery_id='fixture:primary')
        delivery=self.n.queue('hq',payload,self.f.now,'tester');attempt=self.n.claim('hq',delivery['delivery_id'],self.f.now,'tester')
        return dict(version=1,provider_id=provider['id'],key_version=1,tenant='hq',service='checkout',delivery_id=delivery['delivery_id'],
            attempt_id=attempt['id'],provider_message_id='bridge-message',event_id='delivered',status='delivered',
            occurred_at=int(self.f.now),timestamp=int(self.f.now),nonce=secrets.token_hex(16))

    def signed(self,body):return notifications.NotificationTests.signed(self,body)

    def callback(self,raw,signature='',cookie=False):
        connection=http.client.HTTPConnection(*self.f.server.server_address,timeout=5)
        headers={'Content-Type':'application/json','X-SRE-Signature':signature}
        if cookie:headers['Cookie']='sid='+self.c.manager
        connection.request('POST',notifications.RECEIPT_PATH,raw,headers)
        response=connection.getresponse();body=json.loads(response.read());status=response.status;connection.close()
        return status,body

    def test_actual_signed_callback_invalid_replay_scope_and_concurrency(self):
        body=self.setup_receipt();raw,sig=self.signed(body)
        self.assertEqual(self.callback(raw,cookie=True)[0],401)
        self.assertEqual(self.callback(raw,'v1='+'0'*64)[0],401)
        for changes in ({'tenant':'prov-a'},{'delivery_id':'other'},{'key_version':99},
                        {'timestamp':int(self.f.now)-301},{'timestamp':int(self.f.now)+301}):
            self.assertEqual(self.callback(*self.signed(dict(body,**changes)))[0],401)
        self.assertEqual(self.callback(b'{"version":1,'+raw[1:],sig)[0],400)
        self.assertEqual(self.callback(b' '*4097,sig)[0],413)
        status,result=self.callback(raw,sig);self.assertEqual(status,200);self.assertEqual(result['state'],'delivered')
        self.assertEqual(self.callback(raw,sig)[0],409)
        resigned=dict(body,nonce=secrets.token_hex(16))
        self.assertTrue(self.callback(*self.signed(resigned))[1]['replayed'])
        read=dict(body,event_id='read',status='read',nonce=secrets.token_hex(16));read_raw,read_sig=self.signed(read)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda _:self.callback(read_raw,read_sig),range(2)))
        self.assertCountEqual([r[0] for r in responses],[200,409])
        self.assertEqual(len(self.f.pilot.rows('hq','notification_receipt','checkout')),2)

    def test_key_permission_invalid_provider_shapes_and_no_private_fingerprint_leak(self):
        self.setup_receipt()
        self.f.repo.save_role('ext-notify-only',['ext:read','ext:admin'])
        self.f.repo.save_user('ext-notify-only','unused','hq',['ext-notify-only']);self.f.iam._load()
        sid=self.f.iam.sessions.create('ext-notify-only','hq')
        self.c.request('POST','notification_key_revoke',dict(provider='bridge',key_version=1,expected_generation=2,
            request_id='forbidden',reason='not authorized'),sid=sid,expected=403)
        provider=dict(provider='other',services=['checkout'],adapter='http_json_v1',enabled=True,token_required=True,
            capabilities=[{}],expected_revision=0,request_id='bad',reason='fixture')
        self.c.request('POST','notification_provider',provider,sid=self.c.manager,expected=400)
        rows=self.f.repo._q('SELECT fingerprint FROM sre_notification_keys')
        providers=self.c.request('GET','notification_providers',sid=self.f.viewer)
        entities=self.c.request('GET','/api/ext/entities?kind=pilot_notification_provider',sid=self.f.viewer)
        for row in rows:self.assertNotIn(row['fingerprint'],json.dumps(providers)+json.dumps(entities))

    def test_native_send_boundary_dispatch_and_signed_callback_end_to_end(self):
        from service import api
        from service.iam import IAM
        bridge=ProviderHTTPTests();self.addCleanup(bridge.doCleanups);bridge.setUp()
        iam=IAM(bridge.f.repo);sid=iam.sessions.create('admin','hq')
        api.APP['iam']=iam;api.APP['ext']=bridge.f.platform
        bridge.pilot.notify('hq',bridge.t.service,bridge.t.incident,bridge.f.now,'tester')
        self.assertFalse(bridge.calls)  # final boundary only enqueues the configured provider
        original=bridge.n.http_send
        def lock_probe(attempt):
            observed=[]
            def read():
                with bridge.pilot.lock:observed.append(True)
            thread=threading.Thread(target=read);thread.start();thread.join(.5)
            self.assertTrue(observed)
            return original(attempt)
        with patch.object(bridge.n,'http_send',side_effect=lock_probe):
            result=self.c.request('POST','notification_dispatch',{'service':'checkout'},sid=sid)
        self.assertEqual(result['attempts'][0]['status'],'accepted');self.assertEqual(len(bridge.calls),1)
        delivery=bridge.n.delivery('hq',bridge.t.payload()['delivery_id'])
        attempt=bridge.pilot.rows('hq','notification_attempt','checkout')[0]
        body=bridge.t.receipt(delivery,attempt);raw,sig=bridge.t.signed(body)
        status,receipt=self.callback(raw,sig)
        self.assertEqual(status,200);self.assertEqual(receipt['state'],'delivered')
        records=self.c.request('GET','notification_deliveries?service=checkout',sid=sid)
        self.assertEqual(records['deliveries'][0]['state'],'delivered')
        self.assertIsNone(records['deliveries'][0]['read_at'])

    def test_manage_permissions_and_unsigned_callback_never_uses_cookie(self):
        provider=dict(provider='bridge',services=['checkout'],adapter='http_json_v1',enabled=True,
            token_required=True,capabilities=['accepted'],expected_revision=0,request_id='one',reason='fixture')
        self.c.request('POST','notification_provider',provider,sid=self.f.viewer,expected=403)
        self.c.request('POST','notification_provider',provider,sid=self.c.manager)
        self.c.request('GET','notification_providers',sid=self.f.viewer)
        self.c.request('POST',notifications.RECEIPT_PATH,{},sid=self.c.manager,expected=400)
        token=self.c.activate(self.c.create())
        self.c.request('POST','notification_provider',provider,sid=self.c.manager,token=token,expected=403)


if __name__=='__main__':unittest.main()
