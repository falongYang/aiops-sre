"""Bounded persistent work for the existing single-process source collector."""
import math

DAY = 86400
MAX_JOB_BUCKETS = 100


class CollectionTasks:
    def __init__(self, pilot):
        self.pilot = pilot

    @staticmethod
    def state(row):
        return dict({'state':'waiting','paused':False,'generation':0,'run_id':0,'failure_count':0},
                    **row.get('task', {}))

    def job(self, tenant, row):
        reference = row.get('task', {}).get('backfill_id')
        return self.pilot.get(tenant,'observation_backfill',reference) if reference else None

    def public(self, tenant, row, now):
        task = self.state(row)
        task.update(service=row['service'],source=row['source'],
                    next_due=row.get('health',{}).get('next_due',0),
                    backfill=self.job(tenant,row))
        if task['backfill'] and task['backfill'].get('service_ref'):
            job=dict(task['backfill'])
            job['service_ref']={k:job['service_ref'].get(k) for k in ('id','code','catalog_revision')}
            task['backfill']=job
        if not row['enabled']:
            task['state']='disabled'
        elif task['paused']:
            task['state']='paused'
        elif task['state']=='running' and now >= task['next_due']:
            task.update(state='waiting',reason='run_due_recheck')
        elif task['state'] not in ('running','blocked') and task['failure_count'] and now<task['next_due']:
            task['state']='backoff'
        if not self.pilot.catalog.active(self.pilot.get(tenant,'service',row['service'])):
            task.update(state='archived',reason='service_archived')
        return task

    def handle(self, action, tenant, service, payload, now, user):
        from service.sre_pilot import identifier
        if action=='observation_tasks':
            if any(value not in (None,'') for key,value in payload.items() if key!='service'):
                raise ValueError('任务查询只接受service')
            return {'tasks':[self.public(tenant,row,now)
                             for row in self.pilot.rows(tenant,'observation_source',service)]}
        allowed = ({'service','source','operation'} if action=='observation_control'
                   else {'service','source','event_id','from','to'})
        if set(payload)-allowed:
            raise ValueError('任务请求包含不允许字段')
        source = identifier(payload.get('source'))
        external = service+'/'+source
        with self.pilot.lock, self.pilot.platform.repo.transaction():
            self.pilot.catalog.require_active(tenant,service)
            row = self.pilot.get(tenant,'observation_source',external)
            if row is None:
                raise ValueError('观测来源不存在')
            task = self.state(row)
            job = self.job(tenant,row)
            if action=='observation_control':
                operation = payload.get('operation')
                if operation not in ('pause','resume','cancel_backfill'):
                    raise ValueError('只支持pause/resume/cancel_backfill')
                if operation=='cancel_backfill':
                    if job and job['status'] not in ('completed','cancelled'):
                        self.pilot.put(tenant,'observation_backfill',task['backfill_id'],
                                       {'status':'cancelled','finished_at':now},user)
                    task.pop('backfill_id',None)
                else:
                    task['paused'] = operation=='pause'
                task.update(generation=task['generation']+1,
                            state='paused' if task['paused'] else 'waiting',reason='')
                saved = self.pilot.put(tenant,'observation_source',external,{'task':task},user)
                return self.public(tenant,saved,now)
            event = identifier(payload.get('event_id'))
            reference = external+'/'+event
            start,end = payload.get('from'),payload.get('to')
            step = row['step_seconds']
            latest = math.floor((now-row.get('settle_seconds',0))/step)*step
            if (type(start) is not int or type(end) is not int or start<0 or start>end
                    or start%step or end%step or start<now-90*DAY or end>latest
                    or (end-start)//step+1>MAX_JOB_BUCKETS):
                raise ValueError('补采须为保留窗口内已结算的对齐范围，最多100桶')
            previous = self.pilot.get(tenant,'observation_backfill',reference)
            if previous:
                if previous['from']!=start or previous['to']!=end:
                    raise ValueError('补采请求ID已用于不同范围')
                return previous
            if job and job['status'] not in ('completed','cancelled'):
                raise ValueError('已有活动补采，须完成或取消后重试')
            if not row['enabled']:
                raise ValueError('来源禁用，不能登记补采')
            job = self.pilot.put(tenant,'observation_backfill',reference,
                dict(code=service,service=service,source=source,event_id=event,
                     status='pending',cursor=None,created_at=now,actor=user,
                     **{'from':start,'to':end}),user)
            task.update(backfill_id=reference,generation=task['generation']+1,
                        state='paused' if task['paused'] else 'waiting',reason='')
            self.pilot.put(tenant,'observation_source',external,{'task':task},user)
            return job

    def window(self, tenant, row, now, max_buckets):
        self.pilot.catalog.require_active(tenant,row['service'])
        step = row['step_seconds']
        end = int((now-row.get('settle_seconds',0))//step)*step
        cutoff = max(0,math.ceil((now-90*DAY)/step)*step)
        job = self.job(tenant,row)
        if job and job['status']=='blocked':
            raise ValueError('history_gap')
        if job and job['status'] not in ('completed','cancelled','blocked'):
            start = job['from'] if job['cursor'] is None else job['cursor']+step
            end = min(end,job['to'])
            if start<cutoff:
                raise ValueError('history_gap')
        else:
            job = None
            cursor = row.get('cursor')
            if cursor is not None and cursor+step<cutoff:
                raise ValueError('history_gap')
            start = max(cutoff,cursor-step) if cursor is not None else max(cutoff,end-4*step)
        if start>end:
            raise ValueError('history_gap')
        return start,min(end,start+(max_buckets-1)*step),job

    def block(self, tenant, row, now, user):
        task = self.state(row)
        task.update(state='blocked',reason='history_gap')
        job = self.job(tenant,row)
        if job and job['status'] not in ('completed','cancelled'):
            self.pilot.put(tenant,'observation_backfill',task['backfill_id'],{'status':'blocked'},user)
        health = dict(row.get('health',{}),status='degraded',reason='history_gap',errors=['history_gap'])
        return self.pilot.put(tenant,'observation_source',row['service']+'/'+row['source'],
                              {'task':task,'health':health},user)

    def validate_commit(self, tenant, row, task):
        self.pilot.catalog.require_active(tenant,row['service'])
        current = self.pilot.get(tenant,'observation_source',row['service']+'/'+row['source'])
        state = self.state(current)
        if state['paused'] or state['generation']!=task['generation'] or state['run_id']!=task['run_id']:
            raise ValueError('采集任务已暂停或变更，拒绝旧运行结果')

    def finish(self, tenant, task, job, end, complete, now, user):
        task = dict(task)
        failures = 0 if complete else task['failure_count']+1
        task.update(state='waiting' if complete else 'backoff',failure_count=failures,reason='')
        if job:
            changes = {'status':'pending'}
            if complete:
                changes['cursor']=end
                if end>=job['to']:
                    changes.update(status='completed',finished_at=now)
            self.pilot.put(tenant,'observation_backfill',task['backfill_id'],changes,user)
        return task
