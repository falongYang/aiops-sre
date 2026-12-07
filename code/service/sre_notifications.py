"""Durable delivery attempts and versioned, replay-safe signed receipt evidence."""
import base64
import copy
import hashlib
import hmac
import json
import math
import os
import re
import time
import uuid
from urllib.error import HTTPError,URLError
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,ProxyHandler

from service.sre_catalog import CatalogError

RECEIPT_PATH='/api/ext/sre/notifications/receipt'
RANK={'accepted':1,'delivered':2,'read':3}


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()


def failure(code='receipt_invalid',status=401):return CatalogError(code,'通知请求未通过验证',status)


class Notifications:
    def __init__(self,pilot):self.pilot=pilot;self.repo=pilot.platform.repo;self.instance_id=uuid.uuid4().hex

    @staticmethod
    def key_env(provider_id,version):return 'OPS_SRE_NOTIFY_'+provider_id[6:30].upper()+'_RECEIPT_V'+str(version)

    def provider(self,tenant,name):return self.pilot.get(tenant,'notification_provider',name)

    def provider_by_id(self,provider_id):
        rows=self.repo._q('SELECT * FROM ext_entities WHERE '+self.repo.exact('id')+'=? AND kind=?',
                         (provider_id,'pilot_notification_provider'))
        return self.pilot.platform._ent_view(rows[0]) if rows else None

    def key_row(self,tenant,provider,version):
        return self.pilot.get(tenant,'notification_key',provider['provider']+'/'+str(version))

    def secret(self,tenant,provider,version,now,send=False):
        key=self.key_row(tenant,provider,version)
        if (not key or key['state']=='revoked' or now<key['not_before'] or
                (key.get('not_after') is not None and now>=key['not_after']) or (send and key['state']!='active')):
            raise failure('key_unavailable')
        encoded=os.environ.get(self.key_env(provider['id'],version),'')
        try:
            if not re.fullmatch(r'[A-Za-z0-9_-]{43,342}',encoded):raise ValueError()
            secret=base64.b64decode(encoded+'='*((4-len(encoded)%4)%4),altchars=b'-_',validate=True)
            if not 32<=len(secret)<=256:raise ValueError()
        except (ValueError,TypeError):raise failure('key_unavailable') from None
        expected=self.repo.notification_key_fingerprint(key['id'])
        if not expected or not hmac.compare_digest(expected,hashlib.sha256(secret).hexdigest()):raise failure('key_environment_drift')
        return secret

    def save_provider(self,tenant,payload,now,user):
        from service.sre_pilot import identifier,label
        allowed={'provider','services','adapter','enabled','token_required','capabilities','expected_revision','request_id','reason'}
        if set(payload)!=allowed:raise ValueError('通知供应商字段无效，不接受URL或秘密')
        name=identifier(payload['provider']);request_id=identifier(payload['request_id']);request_key=name+'/'+request_id
        previous=self.pilot.get(tenant,'notification_provider_request',request_key)
        if previous:
            if previous['request']!=payload:raise failure('provider_request_conflict',409)
            return dict(previous['result'],replayed=True)
        old=self.provider(tenant,name);expected=payload['expected_revision']
        if type(expected) is not int or expected!=(old['revision'] if old else 0):raise failure('provider_revision_conflict',409)
        services=payload['services'];capabilities=payload['capabilities']
        if not isinstance(services,list) or not 1<=len(services)<=100:raise ValueError('供应商须绑定1–100个服务')
        services=sorted(set(identifier(s) for s in services))
        for code in services:self.pilot.catalog.require_active(tenant,code)
        if payload['adapter']!='http_json_v1' or type(payload['enabled']) is not bool or type(payload['token_required']) is not bool:
            raise ValueError('无效适配器或启用标识')
        if (not isinstance(capabilities,list) or not capabilities or any(not isinstance(c,str) or c not in RANK for c in capabilities)
                or len(set(capabilities))!=len(capabilities) or 'accepted' not in capabilities):raise ValueError('无效回执能力')
        for other in self.pilot.rows(tenant,'notification_provider'):
            if other['provider']!=name and set(other['services'])&set(services):raise failure('provider_service_conflict',409)
        identity=self.pilot.key(tenant,'notification_provider',name)
        environment={'url':'OPS_SRE_NOTIFY_'+identity[6:30].upper()+'_URL',
                     'token':'OPS_SRE_NOTIFY_'+identity[6:30].upper()+'_AUTH'}
        data=dict(code=name,provider=name,revision=expected+1,generation=(old or {}).get('generation',0)+1,
            current_key=(old or {}).get('current_key',0),services=services,adapter='http_json_v1',
            enabled=payload['enabled'],token_required=payload['token_required'],capabilities=sorted(capabilities),
            environment=environment,effective_at=now,actor=user,reason=label(payload['reason']))
        row=self.pilot.put(tenant,'notification_provider',name,data,user)
        self.pilot.put(tenant,'notification_provider_revision',name+'/'+str(expected+1),data,user)
        for code in services:self.pilot.put(tenant,'notification_binding',code,dict(code=code,provider_id=identity),user)
        self.pilot.put(tenant,'notification_provider_request',request_key,dict(code=name,request=copy.deepcopy(payload),result=row),user)
        return row

    def manage_key(self,tenant,action,payload,now,user):
        from service.sre_pilot import identifier,label
        allowed={'provider','expected_generation','request_id','reason'}
        if action=='notification_key_revoke':allowed.add('key_version')
        if set(payload)!=allowed:raise ValueError('密钥管理字段无效，不接受秘密')
        name=identifier(payload['provider']);request_id=identifier(payload['request_id']);request_key=name+'/'+request_id
        previous=self.pilot.get(tenant,'notification_key_request',request_key)
        request=dict(payload,operation=action)
        if previous:
            if previous['request']!=request:raise failure('key_request_conflict',409)
            return dict(previous['result'],replayed=True)
        provider=self.provider(tenant,name)
        if not provider:raise failure('provider_not_found',404)
        if type(payload['expected_generation']) is not int or provider['generation']!=payload['expected_generation']:
            raise failure('key_generation_conflict',409)
        label(payload['reason'])
        if action=='notification_key_revoke':
            version=payload['key_version']
            if type(version) is not int or version<1:raise ValueError('无效密钥版本')
            key=self.key_row(tenant,provider,version)
            if not key:raise failure('key_not_found',404)
            self.pilot.put(tenant,'notification_key',name+'/'+str(version),dict(state='revoked',not_after=now),user)
        else:
            if action=='notification_key_activate' and provider['current_key']:raise failure('key_already_activated',409)
            version=provider['current_key']+1
            encoded=os.environ.get(self.key_env(provider['id'],version),'')
            try:
                if not re.fullmatch(r'[A-Za-z0-9_-]{43,342}',encoded):raise ValueError()
                secret=base64.b64decode(encoded+'='*((4-len(encoded)%4)%4),altchars=b'-_',validate=True)
                if not 32<=len(secret)<=256:raise ValueError()
            except (TypeError,ValueError):raise ValueError('未配置有效服务端密钥') from None
            fingerprint=hashlib.sha256(secret).hexdigest()
            if self.repo.notification_key_used(provider['id'],fingerprint):raise failure('key_reuse_forbidden',409)
            if provider['current_key']:
                old=self.key_row(tenant,provider,provider['current_key'])
                if old and old['state']=='active':self.pilot.put(tenant,'notification_key',name+'/'+str(provider['current_key']),
                    dict(state='retiring',not_after=now+300),user)
            key=self.pilot.put(tenant,'notification_key',name+'/'+str(version),dict(code=name,provider_id=provider['id'],
                key_version=version,state='active',not_before=now,not_after=None,environment=self.key_env(provider['id'],version)),user)
            self.repo.bind_notification_key(key['id'],provider['id'],fingerprint)
        row=self.pilot.put(tenant,'notification_provider',name,dict(generation=provider['generation']+1,
            current_key=version if action!='notification_key_revoke' else provider['current_key']),user)
        self.pilot.put(tenant,'notification_key_request',request_key,dict(code=name,request=request,result=row),user)
        return row

    def delivery(self,tenant,delivery_id):return self.pilot.get(tenant,'notification_delivery',delivery_id)

    def queue(self,tenant,payload,now,user,legacy=False):
        if set(payload)!={'tenant','service','incident','sli','route','recipient','delivery_id'} or payload['tenant']!=tenant:
            raise ValueError('投递载荷或租户无效')
        with self.pilot.lock,self.repo.transaction():
            binding=self.pilot.get(tenant,'notification_binding',payload['service'])
            provider=self.provider_by_id(binding['provider_id']) if binding and not legacy else None
            previous=self.delivery(tenant,payload['delivery_id'])
            if previous:
                if previous['payload']!=payload or previous['provider_id']!=(provider['id'] if provider else None):
                    raise failure('delivery_binding_conflict',409)
                return previous
            if not legacy and not provider:raise failure('provider_not_configured',409)
            return self.pilot.put(tenant,'notification_delivery',payload['delivery_id'],dict(
                code=payload['service'],service=payload['service'],delivery_id=payload['delivery_id'],payload=copy.deepcopy(payload),
                provider_id=provider['id'] if provider else None,provider_revision=provider['revision'] if provider else None,
                key_version=provider['current_key'] if provider else None,adapter='http_json_v1' if provider else 'legacy',
                state='queued',transport_state='queued',attempt_count=0,next_due=now,created_at=now,
                accepted_at=None,delivered_at=None,read_at=None,provider_message_id=None,error_code=None),user)

    def eligible(self,tenant,delivery,now,user):
        payload=delivery['payload'];service=self.pilot.catalog.require_active(tenant,payload['service'])
        incident=self.pilot.get(tenant,'incident',payload['incident'])
        if not incident or incident.get('service')!=payload['service'] or incident['state']!='open' or not incident.get('burn_active',True):return False
        routing=dict(service,**(incident.get('routing') or {}))
        route='backup' if now-incident['timeline'][0]['ts']>=routing['escalate_seconds'] else 'primary'
        if route!=payload['route'] or self.pilot.oncall(routing,now)[route]!=payload['recipient']:return False
        if now<service.get('silence_until',0):return False
        return self.pilot.alerts.allow_notification(tenant,service,incident,now,user)

    def claim(self,tenant,delivery_id,now,user):
        with self.pilot.lock,self.repo.transaction():
            row=self.delivery(tenant,delivery_id)
            if not row or row['state'] in RANK or row['state']=='blocked' or now<row['next_due']:return None
            if row['transport_state']=='sending':
                interrupted=self.pilot.platform.entity(tenant,'pilot_notification_attempt',row['active_attempt'])
                self.complete(tenant,interrupted,dict(status='unknown',error_code='interrupted'),now,user)
                row=self.delivery(tenant,delivery_id)
            if row['attempt_count']>=3:return None
            if not self.eligible(tenant,row,now,user):
                self.pilot.put(tenant,'notification_delivery',delivery_id,dict(state='held',error_code='notification_not_eligible',next_due=now+60),user)
                return None
            provider=None
            if row['provider_id']:
                provider=self.provider_by_id(row['provider_id'])
                if (not provider or not provider['enabled'] or row['service'] not in provider['services'] or
                        provider['revision']!=row['provider_revision']):
                    self.pilot.put(tenant,'notification_delivery',delivery_id,dict(state='held',error_code='provider_configuration_changed',next_due=now+60),user);return None
                if not row['key_version']:
                    row=self.pilot.put(tenant,'notification_delivery',delivery_id,dict(key_version=provider['current_key']),user)
                self.secret(tenant,provider,row['key_version'],now,send=True)
                if provider['current_key']!=row['key_version']:return None
            number=row['attempt_count']+1;attempt_id=self.pilot.key(tenant,'notification_attempt',delivery_id+'/'+str(number))
            attempt=self.pilot.put(tenant,'notification_attempt',delivery_id+'/'+str(number),dict(
                code=row['service'],delivery_id=delivery_id,provider_id=row['provider_id'],key_version=row['key_version'],
                provider_generation=provider['generation'] if provider else None,attempt_number=number,started_at=now,
                created=now,owner_instance=self.instance_id,payload=row['payload']),user)
            self.pilot.put(tenant,'notification_delivery',delivery_id,dict(attempt_count=number,active_attempt=attempt_id,
                state='sending',transport_state='sending',next_due=now+(60 if number==1 or row['adapter']=='legacy' else 120)),user)
            return attempt

    def complete(self,tenant,attempt,result,now,user):
        with self.pilot.lock,self.repo.transaction():
            row=self.delivery(tenant,attempt['delivery_id'])
            previous=self.pilot.get(tenant,'notification_attempt_result',attempt['id'])
            if previous:return previous
            status=result.get('status')
            if status not in ('accepted','failed','unknown'):raise ValueError('无效适配器结果')
            message=result.get('provider_message_id')
            if status=='accepted' and row['adapter']!='legacy' and not self.valid_id(message,128):raise ValueError('队列接受缺少消息ID')
            provider=self.provider_by_id(attempt['provider_id']) if attempt['provider_id'] else None
            changed=bool(attempt['provider_id'] and (not provider or provider['generation']!=attempt['provider_generation']))
            outcome=self.pilot.put(tenant,'notification_attempt_result',attempt['id'],dict(code=row['service'],
                attempt_id=attempt['id'],delivery_id=row['delivery_id'],status=status,provider_message_id=message,
                error_code=result.get('error_code'),configuration_changed_in_flight=changed,ts=now,created=now),user)
            updates=dict(transport_state=status,error_code='configuration_changed_in_flight' if changed else result.get('error_code'))
            if status=='accepted':
                updates.update(accepted_at=row['accepted_at'] if row['accepted_at'] is not None else now,
                               provider_message_id=row['provider_message_id'] or message)
                if row['provider_message_id'] and message and row['provider_message_id']!=message:
                    updates['error_code']='provider_message_id_conflict'
            if row['state'] not in RANK or (status=='accepted' and RANK.get(row['state'],0)<1):
                updates['state']=status if status=='accepted' or result.get('retryable',True) else 'blocked'
                if status!='accepted' and row['attempt_count']>=3:updates['state']='exhausted'
            self.pilot.put(tenant,'notification_delivery',row['delivery_id'],updates,user)
            if attempt['provider_id']:self.project_attempt(tenant,attempt,result,now,user)
            return outcome

    def send(self,payload,now,user,legacy_sender):
        tenant=payload['tenant']
        if self.pilot.get(tenant,'notification_binding',payload['service']):
            self.queue(tenant,payload,now,user)
            return {'attempted':False,'result':'queued'}
        row=self.queue(tenant,payload,now,user,legacy=True)
        attempt=self.claim(tenant,row['delivery_id'],now,user)
        if not attempt:return {'attempted':False,'result':row['transport_state']}
        try:
            result=legacy_sender(payload) if payload['recipient'] else 'unassigned'
            if result not in ('accepted','failed','unconfigured','invalid_configuration','unassigned'):result='failed'
        except Exception:result='failed'
        self.complete(tenant,attempt,dict(status='accepted' if result=='accepted' else 'failed',
            error_code=None if result=='accepted' else result,retryable=result in ('failed','unassigned')),now,user)
        return {'attempted':True,'result':result}

    def http_send(self,attempt):
        from service.sre_sources import NoRedirect
        provider=self.provider_by_id(attempt['provider_id'])
        if not provider or not provider['enabled'] or provider['generation']!=attempt['provider_generation']:
            return dict(status='failed',error_code='provider_configuration_changed',retryable=False)
        url=os.environ.get(provider['environment']['url'],'');token=os.environ.get(provider['environment']['token'],'')
        try:
            parsed=urlsplit(url)
            if (not parsed.hostname or parsed.username or parsed.password or parsed.fragment or
                    parsed.scheme not in ('https','http') or (parsed.scheme=='http' and parsed.hostname not in ('127.0.0.1','::1'))):raise ValueError()
            if parsed.port is not None and not 1<=parsed.port<=65535:raise ValueError()
            if provider['token_required'] and not re.fullmatch('[A-Za-z0-9_-]{32,256}',token):raise ValueError()
        except ValueError:return dict(status='failed',error_code='provider_environment_invalid',retryable=False)
        headers={'Content-Type':'application/json','Idempotency-Key':attempt['delivery_id']}
        if provider['token_required']:headers['Authorization']='Bearer '+token
        payload=dict(attempt['payload'],provider_id=provider['id'],attempt_id=attempt['id'],key_version=attempt['key_version'])
        request=Request(url,canonical(payload),headers,method='POST');deadline=time.monotonic()+2
        try:
            with build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=2) as response:
                data=b''
                while True:
                    if response.fp is None:break
                    remaining=deadline-time.monotonic()
                    if remaining<=0:raise TimeoutError()
                    response.fp.raw._sock.settimeout(remaining)
                    chunk=response.read1(min(65537-len(data),8192))
                    if not chunk:break
                    data+=chunk
                    if len(data)>65536:return dict(status='unknown',error_code='provider_response_oversize')
                body=json.loads(data)
                if not isinstance(body,dict) or body.get('accepted') is not True or not self.valid_id(body.get('provider_message_id'),128):
                    return dict(status='unknown',error_code='provider_response_invalid')
                return dict(status='accepted',provider_message_id=body['provider_message_id'])
        except HTTPError as exc:
            code=exc.code;exc.close()
            return dict(status='failed',error_code='provider_redirect_rejected' if 300<=code<400 else 'provider_http_error',
                        retryable=code==429 or 500<=code<600)
        except (TimeoutError,URLError,OSError):return dict(status='unknown',error_code='provider_transport_unknown')
        except (ValueError,UnicodeError):return dict(status='unknown',error_code='provider_response_invalid')

    def drain(self,tenant,now,user,service=None):
        with self.pilot.lock:
            rows=[r for r in self.pilot.rows(tenant,'notification_delivery',service) if r['provider_id'] and r['state'] not in RANK
                  and r['state']!='blocked' and now>=r['next_due'] and (r['attempt_count']<3 or r['transport_state']=='sending')]
            rows=sorted(rows,key=lambda r:(r['next_due'],r['id']))[:2]
        results=[]
        for row in rows:
            try:attempt=self.claim(tenant,row['delivery_id'],now,user)
            except CatalogError as exc:
                with self.pilot.lock,self.repo.transaction():
                    self.pilot.put(tenant,'notification_delivery',row['delivery_id'],dict(state='held',error_code=exc.code,next_due=now+60),user)
                continue
            if attempt:
                result=self.http_send(attempt)
                self.complete(tenant,attempt,result,now,user)
                results.append(dict(delivery_id=row['delivery_id'],status=result['status']))
        return {'attempts':results}

    def project_attempt(self,tenant,attempt,result,now,user):
        with self.pilot.lock,self.repo.transaction():
            payload=attempt['payload'];incident=self.pilot.get(tenant,'incident',payload['incident'])
            if not incident:return
            entries=incident['notifications']
            if any(e.get('attempt_id')==attempt['id'] for e in entries):return
            entries=entries+[dict(ts=now,route=payload['route'],recipient=payload['recipient'],delivery_id=payload['delivery_id'],
                attempt_id=attempt['id'],attempt=attempt['attempt_number'],result=result['status'],
                policy_version=incident.get('policy_version'))]
            self.pilot.put(tenant,'incident',incident['ref'],dict(notifications=entries),user)

    @staticmethod
    def valid_id(value,limit=80):return isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,'+str(limit)+'}',value) is not None

    def parse_receipt(self,raw):
        try:
            if not raw or len(raw)>4096:raise ValueError()
            def pairs(items):
                data={}
                for key,value in items:
                    if key in data:raise ValueError()
                    data[key]=value
                return data
            body=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError()))
            required={'version','provider_id','key_version','tenant','service','delivery_id','attempt_id',
                      'provider_message_id','event_id','status','occurred_at','timestamp','nonce'}
            if not isinstance(body,dict) or set(body)!=required:raise ValueError()
            if type(body['version']) is not int or body['version']!=1:raise ValueError()
            if any(type(body[k]) is not int or body[k]<0 for k in ('key_version','occurred_at','timestamp')):raise ValueError()
            if body['key_version']<1 or body['status'] not in RANK:raise ValueError()
            for key in ('provider_id','tenant','service','attempt_id','event_id'):
                if not self.valid_id(body[key]):raise ValueError()
            if not self.valid_id(body['delivery_id'],512) or not self.valid_id(body['provider_message_id'],128):raise ValueError()
            if not isinstance(body['nonce'],str) or not re.fullmatch('[0-9a-f]{32}',body['nonce']):raise ValueError()
            return body
        except (ValueError,TypeError,UnicodeError,RecursionError):raise failure('receipt_schema_invalid',400) from None

    def receive(self,raw,signature,now):
        body=self.parse_receipt(raw)
        if not isinstance(signature,str) or not re.fullmatch(r'v1=[0-9a-f]{64}',signature):raise failure()
        provider=self.provider_by_id(body['provider_id'])
        if (not provider or provider['tenant']!=body['tenant'] or not provider['enabled'] or
                body['service'] not in provider['services'] or body['status'] not in provider['capabilities']):raise failure('receipt_scope_invalid')
        if abs(now-body['timestamp'])>300 or body['occurred_at']>now+30:raise failure('receipt_expired')
        secret=self.secret(provider['tenant'],provider,body['key_version'],now)
        message=b'sre-receipt-v1\nPOST\n'+RECEIPT_PATH.encode()+b'\n'+canonical(body)
        expected=hmac.new(secret,message,hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected,signature[3:]):raise failure()
        tenant=provider['tenant'];generation=provider['generation']
        with self.pilot.lock,self.repo.transaction():
            commit_now=max(now,self.pilot.clock())
            if abs(commit_now-body['timestamp'])>300:raise failure('receipt_expired')
            current=self.provider_by_id(provider['id'])
            if (not current or not current['enabled'] or current['generation']!=generation or body['service'] not in current['services']):
                raise failure('receipt_authorization_changed')
            self.secret(tenant,current,body['key_version'],commit_now)
            delivery=self.delivery(tenant,body['delivery_id'])
            attempt=self.pilot.platform.entity(tenant,'pilot_notification_attempt',body['attempt_id'])
            if (not delivery or not attempt or delivery['provider_id']!=provider['id'] or delivery['service']!=body['service'] or
                    attempt['delivery_id']!=body['delivery_id'] or attempt['provider_id']!=provider['id'] or
                    attempt['key_version']!=body['key_version'] or body['occurred_at']<math.floor(attempt['started_at']) or
                    (delivery['provider_message_id'] and delivery['provider_message_id']!=body['provider_message_id'])):
                raise failure('receipt_binding_invalid')
            nonce_key=provider['id']+'/'+str(body['key_version'])+'/'+body['nonce']
            if self.pilot.get(tenant,'notification_nonce',nonce_key):raise failure('receipt_replay',409)
            count=self.repo._q('SELECT COUNT(*) n FROM ext_entities WHERE tenant=? AND kind=? AND code=?',
                              (tenant,'pilot_notification_nonce',provider['provider']))[0]['n']
            if count>=10000:raise failure('receipt_nonce_capacity',503)
            semantic={k:v for k,v in body.items() if k not in ('nonce','timestamp')}
            receipt_key=provider['id']+'/'+body['event_id'];previous=self.pilot.get(tenant,'notification_receipt',receipt_key)
            if previous and previous['semantic']!=semantic:raise failure('receipt_event_conflict',409)
            self.pilot.put(tenant,'notification_nonce',nonce_key,dict(code=provider['provider'],provider_id=provider['id'],
                key_version=body['key_version'],created=now,ts=now), 'provider:'+provider['id'])
            if previous:return dict(receipt_id=previous['id'],replayed=True,state=delivery['state'],tenant=tenant,provider_id=provider['id'])
            receipt=self.pilot.put(tenant,'notification_receipt',receipt_key,dict(code=body['service'],
                delivery_id=body['delivery_id'],provider_id=provider['id'],semantic=semantic,signed_timestamp=body['timestamp'],
                received_at=now,created=now,algorithm='hmac-sha256-v1'), 'provider:'+provider['id'])
            updates={'provider_message_id':body['provider_message_id']}
            evidence_time=delivery.get(body['status']+'_at')
            if evidence_time is None or body['occurred_at']<=evidence_time:
                updates.update({body['status']+'_at':body['occurred_at'],body['status']+'_receipt_ref':receipt['id']})
            if RANK[body['status']]>=RANK.get(delivery['state'],0):updates['state']=body['status']
            self.pilot.put(tenant,'notification_delivery',body['delivery_id'],updates,'provider:'+provider['id'])
            return dict(receipt_id=receipt['id'],replayed=False,state=updates.get('state',delivery['state']),tenant=tenant,provider_id=provider['id'])

    def handle(self,method,action,tenant,user,payload,now):
        if action=='notification_dispatch' and method=='POST':
            from service.sre_pilot import identifier
            if set(payload)-{'service'}:raise ValueError('派送只接受service')
            service=identifier(payload['service']) if payload.get('service') else None
            return self.drain(tenant,now,user,service)
        with self.pilot.lock,self.repo.transaction():
            if method=='POST' and action=='notification_provider':return self.save_provider(tenant,payload,now,user)
            if method=='POST' and action in ('notification_key_activate','notification_key_rotate','notification_key_revoke'):
                return self.manage_key(tenant,action,payload,now,user)
            kinds={'notification_providers':('notification_provider','providers'),
                   'notification_deliveries':('notification_delivery','deliveries'),
                   'notification_attempts':('notification_attempt','attempts'),
                   'notification_receipts':('notification_receipt','receipts')}
            if method=='GET' and action in kinds:
                kind,name=kinds[action]
                rows=self.pilot.rows(tenant,kind,None if kind=='notification_provider' else payload.get('service') or None)
                if payload.get('delivery_id'):rows=[r for r in rows if r.get('delivery_id')==payload['delivery_id']]
                if payload.get('provider'):
                    provider=self.provider(tenant,payload['provider'])
                    rows=[r for r in rows if r.get('provider')==payload['provider'] or (provider and r.get('provider_id')==provider['id'])]
                try:limit=int(payload.get('limit') or 50)
                except (TypeError,ValueError,OverflowError):raise ValueError('无效limit') from None
                if not 1<=limit<=100:raise ValueError('limit须为1–100')
                rows=sorted(rows,key=lambda r:r['id'])
                if payload.get('cursor'):rows=[r for r in rows if r['id']>payload['cursor']]
                more=len(rows)>limit;rows=rows[:limit]
                if kind=='notification_attempt':
                    views=[]
                    for r in rows:
                        completion=self.pilot.get(tenant,'notification_attempt_result',r['id'])
                        state=completion['status'] if completion else 'unknown' if r['owner_instance']!=self.instance_id or now-r['started_at']>=120 else 'sending'
                        views.append(dict(r,completion=completion,visible_state=state))
                    rows=views
                if kind=='notification_delivery':
                    views=[]
                    for r in rows:
                        attempt=self.pilot.platform.entity(tenant,'pilot_notification_attempt',r['active_attempt']) if r.get('active_attempt') else None
                        if (r['transport_state']=='sending' and attempt and
                                (attempt['owner_instance']!=self.instance_id or now>=r['next_due'])):
                            r=dict(r,transport_state='unknown',state=r['state'] if r['state'] in RANK else 'unknown',error_code='interrupted')
                        views.append(r)
                    rows=views
                return {name:rows,'next_cursor':rows[-1]['id'] if more else None}
            raise ValueError('未知通知操作')
