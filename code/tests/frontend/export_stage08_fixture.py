"""Export real local Handler responses; never connects to a user service."""
from pathlib import Path
import hashlib
import http.client
import json
import sys
from datetime import datetime, timezone

TESTS=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TESTS))
sys.path.insert(0,str(TESTS.parent))
import test_sre_integration as integration


def main():
    fixture=integration.SREIntegrationTests('test_authentication_read_only_and_tenant_scope')
    result={'provenance':{'kind':'real_local_http','transport':'loopback random port',
                         'data':'temporary SQLite, deterministic counts; no production'},'scenarios':{}}
    def post(endpoint,**payload):
        return fixture.request('POST',endpoint,dict(service='checkout',**payload),fixture.writer)
    def capture(name):
        responses={}
        for endpoint in ('services','status','incidents','delivery','diagnosis','runs','oncall','deployment_checks','review'):
            query='?service=checkout'+('&month=2026-11' if endpoint=='review' else '')
            responses[endpoint]=fixture.request('GET',endpoint+query,sid=fixture.viewer)
        result['scenarios'][name]={'month':'2026-11','responses':responses}
    try:
        fixture.setUp()
        fixture.now=datetime(2026,11,2,tzinfo=timezone.utc).timestamp()
        origin=fixture.now
        fixture.register()
        connection=http.client.HTTPConnection(*fixture.server.server_address,timeout=5)
        try:
            connection.request('GET','/api/me',headers={'Cookie':'sid='+fixture.viewer})
            response=connection.getresponse()
            assert response.status==200
            result['account']=json.loads(response.read())
        finally:connection.close()
        capture('missing')
        for sli,good in (('availability',98),('latency',100)):
            post('sample',source='probe',event_id=sli,sli=sli,ts=fixture.now,good=good,total=100)
        fixture.now+=1
        capture('known_negative')
        fixture.now=origin+60
        post('sli_target',sli='availability',request_id='frontend-v2',expected_version=1,
             target=95,min_events=10,window_days=30,reason='fixture transition')
        post('sample',source='probe',event_id='after',sli='availability',ts=fixture.now,good=90,total=100)
        fixture.now+=1
        capture('mixed_known')
        post('sample',source='probe',event_id='unknown-history',sli='availability',ts=origin-3600,good=5,total=5)
        post('sli_definition',sli='latency',kind='latency',name='Qualified latency',
             numerator='qualified requests',denominator='valid requests',unit='request',threshold_ms=250,
             description='explicit fixture meaning',expected_version=0)
        fixture.now+=1
        capture('mixed_unknown')
        result['provenance']['source_sha256']={name:hashlib.sha256((TESTS.parent/'service'/name).read_bytes()).hexdigest()
                                             for name in ('sre_sli.py','sre_pilot.py')}
    finally:fixture.doCleanups()
    output=Path(__file__).with_name('stage08-api-fixture.json')
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True,allow_nan=False)+'\n')
    print(json.dumps({'output':str(output),'scenarios':list(result['scenarios']),
                      'server_stopped':not fixture.thread.is_alive(),
                      'temporary_data_removed':not Path(fixture.directory.name).exists()},ensure_ascii=False))


if __name__=='__main__':main()
