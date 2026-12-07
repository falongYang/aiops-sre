"""Append-only burn policies and side-effect-free event-time evaluation."""
import copy
import math
from fractions import Fraction

from service.sre_catalog import CatalogError

DAY=86400


class BurnPolicies:
    def __init__(self,pilot):self.pilot=pilot

    @staticmethod
    def ref(policy):return {'id':policy['id'],'revision':policy['revision']}

    def policies(self,tenant,service):
        return sorted(self.pilot.rows(tenant,'burn_policy',service),key=lambda p:(p['effective_at'],p['revision']))

    def at(self,tenant,service,at):
        return next((p for p in reversed(self.policies(tenant,service)) if p['effective_at']<=at),None)

    def validate(self,tenant,service,draft,at):
        from service.sre_pilot import identifier,number
        if not isinstance(draft,dict) or set(draft)!={'basis','rules'}:raise ValueError('须完整提交basis/rules')
        rules=draft['rules'];seen=set()
        if not isinstance(rules,list) or not 1<=len(rules)<=8:raise ValueError('须有1–8条燃尽规则')
        for rule in rules:
            if not isinstance(rule,dict) or set(rule)!={'id','short_seconds','long_seconds','threshold','severity'}:
                raise ValueError('燃尽规则字段不完整')
            key=identifier(rule['id'])
            if key in seen:raise ValueError('规则ID不能重复')
            seen.add(key)
            short,long=rule['short_seconds'],rule['long_seconds']
            if type(short) is not int or type(long) is not int or not 60<=short<long<=7*DAY:
                raise ValueError('燃尽窗口须为60–604800整数秒且短窗小于长窗')
            number(rule['threshold'],.01,100000)
            if rule['severity'] not in ('page','ticket'):raise ValueError('严重级别须为page/ticket')
        basis=draft['basis']
        if not isinstance(basis,dict):raise ValueError('预算依据须为对象')
        if basis.get('kind')=='single_sli':
            if set(basis)!={'kind','sli'}:raise ValueError('单SLI依据字段无效')
            sli=self.pilot.slis.checked_sli(basis['sli'])
            if sli not in self.pilot.slis.known(tenant,service['code']):raise ValueError('SLI未登记')
        elif basis.get('kind')=='slo_policy':
            if set(basis)-{'kind','policy_ref','window'} or 'policy_ref' not in basis:raise ValueError('组合依据字段无效')
            reference=basis['policy_ref']
            if not isinstance(reference,dict) or set(reference)!={'id','revision'} or type(reference['revision']) is not int:
                raise ValueError('组合引用须包含id/revision')
            policy=self.combo(tenant,service['code'],reference)
            if not policy or policy['effective_at']>at:raise CatalogError('basis_revision_conflict','组合版本不存在或尚未生效')
            if 'window' in basis and basis['window']!=policy['window']:
                raise CatalogError('policy_window_mismatch','组合窗口与引用版本不一致')
            basis=dict(basis,window=policy['window'])
        else:raise ValueError('预算依据须为single_sli/slo_policy')
        return copy.deepcopy(dict(basis=basis,rules=rules))

    def combo(self,tenant,service,reference):
        return next((p for p in self.pilot.budgets.policy_rows(self.pilot,tenant,service)
                     if self.ref(p)==reference),None)

    def publish(self,tenant,service,payload,now,user):
        from service.sre_pilot import identifier,label,WINDOWS
        allowed={'service','request_id','expected_revision','reason','basis','rules','provenance'}
        if set(payload)-allowed:raise ValueError('策略包含不支持字段')
        request_id=identifier(payload.get('request_id'));key=service['code']+'/'+request_id
        previous=self.pilot.get(tenant,'burn_policy_request',key)
        if previous:
            if previous['request']!=payload:raise CatalogError('burn_request_conflict','请求ID已用于不同载荷')
            return dict(self.pilot.get(tenant,'burn_policy',previous['policy_key']),replayed=True)
        old=self.policies(tenant,service['code']);expected=payload.get('expected_revision')
        if type(expected) is not int or expected!=(old[-1]['revision'] if old else 0):
            raise CatalogError('burn_revision_conflict','燃尽策略版本已变化')
        if old and now<=old[-1]['effective_at']:raise CatalogError('burn_effective_at_conflict','策略生效时刻须递增')
        if not old and any((not p.get('burn_engine')) and (p['state'] in ('open','acknowledged') or p.get('burn_active',True))
                           for p in self.pilot.incidents(tenant,service['code'])):
            raise CatalogError('legacy_incident_active','旧事故尚未完成恢复，不能切换引擎')
        draft=self.validate(tenant,service,{key:payload.get(key) for key in ('basis','rules')},now)
        if draft['basis']['kind']=='slo_policy':
            latest=self.pilot.budgets.policy_rows(self.pilot,tenant,service['code'])[-1]
            if self.ref(latest)!=draft['basis']['policy_ref']:raise CatalogError('basis_revision_conflict','仅可启用当前组合版本')
        provenance=payload.get('provenance','explicit_configuration')
        if provenance not in ('explicit_configuration','explicit_legacy_import'):raise ValueError('无效策略来源')
        if provenance=='explicit_legacy_import':
            legacy=[(WINDOWS[r['short']],WINDOWS[r['long']],r['threshold'],r['severity']) for r in service['policy']]
            actual=[(r['short_seconds'],r['long_seconds'],r['threshold'],r['severity']) for r in draft['rules']]
            if old or actual!=legacy or draft['basis']['kind']!='single_sli':raise ValueError('须显式完整导入旧规则')
        revision=expected+1;external=service['code']+'/'+str(revision)
        row=self.pilot.put(tenant,'burn_policy',external,dict(code=service['code'],service=service['code'],
            revision=revision,effective_at=now,actor=user,reason=label(payload.get('reason')),
            provenance=provenance,legacy_policy_version=service.get('policy_version'),**draft),user)
        self.pilot.put(tenant,'burn_policy_request',key,dict(code=service['code'],request=copy.deepcopy(payload),policy_key=external),user)
        return row

    @staticmethod
    def unknown(reason,**extra):
        return dict(quality='unknown',decision='hold',severity=None,unknown_reasons=[reason],burn_rate=None,**extra)

    def single_window(self,tenant,service,sli,start,end,now):
        slis=self.pilot.slis
        report=slis.report(tenant,service,sli,start,end,now)
        reasons=[];summary=report['summary']
        if summary['quality']!='fresh':reasons.append(summary['quality'])
        if report['mixed_targets'] or not report['definitions_comparable']:reasons.append('mixed_versions')
        versions={str(p.get('definition_ref')) for p in report['segments']}
        if len(versions)>1:reasons.append('mixed_definition_versions')
        if any(p['target_ref'] is None or p['definition_ref'] is None or p['definition_ref']['version']==0
               for p in report['segments']):reasons.append('configuration_history_unknown')
        target=next((p for p in reversed(slis.targets(tenant,service,sli)) if p['effective_at']<=end),None)
        definition=slis.definition_at(tenant,service['code'],sli,end)
        if target and any(p['target_ref']!=slis.ref(target) for p in report['segments']):
            reasons.append('target_version_conflict')
        if definition and any(p['definition_ref']!=slis.ref(definition,'definition_version') for p in report['segments']):
            reasons.append('definition_version_conflict')
        rows=[p for p in self.pilot.rows(tenant,'sample',service['code'],start,end) if p['sli']==sli and p.get('source_ref')]
        collected=[p['collected_at'] for p in rows if p.get('collected_at') is not None]
        attempts=self.pilot.rows(tenant,'observation_attempt',service['code'],min(collected),math.nextafter(end,math.inf)) if collected else []
        for sample in rows:
            related=[p for p in attempts if p.get('source')==sample['source_ref'] and p.get('source_version')==sample.get('source_version')]
            exact=[p for p in related if p['ts']==sample.get('collected_at')]
            if not exact:reasons.append('historical_source_health_unknown')
            elif any((p.get('health') or {}).get('status')!='healthy' for p in exact) or (
                    max(related,key=lambda p:p['ts']).get('health') or {}).get('status')!='healthy':reasons.append('source_degraded')
        if end==now and any(sli in source['queries'] and source['health']['status']!='healthy'
                           for source in self.pilot.observations.list(tenant,service['code'],now)):
            reasons.append('source_degraded')
        budget=summary['budget_events']
        if not budget or budget<=0:reasons.append('zero_budget')
        return dict(quality='unknown' if reasons else 'fresh',burn_rate=None if reasons else summary['bad']/budget,
                    unknown_reasons=list(dict.fromkeys(reasons)),members=[report],**{'from':start,'to':end})

    @staticmethod
    def exact_burn(result,combo):
        """Compare decimal targets/weights without rounding an exact threshold down."""
        weights={m['sli']:Fraction(str(m['weight'])) for m in combo['members']} if combo else None
        total_weight=Fraction(0);burn=Fraction(0)
        for member in result['members']:
            summary=member['summary'];weight=weights[member['sli']] if weights else Fraction(1)
            budget=summary['total']*(1-Fraction(str(summary['target']))/100)
            burn+=weight*summary['bad']/budget;total_weight+=weight
        return burn/total_weight

    def point(self,tenant,service,at,now,draft=None):
        policy=draft if draft is not None else self.at(tenant,service['code'],at)
        if not policy:return self.unknown('policy_history_unknown',at=at,policy_ref=None,rules=[])
        reference=None if draft is not None else self.ref(policy)
        basis=policy['basis'];combo=None
        if basis['kind']=='slo_policy':
            combo=self.combo(tenant,service['code'],basis['policy_ref'])
            current=next((p for p in reversed(self.pilot.budgets.policy_rows(self.pilot,tenant,service['code'])) if p['effective_at']<=at),None)
            if not combo or not current or self.ref(current)!=basis['policy_ref']:
                return self.unknown('basis_revision_conflict',at=at,policy_ref=reference,rules=[])
            if combo['window']!=basis['window']:return self.unknown('policy_window_mismatch',at=at,policy_ref=reference,rules=[])
            budget_window=self.pilot.budgets.select_policy_window(tenant,service['code'],{'as_of':at},now,combo)
        else:
            targets=[t for t in self.pilot.slis.targets(tenant,service,basis['sli']) if t['effective_at']<=at]
            if not targets:return self.unknown('target_history_unknown',at=at,policy_ref=reference,rules=[])
            target=targets[-1]
            if target.get('window_days') is None:return self.unknown('target_history_unknown',at=at,policy_ref=reference,rules=[])
            budget_window=self.pilot.slis.window({'days':target['window_days'],'as_of':at},now)
        evaluated=[];reasons=[];hits=[];cache={}
        for rule in policy['rules']:
            windows={};window_hits=[]
            for name in ('short','long'):
                seconds=rule[name+'_seconds'];start=at-seconds
                if start<budget_window['from']:
                    result=self.unknown('window_outside_budget_period')
                elif seconds in cache:result=cache[seconds]
                else:
                    if combo:
                        window=dict(budget_window,**{'from':start,'to':at})
                        result=self.pilot.budgets._report_policy(tenant,service,window,now,combo)
                        if start<combo['effective_at']:result=self.unknown('basis_history_unknown')
                    else:result=self.single_window(tenant,service,basis['sli'],start,at,now)
                    cache[seconds]=result
                rate=self.exact_burn(result,combo) if result['quality']=='fresh' else None
                if rate is not None:result=dict(result,burn_rate=float(rate))
                window_hits.append(rate is not None and rate>=Fraction(str(rule['threshold'])))
                windows[name]=dict(result,**{'from':start,'to':at})
                reasons.extend(result.get('unknown_reasons',[]))
                if result['quality']!='fresh' and not result.get('unknown_reasons'):reasons.append('window_unknown')
            hit=all(window_hits)
            if hit:hits.append(rule['severity'])
            evaluated.append(dict(rule,windows=windows,matched=hit))
        unknown=bool(reasons);severity=None if unknown else 'page' if 'page' in hits else 'ticket' if hits else None
        return dict(at=at,policy_ref=reference,basis=copy.deepcopy(basis),budget_window=budget_window,rules=evaluated,
                    quality='unknown' if unknown else 'fresh',severity=severity,
                    decision='hold' if unknown else 'breach' if severity else 'clear',unknown_reasons=list(dict.fromkeys(reasons)),
                    counterfactual=draft is not None,configuration_basis='draft_burn_policy' if draft is not None else 'event_time_versions')

    @staticmethod
    def replay_times(payload,now):
        def integer(key):
            raw=payload.get(key)
            try:value=int(raw)
            except (ValueError,TypeError,OverflowError):raise ValueError('回放须明确整数from/to/step_seconds') from None
            if isinstance(raw,bool) or str(value)!=str(raw):raise ValueError('回放时间须为整数')
            return value
        start,end,step=(integer(k) for k in ('from','to','step_seconds'))
        if not max(0,now-90*DAY)<=start<end<=now or not 60<=step<=DAY or (end-start+step-1)//step>200:
            raise ValueError('回放须在过去90天且最多200个评估点')
        return range(start,end,step)

    def replay(self,tenant,service,payload,now,simulate=False):
        times=self.replay_times(payload,now)
        draft=self.validate(tenant,service,payload.get('draft'),now) if simulate else None
        points=[];active={'baseline':False,'draft':False}
        for at in times:
            baseline=self.point(tenant,service,at,now)
            item=dict(at=at,baseline=baseline)
            if simulate:item['draft']=self.point(tenant,service,at,now,draft)
            for key in active:
                if key not in item:continue
                decision=item[key]['decision'];event=None
                if decision=='breach' and not active[key]:event='would_open';active[key]=True
                elif decision=='clear' and active[key]:event='would_resolve';active[key]=False
                item[key]['transition']=event
            item['changed']=None if baseline['decision']=='hold' or (simulate and item['draft']['decision']=='hold') else bool(simulate and (
                item['draft']['decision'],item['draft']['severity'])!=(baseline['decision'],baseline['severity']))
            points.append(item)
        diffs=[]
        if simulate:
            for reference in dict.fromkeys(str(p['baseline'].get('policy_ref')) for p in points):
                point=next(p for p in points if str(p['baseline'].get('policy_ref'))==reference)
                policy=self.at(tenant,service['code'],point['at'])
                if not policy:diffs.append({'baseline_ref':None,'quality':'unknown'});continue
                old={r['id']:r for r in policy['rules']};new={r['id']:r for r in draft['rules']}
                diffs.append(dict(baseline_ref=self.ref(policy),quality='known',basis_changed=policy['basis']!=draft['basis'],
                    added=sorted(new.keys()-old.keys()),removed=sorted(old.keys()-new.keys()),
                    modified=sorted(k for k in old.keys()&new.keys() if old[k]!=new[k])))
        bounds=sorted({times.start,times.stop,*[p['effective_at'] for p in self.policies(tenant,service['code'])
                                               if times.start<p['effective_at']<times.stop]})
        segments=[]
        for start,end in zip(bounds,bounds[1:]):
            policy=self.at(tenant,service['code'],start)
            segments.append(dict(policy_ref=self.ref(policy) if policy else None,
                                 **{'from':start,'to':end},configuration_basis='event_time_versions' if policy else 'history_unknown'))
        return dict(service=service['code'],counterfactual=True,execution_mode='simulation' if simulate else 'historical_replay',
                    interval='[start,end)',points=points,segments=segments,differences=diffs,service_lifecycle=service.get('lifecycle','active'))

    def execute(self,tenant,service,payload,now,user):
        from service.sre_pilot import identifier
        if set(payload)!={'service','source','event_id'}:raise ValueError('真实评估仅接受service/source/event_id')
        source=identifier(payload['source']);event=identifier(payload['event_id'])
        key=service['code']+'/'+source+'/'+event
        notify=None
        with self.pilot.lock,self.pilot.platform.repo.transaction():
            self.pilot.catalog.require_active(tenant,service['code'])
            previous=self.pilot.get(tenant,'burn_evaluation',key)
            if previous:
                if previous['request']!=payload:raise CatalogError('burn_evaluation_conflict','评估ID载荷冲突')
                return dict(previous['result'],replayed=True)
            evaluation=self.point(tenant,service,now,now)
            state=self.pilot.get(tenant,'burn_state',service['code']) or {'cycle':0,'burn_active':False}
            incident=self.pilot.get(tenant,'incident',state['incident_ref']) if state.get('incident_ref') else None
            if evaluation['decision']=='breach':
                if not state['burn_active']:
                    cycle=state['cycle']+1;reference=service['code']+':burn:'+str(cycle)
                    basis=evaluation['basis']
                    incident=self.pilot.put(tenant,'incident',reference,dict(
                        code=service['code'],service=service['code'],ref=reference,name=service['name']+' burn',
                        sli=basis['sli'] if basis['kind']=='single_sli' else 'slo_policy',
                        state='open',severity=evaluation['severity'],burn_active=True,burn_engine='versioned',
                        slo_version=service.get('slo_version',1),policy_version=service.get('policy_version',1),
                        trigger_snapshot=copy.deepcopy(evaluation),latest_evaluation=evaluation,
                        burn_policy_ref=evaluation['policy_ref'],policy=evaluation['rules'],windows=evaluation['rules'],
                        routing={k:service.get(k) for k in ('primary','backup','escalate_seconds','timezone','shifts','overrides','policy_version')},
                        timeline=[dict(state='open',ts=now,actor=user,source='burn_evaluation')],notifications=[],actions=[]),user)
                    state=dict(state,cycle=cycle,burn_active=True,incident_ref=reference)
                elif incident:
                    incident=self.pilot.put(tenant,'incident',incident['ref'],dict(
                        latest_evaluation=evaluation,severity=evaluation['severity']),user)
                if incident and incident['state']=='open':notify=incident
            elif evaluation['decision']=='clear' and state['burn_active']:
                state=dict(state,burn_active=False)
                if incident:
                    changes=dict(burn_active=False,recovered_at=now,latest_evaluation=evaluation)
                    if incident['state'] in ('open','acknowledged'):
                        changes.update(state='resolved',timeline=incident['timeline']+[
                            dict(state='resolved',ts=now,actor=user,source='burn_evaluation',note='燃尽恢复')])
                    incident=self.pilot.put(tenant,'incident',incident['ref'],changes,user)
            result=dict(evaluation=evaluation,incident_ref=state.get('incident_ref'),execution_mode='live_evaluation')
            self.pilot.put(tenant,'burn_state',service['code'],dict(code=service['code'],**{
                k:v for k,v in state.items() if k in ('cycle','burn_active','incident_ref')}),user)
            saved=self.pilot.put(tenant,'burn_evaluation',key,dict(code=service['code'],ts=now,created=now,
                service_ref=self.pilot.catalog.reference(tenant,service['code']),request=copy.deepcopy(payload),result=result),user)
            self.pilot.alerts.emit_burn(tenant,service,evaluation,saved['id'],state.get('incident_ref'),now,user)
        # Persisted incidents survive delivery failures; no network in a transaction.
        if notify:self.pilot.notify(tenant,service,notify,now,user)
        return result

    def assess(self,tenant,service,now,user):
        policy=self.at(tenant,service['code'],now)
        event='r'+str(policy['revision'])+':'+str(now)
        return self.execute(tenant,service,dict(service=service['code'],source='scheduler',event_id=event),now,user)

    def handle(self,method,action,tenant,user,payload,now):
        from service.sre_pilot import identifier
        code=identifier(payload.get('service'))
        with self.pilot.lock:
            service=self.pilot.get(tenant,'service',code)
            if not service:raise CatalogError('service_not_found','服务不存在',404)
            if action=='burn_evaluate' and method=='POST':return self.execute(tenant,service,payload,now,user)
            if action=='burn_policies' and method=='GET':
                rows=self.policies(tenant,code)
                return {'policies':rows if payload.get('history')=='1' else rows[-1:]}
            if action=='burn_policy' and method=='POST':
                self.pilot.catalog.require_active(tenant,code)
                with self.pilot.platform.repo.transaction():return self.publish(tenant,service,payload,now,user)
            if (action,method) in (('burn_policy_replay','GET'),('burn_policy_simulate','POST'),('burn_policy_diff','POST')):
                return self.replay(tenant,service,payload,now,action!='burn_policy_replay')
            raise ValueError('未知燃尽策略操作')
