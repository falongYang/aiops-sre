"""Process safety checks use private files, never a database service."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import threading
from unittest.mock import Mock

from service.runtime_topology import RuntimeTopologyError, single_process_runtime, validate_topology

CODE = Path(__file__).resolve().parents[1]


class RuntimeTopologyTests(unittest.TestCase):
    def test_worker_replica_and_mysql_confirmation(self):
        for name in ('OPS_WORKERS','WEB_CONCURRENCY','GUNICORN_WORKERS','UVICORN_WORKERS','OPS_REPLICAS'):
            with self.assertRaises(RuntimeTopologyError):
                validate_topology('sqlite:///unused.db',{name:'2'})
            with self.assertRaises(RuntimeTopologyError):
                validate_topology('sqlite:///unused.db',{name:'bad'})
        with self.assertRaises(RuntimeTopologyError):
            validate_topology('mysql://user:fixture-secret@invalid.example/sandbox',{})
        validate_topology('mysql://user:fixture-secret@invalid.example/sandbox',{'OPS_MYSQL_SINGLE_INSTANCE':'1'})

    def test_second_process_same_target_rejected_then_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            url='sqlite:///'+tmp+'/state.db'
            source = ('from service.runtime_topology import single_process_runtime; '
                      'import sys; '
                      '\nwith single_process_runtime(sys.argv[1], environ={}): print("acquired")')
            env=dict(os.environ,PYTHONPATH=str(CODE))
            with single_process_runtime(url,environ={}):
                result=subprocess.run([sys.executable,'-c',source,url],env=env,capture_output=True,text=True,timeout=10)
                self.assertNotEqual(result.returncode,0)
                self.assertNotIn('acquired',result.stdout)
            result=subprocess.run([sys.executable,'-c',source,url],env=env,capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('acquired',result.stdout)

    def test_server_rejects_workers_before_creating_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'must-not-create.db'
            env=dict(os.environ,DATABASE_URL='sqlite:///'+str(path),OPS_WORKERS='2')
            result=subprocess.run([sys.executable,str(CODE/'server.py')],cwd=tmp,env=env,capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,2,result.stderr)
            self.assertFalse(path.exists())
            self.assertIn('单进程',result.stderr)

    def test_mysql_guard_key_excludes_password_but_cannot_be_bypassed_by_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            env={'OPS_MYSQL_SINGLE_INSTANCE':'1','OPS_RUNTIME_LOCK_DIR':tmp}
            a='mysql://first:fixture-secret-a@invalid.example:3306/sandbox'
            b='mysql://second:fixture-secret-b@invalid.example/sandbox'
            with single_process_runtime(a,environ=env):
                with self.assertRaises(RuntimeTopologyError):
                    with single_process_runtime(b,environ=env):
                        pass
                for path in Path(tmp).rglob('*'):
                    if path.is_file():
                        self.assertNotIn('fixture-secret',path.read_text())
                        self.assertNotIn('fixture-secret',path.name)

    def test_body_io_failure_keeps_original_error_and_releases_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            url='sqlite:///'+tmp+'/state.db'
            with self.assertRaisesRegex(OSError,'body failure'):
                with single_process_runtime(url,environ={}):
                    raise OSError('body failure')
            with single_process_runtime(url,environ={}):
                pass

    def test_background_stops_before_another_cycle(self):
        import importlib.util
        spec=importlib.util.spec_from_file_location('ops_entry_under_test',CODE/'server.py')
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        stopped=threading.Event()
        engine,lake,ext=Mock(),Mock(),Mock()
        ext.tick.side_effect=stopped.set
        module._background(engine,lake,ext_svc=ext,stop_event=stopped)
        self.assertEqual(engine.evaluate_all.call_count,1)
        self.assertEqual(ext.tick.call_count,1)

    def test_relative_and_symlink_database_targets_share_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            database=Path(tmp)/'state.db'
            database.touch()
            alias=Path(tmp)/'alias.db'
            alias.symlink_to(database)
            with single_process_runtime('sqlite:///'+str(database),environ={}):
                with self.assertRaises(RuntimeTopologyError):
                    with single_process_runtime('sqlite:///'+str(alias),environ={}):
                        pass
                source='from service.runtime_topology import single_process_runtime\nwith single_process_runtime("sqlite:///state.db",environ={}): pass'
                result=subprocess.run([sys.executable,'-c',source],cwd=tmp,
                    env=dict(os.environ,PYTHONPATH=str(CODE)),capture_output=True,text=True,timeout=10)
                self.assertNotEqual(result.returncode,0)

    def test_terminated_process_releases_kernel_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            url='sqlite:///'+tmp+'/state.db'
            source=('from service.runtime_topology import single_process_runtime\nimport sys\n'
                    'with single_process_runtime(sys.argv[1],environ={}):\n print("held",flush=True)\n sys.stdin.read()')
            process=subprocess.Popen([sys.executable,'-c',source,url],env=dict(os.environ,PYTHONPATH=str(CODE)),
                                     stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                self.assertEqual(process.stdout.readline().strip(),'held')
                process.terminate()
                process.wait(timeout=5)
                with single_process_runtime(url,environ={}):
                    pass
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)


if __name__ == '__main__':
    unittest.main()
