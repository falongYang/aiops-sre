"""Run the real host installer against disposable loopback-only SQLite data."""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing


def main():
    root = Path(__file__).resolve().parents[1]
    source = root.parent / 'code'
    result = {'kind': 'real_local_host', 'production': False, 'steps': [], 'ok': False}
    with tempfile.TemporaryDirectory(prefix='sre-host-drill-') as temporary:
        base = Path(temporary)
        package = base / 'ops-deploy'
        shutil.copytree(root, package, ignore=shutil.ignore_patterns('app', '.env', '__pycache__'))
        def ignore(directory, names):
            skipped = set(shutil.ignore_patterns('__pycache__', '*.pyc', '.env', '._*', '.ops.*')(directory, names))
            if Path(directory) == source:
                skipped.add('data')
            return skipped
        shutil.copytree(source, base / 'code', ignore=ignore)
        instance = base / 'instance'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        password = secrets.token_urlsafe(24)
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'TMPDIR', 'LANG') if key in os.environ}
        env.update(INSTALL_DIR=str(instance), PORT=str(port), ENABLE_SYSTEMD='no',
                   OPS_BIND='127.0.0.1', OPS_ADMIN_PASSWORD=password,
                   DATABASE_URL='sqlite:///' + str(instance / 'app/data/ops.db'))
        def run(name, arguments, timeout=90):
            start = time.monotonic()
            completed = subprocess.run(['bash', str(package / arguments[0]), *arguments[1:]],
                                       env=env, capture_output=True, text=True, timeout=timeout)
            result['steps'].append({'name': name, 'exit': completed.returncode,
                                    'seconds': round(time.monotonic()-start, 3)})
            if completed.returncode:
                raise RuntimeError(name + ' failed: ' + (completed.stdout + completed.stderr)[-2000:].replace(password, '[redacted]'))
            return completed
        try:
            run('install', ['install.sh', 'install', '--src', str(base / 'code')])
            run('health', ['scripts/healthcheck.sh', '--port', str(port), '--json'])
            run('stop_before_backup', ['install.sh', 'stop'])
            database = instance / 'app/data/ops.db'
            with closing(sqlite3.connect(database)) as db, db:
                db.execute('CREATE TABLE drill_marker (value TEXT)')
                db.execute('INSERT INTO drill_marker VALUES (?)', ('restore-evidence',))
            run('backup', ['scripts/backup.sh', '--out', str(base / 'backups')])
            archive, = (base / 'backups').glob('*.tar.gz')
            with closing(sqlite3.connect(database)) as db, db:
                db.execute('DELETE FROM drill_marker')
            run('restore_stopped', ['scripts/restore.sh', str(archive), '--no-start'])
            with closing(sqlite3.connect(database)) as db:
                assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
                assert db.execute('SELECT value FROM drill_marker').fetchall() == [('restore-evidence',)]
            result['steps'].append({'name': 'restored_integrity_and_marker', 'exit': 0})
            run('restart_restored', ['install.sh', 'start'])
            run('health_after_restore', ['scripts/healthcheck.sh', '--port', str(port), '--json'])
            result['ok'] = True
        except Exception as error:
            result['error'] = str(error).replace(password, '[redacted]')
        finally:
            try:
                if instance.exists():
                    run('final_stop', ['install.sh', 'stop'])
            except Exception as error:
                result['ok'] = False
                result['cleanup_error'] = str(error).replace(password, '[redacted]')
            with socket.socket() as sock:
                sock.settimeout(1)
                result['port_closed'] = sock.connect_ex(('127.0.0.1', port)) != 0
            result['ok'] = result['ok'] and result['port_closed']
    result['temporary_directory_removed'] = not base.exists()
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0 if result['ok'] and result['temporary_directory_removed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
