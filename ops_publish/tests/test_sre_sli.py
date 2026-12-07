"""Versioned event-count facts against fixed clocks and private SQLite."""
import copy
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

import test_sre_catalog as catalog


def utc(year,month,day=1,hour=0):
    return datetime(year,month,day,hour,tzinfo=timezone.utc).timestamp()


class SLITests(unittest.TestCase):
    def setUp(self):
        self.f=catalog.CatalogTests('test_metadata_revision_owner_and_legacy_omissions')
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.now=utc(2026,11,2)
        self.f.register('checkout')

    def post(self,action,**payload):
        return self.f.post(action,service='checkout',**payload)

    def get(self,action,**payload):
        return self.f.pilot.handle('GET',action,'hq','tester',dict(service='checkout',**payload))

    def define(self,sli='custom.jobs',**updates):
        values=dict(sli=sli,kind='custom_count',name='Successful jobs',numerator='successful jobs',
                    denominator='eligible jobs',unit='job',description='fixed event counts',expected_version=0)
        values.update(updates)
        return self.post('sli_definition',**values)

    def target(self,sli='availability',version=1,event='target',**updates):
        values=dict(sli=sli,expected_version=version,request_id=event,target=95,min_events=10,
                    window_days=30,reason='approved target')
        values.update(updates)
        return self.post('sli_target',**values)

    def sample(self,event,ts=None,**updates):
        values=dict(source='probe',event_id=event,sli='availability',ts=self.f.now if ts is None else ts,
                    good=100,total=100)
        values.update(updates)
        return self.post('sample',**values)

    def history(self,sli='availability',**updates):
        values=dict(sli=sli,window_mode='rolling',days=30,as_of=self.f.now)
        values.update(updates)
        return self.get('sli_history',**values)

    def test_target_switch_keeps_old_facts_and_late_event_version(self):
        start=self.f.now
        original=self.sample('before',good=98)
        before=copy.deepcopy(original)
        self.f.now+=60
        new=self.target()
        boundary=self.sample('boundary')
        late=self.sample('late',ts=start+30)
        self.assertEqual(late['target_ref']['version'],1)
        self.assertEqual(boundary['target_ref']['version'],new['version'])
        self.assertEqual(self.f.pilot.get('hq','sample','checkout/probe/before'),before)
        self.f.now+=1
        report=self.history()
        parts=[p for p in report['segments'] if p['total']]
        self.assertEqual([p['target'] for p in parts],[99.9,95])
        self.assertEqual([p['total'] for p in parts],[200,100])
        self.assertTrue(report['mixed_targets'])
        self.assertIsNone(report['summary']['target'])

    def test_request_id_conflict_expected_version_and_same_time(self):
        self.f.now+=1
        row=self.target()
        self.assertEqual(self.target()['id'],row['id'])
        for values in ({'target':96},{'event':'other'},{'event':'later','version':row['version']}):
            with self.assertRaises(ValueError):self.target(**values)
        self.f.now+=1
        self.assertEqual(self.target(version=row['version'],event='next')['version'],row['version']+1)

    def test_definitions_units_are_immutable_and_metadata_has_versions(self):
        row=self.define()
        self.assertEqual(row['definition_version'],1)
        self.f.now+=1
        with self.assertRaises(ValueError):self.define(expected_version=1,unit='request')
        metadata=self.define(expected_version=1,name='Job successes')
        self.assertEqual(metadata['definition_version'],2)
        revisions=self.get('sli_definitions',sli='custom.jobs')['revisions']
        self.assertEqual([r['name'] for r in revisions],['Successful jobs','Job successes'])
        with self.assertRaises(ValueError):self.define(expected_version=1)
        with self.assertRaises(ValueError):self.define(sli='anything')
        with self.assertRaises(ValueError):self.define(sli='latency',kind='latency',unit='request')

    def test_explicit_zero_is_not_missing_or_success_and_legacy_zero_still_rejected(self):
        definition=self.define()
        self.target(sli='custom.jobs',version=0)
        with self.assertRaises(ValueError):self.sample('legacy-zero',good=0,total=0)
        self.sample('zero',sli='custom.jobs',good=0,total=0,definition_ref=definition['definition_ref'])
        self.f.now+=1
        report=self.history(sli='custom.jobs')
        self.assertEqual(report['summary']['quality'],'zero_traffic')
        self.assertIsNone(report['summary']['actual'])
        self.assertIsNone(report['summary']['remaining'])
        self.assertEqual(self.history(sli='latency')['summary']['quality'],'missing')

    def test_negative_budget_insufficient_and_stale(self):
        self.sample('bad',good=0,total=100)
        self.f.now+=1
        report=self.history()['summary']
        self.assertLess(report['remaining'],0)
        self.f.now+=901
        self.assertEqual(self.history()['summary']['quality'],'stale')
        self.sample('small',sli='latency',good=1,total=1)
        self.f.now+=1
        self.assertEqual(self.history(sli='latency')['summary']['quality'],'insufficient')

    def test_calendar_timezone_month_boundaries_and_dst(self):
        self.f.now=utc(2027,1)
        shanghai=self.history(window_mode='calendar_month',month='2026-12',timezone='Asia/Shanghai')
        self.assertEqual(shanghai['from'],utc(2026,11,30,16))
        self.assertEqual(shanghai['to'],utc(2026,12,31,16))
        spring=self.history(window_mode='calendar_month',month='2026-03',timezone='America/New_York')
        fall=self.history(window_mode='calendar_month',month='2026-11',timezone='America/New_York')
        self.assertEqual(spring['to']-spring['from'],31*86400-3600)
        self.assertEqual(fall['to']-fall['from'],30*86400+3600)
        for values in ({'month':'2027-02','timezone':'UTC'},{'timezone':'Unknown/Zone'}):
            with self.assertRaises(ValueError):self.history(window_mode='calendar_month',**values)
        with self.assertRaises(ValueError):
            self.history(window_mode='calendar_month',month='٢٠٢٦-٠٣',timezone='UTC')
        with self.assertRaises(ValueError):
            self.history(window_mode='calendar_month',month='2026-12')
        for values in ({'days':0},{'days':True},{'as_of':True}):
            with self.assertRaises(ValueError):self.history(**values)

    def test_rolling_half_open_and_unknown_history_never_uses_new_target(self):
        start=self.f.now-86400
        self.sample('start',ts=start)
        self.sample('end',ts=self.f.now)
        report=self.history(days=1)
        self.assertEqual(report['summary']['total'],100)
        self.assertEqual(report['summary']['quality'],'target_unknown')
        self.assertIsNone(report['summary']['budget_events'])
        self.assertIsNone(report['segments'][0]['target'])

    def test_preview_and_get_are_read_only_even_when_history_unknown(self):
        self.sample('old',ts=self.f.now-60)
        before=self.f.repo._q('SELECT id,data FROM ext_entities ORDER BY id')
        self.get('sli_definitions')
        self.get('sli_versions',sli='availability')
        result=self.post('sli_preview',sli='availability',window_mode='rolling',days=1,
                         as_of=self.f.now,target=90,min_events=1)
        self.assertTrue(result['counterfactual'])
        self.assertEqual(result['summary']['target'],90)
        self.assertEqual(self.f.repo._q('SELECT id,data FROM ext_entities ORDER BY id'),before)
        self.assertFalse(self.f.pilot.incidents('hq','checkout'))

    def test_legacy_service_update_bridge_and_gate_invalidation(self):
        for sli in ('availability','latency'):self.sample(sli,sli=sli)
        gate=self.post('deployment_check',source='ci',event_id='gate',version='v1')
        self.f.now+=1
        self.target()
        with self.assertRaises(ValueError):
            self.post('deployment',source='ci',event_id='deploy',version='v1',failed=False,
                      ts=self.f.now,gate_id=gate['id'])
        self.f.now+=1
        self.f.register('checkout',availability=98)
        versions=self.get('sli_versions',sli='availability')['versions']
        self.assertEqual([r['target'] for r in versions],[99.9,95,98])

    def test_migration_without_history_does_not_invent_old_target(self):
        row=self.f.pilot.get('hq','service','checkout')
        # Simulate an existing pre-version service; preserve actual facts.
        self.f.pilot.put('hq','service','checkout',{'history':[],'sli_history_initialized':False},'fixture')
        self.f.repo._exec('DELETE FROM ext_entities WHERE kind=?',('pilot_sli_target',))
        self.sample('unknown',ts=self.f.now-30)
        self.f.now+=1
        self.target(version=0)
        result=self.history()
        self.assertEqual(result['summary']['quality'],'target_unknown')
        self.assertIsNone(result['summary']['remaining'])

    def test_legacy_unspecified_latency_and_explicit_threshold_are_not_combined(self):
        self.sample('old-latency',sli='latency')
        self.f.now+=1
        self.define(sli='latency',kind='latency',unit='request',threshold_ms=250,
                    numerator='latency qualified requests',denominator='valid requests')
        self.f.now+=1
        self.sample('new-latency',sli='latency')
        self.f.now+=1
        summary=self.history(sli='latency')['summary']
        self.assertEqual(summary['quality'],'definition_mismatch')
        self.assertIsNone(summary['actual'])
        self.assertIsNone(summary['budget_events'])
        status=self.get('status')['slos']['latency']
        self.assertEqual(status['quality'],'insufficient')
        self.assertIsNone(status['remaining'])

    def test_legacy_preview_reports_version_segments_without_last_target_recalculation(self):
        self.sample('old',good=98)
        self.f.now+=60
        self.target()
        self.sample('new')
        self.f.now+=1
        preview=self.post('preview',at=self.f.now)
        result=preview['slos']['availability']
        self.assertIsNone(result['target'])
        self.assertEqual([p['target'] for p in result['segments'] if p['total']],[99.9,95])

    def test_legacy_preview_does_not_overwrite_current_source_degradation(self):
        self.sample('good')
        self.f.now+=1
        self.post('observation_sources',source='prom',value_semantics='bucket_counts',
                  queries={'availability':'fixture'},enabled=False)
        result=self.post('preview',at=self.f.now)['slos']['availability']
        self.assertEqual(result['quality'],'insufficient')
        self.assertEqual(result['source_quality'],'degraded')

    def test_first_explicit_semantics_invalidates_preexisting_legacy_gate(self):
        for sli in ('availability','latency'):self.sample(sli,sli=sli)
        gate=self.post('deployment_check',source='ci',event_id='old',version='v1')
        self.assertTrue(gate['allowed'])
        self.f.now+=1
        self.define(sli='latency',kind='latency',unit='request',threshold_ms=250,
                    numerator='qualified',denominator='valid')
        with self.assertRaises(ValueError):
            self.post('deployment',source='ci',event_id='after-definition',version='v1',
                      ts=self.f.now,failed=False,gate_id=gate['id'])

    def test_publish_and_legacy_bridge_roll_back_all_rows_on_failure(self):
        self.f.now+=1
        before=self.f.repo._q('SELECT * FROM ext_entities ORDER BY id')
        original=self.f.pilot.put
        def failed_request(tenant,kind,*args,**kwargs):
            if kind=='sli_target_request':raise RuntimeError('injected request persistence failure')
            return original(tenant,kind,*args,**kwargs)
        with patch.object(self.f.pilot,'put',side_effect=failed_request),self.assertRaises(RuntimeError):
            self.target()
        self.assertEqual(self.f.repo._q('SELECT * FROM ext_entities ORDER BY id'),before)
        def failed_bridge(tenant,kind,*args,**kwargs):
            if kind=='sli_target':raise RuntimeError('injected target persistence failure')
            return original(tenant,kind,*args,**kwargs)
        with patch.object(self.f.pilot,'put',side_effect=failed_bridge),self.assertRaises(RuntimeError):
            self.f.register('checkout',availability=98)
        self.assertEqual(self.f.repo._q('SELECT * FROM ext_entities ORDER BY id'),before)

    def test_definition_count_and_invalid_target_or_count_units(self):
        for i in range(14):self.define(sli='custom.job'+str(i))
        with self.assertRaises(ValueError):self.define(sli='custom.too_many')
        for values in ({'target':100},{'target':True},{'target':float('nan')},
                       {'min_events':0},{'window_days':0},{'window_days':1.5}):
            with self.subTest(values=values),self.assertRaises(ValueError):self.target(**values)
        # A count SLI cannot declare its unit as a rate or a percentage.
        self.f.register('unit-service')
        for unit in ('percent','rate','ms'):
            with self.subTest(unit=unit),self.assertRaises(ValueError):
                self.f.post('sli_definition',service='unit-service',sli='custom.invalid_'+unit,kind='custom_count',
                    name='bad',numerator='good',denominator='total',unit=unit,description='bad unit',expected_version=0)

    def test_read_of_unmigrated_service_does_not_write_baseline(self):
        self.f.pilot.put('hq','service','checkout',{'sli_history_initialized':False},'fixture')
        self.f.repo._exec('DELETE FROM ext_entities WHERE kind=?',('pilot_sli_target',))
        before=self.f.repo._q('SELECT * FROM ext_entities ORDER BY id')
        self.get('sli_definitions')
        self.get('sli_versions',sli='availability')
        self.history()
        self.post('sli_preview',sli='availability',target=95,window_mode='rolling',days=1)
        self.assertEqual(self.f.repo._q('SELECT * FROM ext_entities ORDER BY id'),before)

    def test_unknown_history_never_borrows_current_sample_minimum(self):
        self.f.pilot.put('hq','service','checkout',{'history':[],'sli_history_initialized':False},'fixture')
        self.f.repo._exec('DELETE FROM ext_entities WHERE kind=?',('pilot_sli_target',))
        self.sample('old-five',good=5,total=5)
        self.f.now+=1
        self.f.register('checkout',min_events=1)
        report=self.history()
        self.assertEqual(report['summary']['total'],5)
        self.assertEqual(report['summary']['quality'],'target_unknown')
        self.assertIsNone(report['summary']['actual'])
        self.assertIsNone(next(p for p in report['segments'] if p['total'])['min_events'])

    def test_local_calendar_selects_actual_samples_at_both_month_edges(self):
        self.f.now=utc(2027,1)
        for name,ts,good in (('before',utc(2026,11,30,16)-1,100),
                             ('start',utc(2026,11,30,16),90),
                             ('inside',utc(2026,12,31,16)-1,80),
                             ('end',utc(2026,12,31,16),70)):
            self.sample(name,ts=ts,good=good)
        local=self.history(window_mode='calendar_month',month='2026-12',timezone='Asia/Shanghai')
        utc_report=self.history(window_mode='calendar_month',month='2026-12',timezone='UTC')
        self.assertEqual((local['summary']['total'],local['summary']['good']),(200,170))
        self.assertEqual((utc_report['summary']['total'],utc_report['summary']['good']),(200,150))


if __name__=='__main__':unittest.main()
