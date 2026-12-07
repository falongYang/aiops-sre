"""Real HTTP SLO policy permissions and side-effect boundaries."""
import copy
import unittest
import test_sre_collectors as collectors


class BudgetHTTPTests(unittest.TestCase):
    def setUp(self):
        self.c=collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups);self.c.setUp();self.f=self.c.fixture
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'admin')
        self.sli_rows={}
        for sli in ('availability','latency'):
            targets=self.f.pilot.slis.targets('hq',self.f.pilot.get('hq','service','checkout'),sli)
            self.sli_rows[sli]=targets[-1]
        self.f.now+=1
        for sli in ('availability','latency'):
            self.f.pilot.handle('POST','sli_target','hq','admin',dict(service='checkout',sli=sli,expected_version=1,
                request_id='target-'+sli,target=99,min_events=10,window_days=30,reason='fixed'))
        self.f.now+=1
        self.writer=self.c.manager;self.viewer=self.f.viewer

    def request(self,method,path,payload=None,sid=None,expected=200):
        return self.c.request(method,path,payload,sid=sid,expected=expected)

    def members(self):
        result=[]
        for sli in ('availability','latency'):
            definition=next(d for d in self.f.pilot.slis.definitions('hq','checkout') if d['sli']==sli)
            target=self.f.pilot.slis.targets('hq',self.f.pilot.get('hq','service','checkout'),sli)[-1]
            result.append({'sli':sli,'definition_ref':definition['definition_ref'],
                           'target_ref':{'id':target['id'],'version':target['version']},'weight':1})
        return result

    def test_real_http_policy_create_history_permissions_and_preview_no_audit(self):
        for sli in ('availability','latency'):
            self.f.pilot.handle('POST','sample','hq','admin',dict(service='checkout',source='probe',
                event_id='sample-'+sli,sli=sli,ts=self.f.now,good=99,total=100))
        self.f.now+=1
        policy={'service':'checkout','expected_version':0,'request_id':'policy-1','reason':'approved',
                'window':{'mode':'rolling','days':1},'members':self.members()}
        self.request('POST','slo_policy',policy,self.viewer,403)
        created=self.request('POST','slo_policy',policy,self.writer)
        self.assertEqual(created['revision'],1)
        self.f.now+=86400
        for sli in ('availability','latency'):
            self.f.pilot.handle('POST','sample','hq','admin',dict(service='checkout',source='probe',
                event_id='fresh-'+sli,sli=sli,ts=self.f.now,good=99,total=100))
        self.f.now+=1
        history=self.request('GET','slo_policy_history?service=checkout&window_mode=rolling&days=1',sid=self.viewer)
        self.assertEqual(history['quality'],'fresh')
        before=self.f.repo._q('SELECT id,updated FROM ext_entities ORDER BY id')
        audits=self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n']
        preview=self.request('POST','slo_policy_preview',{'service':'checkout','window_mode':'rolling',
             'days':1,'policy':{'window':policy['window'],'members':self.members()}},self.viewer)
        after=self.f.repo._q('SELECT id,updated FROM ext_entities ORDER BY id')
        self.assertTrue(preview['counterfactual'])
        self.assertEqual(before,after)
        self.assertEqual(self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n'],audits)
        self.request('POST','slo_policy',dict(policy,request_id='bad',expected_version=1,
                     members=[dict(policy['members'][0],weight=0),policy['members'][1]]),self.writer,400)
        self.request('GET','slo_policy_history?service=checkout&window_mode=rolling&days=1',sid=self.f.other,expected=404)

    def test_preview_window_conflicts_and_invalid_drafts_do_not_write(self):
        draft={'window':{'mode':'rolling','days':1},'members':self.members()}
        before=self.f.repo._q('SELECT * FROM ext_entities ORDER BY id')
        audits=self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n']
        for window in ({'window_mode':'calendar_month','timezone':'UTC'}, {'days':2}):
            with self.subTest(window=window):
                result=self.request('POST','slo_policy_preview',dict(service='checkout',policy=draft,**window),
                                    self.viewer,409)
                self.assertEqual(result['code'],'policy_window_mismatch')
        for invalid in ({'mode':'invalid'}, {'mode':'rolling'}, {'mode':'rolling','days':True},
                        {'mode':'calendar_month'}, {'mode':'calendar_month','timezone':'invalid'}):
            with self.subTest(invalid=invalid):
                self.request('POST','slo_policy_preview',dict(service='checkout',policy=dict(draft,window=invalid)),
                             self.viewer,400)
        for days in (True,1.5):
            self.request('POST','slo_policy_preview',dict(service='checkout',policy=draft,days=days),self.viewer,400)
        for members in ([], [None,None], [dict(draft['members'][0],weight=0),draft['members'][1]],
                        [draft['members'][0],draft['members'][0]]):
            with self.subTest(members=members):
                self.request('POST','slo_policy_preview',dict(service='checkout',policy=dict(draft,members=members)),
                             self.viewer,400)
        self.assertEqual(before,self.f.repo._q('SELECT * FROM ext_entities ORDER BY id'))
        self.assertEqual(audits,self.f.repo._q('SELECT COUNT(*) n FROM audit')[0]['n'])


if __name__=='__main__':unittest.main()
