"""Versioned burn rules, pure event-time replay and explicit incident execution."""
import copy
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_sre_budget as budget
from service.sre_catalog import CatalogError


class BurnTests(unittest.TestCase):
    def setUp(self):
        self.fixture=budget.BudgetTests()
        self.addCleanup(self.fixture.doCleanups);self.fixture.setUp()
        self.f=self.fixture.f;self.pilot=self.f.pilot;self.sent=[]
        self.pilot.sender=lambda payload:self.sent.append(payload) or 'accepted'
        for sli in ('availability','latency'):self.fixture.definition(sli)
        self.pilot.slis.baseline('hq',self.pilot.get('hq','service','checkout'),'tester')
        for sli in ('availability','latency'):self.fixture.target(sli,target=99)
        self.f.now+=1

    def post(self,endpoint,**payload):
        return self.f.post(endpoint,service='checkout',**payload)

    def get(self,action,**payload):
        return self.pilot.handle('GET',action,'hq','tester',dict(service='checkout',**payload))

    def draft(self,threshold=1,**updates):
        result=dict(basis={'kind':'single_sli','sli':'availability'},rules=[
            dict(id='page',short_seconds=300,long_seconds=3600,threshold=threshold,severity='page')])
        result.update(updates);return result

    def publish(self,event='one',expected=0,**updates):
        return self.post('burn_policy',request_id=event,expected_revision=expected,reason='approved',**self.draft(**updates))

    def sample(self,event='sample',good=98,ts=None,sli='availability',total=100):
        return self.fixture.sample(sli,event,good,total,ts=self.f.now-1 if ts is None else ts)

    def point(self,at=None):
        return self.pilot.burns.point('hq',self.pilot.get('hq','service','checkout'),
                                     self.f.now if at is None else at,self.f.now)

    def snapshot(self):
        return self.f.repo._q('SELECT * FROM ext_entities ORDER BY id')

    def test_publish_cas_request_replay_and_no_execution(self):
        row=self.publish();self.assertEqual(row['revision'],1)
        self.assertTrue(self.publish()['replayed']);self.assertFalse(self.sent)
        self.assertEqual(self.pilot.incidents('hq','checkout'),[])
        with self.assertRaises(CatalogError):self.publish(threshold=2)
        with self.assertRaises(CatalogError):self.publish(event='stale',expected=0)
        with self.assertRaises(CatalogError):self.publish(event='same-time',expected=1)
        self.f.now+=1
        self.assertEqual(self.publish(event='two',expected=1)['revision'],2)
        self.assertTrue(self.publish()['replayed'])
        self.assertEqual(len(self.get('burn_policies',history='1')['policies']),2)

    def test_both_windows_page_priority_exact_threshold_and_half_open(self):
        self.publish(rules=[dict(id='ticket',short_seconds=60,long_seconds=300,threshold=.5,severity='ticket'),
                            dict(id='page',short_seconds=300,long_seconds=3600,threshold=2,severity='page')])
        self.f.now+=4000
        self.sample(good=99);self.sample('excluded-end',good=0,ts=self.f.now)
        result=self.point();self.assertEqual(result['severity'],'ticket')
        # Target 50% makes an exact binary denominator for the equality boundary.
        self.f.now+=1;self.fixture.target('availability',target=50,version=2,event='fifty')
        self.f.now+=4000;self.sample('equal',good=0)
        self.assertEqual(self.point()['severity'],'page')
        self.sample('old-bad',good=0,ts=self.f.now-600)
        self.f.now+=301
        self.assertEqual(self.point()['decision'],'hold')

    def test_replay_revision_switch_missing_history_and_draft_are_pure(self):
        start=self.f.now;self.publish();self.f.now+=4000;self.sample()
        before=self.snapshot()
        unknown=self.point(start-1);self.assertEqual(unknown['decision'],'hold')
        self.assertIn('policy_history_unknown',unknown['unknown_reasons'])
        self.f.now+=1
        simulated=self.post('burn_policy_simulate',**{'from':int(self.f.now)-1,'to':int(self.f.now),
            'step_seconds':60,'draft':self.draft(threshold=10)})
        self.assertTrue(simulated['counterfactual'])
        self.assertEqual(simulated['points'][0]['baseline']['decision'],'breach')
        self.assertEqual(simulated['points'][0]['draft']['decision'],'clear')
        self.assertEqual(before,self.snapshot());self.assertFalse(self.sent)
        self.publish(event='next',expected=1,threshold=10)
        self.assertEqual(self.point()['decision'],'clear')
        self.assertEqual(self.point(self.f.now-1)['decision'],'breach')

    def test_invalid_rules_and_replay_limits_reject_without_writes(self):
        before=self.snapshot()
        rule=self.draft()['rules'][0]
        for invalid in ([],[None],[dict(rule,threshold=True)],[dict(rule,short_seconds=3600)],
                        [dict(rule,threshold=float('inf'))],[rule,rule]):
            with self.assertRaises(ValueError):self.publish(rules=invalid)
        for values in ({'from':0,'to':self.f.now,'step_seconds':60},
                       {'from':self.f.now-100,'to':self.f.now+1,'step_seconds':60},
                       {'from':self.f.now-100,'to':self.f.now,'step_seconds':True}):
            with self.assertRaises(ValueError):self.get('burn_policy_replay',**values)
        self.assertEqual(before,self.snapshot())

    def test_unknown_zero_and_target_switch_never_trigger(self):
        self.publish();self.f.now+=4000
        self.assertEqual(self.point()['decision'],'hold')
        self.sample(good=0,total=0);self.assertEqual(self.point()['decision'],'hold')
        self.sample('bad');self.assertEqual(self.point()['decision'],'breach')
        self.fixture.target('availability',target=98,version=2,event='change')
        self.sample('new-version',ts=self.f.now)
        self.f.now+=1
        self.assertEqual(self.point()['decision'],'hold')

    def test_concurrent_publish_has_single_winner(self):
        def publish(index):
            try:return self.publish(event='race-'+str(index))['revision']
            except CatalogError:return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(publish,range(2)))
        self.assertCountEqual(results,[1,'conflict'])

    def combo_basis(self,window=None):
        row=self.fixture.policy([self.fixture.member('availability',1),self.fixture.member('latency',1)],window=window)
        return dict(kind='slo_policy',policy_ref={'id':row['id'],'revision':row['revision']})

    def test_calendar_subwindow_must_not_cross_local_month_and_combo_change_holds(self):
        basis=self.combo_basis(window={'mode':'calendar_month','timezone':'America/New_York'})
        self.publish(basis=basis)
        start=budget.at(2026,12,1,5)
        self.f.now=start+300
        for sli in ('availability','latency'):self.sample('month-'+sli,sli=sli)
        self.assertIn('window_outside_budget_period',self.point()['unknown_reasons'])
        self.f.now=start+4000
        for sli in ('availability','latency'):self.sample('later-'+sli,sli=sli)
        self.assertEqual(self.point()['decision'],'breach')
        self.fixture.policy([self.fixture.member('availability',1),self.fixture.member('latency',1)],
                            expected=1,event='combo-next',window={'mode':'rolling','days':1})
        self.assertIn('basis_revision_conflict',self.point()['unknown_reasons'])
        self.assertTrue(self.publish(basis=basis)['replayed'])
        self.f.now+=1
        with self.assertRaises(CatalogError):self.publish(event='bad-window',expected=1,
            basis=dict(basis,window={'mode':'rolling','days':1}))

    def test_long_window_exceeds_rolling_budget_and_history_never_falls_back(self):
        self.publish(basis=self.combo_basis(window={'mode':'rolling','days':1}),rules=[
            dict(id='ticket',short_seconds=300,long_seconds=2*86400,threshold=1,severity='ticket')])
        self.f.now+=3*86400
        self.assertIn('window_outside_budget_period',self.point()['unknown_reasons'])
        self.assertEqual(self.point(self.f.now-4*86400)['decision'],'hold')

    def test_first_enable_blocks_legacy_active_or_locked_incidents(self):
        self.sample(good=0);self.post('evaluate')
        incident=self.pilot.incidents('hq','checkout')[0]
        with self.assertRaises(CatalogError):self.publish()
        self.pilot.put('hq','incident',incident['ref'],dict(state='closed',burn_active=True),'tester')
        with self.assertRaises(CatalogError):self.publish()
        self.pilot.put('hq','incident',incident['ref'],dict(burn_active=False),'tester')
        self.assertEqual(self.publish()['revision'],1)

    def test_real_engine_one_incident_unknown_clear_and_new_cycle(self):
        self.publish();self.f.now+=4000;self.sample(good=0)
        result=self.post('burn_evaluate',source='manual',event_id='first')
        self.assertEqual(result['evaluation']['decision'],'breach')
        first=self.pilot.incidents('hq','checkout')[0]
        original=copy.deepcopy(first['trigger_snapshot'])
        self.assertEqual(len(self.sent),1)
        self.assertTrue(self.post('burn_evaluate',source='manual',event_id='first')['replayed'])
        self.assertEqual(len(self.sent),1)
        self.f.now+=1;self.publish(event='update',expected=1,threshold=2)
        self.post('evaluate')  # same engine, never the legacy SLI loop
        self.assertEqual(len(self.pilot.incidents('hq','checkout')),1)
        current=self.pilot.get('hq','incident',first['ref'])
        self.assertEqual(current['trigger_snapshot'],original)
        self.f.now+=901;self.post('evaluate')
        self.assertEqual(self.pilot.get('hq','incident',first['ref'])['state'],'open')
        self.f.now+=3600;self.sample('healthy',good=100)
        self.post('evaluate')
        self.assertEqual(self.pilot.get('hq','incident',first['ref'])['state'],'resolved')
        self.f.now+=3601;self.sample('bad-again',good=0);self.post('evaluate')
        self.assertEqual(len(self.pilot.incidents('hq','checkout')),2)

    def test_manual_close_while_burning_does_not_reopen_and_transaction_rolls_back(self):
        self.publish();self.f.now+=4000;self.sample(good=0)
        original=self.pilot.put
        def fail_request(tenant,kind,*args,**kwargs):
            if kind=='burn_evaluation':raise RuntimeError('injected commit failure')
            return original(tenant,kind,*args,**kwargs)
        before=self.snapshot()
        with patch.object(self.pilot,'put',side_effect=fail_request):
            with self.assertRaises(RuntimeError):self.post('burn_evaluate',source='manual',event_id='rollback')
        self.assertEqual(self.snapshot(),before);self.assertFalse(self.sent)
        self.post('evaluate');first=self.pilot.incidents('hq','checkout')[0]
        for state in ('acknowledged','resolved','closed'):
            values=dict(ref=first['ref'],state=state,note='manual')
            if state=='closed':values.update(owner='sre',action='fixed',due=self.f.now+60)
            self.post('incident',**values)
        self.f.now+=1;self.post('evaluate')
        self.assertEqual(len(self.pilot.incidents('hq','checkout')),1)

    def test_publish_failure_is_atomic_and_explicit_import_has_provenance(self):
        original=self.pilot.put
        def fail(tenant,kind,*args,**kwargs):
            if kind=='burn_policy_request':raise RuntimeError('request failure')
            return original(tenant,kind,*args,**kwargs)
        before=self.snapshot()
        with patch.object(self.pilot,'put',side_effect=fail):
            with self.assertRaises(RuntimeError):self.publish()
        self.assertEqual(self.snapshot(),before)
        from service.sre_pilot import DEFAULT_POLICY,WINDOWS
        rules=[dict(id='legacy-'+str(i),short_seconds=WINDOWS[r['short']],long_seconds=WINDOWS[r['long']],
                    threshold=r['threshold'],severity=r['severity']) for i,r in enumerate(DEFAULT_POLICY)]
        row=self.post('burn_policy',request_id='import',expected_revision=0,reason='explicit import',
            provenance='explicit_legacy_import',**self.draft(rules=rules))
        self.assertEqual(row['provenance'],'explicit_legacy_import')

    def test_single_source_collection_health_is_unknown_until_exact_attempt(self):
        self.publish();self.f.now+=4000;sample=self.sample()
        self.pilot.put('hq','sample','checkout/probe/sample',dict(source_ref='prom',source_version=1,collected_at=self.f.now-1),'tester')
        self.assertIn('historical_source_health_unknown',self.point()['unknown_reasons'])
        self.pilot.put('hq','observation_attempt','prom:exact',dict(code='checkout',source='prom',source_version=1,
            ts=self.f.now-1,created=self.f.now-1,health={'status':'healthy'}),'tester')
        self.assertEqual(self.point()['decision'],'breach')
        self.pilot.put('hq','observation_attempt','prom:later',dict(code='checkout',source='prom',source_version=1,
            ts=self.f.now,created=self.f.now,health={'status':'degraded'}),'tester')
        self.assertIn('source_degraded',self.point()['unknown_reasons'])

    def test_decimal_threshold_equality_is_not_lost_to_float_rounding(self):
        self.publish();self.f.now+=4000;self.sample(good=99)
        self.assertEqual(self.point()['severity'],'page')
        self.f.now+=1;self.publish(event='above',expected=1,threshold=1.000000000001)
        self.assertEqual(self.point()['decision'],'clear')

    def test_effective_target_boundary_requires_exact_reference_at_evaluation(self):
        self.publish();self.f.now+=4000;self.sample(good=0)
        self.assertEqual(self.point()['decision'],'breach')
        self.fixture.target('availability',target=98,version=2,event='new-target')
        self.assertEqual(self.point()['decision'],'hold')

    def test_scheduler_retries_delivery_without_duplicate_incident_after_restart(self):
        self.publish();self.f.now+=4000;self.sample(good=0)
        self.pilot.sender=lambda p:self.sent.append(p) or 'failed'
        self.pilot.tick('hq');self.assertEqual(len(self.sent),1)
        self.pilot.tick('hq');self.assertEqual(len(self.sent),1)
        self.f.now+=60;self.pilot.tick('hq');self.assertEqual(len(self.sent),2)
        self.assertEqual(self.sent[0]['delivery_id'],self.sent[1]['delivery_id'])
        self.assertEqual(len(self.pilot.incidents('hq','checkout')),1)
        self.f.repo.conn.close();self.f.open();self.pilot=self.f.pilot
        self.pilot.sender=lambda p:self.sent.append(p) or 'accepted'
        self.f.now+=60;self.pilot.tick('hq');self.assertEqual(len(self.sent),3)
        self.assertEqual(len(self.pilot.incidents('hq','checkout')),1)

    def test_unknown_window_prevents_another_rules_known_page_hit(self):
        self.publish(rules=[dict(id='page',short_seconds=300,long_seconds=3600,threshold=1,severity='page'),
                            dict(id='ticket',short_seconds=60,long_seconds=120,threshold=1,severity='ticket')])
        self.f.now+=4000;self.sample(good=0,ts=self.f.now-180)
        result=self.point()
        self.assertTrue(result['rules'][0]['matched'])
        self.assertEqual(result['decision'],'hold');self.assertIsNone(result['severity'])

    def test_replay_diff_unknown_draft_is_not_a_proven_change_and_segment_refs(self):
        self.publish();self.f.now+=4000;self.sample(good=98)
        start=int(self.f.now)
        self.f.now+=60;self.publish(event='next',expected=1,threshold=10)
        self.f.now+=60
        replay=self.get('burn_policy_replay',**{'from':start,'to':int(self.f.now),'step_seconds':60})
        self.assertEqual([p['baseline']['policy_ref']['revision'] for p in replay['points']],[1,2])
        self.assertEqual([p['baseline']['decision'] for p in replay['points']],['breach','clear'])
        self.assertEqual([p['baseline']['transition'] for p in replay['points']],['would_open','would_resolve'])
        self.assertEqual([s['policy_ref']['revision'] for s in replay['segments']],[1,2])
        result=self.post('burn_policy_diff',**{'from':start,'to':int(self.f.now),'step_seconds':60,
            'draft':self.draft(basis={'kind':'single_sli','sli':'latency'})})
        self.assertIsNone(result['points'][0]['changed'])
        self.assertEqual([d['baseline_ref']['revision'] for d in result['differences']],[1,2])

    def test_two_windows_need_both_threshold_hits_with_positive_traffic(self):
        self.publish();self.f.now+=4000
        self.sample('old-healthy',good=10000,ts=self.f.now-600,total=10000)
        self.sample('recent-bad',good=0,total=100)
        result=self.point()
        self.assertEqual(result['quality'],'fresh');self.assertEqual(result['decision'],'clear')
        self.assertGreater(result['rules'][0]['windows']['short']['burn_rate'],1)
        self.assertLess(result['rules'][0]['windows']['long']['burn_rate'],1)


if __name__=='__main__':unittest.main()
