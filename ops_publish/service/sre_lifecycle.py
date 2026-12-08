"""阶段25：操作审计完整性、归档保留、删除策略与凭证轮换。

设计边界：
- 审计事件以哈希链串联（每事件含 prev_hash / seq / hash），可逐条复算验真，篡改可定位；
- 归档是某一时间窗记录的不可变快照 + 清单指纹，恢复须先验证指纹；
- 删除不物理销毁必留证据：受保护类型只写墓碑 + 审计，原始证据仍在；
- 凭证轮换登记新旧版本，旧版本撤销后立即失效，可复算校验；
- 所有持久化只经 Pilot.get/put/rows，租户由 key(tenant,...) 隔离，锁内串行化；
- 缺数据一律 unknown / 拒删，不臆造历史，不冒称真机验证。
"""
import hashlib
import json
import uuid

from service.sre_catalog import CatalogError
from service.sre_pilot import identifier, label, number

# 这些类型的记录是必留证据，删除请求只能留墓碑，不能移除原始数据。
PROTECTED_KINDS = frozenset({
    "audit_event", "release_audit", "evidence", "incident", "run",
    "deletion_tombstone", "archive", "credential",
})
_AUDIT_FIELDS = ("seq", "prev_hash", "actor", "action", "target", "detail", "created_at")


class LifecycleError(ValueError):
    pass


def _digest(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class Lifecycle:
    def __init__(self, pilot):
        self.pilot = pilot

    # ---------- 审计哈希链 ----------

    def _head(self, tenant, scope):
        return self.pilot.get(tenant, "audit_chain_head", scope)

    def audit_append(self, tenant, scope, actor, action, target, detail, now):
        """向审计链追加一条事件，返回带 hash/seq 的事件对象。"""
        scope = label(scope)
        actor = label(actor)
        action = label(action)
        target = label(target)
        detail = detail if isinstance(detail, dict) else {"value": str(detail)}
        with self.pilot.lock:
            head = self._head(tenant, scope) or {"seq": 0, "hash": "0" * 64}
            seq = head["seq"] + 1
            event = dict(seq=seq, prev_hash=head["hash"], actor=actor, action=action,
                         target=target, detail=detail, created_at=now, scope=scope)
            event["hash"] = _digest([event[k] for k in _AUDIT_FIELDS])
            external = "%s/%s/%012d" % (scope, action.replace(" ", "_"), seq)
            self.pilot.put(tenant, "audit_event", external, event, actor)
            self.pilot.put(tenant, "audit_chain_head", scope,
                           {"seq": seq, "hash": event["hash"], "scope": scope}, actor)
            iam = getattr(self.pilot.platform, "iam", None)
            if iam is not None and hasattr(iam, "audit"):
                iam.audit(actor, action,
                          detail=json.dumps(detail, ensure_ascii=False, sort_keys=True),
                          tenant=tenant, module="sre_lifecycle", target=target)
            return event

    def verify_chain(self, tenant, scope):
        """逐条复算哈希与链接，返回完整性结论与首个异常位置。"""
        scope = label(scope)
        rows = self.pilot.rows(tenant, "audit_event", None)
        events = sorted((r for r in rows if r.get("scope") == scope),
                        key=lambda r: (int(r.get("seq", 0)), r.get("created_at", 0)))
        head = self._head(tenant, scope)
        expected_prev = "0" * 64
        issues = []
        for pos, event in enumerate(events):
            computed = _digest([event.get(k) for k in _AUDIT_FIELDS])
            if event.get("hash") != computed:
                issues.append({"seq": event.get("seq"), "reason": "hash_mismatch"})
            if event.get("prev_hash") != expected_prev:
                issues.append({"seq": event.get("seq"), "reason": "link_mismatch"})
            expected_prev = event.get("hash")
        tail_seq = events[-1]["seq"] if events else 0
        complete = not issues and (head is None and tail_seq == 0 or
                                   head is not None and head["seq"] == tail_seq and
                                   head["hash"] == expected_prev)
        return dict(scope=scope, count=len(events), tail_seq=tail_seq,
                    head=head, complete=bool(complete), issues=issues)

    def audit_query(self, tenant, payload, now):
        """审计查询：按 scope 隔离，跨 scope 不返回。"""
        scope = label(payload.get("scope"))
        rows = sorted((r for r in self.pilot.rows(tenant, "audit_event", None)
                       if r.get("scope") == scope),
                      key=lambda r: (int(r.get("seq", 0)), r.get("created_at", 0)))
        return dict(scope=scope, count=len(rows), events=rows,
                    integrity=self.verify_chain(tenant, scope))

    # ---------- 归档保留 ----------

    def archive(self, tenant, payload, now, user):
        kind = identifier(payload.get("kind"))
        service = identifier(payload.get("service"))
        window = payload.get("window") or {}
        if not isinstance(window, dict) or "from" not in window or "to" not in window:
            raise LifecycleError("归档窗口须含 from/to")
        begin = number(window["from"], 0, 1e18)
        end = number(window["to"], 0, 1e18)
        if end < begin:
            raise LifecycleError("归档窗口 to 须不小于 from")
        rows = self.pilot.rows(tenant, kind, service, begin, end + 1)
        manifest = _digest({"kind": kind, "service": service, "from": begin, "to": end,
                            "rows": [r.get("id") for r in rows]})
        archive_id = identifier(payload.get("archive_id") or
                                ("arc-" + uuid.uuid4().hex[:12]))
        if self.pilot.get(tenant, "archive", archive_id) is not None:
            request = payload.get("request_id")
            if not request:
                raise LifecycleError("归档ID已存在")
            existing = self.pilot.get(tenant, "archive_request", label(request))
            if existing and existing.get("archive_id") == archive_id:
                stored = self.pilot.get(tenant, "archive", archive_id)
                return dict(stored, replayed=True) if stored else dict(existing, replayed=True)
            raise LifecycleError("归档ID已存在")
        record = dict(id=archive_id, archive_id=archive_id, target_kind=kind, service=service,
                      window_from=begin, window_to=end, row_count=len(rows), manifest=manifest,
                      rows=rows, created_at=now, actor=user)
        self.pilot.put(tenant, "archive", archive_id, record, user)
        if payload.get("request_id"):
            self.pilot.put(tenant, "archive_request", label(payload["request_id"]),
                           {"archive_id": archive_id, "request": dict(payload)}, user)
        self.audit_append(tenant, "lifecycle", user, "archive_created", archive_id,
                          {"kind": kind, "service": service, "manifest": manifest}, now)
        return dict(record, replayed=False)

    def restore_verify(self, tenant, payload, now, user):
        """验证归档清单指纹；apply=1 时才把快照写回，默认只读校验。"""
        archive_id = identifier(payload.get("archive_id"))
        record = self.pilot.get(tenant, "archive", archive_id)
        if record is None:
            raise LifecycleError("归档不存在")
        expected = record.get("manifest")
        actual = _digest({"kind": record["target_kind"], "service": record["service"],
                          "from": record["window_from"], "to": record["window_to"],
                          "rows": [r.get("id") for r in record.get("rows", [])]})
        valid = expected == actual
        result = dict(archive_id=archive_id, valid=valid, expected=expected, actual=actual,
                      row_count=record.get("row_count"), restored=[])
        if valid and payload.get("apply") == 1:
            for row in record.get("rows", []):
                self.pilot.put(tenant, record["target_kind"], row.get("id"), dict(row), user)
            result["restored"] = [r.get("id") for r in record.get("rows", [])]
            self.audit_append(tenant, "lifecycle", user, "archive_restored", archive_id,
                              {"row_count": record.get("row_count")}, now)
        return result

    # ---------- 删除策略 ----------

    def delete_request(self, tenant, payload, now, user):
        kind = identifier(payload.get("kind"))
        external = identifier(payload.get("external"))
        reason = label(payload.get("reason"))
        request_id = identifier(payload.get("request_id"))
        if kind in PROTECTED_KINDS:
            self.audit_append(tenant, "lifecycle", user, "deletion_rejected",
                              kind + "/" + external, {"reason": "protected_kind"}, now)
            raise LifecycleError("受保护类型不可删除，仅保留证据")
        key = label(request_id)
        prior = self.pilot.get(tenant, "deletion_request", key)
        if prior:
            if prior.get("target_kind") != kind or prior.get("external") != external:
                raise LifecycleError("幂等键已用于不同删除请求")
            return dict(prior, replayed=True)
        target = self.pilot.get(tenant, kind, external)
        tombstone = dict(request_id=request_id, kind=kind, target_kind=kind, external=external,
                         reason=reason, existed=target is not None, status="tombstoned",
                         created_at=now, actor=user)
        self.pilot.put(tenant, "deletion_tombstone", request_id, tombstone, user)
        self.pilot.put(tenant, "deletion_request", key, tombstone, user)
        if target is not None:
            # 非受保护类型：不物理销毁，只标记删除状态，保留可追溯引用与历史。
            marked = dict(target)
            marked["deleted"] = True
            marked["deleted_at"] = now
            self.pilot.put(tenant, kind, external, marked, user)
        self.audit_append(tenant, "lifecycle", user, "deletion_tombstoned",
                          kind + "/" + external, {"reason": reason, "existed": target is not None}, now)
        return dict(tombstone, replayed=False)

    # ---------- 凭证轮换 ----------

    def register_credential(self, tenant, payload, now, user):
        cred_id = identifier(payload.get("credential_id"))
        scope = label(payload.get("scope"))
        if self.pilot.get(tenant, "credential", cred_id) is not None:
            raise LifecycleError("凭证已登记")
        record = dict(credential_id=cred_id, scope=scope, active_version=1,
                      versions={"1": {"status": "active", "issued_at": now}}, created_at=now)
        self.pilot.put(tenant, "credential", cred_id, record, user)
        self.audit_append(tenant, "lifecycle", user, "credential_registered", cred_id,
                          {"scope": scope}, now)
        return record

    def rotate_credential(self, tenant, payload, now, user):
        cred_id = identifier(payload.get("credential_id"))
        request_id = identifier(payload.get("request_id"))
        record = self.pilot.get(tenant, "credential", cred_id)
        if record is None:
            raise LifecycleError("凭证未登记")
        prior = self.pilot.get(tenant, "credential_rotation", label(request_id))
        if prior:
            if prior.get("credential_id") != cred_id:
                raise LifecycleError("幂等键已用于其他凭证")
            return dict(prior, replayed=True)
        old_version = record["active_version"]
        new_version = old_version + 1
        versions = dict(record["versions"])
        versions[str(old_version)] = {"status": "revoked", "revoked_at": now}
        versions[str(new_version)] = {"status": "active", "issued_at": now}
        updated = dict(record, active_version=new_version, versions=versions)
        self.pilot.put(tenant, "credential", cred_id, updated, user)
        result = dict(credential_id=cred_id, old_version=old_version,
                      new_version=new_version, revoked_at=now, replayed=False)
        self.pilot.put(tenant, "credential_rotation", label(request_id), result, user)
        self.audit_append(tenant, "lifecycle", user, "credential_rotated", cred_id,
                          {"old_version": old_version, "new_version": new_version}, now)
        return result

    def check_credential(self, tenant, payload, now):
        cred_id = identifier(payload.get("credential_id"))
        version = payload.get("version", "active")
        record = self.pilot.get(tenant, "credential", cred_id)
        if record is None:
            return dict(valid=False, status="unknown", reasons=["credential_unknown"])
        if version == "active":
            version = record["active_version"]
        entry = record["versions"].get(str(version))
        reasons = []
        if entry is None:
            reasons.append("version_unknown")
        elif entry.get("status") != "active":
            reasons.append("credential_revoked")
        return dict(valid=not reasons, credential_id=cred_id, version=version,
                    reasons=reasons,
                    status="active" if not reasons else "invalid")

    # ---------- 路由 ----------

    def handle(self, method, action, tenant, user, payload, now):
        with self.pilot.lock:
            if action == "audit_chain" and method == "GET":
                return self.audit_query(tenant, payload, now)
            if action == "archive" and method == "POST":
                return self.archive(tenant, payload, now, user)
            if action in ("archive_restore",) and method == "POST":
                return self.restore_verify(tenant, payload, now, user)
            if action == "deletion_request" and method == "POST":
                return self.delete_request(tenant, payload, now, user)
            if action == "credential_register" and method == "POST":
                return self.register_credential(tenant, payload, now, user)
            if action == "credential_rotate" and method == "POST":
                return self.rotate_credential(tenant, payload, now, user)
            if action == "credential_check" and method in ("GET", "POST"):
                return self.check_credential(tenant, payload, now)
            raise LifecycleError("未知生命周期操作")
