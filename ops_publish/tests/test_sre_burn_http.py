"""Real loopback HTTP permissions and zero-side-effect burn simulation."""
import unittest
import test_sre_collectors as collectors


class BurnHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c=collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups);self.c.setUp();self.f=self.c.fixture
        self.pilot=self.f.pilot;self.sent=[];self.pilot.sender=lambda p:self.sent.append(p) or 'accepted'
        self.pilot.handle('POST','sli_definition','hq','admin',dict(service='checkout',sli='availability',
            kind='availability',name='Availability',numerator='successful requests',denominator='valid requests',
            unit='request',description='HTTP fixture',expected_version=0))
        self.pilot.slis.baseline('hq',self.pilot.get('hq','service','checkout'),'admin')
        self.f.now+=1
        self.pilot.handle('POST','sli_target','hq','admin',dict(service='checkout',sli='availability',
            request_id='target',expected_version=1,target=99,min_events=10,window_days=30,reason='fixture'))
        self.f.now+=1
        self.policy=dict(service='checkout',request_id='one',expected_revision=0,reason='approved',
            basis={'kind':'single_sli','sli':'availability'},rules=[dict(id='page',short_seconds=300,
                long_seconds=3600,threshold=1,severity='page')])

    def request(self,method,path,payload=None,sid=None,expected=200,token=None):
        return self.c.request(method,path,payload,sid=sid or self.f.viewer,expected=expected,token=token)

    def test_publish_permissions_idempotent_audit_and_read_simulations_no_writes(self):
        self.request('POST','burn_policy',self.policy,expected=403)
        before_audits=self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n']
        self.request('POST','burn_policy',self.policy,sid=self.c.manager)
        self.assertFalse(self.sent)
        self.request('POST','burn_policy',self.policy,sid=self.c.manager)
        self.assertEqual(self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n'],before_audits+1)
        self.f.now+=4001
        self.pilot.handle('POST','sample','hq','admin',dict(service='checkout',sli='availability',source='probe',
            event_id='bad',ts=self.f.now-1,good=98,total=100))
        self.f.now+=2
        end=int(self.f.now);payload={'service':'checkout','from':end-1,'to':end,'step_seconds':60,
            'draft':{'basis':self.policy['basis'],'rules':[dict(self.policy['rules'][0],threshold=10)]}}
        before=self.f.repo._q('SELECT * FROM ext_entities ORDER BY id')
        audits=self.f.repo._q('SELECT * FROM audit ORDER BY id')
        for action in ('burn_policy_simulate','burn_policy_diff'):
            result=self.request('POST',action,payload)
            self.assertTrue(result['counterfactual'])
            self.assertEqual(result['points'][0]['baseline']['decision'],'breach')
            self.assertEqual(result['points'][0]['draft']['decision'],'clear')
            self.assertTrue(result['points'][0]['changed'])
        result=self.request('GET','burn_policy_replay?service=checkout&from=%d&to=%d&step_seconds=60'%(end-1,end))
        self.assertEqual(len(result['points']),1)
        self.assertEqual(result['points'][0]['baseline']['transition'],'would_open')
        self.assertEqual(before,self.f.repo._q('SELECT * FROM ext_entities ORDER BY id'))
        self.assertEqual(audits,self.f.repo._q('SELECT * FROM audit ORDER BY id'));self.assertFalse(self.sent)
        self.request('GET','burn_policies?service=checkout&history=1',sid=self.f.other,expected=404)
        self.request('POST','burn_evaluate',dict(service='checkout',source='manual',event_id='one'),expected=403)
        result=self.request('POST','burn_evaluate',dict(service='checkout',source='manual',event_id='one'),sid=self.c.manager)
        self.assertEqual(result['evaluation']['decision'],'breach')
        audits=self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n']
        self.assertTrue(self.request('POST','burn_evaluate',dict(service='checkout',source='manual',event_id='one'),
                                    sid=self.c.manager)['replayed'])
        self.assertEqual(self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n'],audits)
        self.assertEqual(len(self.sent),1)

    def test_bearer_invalid_inputs_and_archived_history(self):
        token=self.c.activate(self.c.create())
        for endpoint in ('burn_policy','burn_policy_simulate','burn_policy_diff','burn_evaluate'):
            self.request('POST',endpoint,self.policy,sid=self.c.manager,token=token,expected=403)
        self.request('GET','burn_policies?service=checkout',sid=self.c.manager,token=token,expected=403)
        self.request('POST','burn_policy',dict(self.policy,rules=[None]),sid=self.c.manager,expected=400)
        self.request('POST','burn_policy',dict(self.policy,request_id='bad-basis',basis={'kind':'slo_policy','policy_ref':{'id':'foreign','revision':1}}),
                     sid=self.c.manager,expected=409)
        self.request('POST','burn_policy',self.policy,sid=self.c.manager)
        self.request('POST','service_archive',dict(service='checkout',expected_revision=1,request_id='archive',reason='retired'),sid=self.c.manager)
        self.request('POST','burn_evaluate',dict(service='checkout',source='manual',event_id='one'),sid=self.c.manager,expected=409)
        self.request('GET','burn_policies?service=checkout')


if __name__=='__main__':unittest.main()
