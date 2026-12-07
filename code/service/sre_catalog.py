"""Incremental service metadata and irreversible archival, not an SLO rewrite."""
import json

FIELDS=('name','owner','environment','cmdb_ref','dependencies','labels')
LEGACY_FIELDS=(*FIELDS,'availability','latency','days','min_events','primary','backup',
               'escalate_seconds','policy','timezone','shifts','overrides','silence_until')


class CatalogError(ValueError):
    def __init__(self,code,message,status=409,details=None):
        super().__init__(message)
        self.code,self.status,self.details=code,status,details or {}


def cycles(graph):
    """Iterative DFS: bounded stack, full validation even for deep graphs."""
    colors,ring,first={},set(),[]
    for root in graph:
        if colors.get(root):continue
        path,positions=[root],{root:0}
        colors[root]=1
        stack=[(root,iter(graph.get(root,())))]
        while stack:
            node,edges=stack[-1]
            target=next(edges,None)
            if target is None:
                stack.pop();positions.pop(node);path.pop();colors[node]=2
            elif colors.get(target,0)==0:
                colors[target]=1;positions[target]=len(path);path.append(target)
                stack.append((target,iter(graph.get(target,()))))
            elif colors[target]==1:
                loop=path[positions[target]:]+[target]
                ring.update(loop)
                if not first:first=loop
    return ring,first


class Catalog:
    def __init__(self,pilot):self.pilot=pilot

    @staticmethod
    def owner(value):
        if value is None:return ''
        if not isinstance(value,str) or len(value)>240:
            raise ValueError('负责人须为最多240字文本，可留空并显式标为缺失')
        return value.strip()

    @staticmethod
    def active(row):return row is not None and row.get('lifecycle','active')=='active'

    def require_active(self,tenant,code):
        row=self.pilot.get(tenant,'service',code)
        if row is None:raise CatalogError('service_not_found','服务不存在',404)
        if not self.active(row):raise CatalogError('service_archived','服务已归档，不能新增写入')
        return row

    def legacy_list(self,tenant,include=False):
        rows=self.all(tenant);ring,_=cycles(self.graph(rows))
        return {'services':[self.view(r,ring,rows) for r in rows if include or self.active(r)]}

    def all(self,tenant):
        try:return self.pilot.rows(tenant,'service')
        except ValueError:
            raise CatalogError('catalog_graph_limit','目录超过可靠读取上限',503) from None

    def graph(self,rows):
        return {r['code']:r.get('dependencies',[]) for r in rows if self.active(r)}

    def view(self,row,ring=(),services=None):
        result=dict(row)
        result.setdefault('lifecycle','active')
        result.setdefault('catalog_revision',1)
        result.setdefault('labels',{})
        owner=result.get('owner')
        result['owner_state']='assigned' if isinstance(owner,str) and owner.strip() else 'missing'
        result['dependency_state']='legacy_cycle' if row['code'] in ring else 'valid'
        result['warnings']=(['owner_missing'] if result['owner_state']=='missing' else [])+(
            ['dependency_cycle'] if row['code'] in ring else [])
        if self.active(row) and row.get('dependencies'):
            known={r['code']:r for r in services} if services is not None else None
            invalid=[code for code in row['dependencies'] if not self.active(
                known.get(code) if known is not None else self.pilot.get(row['tenant'],'service',code))]
            if invalid:
                result['warnings'].append('inactive_dependency')
                result['invalid_dependencies']=invalid
        return result

    def reference(self,tenant,code):
        row=self.pilot.get(tenant,'service',code)
        if not row:return None
        return dict(id=row['id'],code=code,catalog_revision=row.get('catalog_revision',1),
                    name=row.get('name'),owner=row.get('owner'),environment=row.get('environment'))

    def occupy(self,tenant,row,now,user):
        occupied=self.pilot.get(tenant,'service_identity',row['code'])
        if not occupied:
            self.pilot.put(tenant,'service_identity',row['code'],dict(code=row['code'],service_id=row['id'],
                first_seen_at=now,legacy_created_at=row.get('created'),actor=user),user)
        elif occupied['service_id']!=row['id']:
            raise CatalogError('service_identifier_reserved','服务标识已永久占用')

    def snapshot(self,tenant,row,now,user,reason):
        revision=row.get('catalog_revision',1)
        self.pilot.put(tenant,'service_revision',row['code']+':'+str(revision),dict(
            code=row['code'],service=row['code'],service_id=row['id'],catalog_revision=revision,
            snapshot={k:row.get(k,{} if k=='labels' else [] if k=='dependencies' else None) for k in FIELDS},
            lifecycle=row.get('lifecycle','active'),ts=now,actor=user,reason=reason),user)

    def bootstrap(self):
        """Explicit construction-time migration; GET never creates records."""
        self.pilot.platform.repo.require_transactional_entities()
        with self.pilot.lock,self.pilot.platform.repo.transaction():
            # Include tenants present only in legacy service entities.
            rows=self.pilot.platform.repo._q('SELECT DISTINCT tenant FROM ext_entities WHERE kind=?',('pilot_service',))
            for tenant_row in rows:
                tenant=tenant_row['tenant']
                for row in self.all(tenant):
                    self.occupy(tenant,row,self.pilot.clock(),'sre-catalog-migration')
                    if not self.pilot.get(tenant,'service_revision',row['code']+':'+str(row.get('catalog_revision',1))):
                        self.snapshot(tenant,row,self.pilot.clock(),'sre-catalog-migration','migration_baseline')

    @staticmethod
    def expected(row,payload,required=False):
        value=payload.get('expected_revision')
        if value is None and not required:return
        if type(value) is not int or value<1:raise ValueError('expected_revision须为正整数')
        if value!=row.get('catalog_revision',1):
            raise CatalogError('catalog_revision_conflict','目录已更新，请刷新后重试')

    def validate(self,tenant,code,old,data):
        from service.sre_pilot import identifier
        labels=data.get('labels',{})
        if not isinstance(labels,dict) or len(labels)>20:raise ValueError('最多20个文本标签')
        if any(not isinstance(k,str) or not 1<=len(k)<=64 or not isinstance(v,str) or len(v)>240 for k,v in labels.items()):
            raise ValueError('标签须为文本，key 1–64字、value最多240字')
        deps=data.get('dependencies',[])
        if not isinstance(deps,list) or len(deps)>10:raise ValueError('最多10个直接依赖')
        deps=list(dict.fromkeys(identifier(d) for d in deps))
        if old is None or set(deps)!=set(old.get('dependencies',[])):
            for dep in deps:
                target=self.pilot.get(tenant,'service',dep)
                if dep==code or not self.active(target):raise ValueError('依赖须为同租户其他active服务')
            graph=self.graph(self.all(tenant));graph[code]=deps
            reachable,queue=set(),[code]
            while queue:
                item=queue.pop()
                if item in reachable:continue
                reachable.add(item);queue.extend(graph.get(item,[]))
            _,path=cycles({k:graph.get(k,[]) for k in reachable})
            if path:raise CatalogError('dependency_cycle','依赖存在传递环',details={'cycle':path[:32],'truncated':len(path)>32})
        return deps

    def save_legacy(self,tenant,code,old,payload,data,now,user):
        if set(payload)&{'id','code','tenant','lifecycle','archived_at','archived_by','catalog_revision'}:
            raise ValueError('服务标识和生命周期不可通过登记载荷修改')
        with self.pilot.platform.repo.transaction():
            if old is not None:self.require_active(tenant,code);self.expected(old,payload)
            elif self.pilot.get(tenant,'service_identity',code):
                raise CatalogError('service_identifier_reserved','服务标识已永久占用')
            for field in ('dependencies','labels'):
                data[field]=payload.get(field,(old or {}).get(field,[] if field=='dependencies' else {}))
            data['dependencies']=self.validate(tenant,code,old,data)
            changed=old is None or any(data.get(k)!=old.get(k,{} if k=='labels' else None) for k in FIELDS)
            revision=1 if old is None else old.get('catalog_revision',1)+int(changed)
            if old:
                self.occupy(tenant,old,now,user)
                if not self.pilot.get(tenant,'service_revision',code+':'+str(old.get('catalog_revision',1))):
                    self.snapshot(tenant,old,now,user,'legacy_baseline')
            data.update(lifecycle='active',catalog_revision=revision,catalog_updated_at=now)
            saved=self.pilot.put(tenant,'service',code,data,user)
            self.occupy(tenant,saved,now,user)
            if changed:
                from service.sre_pilot import label
                reason=label(payload['catalog_reason']) if payload.get('catalog_reason') is not None else 'metadata_update' if old else 'created'
                self.snapshot(tenant,saved,now,user,reason)
            directory=self.all(tenant)
            result=self.view(saved,cycles(self.graph(directory))[0],directory)
            if old and payload.get('expected_revision') is None:result['warnings'].append('catalog_revision_not_provided')
            return result

    def handle(self,method,action,tenant,user,payload,now):
        from service.sre_pilot import identifier,label
        with self.pilot.lock:
            if (method=='GET' and action not in ('service_catalog','service_detail','service_revisions')
                    or method=='POST' and action not in ('service_update','service_archive')):
                raise CatalogError('method_not_allowed','目录操作方法不支持',405)
            if method=='GET':return self.read(action,tenant,payload)
            code=identifier(payload.get('service'))
            row=self.pilot.get(tenant,'service',code)
            if row is None:raise CatalogError('service_not_found','服务不存在',404)
            if action=='service_update':
                if set(payload)-{'service','expected_revision','patch','reason'}:raise ValueError('不支持的目录更新字段')
                self.require_active(tenant,code);self.expected(row,payload,True)
                changes=payload.get('patch')
                if not isinstance(changes,dict) or set(changes)-set(FIELDS):raise ValueError('目录patch包含不允许字段')
                full={k:row[k] for k in LEGACY_FIELDS if k in row}
                full.update(changes,service=code,expected_revision=payload['expected_revision'])
                if payload.get('reason') is not None:full['catalog_reason']=label(payload['reason'])
                return self.pilot.handle('POST','services',tenant,user,full)
            if action!='service_archive':raise ValueError('未知目录操作')
            if set(payload)-{'service','expected_revision','request_id','reason'}:raise ValueError('不支持的归档字段')
            request=identifier(payload.get('request_id'));reason=label(payload.get('reason'))
            signature=json.dumps([code,payload.get('expected_revision'),reason],ensure_ascii=False)
            previous=self.pilot.get(tenant,'service_archive_request',code+'/'+request)
            if previous:
                if previous['signature']!=signature:raise CatalogError('request_conflict','归档请求ID已用于不同内容')
                return dict(previous['result'],replayed=True)
            self.require_active(tenant,code);self.expected(row,payload,True)
            incoming=[r['code'] for r in self.all(tenant) if self.active(r) and code in r.get('dependencies',[])]
            if incoming:raise CatalogError('active_dependents','仍有active服务依赖该服务',details={'services':incoming[:32]})
            if any(i['state'] in ('open','acknowledged') for i in self.pilot.incidents(tenant,code)):
                raise CatalogError('active_incidents','仍有活动事故，须先恢复')
            with self.pilot.platform.repo.transaction():
                self.occupy(tenant,row,now,user)
                if not self.pilot.get(tenant,'service_revision',code+':'+str(row.get('catalog_revision',1))):
                    self.snapshot(tenant,row,now,user,'legacy_baseline')
                saved=self.pilot.put(tenant,'service',code,dict(lifecycle='archived',catalog_revision=row.get('catalog_revision',1)+1,
                    archived_at=now,archived_by=user,archive_reason=reason,catalog_updated_at=now),user)
                self.snapshot(tenant,saved,now,user,'archived')
                result=dict(self.view(saved),archive_request_id=request,replayed=False)
                self.pilot.put(tenant,'service_archive_request',code+'/'+request,dict(code=code,signature=signature,result=result),user)
                return result

    def read(self,action,tenant,payload):
        from service.sre_pilot import identifier
        rows=self.all(tenant);ring,_=cycles(self.graph(rows))
        if action in ('service_detail','service_revisions'):
            code=identifier(payload.get('service'))
            row=self.pilot.get(tenant,'service',code)
            if not row:raise CatalogError('service_not_found','服务不存在',404)
            if action=='service_detail':
                return dict(self.view(row,ring,rows),incoming_dependencies=[r['code'] for r in rows if code in r.get('dependencies',[])])
            revisions=sorted(self.pilot.rows(tenant,'service_revision',code),key=lambda r:r['catalog_revision'],reverse=True)
            cursor=payload.get('cursor')
            try:
                before=int(cursor) if cursor not in (None,'') else None
                limit=int(payload.get('limit') or 100)
            except (ValueError,TypeError):raise ValueError('无效分页参数') from None
            if not 1<=limit<=100:raise ValueError('limit范围1–100')
            if before is not None:revisions=[r for r in revisions if r['catalog_revision']<before]
            return {'revisions':revisions[:limit],'next_cursor':str(revisions[limit-1]['catalog_revision']) if len(revisions)>limit else None}
        state=payload.get('lifecycle') or 'active'
        if state not in ('active','archived','all'):raise ValueError('lifecycle只支持active/archived/all')
        try:limit=int(payload.get('limit') or 100)
        except (TypeError,ValueError):raise ValueError('limit范围1–100') from None
        if not 1<=limit<=100:raise ValueError('limit范围1–100')
        cursor=payload.get('cursor') or ''
        if cursor:identifier(cursor)
        key,value=payload.get('label_key'),payload.get('label_value')
        selected=[r for r in sorted(rows,key=lambda r:(r['code'],r['id'])) if r['code']>cursor
                  and (state=='all' or r.get('lifecycle','active')==state)
                  and all(not payload.get(k) or r.get('code' if k=='service' else k)==payload[k] for k in ('service','owner','environment'))
                  and (not key or key in r.get('labels',{}) and (value in (None,'') or r['labels'][key]==value))]
        return {'services':[self.view(r,ring,rows) for r in selected[:limit]],
                'next_cursor':selected[limit-1]['code'] if len(selected)>limit else None}
