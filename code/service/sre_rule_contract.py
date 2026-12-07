"""Offline closed-bucket package renderer/checker; NOT a PromQL interpreter.

The fixture model checks the declared exporter/recording time contract and
feeds the real adapter decoder. Only promtool/Prometheus can validate PromQL
syntax and evaluation; neither is installed or started by this module.
"""
import argparse
import json
from pathlib import Path

from service.sre_pilot import identifier
from service.sre_sources import decode_matrix, validate_bucket_ends

STEP = SETTLE = 60
FRESHNESS = 15
KEYS = 'tenant,service,sli,outcome,bucket'
OUTPUT = 'tenant,service,outcome'


def recording_rules():
    rules = []
    for raw, record in (('aiops_sre_bucket_events','sre:bucket_events'),
                        ('aiops_sre_bucket_end_seconds','sre:bucket_end_seconds')):
        selector = raw+'{tenant!="",service!="",sli=~"availability|latency",outcome=~"good|total",bucket=~"[0-9]+"}'
        fresh = ('(%s and (time()-timestamp(%s) >= 0) and (time()-timestamp(%s) <= 15))'
                 % (selector, raw, raw))
        expr = ('max by (%s) (%s) and on (%s) (count by (%s) (%s) == 1)'
                % (KEYS, fresh, KEYS, KEYS, fresh))
        rules.append({'record':record,'expr':expr})
    return {'groups':[{'name':'aiops_closed_buckets_v1','interval':'5s','rules':rules}]}


def source_profile(tenant, service, source):
    for value in (tenant, service, source):
        identifier(value)
    queries, metadata = {}, {}
    for sli in ('availability','latency'):
        labels = '{tenant=%s,service=%s,sli=%s}' % tuple(json.dumps(v) for v in (tenant,service,sli))
        count = 'sre:bucket_events'+labels+' offset -60s'
        end = 'sre:bucket_end_seconds'+labels+' offset -60s'
        guards = (' and on (%s) (%s == time())'
                  ' and on (%s) (time()+60-timestamp(%s) >= 0)'
                  ' and on (%s) (time()+60-timestamp(%s) <= 15)'
                  ' and on (%s) (time()+60-timestamp(%s) >= 0)'
                  ' and on (%s) (time()+60-timestamp(%s) <= 15)') % (
                      KEYS,end, KEYS,count, KEYS,count, KEYS,end, KEYS,end)
        for metric, target in ((count,queries),(end,metadata)):
            selected = '('+metric+guards+')'
            # max does not add duplicate instances. The count guard removes
            # ambiguity before exposing the adapter's two-series contract.
            query = 'max by (%s) (%s) and on (%s) (count by (%s) (%s) == 1)' % (
                OUTPUT,selected,OUTPUT,OUTPUT,selected)
            if len(query) > 2000:
                raise ValueError('渲染查询超过适配器2000字限制，请使用更短的租户或服务标识')
            target[sli] = query
    return dict(service=service,source=source,value_semantics='bucket_counts',queries=queries,
                bucket_end_queries=metadata,step_seconds=STEP,settle_seconds=SETTLE,
                timeout_seconds=3,max_attempts=2,enabled=False,token_required=True)


def fixture_matrix(buckets, tenant, service, sli, start, end, metadata=False):
    """Small reference model for explicit fixtures, not general rule execution."""
    points = {'good':[], 'total':[]}
    for ts in range(start,end+1,STEP):
        candidates = [row for row in buckets if row.get('tenant') == tenant and row.get('service') == service
                      and row.get('sli') == sli and row.get('end') == ts and row.get('bucket') == str(ts)]
        if len(candidates) != 1:
            continue
        row = candidates[0]
        recorded, scraped = row['recorded_at'], row['scraped_at']
        if (row.get('producers',1) != 1 or not 0 <= ts+SETTLE-recorded <= FRESHNESS
                or not 0 <= recorded-scraped <= FRESHNESS):
            continue
        for outcome in points:
            points[outcome].append([ts, str(ts if metadata else row[outcome])])
    series = [{'metric':{'tenant':tenant,'service':service,'outcome':outcome},'values':values}
              for outcome,values in points.items() if values]
    return {'status':'success','data':{'resultType':'matrix','result':series}}


def check_package(directory):
    directory = Path(directory)
    load = lambda name:json.loads((directory/name).read_text())
    profile = load('source-config.json')
    if profile != source_profile('hq','checkout-preprod','prom-closed-v1'):
        raise ValueError('来源配置与版本化查询模板不一致')
    if load('recording-rules.yml') != recording_rules():
        raise ValueError('Recording Rules与规则契约不一致')
    fixtures = load('fixtures.json')
    for case in fixtures:
        args = (case['buckets'],'hq','checkout-preprod','availability',case['start'],case['end'])
        matrix = fixture_matrix(*args)
        rows, errors = decode_matrix(matrix,'hq','checkout-preprod',case['start'],case['end'],STEP)
        if [row['ts'] for row in rows] != case['expected_timestamps'] or errors != case['expected_errors']:
            raise ValueError('离线fixture不匹配: '+case['name'])
        if not errors:
            validate_bucket_ends(fixture_matrix(*args,metadata=True),'hq','checkout-preprod',case['start'],case['end'],STEP)
    tests = load('rule-tests.yml')
    if tests.get('rule_files') != ['recording-rules.yml'] or not tests.get('tests'):
        raise ValueError('缺少promtool离线测试定义')
    return {'status':'ok','fixtures':len(fixtures),'promql_engine':'not_executed'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',required=True,help='offline package directory')
    args = parser.parse_args()
    print(json.dumps(check_package(args.check),ensure_ascii=False))


if __name__ == '__main__':
    main()
