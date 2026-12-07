"""Isolated release checks; no production process, database or outbound webhook."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import test_sre_integration as integration

SOURCE = Path(__file__).resolve().parents[1]
DEPLOY = SOURCE.parent / 'ops-deploy' if SOURCE.name == 'code' else SOURCE.parent


class DeploymentTests(unittest.TestCase):
    def run_script(self, name, *args, install=None):
        env = dict(os.environ)
        if install:
            env['INSTALL_DIR'] = str(install)
        return subprocess.run(['bash', str(DEPLOY / name), *map(str, args)],
                              env=env, capture_output=True, text=True, timeout=30)

    def serve(self, status, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_health_probe_rejects_error_and_invalid_payload(self):
        for status, body in ((500, b'{"status":"ok"}'), (200, b'not-json'),
                             (200, b'{"status":"failed"}')):
            with self.subTest(status=status, body=body):
                result = self.run_script('scripts/healthcheck.sh', '--port', self.serve(status, body), '--json')
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(json.loads(result.stdout)['ok'])

    def test_real_api_health_probe(self):
        fixture = integration.SREIntegrationTests('test_frontend_api_workflow')
        try:
            fixture.setUp()
            result = self.run_script('scripts/healthcheck.sh', '--port', fixture.server.server_port, '--json')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)['ok'])
        finally:
            fixture.doCleanups()

    def test_failure_cleans_private_http_and_database(self):
        class Failing(integration.SREIntegrationTests):
            def test_injected_failure(self):
                self.address = self.server.server_address
                self.directory_path = self.directory.name
                self.fail('expected failure to verify cleanup')
        case = Failing('test_injected_failure')
        result = unittest.TestResult()
        case.run(result)
        self.assertEqual(len(result.failures), 1)
        self.assertFalse(result.errors)
        self.assertFalse(case.thread.is_alive())
        self.assertFalse(Path(case.directory_path).exists())
        with socket.socket() as connection:
            connection.settimeout(1)
            self.assertNotEqual(connection.connect_ex(case.address), 0)

    def test_notification_receipt_and_failed_retry_are_persisted(self):
        fixture = integration.SREIntegrationTests('test_frontend_api_workflow')
        deliveries = []
        def sender(payload):
            deliveries.append(payload)
            return 'failed' if len(deliveries) == 1 else 'accepted'
        try:
            fixture.setUp()
            fixture.pilot.sender = sender
            fixture.register()
            fixture.request('POST', 'sample', dict(service='checkout', source='probe', event_id='bad',
                            sli='availability', ts=fixture.now, good=0, total=100), fixture.writer)
            fixture.request('POST', 'evaluate', {'service': 'checkout'}, fixture.writer)
            fixture.now += 61
            fixture.request('POST', 'evaluate', {'service': 'checkout'}, fixture.writer)
            incident = fixture.request('GET', 'incidents?service=checkout', sid=fixture.writer)['incidents'][0]
            self.assertEqual([n['result'] for n in incident['notifications']], ['failed', 'accepted'])
            self.assertEqual(deliveries[0]['delivery_id'], deliveries[1]['delivery_id'])
            fixture.pilot.webhook = ''
            self.assertEqual(fixture.pilot.send_webhook({}), 'unconfigured')
        finally:
            fixture.doCleanups()

    def test_stopped_sqlite_backup_restore_and_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'instance'
            data = install / 'app/data'
            data.mkdir(parents=True)
            (install / '.env').write_text('PORT=18080\n')
            with closing(sqlite3.connect(data / 'ops.db')) as db, db:
                db.execute('create table evidence (tenant text, value text)')
                db.executemany('insert into evidence values (?, ?)', [('hq', 'before'), ('other', 'isolated')])
            before = hashlib.sha256((data / 'ops.db').read_bytes()).hexdigest()
            result = self.run_script('scripts/backup.sh', '--out', Path(tmp) / 'backups', install=install)
            self.assertEqual(result.returncode, 0, result.stderr)
            archive, = (Path(tmp) / 'backups').glob('*.tar.gz')
            with closing(sqlite3.connect(data / 'ops.db')) as db, db:
                db.execute('delete from evidence')
            result = self.run_script('scripts/restore.sh', archive, '--no-start', install=install)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(hashlib.sha256((data / 'ops.db').read_bytes()).hexdigest(), before)
            with closing(sqlite3.connect(data / 'ops.db')) as db, db:
                self.assertEqual(db.execute('pragma integrity_check').fetchone(), ('ok',))
                self.assertEqual(db.execute('select * from evidence order by tenant').fetchall(),
                                 [('hq', 'before'), ('other', 'isolated')])
            invalid = Path(tmp) / 'invalid.tar.gz'
            invalid.write_bytes(b'not an archive')
            result = self.run_script('scripts/restore.sh', invalid, '--no-start', install=install)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(hashlib.sha256((data / 'ops.db').read_bytes()).hexdigest(), before)

    def test_isolated_package_source_bytes_and_runtime_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            shutil.copytree(DEPLOY, stage / 'ops-deploy',
                            ignore=shutil.ignore_patterns('app', '.env', '__pycache__'))
            def ignore(directory, names):
                excluded = set(shutil.ignore_patterns('__pycache__', '*.pyc', '._*', '.env', '.ops.*')(directory, names))
                if Path(directory) == SOURCE:
                    excluded.add('data')
                return excluded
            shutil.copytree(SOURCE, stage / 'code', ignore=ignore)
            result = subprocess.run(['bash', str(stage / 'ops-deploy/pack.sh')],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            archive, = (stage / 'dist').glob('*.tar.gz')
            with tarfile.open(archive) as bundle:
                names = bundle.getnames()
                self.assertFalse(any(n.startswith('ops-deploy/app/data/') or Path(n).name.startswith('._')
                                     or n.endswith('/.env') for n in names))
                for area in ('web', 'service', 'tests'):
                    for source in (stage / 'code' / area).rglob('*'):
                        if source.is_file():
                            name = 'ops-deploy/app/' + source.relative_to(stage / 'code').as_posix()
                            self.assertEqual(bundle.extractfile(name).read(), source.read_bytes(), name)


if __name__ == '__main__':
    unittest.main()
