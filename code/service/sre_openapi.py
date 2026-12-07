"""阶段39 — 开放 API 与生态集成（自包含，中央接线由 lead 收口）。

事实边界：本模块只在本地 SQLite 夹具中登记开放端点/Webhook 订阅/回执/凭据轮换
留痕，并做校验；不发起任何真实网络请求，不生成、不读取真实密钥。所有导出值经
sre_diagnostics.redact 脱敏；缺记录返回 unknown/unknown 状态，不臆造。
"""
import hashlib
import json
import re

from service import sre_diagnostics as diagnostics

IDENT = re.compile(r"[A-Za-z0-9_.:/-]{1,120}\Z")
PATH = re.compile(r"/[A-Za-z0-9_.:/{}-]{0,200}\Z")
VERSION = re.compile(r"v?\d+(?:\.\d+){0,2}\Z")
METHODS = ("GET", "POST")
MUTATIONS = ("openapi_endpoint_register", "openapi_webhook_subscribe",
             "openapi_credential_rotate")

LIMITATIONS = [
    "本模块不发起真实 HTTP/Webhook 投递，不接入外部生态；仅管理本地登记与回执留痕",
    "不生成、不读取真实密钥；凭据轮换只校验阶段13/25 既有留痕，旧 credential_id 标 revoked",
    "所有导出值经 sre_diagnostics.redact 脱敏；secret/token/password 等字段永不回显",
    "开放端点默认 read_only=True；写端点 requires_explicit_grant=True，未显式授权一律拒绝",
    "幂等以 request_id + 规范化指纹实现；重放返回 replayed=True，漂移返回 idempotency_conflict",
]


class OpenApiError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise OpenApiError("invalid_" + field, field + " 必须为 1-120 位合法标识")
    return value


def _path(value):
    if not isinstance(value, str) or not PATH.fullmatch(value):
        raise OpenApiError("invalid_path", "path 必须为以 / 开头的合法路径")
    return value


def _version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise OpenApiError("invalid_version", "version 必须为 vN 或 N.N 形式")
    return value


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


def _audit(action, tenant, user, now, details):
    # 审计 detail 必须是可追溯的字符串，而非对象。
    return json.dumps({"action": action, "tenant": tenant, "user": user,
                       "ts": now, "details": diagnostics.redact(details)},
                      sort_keys=True, ensure_ascii=False, default=str)


class OpenApiService:
    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = getattr(pilot, "lock", None)

    def _claim_idempotency(self, tenant, kind, external, payload, body, now, user):
        """返回 (credential_id, replayed, idem_record)；漂移抛冲突。"""
        request_id = payload.get("request_id")
        idem = None
        if request_id:
            _ident(request_id, "request_id")
            idem = self.pilot.get(tenant, "openapi_idem", request_id)
            if idem is not None:
                if idem.get("fingerprint") != _digest(body):
                    raise OpenApiError("idempotency_conflict",
                                       "request_id 已用于不同内容", 409)
                return None, True, idem
        fingerprint = _digest(body)
        if idem is None and request_id:
            self.pilot.put(tenant, "openapi_idem", request_id, {
                "kind": kind, "external": external, "fingerprint": fingerprint,
                "request_id": request_id, "created": now,
            }, user)
        return external, False, None

    def _guard(self, iam, user, permission):
        if not iam.check(user, permission):
            raise OpenApiError("permission_denied", "无开放 API 操作权限", 403)

    # ---------- 1. 版本化端点注册表 ----------
    def endpoint_register(self, tenant, payload, now, user):
        path = _path(payload.get("path"))
        method = str(payload.get("method", "GET")).upper()
        if method not in METHODS:
            raise OpenApiError("invalid_method", "method 必须为 GET 或 POST")
        version = _version(payload.get("version") or "v1")
        permission = _ident(payload.get("permission", "sre_health:read"), "permission")
        scopes = payload.get("scopes", [])
        if not isinstance(scopes, list) or any(not isinstance(s, str) for s in scopes):
            raise OpenApiError("invalid_scopes", "scopes 必须为字符串列表")
        key = method.lower() + ":" + version + ":" + path
        existing = self.pilot.get(tenant, "openapi_endpoint", key)
        if existing is not None:
            raise OpenApiError("endpoint_exists", "开放端点已登记", 409)
        body = {"tenant": tenant, "path": path, "method": method, "version": version,
                "permission": permission, "scopes": scopes,
                "read_only": True, "requires_explicit_grant": True}
        result = self.pilot.put(tenant, "openapi_endpoint", key, {
            **body, "created": now, "created_by": user,
            "audit_detail": _audit("openapi_endpoint_register", tenant, user, now, body),
        }, user)
        return {"status": "ok", "endpoint": diagnostics.redact(dict(result)),
                "key": key, "read_only": True, "requires_explicit_grant": True}

    def catalog(self, tenant, payload, now):
        rows = self.pilot.rows(tenant, "openapi_endpoint")
        items = []
        for row in rows:
            data = dict(row.get("data") or {})
            items.append(diagnostics.redact({
                "key": row.get("code"), "path": data.get("path"),
                "method": data.get("method"), "version": data.get("version"),
                "permission": data.get("permission"), "scopes": data.get("scopes"),
                "read_only": data.get("read_only", True),
                "requires_explicit_grant": data.get("requires_explicit_grant", True),
            }))
        items.sort(key=lambda x: x.get("key") or "")
        return {"status": "ok", "tenant": tenant, "count": len(items), "items": items}

    def explain(self, tenant, payload, now):
        key = _ident(payload.get("key"), "key")
        row = self.pilot.get(tenant, "openapi_endpoint", key)
        if row is None:
            return {"status": "unknown", "key": key, "reason": "开放端点未登记",
                    "source": "pilot_openapi_endpoint"}
        data = diagnostics.redact(dict(row))
        return {"status": "ok", "key": key, "endpoint": data,
                "policy": "read_only_default; writes require explicit grant",
                "source": "pilot_openapi_endpoint"}

    # ---------- 2. Webhook 订阅与投递回执 ----------
    def webhook_subscribe(self, tenant, payload, now, user):
        service = _ident(payload.get("service"), "service")
        url = payload.get("url")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise OpenApiError("invalid_url", "url 必须为 http(s) 地址")
        endpoint_key = payload.get("endpoint")
        if endpoint_key is not None and self.pilot.get(tenant, "openapi_endpoint", _ident(endpoint_key, "endpoint")) is None:
            raise OpenApiError("endpoint_missing", "开放端点未登记", 404)
        events = payload.get("events", [])
        if not isinstance(events, list) or any(not isinstance(e, str) for e in events):
            raise OpenApiError("invalid_events", "events 必须为字符串列表")
        key = service + ":" + _digest({"url": url, "events": events})[:16]
        body = {"tenant": tenant, "service": service, "url": url,
                "events": events, "endpoint": endpoint_key}
        sub_id, replayed, _ = self._claim_idempotency(
            tenant, "openapi_subscription", key, payload, body, now, user)
        if replayed:
            return {"status": "ok", "replayed": True, "subscription_id": key}
        result = self.pilot.put(tenant, "openapi_subscription", key, {
            **body, "created": now, "created_by": user,
            "audit_detail": _audit("openapi_webhook_subscribe", tenant, user, now, body),
        }, user)
        return {"status": "ok", "replayed": False, "subscription_id": key,
                "subscription": diagnostics.redact(dict(result))}

    def webhook_receipt_check(self, tenant, payload, now):
        """回执校验：只检查已落库留痕与签名形态，不重算 HMAC（无真实密钥）。"""
        subscription_id = _ident(payload.get("subscription_id"), "subscription_id")
        receipt_id = _ident(payload.get("receipt_id"), "receipt_id")
        sub = self.pilot.get(tenant, "openapi_subscription", subscription_id)
        if sub is None:
            return {"status": "unknown", "reason": "Webhook 订阅未登记",
                    "source": "pilot_openapi_subscription"}
        receipt = self.pilot.get(tenant, "openapi_receipt", receipt_id)
        if receipt is None:
            return {"status": "unknown", "reason": "投递回执记录缺失",
                    "source": "pilot_openapi_receipt",
                    "signature_reference": "sre_notifications.receive"}
        signature = payload.get("signature")
        if not isinstance(signature, str) or not re.fullmatch(r"v1=[0-9a-f]{64}", signature):
            return {"status": "invalid", "reason": "回执签名格式不符合 v1 口径",
                    "source": "pilot_openapi_receipt"}
        if receipt.get("signature") != signature:
            return {"status": "invalid", "reason": "回执签名与留痕不匹配",
                    "source": "pilot_openapi_receipt"}
        return {"status": "ok", "receipt": diagnostics.redact(dict(receipt)),
                "signature_reference": "sre_notifications.receive",
                "source": "pilot_openapi_receipt"}

    # ---------- 3. 集成凭据轮换留痕 ----------
    def credential_rotate(self, tenant, payload, now, user):
        credential_id = _ident(payload.get("credential_id"), "credential_id")
        version = payload.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise OpenApiError("invalid_version_number", "version 必须为正整数")
        body = {"credential_id": credential_id, "version": version,
                "revoked": False, "source": "stage13/25_credential_trace_only"}
        key, replayed, _ = self._claim_idempotency(
            tenant, "openapi_credential", credential_id, payload, body, now, user)
        if replayed:
            return {"status": "ok", "replayed": True, "credential_id": credential_id}
        result = self.pilot.put(tenant, "openapi_credential", credential_id, {
            **body, "created": now, "created_by": user,
            "audit_detail": _audit("openapi_credential_rotate", tenant, user, now, body),
        }, user)
        return {"status": "ok", "replayed": False, "credential": diagnostics.redact(dict(result))}

    def credential_check(self, tenant, payload, now):
        credential_id = _ident(payload.get("credential_id"), "credential_id")
        row = self.pilot.get(tenant, "openapi_credential", credential_id)
        if row is None:
            return {"status": "unknown", "credential_id": credential_id,
                    "reason": "凭据轮换留痕缺失", "source": "pilot_openapi_credential"}
        if row.get("revoked"):
            return {"status": "revoked", "credential_id": credential_id,
                    "reason": "旧凭据已失效", "source": "pilot_openapi_credential"}
        return {"status": "ok", "credential": diagnostics.redact(dict(row)),
                "source": "pilot_openapi_credential"}

    def credential_revoke(self, tenant, payload, now, user):
        """标记旧版本失效；真实密钥由阶段13/25 管理，本模块只留痕。"""
        credential_id = _ident(payload.get("credential_id"), "credential_id")
        old = self.pilot.get(tenant, "openapi_credential", credential_id)
        if old is None:
            return {"status": "unknown", "credential_id": credential_id,
                    "reason": "凭据轮换留痕缺失"}
        data = dict(old)
        data.update(revoked=True, revoked_at=now, revoked_by=user,
                    audit_detail=_audit("openapi_credential_revoke", tenant, user, now,
                                        {"credential_id": credential_id}))
        result = self.pilot.put(tenant, "openapi_credential", credential_id, data, user)
        return {"status": "ok", "revoked": True,
                "credential": diagnostics.redact(dict(result))}

    # ---------- 4. 开放端点写显式授权 ----------
    def authorized_write(self, tenant, payload, now, user):
        key = _ident(payload.get("key"), "key")
        row = self.pilot.get(tenant, "openapi_endpoint", key)
        if row is None:
            return {"status": "unknown", "key": key, "reason": "开放端点未登记"}
        data = dict(row)
        if data.get("read_only", True):
            return {"status": "denied", "key": key,
                    "reason": "端点默认只读，写操作需显式授权"}
        grants = payload.get("grants", [])
        if not isinstance(grants, list):
            raise OpenApiError("invalid_grants", "grants 必须为列表")
        if user not in grants:
            return {"status": "denied", "key": key,
                    "reason": "requires_explicit_grant：未显式授权"}
        return {"status": "ok", "key": key, "granted_to": user}

    # ---------- 分派 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        # GET query 经 ext.py 解析为 {key: [value, ...]}，单值展平为标量。
        payload = {k: (v[0] if isinstance(v, (list, tuple)) and len(v) == 1 else v)
                   for k, v in payload.items()}
        if method not in ("GET", "POST"):
            raise OpenApiError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise OpenApiError("unknown_action", "未知开放 API 动作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise OpenApiError("permission_denied", "缺少 IAM，拒绝开放 API 请求", 403)
        when = self.clock() if now is None else now
        if action in ("openapi_endpoint_register", "openapi_webhook_subscribe",
                      "openapi_credential_rotate"):
            if method != "POST":
                raise OpenApiError("invalid_method", action + " 需要 POST")
            self._guard(iam, user, "sre_source:configure")
            payload["user"] = user  # 会话身份覆盖载荷身份
        elif action in WRITE_ACTIONS:
            # 留痕状态翻转属写操作，按细粒度写权限校验，但不做业务幂等认领。
            if method != "POST":
                raise OpenApiError("invalid_method", action + " 需要 POST")
            self._guard(iam, user, "sre_source:configure")
            payload["user"] = user
        else:
            if method != "GET":
                raise OpenApiError("invalid_method", action + " 需要 GET")
            if not (iam.check(user, "sre_health:read") or iam.check(user, "sre:*")):
                raise OpenApiError("permission_denied", "无开放 API 读取权限", 403)
        if action == "openapi_endpoint_register":
            return self.endpoint_register(tenant, payload, when, user)
        if action == "openapi_webhook_subscribe":
            return self.webhook_subscribe(tenant, payload, when, user)
        if action == "openapi_credential_rotate":
            return self.credential_rotate(tenant, payload, when, user)
        if action == "openapi_catalog":
            return self.catalog(tenant, payload, when)
        if action == "openapi_explain":
            return self.explain(tenant, payload, when)
        if action == "openapi_receipt_check":
            return self.webhook_receipt_check(tenant, payload, when)
        if action == "openapi_credential_check":
            return self.credential_check(tenant, payload, when)
        if action == "openapi_authorized_write":
            return self.authorized_write(tenant, payload, when, user)
        return self.credential_revoke(tenant, payload, when, user)


ACTIONS = (
    "openapi_endpoint_register", "openapi_catalog", "openapi_explain",
    "openapi_webhook_subscribe", "openapi_receipt_check",
    "openapi_credential_rotate", "openapi_credential_check",
    "openapi_credential_revoke", "openapi_authorized_write",
)
WRITE_ACTIONS = (
    "openapi_endpoint_register", "openapi_webhook_subscribe",
    "openapi_credential_rotate", "openapi_credential_revoke",
)
READ_ACTIONS = (
    "openapi_catalog", "openapi_explain", "openapi_receipt_check",
    "openapi_credential_check", "openapi_authorized_write",
)
