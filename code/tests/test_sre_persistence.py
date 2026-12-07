"""SQLite execution and NO-NETWORK MySQL DB-API contract checks."""
import os
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from service.db import Repo, SCHEMA_MYSQL


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rowcount = 1
        self.lastrowid = 1
        self.description = None
    def execute(self, sql, args=()):
        self.connection.events.append(('execute',sql,tuple(args)))
        self.sql = sql
    def executemany(self, sql, args):
        self.connection.events.append(('executemany',sql,args))
    def fetchall(self):
        if self.connection.closed:
            raise AssertionError('fetch after connection.close')
        self.connection.events.append(('fetch',))
        return [{'ENGINE':'InnoDB'}] if 'information_schema' in self.sql else [{'value':7}]
    def close(self):
        self.connection.events.append(('cursor_close',))


class FakeConnection:
    def __init__(self):
        self.events = []
        self.closed = False
    def cursor(self):
        return FakeCursor(self)
    def begin(self):
        self.events.append(('begin',))
    def commit(self):
        self.events.append(('commit',))
    def rollback(self):
        self.events.append(('rollback',))
    def close(self):
        self.events.append(('close',))
        self.closed = True


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.url = 'sqlite:///'+self.tmp.name+'/sre.db'
        self.repo = Repo(self.url)
        self.addCleanup(lambda:self.repo.conn.close())

    def mysql(self):
        connections = []
        def connect(**kwargs):
            c = FakeConnection()
            connections.append(c)
            return c
        driver = types.SimpleNamespace(connect=connect,cursors=types.SimpleNamespace(DictCursor=object))
        with patch.dict('sys.modules', {'pymysql':driver}), patch.object(Repo,'init_schema'):
            repo = Repo('mysql://fixture:NOT_A_REAL_SECRET@invalid.example/sandbox')
        return repo,connections

    def test_sqlite_commit_rollback_and_nested_rollback_only(self):
        with self.repo.transaction():
            self.repo.save_tenant('committed','ok')
        with self.assertRaises(RuntimeError):
            with self.repo.transaction():
                self.repo.save_tenant('aborted','no')
                raise RuntimeError('injected')
        with self.assertRaises(RuntimeError):
            with self.repo.transaction():
                self.repo.save_tenant('outer','no')
                try:
                    with self.repo.transaction():
                        self.repo.save_tenant('inner','no')
                        raise ValueError('injected')
                except ValueError:
                    pass
        self.assertEqual([r['id'] for r in self.repo.list_tenants()],['committed'])
        reopened = Repo(self.url)
        self.addCleanup(reopened.conn.close)
        self.assertEqual(reopened.list_tenants(),self.repo.list_tenants())

    def test_mysql_fetch_precedes_close_and_transaction_reuses_connection(self):
        repo, connections = self.mysql()
        self.assertEqual(repo._q('SELECT value FROM fixture WHERE name=? LIMIT ?',('Case',1)),[{'value':7}])
        self.assertTrue(connections[0].closed)
        self.assertIn(('execute','SELECT value FROM fixture WHERE name=%s LIMIT %s',('Case',1)),connections[0].events)
        self.assertLess(connections[0].events.index(('fetch',)),connections[0].events.index(('close',)))
        with repo.transaction():
            repo._exec('INSERT INTO fixture VALUES (?)',(1,))
            repo._q('SELECT value FROM fixture')
            self.assertFalse(connections[-1].closed)
        self.assertEqual(len(connections),2)
        self.assertIn(('begin',),connections[-1].events)
        self.assertIn(('commit',),connections[-1].events)
        with self.assertRaises(ValueError):
            with repo.transaction():
                repo._exec('UPDATE fixture SET value=?',(2,))
                raise ValueError('injected')
        self.assertIn(('rollback',),connections[-1].events)
        self.assertNotIn(('commit',),connections[-1].events)
        self.assertTrue(connections[-1].closed)

    def test_mysql_schema_and_exact_comparison_contract(self):
        ddl = next(s for s in SCHEMA_MYSQL if 'CREATE TABLE IF NOT EXISTS ext_entities(' in s)
        self.assertIn('VARCHAR(64) PRIMARY KEY',ddl)
        self.assertIn('ENGINE=InnoDB',ddl)
        repo, connections = self.mysql()
        self.assertEqual(repo.exact('tenant'),'CAST(`tenant` AS BINARY)')
        self.assertEqual(self.repo.exact('tenant'),'`tenant` COLLATE BINARY')
        with self.assertRaises(ValueError):
            repo.exact('tenant; DROP TABLE ext_entities')

    def test_sample_batch_failure_is_atomic_and_restart_replay_is_idempotent(self):
        from test_sre_sources import SourceTests
        fixture = SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        original = fixture.pilot.put
        def failing(tenant,kind,external,data,user):
            if kind == 'observation_attempt':
                raise RuntimeError('injected final persistence failure')
            return original(tenant,kind,external,data,user)
        with patch.object(fixture.pilot,'put',side_effect=failing):
            with self.assertRaises(RuntimeError):
                fixture.collect()
        self.assertEqual(fixture.pilot.rows('hq','sample','checkout'),[])
        source = fixture.pilot.get('hq','observation_source','checkout/prom')
        self.assertNotIn('cursor',source)
        self.assertEqual(source['health']['total_samples'],0)
        self.assertEqual(source['health']['next_due'],fixture.now+60)
        fixture.repo.conn.close()
        fixture.open()
        fixture.now += 60
        result = fixture.collect()
        self.assertEqual(result['health']['status'],'healthy')
        self.assertEqual(len(fixture.pilot.rows('hq','sample','checkout')),5)
        self.assertEqual(result['health']['total_samples'],5)

    def test_sqlite_keys_case_and_tied_timestamp_order(self):
        from service.ext import PlatformService
        from service.sre_pilot import Pilot
        pilot = Pilot(PlatformService(self.repo,None),clock=lambda:1000)
        for tenant, service, external in [('hq','Case','z'),('hq','case','a'),('HQ','Case','b'),('hq','Case','c')]:
            pilot.put(tenant,'sample',external,dict(code=service,service=service,ts=500,created=500), 'tester')
        rows = pilot.rows('hq','sample','Case')
        self.assertEqual(len(rows),2)
        self.assertEqual([r['id'] for r in rows],sorted([r['id'] for r in rows],reverse=True))
        self.assertEqual(len(pilot.rows('HQ','sample','Case')),1)

    def test_repo_rejects_fork_inherited_use(self):
        with patch('service.db.os.getpid',return_value=os.getpid()+1):
            with self.assertRaises(RuntimeError):
                self.repo.list_tenants()

    def test_sqlite_other_connection_never_observes_uncommitted_write(self):
        observer = Repo(self.url)
        self.addCleanup(observer.conn.close)
        with self.repo.transaction():
            self.repo.save_tenant('pending','not visible')
            self.assertEqual(observer.list_tenants(),[])
        self.assertEqual(observer.list_tenants()[0]['id'],'pending')

    def test_mysql_engine_guard_and_failure_release(self):
        repo,connections = self.mysql()
        repo.require_transactional_entities()
        with patch.object(FakeCursor,'fetchall',return_value=[{'ENGINE':'MyISAM'}]):
            with self.assertRaises(RuntimeError):
                repo.require_transactional_entities()
        self.assertTrue(all(c.closed for c in connections))
        with patch.object(FakeCursor,'execute',side_effect=ValueError('injected')):
            with self.assertRaises(ValueError):
                repo._q('SELECT value FROM fixture')
        self.assertTrue(connections[-1].closed)
        self.assertIn(('cursor_close',),connections[-1].events)

    def test_bulk_insert_failure_rolls_back_earlier_rows(self):
        self.repo._exec("CREATE TRIGGER reject_bad_sample BEFORE INSERT ON ext_metric_samples "
                        "WHEN NEW.value<0 BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):
            self.repo.bulk_insert('ext_metric_samples',['id','tenant','value'],[
                {'id':'first','tenant':'hq','value':1}, {'id':'second','tenant':'hq','value':-1}])
        self.assertEqual(self.repo._q('SELECT id FROM ext_metric_samples'),[])

    def test_mysql_sre_sql_binds_limits_and_exact_scope(self):
        from service.ext import PlatformService
        from service.sre_pilot import Pilot
        repo,_ = self.mysql()
        queries = []
        platform = PlatformService(self.repo,None)
        pilot = Pilot(platform)
        def capture(sql,params):
            queries.append((repo._ph(sql),params))
            return []
        with patch.object(platform.repo,'exact',side_effect=repo.exact), patch.object(platform.repo,'_q',side_effect=capture):
            pilot.rows('hq','sample','Case',since=100,until=200)
        sql,params = queries[0]
        self.assertIn('CAST(`tenant` AS BINARY)=%s',sql)
        self.assertIn('CAST(`code` AS BINARY)=%s',sql)
        self.assertIn('ORDER BY created DESC,id DESC LIMIT %s',sql)
        self.assertEqual(params,('hq','pilot_sample','Case',100,200,300001))
        queries.clear()
        with patch.object(platform.repo,'exact',side_effect=repo.exact), patch.object(platform.repo,'_q',side_effect=capture):
            platform._sli_samples('hq','availability',100,200,'Case')
        self.assertIn('CAST(`tenant` AS BINARY)=%s',queries[0][0])
        self.assertIn('CAST(`object_id` AS BINARY)=%s',queries[0][0])

    @unittest.skipUnless(hasattr(os,'fork'),'requires fork')
    def test_actual_fork_child_cannot_reuse_parent_repository(self):
        reader,writer=os.pipe()
        pid=os.fork()
        if pid == 0:
            os.close(reader)
            try:
                try:
                    self.repo.list_tenants()
                    os.write(writer,b'unsafe')
                except RuntimeError:
                    os.write(writer,b'refused')
            finally:
                os.close(writer)
                os._exit(0)
        os.close(writer)
        try:
            self.assertEqual(os.read(reader,32),b'refused')
            os.waitpid(pid,0)
        finally:
            os.close(reader)

    def test_collection_http_runs_outside_transaction(self):
        from test_sre_sources import SourceTests
        from service.sre_sources import fetch
        fixture=SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        def checked(*args):
            self.assertIsNone(getattr(fixture.repo._local,'connection',None))
            return fetch(*args)
        with patch('service.sre_sources.fetch',side_effect=checked):
            self.assertEqual(fixture.collect()['health']['status'],'healthy')


if __name__ == '__main__':
    unittest.main()
