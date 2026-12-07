"""Read-only observation sources for Pilot's event-count contract.

Prometheus query_range must return fixed, non-overlapping bucket counts,
not cumulative counters, rates or percentages. Each matrix has exactly one
good and one total series, with tenant/service/outcome labels. Values must
be integer counts; no rounding or invented traffic is performed.

The deployment operator sets the returned environment variable NAMES to a
fixed base URL and optional Bearer token. Neither value is accepted by APIs,
persisted, logged, or returned. HTTPS uses normal certificate validation;
HTTP is restricted to literal loopback addresses for local fixtures.
Protocol: https://prometheus.io/docs/prometheus/latest/querying/api/
"""
import hashlib
import ipaddress
import json
import math
import os
import socket
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

DAY = 86400
MAX_BYTES = 1024 * 1024
MAX_BUCKETS = 10
KIND = 'observation_source'


class SourceError(Exception):
    """Only finite codes, never upstream response bodies or credentials."""
    def __init__(self, code, retry=False):
        super().__init__(code)
        self.code = code
        self.retry = retry


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint(value):
    try:
        if not isinstance(value, str) or len(value) > 2048 or not value.isascii() or any(ord(c) < 33 for c in value):
            raise ValueError()
        parts = urlsplit(value)
        if (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment
                or parts.scheme not in ('http', 'https') or parts.port == 0):
            raise ValueError()
        if parts.scheme == 'http' and not ipaddress.ip_address(parts.hostname).is_loopback:
            raise ValueError()
        return value.rstrip('/') + '/api/v1/query_range'
    except (ValueError, TypeError):
        raise SourceError('invalid_configuration') from None


def fetch(base, token, query, start, end, step, timeout):
    target = endpoint(base)
    if token and (len(token) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        raise SourceError('invalid_configuration')
    headers = {'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(target, urlencode(dict(query=query, start=start, end=end,
                      step=step, timeout='%ss' % timeout)).encode(), headers, method='POST')
    deadline = time.monotonic() + timeout
    try:
        # Never use ambient proxy credentials or follow redirects with our token.
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=timeout) as response:
            chunks, size = [], 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SourceError('timeout', True)
                response.fp.raw._sock.settimeout(remaining)
                chunk = response.read1(min(65536, MAX_BYTES + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    raise SourceError('response_too_large')
            try:
                return json.loads(b''.join(chunks))
            except (ValueError, UnicodeError):
                raise SourceError('invalid_response') from None
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (401, 403):
            raise SourceError('authentication_failed') from None
        if 300 <= code < 400:
            raise SourceError('redirect_rejected') from None
        raise SourceError('upstream_unavailable', code in (429, 502, 503, 504)) from None
    except (TimeoutError, socket.timeout):
        raise SourceError('timeout', True) from None
    except (URLError, OSError):
        raise SourceError('connection_failed', True) from None


def decode_matrix(body, tenant, service, start, end, step):
    if not isinstance(body, dict) or body.get('status') != 'success':
        raise SourceError('invalid_response')
    data = body.get('data')
    if not isinstance(data, dict) or data.get('resultType') != 'matrix' or not isinstance(data.get('result'), list):
        raise SourceError('invalid_response')
    series = data['result']
    if not series:
        return [], ['empty_data']
    if len(series) != 2:
        raise SourceError('ambiguous_series')
    counts = {}
    outcomes = set()
    for row in series:
        if not isinstance(row, dict) or not isinstance(row.get('metric'), dict):
            raise SourceError('invalid_response')
        labels = row['metric']
        if labels.get('tenant') != tenant or labels.get('service') != service:
            raise SourceError('label_mismatch')
        outcome = labels.get('outcome')
        if outcome not in ('good', 'total') or outcome in outcomes:
            raise SourceError('ambiguous_series')
        outcomes.add(outcome)
        values = row.get('values')
        if not isinstance(values, list) or len(values) > MAX_BUCKETS:
            raise SourceError('invalid_response')
        for point in values:
            if not isinstance(point, list) or len(point) != 2:
                raise SourceError('invalid_response')
            try:
                ts, value = float(point[0]), float(point[1])
            except (ValueError, TypeError, OverflowError):
                raise SourceError('invalid_counts') from None
            if (not math.isfinite(ts) or not ts.is_integer() or not start <= ts <= end or ts % step
                    or not math.isfinite(value) or not value.is_integer() or not 0 <= value <= 10**9):
                raise SourceError('invalid_counts')
            bucket = counts.setdefault(int(ts), {})
            if outcome in bucket:
                raise SourceError('ambiguous_series')
            bucket[outcome] = int(value)
    results, errors = [], []
    if body.get('warnings'):
        errors.append('upstream_warning')
    for ts in range(start, end+1, step):
        bucket = counts.get(ts, {})
        if set(bucket) != {'good', 'total'}:
            errors.append('partial_data')
            continue
        if bucket['good'] > bucket['total']:
            raise SourceError('invalid_counts')
        results.append(dict(ts=ts, **bucket))
    return results, list(dict.fromkeys(errors))


def validate_bucket_ends(body, tenant, service, start, end, step):
    """Validate a separate metadata matrix without the count's 1e9 ceiling."""
    if not isinstance(body, dict) or body.get('status') != 'success' or body.get('warnings'):
        raise SourceError('bucket_metadata_invalid')
    data = body.get('data')
    if not isinstance(data, dict) or data.get('resultType') != 'matrix':
        raise SourceError('bucket_metadata_invalid')
    series = data.get('result')
    if not isinstance(series, list) or len(series) != 2:
        raise SourceError('bucket_metadata_missing')
    expected = set(range(start, end+1, step))
    outcomes = set()
    for row in series:
        if not isinstance(row, dict) or not isinstance(row.get('metric'), dict):
            raise SourceError('bucket_metadata_invalid')
        labels = row['metric']
        if labels.get('tenant') != tenant or labels.get('service') != service:
            raise SourceError('label_mismatch')
        outcome = labels.get('outcome')
        if outcome not in ('good', 'total') or outcome in outcomes:
            raise SourceError('ambiguous_series')
        outcomes.add(outcome)
        values = row.get('values')
        if not isinstance(values, list) or len(values) > MAX_BUCKETS:
            raise SourceError('bucket_metadata_invalid')
        seen = set()
        for point in values:
            if not isinstance(point, list) or len(point) != 2:
                raise SourceError('bucket_metadata_invalid')
            try:
                ts, bucket_end = float(point[0]), float(point[1])
            except (ValueError, TypeError, OverflowError):
                raise SourceError('bucket_metadata_invalid') from None
            if ts not in expected or ts in seen or bucket_end != ts:
                raise SourceError('bucket_end_mismatch')
            seen.add(ts)
        if seen != expected:
            raise SourceError('bucket_metadata_missing')


class ObservationSources:
    def __init__(self, pilot):
        self.pilot = pilot
        from service.sre_collection_tasks import CollectionTasks
        self.tasks = CollectionTasks(pilot)
        self.guard = threading.Lock()
        self.locks = {}

    def external(self, service, source):
        return service + '/' + source

    def view(self, row, now):
        row = dict(row)
        health = dict(row.get('health') or {})
        health.setdefault('last_success', None)
        health.setdefault('last_attempt', None)
        health.setdefault('latest_sample', None)
        health.setdefault('sample_count', 0)
        health.setdefault('total_samples', 0)
        health.setdefault('attempts', 0)
        health.setdefault('next_due', 0)
        health.setdefault('errors', [])
        health.setdefault('status', 'degraded')
        health.setdefault('reason', 'never_collected')
        health['lag_seconds'] = max(0, now-health['latest_sample']) if health['latest_sample'] is not None else None
        archived=not self.pilot.catalog.active(self.pilot.get(row['tenant'],'service',row['service']))
        row['effective_enabled']=bool(row['enabled']) and not archived
        if archived:
            health.update(status='disabled',reason='service_archived')
        elif not row['enabled']:
            health.update(status='disabled', reason='disabled')
        elif row.get('task',{}).get('paused'):
            health.update(status='degraded', reason='paused')
        elif not os.environ.get(row['environment']['url']):
            health.update(status='degraded', reason='missing_configuration')
        elif row['token_required'] and not os.environ.get(row['environment']['token']):
            health.update(status='degraded', reason='missing_credentials')
        elif health['status'] == 'healthy' and (health['lag_seconds'] is None or health['lag_seconds'] > max(120, row['step_seconds']*2)):
            health.update(status='degraded', reason='stale')
        row['health'] = health
        row['task'] = self.tasks.public(row['tenant'],row,now)
        return row

    def list(self, tenant, service, now):
        return [self.view(row, now) for row in self.pilot.rows(tenant, KIND, service)]

    def configure(self, tenant, service, payload, now, user):
        from service.sre_pilot import identifier, number, SLIS
        allowed = {'service', 'source', 'value_semantics', 'queries', 'step_seconds',
                   'timeout_seconds', 'max_attempts', 'enabled', 'token_required',
                   'settle_seconds', 'bucket_end_queries'}
        if set(payload) - allowed:
            raise ValueError('来源配置含不支持字段；地址和凭证只能由服务端环境提供')
        source = identifier(payload.get('source'))
        external = self.external(service, source)
        with self.pilot.lock:
            self.pilot.catalog.require_active(tenant,service)
            old = self.pilot.get(tenant, KIND, external)
            queries = payload.get('queries')
            if (payload.get('value_semantics') != 'bucket_counts' or not isinstance(queries, dict)
                    or not queries or len(queries)>2 or set(queries)-self.pilot.slis.known(tenant,service)):
                raise ValueError('需要声明bucket_counts及有效SLI查询')
            metadata = payload.get('bucket_end_queries', {})
            if not isinstance(metadata, dict) or (metadata and set(metadata) != set(queries)):
                raise ValueError('桶结束元数据查询必须覆盖全部配置SLI')
            for query in [*queries.values(), *metadata.values()]:
                if not isinstance(query, str) or not query.strip() or len(query) > 2000:
                    raise ValueError('查询必须为1–2000字的PromQL')
            step = payload.get('step_seconds', 60)
            attempts = payload.get('max_attempts', 2)
            if type(step) is not int or type(attempts) is not int:
                raise ValueError('步长和重试次数必须为整数')
            number(step, 60, 3600)
            settle = payload.get('settle_seconds', 0)
            if type(settle) is not int or settle not in (0, step):
                raise ValueError('结算等待必须为0或一个完整step')
            number(attempts, 1, 3)
            timeout = number(payload.get('timeout_seconds', 3), .05, 5)
            enabled = payload.get('enabled', True)
            required = payload.get('token_required', True)
            if type(enabled) is not bool or type(required) is not bool:
                raise ValueError('enabled和token_required必须是布尔值')
            rows = self.pilot.rows(tenant, KIND)
            if not old and len(rows) >= 20:
                raise ValueError('每租户最多20个观测来源')
            for row in rows:
                if row['service'] == service and row['source'] != source and set(row['queries']) & set(queries):
                    raise ValueError('同一服务SLI仅允许一个来源，避免重复计数')
            if old and old.get('health', {}).get('last_attempt') is not None and (
                    old['queries'] != queries or old['step_seconds'] != step or
                    old.get('settle_seconds', 0) != settle or old.get('bucket_end_queries', {}) != metadata):
                raise ValueError('首次采集后不可修改查询或桶口径')
            env = 'OPS_SRE_SOURCE_' + self.pilot.key(tenant, KIND, external)[6:30].upper()
            config = dict(code=service, service=service, source=source, provider='prometheus',
                value_semantics='bucket_counts', queries=queries, step_seconds=step,
                settle_seconds=settle, bucket_end_queries=metadata,
                timeout_seconds=timeout, max_attempts=attempts, enabled=enabled, token_required=required,
                environment={'url':env+'_URL', 'token':env+'_TOKEN'})
            changed = not old or any(old.get(k) != v for k, v in config.items())
            config.update(version=(old or {}).get('version', 0)+int(changed), actor=user,
                          effective_at=now if changed else old['effective_at'])
            return self.view(self.pilot.put(tenant, KIND, external, config, user), now)

    def handle(self, method, action, tenant, user, payload, now):
        from service.sre_pilot import identifier
        service = identifier(payload.get('service'))
        if self.pilot.get(tenant, 'service', service) is None:
            raise ValueError('请先登记此服务')
        if (action=='observation_tasks' and method=='GET' or
                action in ('observation_control','observation_backfill') and method=='POST'):
            return self.tasks.handle(action,tenant,service,payload,now,user)
        if action == 'observation_sources':
            if method == 'GET':
                return {'sources':self.list(tenant, service, now)}
            if method != 'POST':
                raise ValueError('不支持的观测源操作')
            source = identifier(payload.get('source'))
            key = self.pilot.key(tenant, KIND, self.external(service, source))
            with self.guard:
                lock = self.locks.setdefault(key, threading.Lock())
            if not lock.acquire(blocking=False):
                raise ValueError('来源正在采集，请稍后修改配置')
            try:
                return self.configure(tenant, service, payload, now, user)
            finally:
                lock.release()
        if action == 'observation_health' and method == 'GET':
            return self.report(tenant, service, payload, now)
        if action == 'observation_collect' and method == 'POST':
            return self.collect(tenant, service, identifier(payload.get('source')), now, user)
        raise ValueError('不支持的观测源操作')

    def collect(self, tenant, service, source, now, user, authorize=None):
        with self.pilot.lock:
            self.pilot.catalog.require_active(tenant,service)
        external = self.external(service, source)
        key = self.pilot.key(tenant, KIND, external)
        with self.guard:
            lock = self.locks.setdefault(key, threading.Lock())
        if not lock.acquire(blocking=False):
            row = self.pilot.get(tenant, KIND, external)
            if row is None:
                raise ValueError('观测来源不存在')
            result = self.view(row, now)
            result['health']['reason'] = 'busy'
            return result
        try:
            return self._collect(tenant, service, external, now, user, authorize)
        finally:
            lock.release()

    def _collect(self, tenant, service, external, now, user, authorize=None):
        self.pilot.platform.repo.require_transactional_entities()
        with self.pilot.lock, self.pilot.platform.repo.transaction():
            self.pilot.catalog.require_active(tenant,service)
            if authorize is not None:authorize()
            row = self.pilot.get(tenant, KIND, external)
            if row is None:
                raise ValueError('观测来源不存在')
            result = self.view(row, now)
            health = result['health']
            task = self.tasks.state(row)
            if not row['enabled'] or task['paused']:
                return result
            if now < health['next_due']:
                health['reason'] = 'rate_limited'
                return result
            step = row['step_seconds']
            try:
                start,end,job = self.tasks.window(tenant,row,now,MAX_BUCKETS)
            except ValueError:
                return self.view(self.tasks.block(tenant,row,now,user),now)
            task.update(state='running',run_id=task['run_id']+1,reason='')
            health.update(last_attempt=now, next_due=now+step, sample_count=0, attempts=0, errors=[],
                          status='degraded', reason='collecting')
            self.pilot.put(tenant,KIND,external,{'health':health,'task':task},user)
        started = time.monotonic()
        errors, imported, latest = [], [], health['latest_sample']
        queries = sorted(row['queries'].items())
        complete = True
        try:
            base = os.environ.get(row['environment']['url'], '')
            token = os.environ.get(row['environment']['token'], '')
            if not base:
                raise SourceError('missing_configuration')
            if row['token_required'] and not token:
                raise SourceError('missing_credentials')
            for sli, query in queries:
                def request(expression):
                    for attempt in range(row['max_attempts']):
                        health['attempts'] += 1
                        try:
                            return fetch(base, token, expression, start, end, step, row['timeout_seconds'])
                        except SourceError as exc:
                            if not exc.retry or attempt+1 == row['max_attempts']:
                                raise
                body = request(query)
                buckets, issues = decode_matrix(body, tenant, service, start, end, step)
                if row.get('bucket_end_queries'):
                    if issues:
                        raise SourceError(issues[0])
                    validate_bucket_ends(request(row['bucket_end_queries'][sli]), tenant, service, start, end, step)
                errors.extend(issues)
                complete = complete and not issues
                for bucket in buckets:
                    if not bucket['total']:
                        continue
                    event = hashlib.sha256(('%s:%s:%s' % (row['source'], sli, bucket['ts'])).encode()).hexdigest()
                    sample = dict(service=service, source='obs.'+row['id'][6:30], event_id=event,
                                  sli=sli, **bucket)
                    external_event = self.pilot.event_key(service, sample)
                    with self.pilot.lock:
                        previous = self.pilot.get(tenant, 'sample', external_event)
                        if previous and any(previous.get(k) != v for k, v in sample.items()):
                            raise SourceError('event_conflict')
                    if previous is None:
                        try:
                            self.pilot.slis.bind(tenant,service,sli,sample['ts'])
                        except ValueError:
                            raise SourceError('definition_unknown') from None
                    imported.append((sample, external_event, previous is None, sli))
        except SourceError as exc:
            errors.append(exc.code)
            complete = False
            # A conflicting/invalid response cannot partially overwrite a batch.
            if row.get('bucket_end_queries') or exc.code in ('event_conflict', 'label_mismatch', 'invalid_counts', 'ambiguous_series', 'invalid_response', 'definition_unknown'):
                imported = []
        count = 0
        with self.pilot.lock, self.pilot.platform.repo.transaction():
            if authorize is not None:
                authorize()
            self.tasks.validate_commit(tenant,row,task)
            for sample, external_event, is_new, sli in imported:
                if is_new:
                    data = dict(sample, code=service, created=sample['ts'], source_ref=row['source'],
                                source_version=row['version'], labels={'tenant':tenant, 'service':service, 'sli':sli},
                                bucket_seconds=step, collected_at=now)
                    data.update(self.pilot.slis.bind(tenant,service,sli,sample['ts']))
                    if row.get('bucket_end_queries'):
                        data['bucket_end_verified'] = True
                    self.pilot.put(tenant, 'sample', external_event, data, user)
                    count += 1
                latest = max(latest or 0, sample['ts'])
            errors = list(dict.fromkeys(errors))
            health.update(sample_count=count, total_samples=health['total_samples']+count,
                          latest_sample=latest, lag_seconds=max(0, now-latest) if latest is not None else None,
                          errors=errors, duration_seconds=round(time.monotonic()-started, 6))
            if complete:
                health['last_success'] = now
            fresh = latest is not None and now-latest <= max(120, step*2)
            caught_up = latest is not None and latest >= end
            reason = errors[0] if errors else 'no_data' if not caught_up else '' if fresh else 'stale'
            health.update(status='healthy' if complete and caught_up and fresh else 'degraded', reason=reason)
            task = self.tasks.finish(tenant,task,job,end,complete,now,user)
            health['next_due'] = now + (step if complete else min(
                step * 2**min(task['failure_count']-1,10),max(step,3600)))
            changes = {'health':health,'task':task}
            if complete and job is None:
                changes['cursor'] = max(row.get('cursor') or 0,end)
            saved = self.pilot.put(tenant, KIND, external, changes, user)
            self.pilot.put(tenant, 'observation_attempt', '%s:%s' % (row['id'], time.time_ns()),
                           dict(code=service, service=service, source=row['source'], ts=now,
                                created=now, source_version=row['version'], health=health), user)
        return self.view(saved, now)

    def report(self, tenant, service, payload, now):
        from service.sre_pilot import number, identifier
        def timestamp(key, default):
            value = payload.get(key)
            if value in ('', None):
                return default
            try:
                return number(float(value), 0, now)
            except (ValueError, TypeError):
                raise ValueError('无效观测时间范围') from None
        end = timestamp('to', now)
        start = timestamp('from', max(0, end-DAY))
        if start > end or end-start > 90*DAY:
            raise ValueError('时间范围最多90天，起点不可晚于终点')
        source = payload.get('source')
        if source:
            identifier(source)
        sources = [row for row in self.list(tenant, service, now) if not source or row['source'] == source]
        def prefix(value):
            return value.replace('!', '!!').replace('%', '!%').replace('_', '!_')+'%'
        def rows(kind, name_prefix):
            exact = self.pilot.platform.repo.exact
            sql = ('SELECT * FROM ext_entities WHERE %s=? AND %s=? AND %s=? '
                   'AND created>=? AND created<=? AND %s LIKE ? ESCAPE \'!\' '
                   'ORDER BY created DESC, id DESC LIMIT 201') % (
                       exact('tenant'),exact('kind'),exact('code'),exact('name'))
            data = self.pilot.platform.repo._q(sql, (tenant, 'pilot_'+kind, service, start, end, prefix(name_prefix)))
            return [self.pilot.platform._ent_view(row) for row in data]
        attempt_prefix = self.pilot.key(tenant, KIND, self.external(service, source))+':' if source else 'pilot-'
        sample_prefix = service+'/obs.'
        if source:
            sample_prefix += self.pilot.key(tenant, KIND, self.external(service, source))[6:30]+'/'
        attempts = rows('observation_attempt', attempt_prefix)
        samples = [row for row in rows('sample', sample_prefix) if row.get('source_ref')]
        return dict(service=service, generated=now, sources=sources,
                    attempts=sorted(attempts, key=lambda r:r['ts'], reverse=True)[:200],
                    samples=sorted(samples, key=lambda r:r['ts'], reverse=True)[:200],
                    truncated=len(samples)>200 or len(attempts)>200, **{'from':start, 'to':end})

    def tick(self, tenant):
        now = self.pilot.clock()
        due = [row for row in self.pilot.rows(tenant,KIND)
               if row['enabled'] and not row.get('task',{}).get('paused')
               and self.pilot.catalog.active(self.pilot.get(tenant,'service',row['service']))
               and row.get('task',{}).get('state')!='blocked'
               and now >= row.get('health',{}).get('next_due',0)]
        for row in sorted(due,key=lambda r:(r.get('health',{}).get('next_due',0),r['id']))[:2]:
            try:
                self.collect(tenant,row['service'],row['source'],now,'sre-observer')
            except ValueError as exc:
                from service.sre_catalog import CatalogError
                if not isinstance(exc,CatalogError) or exc.code!='service_archived':raise
