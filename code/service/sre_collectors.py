"""Scoped machine collection identities; credentials are never returned.

Provision: manager creates a pending identity, operator injects the named
environment secret, manager activates its digest. Bearer and Cookie rights
never merge. Revocation is read from storage on every request and again
before a pull's final atomic write. In-flight upstream reads cannot cancel.
"""
import hashlib
import hmac
import os
import re

KIND = 'collector_identity'
ACTIONS = {'sample','collect','health'}
PREFIX = '/api/ext/sre/pilot/'


class CollectorError(Exception):
    def __init__(self,status,message):
        super().__init__(message)
        self.status=status


class Collectors:
    def __init__(self,pilot):
        self.pilot=pilot

    def raw(self,identity_id):
        row=self.pilot.platform.repo.cmdb_get('ext_entities',identity_id)
        if not row or row['kind'] != 'pilot_'+KIND:
            return None
        return dict(row['data'],id=row['id'],tenant=row['tenant'],enabled=row['enabled'],
                    credential_digest=self.pilot.platform.repo.collector_digest(row['id']))

    def find(self,tenant,collector):
        row=self.raw(self.pilot.key(tenant,KIND,collector))
        return row if row and row['tenant'] == tenant else None

    @staticmethod
    def public(row):
        fields=('id','collector','tenant','services','actions','enabled','credential_env',
                'version','generation','revoked_at','created_at','updated_at')
        result={key:row.get(key) for key in fields}
        result['state']=('revoked' if row.get('revoked_at') is not None else 'disabled' if not row.get('enabled')
                         else 'active' if row.get('credential_bound') else 'pending_credential')
        return result

    @staticmethod
    def digest(identity_id,secret):
        return hashlib.sha256((identity_id+':'+secret).encode()).hexdigest()

    def manage(self,method,action,tenant,user,payload,now):
        from service.sre_pilot import identifier
        with self.pilot.lock, self.pilot.platform.repo.transaction():
            if method == 'GET' and action == 'collector_identities':
                return {'identities':[self.public(row) for row in self.pilot.rows(tenant,KIND)]}
            if method != 'POST' or action not in ('collector_identities','collector_activate','collector_revoke'):
                raise ValueError('不支持的采集身份操作')
            allowed={'collector','services','actions','enabled'} if action == 'collector_identities' else {'collector'}
            if set(payload)-allowed:
                raise ValueError('身份请求包含不允许字段；秘密只能由服务端环境注入')
            name=identifier(payload.get('collector'))
            identity_id=self.pilot.key(tenant,KIND,name)
            old=self.find(tenant,name)
            if action == 'collector_identities':
                services=payload.get('services')
                actions=payload.get('actions')
                if (not isinstance(services,list) or not 1 <= len(services) <= 100
                        or not isinstance(actions,list) or not actions
                        or any(not isinstance(a,str) or a not in ACTIONS for a in actions)):
                    raise ValueError('需要1–100个已登记服务及sample/collect/health操作清单')
                services=list(dict.fromkeys(identifier(s) for s in services))
                if any(self.pilot.get(tenant,'service',service) is None for service in services):
                    raise ValueError('服务必须已登记且属于当前租户')
                if any(not self.pilot.catalog.active(self.pilot.get(tenant,'service',service))
                       and (not old or service not in old['services']) for service in services):
                    raise ValueError('不能新增归档服务绑定')
                enabled=payload.get('enabled',True)
                if type(enabled) is not bool:
                    raise ValueError('enabled必须是布尔值')
                if not old and len(self.pilot.rows(tenant,KIND)) >= 100:
                    raise ValueError('每租户最多100个采集身份')
                data=dict(code=name,collector=name,services=services,actions=sorted(set(actions)),enabled=enabled,
                          credential_env='OPS_SRE_COLLECTOR_'+identity_id[6:30].upper()+'_SECRET',
                          created_at=(old or {}).get('created_at',now))
            else:
                if old is None:
                    raise ValueError('采集身份不存在')
                if action == 'collector_activate':
                    secret=os.environ.get(old['credential_env'],'')
                    if not re.fullmatch(r'[A-Za-z0-9_-]{32,256}',secret):
                        raise ValueError('未配置有效的服务端采集秘密')
                    digest=self.digest(identity_id,secret)
                    if old.get('revoked_at') is not None and hmac.compare_digest(old.get('credential_digest',''),digest):
                        raise ValueError('撤销的秘密不能重新激活，请先轮换服务端秘密')
                    self.pilot.platform.repo.set_collector_digest(identity_id,digest)
                    data=dict(enabled=True,credential_bound=True,revoked_at=None,
                              generation=old.get('generation',0)+1)
                else:
                    data=dict(enabled=False,revoked_at=now,generation=old.get('generation',0)+1)
            data.update(version=(old or {}).get('version',0)+1,updated_at=now,updated_by=user)
            self.pilot.put(tenant,KIND,name,data,user)
            return self.public(self.find(tenant,name))

    def authenticate(self,authorization):
        match=re.fullmatch(r'Bearer srec\.(pilot-[0-9a-f]{58})\.([A-Za-z0-9_-]{32,256})',authorization)
        if not match:
            raise CollectorError(401,'无效或已撤销的采集凭证')
        digest=self.digest(match[1],match[2])
        context={'id':match[1],'digest':digest}
        row=self.authorize(context)
        context['tenant']=row['tenant']
        context['actor']='collector:'+row['id'][6:30]
        return context

    def authorize(self,context,service=None,action=None):
        row=self.raw(context['id'])
        if (not row or not row.get('enabled') or row.get('revoked_at') is not None
                or not hmac.compare_digest(row.get('credential_digest',''),context['digest'])):
            raise CollectorError(401,'无效或已撤销的采集凭证')
        if context.get('tenant',row['tenant']) != row['tenant']:
            raise CollectorError(403,'采集身份租户不匹配')
        if service is not None and (service not in row['services'] or action not in row['actions']):
            raise CollectorError(403,'采集身份无该服务或操作权限')
        if service is not None and action in ('sample','collect') and not self.pilot.catalog.active(self.pilot.get(row['tenant'],'service',service)):
            raise CollectorError(403,'采集身份不能写入归档服务')
        return row

    @staticmethod
    def health_projection(report):
        result=dict(report)
        source_fields=('service','source','provider','version','enabled','health')
        result['sources']=[{key:row.get(key) for key in source_fields} for row in report.get('sources',[])]
        return result

    def perform(self,context,method,path,payload):
        from service.sre_pilot import identifier
        routes={('POST',PREFIX+'sample'):('sample',{'service','source','event_id','sli','ts','good','total','definition_ref'}),
                ('POST',PREFIX+'observation_collect'):('collect',{'service','source'}),
                ('GET',PREFIX+'observation_health'):('health',{'service','source','from','to'})}
        spec=routes.get((method,path))
        if spec is None:
            raise CollectorError(403,'采集身份不可访问该接口')
        if not isinstance(payload,dict) or set(payload)-spec[1]:
            raise ValueError('采集请求包含不允许的字段')
        service=identifier(payload.get('service'))
        action=spec[0]
        check=lambda:self.authorize(context,service,action)
        with self.pilot.lock:
            check()
            if action == 'sample':
                return self.pilot.handle('POST','sample',context['tenant'],context['actor'],payload)
            if action == 'health':
                return self.health_projection(self.pilot.observations.report(context['tenant'],service,payload,self.pilot.clock()))
        # Never hold global IAM/Pilot/database locks during upstream I/O.
        row=self.pilot.observations.collect(context['tenant'],service,identifier(payload.get('source')),
                                            self.pilot.clock(),context['actor'],authorize=check)
        return {key:row.get(key) for key in ('service','source','provider','version','enabled','health')}
