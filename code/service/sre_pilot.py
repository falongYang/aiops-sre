"""Service-scoped SRE workflow backed by authenticated source events."""
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.error import URLError
from urllib.request import Request, urlopen

from service.sre_review import month_window, release_at, review_incidents, review_slis

DAY = 86400
SLIS = ("availability", "latency")
WINDOWS = {"5m": 300, "30m": 1800, "1h": 3600, "6h": 21600}
TRANSITIONS = {
    "open": ("acknowledged",),
    "acknowledged": ("resolved",),
    "resolved": ("closed",),
}
PREFIX = "/api/ext/sre/pilot/"
LOGGER = logging.getLogger(__name__)
DEFAULT_POLICY = [
    {"short": "5m", "long": "1h", "threshold": 14.4, "severity": "page"},
    {"short": "30m", "long": "6h", "threshold": 6, "severity": "page"},
]


def evaluate(samples, service, sli, target, now, days=30, min_events=10, policy=None):
    number(target, 1, 99.99999)
    if type(days) is not int or not 1 <= days <= 90 or type(min_events) is not int or min_events < 1:
        raise ValueError("无效统计窗口或样本下限")
    eligible = [row for row in samples if row["service"] == service
                and row["sli"] == sli and now - days * DAY < row["ts"] <= now]

    def summarize(seconds):
        rows = [row for row in eligible if row["ts"] > now - seconds]
        total = sum(row["total"] for row in rows)
        good = sum(row["good"] for row in rows)
        bad = total - good
        latest = max((row["ts"] for row in rows), default=None)
        return {"total": total, "good": good, "bad": bad,
                "quality": "insufficient" if total < min_events else "stale" if now - latest > 900 else "fresh",
                "burn": bad / total / (1 - target / 100) if total >= min_events else None}

    window = summarize(days * DAY)
    windows = {name: summarize(seconds) for name, seconds in WINDOWS.items()}

    def exceeds(short, long, threshold):
        return all(windows[name]["burn"] is not None and windows[name]["burn"] >= threshold
                   for name in (short, long))

    severity = None
    latest = max((row["ts"] for row in eligible), default=None)
    if latest is not None and now - latest > 900:
        severity = None
    else:
        hits = [rule["severity"] for rule in (policy or DEFAULT_POLICY)
                if exceeds(rule["short"], rule["long"], rule["threshold"])]
        severity = "page" if "page" in hits else "ticket" if hits else None
    budget = window["total"] * (1 - target / 100)
    remaining = None if window["burn"] is None else 100 * (1 - window["bad"] / budget)
    daily = [{"total": 0, "good": 0} for _ in range(min(days, 7))]
    for row in eligible:
        age = int((now - row["ts"]) // DAY)
        if age < len(daily):
            daily[age]["total"] += row["total"]
            daily[age]["good"] += row["good"]
    for age, day in enumerate(daily):
        day["end"] = now - age * DAY
        day["actual"] = 100 * day["good"] / day["total"] if day["total"] else None
    quality = ("insufficient" if remaining is None else
               "stale" if now - latest > 900 else "fresh")
    return {"target": target, "days": days, "total": window["total"],
            "quality": quality, "traffic": "no_data" if not window["total"] else "observed",
            "daily": list(reversed(daily)), "policy": policy or DEFAULT_POLICY,
            "budget_events": budget, "bad_events": window["bad"],
            "actual": 100 * window["good"] / window["total"] if remaining is not None else None,
            "remaining": remaining, "severity": severity, "windows": windows,
            "latest_sample": latest}


def transition(previous, state):
    if state not in TRANSITIONS.get(previous, ()):
        raise ValueError("不支持的事故状态变更")
    return state


def delivery(events, now, days):
    events = [event for event in events if now - days * DAY < event["ts"] <= now]
    return delivery_metrics(events, days)


def delivery_metrics(events, days):
    failures = [event for event in events if event["failed"]]

    def mean(rows, key):
        values = [row[key] for row in rows if row.get(key) is not None]
        return sum(values) / len(values) if values else None

    return {"deployments": len(events), "failed": len(failures),
            "per_week": len(events) * 7 / days,
            "change_failure_rate": 100 * len(failures) / len(events) if events else None,
            "lead_seconds": mean(events, "lead_seconds"),
            "failure_recovery_seconds": mean(failures, "recovery_seconds")}


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", value):
        raise ValueError("标识必须为 1–80 个字母、数字或 ._:-")
    return value


def label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise ValueError("请填写文本（最多 240 字）")
    return value.strip()


def number(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError("数值超出允许范围")
    return value


class Pilot:
    def __init__(self, platform, clock=time.time, sender=None):
        self.platform = platform
        self.clock = clock
        self.lock = threading.RLock()
        self.sender = sender or self.send_webhook
        self.webhook = os.environ.get("OPS_SRE_WEBHOOK_URL", "")

    def key(self, tenant, kind, external):
        raw = json.dumps([tenant, kind, external]).encode()
        return "pilot-" + hashlib.sha256(raw).hexdigest()[:58]

    def get(self, tenant, kind, external):
        return self.platform.entity(tenant, "pilot_" + kind, self.key(tenant, kind, external))

    def put(self, tenant, kind, external, data, user):
        previous = self.get(tenant, kind, external) or {}
        if kind == "incident":
            data = dict(data, version=previous.get("version", 0) + 1)
        row = {"id": self.key(tenant, kind, external),
               "code": data.get("code", previous.get("code", external)),
               "name": data.get("name", previous.get("name", external)), "data": data}
        if "created" in data:
            row["created"] = data["created"]
        if "status" in data:
            row["status"] = data["status"]
        return self.platform.save_entity(tenant, "pilot_" + kind, row, user)

    def rows(self, tenant, kind, service=None, since=None, until=None):
        filters = {"kind": "pilot_" + kind, "code": service}
        limit = 300000 if kind == "sample" else 10000
        if since is None:
            rows = self.platform.repo.cmdb_list("ext_entities", tenant, filters, limit=limit + 1)
        else:
            sql = "SELECT * FROM ext_entities WHERE tenant=? AND kind=? AND created>=?"
            params = [tenant, "pilot_" + kind, since]
            if service is not None:
                sql += " AND code=?"
                params.append(service)
            if until is not None:
                sql += " AND created<?"
                params.append(until)
            rows = self.platform.repo._q(sql + " LIMIT ?", (*params, limit + 1))
        if len(rows) > limit:
            raise ValueError("试点统计窗口记录超过 %d 条，请缩短窗口或汇总事件批次" % limit)
        return [self.platform._ent_view(row) for row in rows]

    def status(self, tenant, service, now):
        days = service["days"]
        samples = self.rows(tenant, "sample", service["code"], now - days * DAY)
        slos = {sli: evaluate(samples, service["code"], sli, service[sli], now, days,
                              service["min_events"], service.get("policy")) for sli in SLIS}
        return {"slos": slos, "slo_version": service.get("slo_version", 1),
                "policy_version": service.get("policy_version", 1), "release": (
            "hold" if any(s["remaining"] is not None and s["remaining"] <= 0 for s in slos.values())
            else "insufficient_data" if any(s["quality"] != "fresh" for s in slos.values()) else "proceed")}

    def send_webhook(self, payload):
        if not self.webhook:
            return "unconfigured"
        if not self.webhook.startswith("https://"):
            return "invalid_configuration"
        try:
            request = Request(self.webhook, json.dumps(payload).encode(), method="POST",
                              headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=4) as response:
                return "accepted" if 200 <= response.status < 300 else "failed"
        except (URLError, OSError, ValueError):
            return "failed"

    def incidents(self, tenant, service):
        return self.rows(tenant, "incident", service)

    def assess(self, tenant, service, now, user):
        status = self.status(tenant, service, now)
        incidents = self.incidents(tenant, service["code"])
        for sli, result in status["slos"].items():
            candidates = sorted((row for row in incidents if row["sli"] == sli
                                 and row.get("policy_version", 1) == service.get("policy_version", 1)),
                                key=lambda row: (row["timeline"][0]["ts"], row["ref"]), reverse=True)
            active = next((row for row in candidates
                           if row["state"] in ("open", "acknowledged")), None)
            previous = candidates[0] if candidates else None
            locked = previous and previous.get("burn_active", True)
            if result["quality"] != "fresh":
                continue
            if not result["severity"] and locked:
                changes = {"burn_active": False, "recovered_at": now}
                if active:
                    changes["state"] = "resolved"
                    changes["timeline"] = active["timeline"] + [{"state": "resolved",
                        "note": "燃尽恢复", "ts": now, "actor": user, "source": "evaluation"}]
                self.put(tenant, "incident", previous["ref"], changes, user)
                continue
            if active is None and result["severity"] and not locked:
                external = "%s:%s:%s" % (service["code"], sli, time.time_ns())
                active = self.put(tenant, "incident", external, {
                    "code": service["code"], "service": service["code"], "ref": external,
                    "sli": sli, "state": "open", "severity": result["severity"], "burn_active": True,
                    "slo_version": service.get("slo_version", 1), "policy_version": service.get("policy_version", 1),
                    "version": 1, "windows": result["windows"], "policy": result["policy"],
                    "routing": {field: service.get(field) for field in (
                        "primary", "backup", "escalate_seconds", "timezone", "shifts", "overrides", "policy_version")},
                    "timeline": [{"state": "open", "ts": now, "actor": user, "source": "evaluation"}],
                    "notifications": [], "actions": [], "name": service["name"] + " " + sli,
                }, user)
            if active and active["state"] == "open" and result["severity"]:
                self.notify(tenant, service, active, now, user)
        return status

    def notify(self, tenant, service, incident, now, user):
        if incident["state"] != "open" or not incident.get("burn_active", True):
            return
        if now < service.get("silence_until", 0):
            return
        service = dict(service, **(incident.get("routing") or {}))
        attempts = incident["notifications"]
        opened = incident["timeline"][0]["ts"]
        route = "backup" if now - opened >= service["escalate_seconds"] else "primary"
        previous = [entry for entry in attempts if entry["route"] == route]
        if len(previous) >= 3 or (previous and (
                previous[-1]["result"] in ("accepted", "unconfigured", "invalid_configuration")
                or now - previous[-1]["ts"] < 60)):
            return
        routing = self.oncall(service, now)
        recipient = routing[route]
        payload = {"tenant": tenant, "service": service["code"], "sli": incident["sli"],
                   "incident": incident["ref"], "recipient": recipient, "route": route,
                   "delivery_id": "%s:%s" % (incident["ref"], route)}
        try:
            result = self.sender(payload) if recipient else "unassigned"
            if result not in ("accepted", "failed", "unconfigured", "invalid_configuration", "unassigned"):
                result = "failed"
        except Exception:
            result = "failed"
        attempts = attempts + [{"ts": now, "route": route, "recipient": recipient,
                              "delivery_id": payload["delivery_id"], "attempt": len(previous) + 1,
                              "policy_version": service.get("policy_version", 1), "result": result}]
        self.put(tenant, "incident", incident["ref"], {"notifications": attempts}, user)

    @staticmethod
    def oncall(service, now):
        local = datetime.fromtimestamp(now, ZoneInfo(service.get("timezone", "UTC")))
        minute = local.hour * 60 + local.minute
        primary, backup = service.get("primary", ""), service.get("backup", "")
        shifts = service.get("shifts", [])
        if shifts:
            primary, backup = "", ""
            for shift in shifts:
                start, end = shift["start_minute"], shift["end_minute"]
                if (start == end or start <= minute < end or
                        (start > end and (minute >= start or minute < end))):
                    primary, backup = shift.get("primary", ""), shift.get("backup", "")
                    break
        for override in service.get("overrides", []):
            if override["start"] <= now < override["end"]:
                primary = override.get("primary", primary)
                backup = override.get("backup", backup)
        return {"primary": primary, "backup": backup, "timezone": service.get("timezone", "UTC"),
                "quality": "assigned" if primary else "unassigned",
                "policy_version": service.get("policy_version", 1), "at": now}

    def diagnosis(self, tenant, service, now, reference=None):
        status = self.status(tenant, service, now)
        incident = self.get(tenant, "incident", reference) if reference else None
        if reference and (not incident or incident["service"] != service["code"]):
            raise ValueError("事故不存在")
        anchor = incident["timeline"][0]["ts"] if incident else now
        lower = anchor - (3600 if incident else 6 * 3600)
        upper = min(now, anchor + 3600) if incident else now
        scope = [service["code"], *service.get("dependencies", [])]
        evidence = []
        for service_id in scope:
            evidence.extend(self.rows(tenant, "deployment", service_id, lower))
            evidence.extend(self.rows(tenant, "evidence", service_id, lower))
        candidates = sorted((row for row in evidence if row["ts"] <= upper),
                            key=lambda row: (abs(row["ts"] - anchor), row["id"]))
        return {"service": service["code"], "status": status, "evidence": candidates[:20],
                "method": "temporal_and_dependency_correlation", "causality": "unverified",
                "incident": reference, "window": {"from": lower, "to": upper}}

    def handle(self, method, action, tenant, user, payload):
        now = self.clock()
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        with self.lock:
            if method == "GET" and action == "services":
                return {"services": self.rows(tenant, "service")}
            service_id = identifier(payload.get("service"))
            service = self.get(tenant, "service", service_id)
            if method == "POST" and action == "services":
                days = payload.get("days", 30)
                minimum = payload.get("min_events", 10)
                if type(days) is not int or type(minimum) is not int:
                    raise ValueError("窗口与样本下限必须是整数")
                dependencies = payload.get("dependencies", [])
                if not isinstance(dependencies, list) or len(dependencies) > 10:
                    raise ValueError("最多支持 10 个直接依赖")
                dependencies = list(dict.fromkeys(identifier(item) for item in dependencies))
                if service_id in dependencies or any(
                        self.get(tenant, "service", item) is None for item in dependencies):
                    raise ValueError("依赖必须是同一租户中已登记的其他服务")
                data = {
                    "name": label(payload.get("name")), "owner": label(payload.get("owner")),
                    "dependencies": dependencies,
                    "cmdb_ref": label(payload["cmdb_ref"]) if payload.get("cmdb_ref") else "",
                    "environment": identifier(payload.get("environment", "production")),
                    "availability": number(payload.get("availability", 99.9), 1, 99.99999),
                    "latency": number(payload.get("latency", 99), 1, 99.99999),
                    "days": number(days, 1, 90), "min_events": number(minimum, 1, 1000000),
                    "primary": label(payload.get("primary")), "backup": label(payload.get("backup")),
                    "escalate_seconds": number(payload.get("escalate_seconds", 300), 60, 3600),
                }
                old = service or {}
                data.update(self.configuration(payload, old, now))
                slo_fields = ("availability", "latency", "days", "min_events")
                policy_fields = ("policy", "primary", "backup", "escalate_seconds", "timezone", "shifts", "overrides")
                for field, fields in (("slo_version", slo_fields), ("policy_version", policy_fields)):
                    changed = not old or any(data.get(k) != old.get(k) for k in fields)
                    data[field] = old.get(field, 1) + int(bool(old) and changed)
                data["effective_at"] = now if not old or any(data[k] != old.get(k, 1)
                    for k in ("slo_version", "policy_version")) else old.get("effective_at", now)
                data["history"] = old.get("history", [])
                if not old or any(data[k] != old.get(k, 1) for k in ("slo_version", "policy_version")) or data["silence_until"] != old.get("silence_until", 0):
                    data["history"] = data["history"] + [{"ts": now, "actor": user,
                        "slo_version": data["slo_version"], "policy_version": data["policy_version"],
                        "configuration": {k: data[k] for k in (*slo_fields, *policy_fields)}}]
                return self.put(tenant, "service", service_id, data, user)
            if service is None:
                raise ValueError("请先登记此服务")
            if method == "GET":
                if action == "review":
                    return self.review(tenant, service, now, payload.get("month"))
                return self.read(action, tenant, service, now)
            return self.write(action, tenant, service, payload, now, user)

    @staticmethod
    def configuration(payload, old, now):
        policy = payload.get("policy", old.get("policy", DEFAULT_POLICY))
        if not isinstance(policy, list) or not 1 <= len(policy) <= 8:
            raise ValueError("需要 1–8 条燃尽策略")
        for rule in policy:
            if not isinstance(rule, dict) or rule.get("short") not in WINDOWS or rule.get("long") not in WINDOWS:
                raise ValueError("无效燃尽窗口")
            if WINDOWS[rule["short"]] >= WINDOWS[rule["long"]] or rule.get("severity") not in ("page", "ticket"):
                raise ValueError("无效燃尽策略")
            number(rule.get("threshold"), 0.01, 100000)
        zone = payload.get("timezone", old.get("timezone", "UTC"))
        try:
            if not isinstance(zone, str):
                raise ValueError("无效时区")
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("无效时区") from None
        shifts = payload.get("shifts", old.get("shifts", []))
        overrides = payload.get("overrides", old.get("overrides", []))
        if not isinstance(shifts, list) or len(shifts) > 24 or not isinstance(overrides, list) or len(overrides) > 100:
            raise ValueError("无效排班")
        normalized, occupied = [], set()
        for shift in shifts:
            if not isinstance(shift, dict):
                raise ValueError("无效班次")
            times = []
            for field in ("start", "end"):
                value = shift.get(field)
                if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                    raise ValueError("班次时间应为 HH:MM")
                hour, minute = map(int, value.split(":"))
                times.append(hour * 60 + minute)
            start, end = times
            minutes = set(range(start, end)) if start < end else set(range(start, 1440)) | set(range(end))
            if occupied & minutes:
                raise ValueError("班次不可重叠")
            occupied.update(minutes)
            normalized.append(dict(shift, start_minute=start, end_minute=end))
        for row in [*normalized, *overrides]:
            if not isinstance(row, dict):
                raise ValueError("无效替班")
            for field in ("primary", "backup"):
                if row.get(field):
                    label(row[field])
        for override in overrides:
            start = number(override.get("start"), 0, now + 365 * DAY)
            number(override.get("end"), start + 1, now + 366 * DAY)
        for first, second in zip(sorted(overrides, key=lambda r: r["start"]), sorted(overrides, key=lambda r: r["start"])[1:]):
            if first["end"] > second["start"]:
                raise ValueError("替班时间不可重叠")
        silence = payload.get("silence_until", old.get("silence_until", 0))
        number(silence, 0, now + 30 * DAY)
        return {"policy": policy, "timezone": zone, "shifts": normalized,
                "overrides": overrides, "silence_until": silence}

    def review(self, tenant, service, now, value):
        month, start, end = month_window(value, now)
        key = service["code"]
        samples = self.rows(tenant, "sample", key, start, end)
        events = self.rows(tenant, "deployment", key, start, end)
        releases = [release_at(row, end) for row in events]
        return {"month": month, "from": start, "to": end, "timezone": "UTC",
                "slos": review_slis(samples, {sli: service[sli] for sli in SLIS}, service["min_events"]),
                "incidents": review_incidents(self.incidents(tenant, key), start, end),
                "delivery": delivery_metrics(releases, max(1, (end - start) / DAY))}

    def read(self, action, tenant, service, now):
        key = service["code"]
        if action == "oncall":
            return self.oncall(service, now)
        if action == "deployment_checks":
            return {"checks": sorted(self.rows(tenant, "deployment_check", key),
                                     key=lambda row: row["created_at"], reverse=True)}
        if action == "status":
            return self.status(tenant, service, now)
        if action == "incidents":
            incidents = self.incidents(tenant, key)
            closed = [row for row in incidents if row["state"] in ("resolved", "closed")]
            def durations(state, rows):
                values = []
                for row in rows:
                    times = [entry["ts"] for entry in row["timeline"]
                             if entry["state"] == state and not entry.get("event")]
                    if times:
                        values.append(min(times) - row["timeline"][0]["ts"])
                return values
            resolved = durations("resolved", closed)
            acknowledged = durations("acknowledged", incidents)
            pending = [dict(item, incident=row["ref"], overdue=item["due"] < now)
                       for row in incidents for item in row["actions"] if not item.get("completed_at")]
            return {"incidents": incidents,
                    "pending_actions": sorted(pending, key=lambda item: item["due"]),
                    "mean_ack_seconds": sum(acknowledged) / len(acknowledged) if acknowledged else None,
                    "mean_restore_seconds": sum(resolved) / len(resolved) if resolved else None}
        if action == "delivery":
            events = self.rows(tenant, "deployment", key, now - 30 * DAY)
            effective = [dict(row, **row["outcome"]) if row.get("outcome") else row for row in events]
            return dict(delivery(effective, now, 30), events=sorted(
                effective, key=lambda row: row["ts"], reverse=True)[:30])
        if action == "diagnosis":
            return self.diagnosis(tenant, service, now)
        if action == "runs":
            return {"runs": self.rows(tenant, "run", key)}
        raise ValueError("未知 SRE 读取操作")

    def write(self, action, tenant, service, payload, now, user):
        key = service["code"]
        if action == "deployment_check":
            external = self.event_key(key, payload)
            version = identifier(payload.get("version"))
            previous = self.get(tenant, "deployment_check", external)
            if previous:
                if previous["version"] != version:
                    raise ValueError("准入请求 ID 已用于其他版本")
                return previous
            status = self.status(tenant, service, now)
            reasons = [sli + ":" + ("exhausted" if result["remaining"] is not None and result["remaining"] <= 0
                        else result["quality"]) for sli, result in status["slos"].items()
                       if result["quality"] != "fresh" or result["remaining"] <= 0]
            cutoffs = [result["latest_sample"] for result in status["slos"].values()]
            return self.put(tenant, "deployment_check", external, {
                "code": key, "service": key, "source": payload["source"], "event_id": payload["event_id"],
                "version": version, "slo_version": service.get("slo_version", 1),
                "policy_version": service.get("policy_version", 1), "decision": status["release"],
                "allowed": status["release"] == "proceed", "reasons": reasons,
                "sample_cutoff": min(cutoffs) if all(t is not None for t in cutoffs) else None,
                "created_at": now, "expires_at": now + 300, "actor": user,
                "execution_mode": "evaluation_only", "snapshot": status,
            }, user)
        if action in ("sample", "deployment", "evidence"):
            return self.ingest(action, tenant, service, payload, now, user)
        if action == "deployment_outcome":
            external = self.event_key(key, payload)
            existing = self.get(tenant, "deployment", external)
            if not existing:
                raise ValueError("发布记录不存在")
            outcome = {"failed": True}
            if payload.get("recovery_seconds") is not None:
                outcome["recovery_seconds"] = number(payload["recovery_seconds"], 0, 365 * DAY)
            previous = existing.get("outcome") or {}
            recovery = previous.get("recovery_seconds", existing.get("recovery_seconds"))
            if recovery is not None:
                if "recovery_seconds" in outcome and recovery != outcome["recovery_seconds"]:
                    raise ValueError("已登记恢复时长")
                outcome["recovery_seconds"] = recovery
            if previous == outcome:
                return existing
            timestamps = {"failed_at": existing.get("failed_at", existing.get("outcome_ts", now))}
            if "recovery_seconds" in outcome:
                timestamps["recovered_at"] = existing.get("recovered_at",
                    existing.get("outcome_ts", now) if "recovery_seconds" in previous else now)
            return self.put(tenant, "deployment", external, {
                "outcome": outcome, "outcome_by": user, "outcome_ts": now, **timestamps,
            }, user)
        if action == "preview":
            at = number(payload.get("at", now), now - 90 * DAY, now)
            history = [entry for entry in service.get("history", []) if entry["ts"] <= at]
            selected = max(history, key=lambda entry: entry["ts"]) if history else None
            if selected:
                service = dict(service, **selected["configuration"],
                               slo_version=selected["slo_version"], policy_version=selected["policy_version"])
            return dict(self.status(tenant, service, at), at=at, execution_mode="preview",
                        configuration_basis="historical" if selected else "current_configuration_recalculation")
        if action == "evaluate":
            return self.assess(tenant, service, now, user)
        if action in ("action_add", "action_complete", "timeline", "incident"):
            incident = self.get(tenant, "incident", payload.get("ref"))
            if not incident or incident["service"] != key:
                raise ValueError("事故不存在")
            if "expected_version" in payload and payload["expected_version"] != incident.get("version", 1):
                raise ValueError("事故已更新，请刷新后重试")
        if action == "action_add":
            action_id = identifier(payload.get("action_id"))
            item = {"action_id": action_id, "owner": label(payload.get("owner")),
                    "action": label(payload.get("action")),
                    "due": number(payload.get("due"), 0, now + 365 * DAY)}
            previous = next((a for a in incident["actions"] if a.get("action_id") == action_id), None)
            if previous:
                if any(previous[k] != v for k, v in item.items()):
                    raise ValueError("行动项 ID 已存在且内容不同")
                return incident
            number(item["due"], now, now + 365 * DAY)
            return self.put(tenant, "incident", incident["ref"], {"actions": incident["actions"] + [
                dict(item, created_at=now, actor=user)]}, user)
        if action == "timeline":
            event_id = identifier(payload.get("event_id"))
            note = label(payload.get("note"))
            previous = next((entry for entry in incident["timeline"] if entry.get("event_id") == event_id), None)
            if previous:
                if previous.get("note") != note:
                    raise ValueError("时间线事件 ID 已存在且内容不同")
                return incident
            return self.put(tenant, "incident", incident["ref"], {"timeline": incident["timeline"] + [
                {"event_id": event_id, "event": "note", "state": incident["state"], "ts": now,
                 "actor": user, "source": "manual", "note": note}]}, user)
        if action == "action_complete":
            actions = list(incident["actions"])
            if not payload.get("action_id") and len(actions) != 1:
                raise ValueError("请指定行动项 ID")
            index = next((i for i, item in enumerate(actions) if not payload.get("action_id") or
                          item.get("action_id") == payload["action_id"]), None)
            if index is None:
                raise ValueError("复盘行动项不存在")
            item = actions[index]
            if item.get("completed_at"):
                return incident
            actions[index] = dict(item, completed_at=now, completed_by=user, completion_note=label(payload.get("note")))
            return self.put(tenant, "incident", incident["ref"], {"actions": actions}, user)
        if action == "incident":
            incident = self.get(tenant, "incident", payload.get("ref"))
            if not incident or incident["service"] != key:
                raise ValueError("事故不存在")
            state = transition(incident["state"], payload.get("state"))
            entry = {"state": state, "ts": now, "actor": user, "source": "manual", "note": label(payload.get("note"))}
            changes = {"state": state, "timeline": incident["timeline"] + [entry]}
            if state == "closed":
                changes["postmortem"] = {field: label(payload.get(field, payload["note"]))
                                         for field in ("impact", "root_cause", "recovery", "improvement")}
                changes["actions"] = incident["actions"] + [{"action_id": "initial", "owner": label(payload.get("owner")),
                                       "action": label(payload.get("action")),
                                       "due": number(payload.get("due"), now, now + 365 * DAY)}]
            return self.put(tenant, "incident", incident["ref"], changes, user)
        if action == "run":
            if payload.get("playbook") != "collect_diagnostics":
                raise ValueError("仅支持 collect_diagnostics")
            external = self.event_key(key, payload) if payload.get("event_id") or payload.get("source") else "%s:%s" % (key, time.time_ns())
            previous = self.get(tenant, "run", external)
            if previous:
                if previous.get("ref") != payload.get("ref"):
                    raise ValueError("执行请求 ID 已用于其他事故")
                return previous
            return self.put(tenant, "run", external, {
                "code": key, "playbook": "collect_diagnostics", "result": self.diagnosis(tenant, service, now, payload.get("ref")),
                "actor": user, "ts": now, "ref": payload.get("ref"),
                "execution_mode": "read_only", "status": "completed", "finished_at": now,
            }, user)
        raise ValueError("未知 SRE 写入操作")

    @staticmethod
    def event_key(service, payload):
        return "/".join((service, identifier(payload.get("source")), identifier(payload.get("event_id"))))

    def ingest(self, kind, tenant, service, payload, now, user):
        key = service["code"]
        external = self.event_key(key, payload)
        # Group by service code. The source event key is hashed.
        ts = number(payload.get("ts"), now - 90 * DAY, now)
        data = {"code": key, "service": key, "ts": ts, "source": payload["source"],
                "event_id": payload["event_id"]}
        if kind == "sample":
            total, good = payload.get("total"), payload.get("good")
            if type(total) is not int or type(good) is not int or not 0 <= good <= total <= 10**9 or not total:
                raise ValueError("需要有效的好事件数和总事件数")
            if payload.get("sli") not in SLIS:
                raise ValueError("无效 SLI")
            data.update(total=total, good=good, sli=payload["sli"])
        elif kind == "deployment":
            if type(payload.get("failed")) is not bool:
                raise ValueError("failed 必须是布尔值")
            data.update(version=identifier(payload.get("version")), failed=payload["failed"])
            data["execution_mode"] = "event_import"
            if payload.get("gate_id"):
                data["gate_id"] = label(payload["gate_id"])
            for field in ("lead_seconds", "recovery_seconds"):
                if payload.get(field) is not None:
                    data[field] = number(payload[field], 0, 365 * DAY)
        else:
            if payload.get("kind") not in ("log", "trace", "change", "metric"):
                raise ValueError("无效证据类型")
            data.update(evidence_type=payload["kind"], summary=label(payload.get("summary")),
                        reference=label(payload.get("reference")))
        previous = self.get(tenant, kind, external)
        if previous and any(previous.get(field) != value for field, value in data.items()):
            raise ValueError("事件 ID 已存在且数据不同")
        if kind == "deployment" and not previous and data.get("gate_id"):
            gate = self.platform.entity(tenant, "pilot_deployment_check", data["gate_id"])
            if (not gate or gate["service"] != key or not gate["allowed"] or
                    gate["version"] != data["version"] or gate["slo_version"] != service.get("slo_version", 1) or
                    gate["policy_version"] != service.get("policy_version", 1) or
                    not gate["created_at"] <= now < gate["expires_at"] or
                    not gate["created_at"] <= ts < gate["expires_at"]):
                raise ValueError("准入许可无效、过期或服务/版本不匹配，请重新评估")
        # Persist event time as created for window selection.
        return previous or self.put(tenant, kind, external, dict(data, created=ts), user)

    def tick(self, tenant):
        with self.lock:
            for service in self.rows(tenant, "service"):
                try:
                    self.assess(tenant, service, self.clock(), "sre-scheduler")
                except Exception:
                    LOGGER.exception("SRE evaluation failed for %s", service["code"])
