"""Service catalog invariants against a private SQLite database."""
import tempfile
import threading
import unittest
from unittest.mock import patch

from service.db import Repo
from service.ext import PlatformService
from service.sre_pilot import Pilot
from service.sre_catalog import CatalogError


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.url='sqlite:///'+self.tmp.name+'/catalog.db'
        self.now=1796400000
        self.open()
        self.addCleanup(lambda:self.repo.conn.close())

    def open(self):
        self.repo=Repo(self.url)
        self.platform=PlatformService(self.repo,None)
        self.pilot=Pilot(self.platform,clock=lambda:self.now,sender=lambda p:'accepted')
        self.platform.sre_pilot=self.pilot

    def post(self,endpoint,tenant='hq',**payload):
        return self.pilot.handle('POST',endpoint,tenant,'tester',payload)

    def register(self,code,**values):
        p=dict(service=code,name=code,owner='sre',primary='day',backup='lead')
        p.update(values)
        return self.post('services',**p)

    def update(self,code,revision=1,**changes):
        return self.post('service_update',service=code,expected_revision=revision,patch=changes)

    def archive(self,code,revision=1,event='archive'):
        return self.post('service_archive',service=code,expected_revision=revision,request_id=event,reason='retired')

    def test_metadata_revision_owner_and_legacy_omissions(self):
        row=self.register('checkout',owner='',labels={'team':'payments'})
        self.assertEqual(row['owner_state'],'missing')
        updated=self.update('checkout',owner='payments',labels={'team':'payments','tier':'1'})
        self.assertEqual(updated['catalog_revision'],2)
        self.assertEqual(updated['slo_version'],row['slo_version'])
        with self.assertRaises(CatalogError):
            self.update('checkout',owner='stale')
        legacy=self.register('checkout',owner='payments')
        self.assertEqual(legacy['labels'],updated['labels'])
        self.assertIn('catalog_revision_not_provided',legacy['warnings'])
        for invalid in ({'nested':{}},{'x':'a'*241}):
            with self.assertRaises(ValueError):
                self.update('checkout',revision=legacy['catalog_revision'],labels=invalid)

    def test_cycle_inbound_archive_and_permanent_identity(self):
        for code in ('a','b','c'):
            self.register(code)
        self.update('a',dependencies=['b'])
        self.update('b',dependencies=['c'])
        with self.assertRaises(CatalogError) as error:
            self.update('c',dependencies=['a'])
        self.assertEqual(error.exception.code,'dependency_cycle')
        with self.assertRaises(CatalogError) as error:
            self.archive('c')
        self.assertEqual(error.exception.code,'active_dependents')
        archived=self.archive('a',revision=2)
        self.assertEqual(archived['lifecycle'],'archived')
        again=self.archive('a',revision=2)
        self.assertEqual(again['id'],archived['id'])
        with self.assertRaises(CatalogError):
            self.register('a')
        self.repo.conn.close()
        self.open()
        with self.assertRaises(CatalogError):
            self.register('a')
        self.platform.delete_entity('hq','pilot_service',archived['id'])
        with self.assertRaises(CatalogError) as error:
            self.register('a')
        self.assertEqual(error.exception.code,'service_identifier_reserved')

    def test_archive_keeps_facts_gate_and_remediation(self):
        self.register('checkout')
        for sli in ('availability','latency'):
            self.post('sample',service='checkout',source='probe',event_id=sli,sli=sli,ts=self.now,total=1000,good=1000)
        gate=self.post('deployment_check',service='checkout',source='ci',event_id='gate',version='v1')
        self.assertTrue(gate['allowed'])
        ref='checkout:incident'
        incident=self.pilot.put('hq','incident',ref,dict(code='checkout',service='checkout',ref=ref,sli='availability',
            state='open',timeline=[{'state':'open','ts':self.now,'actor':'tester'}],actions=[],notifications=[]),'tester')
        with self.assertRaises(CatalogError) as error:
            self.archive('checkout')
        self.assertEqual(error.exception.code,'active_incidents')
        for state in ('acknowledged','resolved'):
            self.post('incident',service='checkout',ref=ref,state=state,note='done')
        self.archive('checkout')
        done=self.post('incident',service='checkout',ref=ref,state='closed',note='reviewed',owner='sre',action='fix',due=self.now+60)
        self.assertEqual(done['state'],'closed')
        self.assertEqual(len(self.pilot.rows('hq','sample','checkout')),2)
        self.assertTrue(self.pilot.get('hq','deployment_check','checkout/ci/gate')['allowed'])
        for endpoint,values in [('sample',dict(source='probe',event_id='late',sli='availability',ts=self.now,good=1,total=1)),
                                ('deployment',dict(source='ci',event_id='release',version='v1',failed=False,ts=self.now,gate_id=gate['id'])),
                                ('evaluate',{}),('run',dict(playbook='collect_diagnostics'))]:
            with self.assertRaises(CatalogError):
                self.post(endpoint,service='checkout',**values)
        self.assertEqual(self.pilot.handle('GET','status','hq','tester',{'service':'checkout'})['release'],'hold')
        self.assertEqual(self.pilot.handle('GET','services','hq','tester',{})['services'],[])

    def test_concurrent_edges_and_conflicting_updates_are_serialized(self):
        self.register('a'); self.register('b')
        barrier=threading.Barrier(2)
        outcomes=[]
        def edge(a,b):
            barrier.wait()
            try:
                self.update(a,dependencies=[b]);outcomes.append('ok')
            except CatalogError:
                outcomes.append('conflict')
        threads=[threading.Thread(target=edge,args=('a','b')),threading.Thread(target=edge,args=('b','a'))]
        for thread in threads:thread.start()
        for thread in threads:thread.join(3)
        self.assertEqual(sorted(outcomes),['conflict','ok'])

    def test_legacy_cycle_is_readable_and_can_be_repaired(self):
        self.register('a');self.register('b')
        self.pilot.put('hq','service','a',{'dependencies':['b']},'legacy')
        self.pilot.put('hq','service','b',{'dependencies':['a']},'legacy')
        detail=self.pilot.handle('GET','service_detail','hq','tester',{'service':'a'})
        self.assertEqual(detail['dependency_state'],'legacy_cycle')
        self.update('a',owner='new owner')
        self.update('a',revision=2,dependencies=[])
        detail=self.pilot.handle('GET','service_detail','hq','tester',{'service':'a'})
        self.assertEqual(detail['dependency_state'],'valid')

    def test_paging_revision_history_and_archive_atomic_failure(self):
        for code in ('a','b','c'):self.register(code,labels={'tier':'1'})
        page=self.pilot.handle('GET','service_catalog','hq','tester',{'limit':'2','label_key':'tier','label_value':'1'})
        self.assertEqual([r['code'] for r in page['services']],['a','b'])
        self.assertEqual(page['next_cursor'],'b')
        page=self.pilot.handle('GET','service_catalog','hq','tester',{'limit':'2','cursor':page['next_cursor']})
        self.assertEqual([r['code'] for r in page['services']],['c'])
        original=self.pilot.put
        def failure(tenant,kind,*args):
            if kind=='service_archive_request':raise RuntimeError('injected')
            return original(tenant,kind,*args)
        with patch.object(self.pilot,'put',side_effect=failure):
            with self.assertRaises(RuntimeError):self.archive('a')
        self.assertTrue(self.pilot.catalog.active(self.pilot.get('hq','service','a')))
        self.assertIsNone(self.pilot.get('hq','service_revision','a:2'))
        self.archive('a')
        revisions=self.pilot.handle('GET','service_revisions','hq','tester',{'service':'a'})
        self.assertEqual([r['catalog_revision'] for r in revisions['revisions']],[2,1])
        with self.assertRaises(CatalogError):
            self.post('service_archive',service='a',expected_revision=1,request_id='archive',reason='different')

    def test_catalog_update_race_preserves_one_version_and_snapshot(self):
        self.register('a')
        barrier=threading.Barrier(2);outcomes=[]
        def update(owner):
            barrier.wait()
            try:self.update('a',owner=owner);outcomes.append('ok')
            except CatalogError:outcomes.append('conflict')
        threads=[threading.Thread(target=update,args=(owner,)) for owner in ('one','two')]
        for thread in threads:thread.start()
        for thread in threads:thread.join(3)
        self.assertEqual(sorted(outcomes),['conflict','ok'])
        self.assertEqual(self.pilot.get('hq','service','a')['catalog_revision'],2)
        self.assertEqual(len(self.pilot.rows('hq','service_revision','a')),2)

    def test_legacy_baseline_migration_does_not_invent_event_history(self):
        self.register('a')
        self.pilot.platform.delete_entity('hq','pilot_service_revision',self.pilot.key('hq','service_revision','a:1'))
        old=self.pilot.put('hq','incident','legacy',dict(code='a',service='a',ref='legacy',state='resolved',
             timeline=[{'state':'open','ts':self.now-5},{'state':'resolved','ts':self.now}],actions=[]),'legacy')
        raw=self.repo.cmdb_get('ext_entities',old['id'])
        raw['data'].pop('service_ref',None)
        self.repo.cmdb_save('ext_entities',raw)
        self.repo.conn.close();self.open()
        history=self.pilot.get('hq','service_revision','a:1')
        self.assertEqual(history['reason'],'migration_baseline')
        incident=self.pilot.handle('GET','incidents','hq','tester',{'service':'a'})['incidents'][0]
        self.assertIsNone(incident['historical_catalog_revision'])

    def test_inactive_legacy_dependency_is_explicit_and_missing_owner_remains_editable(self):
        self.register('a');self.register('b')
        self.archive('b')
        self.pilot.put('hq','service','a',{'dependencies':['b'],'owner':None},'legacy')
        detail=self.pilot.handle('GET','service_detail','hq','tester',{'service':'a'})
        self.assertIn('inactive_dependency',detail['warnings'])
        self.assertEqual(detail['owner_state'],'missing')
        updated=self.update('a',labels={'team':'sre'})
        self.assertEqual(updated['owner_state'],'missing')

    def test_archived_status_is_not_fresh_and_all_fact_mutations_are_rejected(self):
        self.register('a')
        self.post('sample',service='a',source='probe',event_id='one',sli='availability',ts=self.now,good=100,total=100)
        self.archive('a')
        status=self.pilot.handle('GET','status','hq','tester',{'service':'a'})
        self.assertEqual(status['slos']['availability']['quality'],'insufficient')
        self.assertEqual(status['reasons'],['service_archived'])
        for action,values in [('evidence',dict(source='logs',event_id='late',ts=self.now,kind='log',summary='late',reference='local')),
                              ('deployment_check',dict(source='ci',event_id='late',version='v1')),
                              ('deployment_outcome',dict(source='ci',event_id='late'))]:
            with self.assertRaises(CatalogError):self.post(action,service='a',**values)


if __name__=='__main__':unittest.main()
