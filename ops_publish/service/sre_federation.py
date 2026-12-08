"""阶段37：多集群/区域联邦视图（只读聚合，不执行、不臆造）。

设计约束（与证据一致）：
  * 联邦目录与成员来自显式注册，存于 pilot 实体（pilot_federation /
    pilot_federation_request），跨租户读取一律带 session tenant；载荷中的
    tenant / user 覆盖字段不采信。
  * 资产可见性双重校验：成员注册时授予的权限必须覆盖资产的 required_permission，
    且当前调用方通过 IAM 持有该权限；任一不满足即过滤，只累计 filtered_count，
    不把被过滤资产的名称/指纹写入任何返回字段。
  * 聚合视图按 asset_id 去重（同一联邦内）：指纹相同标 ok，指纹不同标 conflict
    并并列保留全部 occurrence，绝不静默合并。
  * 成员不可达 / 全部资产被过滤 / 联邦不存在 → overall_status partial/unknown，
    impact_conclusion 恒为 None（不臆造「无影响」）。
  * 计算是确定性的：无随机、无 sleep、无网络、无生产 I/O，读操作不写实体。
  * 注册/撤销经 iam.audit 留痕，detail 为 JSON 字符串（避免 sqlite 绑定 dict）。
"""
from __future__ import annotations

import json
import re
from copy import deepcopy

from service.sre_pilot import identifier

READ_PERM = "sre_health:read"
WIDE_READ = "sre:*"
WRITE_PERM = "sre_source:configure"
UNKNOWN = "unknown"
OK = "ok"
PARTIAL = "partial"
CONFLICT = "conflict"

_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")


class FederationError(ValueError):
    """联邦视图的结构化错误。"""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise FederationError("invalid_" + field,
                              "%s 必须为 1–80 个字母、数字或 ._:-" % field)
    return value


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False)


def _strings(value, field):
    if value is None:
        return []
    if not isinstance(value, list):
        raise FederationError("invalid_" + field, field + " 必须为数组")
    out = []
    for item in value:
        if not isinstance(item, str):
            raise FederationError("invalid_" + field, field + " 元素必须为字符串")
        out.append(item)
    return out


class FederationService:
    """联邦目录与聚合视图；所有写操作经会话身份与显式权限校验。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock

    # ---------- 校验 ----------
    def _asset(self, raw):
        if not isinstance(raw, dict):
            raise FederationError("invalid_asset", "资产必须为对象")
        asset_id = _ident(raw.get("asset_id"), "asset_id")
        fingerprint = raw.get("fingerprint", "")
        if not isinstance(fingerprint, str):
            raise FederationError("invalid_fingerprint", "fingerprint 必须为字符串")
        required = raw.get("required_permission", READ_PERM)
        if not isinstance(required, str) or not required:
            raise FederationError("invalid_required_permission",
                                  "required_permission 必须为非空字符串")
        out = {
            "asset_id": asset_id,
            "name": str(raw.get("name") or asset_id),
            "fingerprint": fingerprint,
            "required_permission": required,
        }
        if raw.get("source_tenant"):
            out["source_tenant"] = _ident(raw["source_tenant"], "source_tenant")
        return out

    def _member(self, raw):
        if not isinstance(raw, dict):
            raise FederationError("invalid_member", "成员必须为对象")
        reachable = raw.get("reachable", False)
        if not isinstance(reachable, bool):
            raise FederationError("invalid_reachable", "reachable 必须为布尔值")
        region = raw.get("region", "")
        if region and not isinstance(region, str):
            raise FederationError("invalid_region", "region 必须为字符串")
        return {
            "member_id": _ident(raw.get("member_id"), "member_id"),
            "source_tenant": _ident(raw.get("source_tenant"), "source_tenant"),
            "region": region,
            "reachable": reachable,
            "granted_permissions": _strings(raw.get("granted_permissions"),
                                            "granted_permissions"),
            "visible_tenants": _strings(raw.get("visible_tenants"),
                                        "visible_tenants"),
            "assets": [self._asset(a) for a in (raw.get("assets") or [])],
        }

    def _audit(self, tenant, user, action, detail):
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            return
        iam.audit(user, action, _canonical(detail), tenant=tenant,
                  module="sre_federation", target=str(detail.get("federation_id") or "")[:80])

    # ---------- 注册 ----------
    def _register(self, tenant, user, payload, now):
        federation_id = _ident(payload.get("federation_id"), "federation_id")
        name = payload.get("name") or federation_id
        if not isinstance(name, str):
            raise FederationError("invalid_name", "name 必须为字符串")
        raw_members = payload.get("members")
        if not isinstance(raw_members, list):
            raise FederationError("invalid_members", "members 必须为数组")
        members = [self._member(m) for m in raw_members]
        request_id = payload.get("request_id")
        request_external = None
        if request_id is not None:
            request_id = _ident(request_id, "request_id")
            request_external = federation_id + "/" + request_id
        request = {k: v for k, v in payload.items() if k != "user"}

        repo = getattr(self.platform, "repo", None)
        with self.pilot.lock:
            if request_external:
                prior = self.pilot.get(tenant, "federation_request", request_external)
                if prior:
                    if prior.get("request_sha") != _canonical(request):
                        raise FederationError("federation_request_conflict",
                                              "请求 ID 已用于不同载荷", 409)
                    return dict(prior["result"], replayed=True)
            existing = self.pilot.get(tenant, "federation", federation_id)
            revision = int(existing.get("revision", 0)) + 1 if existing else 1
            record = {
                "federation_id": federation_id,
                "name": name,
                "members": members,
                "revision": revision,
                "created_at": existing.get("created_at", now) if existing else now,
                "updated_at": now,
                "actor": user,
                "code": federation_id,
            }
            result = {
                "status": OK, "federation_id": federation_id,
                "member_count": len(members), "actor": user, "tenant": tenant,
                "revision": revision, "replayed": False, "ts": now,
            }
            if repo is not None:
                with repo.transaction():
                    self.pilot.put(tenant, "federation", federation_id, record, user)
                    if request_external:
                        self.pilot.put(tenant, "federation_request", request_external,
                                       {"code": federation_id,
                                        "request_sha": _canonical(request),
                                        "request": deepcopy(request),
                                        "result": result}, user)
            else:
                self.pilot.put(tenant, "federation", federation_id, record, user)
                if request_external:
                    self.pilot.put(tenant, "federation_request", request_external,
                                   {"code": federation_id,
                                    "request_sha": _canonical(request),
                                    "request": deepcopy(request),
                                    "result": result}, user)
        self._audit(tenant, user, "federation_registered",
                    {"federation_id": federation_id, "actor": user,
                     "revision": revision, "member_count": len(members)})
        return result

    # ---------- 撤销 ----------
    def _revoke(self, tenant, user, payload, now):
        federation_id = _ident(payload.get("federation_id"), "federation_id")
        member_id = payload.get("member_id")
        if member_id not in (None, ""):
            member_id = _ident(member_id, "member_id")
        else:
            member_id = None
        repo = getattr(self.platform, "repo", None)
        with self.pilot.lock:
            existing = self.pilot.get(tenant, "federation", federation_id)
            if not existing:
                raise FederationError("federation_unknown", "联邦不存在", 404)
            members = existing.get("members", [])
            if member_id:
                remaining = [m for m in members if m["member_id"] != member_id]
                if len(remaining) == len(members):
                    return {"status": OK, "federation_id": federation_id,
                            "member_count": len(members), "actor": user,
                            "tenant": tenant, "replayed": True, "ts": now}
            else:
                remaining = []
                if not members:
                    return {"status": OK, "federation_id": federation_id,
                            "member_count": 0, "actor": user, "tenant": tenant,
                            "replayed": True, "ts": now}
            revision = int(existing.get("revision", 0)) + 1
            record = dict(existing)
            record.update({"members": remaining, "revision": revision,
                           "updated_at": now, "actor": user, "code": federation_id})
            result = {"status": OK, "federation_id": federation_id,
                      "member_count": len(remaining), "actor": user,
                      "tenant": tenant, "revision": revision,
                      "replayed": False, "ts": now}
            if repo is not None:
                with repo.transaction():
                    self.pilot.put(tenant, "federation", federation_id, record, user)
            else:
                self.pilot.put(tenant, "federation", federation_id, record, user)
        self._audit(tenant, user,
                    "federation_member_revoked" if member_id else "federation_revoked",
                    {"federation_id": federation_id, "member_id": member_id,
                     "actor": user, "revision": revision})
        return result

    # ---------- 可见性 ----------
    def _visible_assets(self, tenant, user, members):
        """返回 (可见 occurrence 列表, 被过滤数量, 不可达成员列表)。

        被过滤资产只计数，不返回名称/指纹，避免泄漏其存在。
        """
        iam = getattr(self.platform, "iam", None)
        occurrences = []
        filtered = 0
        unreachable = []
        for member in members:
            assets = member.get("assets", [])
            if not member.get("reachable"):
                filtered += len(assets)
                if tenant in member.get("visible_tenants", []):
                    unreachable.append({
                        "member_id": member["member_id"],
                        "source_tenant": member["source_tenant"],
                        "region": member.get("region", ""),
                    })
                continue
            if tenant not in member.get("visible_tenants", []):
                filtered += len(assets)
                continue
            granted = set(member.get("granted_permissions", []))
            for asset in assets:
                required = asset["required_permission"]
                if required not in granted:
                    filtered += 1
                    continue
                if iam is None or not iam.check(user, required):
                    filtered += 1
                    continue
                occurrences.append({
                    "asset_id": asset["asset_id"],
                    "name": asset["name"],
                    "fingerprint": asset["fingerprint"],
                    "required_permission": required,
                    "member_id": member["member_id"],
                    "source_tenant": asset.get("source_tenant") or member["source_tenant"],
                    "region": member.get("region", ""),
                })
        occurrences.sort(key=lambda o: (o["asset_id"], o["member_id"],
                                        o["source_tenant"], o["fingerprint"]))
        unreachable.sort(key=lambda m: (m["member_id"], m["source_tenant"]))
        return occurrences, filtered, unreachable

    # ---------- 目录 ----------
    def _members(self, tenant, user, payload, now):
        federation_id = _ident(payload.get("federation_id"), "federation_id")
        record = self.pilot.get(tenant, "federation", federation_id)
        if not record:
            return {"status": UNKNOWN, "federation_id": federation_id,
                    "members": [], "filtered_count": 0, "member_count": 0,
                    "impact_conclusion": None, "ts": now}
        members = record.get("members", [])
        occurrences, filtered, _ = self._visible_assets(tenant, user, members)
        by_member = {}
        for occurrence in occurrences:
            by_member.setdefault(occurrence["member_id"], []).append({
                "asset_id": occurrence["asset_id"], "name": occurrence["name"],
                "fingerprint": occurrence["fingerprint"],
                "required_permission": occurrence["required_permission"],
                "source_tenant": occurrence["source_tenant"],
            })
        visible = []
        for member in sorted(members, key=lambda m: m["member_id"]):
            if tenant not in member.get("visible_tenants", []):
                continue
            assets = by_member.get(member["member_id"], [])
            assets.sort(key=lambda a: a["asset_id"])
            visible.append({
                "member_id": member["member_id"],
                "source_tenant": member["source_tenant"],
                "region": member.get("region", ""),
                "reachable": member.get("reachable", False),
                "asset_count": len(assets),
                "assets": assets,
            })
        return {"status": OK, "federation_id": federation_id,
                "members": visible, "filtered_count": filtered,
                "member_count": len(visible), "impact_conclusion": None,
                "revision": record.get("revision", 0), "ts": now}

    # ---------- 聚合视图 ----------
    def _view(self, tenant, user, payload, now):
        federation_id = _ident(payload.get("federation_id"), "federation_id")
        record = self.pilot.get(tenant, "federation", federation_id)
        base = {"federation_id": federation_id, "impact_conclusion": None, "ts": now}
        if not record:
            return dict(base, status=UNKNOWN, overall_status=UNKNOWN, assets=[],
                        asset_count=0, conflict_count=0, filtered_count=0,
                        unreachable_members=[])
        members = record.get("members", [])
        occurrences, filtered, unreachable = self._visible_assets(tenant, user, members)
        grouped = {}
        for occurrence in occurrences:
            grouped.setdefault(occurrence["asset_id"], []).append(occurrence)
        assets = []
        for asset_id in sorted(grouped):
            items = sorted(grouped[asset_id],
                           key=lambda o: (o["member_id"], o["source_tenant"],
                                          o["fingerprint"]))
            fingerprints = {o["fingerprint"] for o in items}
            assets.append({
                "asset_id": asset_id,
                "status": CONFLICT if len(fingerprints) > 1 else OK,
                "occurrence_count": len(items),
                "occurrences": [{
                    "member_id": o["member_id"], "source_tenant": o["source_tenant"],
                    "region": o["region"], "name": o["name"],
                    "fingerprint": o["fingerprint"],
                    "required_permission": o["required_permission"],
                } for o in items],
            })
        conflict_count = sum(1 for a in assets if a["status"] == CONFLICT)
        reachable = [m for m in members if m.get("reachable")
                     and tenant in m.get("visible_tenants", [])]
        if not reachable or not assets:
            overall = UNKNOWN
        elif unreachable:
            overall = PARTIAL
        else:
            overall = OK
        return dict(base, status=overall, overall_status=overall, assets=assets,
                    asset_count=len(assets), conflict_count=conflict_count,
                    filtered_count=filtered, unreachable_members=unreachable,
                    revision=record.get("revision", 0))

    # ---------- 分发 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise FederationError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise FederationError("unknown_action", "未知联邦动作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise FederationError("permission_denied", "缺少 IAM，拒绝联邦请求", 403)
        if action in WRITE_ACTIONS:
            if method != "POST":
                raise FederationError("invalid_method", action + " 需要 POST")
            if not iam.check(user, WRITE_PERM):
                raise FederationError("permission_denied", "无联邦写入权限", 403)
            payload["user"] = user  # 载荷身份不采信，会话身份覆盖
        else:
            if method != "GET":
                raise FederationError("invalid_method", action + " 需要 GET")
            if not (iam.check(user, READ_PERM) or iam.check(user, WIDE_READ)):
                raise FederationError("permission_denied", "无联邦读取权限", 403)
        when = self.clock() if now is None else now
        if action == "federation_register":
            return self._register(tenant, user, payload, when)
        if action == "federation_revoke":
            return self._revoke(tenant, user, payload, when)
        if action == "federation_members":
            return self._members(tenant, user, payload, when)
        return self._view(tenant, user, payload, when)


ACTIONS = ("federation_register", "federation_revoke", "federation_members",
           "federation_view")
WRITE_ACTIONS = ("federation_register", "federation_revoke")
READ_ACTIONS = ("federation_members", "federation_view")
