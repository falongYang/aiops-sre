"""Explicit compatible multi-SLI budget policies and event-time history."""
import math

from service.sre_catalog import CatalogError


class Budgets:
    def __init__(self,pilot):self.pilot=pilot

    @staticmethod
    def compatible(definitions):
        signatures={(d.get('unit'),d.get('denominator')) for d in definitions}
        return len(signatures)==1 and all(next(iter(signatures)))

    @staticmethod
    def combine(reports,weights):
        if not isinstance(reports,list) or not isinstance(weights,list) or len(reports)<2 or len(reports)!=len(weights):
            raise ValueError('组合至少需要两个SLI及逐项显式权重')
        checked=[]
        for report,weight in zip(reports,weights):
            if type(weight) not in (int,float) or not math.isfinite(weight) or weight<=0:
                raise ValueError('权重必须为有限正数')
            summary=report.get('summary',report)
            checked.append((report,float(weight),summary))
        identifiers=[report.get('sli') for report,_,_ in checked]
        if any(not isinstance(sli,str) for sli in identifiers) or len(set(identifiers))!=len(identifiers):
            raise ValueError('组合SLI必须有效且不可重复')
        members=[{'sli':r['sli'],'weight':w} for r,w,_ in checked]
        total_weight=sum(w for _,w,_ in checked)
        if not math.isfinite(total_weight) or total_weight<=0:
            raise ValueError('组合权重和无效')
        for member in members:member['normalized_weight']=member['weight']/total_weight
        unknown=[];burn=0.0
        for report,_,summary in checked:
            if not report.get('definitions_comparable',False):unknown.append(report['sli']+':definition_mismatch')
            if report.get('mixed_targets'):unknown.append(report['sli']+':mixed_versions')
            if summary.get('quality')!='fresh':unknown.append(report['sli']+':'+str(summary.get('quality') or 'unknown'))
            budget=summary.get('budget_events')
            bad=summary.get('bad')
            if (type(budget) not in (int,float) or not math.isfinite(budget) or budget<=0
                    or type(bad) not in (int,float) or not math.isfinite(bad)):
                unknown.append(report['sli']+':zero_budget')
            else:
                burn+=(summary['bad']/budget)*(next(m['normalized_weight'] for m in members if m['sli']==report['sli']))
        quality='unknown' if unknown else 'fresh'
        return {'quality':quality,'burn_rate':burn if quality=='fresh' else None,
                'remaining_percent':100*(1-burn) if quality=='fresh' else None,
                'decision':'evaluate' if quality=='fresh' else 'hold',
                'unknown_reasons':list(dict.fromkeys(unknown)),
                'members':members,'formula':'weighted_error_budget_consumption'}

    @staticmethod
    def policy_rows(pilot,tenant,service):
        return sorted(pilot.rows(tenant,'slo_policy',service),key=lambda r:(r['effective_at'],r['revision']))

    @staticmethod
    def validate_window(window):
        if not isinstance(window,dict):raise ValueError('必须显式声明预算窗口')
        if window.get('mode')=='rolling':
            if set(window)!={'mode','days'} or type(window['days']) is not int or not 1<=window['days']<=90:
                raise ValueError('rolling窗口须为1–90整数天')
        elif window.get('mode')=='calendar_month':
            if set(window)!={'mode','timezone'}:raise ValueError('calendar_month须显式声明时区')
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(window['timezone'])
            except Exception:raise ValueError('无效IANA时区') from None
        else:raise ValueError('窗口仅支持rolling或calendar_month')

    def create(self,tenant,service,payload,now,user):
        from service.sre_sli import SEMANTICS
        from service.sre_pilot import identifier,label
        allowed={'service','expected_version','request_id','reason','window','members'}
        if set(payload)-allowed:raise ValueError('策略包含不支持字段')
        request_id=identifier(payload.get('request_id'));reason=label(payload.get('reason'))
        members=payload.get('members')
        if not isinstance(members,list) or len(members)<2 or len(members)>16:
            raise ValueError('组合须显式包含2–16个SLI成员')
        checked=[];definitions=[];seen=set()
        for item in members:
            if not isinstance(item,dict) or set(item)!={'sli','definition_ref','target_ref','weight'}:
                raise ValueError('每个成员必须显式提交SLI、定义/目标版本及权重')
            sli=self.pilot.slis.checked_sli(item['sli'])
            if sli in seen:raise ValueError('SLI成员不能重复')
            seen.add(sli)
            rows=self.pilot.slis.definitions(tenant,service['code'])
            definition=next((d for d in rows if d['sli']==sli),None)
            if not definition or item['definition_ref']!=definition['definition_ref']:
                raise CatalogError('definition_version_conflict','SLI定义引用与当前版本不匹配')
            targets=self.pilot.slis.targets(tenant,service,sli)
            target=targets[-1] if targets else None
            if target is None or item['target_ref']!=self.pilot.slis.ref(target):
                raise CatalogError('target_version_conflict','SLI目标引用与当前版本不匹配')
            if type(item['weight']) not in (int,float) or not math.isfinite(item['weight']) or item['weight']<=0:
                raise ValueError('权重必须为有限正数')
            definitions.append(definition)
            checked.append({'sli':sli,'definition_ref':item['definition_ref'],
                'target_ref':item['target_ref'],'weight':float(item['weight'])})
        if not self.compatible(definitions):
            raise ValueError('SLI单位与分母语义须完全兼容')
        window=payload.get('window')
        self.validate_window(window)
        old=self.policy_rows(self.pilot,tenant,service['code'])
        request_key=service['code']+'/'+request_id
        previous=self.pilot.get(tenant,'slo_policy_request',request_key)
        if previous:
            if previous['request']!=payload:raise CatalogError('policy_request_conflict','策略请求ID已用于不同载荷')
            return dict(self.pilot.get(tenant,'slo_policy',previous['policy_key']),replayed=True)
        expected=payload.get('expected_version')
        if type(expected) is not int or expected!=(old[-1]['revision'] if old else 0):
            raise CatalogError('policy_version_conflict','组合策略版本已变化')
        revision=(old[-1]['revision'] if old else 0)+1
        row=self.pilot.put(tenant,'slo_policy',service['code']+'/'+str(revision),dict(
            code=service['code'],service=service['code'],revision=revision,effective_at=now,
            actor=user,reason=reason,window=window,members=checked,enabled=True),user)
        self.pilot.put(tenant,'slo_policy_request',request_key,dict(code=service['code'],request=dict(payload),
            policy_key=service['code']+'/'+str(revision)),user)
        return row

    def _report_policy(self,tenant,service,window,now,policy=None):
        if policy is None:
            eligible=[p for p in self.policy_rows(self.pilot,tenant,service['code']) if p['effective_at']<=window['as_of']]
            policy=eligible[-1] if eligible else None
        if not policy:
            return {'service':service['code'],'quality':'unknown','decision':'hold',
                    'unknown_reasons':['policy_unknown'],'members':[],'window':window,
                    'burn_rate':None,'remaining_percent':None}
        reports=[];weights=[];unknown=[]
        source_samples=[sample for sample in self.pilot.rows(tenant,'sample',service['code'],window['from'],window['to'])
                        if sample.get('source_ref')]
        collected=[sample['collected_at'] for sample in source_samples if sample.get('collected_at') is not None]
        # Attempts are collection-time evidence, not event-time facts. Late
        # collection may fall outside the event window, but never beyond as_of.
        attempts=self.pilot.rows(tenant,'observation_attempt',service['code'],min(collected),
                                math.nextafter(window['as_of'],math.inf)) if collected else []
        snapshots={}
        latest={}
        for attempt in attempts:
            key=(attempt.get('source'),attempt.get('source_version'))
            snapshots.setdefault((*key,attempt['ts']),[]).append(attempt.get('health') or {})
            if key not in latest or attempt['ts']>latest[key]['ts']:latest[key]=attempt
        current_sources=self.pilot.observations.list(tenant,service['code'],now) if window['as_of']==now else []
        for member in policy['members']:
            definition=self.pilot.slis.resolve_definition(tenant,service['code'],member['sli'],member['definition_ref'])
            if not definition:
                unknown.append(member['sli']+':definition_version_conflict')
                continue
            result=self.pilot.slis.report(tenant,service,member['sli'],window['from'],window['to'],now)
            if result['mixed_targets'] or not result['definitions_comparable']:
                unknown.append(member['sli']+':mixed_versions')
            target_refs={tuple(sorted(p['target_ref'].items())) for p in result['segments'] if p.get('total') and p.get('target_ref')}
            if self.pilot.slis.resolve_target(tenant,service,member['sli'],member['target_ref']) is None:
                unknown.append(member['sli']+':target_version_conflict')
            if target_refs and target_refs!={tuple(sorted(member['target_ref'].items()))}:
                unknown.append(member['sli']+':target_version_conflict')
            event_definitions={tuple(sorted(segment['definition_ref'].items())) for segment in result['segments']
                               if segment.get('sample_count') and segment.get('definition_ref')}
            if event_definitions and event_definitions!={tuple(sorted(member['definition_ref'].items()))}:
                unknown.append(member['sli']+':definition_version_conflict')
            for sample in source_samples:
                if sample['sli']!=member['sli']:continue
                key=(sample['source_ref'],sample.get('source_version'))
                evidence=snapshots.get((*key,sample.get('collected_at')),[])
                if not evidence:
                    unknown.append(member['sli']+':historical_source_health_unknown')
                    continue
                if (any(health.get('status')!='healthy' for health in evidence)
                        or (latest[key].get('health') or {}).get('status')!='healthy'):
                    unknown.append(member['sli']+':source_degraded')
            if any(member['sli'] in source['queries'] and source['health']['status']!='healthy'
                   for source in current_sources):
                unknown.append(member['sli']+':source_degraded')
            reports.append(result);weights.append(member['weight'])
        if unknown or len(reports)!=len(policy['members']):
            return {'service':service['code'],'policy_revision':policy['revision'],'quality':'unknown',
                    'decision':'hold','unknown_reasons':unknown or ['missing_member'],'members':reports,
                    'window':window,'mixed_versions':True,'burn_rate':None,'remaining_percent':None}
        combined=self.combine(reports,weights)
        return dict(combined,service=service['code'],policy_revision=policy['revision'],members=reports,
                    window=window,mixed_versions=False)

    def report(self,tenant,service,window,now):
        policies=self.policy_rows(self.pilot,tenant,service['code'])
        bounds=sorted({window['from'],window['to'],*[p['effective_at'] for p in policies
                     if window['from']<p['effective_at']<window['to']]})
        segments=[]
        for start,end in zip(bounds,bounds[1:]):
            policy=max((p for p in policies if p['effective_at']<=start),key=lambda p:p['revision'],default=None)
            if policy is None:
                segments.append({'from':start,'to':end,'quality':'unknown','decision':'hold',
                                 'unknown_reasons':['policy_unknown'],'burn_rate':None,'remaining_percent':None})
                continue
            subwindow=dict(window,**{'from':start,'to':end})
            part=self._report_policy(tenant,service,subwindow,now,policy)
            part['from']=start
            part['to']=end
            segments.append(part)
        if not segments:
            segments=[{'from':window['from'],'to':window['to'],'quality':'unknown','decision':'hold',
                       'unknown_reasons':['policy_unknown'],'burn_rate':None,'remaining_percent':None}]
        mixed=len({part.get('policy_revision') for part in segments})>1 or any(not part.get('policy_revision') for part in segments)
        unknown=[reason for part in segments for reason in part.get('unknown_reasons',[])]
        quality='unknown' if mixed or any(part['quality']!='fresh' for part in segments) else 'fresh'
        return dict(service=service['code'],quality=quality,decision='hold' if quality!='fresh' else 'evaluate',
                    burn_rate=None if quality!='fresh' else segments[-1]['burn_rate'],
                    remaining_percent=None if quality!='fresh' else segments[-1]['remaining_percent'],
                    unknown_reasons=list(dict.fromkeys(unknown+(['mixed_policy_versions'] if mixed else []))),
                    segments=segments,mixed_versions=mixed,policy_revision=segments[-1].get('policy_revision'),window=window,
                    formula='weighted_error_budget_consumption')

    def select_policy_window(self,tenant,service_code,payload,now,policy):
        """The stored policy defines its evaluation window; request fields are assertions only."""
        mode=policy['window']['mode']
        keys=('days',) if mode=='rolling' else ('timezone',)
        incompatible=('month',) if mode=='rolling' else ('days',)
        if any(payload.get(key) not in (None,'') for key in incompatible):
            raise CatalogError('policy_window_mismatch','查询窗口必须与所选策略窗口一致')
        for key in ('window_mode',*keys):
            if payload.get(key) in (None,''):continue
            expected=mode if key=='window_mode' else policy['window'].get(key)
            actual=payload[key]
            if key=='days':
                try:actual=int(actual)
                except (TypeError,ValueError,OverflowError):raise ValueError('窗口必须与已保存策略一致') from None
                if isinstance(payload[key],bool) or str(actual)!=str(payload[key]):raise ValueError('窗口须为整数天')
            if key in payload and actual != expected:
                raise CatalogError('policy_window_mismatch','查询窗口必须与所选策略窗口一致')
        definition={**policy['window'],'window_mode':mode,'as_of':payload.get('as_of')}
        if mode=='calendar_month':definition['month']=payload.get('month')
        return self.pilot.slis.window(definition,now)

    def handle(self,method,action,tenant,user,payload,now):
        from service.sre_pilot import identifier
        service_code=identifier(payload.get('service'))
        with self.pilot.lock:
            service=self.pilot.catalog.require_active(tenant,service_code)
            if action=='slo_policies' and method=='GET':
                history=payload.get('history')=='1'
                rows=self.policy_rows(self.pilot,tenant,service_code)
                return {'policies':rows if history else rows[-1:]}
            if action=='slo_policy' and method=='POST':
                with self.pilot.platform.repo.transaction():
                    return self.create(tenant,service,payload,now,user)
            if action in ('slo_policy_history','slo_policy_preview') and method in ('GET','POST'):
                if action=='slo_policy_preview':
                    policy=payload.get('policy')
                    if not isinstance(policy,dict):raise ValueError('预览必须提交完整组合policy')
                    self.validate_window(policy.get('window'))
                    members=policy.get('members')
                    if not isinstance(members,list) or not 2<=len(members)<=16:raise ValueError('预览须包含2–16个SLI成员')
                    definitions=[];seen=set();weight_sum=0.0
                    for member in members:
                        if not isinstance(member,dict) or set(member)!={'sli','definition_ref','target_ref','weight'}:
                            raise ValueError('每个成员必须显式提交SLI、定义/目标版本及权重')
                        sli=self.pilot.slis.checked_sli(member['sli'])
                        if sli in seen:raise ValueError('SLI成员不能重复')
                        seen.add(sli)
                        weight=member['weight']
                        if type(weight) not in (int,float) or not math.isfinite(weight) or weight<=0:
                            raise ValueError('权重必须为有限正数')
                        weight_sum+=weight
                        definition=self.pilot.slis.resolve_definition(tenant,service_code,member.get('sli'),member.get('definition_ref'))
                        if not definition:
                            raise CatalogError('definition_version_conflict','预览SLI定义版本不匹配')
                        target=self.pilot.slis.resolve_target(tenant,service,member['sli'],member.get('target_ref'))
                        if not target:raise CatalogError('target_version_conflict','预览目标版本不匹配')
                        definitions.append(definition)
                    if not math.isfinite(weight_sum):raise ValueError('组合权重和无效')
                    if not self.compatible(definitions):raise ValueError('SLI单位与分母语义须完全兼容')
                    draft=dict(policy,revision=None,effective_at=now)
                    window=self.select_policy_window(tenant,service_code,payload,now,draft)
                    report=self._report_policy(tenant,service,window,now,draft)
                    report.update(counterfactual=True,configuration_basis='draft_policy_preview')
                    return report
                policies=self.policy_rows(self.pilot,tenant,service_code)
                raw_as_of=payload.get('as_of')
                if raw_as_of in (None,''):raw_as_of=now
                if isinstance(raw_as_of,bool):raise ValueError('无效as_of')
                try:as_of=float(raw_as_of)
                except (ValueError,TypeError):raise ValueError('无效as_of') from None
                if not math.isfinite(as_of) or not 0<=as_of<=now:raise ValueError('无效as_of')
                policy=max((p for p in policies if p['effective_at']<=as_of),key=lambda p:p['revision'],default=None)
                if policy is None:
                    return {'service':service_code,'quality':'unknown','decision':'hold',
                            'unknown_reasons':['policy_unknown'],'segments':[],'window_as_of':as_of,
                            'burn_rate':None,'remaining_percent':None}
                window=self.select_policy_window(tenant,service_code,payload,now,policy)
                return self.report(tenant,service,window,now)
            raise ValueError('不支持的SLO组合操作')
