"""Governance uses deterministic clocks and a real loopback upstream."""
import unittest
import os
import socket
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

import test_sre_sources as sources
import test_sre_collectors as collectors


class CollectionTaskTests(unittest.TestCase):
    def setUp(self):
        self.f=sources.SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def control(self,operation):
        return self.f.post('observation_control',source='prom',operation=operation)

    def queue(self,event='job',start=None,end=None):
        return self.f.post('observation_backfill',source='prom',event_id=event,
                           **{'from':self.f.now-1200 if start is None else start,
                              'to':self.f.now-60 if end is None else end})

    def test_pause_resume_keeps_cursor_and_rate_limit_across_restart(self):
        first=self.f.collect()
        self.control('pause')
        self.f.now+=120
        paused=self.f.collect()
        self.assertEqual(paused['health']['reason'],'paused')
        self.assertEqual(len(self.f.calls),1)
        self.assertEqual(paused['cursor'],first['cursor'])
        self.f.repo.conn.close()
        self.f.open()
        self.assertEqual(self.f.collect()['health']['reason'],'paused')
        self.control('resume')
        resumed=self.f.collect()
        self.assertEqual(resumed['cursor'],self.f.now)
        self.assertEqual(len(self.f.pilot.rows('hq','sample','checkout')),7)

    def test_backoff_persists_and_recovers_without_duplicate_counts(self):
        self.f.mode='unauthorized'
        one=self.f.collect()
        self.assertEqual(one['task']['failure_count'],1)
        self.f.now+=60
        two=self.f.collect()
        self.assertEqual(two['task']['failure_count'],2)
        self.assertEqual(two['health']['next_due'],self.f.now+120)
        self.f.repo.conn.close()
        self.f.open()
        self.f.now+=60
        self.f.mode='normal'
        self.f.collect()
        self.assertEqual(len(self.f.calls),2)
        self.f.now+=60
        good=self.f.collect()
        self.assertEqual(good['task']['failure_count'],0)
        self.assertEqual(good['health']['total_samples'],5)
        self.f.collect()
        self.assertEqual(len(self.f.calls),3)

    def test_backoff_cap_and_resume_never_bypass_due_time(self):
        self.f.mode='unauthorized'
        for delay in (60,120,240,480,960,1920,3600,3600):
            failed=self.f.collect()
            self.assertEqual(failed['health']['next_due']-self.f.now,delay)
            calls=len(self.f.calls)
            self.control('pause')
            self.assertEqual(self.control('resume')['state'],'backoff')
            self.f.collect()
            self.assertEqual(len(self.f.calls),calls)
            self.f.now=failed['health']['next_due']

    def test_interrupted_running_backfill_restarts_only_when_due(self):
        self.queue()
        source=self.f.pilot.get('hq','observation_source','checkout/prom')
        task=dict(source['task'],state='running',run_id=1)
        self.f.pilot.put('hq','observation_source','checkout/prom',
                         {'task':task,'health':{'last_attempt':self.f.now,'next_due':self.f.now+60}},'tester')
        self.f.repo.conn.close()
        self.f.open()
        self.f.now+=30
        self.f.collect()
        self.assertEqual(self.f.calls,[])
        self.f.now+=30
        self.f.collect()
        self.assertEqual(len(self.f.calls),1)
        self.assertEqual(len(self.f.pilot.rows('hq','sample','checkout')),10)
        self.f.collect()
        self.assertEqual(len(self.f.calls),1)

    def test_backfill_batches_restart_and_completed_request_idempotency(self):
        self.f.collect()
        live_cursor=self.f.now
        job=self.queue()
        self.assertEqual(self.queue()['id'],job['id'])
        self.f.now+=60
        self.f.collect()
        start,end,step=(int(self.f.calls[-1][1][k][0]) for k in ('start','end','step'))
        self.assertEqual((end-start)//step+1,10)
        self.assertEqual(start,live_cursor-1200)
        self.f.repo.conn.close()
        self.f.open()
        self.f.now+=60
        self.f.collect()
        current=self.f.pilot.get('hq','observation_source','checkout/prom')
        self.assertEqual(current['cursor'],live_cursor)
        completed=self.f.pilot.handle('GET','observation_tasks','hq','tester',{'service':'checkout'})['tasks'][0]['backfill']
        self.assertEqual(completed['status'],'completed')
        self.assertEqual(self.queue(start=live_cursor-1200,end=live_cursor-60)['id'],job['id'])
        self.assertEqual(len(self.f.pilot.rows('hq','sample','checkout')),21)

    def test_backfill_rejects_boundaries_conflicts_and_overlapping_jobs(self):
        now=self.f.now
        for start,end in ((now-90*86400-60,now-90*86400),(now,now+60),
                          (now-61,now),(now-6060,now),(True,now)):
            with self.subTest(start=start,end=end),self.assertRaises(ValueError):
                self.queue(start=start,end=end)
        self.assertEqual(self.f.calls,[])
        self.queue()
        with self.assertRaises(ValueError):
            self.queue(start=now-1140)
        with self.assertRaises(ValueError):
            self.queue(event='other')
        self.control('cancel_backfill')
        self.assertEqual(self.queue(event='other')['status'],'pending')

    def test_disconnected_loopback_recovers_at_due_time(self):
        with socket.socket() as unused:
            unused.bind(('127.0.0.1',0))
            port=unused.getsockname()[1]
        with patch.dict(os.environ,{self.f.config['environment']['url']:'http://127.0.0.1:'+str(port)}):
            failed=self.f.collect()
        self.assertEqual(failed['health']['reason'],'connection_failed')
        self.assertEqual(failed['health']['attempts'],2)
        self.assertEqual(self.f.calls,[])
        self.f.collect()
        self.assertEqual(self.f.calls,[])
        self.f.now+=60
        self.assertEqual(self.f.collect()['health']['total_samples'],5)
        self.f.now+=60
        self.assertEqual(self.f.collect()['health']['total_samples'],6)

    def test_backfill_exact_retention_limit_and_expired_pending_job(self):
        cutoff=self.f.now-90*86400
        job=self.queue(start=cutoff,end=cutoff)
        self.assertEqual(job['from'],cutoff)
        self.f.now+=60
        self.assertEqual(self.f.collect()['task']['state'],'blocked')
        self.assertEqual(self.f.collect()['task']['state'],'blocked')
        self.assertEqual(self.f.calls,[])
        self.assertEqual(self.f.pilot.rows('hq','sample','checkout'),[])
        self.control('cancel_backfill')
        maximum=self.queue(event='max',start=self.f.now-99*60,end=self.f.now)
        self.assertEqual((maximum['to']-maximum['from'])//60+1,100)

    def test_old_cursor_history_gap_does_not_query_or_skip_forward(self):
        cursor=self.f.now-90*86400-120
        self.f.pilot.put('hq','observation_source','checkout/prom',{'cursor':cursor},'tester')
        result=self.f.collect()
        self.assertEqual(self.f.calls,[])
        self.assertEqual(result['cursor'],cursor)
        self.assertEqual(result['health']['reason'],'history_gap')
        self.assertEqual(result['task']['state'],'blocked')

    def test_tick_limits_due_sources_without_starvation(self):
        original=self.f.pilot.observations.list('hq','checkout',self.f.now)[0]
        for index in range(4):
            service='service'+str(index)
            self.f.pilot.handle('POST','services','hq','tester',dict(service=service,name=service,owner='sre',primary='day',backup='lead'))
            config=self.f.pilot.observations.configure('hq',service,dict(service=service,source='prom',
                value_semantics='bucket_counts',queries=original['queries']),self.f.now,'tester')
            env=patch.dict(os.environ,{config['environment']['url']:os.environ[original['environment']['url']],
                                      config['environment']['token']:'local-test-token'})
            env.start()
            self.addCleanup(env.stop)
        self.f.pilot.observations.tick('hq')
        self.assertEqual(len(self.f.calls),2)
        self.f.pilot.observations.tick('hq')
        self.assertEqual(len(self.f.calls),4)


class HTTPTaskTests(unittest.TestCase):
    def setUp(self):
        self.c=collectors.CollectorTests('test_pending_activate_scoped_sample_health_and_secret_redaction')
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.entered,self.release=self.c.upstream()

    def post(self,endpoint,**payload):
        return self.c.request('POST',endpoint,dict(service='checkout',source='prom',**payload),sid=self.c.manager)

    def job(self):
        end=int(self.c.fixture.now//60)*60
        return self.post('observation_backfill',event_id='http-job',**{'from':end-600,'to':end-60})

    def test_task_admin_permission_and_bearer_cannot_choose_range(self):
        token=self.c.activate(self.c.create())
        self.c.request('POST','observation_control',dict(service='checkout',source='prom',operation='pause'),
                       sid=self.c.fixture.viewer,expected=403)
        self.c.request('GET','observation_tasks?service=checkout',token=token,expected=403)
        self.c.request('POST','observation_backfill',dict(service='checkout',source='prom'),token=token,expected=403)
        self.c.request('POST','observation_control',dict(service='checkout',source='prom',operation='resume'),token=token,expected=403)
        self.c.request('POST','observation_collect',dict(service='checkout',source='prom',**{'from':0}),token=token,expected=400)
        self.job()
        self.release.set()
        result=self.c.request('POST','observation_collect',dict(service='checkout',source='prom'),token=token)
        self.assertEqual(result['health']['sample_count'],10)
        tasks=self.c.request('GET','observation_tasks?service=checkout',sid=self.c.fixture.viewer)['tasks']
        self.assertNotIn('environment',str(tasks))
        self.c.fixture.register(self.c.fixture.other)
        self.assertEqual(self.c.request('GET','observation_tasks?service=checkout',sid=self.c.fixture.other)['tasks'],[])

    def test_pause_and_credential_revocation_inflight_backfill(self):
        token=self.c.activate(self.c.create())
        self.job()
        for mutation,expected in (('pause',400),('revoke',401)):
            self.entered.clear()
            self.release.clear()
            with ThreadPoolExecutor(max_workers=1) as executor:
                pending=executor.submit(self.c.request,'POST','observation_collect',
                    dict(service='checkout',source='prom'),token=token,expected=expected)
                try:
                    self.assertTrue(self.entered.wait(2))
                    self.c.request('GET','status?service=checkout',sid=self.c.manager)
                    if mutation=='pause':
                        self.assertEqual(self.post('observation_control',operation='pause')['state'],'paused')
                    else:
                        self.c.request('POST','collector_revoke',{'collector':'agent-one'},sid=self.c.manager)
                finally:
                    self.release.set()
                pending.result(timeout=5)
            self.assertEqual(self.c.fixture.pilot.rows('hq','sample','checkout'),[])
            self.assertEqual(self.c.fixture.pilot.rows('hq','observation_attempt','checkout'),[])
            task=self.c.request('GET','observation_tasks?service=checkout',sid=self.c.manager)['tasks'][0]
            self.assertIsNone(task['backfill']['cursor'])
            self.c.fixture.now+=61
            self.post('observation_control',operation='resume')


if __name__=='__main__':
    unittest.main()
