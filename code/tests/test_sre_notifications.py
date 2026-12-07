"""Private key binding, durable notification evidence and signed receipt semantics."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_sre_burn as burn
from service.sre_catalog import CatalogError


RECEIPT_PATH='/api/ext/sre/notifications/receipt'


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.b=burn.BurnTests();self.addCleanup(self.b.doCleanups);self.b.setUp()
        self.f=self.b.f;self.pilot=self.b.pilot;self.n=self.pilot.notifications
        self.secret=secrets.token_urlsafe(32)
        self.environment=patch.dict(os.environ,{});self.environment.start();self.addCleanup(self.environment.stop)
        self.provider=self.post('notification_provider',provider='bridge',services=['checkout'],adapter='http_json_v1',
            enabled=True,token_required=True,capabilities=['accepted','delivered','read'],expected_revision=0,
            request_id='provider',reason='test bridge')
        os.environ[self.provider['environment']['url']]='http://127.0.0.1:9'
        os.environ[self.provider['environment']['token']]=secrets.token_urlsafe(32)
        os.environ[self.n.key_env(self.provider['id'],1)]=self.secret
        self.provider=self.post('notification_key_activate',provider='bridge',expected_generation=self.provider['generation'],
                                request_id='activate',reason='fixture key')
        self.service=self.pilot.get('hq','service','checkout')
        self.incident=self.pilot.put('hq','incident','checkout:fixture',dict(code='checkout',service='checkout',
            ref='checkout:fixture',state='open',sli='availability',severity='page',burn_active=True,
            routing={k:self.service[k] for k in ('primary','backup','escalate_seconds','timezone','shifts','overrides','policy_version')},
            timeline=[dict(state='open',ts=self.f.now,actor='tester')],notifications=[],actions=[]),'tester')

    def post(self,endpoint,**payload):return self.pilot.handle('POST',endpoint,'hq','tester',payload)

    def payload(self,route='primary'):
        return dict(tenant='hq',service='checkout',incident='checkout:fixture',sli='availability',
                    route=route,recipient='day' if route=='primary' else 'lead',delivery_id='checkout:fixture:'+route)

    def claim(self,route='primary'):
        delivery=self.n.queue('hq',self.payload(route),self.f.now,'tester')
        attempt=self.n.claim('hq',delivery['delivery_id'],self.f.now,'tester')
        self.assertIsNotNone(attempt)
        return delivery,attempt

    def receipt(self,delivery,attempt,status='delivered',**changes):
        body=dict(version=1,provider_id=self.provider['id'],key_version=attempt['key_version'],tenant='hq',
            service='checkout',delivery_id=delivery['delivery_id'],attempt_id=attempt['id'],provider_message_id='message-1',
            event_id='receipt-'+status,status=status,occurred_at=int(self.f.now),timestamp=int(self.f.now),nonce=secrets.token_hex(16))
        body.update(changes);return body

    def signed(self,body,secret=None):
        raw=json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()
        encoded=secret or self.secret
        key=base64.urlsafe_b64decode(encoded+'='*((4-len(encoded)%4)%4))
        signature='v1='+hmac.new(key,b'sre-receipt-v1\nPOST\n'+RECEIPT_PATH.encode()+b'\n'+raw,hashlib.sha256).hexdigest()
        return raw,signature

    def receive(self,body,secret=None):return self.n.receive(*self.signed(body,secret),self.f.now)

    def test_accepted_is_not_delivery_and_read_does_not_invent_delivered_receipt(self):
        delivery,attempt=self.claim()
        self.n.complete('hq',attempt,dict(status='accepted',provider_message_id='message-1'),self.f.now,'tester')
        record=self.n.delivery('hq',delivery['delivery_id'])
        self.assertEqual(record['state'],'accepted');self.assertIsNone(record['delivered_at'])
        self.assertIsNone(record['read_at'])
        proof=self.receive(self.receipt(delivery,attempt,'read'))
        record=self.n.delivery('hq',delivery['delivery_id'])
        self.assertEqual(record['state'],'read');self.assertIsNone(record['delivered_at'])
        self.assertEqual(record['read_receipt_ref'],proof['receipt_id'])
        self.receive(self.receipt(delivery,attempt))
        self.assertEqual(self.n.delivery('hq',delivery['delivery_id'])['state'],'read')
        self.assertIsNotNone(self.n.delivery('hq',delivery['delivery_id'])['delivered_at'])

    def test_signature_binding_time_and_strict_schema(self):
        delivery,attempt=self.claim();body=self.receipt(delivery,attempt)
        raw,sig=self.signed(body)
        with self.assertRaises(CatalogError):self.n.receive(raw,sig[:-1]+('0' if sig[-1]!='0' else '1'),self.f.now)
        for changes in ({'tenant':'other'},{'delivery_id':'another'},{'attempt_id':'unknown'},
                        {'provider_message_id':'wrong'},{'key_version':99},{'timestamp':int(self.f.now)-301},
                        {'timestamp':int(self.f.now)+301},{'timestamp':True},{'status':'success'}):
            if 'provider_message_id' in changes:
                self.n.complete('hq',attempt,dict(status='accepted',provider_message_id='message-1'),self.f.now,'tester')
            with self.subTest(changes=changes):
                with self.assertRaises(CatalogError):self.receive(dict(body,**changes))
        for invalid in (b'{}',b'{"version":1,"version":1}',b' '*4097,b'[]'):
            with self.assertRaises(CatalogError):self.n.receive(invalid,sig,self.f.now)
        self.assertIsNone(self.n.delivery('hq',delivery['delivery_id'])['delivered_at'])

    def test_nonce_replay_rejected_but_resigned_same_event_is_idempotent(self):
        delivery,attempt=self.claim();body=self.receipt(delivery,attempt)
        first=self.receive(body)
        with self.assertRaises(CatalogError):self.receive(body)
        again=self.receive(dict(body,nonce=secrets.token_hex(16)))
        self.assertTrue(again['replayed']);self.assertEqual(first['receipt_id'],again['receipt_id'])
        with self.assertRaises(CatalogError):self.receive(dict(body,nonce=secrets.token_hex(16),status='read'))

    def test_concurrent_nonce_has_one_winner_and_receipt_rollback_is_atomic(self):
        delivery,attempt=self.claim();body=self.receipt(delivery,attempt)
        def receive(_):
            try:return self.receive(body)['receipt_id']
            except CatalogError:return 'rejected'
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(receive,range(2)))
        self.assertEqual(results.count('rejected'),1)
        next_body=self.receipt(delivery,attempt,'read');before=self.b.snapshot();put=self.pilot.put
        def fail(tenant,kind,*args,**kwargs):
            if kind=='notification_receipt':raise RuntimeError('receipt commit failed')
            return put(tenant,kind,*args,**kwargs)
        with patch.object(self.pilot,'put',side_effect=fail):
            with self.assertRaises(RuntimeError):self.receive(next_body)
        self.assertEqual(before,self.b.snapshot())
        self.receive(next_body)

    def test_rotation_grace_revoke_and_private_fingerprint(self):
        delivery,attempt=self.claim();new_secret=secrets.token_urlsafe(32)
        os.environ[self.n.key_env(self.provider['id'],2)]=new_secret
        self.f.now+=1
        self.provider=self.post('notification_key_rotate',provider='bridge',expected_generation=self.provider['generation'],
                                request_id='rotate',reason='new key')
        self.receive(self.receipt(delivery,attempt))
        self.f.now+=300
        second,second_attempt=self.claim('backup')
        self.assertEqual(second_attempt['key_version'],2)
        self.receive(self.receipt(second,second_attempt,event_id='backup-delivered'),new_secret)
        self.f.now+=1
        self.provider=self.post('notification_key_revoke',provider='bridge',key_version=2,
            expected_generation=self.provider['generation'],request_id='revoke',reason='retired')
        with self.assertRaises(CatalogError):self.receive(self.receipt(second,second_attempt,'read'),new_secret)
        self.f.now+=301
        with self.assertRaises(CatalogError):self.receive(self.receipt(delivery,attempt,'read'))
        fingerprint=hashlib.sha256(base64.urlsafe_b64decode(self.secret+'=')).hexdigest()
        entities=json.dumps(self.b.snapshot())
        self.assertNotIn(self.secret,entities);self.assertNotIn(new_secret,entities);self.assertNotIn(fingerprint,entities)
        self.assertTrue(self.f.repo._q('SELECT * FROM sre_notification_keys'))

    def test_environment_drift_and_revoked_key_reuse_are_rejected(self):
        delivery,attempt=self.claim()
        os.environ[self.n.key_env(self.provider['id'],1)]=secrets.token_urlsafe(32)
        with self.assertRaises(CatalogError):self.receive(self.receipt(delivery,attempt))
        os.environ[self.n.key_env(self.provider['id'],1)]=self.secret
        self.f.now+=1
        self.provider=self.post('notification_key_revoke',provider='bridge',key_version=1,
            expected_generation=self.provider['generation'],request_id='revoke',reason='retired')
        os.environ[self.n.key_env(self.provider['id'],2)]=self.secret
        with self.assertRaises(CatalogError):self.post('notification_key_rotate',provider='bridge',
            expected_generation=self.provider['generation'],request_id='bad-rotate',reason='reuse')

    def test_claim_interruption_counts_budget_and_is_not_delivery_evidence(self):
        delivery,first=self.claim()
        self.f.now+=60
        second=self.n.claim('hq',delivery['delivery_id'],self.f.now,'tester')
        self.assertEqual(second['attempt_number'],2)
        self.f.now+=120
        third=self.n.claim('hq',delivery['delivery_id'],self.f.now,'tester')
        self.assertEqual(third['attempt_number'],3)
        self.f.now+=120
        self.assertIsNone(self.n.claim('hq',delivery['delivery_id'],self.f.now,'tester'))
        row=self.n.delivery('hq',delivery['delivery_id'])
        self.assertEqual(row['transport_state'],'unknown');self.assertEqual(row['error_code'],'interrupted')
        self.assertIsNone(row['delivered_at'])

    def test_provider_cas_and_delivery_payload_binding(self):
        payload=self.payload();first=self.n.queue('hq',payload,self.f.now,'tester')
        self.assertEqual(self.n.queue('hq',payload,self.f.now,'tester')['id'],first['id'])
        with self.assertRaises(CatalogError):self.n.queue('hq',dict(payload,recipient='someone-else'),self.f.now,'tester')
        with self.assertRaises(CatalogError):self.post('notification_provider',provider='bridge',services=['checkout'],
            adapter='http_json_v1',enabled=True,token_required=True,capabilities=['accepted'],
            expected_revision=0,request_id='stale',reason='stale')

    def test_attempt_visibility_uses_completion_and_unconfirmed_restart_evidence(self):
        delivery,attempt=self.claim()
        self.n.complete('hq',attempt,dict(status='accepted',provider_message_id='message-1'),self.f.now,'tester')
        result=self.pilot.handle('GET','notification_attempts','hq','tester',{'service':'checkout'})
        self.assertEqual(result['attempts'][0]['visible_state'],'accepted')
        self.f.now+=300;second,second_attempt=self.claim('backup')
        self.f.repo.conn.close();self.f.open();self.pilot=self.f.pilot;self.n=self.pilot.notifications
        view=self.pilot.handle('GET','notification_deliveries','hq','tester',{'service':'checkout','delivery_id':second['delivery_id']})
        self.assertEqual(view['deliveries'][0]['state'],'unknown')
        self.assertIsNone(view['deliveries'][0]['delivered_at'])

    def test_receipt_authorization_rechecked_after_concurrent_revoke(self):
        delivery,attempt=self.claim();body=self.receipt(delivery,attempt)
        entered,release=threading.Event(),threading.Event();original=self.n.secret
        def paused(*args,**kwargs):
            secret=original(*args,**kwargs);entered.set()
            if not release.wait(5):raise RuntimeError('test release timeout')
            return secret
        with patch.object(self.n,'secret',side_effect=paused),ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(self.receive,body)
            try:
                self.assertTrue(entered.wait(2))
                self.provider=self.post('notification_key_revoke',provider='bridge',key_version=1,
                    expected_generation=self.provider['generation'],request_id='concurrent-revoke',reason='retired')
            finally:release.set()
            with self.assertRaises(CatalogError):future.result(5)
        self.assertFalse(self.pilot.rows('hq','notification_receipt'))

    def test_queued_primary_is_held_when_its_route_is_no_longer_current(self):
        row=self.n.queue('hq',self.payload(),self.f.now,'tester')
        self.f.now+=301
        self.assertIsNone(self.n.claim('hq',row['delivery_id'],self.f.now,'tester'))

    def test_receipt_time_window_rechecked_before_commit(self):
        delivery,attempt=self.claim();body=self.receipt(delivery,attempt)
        original=self.n.secret;first=True
        def advance_clock(*args,**kwargs):
            nonlocal first
            secret=original(*args,**kwargs)
            if first:self.f.now+=301;first=False
            return secret
        with patch.object(self.n,'secret',side_effect=advance_clock):
            with self.assertRaises(CatalogError):self.receive(body)
        self.assertFalse(self.pilot.rows('hq','notification_receipt'))

    def test_completion_and_incident_projection_rollback_together(self):
        delivery,attempt=self.claim();before=self.b.snapshot();put=self.pilot.put
        def fail(tenant,kind,*args,**kwargs):
            if kind=='incident':raise RuntimeError('projection commit failed')
            return put(tenant,kind,*args,**kwargs)
        with patch.object(self.pilot,'put',side_effect=fail):
            with self.assertRaises(RuntimeError):self.n.complete('hq',attempt,
                dict(status='accepted',provider_message_id='message-1'),self.f.now,'tester')
        self.assertEqual(before,self.b.snapshot())


if __name__=='__main__':unittest.main()
