"""Stage 31 — 多租户资源配额与限流（本地替身，事实回源）。

配额口径全部回源 `pilot.rows` / `ext_entities` 的真实记录数；没有配额策略或
没有可回源数据时返回 ``status="unknown"``，绝不当作无限放行，也不把缺失
写成 0。限流采用令牌桶口径：容量=策略 limit，已消耗令牌=回源到的真实记录
数；超限只拒绝新的申请，不删除、不丢弃已经接收的数据。

所有写操作带 request_id 幂等（规范化指纹）+ expected_version CAS + 不可变
history + iam.audit（detail 为 json.dumps 字符串）。租户键来自会话，载荷中
的 user 字段一律用会话用户覆盖。真实 MySQL / 生产环境未验证，输出均标注
``environment="local-substitute"`` 与 limitations。
"""
from __future__ import annotations

import hashlib
import json
import re

from service.sre_catalog import CatalogError

UNKNOWN = "unknown"
LOCAL = "local-substitute"
K_POLICY = "quota_policy"          # entity kind = pilot_quota_policy

WRITE_ACTIONS = ("quota_policy_set", "quota_check")
READ_ACTIONS = ("quota_policy_get", "quota_policy_list", "quota_usage")
ACTIONS = WRITE_ACTIONS + READ_ACTIONS

_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")
LIMITATIONS = [
    "environment=local-substitute：仅临时 SQLite 与环回 HTTP 验证；真实 MySQL / 生产环境未验证。",
    "配额口径回源 pilot.rows(tenant,kind,service) 的真实 ext_entities 记录数；pilot.rows 自身有硬上限，超限返回 unknown 而非估算。",
    "令牌桶容量取策略 limit，消耗量取已落库真实记录数；本模块不落库预占、不删除或丢弃已接收数据，拒绝仅为准入建议。",
    "没有配额策略或策略未配置某 kind 时返回 unknown 且 allowed=False，不等于无限放行，也不补造 0。",
    "中心化接线（api.py/ext.py/sre_pilot.py）由 lead 负责；本模块只在实例级测试 shim 中被分派。",
]


class QuotaError(CatalogError):
    """CatalogError 子类：status 默认 400；权限拒绝等显式传 status=403。"""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(code, message, status, details)


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise QuotaError("invalid_" + field, "%s 必须为 1–80 位合法标识" % field)
    return value


def _nonnegative_int(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value or value < 0:
        raise QuotaError("invalid_" + field, "%s 必须为非负整数" % field)
    return int(value)


def _fingerprint(action, tenant, payload):
    """Stable body identity; expected_version/request_id are excluded."""
    body = {k: v for k, v in payload.items()
            if k not in ("expected_version", "request_id")}
    raw = json.dumps({"action": action, "tenant": tenant, "body": body},
                     sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _history(row, action, now, actor, details):
    entries = list((row or {}).get("history") or [])
    entries.append({"action": action, "ts": now, "actor": actor, "details": details})
    return entries


def _limit_map(payload):
    limits = payload.get("limits")
    if not isinstance(limits, dict) or not limits:
        raise QuotaError("invalid_limits", "limits 必须为非空对象（kind -> 非负整数）")
    out = {}
    for kind, value in limits.items():
        out[_ident(kind, "kind")] = _nonnegative_int(value, "limit")
    return out


class QuotaService:
    """租户配额策略与令牌桶准入判定；所有数字回源真实记录。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock

    # ---------- 内部：租户隔离 / 幂等 / CAS / 审计 ----------
    def _get(self, tenant, external):
        row = self.pilot.get(tenant, K_POLICY, external)
        if row and row.get("tenant") != tenant:
            return None
        return row

    def _replay(self, row, payload, action, tenant):
        rid = payload.get("request_id")
        if not row or not rid or row.get("request_id") != rid:
            return None
        if row.get("request_fingerprint") != _fingerprint(action, tenant, payload):
            raise QuotaError("idempotency_conflict", "相同 request_id 的请求内容不同", 409)
        return row

    def _audit(self, user, action, tenant, target, details):
        iam = self.platform.iam
        if iam:
            # detail 必须是字符串：iam.audit -> repo.add_audit 直接写入 TEXT 列。
            iam.audit(user, action, json.dumps(details, ensure_ascii=False, sort_keys=True),
                      tenant=tenant, module="sre_quota", target=target)

    def _check_recorded(self, tenant, user, action, verdict, details):
        """拒绝也是一次准入决定：用独立 request_id 落库并审计，不丢弃任何已接收数据。"""
        rid = verdict.get("request_id")
        if not rid:
            return verdict
        payload = {"request_id": rid, "decision": verdict.get("reason", UNKNOWN),
                   "target_kind": verdict.get("kind"), "kind": verdict.get("kind"),
                   "target_service": verdict.get("service"), "service": verdict.get("service"),
                   "cost": verdict.get("required_tokens"), "allowed": verdict.get("allowed"),
                   "used": verdict.get("used"), "limit": verdict.get("limit")}
        with self.platform.repo.transaction():
            self.pilot.put(tenant, "quota_check", rid, payload, user)
            self._audit(user, "quota_check", tenant, rid,
                        {"tenant": tenant, "request_id": rid, "decision": verdict.get("reason"),
                         "allowed": verdict.get("allowed"), **details})
        return verdict

    def _write_policy(self, tenant, payload, user, action, now):
        limits = _limit_map(payload)
        external = tenant  # 业务键=租户；pilot.key 已含 tenant，跨租户不可见。
        previous = self._get(tenant, external)
        body = dict(payload)
        body["user"] = user  # 会话用户为准，杜绝载荷 user 伪造。
        replay = self._replay(previous, body, action, tenant)
        if replay is not None:
            return replay
        current = int((previous or {}).get("version", 0) or 0)
        expected = payload.get("expected_version")
        # expected_version 是乐观锁基线：首写可省略或传 0，再次写入传当前 version。
        # 注意：request_id 幂等优先于 CAS —— 同一请求重放不得被同一批次写入
        # 抬高的 version 误判为 stale。
        if expected is not None:
            expected = _nonnegative_int(expected, "expected_version")
            if expected != current:
                raise QuotaError("version_conflict", "记录已更新，请刷新后重试", 409,
                                 {"current_version": current, "expected_version": expected})
        elif previous is not None:
            # 未提供基线时禁止静默覆盖既有配额。
            raise QuotaError("version_conflict", "更新配额必须提供 expected_version", 409,
                             {"current_version": current, "expected_version": None})
        version = current + 1
        record = {
            "kind": K_POLICY, "code": tenant, "name": "quota:" + tenant,
            "tenant": tenant, "limits": limits, "version": version,
            "actor": user, "user": user, "ts": now,
            "request_id": payload.get("request_id"),
            "request_fingerprint": _fingerprint(action, tenant, body),
            "history": _history(previous, action, now, user,
                                {"version": version, "limits": limits}),
        }
        with self.platform.repo.transaction():
            self.pilot.put(tenant, K_POLICY, external, record, user)
            self._audit(user, action, tenant, external,
                        {"tenant": tenant, "limits": limits, "version": version,
                         "request_id": payload.get("request_id")})
        return self._get(tenant, external) or record

    # ---------- 内部：事实回源 ----------
    def _count(self, tenant, kind, service):
        try:
            rows = self.pilot.rows(tenant, kind, service, None, None) or []
        except (ValueError, TypeError) as exc:
            return None, "count_unavailable:" + str(exc)
        caliber = "pilot.rows(tenant=%s,kind=%s,service=%s)" % (tenant, kind, service)
        return len(rows), caliber

    def _policy_for(self, tenant, payload):
        row = self._get(tenant, tenant)
        if not row:
            return None, {"status": UNKNOWN, "source": "missing",
                          "reason": "no_quota_policy"}
        limits = row.get("limits")
        if not isinstance(limits, dict):
            return None, {"status": UNKNOWN, "source": "missing",
                          "reason": "no_quota_limits"}
        return row, None

    def _unknown(self, tenant, action, reason, **extra):
        out = {"status": UNKNOWN, "allowed": False, "tenant": tenant,
               "action": action, "reason": reason, "source": "missing",
               "environment": LOCAL, "limitations": list(LIMITATIONS)}
        out.update(extra)
        return out

    # ---------- 业务动作 ----------
    def policy_set(self, tenant, payload, user, now):
        row = self._write_policy(tenant, payload, user, "quota_policy_set", now)
        return {"status": "ok", "tenant": tenant, "limits": row.get("limits"),
                "version": row.get("version"), "request_id": row.get("request_id"),
                "replayed": bool(payload.get("request_id") and
                                 row.get("request_id") == payload["request_id"] and
                                 row.get("version", 0) <= int(payload.get("expected_version") or 0) + 1),
                "environment": LOCAL, "limitations": list(LIMITATIONS)}

    def policy_get(self, tenant, payload):
        row, missing = self._policy_for(tenant, payload)
        if missing:
            return self._unknown(tenant, "quota_policy_get", missing["reason"])
        kind = payload.get("kind")
        if kind not in (None, ""):
            kind = _ident(kind, "kind")
            if kind not in row["limits"]:
                return self._unknown(tenant, "quota_policy_get", "kind_not_configured",
                                     kind=kind)
            return {"status": "ok", "tenant": tenant, "kind": kind,
                    "limit": row["limits"][kind], "version": row.get("version"),
                    "actor": row.get("actor"), "updated_at": row.get("ts"),
                    "source": "pilot.get:quota_policy", "environment": LOCAL,
                    "limitations": list(LIMITATIONS)}
        return {"status": "ok", "tenant": tenant, "limits": row["limits"],
                "version": row.get("version"), "request_id": row.get("request_id"),
                "source": "pilot.get:quota_policy", "environment": LOCAL,
                "limitations": list(LIMITATIONS)}

    def policy_list(self, tenant):
        try:
            rows = self.pilot.rows(tenant, K_POLICY, None, None, None) or []
        except (ValueError, TypeError) as exc:
            return self._unknown(tenant, "quota_policy_list", "list_unavailable:" + str(exc))
        if not rows:
            return self._unknown(tenant, "quota_policy_list", "no_quota_policy", policies=[])
        return {"status": "ok", "tenant": tenant,
                "policies": [{"tenant": r.get("tenant"), "limits": r.get("limits"),
                              "version": r.get("version")} for r in rows],
                "count": len(rows), "source": "pilot.rows:quota_policy",
                "environment": LOCAL, "limitations": list(LIMITATIONS)}

    def check(self, tenant, payload, user, now):
        """Token-bucket admission: reject over-limit only, never drop stored data."""
        row, missing = self._policy_for(tenant, payload)
        if missing:
            return self._unknown(tenant, "quota_check", missing["reason"])
        kind = _ident(payload.get("kind"), "kind")
        if kind not in row["limits"]:
            return self._unknown(tenant, "quota_check", "kind_not_configured", kind=kind)
        service = payload.get("service")
        if service in (None, ""):
            service = None
        else:
            service = _ident(service, "service")
        cost = payload.get("cost", 1)
        cost = _nonnegative_int(cost, "cost")
        if cost < 1:
            raise QuotaError("invalid_cost", "cost 必须为正整数")
        limit = row["limits"][kind]
        used, caliber = self._count(tenant, kind, service)
        if used is None:
            return self._unknown(tenant, "quota_check", caliber, kind=kind,
                                 limit=limit, cost=cost, caliber={"source": caliber})
        tokens = max(0, limit - used)
        # 令牌桶口径：桶容量=limit，当前令牌=limit-已真实落库记录数。
        # 准入时扣减本次请求的 cost 枚令牌；只在内存判定，不落库、不丢弃已接收数据。
        allowed = cost <= tokens
        remaining = max(0, tokens - cost) if allowed else tokens
        reason = ("within_quota" if allowed else
                  "quota_exhausted" if limit else "quota_zero")
        verdict = {
            "status": "ok", "allowed": allowed, "tenant": tenant,
            "actor": user, "kind": kind, "service": service,
            "limit": limit, "used": used, "tokens": tokens,
            "required_tokens": cost, "remaining": remaining, "reason": reason,
            "token_bucket": {"capacity": limit, "available_before": tokens,
                             "requested_tokens": cost,
                             "available_after": remaining,
                             "refill": "usage_derived(limit-used);time_refill=unknown"},
            "caliber": {"source": "pilot.rows", "entity_kind": "pilot_" + kind,
                        "filters": {"tenant": tenant, "service": service,
                                    "since": None, "until": None},
                        "expression": caliber},
            "policy_version": row.get("version"), "checked_at": now,
            "request_id": payload.get("request_id"),
            "environment": LOCAL, "limitations": list(LIMITATIONS),
        }
        return self._check_recorded(tenant, user, "quota_check", verdict,
                                    {"caliber": verdict["caliber"]})

    def usage(self, tenant, payload):
        row, missing = self._policy_for(tenant, payload)
        if missing:
            return self._unknown(tenant, "quota_usage", missing["reason"])
        only = payload.get("kind")
        if only is not None:
            only = _ident(only, "kind")
        items, incomplete = [], []
        for kind, limit in sorted(row["limits"].items()):
            if only is not None and kind != only:
                continue
            service = payload.get("service")
            if service in ("", None):
                service = None
            else:
                service = _ident(service, "service")
            used, caliber = self._count(tenant, kind, service)
            if used is None:
                incomplete.append(kind)
                items.append({"kind": kind, "status": UNKNOWN, "limit": limit,
                              "used": UNKNOWN, "remaining": UNKNOWN, "source": caliber})
                continue
            remaining = max(0, limit - used)
            items.append({"kind": kind, "status": "ok", "limit": limit, "used": used,
                          "remaining": remaining, "source": caliber,
                          "caliber": {"entity_kind": "pilot_" + kind, "service": service}})
        return {
            "status": UNKNOWN if incomplete else "ok",
            "tenant": tenant, "items": items,
            "policy_version": row.get("version"),
            "unavailable_kinds": incomplete,
            "environment": LOCAL, "limitations": list(LIMITATIONS),
        }

    # ---------- 分派 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        p = dict(payload or {})
        if method not in ("GET", "POST"):
            raise QuotaError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise QuotaError("unknown_action", "未知配额动作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            # IAM 不可用一律拒绝，绝不默认放行。
            raise QuotaError("permission_denied", "无配额权限（IAM 不可用）", 403)
        if action in WRITE_ACTIONS:
            p["user"] = user  # 写动作载荷身份一律由会话用户覆盖。
            if not iam.check(user, "sre_source:configure"):
                raise QuotaError("permission_denied", "无配额写入权限", 403)
        else:
            # IAM 前缀规则下 sre:* 不匹配 sre_health:read，故显式放行。
            if not (iam.check(user, "sre_health:read") or iam.check(user, "sre:*")):
                raise QuotaError("permission_denied", "无配额读取权限", 403)
        when = self.clock() if now is None else now
        # 动作级错误以数据返回（status=error），与 sre_performance 同口径；
        # 只有权限/方法/未知动作作为异常上抛，由 api.py 映射 HTTP 状态。
        try:
            if action == "quota_policy_set":
                return self.policy_set(tenant, p, user, when)
            if action == "quota_check":
                return self.check(tenant, p, user, when)
            if action == "quota_policy_get":
                return self.policy_get(tenant, p)
            if action == "quota_policy_list":
                return self.policy_list(tenant)
            if action == "quota_usage":
                return self.usage(tenant, p)
        except QuotaError as exc:
            return {"status": "error", "code": exc.code, "error": str(exc),
                    "details": exc.details, "tenant": tenant,
                    "environment": LOCAL, "limitations": list(LIMITATIONS)}
        raise QuotaError("unknown_action", "未知配额动作", 404)
