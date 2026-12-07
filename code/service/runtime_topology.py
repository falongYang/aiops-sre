"""Fail closed for unsupported deployment topologies; NOT a distributed lease.

Only code/server.py is a supported scheduler entry point. A local advisory
lock excludes another process sharing this lock domain. Separate hosts or
containers with different lock filesystems remain unsupported. MySQL needs
an explicit operator declaration of one instance, not a safety bypass.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from contextlib import contextmanager

from service.db import parse_database_url


class RuntimeTopologyError(RuntimeError):
    pass


def validate_topology(url, environ=None):
    env = os.environ if environ is None else environ
    for key in ('OPS_WORKERS','WEB_CONCURRENCY','GUNICORN_WORKERS','UVICORN_WORKERS','OPS_REPLICAS'):
        value = env.get(key,'1')
        if value != '1':
            raise RuntimeTopologyError('仅支持单进程单实例运行；%s必须为1' % key)
    try:
        kind,cfg = parse_database_url(url)
    except (ValueError,TypeError):
        raise RuntimeTopologyError('数据库目标配置无效，未启动') from None
    if kind == 'mysql' and env.get('OPS_MYSQL_SINGLE_INSTANCE') != '1':
        raise RuntimeTopologyError('MySQL仅支持单进程单实例；须显式设置OPS_MYSQL_SINGLE_INSTANCE=1，跨主机或多容器不受支持')
    return kind,cfg


@contextmanager
def single_process_runtime(url, environ=None):
    env = os.environ if environ is None else environ
    kind,cfg = validate_topology(url,env)
    try:
        import fcntl
    except ImportError:
        raise RuntimeTopologyError('当前系统没有本机排他锁支持，拒绝启动单进程采集服务') from None
    if kind == 'sqlite':
        database = Path(cfg['path']).resolve()
        database.parent.mkdir(parents=True,exist_ok=True)
        lock_path = Path(str(database)+'.runtime.lock')
    else:
        # Credentials never affect identity: two users of the same target
        # must still contend for the same local lock.
        target = json.dumps([cfg['host'].lower(),cfg['port'],cfg['db']],ensure_ascii=True)
        digest = hashlib.sha256(target.encode()).hexdigest()
        root = Path(env.get('OPS_RUNTIME_LOCK_DIR') or (Path(tempfile.gettempdir())/'aiops-sre-runtime'))
        root.mkdir(parents=True,exist_ok=True,mode=0o700)
        lock_path = root/('mysql-'+digest+'.lock')
    flags = os.O_RDWR|os.O_CREAT|getattr(os,'O_CLOEXEC',0)|getattr(os,'O_NOFOLLOW',0)
    fd = None
    acquired = False
    try:
        try:
            fd = os.open(lock_path,flags,0o600)
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError:
                raise RuntimeTopologyError('另一个服务实例占用同一数据库目标；仅支持单进程单实例') from None
            os.ftruncate(fd,0)
            os.write(fd,str(os.getpid()).encode())
        except OSError:
            raise RuntimeTopologyError('无法取得本机运行锁，拒绝启动；请核对锁目录权限') from None
        yield
    finally:
        if fd is not None:
            if acquired:
                fcntl.flock(fd,fcntl.LOCK_UN)
            os.close(fd)
        # Never unlink: deleting a lock file races with processes holding its inode.
