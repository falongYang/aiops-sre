"""Immutable count semantics and event-time target history, not release policy."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re
from bisect import bisect_right

from service.sre_catalog import CatalogError

BUILTINS=('availability','latency')
DAY=86400
SEMANTICS=('sli_kind','numerator','denominator','unit','threshold_ms')
CONFIG_FIELDS=('availability','latency','days','min_events','policy','primary','backup',
               'escalate_seconds','timezone','shifts','overrides')


class SLIs:
    def __init__(self,pilot):self.pilot=pilot

    @staticmethod
    def ref(row,field='version'):
        return {'id':row['id'],'version':row[field]}

    @staticmethod
    def checked_sli(value):
        from service.sre_pilot import identifier
        identifier(value)
        if value not in BUILTINS and not (value.startswith('custom.') and len(value)>7):
            raise ValueError('自定义SLI须使用custom.标识')
        return value

    def legacy_definition(self,tenant,service,sli):
        return dict(id=self.pilot.key(tenant,'sli_definition_revision',service+'/'+sli+'/0'),
                    service=service,sli=sli,kind=sli,sli_kind=sli,name=sli,definition_version=0,
                    numerator='successful requests' if sli=='availability' else 'latency-qualified requests',
                    denominator='valid requests',unit='request',threshold_ms=None,
                    effective_at=None,provenance='legacy_unspecified')

    def definitions(self,tenant,service):
        rows=self.pilot.rows(tenant,'sli_definition',service)
        by_sli={row['sli']:row for row in rows}
        for sli in BUILTINS:
            by_sli.setdefault(sli,self.legacy_definition(tenant,service,sli))
        return [dict(row,kind=row.get('sli_kind',row.get('kind')),definition_ref={
                    'id':self.pilot.key(tenant,'sli_definition_revision',service+'/'+sli+'/'+str(row['definition_version'])),
                    'version':row['definition_version']}) for sli,row in sorted(by_sli.items())]

    def definition_at(self,tenant,service,sli,at):
        rows=[r for r in self.pilot.rows(tenant,'sli_definition_revision',service)
              if r['sli']==sli and r['effective_at']<=at]
        if rows:return max(rows,key=lambda r:(r['effective_at'],r['definition_version']))
        return self.legacy_definition(tenant,service,sli) if sli in BUILTINS else None

    def resolve_definition(self,tenant,service,sli,reference):
        if not isinstance(reference,dict) or set(reference)!={'id','version'} or type(reference.get('version')) is not int:
            return None
        if sli in BUILTINS:
            legacy=self.legacy_definition(tenant,service,sli)
            if self.ref(legacy,'definition_version')==reference:return legacy
        return next((row for row in self.pilot.rows(tenant,'sli_definition_revision',service)
                     if row.get('sli')==sli and self.ref(row,'definition_version')==reference),None)

    def resolve_target(self,tenant,service,sli,reference):
        if not isinstance(reference,dict) or set(reference)!={'id','version'} or type(reference.get('version')) is not int:
            return None
        row=next((r for r in self.targets(tenant,service,sli) if self.ref(r)==reference),None)
        return row

    def known(self,tenant,service):
        return {row['sli'] for row in self.definitions(tenant,service)}

    def matches_current_definition(self,tenant,service,sli,samples):
        current=self.pilot.get(tenant,'sli_definition',service+'/'+sli)
        if current is None:return True
        signature=tuple(current.get(k) for k in SEMANTICS)
        revisions=self.pilot.rows(tenant,'sli_definition_revision',service)
        signatures={r['id']:tuple(r.get(k) for k in SEMANTICS) for r in revisions if r['sli']==sli}
        legacy=self.legacy_definition(tenant,service,sli)
        signatures[legacy['id']]=tuple(legacy.get(k) for k in SEMANTICS)
        for row in samples:
            if row['sli']!=sli:continue
            reference=row.get('definition_ref') or self.ref(legacy,'definition_version')
            if (not isinstance(reference,dict) or not isinstance(reference.get('id'),str)
                    or signatures.get(reference['id'])!=signature):return False
        return True

    def legacy_targets(self,tenant,service,sli):
        if sli not in BUILTINS:return []
        rows=[]
        for entry in sorted(service.get('history',[]),key=lambda r:r['ts']):
            config=entry.get('configuration',{})
            if sli not in config or 'days' not in config or 'min_events' not in config:continue
            values=(config[sli],config['min_events'],config['days'])
            if rows and values==tuple(rows[-1][k] for k in ('target','min_events','window_days')):continue
            version=len(rows)+1
            rows.append(dict(id=self.pilot.key(tenant,'sli_target',service['code']+'/'+sli+'/'+str(version)),
                code=service['code'],service=service['code'],sli=sli,version=version,target=values[0],
                min_events=values[1],window_days=values[2],effective_at=entry['ts'],actor=entry.get('actor'),
                legacy_slo_version=entry.get('slo_version'),provenance='recorded_configuration',
                ambiguous=bool(rows and rows[-1]['effective_at']==entry['ts'])))
        return rows

    def targets(self,tenant,service,sli):
        if not service.get('sli_history_initialized'):
            return self.legacy_targets(tenant,service,sli)
        return sorted((r for r in self.pilot.rows(tenant,'sli_target',service['code']) if r['sli']==sli),
                      key=lambda r:(r['effective_at'],r['version']))

    def baseline(self,tenant,service,user):
        if service.get('sli_history_initialized'):return
        for sli in BUILTINS:
            for row in self.legacy_targets(tenant,service,sli):
                self.pilot.put(tenant,'sli_target',service['code']+'/'+sli+'/'+str(row['version']),
                               {k:v for k,v in row.items() if k!='id'},user)
        self.pilot.put(tenant,'service',service['code'],{'sli_history_initialized':True},user)

    def append_target(self,tenant,service,sli,values,now,user,reason,legacy=False):
        previous=self.targets(tenant,service,sli)
        if previous and now<=previous[-1]['effective_at'] and not legacy:
            raise CatalogError('target_effective_conflict','生效时刻须晚于上一版本')
        version=(previous[-1]['version'] if previous else 0)+1
        definition=self.definition_at(tenant,service['code'],sli,now)
        return self.pilot.put(tenant,'sli_target',service['code']+'/'+sli+'/'+str(version),
            dict(code=service['code'],service=service['code'],sli=sli,version=version,effective_at=now,
                 actor=user,reason=reason,definition_ref=self.ref(definition,'definition_version'),
                 ambiguous=bool(previous and now<=previous[-1]['effective_at']),**values),user)

    def sync_legacy(self,tenant,old,new,now,user):
        self.baseline(tenant,old or new,user)
        current=self.pilot.get(tenant,'service',new['code'])
        if old:
            for sli in BUILTINS:
                if any(old.get(k)!=new.get(k) for k in (sli,'days','min_events')):
                    self.append_target(tenant,current,sli,dict(target=new[sli],min_events=new['min_events'],
                        window_days=new['days']),now,user,'legacy_services_update',legacy=True)

    def bind(self,tenant,service,sli,at,provided=None):
        definition=self.definition_at(tenant,service,sli,at)
        if definition is None:raise ValueError('样本事件时刻没有已登记SLI定义')
        reference=self.ref(definition,'definition_version')
        if provided is not None and (not isinstance(provided,dict) or set(provided)!={'id','version'}
                or type(provided.get('version')) is not int or provided!=reference):
            raise ValueError('SLI定义引用与租户/服务/事件时刻不匹配')
        targets=self.targets(tenant,self.pilot.get(tenant,'service',service),sli)
        eligible=[r for r in targets if r['effective_at']<=at]
        selected=max(eligible,key=lambda r:(r['effective_at'],r['version'])) if eligible else None
        if selected and selected.get('ambiguous'):selected=None
        return dict(definition_ref=reference,target_ref=self.ref(selected) if selected else None,
                    target_unknown=selected is None)

    def define(self,tenant,service,payload,now,user):
        from service.sre_pilot import label,identifier,number
        allowed={'service','sli','kind','name','numerator','denominator','unit','threshold_ms',
                 'description','expected_version'}
        if set(payload)-allowed:raise ValueError('SLI定义含不支持字段')
        sli=self.checked_sli(payload.get('sli'))
        key=service['code']+'/'+sli
        old=self.pilot.get(tenant,'sli_definition',key)
        expected=payload.get('expected_version')
        if type(expected) is not int or expected!=(old or {}).get('definition_version',0):
            raise CatalogError('definition_version_conflict','SLI定义已变更，请刷新')
        if old is None and sli not in self.known(tenant,service['code']) and len(self.known(tenant,service['code']))>=16:
            raise ValueError('每服务最多16个SLI')
        kind=payload.get('kind')
        if kind!=(sli if sli in BUILTINS else 'custom_count'):raise ValueError('SLI类型与标识不匹配')
        data=dict(code=service['code'],service=service['code'],sli=sli,sli_kind=kind,
                  name=label(payload.get('name')),numerator=label(payload.get('numerator')),
                  denominator=label(payload.get('denominator')),unit=identifier(payload.get('unit')),
                  threshold_ms=None,description=label(payload.get('description')))
        if sli in BUILTINS and data['unit']!='request':raise ValueError('内置SLI单位必须为request')
        if kind=='custom_count' and data['unit'].lower() in (
                'percent','percentage','ratio','rate','second','seconds','millisecond','milliseconds','ms','s'):
            raise ValueError('自定义SLI单位必须为事件计数，不能为比率或时间')
        if kind=='latency':data['threshold_ms']=number(payload.get('threshold_ms'),.001,10**9)
        elif payload.get('threshold_ms') is not None:raise ValueError('只有延迟定义接受阈值')
        if old and any(old.get(k)!=data[k] for k in SEMANTICS):
            raise CatalogError('immutable_sli_semantics','分子/分母/单位/阈值改变须新SLI标识')
        if old and now<=old['effective_at']:raise CatalogError('definition_effective_conflict','定义生效时间冲突')
        data.update(definition_version=(old or {}).get('definition_version',0)+1,
                    effective_at=now,actor=user,provenance='explicit_definition')
        self.baseline(tenant,service,user)
        revision=self.pilot.put(tenant,'sli_definition_revision',key+'/'+str(data['definition_version']),data,user)
        self.pilot.put(tenant,'sli_definition',key,data,user)
        if old is None and sli in BUILTINS and any(
                data.get(k)!=self.legacy_definition(tenant,service['code'],sli).get(k) for k in SEMANTICS):
            # A newly explicit meaning cannot validate a permit issued for
            # legacy unspecified semantics, even if its target is unchanged.
            current=self.pilot.get(tenant,'service',service['code'])
            version=current.get('slo_version',1)+1
            history=current.get('history',[])+[dict(ts=now,actor=user,slo_version=version,
                policy_version=current.get('policy_version',1),
                configuration={k:current[k] for k in CONFIG_FIELDS})]
            self.pilot.put(tenant,'service',service['code'],dict(slo_version=version,effective_at=now,history=history),user)
        return dict(revision,kind=kind,definition_ref=self.ref(revision,'definition_version'))

    def publish(self,tenant,service,payload,now,user):
        from service.sre_pilot import identifier,label,number
        allowed={'service','sli','request_id','expected_version','target','min_events','window_days','reason'}
        if set(payload)-allowed:raise ValueError('目标发布含不支持字段')
        sli=self.checked_sli(payload.get('sli'))
        if sli not in self.known(tenant,service['code']):raise ValueError('请先登记SLI定义')
        request=identifier(payload.get('request_id'))
        reference=service['code']+'/'+sli+'/'+request
        previous=self.pilot.get(tenant,'sli_target_request',reference)
        if previous:
            if previous['request']!=payload:raise CatalogError('target_request_conflict','请求ID已用于不同载荷')
            return dict(self.pilot.get(tenant,'sli_target',previous['target_key']),replayed=True)
        self.baseline(tenant,service,user)
        service=self.pilot.get(tenant,'service',service['code'])
        targets=self.targets(tenant,service,sli)
        expected=payload.get('expected_version')
        if type(expected) is not int or expected!=(targets[-1]['version'] if targets else 0):
            raise CatalogError('target_version_conflict','目标版本已变化，请刷新')
        target=number(payload.get('target'),1,99.99999)
        minimum,days=payload.get('min_events'),payload.get('window_days')
        if type(minimum) is not int or not 1<=minimum<=1000000 or type(days) is not int or not 1<=days<=90:
            raise ValueError('无效样本下限或窗口')
        reason=label(payload.get('reason'))
        row=self.append_target(tenant,service,sli,dict(target=target,min_events=minimum,window_days=days),now,user,reason)
        changes={'slo_version':service.get('slo_version',1)+1,'effective_at':now}
        if sli in BUILTINS:
            changes.update({sli:target,'min_events':minimum,'days':days})
            if (service['min_events'],service['days'])!=(minimum,days):
                for other in BUILTINS:
                    if other!=sli:
                        self.append_target(tenant,service,other,dict(target=service[other],min_events=minimum,
                            window_days=days),now,user,reason)
        merged=dict(service,**changes)
        changes['history']=service.get('history',[])+[dict(ts=now,actor=user,slo_version=changes['slo_version'],
            policy_version=service.get('policy_version',1),configuration={k:merged[k] for k in CONFIG_FIELDS})]
        self.pilot.put(tenant,'service',service['code'],changes,user)
        self.pilot.put(tenant,'sli_target_request',reference,dict(code=service['code'],request=dict(payload),
            target_key=service['code']+'/'+sli+'/'+str(row['version'])),user)
        return row

    @staticmethod
    def window(payload,now):
        from service.sre_pilot import number
        raw=payload.get('as_of')
        if isinstance(raw,bool):raise ValueError('无效as_of')
        try:as_of=now if raw in (None,'') else number(float(raw),0,now)
        except (TypeError,ValueError):raise ValueError('无效as_of') from None
        mode=payload.get('window_mode') or 'rolling'
        if mode=='calendar_month' and not payload.get('timezone'):
            raise ValueError('日历月须显式提供IANA时区')
        zone_name=payload.get('timezone') or 'UTC'
        try:zone=ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError,TypeError,ValueError):raise ValueError('无效窗口时区') from None
        if mode=='rolling':
            raw=payload.get('days')
            raw=30 if raw in (None,'') else raw
            try:days=int(raw)
            except (TypeError,ValueError,OverflowError):raise ValueError('无效滚动窗口') from None
            if isinstance(raw,bool) or str(raw)!=str(days) or not 1<=days<=90:raise ValueError('窗口须为1–90整天')
            start,end=max(0,as_of-days*DAY),as_of
        elif mode=='calendar_month':
            value=payload.get('month') or datetime.fromtimestamp(as_of,zone).strftime('%Y-%m')
            if not isinstance(value,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}',value):raise ValueError('月份须为YYYY-MM')
            year,month=map(int,value.split('-'))
            if not 1970<=year<=9998 or not 1<=month<=12:raise ValueError('无效月份')
            start=datetime(year,month,1,tzinfo=zone).timestamp()
            end=datetime(year+(month==12),month%12+1,1,tzinfo=zone).timestamp()
            if start>as_of:raise ValueError('不能查询未来月份')
            end=min(end,as_of)
        else:raise ValueError('只支持rolling/calendar_month')
        return dict(window_mode=mode,timezone=zone_name,as_of=as_of,
                    **({'days':days} if mode=='rolling' else {'month':value}),**{'from':start,'to':end})

    def report(self,tenant,service,sli,start,end,now,draft=None):
        versions=self.targets(tenant,service,sli)
        definitions=sorted((r for r in self.pilot.rows(tenant,'sli_definition_revision',service['code']) if r['sli']==sli),
                           key=lambda r:(r['effective_at'],r['definition_version']))
        bounds=sorted({start,end,*[v['effective_at'] for v in [*versions,*definitions] if start<v['effective_at']<end]})
        samples=[r for r in self.pilot.rows(tenant,'sample',service['code'],start,end) if r['sli']==sli]
        grouped=[[] for _ in range(max(0,len(bounds)-1))]
        for sample in samples:
            index=bisect_right(bounds,sample['ts'])-1
            if 0<=index<len(grouped):grouped[index].append(sample)
        version_times=[v['effective_at'] for v in versions]
        definition_times=[v['effective_at'] for v in definitions]
        parts=[]
        signatures=[]
        for index,(left,right) in enumerate(zip(bounds,bounds[1:])):
            version_index=bisect_right(version_times,left)-1
            version=versions[version_index] if version_index>=0 else None
            rows=grouped[index]
            target=draft['target'] if draft else version['target'] if version else None
            if not draft and (version and version.get('ambiguous') or any(
                    r.get('target_ref') is not None and (not version or r['target_ref']!=self.ref(version)) for r in rows)):
                target=None
            minimum=draft['min_events'] if draft else version['min_events'] if version else None
            total=sum(r['total'] for r in rows);good=sum(r['good'] for r in rows)
            latest=max((r['ts'] for r in rows),default=None)
            quality=('missing' if not rows else 'zero_traffic' if not total else 'target_unknown' if target is None
                     else 'insufficient' if minimum is None or total<minimum else 'stale' if end-latest>900 else 'fresh')
            budget=total*(1-target/100) if target is not None else None
            definition_index=bisect_right(definition_times,left)-1
            definition=definitions[definition_index] if definition_index>=0 else (
                self.legacy_definition(tenant,service['code'],sli) if sli in BUILTINS else None)
            if rows:
                signatures.append(tuple(definition.get(k) for k in SEMANTICS) if definition else None)
            parts.append(dict(target=target,target_ref=self.ref(version) if version and not draft else None,
                definition_ref=self.ref(definition,'definition_version') if definition else None,
                unit=definition['unit'] if definition else None,min_events=minimum,total=total,good=good,
                bad=total-good,bad_events=total-good,budget_events=budget,quality=quality,sample_count=len(rows),
                actual=100*good/total if total and minimum is not None and total>=minimum else None,
                remaining=100*(1-(total-good)/budget) if budget and minimum is not None and total>=minimum else None,
                latest_sample=latest,**{'from':left,'to':right}))
        observed=[p for p in parts if p['sample_count']]
        total=sum(p['total'] for p in observed);good=sum(p['good'] for p in observed)
        unknown=any(p['target'] is None for p in observed)
        budgets=[p['budget_events'] for p in observed]
        comparable=len(set(signatures))<=1 and None not in signatures
        budget=None if unknown or not comparable else sum(budgets)
        versions_used={str(p['target_ref']) for p in observed}
        mixed=not draft and len(versions_used)>1
        latest=max((p['latest_sample'] for p in observed),default=None)
        insufficient=any(p['min_events'] is not None and p['total']<p['min_events'] for p in observed if p['total'])
        quality=('missing' if not observed else 'zero_traffic' if not total else 'definition_mismatch' if not comparable else 'target_unknown' if unknown
                 else 'insufficient' if insufficient else 'stale' if end-latest>900 else 'fresh')
        summary=dict(total=total,good=good,bad=total-good,bad_events=total-good,
            target=draft['target'] if draft else observed[0]['target'] if observed and not mixed else None,
            actual=100*good/total if total and not unknown and not insufficient and comparable else None,budget_events=budget,
            remaining=100*(1-(total-good)/budget) if budget and not insufficient else None,
            quality=quality,sample_count=len(samples),latest_sample=latest)
        return dict(service=service['code'],sli=sli,segments=parts,summary=summary,mixed_targets=mixed,definitions_comparable=comparable,
                    interval='[start,end)',configuration_basis='counterfactual' if draft else 'event_time_versions',
                    qualification='facts_only',source_quality_basis='historical_unknown',counterfactual=bool(draft))

    def handle(self,method,action,tenant,user,payload,now):
        from service.sre_pilot import identifier,number
        service_code=identifier(payload.get('service'))
        with self.pilot.lock:
            service=self.pilot.get(tenant,'service',service_code)
            if service is None:raise CatalogError('service_not_found','服务不存在',404)
            if action=='sli_definitions' and method=='GET':
                definitions=self.definitions(tenant,service_code)
                requested=payload.get('sli')
                if requested in (None,''):return {'definitions':definitions}
                self.checked_sli(requested)
                if requested not in self.known(tenant,service_code):raise ValueError('SLI未登记')
                limit,cursor=self.pagination(payload)
                revisions=sorted((r for r in self.pilot.rows(tenant,'sli_definition_revision',service_code)
                                  if r['sli']==requested and r['definition_version']>cursor),
                                 key=lambda r:r['definition_version'])
                return dict(definitions=[r for r in definitions if r['sli']==requested],
                            revisions=[dict(r,kind=r['sli_kind'],definition_ref=self.ref(r,'definition_version')) for r in revisions[:limit]],
                            legacy_definition=self.legacy_definition(tenant,service_code,requested) if requested in BUILTINS else None,
                            next_cursor=revisions[limit-1]['definition_version'] if len(revisions)>limit else None)
            if method=='POST' and action in ('sli_definition','sli_target'):
                self.pilot.catalog.require_active(tenant,service_code)
                with self.pilot.platform.repo.transaction():
                    return self.define(tenant,service,payload,now,user) if action=='sli_definition' else self.publish(tenant,service,payload,now,user)
            sli=self.checked_sli(payload.get('sli'))
            if sli not in self.known(tenant,service_code):raise ValueError('SLI未登记')
            if action=='sli_versions' and method=='GET':
                versions=self.targets(tenant,service,sli)
                limit,cursor=self.pagination(payload)
                result=[dict(v,effective_to=versions[i+1]['effective_at'] if i+1<len(versions) else None)
                        for i,v in enumerate(versions) if v['version']>cursor]
                return {'versions':result[:limit],'next_cursor':result[limit-1]['version'] if len(result)>limit else None}
            if not (action=='sli_history' and method=='GET' or action=='sli_preview' and method=='POST'):
                raise ValueError('不支持的SLI操作')
            window=self.window(payload,now)
            draft=None
            if action=='sli_preview':
                minimum=payload.get('min_events',service['min_events'])
                if type(minimum) is not int or not 1<=minimum<=1000000:raise ValueError('无效样本下限')
                draft={'target':number(payload.get('target'),1,99.99999),'min_events':minimum}
            return dict(self.report(tenant,service,sli,window['from'],window['to'],now,draft),**window)

    @staticmethod
    def pagination(payload):
        result=[]
        for key,default in (('limit',100),('cursor',0)):
            raw=payload.get(key)
            raw=default if raw in (None,'') else raw
            try:value=int(raw)
            except (ValueError,TypeError,OverflowError):raise ValueError('无效版本分页') from None
            if isinstance(raw,bool) or str(raw)!=str(value):raise ValueError('无效版本分页')
            result.append(value)
        limit,cursor=result
        if not 1<=limit<=100 or cursor<0:raise ValueError('无效版本分页')
        return limit,cursor
