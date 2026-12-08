"""Stage 17 发布事件与交付效能。

只消费 CI 明确上报的发布事件；event_import 数据只作为历史回填，
不进入交付指标。所有字段缺失保持 unknown/None，不臆造真实部署事实。
"""
from __future__ import annotations

import json
import re
import threading
import time as _time

from service import sre_catalog

UNKNOWN = "unknown"
DAY = 86400.0
_KIND = "ci_delivery"
_EVENT_TYPES = ("deployment", "failure", "recovery")
_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")


class DeliveryError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise DeliveryError("invalid_" + field, "%s 必须为 1–80 个字母、数字或 ._:-" % field)
    return value


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def fingerprint(tenant, service, source, event_id):
    return "%s:%s:%s:%s" % (tenant, service, source, event_id)


def normalize_event(payload):
    """校验并补全 CI 事件；拒绝把 event_import 冒充真实部署。"""
    if not isinstance(payload, dict):
        raise DeliveryError("invalid_payload", "事件必须是 JSON 对象")
    service = _ident(payload.get("service"), "service")
    source = _ident(payload.get("source"), "source")
    event_id = _ident(payload.get("event_id"), "event_id")
    if source == "event_import" or payload.get("execution_mode") == "event_import":
        raise DeliveryError("event_import_forbidden", "event_import 不是真实 CI 部署事件")
    event_type = payload.get("event_type")
    if event_type not in _EVENT_TYPES:
        raise DeliveryError("unsupported_event_type", "不支持的事件类型")
    correlation = payload.get("correlation_id") or event_id
    correlation = _ident(str(correlation), "correlation_id")
    linked = payload.get("linked_deployment")
    if linked is not None and not isinstance(linked, str):
        raise DeliveryError("invalid_linked_deployment", "关联部署标识必须为字符串")
    failed = payload.get("failed")
    if event_type == "deployment" and failed is not None and not isinstance(failed, bool):
        raise DeliveryError("invalid_failed", "failed 必须为布尔值")
    version = payload.get("version")
    environment = payload.get("environment")
    return {
        "service": service,
        "source": source,
        "event_id": event_id,
        "event_type": event_type,
        "correlation_id": correlation,
        "linked_deployment": linked,
        "ts": _number(payload.get("ts")),
        "failed": failed if isinstance(failed, bool) else None,
        "lead_seconds": _number(payload.get("lead_seconds")),
        "recovery_seconds": _number(payload.get("recovery_seconds")),
        "version": version if isinstance(version, str) and version else UNKNOWN,
        "environment": environment if isinstance(environment, str) and environment else UNKNOWN,
        "execution_mode": "ci_event",
        "raw": dict(payload),
    }


def correlate(events):
    """按 correlation_id / linked_deployment 关联失败、恢复与部署。"""
    deployments = [e for e in events if e.get("event_type") == "deployment"]
    by_fp = {e.get("fingerprint"): e for e in deployments}
    by_corr = {}
    for e in deployments:
        by_corr.setdefault(e.get("correlation_id"), []).append(e)
    failures, recoveries, unlinked_failures, unlinked_recoveries = [], [], 0, 0
    for e in events:
        if e.get("event_type") not in ("failure", "recovery"):
            continue
        linked = e.get("linked_deployment")
        if linked not in by_fp:
            candidates = by_corr.get(e.get("correlation_id"), [])
            linked = candidates[0].get("fingerprint") if len(candidates) == 1 else None
        item = dict(e, linked_deployment=linked)
        if e.get("event_type") == "failure":
            failures.append(item)
            if linked is None:
                unlinked_failures += 1
        else:
            recoveries.append(item)
            if linked is None:
                unlinked_recoveries += 1
    pairs = []
    for deploy in deployments:
        if deploy.get("failed") is not True:
            continue
        fp = deploy.get("fingerprint")
        pairs.append({
            "deployment": deploy,
            "failure": next((f for f in failures if f.get("linked_deployment") == fp), None),
            "recovery": next((r for r in recoveries if r.get("linked_deployment") == fp), None),
        })
    return {"deployments": deployments, "failures": failures, "recoveries": recoveries,
            "pairs": pairs, "unlinked_failures": unlinked_failures,
            "unlinked_recoveries": unlinked_recoveries}


def delivery_metrics(events, now, days):
    """交付指标口径：仅 ci_event；事件时间落在窗口内；缺字段保持 unknown。"""
    ci_events = [e for e in events if e.get("execution_mode") == "ci_event"]
    linked = correlate(ci_events)
    start = now - days * DAY
    in_window = [e for e in ci_events if e.get("ts") is not None and start < e["ts"] <= now]
    counted_fp = {e.get("fingerprint") for e in in_window if e.get("event_type") == "deployment"}
    deployments = [e for e in in_window if e.get("event_type") == "deployment"]
    failures = [e for e in linked["failures"] if e.get("fingerprint") in counted_fp or
                e.get("linked_deployment") in counted_fp]
    recoveries = [e for e in linked["recoveries"] if e.get("linked_deployment") in counted_fp]
    failed = [e for e in deployments if e.get("failed") is True]
    rate = len(failed) / len(deployments) if deployments else None
    frequency = len(deployments) * 7.0 / days if deployments and days > 0 else None
    recovery_values = [e.get("recovery_seconds") for e in recoveries]
    for recovery in recoveries:
        if recovery.get("recovery_seconds") is not None:
            continue
        failure = next((f for f in failures
                        if f.get("linked_deployment") == recovery.get("linked_deployment")), None)
        if failure and failure.get("ts") is not None and recovery.get("ts") is not None:
            recovery_values.append(recovery["ts"] - failure["ts"])
    unknown_time = sum(1 for e in ci_events if e.get("ts") is None)
    unknown_fields = {
        "lead_seconds": sum(1 for e in deployments if e.get("lead_seconds") is None),
        "failed": sum(1 for e in deployments if e.get("failed") is None),
        "version": sum(1 for e in deployments if e.get("version") == UNKNOWN),
        "environment": sum(1 for e in deployments if e.get("environment") == UNKNOWN),
    }
    return {
        "deployments": len(deployments),
        "failed_deployments": len(failed),
        "change_failure_rate": rate,
        "deployment_frequency_per_week": frequency,
        "lead_seconds": _mean([e.get("lead_seconds") for e in deployments]),
        "recovery_seconds": _mean(recovery_values),
        "unknown_time": unknown_time,
        "unknown_fields": unknown_fields,
        "unlinked_failures": sum(1 for e in linked["failures"]
                                 if e.get("linked_deployment") is None),
        "unlinked_recoveries": sum(1 for e in linked["recoveries"]
                                   if e.get("linked_deployment") is None),
        "total_events": len(ci_events),
        "events": in_window,
    }


class DeliveryService:
    """基于 Pilot 实体存储的 CI 事件接入与交付指标服务。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = threading.RLock()

    # ---------- 内部 ----------
    def _key(self, tenant, service, source, event_id):
        return fingerprint(tenant, service, source, event_id)

    def _audit(self, user, action, tenant, target, detail=""):
        iam = getattr(self.platform, "iam", None)
        if iam and hasattr(iam, "audit"):
            iam.audit(user, action, detail, tenant=tenant, module="sre_delivery", target=target)

    _CORE = ("service", "source", "event_id", "event_type", "correlation_id", "ts",
             "failed", "lead_seconds", "recovery_seconds", "version", "environment")

    def _check_core(self, previous, data):
        if previous and any(previous.get(k) != data.get(k) for k in self._CORE):
            raise DeliveryError("event_conflict", "事件 ID 已存在且数据不同", 409)

    def _write(self, tenant, external, data, user, action, target,
               expected_revision=None, relink=False):
        previous = self.pilot.get(tenant, _KIND, external) or {}
        old_rev = previous.get("revision")
        if expected_revision is not None and old_rev != expected_revision:
            raise DeliveryError("revision_conflict", "版本冲突", 409,
                                {"expected": expected_revision, "actual": old_rev})
        self._check_core(previous, data)
        if previous and not relink:
            return previous
        record = dict(previous)
        record.update(data)
        record["revision"] = int(previous.get("revision") or 0) + 1
        record["actor"] = user
        record["fingerprint"] = external
        record["updated_at"] = self.clock()
        if not previous:
            record["ingested_at"] = self.clock()
        with self.platform.repo.transaction():
            self.pilot.put(tenant, _KIND, external, record, user)
            self._audit(user, action, tenant, target, json.dumps(
                {"fingerprint": external, "revision": record["revision"]}, sort_keys=True))
        return record

    def _backlink(self, tenant, record, user):
        """失败/恢复乱序到达时回挂部署；部署到达时回挂已有失败/恢复。"""
        target = record["fingerprint"]
        if record["event_type"] == "deployment":
            kind = "deployment"
            value = target
        else:
            kind = "link"
            value = record.get("linked_deployment")
        if not value:
            return
        rows = self.pilot.rows(tenant, _KIND, record["service"])
        for row in rows:
            if row.get("execution_mode") != "ci_event" or row.get("fingerprint") == target:
                continue
            changed = None
            if kind == "deployment":
                if (row.get("event_type") in ("failure", "recovery") and
                        not row.get("linked_deployment") and
                        row.get("correlation_id") == record.get("correlation_id")):
                    changed = dict(row, linked_deployment=value)
            elif row.get("event_type") == "deployment" and row.get("fingerprint") == value:
                if record.get("linked_deployment") != value:
                    updated = dict(record, linked_deployment=value)
                    self._write(tenant, target, updated, user, "sre_delivery_relink", target,
                                relink=True)
            if changed:
                self._write(tenant, row["fingerprint"], changed, user,
                            "sre_delivery_relink", row["fingerprint"], relink=True)

    # ---------- 公共 API ----------
    def ingest(self, tenant, payload, user, expected_revision=None):
        event = normalize_event(payload)
        try:
            self.pilot.catalog.require_active(tenant, event["service"])
        except sre_catalog.CatalogError as exc:
            raise DeliveryError(exc.code, str(exc), exc.status) from None
        external = self._key(tenant, event["service"], event["source"], event["event_id"])
        event["fingerprint"] = external
        event["code"] = event["service"]
        event["created"] = event["ts"] if event["ts"] is not None else self.clock()
        with self.lock:
            existing = self.pilot.get(tenant, _KIND, external)
            if existing and any(existing.get(k) != event.get(k) for k in (
                    "service", "source", "event_id", "event_type", "correlation_id",
                    "ts", "failed", "lead_seconds", "recovery_seconds", "version",
                    "environment")):
                raise DeliveryError("event_conflict", "事件 ID 已存在且数据不同", 409)
            if expected_revision is not None and existing and \
                    existing.get("revision") != expected_revision:
                raise DeliveryError("revision_conflict", "版本冲突", 409)
            record = self._write(tenant, external, event, user, "sre_delivery_ingest",
                                 external, expected_revision)
            self._backlink(tenant, record, user)
        return self.pilot.get(tenant, _KIND, external) or record

    def rows(self, tenant, service=None, since=None, until=None):
        return self.pilot.rows(tenant, _KIND, service, since, until)

    def metrics(self, tenant, service, now=None, days=7):
        now = self.clock() if now is None else now
        if not isinstance(days, (int, float)) or not 0 < days <= 366:
            raise DeliveryError("invalid_days", "days 必须在 (0, 366] 区间")
        try:
            self.pilot.catalog.require_active(tenant, service)
        except sre_catalog.CatalogError as exc:
            raise DeliveryError(exc.code, str(exc), exc.status) from None
        events = self.rows(tenant, service, since=now - days * DAY)
        return delivery_metrics(events, now, days)

    def handle(self, action, tenant, user, payload, **kwargs):
        """供环回 HTTP / 未来中心化接线使用的动作入口。"""
        payload = payload or {}
        if action == "delivery_ingest":
            # 独立细粒度权限：sre:* 只覆盖既有 SRE 动作，不隐含 CI 事件写入权。
            if self.platform.iam and not self.platform.iam.check(user, "sre_delivery:write"):
                raise DeliveryError("permission_denied", "无发布事件写入权限", 403)
            return self.ingest(tenant, payload, user, kwargs.get("expected_revision"))
        if action == "delivery_metrics":
            if self.platform.iam and not self.platform.iam.check(user, "sre_delivery:read"):
                raise DeliveryError("permission_denied", "无交付指标读取权限", 403)
            service = payload.get("service") or kwargs.get("service")
            service = _ident(service, "service")
            return self.metrics(tenant, service, kwargs.get("now"),
                                float(payload.get("days") or kwargs.get("days") or 7))
        raise DeliveryError("unknown_action", "未知动作", 404)
