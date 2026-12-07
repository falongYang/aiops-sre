"""Immutable redacted alert facts, deterministic grouping and notification decisions."""
import base64
import copy
import hashlib
import itertools
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from service.sre_catalog import CatalogError


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def digest(value):return hashlib.sha256(canonical(value).encode()).hexdigest()


class Alerts:
    def __init__(self,pilot):self.pilot=pilot

    @staticmethod
    def clean_payload(payload):
        if not isinstance(payload,dict):raise ValueError('payload须为对象')
        try:raw=canonical(payload).encode('utf-8')
        except (TypeError,ValueError,RecursionError,UnicodeError):raise ValueError('payload须为有效JSON') from None
        if len(raw)>16384:raise ValueError('原始payload不得超过16KiB')
        redacted=[]
        def walk(value,path='',depth=0):
            if depth>20:raise ValueError('payload嵌套不得超过20层')
            if isinstance(value,dict):
                result={}
                for key,item in value.items():
                    if not isinstance(key,str):raise ValueError('payload键须为文本')
                    pointer=path+'/'+key.replace('~','~0').replace('/','~1')
                    normalized=re.sub('[^a-z0-9]','',key.lower())
                    if any(word in normalized for word in ('token','password','secret','authorization','cookie','apikey','credential')):
                        result[key]='[REDACTED]';redacted.append(pointer)
                    else:result[key]=walk(item,pointer,depth+1)
                return result
            if isinstance(value,list):return [walk(item,path+'/'+str(i),depth+1) for i,item in enumerate(value)]
            return value
        return walk(payload),sorted(redacted)

    def external(self,tenant,service,payload,now):
        from service.sre_pilot import identifier,number
        allowed={'service','source','event_id','occurred_at','rule_key','basis_identity','status','quality','severity','payload'}
        if set(payload)!=allowed:raise ValueError('外部事件字段不完整或包含服务端保留字段')
        source=identifier(payload['source']);identifier(payload['event_id']);identifier(payload['rule_key'])
        if source.lower().startswith(('internal.','native.','obs.')):raise ValueError('内部producer命名空间禁止外部使用')
        number(payload['occurred_at'],max(0,now-90*86400),now)
        basis=payload['basis_identity']
        if not isinstance(basis,dict):raise ValueError('basis_identity须为对象')
        if basis.get('kind')=='single_sli' and set(basis)=={'kind','sli'}:self.pilot.slis.checked_sli(basis['sli'])
        elif not (basis=={'kind':'slo_policy'}):raise ValueError('basis_identity无效')
        status,quality,severity=(payload[k] for k in ('status','quality','severity'))
        valid=((status=='firing' and quality=='fresh' and severity in ('page','ticket')) or
               (status=='resolved' and quality=='fresh' and severity is None) or
               (status=='unknown' and quality=='unknown' and severity is None))
        if not valid:raise ValueError('status/quality/severity组合无效')
        cleaned,fields=self.clean_payload(payload['payload'])
        return dict(copy.deepcopy(payload),payload=cleaned,redacted_fields=fields,
                    producer_namespace='external:'+source,producer_kind='external_import')

    @staticmethod
    def fingerprint(tenant,service,event):
        return digest(['v1',tenant,service,event['producer_namespace'],event['basis_identity'],event['rule_key']])

    @staticmethod
    def project(rows):
        rows=sorted(rows,key=lambda r:(r['occurred_at'],r['id']))
        last=rows[-1];active=False;episode=0;observed='unknown';quality='unknown';start=None;reasons=[]
        for at,events in itertools.groupby(rows,key=lambda r:r['occurred_at']):
            events=list(events);states={(p['status'],p['quality']) for p in events}
            if len(states)>1:
                # A conflicting clear cannot unlock a possibly firing cycle.
                if any(p['status']=='firing' for p in events):
                    if not active:episode+=1;start=at
                    active=True;observed='firing'
                quality='unknown';reasons=['event_time_conflict'];continue
            status,quality=next(iter(states));reasons=[]
            if status=='unknown':quality='unknown';reasons=['quality_unknown'];continue
            if status=='firing':
                if not active:episode+=1;start=at
                active=True;observed='firing'
            else:active=False;observed='resolved'
        return dict(code=last['service'],service=last['service'],fingerprint=last['fingerprint'],
            producer_namespace=last['producer_namespace'],producer_kind=last['producer_kind'],
            basis_identity=last['basis_identity'],rule_key=last['rule_key'],observed_state=observed,quality=quality,
            active=active,episode=episode,episode_start=start,event_count=len(rows),first_occurred_at=rows[0]['occurred_at'],
            last_occurred_at=last['occurred_at'],latest_event_ids=sorted(p['id'] for p in rows if p['occurred_at']==last['occurred_at']),
            incident_ref=last.get('incident_ref'),unknown_reasons=reasons)

    def ingest(self,tenant,service,event,now,user):
        key=service['code']+'/'+event['source']+'/'+event['event_id']
        previous=self.pilot.get(tenant,'alert_event',key)
        if previous:
            if previous['event']!=event:raise CatalogError('alert_event_conflict','告警事件ID已用于不同载荷')
            return dict(previous,replayed=True)
        fingerprint=self.fingerprint(tenant,service['code'],event)
        row=self.pilot.put(tenant,'alert_event',key,dict(copy.deepcopy(event),event=copy.deepcopy(event),
            code=service['code'],service=service['code'],ts=event['occurred_at'],created=event['occurred_at'],
            received_at=now,fingerprint=fingerprint,service_ref=self.pilot.catalog.reference(tenant,service['code'])),user)
        events=[r for r in self.pilot.rows(tenant,'alert_event',service['code']) if r['fingerprint']==fingerprint]
        group=self.pilot.put(tenant,'alert_group',fingerprint,self.project(events),user)
        if event['producer_kind']!='native' or not getattr(self.pilot,'_defer_alert_decisions',False):
            self.record_decision(tenant,service,group,now,user)
        return row

    def finalize_round(self,tenant,now,user):
        """Write final eligibility only after all native facts in this round exist."""
        with self.pilot.platform.repo.transaction():
            for service in sorted(self.pilot.rows(tenant,'service'),key=lambda s:s['code']):
                if not self.pilot.catalog.active(service):continue
                groups=self.pilot.rows(tenant,'alert_group',service['code'])
                for group in sorted(groups,key=lambda g:g['fingerprint']):
                    if group['producer_kind']=='native':self.record_decision(tenant,service,group,now,user)

    def decision(self,tenant,service,group,now):
        from service.sre_catalog import cycles
        reasons=[];warnings=[];dependencies=[];maintenance=[]
        if group['producer_kind']=='external_import':reasons.append('external_import_no_notification')
        if group['quality']!='fresh':reasons.append('local_quality_unknown')
        if not group['active']:reasons.append('not_firing')
        if not 0<=now-group['last_occurred_at']<=300:reasons.append('local_event_stale')
        if not self.rule_active(tenant,service,group,now):reasons.append('rule_not_current')
        if now<service.get('silence_until',0):reasons.append('legacy_silence_until')
        for window in self.maintenance_current(tenant,service['code'],now):
            if not window['cancelled'] and window['start']<=now<window['end']:
                maintenance.append({'id':window['id'],'revision':window['revision'],'maintenance':window['maintenance']})
        if maintenance:reasons.append('maintenance_window')
        try:
            services=self.pilot.catalog.all(tenant)
            if len(services)>1000:raise ValueError('dependency_graph_limit')
            graph=self.pilot.catalog.graph(services);ring,_=cycles(graph)
            by_code={s['code']:s for s in services}
            for upstream in sorted(service.get('dependencies',[])):
                target=by_code.get(upstream)
                if service['code'] in ring or upstream in ring:
                    warnings.append('dependency_cycle');continue
                if not self.pilot.catalog.active(target):warnings.append('dependency_missing_or_archived');continue
                groups=[g for g in self.pilot.rows(tenant,'alert_group',upstream) if g['producer_kind']=='native'
                        and self.rule_active(tenant,target,g,now) and g['quality']=='fresh' and 0<=now-g['last_occurred_at']<=300]
                if not groups:warnings.append('dependency_quality_unknown')
                for root in groups:
                    if root['active']:
                        dependencies.append(dict(upstream_service=upstream,upstream_fingerprint=root['fingerprint'],
                            upstream_episode=root['episode'],event_refs=root['latest_event_ids'],
                            association_key=digest(['v1',tenant,group['fingerprint'],root['fingerprint']]),
                            catalog_ref=self.pilot.catalog.reference(tenant,upstream)))
        except ValueError:warnings.append('dependency_graph_limit')
        if dependencies and not warnings:reasons.append('dependency_firing')
        return dict(fingerprint=group['fingerprint'],episode=group['episode'],event_refs=group['latest_event_ids'],
                    incident_ref=group.get('incident_ref'),notify_allowed=not reasons,reasons=reasons,
                    association_quality='unknown' if warnings else 'known',dependencies=dependencies,
                    maintenance_refs=maintenance,warnings=sorted(set(warnings)),algorithm_version=1,
                    catalog_ref=self.pilot.catalog.reference(tenant,service['code']),causality='unverified')

    def rule_active(self,tenant,service,group,now):
        namespace=group['producer_namespace']
        if namespace=='internal.burn':
            policy=self.pilot.burns.at(tenant,service['code'],now)
            if not policy:return False
            basis=policy['basis'];identity={'kind':'single_sli','sli':basis['sli']} if basis['kind']=='single_sli' else {'kind':'slo_policy'}
            return group['basis_identity']==identity and any(r['id']==group['rule_key'] for r in policy['rules'])
        if namespace=='internal.legacy':
            if self.pilot.burns.at(tenant,service['code'],now):return False
            return any(digest(rule)==group['rule_key'] for rule in service['policy'])
        return True

    def maintenance_current(self,tenant,service,now):
        latest={}
        for row in self.pilot.rows(tenant,'maintenance_window',service):
            if row['effective_at']<=now and (row['maintenance'] not in latest or row['revision']>latest[row['maintenance']]['revision']):
                latest[row['maintenance']]=row
        return sorted(latest.values(),key=lambda p:p['maintenance'])

    @staticmethod
    def local_timestamp(value,zone):
        try:
            if not isinstance(value,str):raise ValueError()
            parsed=datetime.fromisoformat(value)
            if parsed.tzinfo is None:raise ValueError()
            local=parsed.astimezone(zone)
            if local.replace(tzinfo=None)!=parsed.replace(tzinfo=None) or local.utcoffset()!=parsed.utcoffset():raise ValueError()
            return parsed.timestamp()
        except (ValueError,TypeError,OverflowError):raise ValueError('维护时间须为与IANA时区一致的带偏移ISO8601') from None

    def save_maintenance(self,tenant,service,payload,now,user,cancel=False):
        from service.sre_pilot import identifier,label
        allowed={'service','maintenance','expected_revision','request_id','reason'}
        if not cancel:allowed|={'timezone','start_local','end_local'}
        if set(payload)!=allowed:raise ValueError('维护字段无效')
        name=identifier(payload['maintenance']);request_id=identifier(payload['request_id'])
        key=service['code']+'/'+request_id
        request=dict(payload,operation='cancel' if cancel else 'save')
        previous=self.pilot.get(tenant,'maintenance_request',key)
        if previous:
            if previous['request']!=request:raise CatalogError('maintenance_request_conflict','维护请求ID冲突')
            return dict(self.pilot.get(tenant,'maintenance_window',previous['window_key']),replayed=True)
        rows=[r for r in self.pilot.rows(tenant,'maintenance_window',service['code']) if r['maintenance']==name]
        old=max(rows,key=lambda r:r['revision']) if rows else None
        expected=payload['expected_revision']
        if type(expected) is not int or expected!=(old['revision'] if old else 0):raise CatalogError('maintenance_revision_conflict','维护版本已变化')
        if old and now<=old['effective_at']:raise CatalogError('maintenance_effective_conflict','维护生效时刻须递增')
        if cancel:
            if not old:raise CatalogError('maintenance_not_found','维护窗口不存在',404)
            data={k:old[k] for k in ('timezone','start_local','end_local','start','end')}
        else:
            try:zone=ZoneInfo(payload['timezone'])
            except (ValueError,TypeError,KeyError):raise ValueError('无效IANA时区') from None
            start,end=(self.local_timestamp(payload[k],zone) for k in ('start_local','end_local'))
            if not 0<end-start<=30*86400 or end<=now:raise ValueError('维护须晚于当前结束且持续不超过30天')
            data={k:payload[k] for k in ('timezone','start_local','end_local')};data.update(start=start,end=end)
        external=service['code']+'/'+name+'/'+str(expected+1)
        row=self.pilot.put(tenant,'maintenance_window',external,dict(code=service['code'],service=service['code'],
            maintenance=name,revision=expected+1,effective_at=now,actor=user,reason=label(payload['reason']),cancelled=cancel,**data),user)
        self.pilot.put(tenant,'maintenance_request',key,dict(code=service['code'],request=request,window_key=external),user)
        return row

    def record_decision(self,tenant,service,group,now,user):
        decision=self.decision(tenant,service,group,now)
        previous=self.pilot.get(tenant,'alert_decision_state',group['fingerprint'])
        if previous and previous['decision']==decision:return decision
        sequence=(previous['sequence'] if previous else 0)+1
        self.pilot.put(tenant,'alert_decision',group['fingerprint']+'/'+str(sequence),dict(
            decision,code=service['code'],as_of=now,created=now,sequence=sequence),user)
        self.pilot.put(tenant,'alert_decision_state',group['fingerprint'],dict(code=service['code'],
            sequence=sequence,decision=decision),user)
        return decision

    def emit_burn(self,tenant,service,evaluation,evaluation_ref,incident_ref,now,user):
        policy=self.pilot.burns.at(tenant,service['code'],now)
        if not policy:return
        basis=policy['basis'];identity={'kind':'single_sli','sli':basis['sli']} if basis['kind']=='single_sli' else {'kind':'slo_policy'}
        rules=evaluation.get('rules') or policy['rules']
        for rule in rules:
            known=evaluation['quality']=='fresh'
            status='unknown' if not known else 'firing' if rule.get('matched') else 'resolved'
            payload=dict(evaluation_ref=evaluation_ref,policy_ref=self.pilot.burns.ref(policy),
                         rule_key=rule['id'],decision=evaluation['decision'],unknown_reasons=evaluation['unknown_reasons'])
            event=dict(source='internal.burn',event_id=digest([evaluation_ref,rule['id']]),occurred_at=now,
                rule_key=rule['id'],basis_identity=identity,status=status,quality='fresh' if known else 'unknown',
                severity=rule['severity'] if status=='firing' else None,payload=payload,redacted_fields=[],
                producer_namespace='internal.burn',producer_kind='native',incident_ref=incident_ref)
            self.ingest(tenant,service,event,now,user)

    def emit_legacy(self,tenant,service,sli,result,incident,now,user):
        for rule in result['policy']:
            known=result['quality']=='fresh'
            hit=known and all(result['windows'][k]['burn'] is not None and result['windows'][k]['burn']>=rule['threshold']
                              for k in (rule['short'],rule['long']))
            status='unknown' if not known else 'firing' if hit else 'resolved'
            payload=dict(rule=rule,windows={k:result['windows'][k] for k in (rule['short'],rule['long'])},
                         policy_version=service.get('policy_version'),quality=result['quality'])
            event=dict(source='internal.legacy',event_id=digest([service['code'],sli,now,payload]),occurred_at=now,
                rule_key=digest(rule),basis_identity={'kind':'single_sli','sli':sli},status=status,
                quality='fresh' if known else 'unknown',severity=rule['severity'] if hit else None,
                payload=payload,redacted_fields=[],producer_namespace='internal.legacy',producer_kind='native',
                incident_ref=incident['ref'] if incident else None)
            self.ingest(tenant,service,event,now,user)

    def allow_notification(self,tenant,service,incident,now,user):
        groups=[g for g in self.pilot.rows(tenant,'alert_group',service['code'])
                if g['producer_kind']=='native' and g.get('incident_ref')==incident['ref']]
        if not groups:return True  # historical incidents without migrated facts keep their old contract
        with self.pilot.platform.repo.transaction():
            decisions=[self.record_decision(tenant,service,g,now,user) for g in groups]
        return any(d['notify_allowed'] for d in decisions)

    def listing(self,tenant,service,kind,payload):
        from service.sre_pilot import number
        try:limit=int(payload.get('limit') or 50)
        except (ValueError,TypeError,OverflowError):raise ValueError('limit须为1–100') from None
        if not 1<=limit<=100:raise ValueError('limit须为1–100')
        field={'alert_event':'occurred_at','alert_group':'last_occurred_at','alert_decision':'as_of','maintenance_window':'effective_at'}[kind]
        rows=self.pilot.rows(tenant,kind,service['code'])
        if payload.get('fingerprint'):rows=[r for r in rows if r.get('fingerprint')==payload['fingerprint']]
        for key in ('from','to'):
            if payload.get(key) not in (None,''):
                try:value=float(payload[key])
                except (TypeError,ValueError):raise ValueError('无效时间范围') from None
                number(value,0,self.pilot.clock())
                rows=[r for r in rows if (r[field]>=value if key=='from' else r[field]<value)]
        rows.sort(key=lambda r:(r[field],r['id']))
        cursor=payload.get('cursor')
        if cursor:
            try:
                if len(cursor)>256:raise ValueError()
                after=json.loads(base64.urlsafe_b64decode(cursor.encode()))
                if not isinstance(after,list) or len(after)!=2 or type(after[0]) not in (int,float) or not isinstance(after[1],str):raise ValueError()
            except (ValueError,TypeError,UnicodeError):raise ValueError('无效分页游标') from None
            rows=[r for r in rows if (r[field],r['id'])>tuple(after)]
        more=len(rows)>limit;selected=rows[:limit]
        next_cursor=base64.urlsafe_b64encode(canonical([selected[-1][field],selected[-1]['id']]).encode()).decode() if more else None
        return selected,next_cursor

    def handle(self,method,action,tenant,user,payload,now):
        from service.sre_pilot import identifier
        code=identifier(payload.get('service'))
        with self.pilot.lock:
            service=self.pilot.get(tenant,'service',code)
            if not service:raise CatalogError('service_not_found','服务不存在',404)
            names={'alert_events':('alert_event','events'),'alert_groups':('alert_group','groups'),
                   'alert_decisions':('alert_decision','decisions'),'maintenance_windows':('maintenance_window','windows')}
            if method=='GET' and action in names:
                kind,key=names[action];rows,cursor=self.listing(tenant,service,kind,payload)
                return {key:rows,'next_cursor':cursor}
            if method=='POST' and action=='alert_event':
                self.pilot.catalog.require_active(tenant,code)
                event=self.external(tenant,service,payload,now)
                with self.pilot.platform.repo.transaction():return self.ingest(tenant,service,event,now,user)
            if method=='POST' and action in ('maintenance_window','maintenance_cancel'):
                if action=='maintenance_window':self.pilot.catalog.require_active(tenant,code)
                with self.pilot.platform.repo.transaction():
                    return self.save_maintenance(tenant,service,payload,now,user,action=='maintenance_cancel')
            if method=='POST' and action=='alert_noise_preview':
                if set(payload)=={'service','fingerprint'}:
                    group=self.pilot.get(tenant,'alert_group',payload['fingerprint'])
                    if not group or group['service']!=code:raise CatalogError('alert_group_not_found','告警组不存在',404)
                elif set(payload)=={'service','event'}:
                    if not isinstance(payload['event'],dict):raise ValueError('预览event须为对象')
                    if 'service' in payload['event'] and payload['event']['service']!=code:raise ValueError('预览服务不匹配')
                    event=self.external(tenant,service,dict(payload['event'],service=code),now)
                    event=dict(event,id='preview',service=code,fingerprint=self.fingerprint(tenant,code,event))
                    rows=[r for r in self.pilot.rows(tenant,'alert_event',code) if r['fingerprint']==event['fingerprint']]
                    group=self.project([*rows,event])
                else:raise ValueError('预览须明确fingerprint或event')
                return dict(counterfactual=True,group=group,decision=self.decision(tenant,service,group,now))
            raise ValueError('未知告警降噪操作')
