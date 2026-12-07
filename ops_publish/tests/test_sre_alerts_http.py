"""Real HTTP bounds, permission isolation and redacted alert history."""
import json
import unittest
from datetime import datetime,timezone
import test_sre_collectors as collectors


class AlertHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c=collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups);self.c.setUp();self.f=self.c.fixture
        self.sent=[];self.f.pilot.sender=lambda p:self.sent.append(p) or 'accepted'
        self.event=dict(service='checkout',source='monitor',event_id='one',occurred_at=self.f.now,
            rule_key='availability',basis_identity={'kind':'single_sli','sli':'availability'},
            status='firing',quality='fresh',severity='page',payload={'requests':100})

    def request(self,method,path,payload=None,sid=None,expected=200,token=None):
        return self.c.request(method,path,payload,sid=sid or self.f.viewer,expected=expected,token=token)

    def snapshot(self):
        return self.f.repo._q('SELECT * FROM ext_entities ORDER BY id'),self.f.repo._q('SELECT * FROM audit ORDER BY id')

    def test_permissions_replay_audit_cross_tenant_fingerprint_and_preview_purity(self):
        self.request('POST','alert_event',self.event,expected=403)
        first=self.request('POST','alert_event',self.event,sid=self.c.manager)
        before=self.snapshot()
        self.assertTrue(self.request('POST','alert_event',self.event,sid=self.c.manager)['replayed'])
        self.assertEqual(before,self.snapshot())
        self.request('POST','alert_event',dict(self.event,payload={'requests':101}),sid=self.c.manager,expected=409)
        self.assertEqual(self.request('GET','alert_events?service=checkout')['events'][0]['id'],first['id'])
        self.request('GET','alert_groups?service=checkout',sid=self.f.other,expected=404)
        self.request('POST','services',dict(service='checkout',name='Other checkout',owner='sre',primary='day',backup='lead'),sid=self.f.other)
        other=self.request('POST','alert_event',self.event,sid=self.f.other)
        self.assertNotEqual(other['fingerprint'],first['fingerprint'])
        self.request('POST','alert_noise_preview',dict(service='checkout',fingerprint=other['fingerprint']),expected=404)
        before=self.snapshot()
        result=self.request('POST','alert_noise_preview',dict(service='checkout',fingerprint=first['fingerprint']))
        self.assertTrue(result['counterfactual']);self.assertEqual(before,self.snapshot());self.assertFalse(self.sent)
        self.request('GET','alert_events?service=checkout&fingerprint='+first['fingerprint']+'&limit=1')
        for virtual in (None,[],{'tenant':'spoof'}):
            self.request('POST','alert_noise_preview',dict(service='checkout',event=virtual),expected=400)

    def test_secret_redaction_server_owned_fields_limits_and_bearer(self):
        payload={'nested':[{'authorization':'secret-auth','API_KEY':'secret-key','safe':'retained'}],
                 'Cookie':'secret-cookie','credentials':{'secret':'secret-inner'}}
        row=self.request('POST','alert_event',dict(self.event,payload=payload),sid=self.c.manager)
        for value in ('secret-auth','secret-key','secret-cookie','secret-inner'):
            self.assertNotIn(value,json.dumps(self.snapshot()))
            self.assertNotIn(value,json.dumps(row))
        self.assertEqual(row['payload']['nested'][0]['safe'],'retained')
        self.assertEqual(len(row['redacted_fields']),4)
        before=self.snapshot()
        for key in ('tenant','received_at','fingerprint','group','decision','incident_ref'):
            self.request('POST','alert_event',dict(self.event,event_id=key,**{key:'spoof'}),sid=self.c.manager,expected=400)
        for changes in ({'source':'internal.burn'},{'source':'NATIVE.engine'}, {'payload':{'secret':'x'*16384}},
                        {'quality':'healthy'}, {'status':'closed'}, {'severity':'critical'},
                        {'basis_identity':{'kind':'service'}},{'rule_key':[]},{'occurred_at':True}):
            self.request('POST','alert_event',dict(self.event,event_id='invalid',**changes),sid=self.c.manager,expected=400)
        self.assertEqual(before,self.snapshot())
        token=self.c.activate(self.c.create())
        for method,route,body in [('POST','alert_event',self.event),('GET','alert_events?service=checkout',None),
                                  ('POST','alert_noise_preview',dict(service='checkout',fingerprint=row['fingerprint']))]:
            self.request(method,route,body,sid=self.c.manager,token=token,expected=403)

    def test_maintenance_control_audit_cas_archival_and_history(self):
        iso=lambda ts:datetime.fromtimestamp(ts,timezone.utc).isoformat()
        window=dict(service='checkout',maintenance='deploy',expected_revision=0,request_id='window',reason='planned',
                    timezone='UTC',start_local=iso(self.f.now),end_local=iso(self.f.now+300))
        self.request('POST','maintenance_window',window,expected=403)
        self.request('POST','maintenance_window',window,sid=self.c.manager)
        before=self.snapshot()
        self.assertTrue(self.request('POST','maintenance_window',window,sid=self.c.manager)['replayed'])
        self.assertEqual(before,self.snapshot())
        self.f.now+=1
        self.request('POST','maintenance_window',dict(window,request_id='stale'),sid=self.c.manager,expected=409)
        self.request('POST','service_archive',dict(service='checkout',expected_revision=1,request_id='archive',reason='retired'),sid=self.c.manager)
        self.request('POST','alert_event',self.event,sid=self.c.manager,expected=409)
        self.request('POST','maintenance_window',dict(window,expected_revision=1,request_id='update'),sid=self.c.manager,expected=409)
        self.request('POST','maintenance_cancel',dict(service='checkout',maintenance='deploy',expected_revision=1,
                     request_id='cancel',reason='retired'),sid=self.c.manager)
        self.assertEqual(len(self.request('GET','maintenance_windows?service=checkout')['windows']),2)


if __name__=='__main__':unittest.main()
