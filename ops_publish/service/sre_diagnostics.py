"""Stage 18 — read-only diagnostics and sanitized evidence packages.

All collection goes through an explicit adapter whitelist.  Adapters are
read-only by contract: they may return facts but must not perform writes.
Failures, timeouts and cancellations are recorded as facts instead of being
silently dropped, and every exported value is recursively redacted.
"""
import hashlib
import json
import re
import time


class DiagnosticError(ValueError):
    """Raised for an unsafe or malformed diagnostic request."""


SENSITIVE_KEYS = re.compile(
    r"(password|passwd|secret|token|credential|api[_-]?key|authorization|cookie|"
    r"private[_-]?key|access[_-]?key|signature)", re.I)
SENSITIVE_VALUE = re.compile(
    r"(?:Bearer\s+|srec\.|eyJ[A-Za-z0-9_-]{10,})", re.I)
SENSITIVE_PARAM = re.compile(
    r"(?i)(password|passwd|secret|token|credential|api[_-]?key|access[_-]?key|signature)=[^&\s]+")
REDACTED = "[已脱敏]"


def _redact_string(value):
    """Redact embedded credentials and sensitive URL query parameters."""
    if SENSITIVE_VALUE.search(value):
        return REDACTED
    # Strip secret-bearing query parameters while preserving the rest of the URL.
    return SENSITIVE_PARAM.sub(lambda m: m.group(0).split("=", 1)[0] + "=" + REDACTED, value)


def redact(value, depth=0):
    """Recursively remove secret-looking keys and values.

    Bounded depth prevents adversarial nesting from exhausting the stack.
    Numbers and booleans are preserved verbatim so evidence stays computable.
    """
    if depth > 24:
        return REDACTED
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if SENSITIVE_KEYS.search(str(key)):
                result[key] = REDACTED
            else:
                result[key] = redact(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [redact(item, depth + 1) for item in value]
    if isinstance(value, str):
        return _redact_string(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return REDACTED


class AdapterRegistry:
    """Whitelist of named read-only diagnostic adapters."""

    def __init__(self):
        self._adapters = {}

    def register(self, name, fn, *, read_only=True):
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name):
            raise DiagnosticError("适配器名称不合法")
        if not callable(fn):
            raise DiagnosticError("适配器必须可调用")
        if name in self._adapters:
            raise DiagnosticError("适配器已登记")
        self._adapters[name] = {"fn": fn, "read_only": read_only}

    def names(self):
        return sorted(self._adapters)

    def call(self, name, tenant, service, window, now, budget=None):
        entry = self._adapters.get(name)
        if entry is None:
            raise DiagnosticError("未登记的只读适配器：" + str(name))
        if not entry["read_only"]:
            raise DiagnosticError("适配器不是只读，拒绝执行")
        started = time.monotonic()
        record = {"adapter": name, "status": "ok", "duration_ms": 0, "data": None}
        try:
            data = entry["fn"](tenant, service, dict(window), now)
            record["data"] = redact(data)
        except Exception as exc:  # failures are facts, never silently dropped
            record["status"] = "failed"
            record["error"] = redact(str(exc))[:300]
        finally:
            record["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
        if budget is not None and record["duration_ms"] > budget * 1000:
            record["status"] = "timeout"
            record["data"] = None
        return record


def build_package(registry, tenant, service, *, window, now, adapters=None,
                  metric_links=None, log_links=None, topology=None, actor="system",
                  budget=None, max_links=50, max_bytes=262144):
    """Build a deterministic, sanitized evidence package.

    ``adapters`` defaults to the entire registry (all read-only).  Link lists
    are capped and validated so a caller cannot smuggle unbounded payloads.
    """
    if not isinstance(window, dict) or not all(
            isinstance(window.get(k), (int, float)) and window[k] >= 0
            for k in ("from", "to")) or window["to"] < window["from"]:
        raise DiagnosticError("证据窗口不合法")
    names = adapters if adapters is not None else registry.names()
    if not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names):
        raise DiagnosticError("适配器清单不合法")
    if len(names) > len(set(names)):
        raise DiagnosticError("适配器重复")
    for name in names:
        if name not in registry.names():
            raise DiagnosticError("未登记的只读适配器：" + str(name))

    def links(items, kind):
        if items is None:
            return []
        if not isinstance(items, (list, tuple)) or len(items) > max_links:
            raise DiagnosticError(kind + " 链接数量超限")
        cleaned = []
        for item in items:
            if not isinstance(item, dict):
                raise DiagnosticError(kind + " 链接格式不合法")
            entry = {k: v for k, v in item.items()
                     if k in ("url", "title", "ref", "ts", "source", "notes") and
                     isinstance(v, (str, int, float, bool))}
            if not entry.get("url") and not entry.get("ref"):
                raise DiagnosticError(kind + " 链接缺少定位信息")
            cleaned.append(redact(entry))
        return cleaned

    package = {
        "schema": "sre-evidence-package/v1",
        "tenant": tenant,
        "service": service,
        "window": {"from": window["from"], "to": window["to"]},
        "generated_at": now,
        "actor": actor,
        "method": "read_only_adapters",
        "causality": "unverified",
        "execution_mode": "read_only",
        "metric_links": links(metric_links, "指标"),
        "log_links": links(log_links, "日志"),
        "topology_snapshot": redact(topology) if topology is not None else None,
        "adapter_results": [registry.call(name, tenant, service, window, now, budget) for name in names],
    }
    serialized = json.dumps(package, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > max_bytes:
        raise DiagnosticError("证据包超过导出上限，请缩小窗口或适配器范围")
    package["sha256"] = canonical_digest(package)
    return package


def _facts(package):
    """Canonical fact view used for hashing; timing noise is excluded."""
    body = {k: v for k, v in package.items() if k not in ("sha256",)}
    results = []
    for item in body.get("adapter_results", []):
        results.append({k: v for k, v in item.items() if k != "duration_ms"})
    if "adapter_results" in body:
        body["adapter_results"] = results
    return body


def canonical_digest(package):
    serialized = json.dumps(_facts(package), ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def export_package(package, *, can_export):
    """Check export permission and return canonical JSON bytes."""
    if not callable(can_export) or not can_export(package["tenant"], package["service"]):
        raise DiagnosticError("无证据包导出权限")
    digest = canonical_digest(package)
    if digest != package.get("sha256"):
        raise DiagnosticError("证据包指纹不匹配，拒绝导出")
    serialized = json.dumps(_facts(package), ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"))
    return serialized.encode("utf-8"), digest
