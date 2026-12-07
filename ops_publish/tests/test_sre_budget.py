"""Explicit SLO portfolio policy over versioned SLI facts."""
import unittest
from datetime import datetime, timezone

import test_sre_catalog as catalog
from service.sre_catalog import CatalogError
from service.sre_budget import Budgets


def at(year,month,day=1,hour=0):
    return datetime(year,month,day,hour,tzinfo=timezone.utc).timestamp()


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.f=catalog.CatalogTests('test_metadata_revision_owner_and_legacy_omissions')
        self.addCleanup(self.f.doCleanups)
        self.f.setUp();self.f.now=at(2026,11,2);self.f.register('checkout')
        self.budgets=Budgets(self.f.pilot)

    def definition(self,sli,denominator='valid requests',unit='request'):
        if sli=='availability':
            return self.f.post('sli_definition',service='checkout',sli=sli,kind=sli,name='Availability',
                numerator='successful requests',denominator=denominator,unit=unit,description='fixed request fixture',expected_version=0)
        if sli=='latency':
            return self.f.post('sli_definition',service='checkout',sli=sli,kind=sli,name='Latency',
                numerator='requests at or below threshold',denominator=denominator,unit=unit,threshold_ms=250,
                description='fixed latency fixture',expected_version=0)
        return self.f.post('sli_definition',service='checkout',sli=sli,kind='custom_count',name='Custom',
            numerator='successful jobs',denominator=denominator,unit=unit,description='fixed custom fixture',expected_version=0)

    def target(self,sli,target=99,version=1,event='target'):
        self.f.now+=1
        return self.f.post('sli_target',service='checkout',sli=sli,expected_version=version,request_id=event,
            target=target,min_events=10,window_days=30,reason='approved')

    def sample(self,sli,event,good,total,ts=None):
        definition=self.f.pilot.slis.definition_at('hq','checkout',sli,self.f.now if ts is None else ts)
        return self.f.post('sample',service='checkout',source='probe',event_id=event,sli=sli,
            ts=self.f.now if ts is None else ts,good=good,total=total,definition_ref=self.f.pilot.slis.ref(definition,'definition_version'))

    def policy(self,members,expected=0,event='policy',window=None):
        return self.f.post('slo_policy',service='checkout',expected_version=expected,request_id=event,
            reason='approved portfolio',window=window or {'mode':'rolling','days':30},members=members)

    def member(self,sli,weight):
        d=self.f.pilot.slis.definitions('hq','checkout')
        definition=next(row for row in d if row['sli']==sli)
        target=self.f.pilot.slis.targets('hq',self.f.pilot.get('hq','service','checkout'),sli)[-1]
        return dict(sli=sli,definition_ref=definition['definition_ref'],target_ref={'id':target['id'],'version':target['version']},weight=weight)

    def test_explicit_weights_combine_burn_not_raw_counts(self):
        for sli in ('availability','latency'):
            self.definition(sli)
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        for sli in ('availability','latency'):
            self.target(sli,target=99)
        self.f.now+=2*86400
        for sli in ('availability','latency'):
            self.sample(sli,'sample-'+sli,good=90,total=100)
        members=[self.member('availability',1),self.member('latency',3)]
        policy=self.policy(members,window={'mode':'rolling','days':1})
        self.f.now+=2*86400
        for sli in ('availability','latency'):
            self.sample(sli,'fresh-'+sli,good=90,total=100)
        self.f.now+=1
        result=self.budgets.handle('GET','slo_policy_history','hq','tester',
            dict(service='checkout',window_mode='rolling',days=1,as_of=self.f.now),self.f.now)
        self.assertEqual(result['quality'],'fresh')
        self.assertAlmostEqual(result['burn_rate'],10)
        self.assertEqual(result['policy_revision'],policy['revision'])

    def test_combine_uses_explicit_normalized_weights_and_preserves_negative_budget(self):
        reports=[dict(sli='a',definitions_comparable=True,mixed_targets=False,summary=dict(quality='fresh',bad=2,budget_events=10)),
                 dict(sli='b',definitions_comparable=True,mixed_targets=False,summary=dict(quality='fresh',bad=12,budget_events=10))]
        result=self.budgets.combine(reports,[1,3])
        self.assertAlmostEqual(result['burn_rate'],.95)
        self.assertAlmostEqual(result['remaining_percent'],5)
        reports[1]['summary']['bad']=20
        result=self.budgets.combine(reports,[1,3])
        self.assertAlmostEqual(result['burn_rate'],1.55)
        self.assertAlmostEqual(result['remaining_percent'],-55)

    def test_weight_and_compatibility_boundaries_reject(self):
        reports=[dict(sli='a',definitions_comparable=True,summary={'quality':'fresh','bad':1,'budget_events':10}),
                 dict(sli='b',definitions_comparable=True,summary={'quality':'fresh','bad':1,'budget_events':10})]
        for weights in ([0,1],[-1,2],[float('inf'),1],[float('nan'),1],[1],[]):
            with self.assertRaises(ValueError):self.budgets.combine(reports,weights)
        self.assertFalse(self.budgets.compatible([{'unit':'request','denominator':'all'},
                                                  {'unit':'request','denominator':'eligible'}]))
        self.assertFalse(self.budgets.compatible([{'unit':'request','denominator':'all'},
                                                  {'unit':'job','denominator':'all'}]))
        self.assertTrue(self.budgets.compatible([{'unit':'request','denominator':'same'},
                                                 {'unit':'request','denominator':'same'}]))

    def test_unknown_member_does_not_renormalize_remaining_weights(self):
        reports=[dict(sli='a',definitions_comparable=True,summary=dict(quality='fresh',bad=1,budget_events=10)),
                 dict(sli='b',definitions_comparable=True,summary=dict(quality='stale',bad=0,budget_events=10))]
        result=self.budgets.combine(reports,[1,9])
        self.assertIsNone(result['burn_rate']);self.assertEqual(result['decision'],'hold')
        self.assertEqual([m['normalized_weight'] for m in result['members']],[.1,.9])

    def test_zero_denominator_is_unknown_not_zero_burn(self):
        reports=[dict(sli='a',definitions_comparable=True,summary=dict(quality='zero_traffic',bad=0,budget_events=0)),
                 dict(sli='b',definitions_comparable=True,summary=dict(quality='fresh',bad=0,budget_events=10))]
        result=self.budgets.combine(reports,[1,1])
        self.assertIsNone(result['remaining_percent']);self.assertIn('zero_traffic',result['unknown_reasons'][0])

    def test_policy_rejects_incompatible_sli_denominator_and_window_errors(self):
        self.definition('availability',denominator='all eligible requests')
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        self.f.now+=1
        self.target('availability',target=99)
        self.definition('latency',denominator='all eligible requests')
        self.target('latency',target=99)
        members=[self.member('availability',.5),self.member('latency',.5)]
        row=self.policy(members)
        self.assertEqual(row['revision'],1)
        self.definition('custom.jobs',denominator='eligible jobs',unit='job')
        self.target('custom.jobs',target=99,version=0,event='custom-target')
        incompatible=[self.member('availability',.5),self.member('custom.jobs',.5)]
        with self.assertRaises(ValueError):
            self.policy(incompatible,expected=1,event='different-denom',window={'mode':'rolling','days':30})
        for window in ({'mode':'calendar_month'}, {'mode':'rolling','days':0}, {'mode':'rolling','days':30.5}):
            with self.assertRaises(ValueError):self.policy(members,expected=1,event=str(window),window=window)

    def test_calendar_month_timezone_and_dst_windows_are_real_boundaries(self):
        cases=[('UTC','2026-03',at(2026,3,1),at(2026,4,1)),
               ('Asia/Shanghai','2026-12',at(2026,11,30,16),at(2026,12,31,16)),
               ('America/New_York','2026-03',at(2026,3,1,5),at(2026,4,1,4)),
               ('America/New_York','2026-11',at(2026,11,1,4),at(2026,12,1,5))]
        for zone,month,start,end in cases:
            self.f.now=end
            window=self.f.pilot.slis.window(dict(window_mode='calendar_month',month=month,timezone=zone),end)
            self.assertEqual(window['from'],start);self.assertEqual(window['to'],end)
        with self.assertRaises(ValueError):
            self.f.pilot.slis.window(dict(window_mode='calendar_month',month='2026-12',timezone='UTC'),at(2026,11,1))

    def test_saved_calendar_policy_owns_history_window_and_mismatch_is_rejected(self):
        for sli in ('availability','latency'):self.definition(sli)
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        self.f.now+=1
        for sli in ('availability','latency'):self.target(sli,target=99)
        policy=self.policy([self.member('availability',1),self.member('latency',1)],
            window={'mode':'calendar_month','timezone':'America/New_York'})
        expected_from=at(2026,11,1,4)
        sample_ts=at(2026,11,15,12)
        self.f.now=sample_ts
        for sli in ('availability','latency'):self.sample(sli,'month-'+sli,99,100,ts=sample_ts)
        self.f.now=at(2026,11,16,12)
        report=self.budgets.handle('GET','slo_policy_history','hq','tester',
            {'service':'checkout','as_of':self.f.now},self.f.now)
        self.assertEqual(report['window']['from'],expected_from)
        self.assertEqual(report['window']['window_mode'],'calendar_month')
        self.assertEqual(report['window']['timezone'],'America/New_York')
        with self.assertRaises(CatalogError):
            self.budgets.handle('GET','slo_policy_history','hq','tester',
                {'service':'checkout','as_of':self.f.now,'window_mode':'rolling','days':30},self.f.now)

    def test_source_samples_without_historical_health_are_unknown(self):
        for sli in ('availability','latency'):self.definition(sli)
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        self.f.now+=1
        for sli in ('availability','latency'):self.target(sli,target=99)
        policy=self.policy([self.member('availability',1),self.member('latency',1)])
        self.f.now+=2
        for sli in ('availability','latency'):
            self.sample(sli,'manual-'+sli,99,100,ts=self.f.now)
            # Attach a source reference but deliberately provide no attempt health evidence.
            entity=self.f.pilot.get('hq','sample','checkout/probe/manual-'+sli)
            self.f.pilot.put('hq','sample','checkout/probe/manual-'+sli,
                {'source_ref':'prom','source_version':1,'collected_at':self.f.now},'tester')
        self.f.now+=1
        result=self.budgets.handle('GET','slo_policy_history','hq','tester',
            {'service':'checkout','window_mode':'rolling','days':30,'as_of':self.f.now},self.f.now)
        self.assertEqual(result['quality'],'unknown')
        self.assertTrue(any('historical_source_health_unknown' in reason for reason in result['unknown_reasons']))

    def test_policy_versions_history_and_unknown_pre_policy_segment(self):
        for sli in ('availability','latency'):self.definition(sli)
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        for sli in ('availability','latency'):self.target(sli,target=99)
        members=[self.member('availability',1),self.member('latency',1)]
        first=self.policy(members,event='policy-v1')
        self.f.now+=60
        self.policy(members,expected=1,event='policy-v2')
        self.f.now+=2
        for sli in ('availability','latency'):self.sample(sli,'after-policy-'+sli,good=99,total=100)
        self.f.now+=1
        report=self.budgets.handle('GET','slo_policy_history','hq','tester',
            dict(service='checkout',window_mode='rolling',days=30,as_of=self.f.now),self.f.now)
        self.assertTrue(report['mixed_versions'])
        self.assertEqual(len(report['segments']),3)  # no policy, revision 1, revision 2
        self.assertEqual(report['segments'][0]['quality'],'unknown')
        self.assertEqual(report['quality'],'unknown')

    def test_history_uses_policy_for_each_policy_segment(self):
        for sli in ('availability','latency'):self.definition(sli)
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        self.f.now+=1
        for sli in ('availability','latency'):self.target(sli,target=99)
        members=[self.member('availability',1),self.member('latency',1)]
        first=self.policy(members,event='v1')
        self.f.now+=1
        newer=[dict(m,weight=3 if m['sli']=='availability' else 1) for m in members]
        self.policy(newer,expected=1,event='v2')
        self.f.now+=2
        for sli in ('availability','latency'):self.sample(sli,'event-'+sli,good=99,total=100)
        self.f.now+=1
        result=self.budgets.report('hq',self.f.pilot.get('hq','service','checkout'),
            self.f.pilot.slis.window({'window_mode':'rolling','days':1,'as_of':self.f.now},self.f.now),self.f.now)
        self.assertEqual([s.get('policy_revision') for s in result['segments']], [None,first['revision'],2])
        self.assertEqual(result['quality'],'unknown')
        self.assertIsNone(result['burn_rate'])

    def test_preview_is_pure_and_uses_exact_member_version_refs(self):
        for sli in ('availability','latency'):self.definition(sli)
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        for sli in ('availability','latency'):self.target(sli,target=99)
        for sli in ('availability','latency'):self.sample(sli,'preview-'+sli,good=99,total=100)
        self.f.now+=1
        policy={'policy':{'window':{'mode':'rolling','days':1},
                          'members':[self.member('availability',1),self.member('latency',1)]}}
        before=self.f.repo._q('SELECT id,updated FROM ext_entities ORDER BY id')
        preview=self.f.pilot.handle('POST','slo_policy_preview','hq','tester',
            dict(service='checkout',**policy))
        after=self.f.repo._q('SELECT id,updated FROM ext_entities ORDER BY id')
        self.assertTrue(preview['counterfactual'])
        self.assertEqual(preview['configuration_basis'],'draft_policy_preview')
        self.assertEqual(before,after)
        bad={'policy':dict(policy['policy'],members=[dict(policy['policy']['members'][0],definition_ref={'id':'foreign','version':99}),policy['policy']['members'][1]])}
        with self.assertRaises(Exception):
            self.f.pilot.handle('POST','slo_policy_preview','hq','tester',dict(service='checkout',**bad))

    def test_non_finite_weight_sum_and_duplicate_members_reject(self):
        reports=[dict(sli='a',definitions_comparable=True,summary={'quality':'fresh','bad':1,'budget_events':10}),
                 dict(sli='b',definitions_comparable=True,summary={'quality':'fresh','bad':1,'budget_events':10})]
        with self.assertRaises(ValueError):self.budgets.combine(reports,[1e308,1e308])
        reports[1]['sli']='a'
        with self.assertRaises(ValueError):self.budgets.combine(reports,[1,1])

    def prepare_policy(self,window=None):
        for sli in ('availability','latency'):self.definition(sli)
        self.f.pilot.slis.baseline('hq',self.f.pilot.get('hq','service','checkout'),'tester')
        for sli in ('availability','latency'):self.target(sli,target=99)
        return self.policy([self.member('availability',1),self.member('latency',1)],window=window)

    def history(self,**payload):
        return self.budgets.handle('GET','slo_policy_history','hq','tester',
                                  dict(service='checkout',**payload),self.f.now)

    def attempt(self,ts,status='healthy',version=1):
        self.f.pilot.put('hq','observation_attempt',str(ts),dict(code='checkout',source='prom',
            ts=ts,created=ts,source_version=version,health={'status':status}),'tester')

    def sourced_samples(self,collected_at):
        for sli in ('availability','latency'):
            self.sample(sli,'sourced-'+sli,99,100)
            self.f.pilot.put('hq','sample','checkout/probe/sourced-'+sli,
                {'source_ref':'prom','source_version':1,'collected_at':collected_at},'tester')

    def test_calendar_policy_selects_month_and_counts_actual_boundary_samples(self):
        cases=[('Asia/Shanghai',at(2026,11,30,16),at(2026,12,31,16),'2026-12'),
               ('America/New_York',at(2027,3,1,5),at(2027,4,1,4),'2027-03'),
               ('America/New_York',at(2027,11,1,4),at(2027,12,1,5),'2027-11')]
        self.prepare_policy(window={'mode':'calendar_month','timezone':cases[0][0]})
        for index,(zone,start,end,month) in enumerate(cases):
            with self.subTest(zone=zone,month=month):
                if index:
                    self.f.now=start-86400
                    self.policy([self.member('availability',1),self.member('latency',1)],
                        expected=index,event='calendar-'+str(index),window={'mode':'calendar_month','timezone':zone})
                self.f.now=end+60
                for sli in ('availability','latency'):
                    for tag,ts,good in [('before',start-1,0),('start',start,99),('last',end-1,99),('end',end,0)]:
                        self.sample(sli,str(index)+'-'+tag+'-'+sli,good,100,ts=ts)
                result=self.history(month=month)
                self.assertEqual((result['window']['from'],result['window']['to']),(start,end))
                self.assertEqual(result['quality'],'fresh')
                self.assertAlmostEqual(result['burn_rate'],1)
                for member in result['segments'][0]['members']:
                    self.assertEqual(member['summary']['total'],200)

    def test_later_healthy_attempt_cannot_supply_missing_collection_health(self):
        self.prepare_policy(window={'mode':'rolling','days':1})
        self.f.now+=2*86400
        self.sourced_samples(self.f.now)
        self.attempt(self.f.now+1)
        self.f.now+=2
        result=self.history()
        self.assertEqual(result['quality'],'unknown')
        self.assertIn('availability:historical_source_health_unknown',result['unknown_reasons'])

    def test_collection_health_can_be_after_event_window_but_not_after_as_of(self):
        self.prepare_policy(window={'mode':'calendar_month','timezone':'UTC'})
        self.f.now=at(2026,12)-1
        collected_at=at(2026,12)+30
        self.sourced_samples(collected_at)
        self.attempt(collected_at)
        self.f.now=at(2026,12)+60
        result=self.history(month='2026-11')
        self.assertEqual(result['quality'],'unknown')  # includes pre-policy interval
        self.assertNotIn('availability:historical_source_health_unknown',result['unknown_reasons'])
        result=self.history(month='2026-11',as_of=at(2026,12))
        self.assertIn('availability:historical_source_health_unknown',result['unknown_reasons'])

    def test_degraded_health_holds_without_rewriting_historical_result(self):
        self.prepare_policy(window={'mode':'rolling','days':1})
        self.f.now+=2*86400
        self.sourced_samples(self.f.now)
        self.attempt(self.f.now)
        healthy_as_of=self.f.now+1
        self.attempt(self.f.now+2,status='degraded')
        self.f.now+=3
        result=self.history()
        self.assertEqual(result['quality'],'unknown')
        self.assertIn('availability:source_degraded',result['unknown_reasons'])
        self.assertIsNone(result['burn_rate'])
        self.assertEqual(self.history(as_of=healthy_as_of)['quality'],'fresh')
        preview=self.budgets.handle('POST','slo_policy_preview','hq','tester',dict(service='checkout',
            policy={'window':{'mode':'rolling','days':1},
                    'members':[self.member('availability',1),self.member('latency',1)]}),self.f.now)
        self.assertEqual(preview['decision'],'hold')
        self.assertIsNone(preview['burn_rate'])
        self.assertIsNone(preview['remaining_percent'])

    def test_real_collection_health_failure_and_disabled_source_hold(self):
        import test_sre_sources as sources
        source=sources.SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(source.doCleanups);source.setUp()
        source.configure(queries={'availability':'availability_counts','latency':'latency_counts'})
        pilot=source.pilot
        for sli in ('availability','latency'):
            payload=dict(sli=sli,kind=sli,name=sli,numerator='qualified requests',
                         denominator='valid requests',unit='request',description='local HTTP fixture',expected_version=0)
            if sli=='latency':payload['threshold_ms']=250
            source.post('sli_definition',**payload)
        pilot.slis.baseline('hq',pilot.get('hq','service','checkout'),'tester')
        for sli in ('availability','latency'):
            source.now+=1
            source.post('sli_target',sli=sli,target=99,min_events=10,window_days=30,
                        expected_version=1,request_id=sli,reason='approved fixture')
        members=[]
        for definition in pilot.slis.definitions('hq','checkout'):
            target=pilot.slis.targets('hq',pilot.get('hq','service','checkout'),definition['sli'])[-1]
            members.append(dict(sli=definition['sli'],definition_ref=definition['definition_ref'],
                                target_ref=pilot.slis.ref(target),weight=1))
        source.post('slo_policy',expected_version=0,request_id='policy',reason='fixture',
                    window={'mode':'rolling','days':1},members=members)
        source.now+=2*86400
        self.assertEqual(source.collect()['health']['status'],'healthy')
        source.now+=1
        history=lambda **payload:pilot.handle('GET','slo_policy_history','hq','tester',
                                              dict(service='checkout',**payload))
        healthy_as_of=source.now
        self.assertEqual(history()['quality'],'fresh')
        source.now+=60;source.mode='unauthorized'
        self.assertEqual(source.collect()['health']['status'],'degraded')
        self.assertIn('availability:source_degraded',history()['unknown_reasons'])
        self.assertEqual(history(as_of=healthy_as_of)['quality'],'fresh')
        source.configure(enabled=False,queries={'availability':'availability_counts','latency':'latency_counts'})
        self.assertEqual(history()['decision'],'hold')


if __name__=='__main__':unittest.main()
