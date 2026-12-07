"""Immutable alert facts, deterministic projections and explainable noise control."""
import json
import unittest
from unittest.mock import patch
import test_sre_burn as burn
from service.sre_catalog import CatalogError
from datetime import datetime,timezone
from concurrent.futures import ThreadPoolExecutor


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.b=burn.BurnTests();self.addCleanup(self.b.doCleanups);self.b.setUp()
        self.f=self.b.f;self.pilot=self.b.pilot;self.sent=self.b.sent

    def event(self,event='one',**changes):
        data=dict(source='external-probe',event_id=event,occurred_at=self.f.now,rule_key='availability',
            basis_identity={'kind':'single_sli','sli':'availability'},status='firing',quality='fresh',
            severity='page',payload={})
        data.update(changes);return self.b.post('alert_event',**data)

    def get(self,endpoint,**payload):return self.b.get(endpoint,**payload)

    def test_external_input_is_bounded_redacted_and_never_notifies(self):
        result=self.event(payload={'nested':[{'TOKEN':'hide-me','keep':1}], 'password':'private'})
        encoded=json.dumps(result)
        self.assertNotIn('hide-me',encoded);self.assertNotIn('private',encoded)
        self.assertEqual(result['payload']['nested'][0]['keep'],1)
        self.assertEqual(len(result['redacted_fields']),2)
        self.assertNotIn('hide-me',json.dumps(self.b.snapshot()))
        self.assertTrue(self.event(payload={'nested':[{'TOKEN':'other','keep':1}], 'password':'changed'})['replayed'])
        self.assertFalse(self.sent);self.assertFalse(self.pilot.incidents('hq','checkout'))
        for changes in ({'tenant':'other'},{'received_at':0},{'fingerprint':'fake'},
                        {'source':'internal.burn'},{'quality':'healthy'},{'severity':'critical'},
                        {'status':'resolved'}, {'payload':{'data':'x'*16384}}):
            with self.subTest(changes=list(changes)):
                with self.assertRaises(ValueError):self.event('invalid',**changes)

    def test_distinct_events_preserved_duplicate_and_conflict_safe(self):
        first=self.event();self.assertTrue(self.event()['replayed'])
        with self.assertRaises(CatalogError):self.event(payload={'different':True})
        other=self.event('two')
        self.assertEqual(first['fingerprint'],other['fingerprint'])
        self.assertEqual(len(self.get('alert_events')['events']),2)
        group=self.get('alert_groups')['groups'][0]
        self.assertEqual(group['event_count'],2);self.assertEqual(group['episode'],1)

    def test_out_of_order_unknown_conflicting_time_and_retrigger(self):
        t=self.f.now;self.event()
        self.f.now+=10
        self.event('resolve',status='resolved',severity=None)
        self.event('late',occurred_at=t-1)
        self.assertEqual(self.get('alert_groups')['groups'][0]['observed_state'],'resolved')
        self.f.now+=1;self.event('again')
        self.f.now+=1;self.event('unknown',status='unknown',quality='unknown',severity=None)
        group=self.get('alert_groups')['groups'][0]
        self.assertEqual(group['episode'],2);self.assertTrue(group['active']);self.assertEqual(group['quality'],'unknown')
        self.f.now+=1;self.event('clear',status='resolved',severity=None)
        self.event('same-time-fire')
        group=self.get('alert_groups')['groups'][0]
        self.assertEqual(group['quality'],'unknown');self.assertTrue(group['active'])
        self.f.now+=1;self.event('final-clear',status='resolved',severity=None)
        self.f.now+=1;self.event('third')
        self.assertEqual(self.get('alert_groups')['groups'][0]['episode'],3)

    def test_event_transaction_rollback_and_preview_no_writes(self):
        original=self.pilot.put
        def fail(tenant,kind,*args,**kwargs):
            if kind=='alert_group':raise RuntimeError('injected')
            return original(tenant,kind,*args,**kwargs)
        before=self.b.snapshot()
        with patch.object(self.pilot,'put',side_effect=fail):
            with self.assertRaises(RuntimeError):self.event()
        self.assertEqual(before,self.b.snapshot())
        event=self.event();before=self.b.snapshot()
        result=self.b.post('alert_noise_preview',fingerprint=event['fingerprint'])
        self.assertTrue(result['counterfactual']);self.assertEqual(before,self.b.snapshot())

    def native(self,event='native',service='checkout',status='firing',at=None):
        data=dict(source='internal.fixture',event_id=event,occurred_at=self.f.now if at is None else at,
            rule_key='page',basis_identity={'kind':'single_sli','sli':'availability'},status=status,
            quality='unknown' if status=='unknown' else 'fresh',severity='page' if status=='firing' else None,
            payload={},redacted_fields=[],producer_namespace='internal.fixture',producer_kind='native')
        with self.pilot.lock,self.f.repo.transaction():
            return self.pilot.alerts.ingest('hq',self.pilot.get('hq','service',service),data,self.f.now,'tester')

    def decision(self,event,service='checkout'):
        return self.b.post('alert_noise_preview',fingerprint=event['fingerprint'])['decision'] if service=='checkout' else (
            self.pilot.handle('POST','alert_noise_preview','hq','tester',dict(service=service,fingerprint=event['fingerprint']))['decision'])

    def maintenance(self,name='window',start=None,end=None,**updates):
        def iso(value):return datetime.fromtimestamp(value,timezone.utc).isoformat()
        data=dict(maintenance=name,expected_revision=0,request_id=name,reason='planned',timezone='UTC',
            start_local=iso(self.f.now if start is None else start),end_local=iso(self.f.now+60 if end is None else end))
        data.update(updates);return self.b.post('maintenance_window',**data)

    def test_maintenance_half_open_overlap_cancel_and_provenance(self):
        event=self.native();self.assertTrue(self.decision(event)['notify_allowed'])
        row=self.maintenance();self.assertTrue(self.maintenance()['replayed'])
        self.maintenance('overlap',end=self.f.now+120)
        self.assertEqual(len(self.decision(event)['maintenance_refs']),2)
        self.f.now+=1
        self.b.post('maintenance_cancel',maintenance='window',expected_revision=1,request_id='cancel',reason='done')
        self.assertFalse(self.decision(event)['notify_allowed'])
        self.f.now+=119
        self.assertTrue(self.decision(event)['notify_allowed'])
        self.assertEqual(len(self.get('maintenance_windows')['windows']),3)

    def test_dst_invalid_wall_time_rejected_and_explicit_folds_preserved(self):
        self.f.now=datetime(2027,3,1,tzinfo=timezone.utc).timestamp()
        with self.assertRaises(ValueError):self.maintenance(timezone='America/New_York',
            start_local='2027-03-14T02:30:00-05:00',end_local='2027-03-14T04:00:00-04:00')
        self.f.now=datetime(2027,10,31,tzinfo=timezone.utc).timestamp()
        row=self.maintenance(timezone='America/New_York',start_local='2027-11-07T01:30:00-04:00',
                             end_local='2027-11-07T01:30:00-05:00')
        self.assertEqual(row['end']-row['start'],3600)
        with self.assertRaises(ValueError):self.maintenance('naive',start_local='2027-11-07T01:30:00')

    def test_dependency_fresh_evidence_only_unknown_and_cycles_do_not_suppress(self):
        self.f.register('database');self.f.update('checkout',dependencies=['database'])
        down=self.native()
        decision=self.decision(down);self.assertTrue(decision['notify_allowed'])
        self.assertEqual(decision['association_quality'],'unknown')
        up=self.native(service='database')
        self.assertFalse(self.decision(down)['notify_allowed'])
        self.assertEqual(self.decision(down)['dependencies'][0]['upstream_fingerprint'],up['fingerprint'])
        self.f.now+=1;self.native('unknown',service='database',status='unknown')
        self.assertTrue(self.decision(down)['notify_allowed'])
        self.f.now+=1;self.native('again',service='database')
        self.pilot.put('hq','service','database',{'dependencies':['checkout']},'tester')
        self.assertTrue(self.decision(down)['notify_allowed'])
        self.assertIn('dependency_cycle',self.decision(down)['warnings'])

    def test_read_pagination_is_stable_and_fingerprint_survives_restart(self):
        first=self.event();self.event('two');self.event('three')
        page=self.get('alert_events',limit=1);seen=[page['events'][0]['id']]
        while page['next_cursor']:
            page=self.get('alert_events',limit=1,cursor=page['next_cursor']);seen.extend(r['id'] for r in page['events'])
        self.assertEqual(len(set(seen)),3)
        self.f.repo.conn.close();self.f.open();self.pilot=self.f.pilot;self.b.pilot=self.pilot
        self.assertEqual(self.event('four')['fingerprint'],first['fingerprint'])

    def test_native_maintenance_keeps_facts_and_end_notifies_same_incident(self):
        self.b.publish();self.f.now+=4000;self.b.sample(good=0)
        self.maintenance()
        self.b.post('burn_evaluate',source='manual',event_id='muted')
        self.assertFalse(self.sent)
        incident=self.pilot.incidents('hq','checkout')[0]
        self.assertEqual(incident['state'],'open')
        events=self.get('alert_events')['events'];self.assertTrue(events)
        self.assertTrue(any('maintenance_window' in d['reasons'] for d in self.get('alert_decisions')['decisions']))
        self.f.now+=60;self.b.post('burn_evaluate',source='manual',event_id='unmuted')
        self.assertEqual(len(self.sent),1)
        self.assertEqual(len(self.pilot.incidents('hq','checkout')),1)
        self.f.now+=3601;self.b.sample('clear',good=100);self.b.post('evaluate')
        self.assertEqual(self.pilot.get('hq','incident',incident['ref'])['state'],'resolved')
        self.assertEqual(len(self.sent),1)
        self.assertTrue(any(e['status']=='resolved' for e in self.get('alert_events')['events']))

    def test_tick_finishes_all_facts_before_dependency_notifications(self):
        self.f.register('z-upstream');self.f.update('checkout',dependencies=['z-upstream'])
        self.b.publish();self.f.now+=4000;self.b.sample(good=0)
        self.f.post('sample',service='z-upstream',source='probe',event_id='root',sli='availability',
                    ts=self.f.now-1,good=0,total=100)
        original=self.pilot.rows
        def downstream_first(tenant,kind,*args,**kwargs):
            result=original(tenant,kind,*args,**kwargs)
            return sorted(result,key=lambda r:r['code']) if kind=='service' else result
        with patch.object(self.pilot,'rows',side_effect=downstream_first):self.pilot.tick('hq')
        self.assertEqual([p['service'] for p in self.sent],['z-upstream'])
        self.assertTrue(any('dependency_firing' in d['reasons'] for d in self.get('alert_decisions')['decisions']))

    def test_native_unknown_and_removed_rules_do_not_fake_recovery(self):
        self.b.publish();self.f.now+=4000;self.b.sample(good=0);self.b.post('evaluate')
        events=self.get('alert_events')['events'];self.assertTrue(events)
        self.f.now+=901;self.b.post('evaluate')
        self.assertTrue(any(e['status']=='unknown' for e in self.get('alert_events')['events']))
        group=self.get('alert_groups')['groups'][0]
        self.assertTrue(group['active']);self.assertEqual(group['quality'],'unknown')
        self.f.now+=1;self.b.publish(event='rule-changed',expected=1,rules=[dict(id='new-rule',
            short_seconds=300,long_seconds=3600,severity='page',threshold=1)])
        result=self.b.post('alert_noise_preview',fingerprint=group['fingerprint'])
        self.assertIn('rule_not_current',result['decision']['reasons'])

    def test_native_fact_failure_rolls_back_incident_and_evaluation(self):
        self.b.publish();self.f.now+=4000;self.b.sample(good=0)
        original=self.pilot.put;before=self.b.snapshot()
        def fail(tenant,kind,*args,**kwargs):
            if kind=='alert_event':raise RuntimeError('native event failed')
            return original(tenant,kind,*args,**kwargs)
        with patch.object(self.pilot,'put',side_effect=fail):
            with self.assertRaises(RuntimeError):self.b.post('burn_evaluate',source='manual',event_id='fail')
        self.assertEqual(before,self.b.snapshot());self.assertFalse(self.sent)

    def test_first_timestamp_conflict_keeps_possible_firing_cycle_locked(self):
        self.event();self.event('same-time-clear',status='resolved',severity=None)
        group=self.get('alert_groups')['groups'][0]
        self.assertEqual(group['quality'],'unknown');self.assertTrue(group['active'])
        self.assertEqual(group['episode'],1)
        self.f.now+=1;self.event('known-firing')
        self.assertEqual(self.get('alert_groups')['groups'][0]['episode'],1)

    def test_legacy_groups_retire_on_explicit_engine_switch(self):
        service=self.pilot.get('hq','service','checkout')
        result=self.pilot.status('hq',service,self.f.now)['slos']['availability']
        result=dict(result,quality='fresh')
        for window in result['windows'].values():window['burn']=100
        with self.f.repo.transaction():self.pilot.alerts.emit_legacy('hq',service,'availability',result,None,self.f.now,'tester')
        group=self.get('alert_groups')['groups'][0]
        self.assertTrue(self.b.post('alert_noise_preview',fingerprint=group['fingerprint'])['decision']['notify_allowed'])
        self.b.publish()
        self.assertIn('rule_not_current',self.b.post('alert_noise_preview',fingerprint=group['fingerprint'])['decision']['reasons'])

    def test_concurrent_event_and_maintenance_cas_are_atomic(self):
        with ThreadPoolExecutor(max_workers=2) as pool:events=list(pool.map(lambda _:self.event(),range(2)))
        self.assertEqual(events[0]['id'],events[1]['id'])
        self.assertEqual(len(self.get('alert_events')['events']),1)
        def save(index):
            try:return self.maintenance(request_id='race-'+str(index))['revision']
            except CatalogError:return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:revisions=list(pool.map(save,range(2)))
        self.assertCountEqual(revisions,[1,'conflict'])
        original=self.pilot.put;before=self.b.snapshot()
        def fail(tenant,kind,*args,**kwargs):
            if kind=='maintenance_request':raise RuntimeError('maintenance request failed')
            return original(tenant,kind,*args,**kwargs)
        with patch.object(self.pilot,'put',side_effect=fail):
            with self.assertRaises(RuntimeError):self.maintenance('rollback')
        self.assertEqual(before,self.b.snapshot())

    def test_silence_end_unknown_then_recovered_does_not_send_delayed_alert(self):
        self.b.publish();self.f.now+=4000;self.b.sample(good=0);self.maintenance()
        self.b.post('evaluate');self.assertFalse(self.sent)
        self.f.now+=901;self.b.post('evaluate');self.assertFalse(self.sent)
        self.f.now+=3600;self.b.sample('recovered',good=100);self.b.post('evaluate')
        self.assertFalse(self.sent)
        self.assertEqual(self.pilot.incidents('hq','checkout')[0]['state'],'resolved')

    def test_any_unknown_dependency_prevents_suppression_with_partial_root_evidence(self):
        for service in ('database','cache'):self.f.register(service)
        self.f.update('checkout',dependencies=['database','cache'])
        down=self.native();self.native(service='database')
        decision=self.decision(down)
        self.assertTrue(decision['dependencies'])
        self.assertEqual(decision['association_quality'],'unknown')
        self.assertTrue(decision['notify_allowed'])
        self.native('cache-known',service='cache',status='resolved')
        self.assertFalse(self.decision(down)['notify_allowed'])

    def test_tick_decision_history_is_identical_for_both_service_orders(self):
        def scenario(reverse):
            fixture=burn.BurnTests();self.addCleanup(fixture.doCleanups);fixture.setUp()
            f=fixture.f;pilot=fixture.pilot
            f.register('z-upstream');f.update('checkout',dependencies=['z-upstream'])
            fixture.publish();f.now+=4000;fixture.sample(good=0)
            f.post('sample',service='z-upstream',source='probe',event_id='root',sli='availability',
                   ts=f.now-1,good=0,total=100)
            rows=pilot.rows
            def ordered(tenant,kind,*args,**kwargs):
                result=rows(tenant,kind,*args,**kwargs)
                return sorted(result,key=lambda r:r['code'],reverse=reverse) if kind=='service' else result
            with patch.object(pilot,'rows',side_effect=ordered):pilot.tick('hq')
            decisions=pilot.rows('hq','alert_decision')
            downstream=[d for d in decisions if d['code']=='checkout']
            self.assertTrue(downstream)
            self.assertTrue(all(not d['notify_allowed'] and 'dependency_firing' in d['reasons'] for d in downstream))
            # Legacy incident refs use time_ns; compare the full decision semantics,
            # including exact event/dependency refs, rather than unrelated incident IDs.
            keys=('fingerprint','episode','event_refs','notify_allowed','reasons','association_quality',
                  'dependencies','maintenance_refs','warnings','algorithm_version','catalog_ref','causality','sequence','as_of')
            history=sorted(({k:d[k] for k in keys} for d in decisions),key=lambda d:(d['fingerprint'],d['sequence']))
            return history,[p['service'] for p in fixture.sent]
        forward,forward_notifications=scenario(False)
        backward,backward_notifications=scenario(True)
        self.assertEqual(forward,backward)
        self.assertEqual(forward_notifications,backward_notifications)
        self.assertEqual(forward_notifications,['z-upstream'])

    def test_failed_tick_finalization_restores_immediate_manual_decisions(self):
        self.b.publish();self.f.now+=4000;self.b.sample(good=0)
        with patch.object(self.pilot.alerts,'record_decision',side_effect=RuntimeError('final decision failure')):
            with self.assertRaises(RuntimeError):self.pilot.tick('hq')
        self.assertTrue(self.get('alert_events')['events'])
        self.assertFalse(self.get('alert_decisions')['decisions']);self.assertFalse(self.sent)
        external=self.event('after-failure')
        decisions=self.get('alert_decisions')['decisions']
        self.assertTrue(any(d['fingerprint']==external['fingerprint'] for d in decisions))
        self.f.now+=901
        self.b.post('burn_evaluate',source='manual',event_id='manual-after-failure')
        decisions=self.get('alert_decisions')['decisions']
        self.assertTrue(any(d['fingerprint']!=external['fingerprint'] and 'local_quality_unknown' in d['reasons'] for d in decisions))
        self.assertFalse(self.sent)
        self.b.sample('fresh-after-failure',good=0)
        self.f.now+=1;self.pilot.tick('hq')
        self.assertEqual(len(self.sent),1)


if __name__=='__main__':unittest.main()
