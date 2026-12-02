"""Service-scoped SRE workflow backed by authenticated source events."""
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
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


def evaluate(samples, service, sli, target, now, days=30, min_events=10):
    eligible = [row for row in samples if row["service"] == service
                and row["sli"] == sli and now - days * DAY < row["ts"] <= now]

    def summarize(seconds):
        rows = [row for row in eligible if row["ts"] > now - seconds]
        total = sum(row["total"] for row in rows)
        good = sum(row["good"] for row in rows)
        bad = total - good
        return {"total": total, "good": good, "bad": bad,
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
    elif exceeds("5m", "1h", 14.4):
        severity = "page"
    elif exceeds("30m", "6h", 6):
        severity = "ticket"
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
            "quality": quality, "daily": list(reversed(daily)),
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
        row = {"id": self.key(tenant, kind, external),
               "code": data.get("code", previous.get("code", external)),
               "name": data.get("name", previous.get("name", external)), "data": data}
        if "created" in data:
            row["created"] = data["created"]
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
                              service["min_events"]) for sli in SLIS}
        return {"slos": slos, "release": (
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
            active = next((row for row in incidents if row["sli"] == sli
                           and row["state"] in ("open", "acknowledged")), None)
            previous = next((row for row in incidents if row["sli"] == sli), None)
            locked = previous and previous.get("burn_active", True)
            if not result["severity"] and locked:
                self.put(tenant, "incident", previous["ref"], {"burn_active": False}, user)
            if active is None and result["severity"] and not locked:
                external = "%s:%s:%s" % (service["code"], sli, time.time_ns())
                active = self.put(tenant, "incident", external, {
                    "code": service["code"], "service": service["code"], "ref": external,
                    "sli": sli, "state": "open", "severity": result["severity"], "burn_active": True,
                    "timeline": [{"state": "open", "ts": now, "actor": user}],
                    "notifications": [], "actions": [], "name": service["name"] + " " + sli,
                }, user)
            if active and active["state"] == "open":
                self.notify(tenant, service, active, now, user)
        return status

    def notify(self, tenant, service, incident, now, user):
        attempts = incident["notifications"]
        opened = incident["timeline"][0]["ts"]
        route = "backup" if now - opened >= service["escalate_seconds"] else "primary"
        previous = [entry for entry in attempts if entry["route"] == route]
        if len(previous) >= 3 or (previous and (
                previous[-1]["result"] in ("accepted", "unconfigured", "invalid_configuration")
                or now - previous[-1]["ts"] < 60)):
            return
        recipient = service[route]
        payload = {"tenant": tenant, "service": service["code"], "sli": incident["sli"],
                   "incident": incident["ref"], "recipient": recipient, "route": route,
                   "delivery_id": "%s:%s" % (incident["ref"], route)}
        attempts.append({"ts": now, "route": route, "recipient": recipient,
                         "result": self.sender(payload)})
        self.put(tenant, "incident", incident["ref"], {"notifications": attempts}, user)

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
                return self.put(tenant, "service", service_id, {
                    "name": label(payload.get("name")), "owner": label(payload.get("owner")),
                    "dependencies": dependencies,
                    "cmdb_ref": label(payload["cmdb_ref"]) if payload.get("cmdb_ref") else "",
                    "environment": identifier(payload.get("environment", "production")),
                    "availability": number(payload.get("availability", 99.9), 1, 99.99999),
                    "latency": number(payload.get("latency", 99), 1, 99.99999),
                    "days": number(days, 1, 90), "min_events": number(minimum, 1, 1000000),
                    "primary": label(payload.get("primary")), "backup": label(payload.get("backup")),
                    "escalate_seconds": number(payload.get("escalate_seconds", 300), 60, 3600),
                }, user)
            if service is None:
                raise ValueError("请先登记此服务")
            if method == "GET":
                if action == "review":
                    return self.review(tenant, service, now, payload.get("month"))
                return self.read(action, tenant, service, now)
            return self.write(action, tenant, service, payload, now, user)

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
        if action == "status":
            return self.status(tenant, service, now)
        if action == "incidents":
            incidents = self.incidents(tenant, key)
            closed = [row for row in incidents if row["state"] in ("resolved", "closed")]
            resolved = [row["timeline"][2]["ts"] - row["timeline"][0]["ts"] for row in closed]
            acknowledged = [row["timeline"][1]["ts"] - row["timeline"][0]["ts"]
                            for row in incidents if len(row["timeline"]) > 1]
            return {"incidents": incidents,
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
        if action == "evaluate":
            return self.assess(tenant, service, now, user)
        if action == "action_complete":
            incident = self.get(tenant, "incident", payload.get("ref"))
            if not incident or incident["service"] != key or not incident["actions"]:
                raise ValueError("复盘行动项不存在")
            item = incident["actions"][0]
            if item.get("completed_at"):
                return incident
            return self.put(tenant, "incident", incident["ref"], {"actions": [
                dict(item, completed_at=now, completed_by=user, completion_note=label(payload.get("note")))
            ]}, user)
        if action == "incident":
            incident = self.get(tenant, "incident", payload.get("ref"))
            if not incident or incident["service"] != key:
                raise ValueError("事故不存在")
            state = transition(incident["state"], payload.get("state"))
            entry = {"state": state, "ts": now, "actor": user, "note": label(payload.get("note"))}
            changes = {"state": state, "timeline": incident["timeline"] + [entry]}
            if state == "closed":
                changes["actions"] = [{"owner": label(payload.get("owner")),
                                       "action": label(payload.get("action")),
                                       "due": number(payload.get("due"), now, now + 365 * DAY)}]
            return self.put(tenant, "incident", incident["ref"], changes, user)
        if action == "run":
            if payload.get("playbook") != "collect_diagnostics":
                raise ValueError("仅支持 collect_diagnostics")
            return self.put(tenant, "run", "%s:%s" % (key, time.time_ns()), {
                "code": key, "playbook": "collect_diagnostics", "result": self.diagnosis(tenant, service, now, payload.get("ref")),
                "actor": user, "ts": now,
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
        # Persist event time as created for window selection.
        return previous or self.put(tenant, kind, external, dict(data, created=ts), user)

    def tick(self, tenant):
        with self.lock:
            for service in self.rows(tenant, "service"):
                try:
                    self.assess(tenant, service, self.clock(), "sre-scheduler")
                except Exception:
                    LOGGER.exception("SRE evaluation failed for %s", service["code"])
