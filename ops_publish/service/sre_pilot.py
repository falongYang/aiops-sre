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
        from service.sre_sources import ObservationSources
        from service.sre_collectors import Collectors
        from service.sre_catalog import Catalog
        from service.sre_sli import SLIs
        from service.sre_budget import Budgets
        from service.sre_burn import BurnPolicies
        from service.sre_alerts import Alerts
        from service.sre_notifications import Notifications
        self.platform = platform
        self.clock = clock
        self.lock = threading.RLock()
        self.sender = sender or self.send_webhook
        self.webhook = os.environ.get("OPS_SRE_WEBHOOK_URL", "")
        self.observations = ObservationSources(self)
        self.collectors = Collectors(self)
        self.catalog = Catalog(self)
        self.catalog.bootstrap()
        self.slis = SLIs(self)
        self.budgets = Budgets(self)
        self.burns = BurnPolicies(self)
        self.alerts = Alerts(self)
        self.notifications = Notifications(self)
        self._init_diagnostics()
        self._init_automation()
        # Stage 15/17: attached modules, all persistence via pilot.get/put/rows,
        # no new tables, no external I/O from their constructors.
        from service.sre_review_ops import ReviewOps
        from service.sre_delivery import DeliveryService
        from service.sre_release_gate import ReleaseGate
        from service.sre_lifecycle import Lifecycle
        from service.sre_toil import ToilService
        from service.sre_report import ReportService
        self.review_ops = ReviewOps(self)
        self.delivery = DeliveryService(self, platform=self.platform, clock=self.clock)
        # Stage 16/25: release gate & data lifecycle. All persistence via
        # pilot.get/put/rows; no external I/O from constructors.
        self.release_gate = ReleaseGate(self)
        self.lifecycle = Lifecycle(self)
        # Stage 22/24: Toil reliability & SRE report snapshots. Self-contained
        # modules, no I/O in constructors (only platform repo is referenced).
        self.toil = ToilService(self, platform=self.platform, clock=self.clock)
        self.report = ReportService(self, platform=self.platform, clock=self.clock)
        # Stage 27/29: deployment-recovery drill & fault-injection/rollback.
        # Self-contained recorders/simulators; no real external I/O in constructors.
        from service.sre_drill import DrillService
        from service.sre_faults import FaultService
        from service.sre_performance import PerformanceService
        self.drill = DrillService(self, platform=self.platform, clock=self.clock)
        self.faults = FaultService(self, platform=self.platform, clock=self.clock)
        self.performance = PerformanceService(self, platform=self.platform, clock=self.clock)
        # Stage 33: change-risk scoring. Sources all four factors from existing
        # pilot data; evaluate-only, never an admission decision, no external I/O.
        from service.sre_change_risk import ChangeRiskService
        self.change_risk = ChangeRiskService(self, platform=self.platform, clock=self.clock)
        # Stage 31/32/34/36: quota+rate-limit, anomaly detection, knowledge
        # recommendation, chaos engineering. All self-contained; no I/O in ctors.
        from service.sre_quota import QuotaService
        from service.sre_anomaly import AnomalyService
        from service.sre_knowledge import KnowledgeService
        from service.sre_chaos import ChaosService
        from service.sre_capacity_cost import CapacityCostService
        self.quota = QuotaService(self, platform=self.platform, clock=self.clock)
        self.anomaly = AnomalyService(self, platform=self.platform, clock=self.clock)
        self.knowledge = KnowledgeService(self, platform=self.platform, clock=self.clock)
        self.chaos = ChaosService(self, platform=self.platform, clock=self.clock)
        self.capacity_cost = CapacityCostService(self, platform=self.platform, clock=self.clock)
        # Stage 37/38/39: federation view, compliance audit chain, open API.
        # All self-contained recorders/verifiers; no I/O in constructors.
        from service.sre_federation import FederationService
        from service.sre_compliance import ComplianceService
        from service.sre_openapi import OpenApiService
        self.federation = FederationService(self, platform=self.platform, clock=self.clock)
        self.compliance = ComplianceService(self, platform=self.platform, clock=self.clock)
        self.openapi = OpenApiService(self, platform=self.platform, clock=self.clock)
        # Stage 40-B: deterministic evidence-backed assistant (read-only, no LLM).
        from service.sre_assistant import AssistantService
        self.assistant = AssistantService(self, platform=self.platform, clock=self.clock)
        # Stage 40-A: platform self-check (config/deps/permissions/data integrity).
        from service.sre_selfcheck import SelfCheckService
        self.selfcheck = SelfCheckService(self, platform=self.platform, clock=self.clock)

    def _init_automation(self):
        """Stage 19/20: inert runbook registry plus injected, sandbox-first executors.

        No external I/O is performed here — executors are plain injected callables.
        Built-in executors are deliberately harmless; real side-effecting executors
        must be registered explicitly by the deployment, never by default.
        """
        from service.sre_runbooks import Runbooks
        from service.sre_execution import Executors, ExecutionController, SANDBOX, PRODUCTION

        self.runbooks = Runbooks()
        executors = Executors()

        def noop(params, timeout):
            # Deterministic, side-effect-free stand-in used for sandboxes and tests.
            return {"executed": "noop", "params": dict(params)}

        executors.register("noop", noop, environments=(SANDBOX, PRODUCTION))
        self.executors = executors
        self.execution = ExecutionController(self.runbooks, executors, clock=self.clock)
        # Production targets are never implicit: an unconfigured target blocks execution.
        self._prod_targets = set(
            t.strip() for t in os.environ.get("OPS_SRE_EXEC_TARGETS", "").split(",") if t.strip())

    def _init_diagnostics(self):
        """Stage 18: register only read-only adapters over trusted local data."""
        from service.sre_diagnostics import AdapterRegistry

        registry = AdapterRegistry()

        def metric_points(tenant, service, window, now):
            rows = self.rows(tenant, "sample", service, window["from"], window["to"] + 1)
            return [{"ts": r["ts"], "sli": r.get("sli"), "good": r["good"],
                     "total": r["total"], "source": r.get("source")} for r in rows]

        def log_refs(tenant, service, window, now):
            rows = self.rows(tenant, "evidence", service, window["from"], window["to"] + 1)
            return [{"ts": r["ts"], "kind": r.get("evidence_type"),
                     "summary": r.get("summary"), "reference": r.get("reference")} for r in rows]

        def topology(tenant, service, window, now):
            row = self.get(tenant, "service", service)
            if row is None:
                return {"service": service, "dependencies": [], "state": "absent"}
            return {"service": service, "code": row["code"],
                    "dependencies": list(row.get("dependencies", [])),
                    "lifecycle": row.get("lifecycle", "active"),
                    "owner": row.get("owner", ""), "environment": row.get("environment", "")}

        def observation_health(tenant, service, window, now):
            return [{"source": s.get("code", s.get("name")), "health": s.get("health")}
                    for s in self.observations.list(tenant, service, now)]

        registry.register("metrics", metric_points)
        registry.register("logs", log_refs)
        registry.register("topology", topology)
        registry.register("observation_sources", observation_health)
        self.diagnostics = registry

    def diagnostic_package(self, tenant, service, payload, now, user):
        """Stage 18 — build a sanitized, read-only evidence package."""
        from service.sre_diagnostics import build_package

        window = payload.get("window") or {}
        if not isinstance(window, dict):
            raise ValueError("证据窗口不合法")
        for key in ("from", "to"):
            if key not in window:
                raise ValueError("证据窗口缺少 " + key)
            value = window[key]
            if type(value) not in (int, float) or not (now - 90 * 86400) <= value <= now:
                raise ValueError("证据窗口超出可回溯范围")
        try:
            start, end = float(window["from"]), float(window["to"])
        except (ValueError, TypeError):
            raise ValueError("证据窗口不合法") from None
        if end < start:
            raise ValueError("证据窗口结束早于开始")
        names = payload.get("adapters") or list(self.diagnostics.names())
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("适配器清单不合法")
        row = self.get(tenant, "service", service)
        if row is None:
            raise ValueError("服务未登记")
        return build_package(
            self.diagnostics, tenant, service,
            window={"from": start, "to": end}, now=now, adapters=names,
            metric_links=payload.get("metric_links"), log_links=payload.get("log_links"),
            topology=payload.get("topology_snapshot"), actor=user,
            budget=payload.get("budget"), max_links=50,
        )

    # ---- Stage 19/20: runbooks, dry-run, approval plans, controlled execution ----

    def _automation_actor(self, user):
        if isinstance(user, dict):
            return user.get("user") or user.get("id") or user.get("name") or "system"
        return user or "system"

    def runbook_update(self, tenant, payload, user, now):
        from service.sre_runbooks import Runbooks
        if not isinstance(payload.get("book"), dict):
            raise ValueError("手册内容必须是对象")
        book = dict(payload["book"])
        book["now"] = now
        return self.runbooks.register(tenant, book, self._automation_actor(user))

    def runbook_precheck(self, tenant, payload, now):
        book_id = identifier(payload.get("book"))
        version = payload.get("version")
        if type(version) is not int:
            raise ValueError("手册版本必须是整数")
        return self.runbooks.precheck(tenant, book_id, version,
                                      payload.get("inputs") or {}, payload.get("target"))

    def runbook_dry_run(self, tenant, payload, user, now):
        book_id = identifier(payload.get("book"))
        version = payload.get("version")
        if type(version) is not int:
            raise ValueError("手册版本必须是整数")
        return self.runbooks.dry_run(tenant, book_id, version,
                                     payload.get("inputs") or {}, payload.get("target"), now=now)

    def runbook_approval_plan(self, tenant, payload, user, now):
        book_id = identifier(payload.get("book"))
        version = payload.get("version")
        if type(version) is not int:
            raise ValueError("手册版本必须是整数")
        return self.runbooks.approval_plan(
            tenant, book_id, version, payload.get("inputs") or {},
            self._automation_actor(user), payload.get("target"), now=now)

    def automation_execute(self, tenant, payload, user, now):
        from service.sre_execution import PRODUCTION
        plan = payload.get("plan")
        if not isinstance(plan, dict):
            raise ValueError("执行计划必须是对象")
        mode = payload.get("mode") or "sandbox"
        approvals = payload.get("approvals") or []
        key = payload.get("idempotency_key")
        if not isinstance(key, str):
            raise ValueError("幂等键必须是文本")
        target = payload.get("target") or plan.get("target")
        if mode == PRODUCTION and target and target not in self._prod_targets:
            raise ValueError("生产目标未配置，禁止执行")
        # An approval plan binds inputs + runbook fingerprint but carries no steps.
        # Resolve concrete steps from the *current* runbook only after its
        # fingerprint has been validated by the execution controller; inputs are
        # the plan's frozen inputs, so a revised runbook cannot change them.
        if "steps" not in plan:
            if not isinstance(plan.get("book"), str):
                raise ValueError("执行计划缺少手册绑定")
            resolved = self.runbooks.dry_run(
                tenant, plan["book"], plan.get("version"),
                plan.get("inputs") or {}, plan.get("target"), now=now)
            plan = dict(plan)
            plan["steps"] = resolved["steps"]
        return self.execution.execute(
            tenant, plan, target, mode, approvals, idempotency_key=key)

    def automation_run(self, tenant, payload, user, now):
        record_id = payload.get("run_id")
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("执行记录 ID 必须是文本")
        return self.execution.get(record_id)

    def capacity_analysis(self, tenant, payload, now):
        """Stage 21 — recompute capacity figures from real stored samples."""
        from service.sre_capacity import analyze

        service_id = identifier(payload.get("service"))
        row = self.get(tenant, "service", service_id)
        if row is None:
            raise ValueError("服务未登记")
        days = payload.get("days", 30)
        if type(days) is not int or not 1 <= days <= 180:
            raise ValueError("分析窗口须为1–180天")
        bucket = payload.get("bucket_seconds", 3600)
        samples = self.rows(tenant, "sample", service_id, now - days * DAY, now + 1)
        result = analyze(
            samples, now=now, days=days, bucket_seconds=bucket,
            capacity=payload.get("capacity"), forecast_days=payload.get("forecast_days", 7),
            min_history_days=payload.get("min_history_days", 14),
            min_coverage=payload.get("min_coverage", 0.7))
        result["service"] = service_id
        result["tenant"] = tenant
        return result

    def key(self, tenant, kind, external):
        raw = json.dumps([tenant, kind, external]).encode()
        return "pilot-" + hashlib.sha256(raw).hexdigest()[:58]

    def get(self, tenant, kind, external):
        return self.platform.entity(tenant, "pilot_" + kind, self.key(tenant, kind, external))

    def put(self, tenant, kind, external, data, user):
        with self.lock:
            return self._put(tenant,kind,external,data,user)

    def _put(self, tenant, kind, external, data, user):
        previous = self.get(tenant, kind, external) or {}
        facts = ('sample','deployment','evidence','incident','run','deployment_check','observation_backfill','observation_attempt')
        if not previous and kind in facts and data.get('code'):
            reference=self.catalog.reference(tenant,data['code'])
            if reference is not None:
                self.catalog.require_active(tenant,data['code'])
                data=dict(data,service_ref=reference)
        if kind == "incident":
            data = dict(data, version=previous.get("version", 0) + 1)
        row = {"id": self.key(tenant, kind, external),
               "code": data.get("code", previous.get("code", external)),
               "name": data.get("name", previous.get("name", external)), "data": data}
        if "created" in data:
            row["created"] = data["created"]
        if "status" in data:
            row["status"] = data["status"]
        if "enabled" in data:
            row["enabled"] = data["enabled"]
        return self.platform.save_entity(tenant, "pilot_" + kind, row, user)

    def rows(self, tenant, kind, service=None, since=None, until=None):
        limit = 300000 if kind == "sample" else 10000
        exact = self.platform.repo.exact
        sql = "SELECT * FROM ext_entities WHERE %s=? AND %s=?" % (exact("tenant"),exact("kind"))
        params = [tenant, "pilot_" + kind]
        if service is not None:
            sql += " AND %s=?" % exact("code")
            params.append(service)
        if since is not None:
            sql += " AND created>=?"
            params.append(since)
        if until is not None:
            sql += " AND created<?"
            params.append(until)
        rows = self.platform.repo._q(sql + " ORDER BY created DESC,id DESC LIMIT ?", (*params,limit+1))
        if len(rows) > limit:
            raise ValueError("试点统计窗口记录超过 %d 条，请缩短窗口或汇总事件批次" % limit)
        return [self.platform._ent_view(row) for row in rows]

    def status(self, tenant, service, now):
        days = service["days"]
        samples = self.rows(tenant, "sample", service["code"], now - days * DAY)
        slos = {sli: evaluate(samples, service["code"], sli, service[sli], now, days,
                              service["min_events"], service.get("policy")) for sli in SLIS}
        for sli,result in slos.items():
            if not self.slis.matches_current_definition(tenant,service['code'],sli,samples):
                result.update(quality='insufficient',definition_quality='unknown_or_mixed',severity=None,
                              actual=None,remaining=None,budget_events=None)
                for window in result['windows'].values():window['burn']=None
                for day in result['daily']:day['actual']=None
        sources = self.observations.list(tenant, service["code"], now)
        for source in sources:
            if source["health"]["status"] != "healthy":
                for sli in source["queries"]:
                    if sli in slos:
                        slos[sli].update(quality="insufficient", source_quality="degraded", severity=None)
        archived=not self.catalog.active(service)
        if archived:
            for result in slos.values():
                result.update(quality='insufficient',quality_reason='service_archived',severity=None)
        return {"configuration_basis":"current_policy", "interval":"(start,end]",
                "custom_sli_policy":"history_only_not_a_release_gate", "slos": slos, "slo_version": service.get("slo_version", 1),
                "service_lifecycle": service.get('lifecycle','active'),
                "reasons": ['service_archived'] if archived else [],
                "observation_sources": sources,
                "policy_version": service.get("policy_version", 1), "release": (
            "hold" if archived or any(s["remaining"] is not None and s["remaining"] <= 0 for s in slos.values())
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
        self.catalog.require_active(tenant,service['code'])
        if self.burns.at(tenant,service['code'],now):
            result=self.burns.assess(tenant,service,now,user)
            return dict(self.status(tenant,service,now),burn_evaluation=result['evaluation'])
        with self.lock:
            previous_queue=getattr(self,'_notification_queue',None)
            self._notification_queue={}
            try:
                with self.platform.repo.transaction():result=self._assess_legacy(tenant,service,now,user)
                pending=self._notification_queue
            finally:self._notification_queue=previous_queue
            if previous_queue is None:self._flush_notifications(pending)
            else:previous_queue.update(pending)
            return result

    def _assess_legacy(self, tenant, service, now, user):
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
                self.alerts.emit_legacy(tenant,service,sli,result,previous,now,user)
                continue
            if not result["severity"] and locked:
                changes = {"burn_active": False, "recovered_at": now}
                if active:
                    changes["state"] = "resolved"
                    changes["timeline"] = active["timeline"] + [{"state": "resolved",
                        "note": "燃尽恢复", "ts": now, "actor": user, "source": "evaluation"}]
                self.put(tenant, "incident", previous["ref"], changes, user)
                self.alerts.emit_legacy(tenant,service,sli,result,previous,now,user)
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
            self.alerts.emit_legacy(tenant,service,sli,result,active or previous,now,user)
            if active and active["state"] == "open" and result["severity"]:
                self.notify(tenant, service, active, now, user)
        return status

    def notify(self, tenant, service, incident, now, user):
        queue=getattr(self,'_notification_queue',None)
        if queue is not None:
            queue[(tenant,incident['ref'])]=(service['code'],now,user)
            return
        if incident["state"] != "open" or not incident.get("burn_active", True):
            return
        if not self.alerts.allow_notification(tenant,service,incident,now,user):return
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
        outcome=self.notifications.send(payload,now,user,self.sender)
        if not outcome['attempted']:return
        result=outcome['result']
        attempts = attempts + [{"ts": now, "route": route, "recipient": recipient,
                              "delivery_id": payload["delivery_id"], "attempt": len(previous) + 1,
                              "policy_version": service.get("policy_version", 1), "result": result}]
        self.put(tenant, "incident", incident["ref"], {"notifications": attempts}, user)

    def _flush_notifications(self,queue):
        for (tenant,reference),(code,now,user) in queue.items():
            service=self.get(tenant,'service',code);incident=self.get(tenant,'incident',reference)
            if service and incident:self.notify(tenant,service,incident,now,user)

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
        # Stage 19/20: runbooks are inert data; dry-run never executes; execution
        # is sandbox-first and gated by an exact, version-bound approval plan.
        if action in ("runbook_register", "runbook_list", "runbook_get",
                      "runbook_precheck", "runbook_dry_run", "approval_plan",
                      "automation_execute", "automation_run"):
            # GET query values arrive as strings, not JSON types.
            if method == "GET" and action in ("runbook_get", "automation_run"):
                version = payload.get("version")
                if version not in (None, ""):
                    try:
                        payload["version"] = int(version)
                    except (TypeError, ValueError):
                        raise ValueError("手册版本必须是整数") from None
                else:
                    payload.pop("version", None)
            if action == "runbook_register" and method == "POST":
                return self.runbook_update(tenant, payload, user, now)
            if action == "runbook_list" and method == "GET":
                return self.runbooks.list(tenant)
            if action == "runbook_get" and method == "GET":
                version = payload.get("version")
                if version is not None and type(version) is not int:
                    raise ValueError("手册版本必须是整数")
                return self.runbooks.get(tenant, identifier(payload.get("book")), version)
            if action == "runbook_precheck" and method == "POST":
                return self.runbook_precheck(tenant, payload, now)
            if action == "runbook_dry_run" and method == "POST":
                return self.runbook_dry_run(tenant, payload, user, now)
            if action == "approval_plan" and method == "POST":
                return self.runbook_approval_plan(tenant, payload, user, now)
            if action == "automation_execute" and method == "POST":
                return self.automation_execute(tenant, payload, user, now)
            if action == "automation_run" and method == "GET":
                return self.automation_run(tenant, payload, user, now)
            raise ValueError("不支持的手册/自动化操作")
        if action.startswith('notification_'):
            return self.notifications.handle(method,action,tenant,user,payload,now)
        if action in ('alert_event','alert_events','alert_groups','alert_decisions','alert_noise_preview',
                      'maintenance_window','maintenance_cancel','maintenance_windows'):
            return self.alerts.handle(method,action,tenant,user,payload,now)
        if action in ('burn_policies','burn_policy','burn_policy_replay','burn_policy_simulate','burn_policy_diff','burn_evaluate'):
            return self.burns.handle(method,action,tenant,user,payload,now)
        if action in ("slo_policies","slo_policy","slo_policy_history","slo_policy_preview"):
            return self.budgets.handle(method,action,tenant,user,payload,now)
        if action in ("sli_definitions","sli_definition","sli_versions","sli_target","sli_history","sli_preview"):
            return self.slis.handle(method,action,tenant,user,payload,now)
        if action in ('service_catalog','service_detail','service_revisions','service_update','service_archive'):
            return self.catalog.handle(method,action,tenant,user,payload,now)
        if action in ("collector_identities", "collector_activate", "collector_revoke"):
            return self.collectors.manage(method,action,tenant,user,payload,now)
        if action in ("observation_sources", "observation_collect", "observation_health",
                      "observation_tasks", "observation_control", "observation_backfill"):
            # The adapter holds its own per-source lock. Network I/O must not
            # block the global incident/sample lock or unrelated services.
            return self.observations.handle(method, action, tenant, user, payload, now)
        # Stage 18: read-only diagnostic package. No writes, no external I/O.
        if action == "diagnostic_package" and method == "POST":
            service_id = identifier(payload.get("service"))
            return self.diagnostic_package(tenant, service_id, payload, now, user)
        # Stage 21: capacity/saturation analysis — read-only, no auto-scaling.
        if action == "capacity_analysis" and method == "POST":
            return self.capacity_analysis(tenant, payload, now)
        # Stage 16: release gate — versioned policy, short-term permit, limited
        # emergency exemption. Evaluation only, never executes deployment.
        release_actions = ("release_gate_policy", "release_gate_policies",
                           "release_gate_evaluate", "release_permit",
                           "release_permit_check", "release_exemption", "release_audit")
        if action in release_actions:
            return self.release_gate.handle(method, action, tenant, user, payload, now)
        # Stage 25: audit integrity, archive/restore, deletion & credential lifecycle.
        lifecycle_actions = ("audit_chain", "archive", "archive_restore",
                             "deletion_request", "credential_register",
                             "credential_rotate", "credential_check")
        if action in lifecycle_actions:
            return self.lifecycle.handle(method, action, tenant, user, payload, now)
        # Stage 27: deployment-recovery drill plan/record/snapshot/verify/report.
        drill_actions = ("drill_plan", "drill_plan_get", "drill_record",
                         "drill_snapshot", "drill_verify", "drill_report")
        if action in drill_actions:
            return self.drill.handle(method, action, tenant, user, payload, now)
        # Stage 29: fault-injection/rollback recorder + deterministic simulator.
        # Never performs real injection; production targets need explicit config.
        fault_actions = ("fault_inject", "fault_simulate", "fault_compare",
                         "fault_rollback", "fault_report")
        if action in fault_actions:
            return self.faults.handle(method, action, tenant, user, payload, now)
        # Stage 26: performance & concurrency hardening (bounded queries, index
        # plan, load model, CAS probe). Local-substitute; no real load testing.
        perf_actions = ("perf_index_plan", "perf_indexes_apply", "perf_measure",
                        "perf_report", "perf_cas_probe")
        if action in perf_actions:
            return self.performance.handle(method, action, tenant, user, payload, now)
        # Stage 33: change-risk scoring (evaluate only; never an admission decision).
        risk_actions = ("risk_score", "risk_explain", "risk_report")
        if action in risk_actions:
            return self.change_risk.handle(method, action, tenant, user, payload, now)
        # Stage 31: multi-tenant quota & token-bucket rate limit.
        quota_actions = ("quota_policy_set", "quota_check", "quota_policy_get",
                         "quota_policy_list", "quota_usage")
        if action in quota_actions:
            return self.quota.handle(method, action, tenant, user, payload, now)
        # Stage 32: anomaly detection & trend (evaluate only; no alert delivery).
        anomaly_actions = ("anomaly_detect", "anomaly_trend", "anomaly_report")
        if action in anomaly_actions:
            return self.anomaly.handle(method, action, tenant, user, payload, now)
        # Stage 34: knowledge/runbook recommendation (reference only; never executes).
        knowledge_actions = ("knowledge_recommend", "knowledge_sources",
                             "knowledge_feedback")
        if action in knowledge_actions:
            return self.knowledge.handle(method, action, tenant, user, payload, now)
        # Stage 36: chaos engineering orchestration (sandbox executor; no real I/O).
        chaos_actions = ("chaos_template", "chaos_approve", "chaos_execute",
                         "chaos_report")
        if action in chaos_actions:
            return self.chaos.handle(method, action, tenant, user, payload, now)
        # Stage 35: capacity planning + cost view (read-only what-if).
        capacity_cost_actions = ("capacity_cost_view", "capacity_cost_explain",
                                 "capacity_cost_report", "capacity_cost_scenario")
        if action in capacity_cost_actions:
            return self.capacity_cost.handle(method, action, tenant, user, payload, now)
        # Stage 37: multi-cluster/region federation view (read-only aggregation).
        federation_actions = ("federation_register", "federation_revoke",
                              "federation_members", "federation_view")
        if action in federation_actions:
            return self.federation.handle(method, action, tenant, user, payload, now)
        # Stage 38: compliance audit-chain verification & report.
        compliance_actions = ("compliance_verify", "compliance_report")
        if action in compliance_actions:
            return self.compliance.handle(method, action, tenant, user, payload, now)
        # Stage 39: versioned open API, webhook receipts & credential rotation.
        openapi_actions = ("openapi_endpoint_register", "openapi_catalog", "openapi_explain",
                           "openapi_webhook_subscribe", "openapi_receipt_check",
                           "openapi_credential_rotate", "openapi_credential_check",
                           "openapi_credential_revoke", "openapi_authorized_write")
        if action in openapi_actions:
            return self.openapi.handle(method, action, tenant, user, payload, now)
        # Stage 40-B: evidence-backed assistant (read-only).
        assistant_actions = ("assistant_ask", "assistant_sources")
        if action in assistant_actions:
            return self.assistant.handle(method, action, tenant, user, payload, now)
        # Stage 40-A: platform self-check (run writes an audit record; report reads).
        selfcheck_actions = ("selfcheck_run", "selfcheck_report")
        if action in selfcheck_actions:
            return self.selfcheck.handle(method, action, tenant, user, payload, now)
        # Stage 15: postmortem & remediation management (all via ext_entities).
        # NOTE: ``action_add``/``action_complete`` collide with the legacy
        # incident-action verbs in write() below. Discriminate on the presence
        # of the stage15-only ``postmortem`` key so legacy incident actions keep
        # working (backward compatibility — no regression of the closed loop).
        review_actions = ("postmortem_template_save", "postmortem_template_get",
                          "postmortem_template_list", "postmortem_create", "postmortem_get",
                          "postmortem_update", "postmortem_submit", "action_get",
                          "action_list", "action_update", "action_followup",
                          "overdue_actions", "duplicate_link", "duplicates", "review_summary")
        if action in review_actions or (
                action in ("action_add", "action_complete")
                and ("postmortem" in payload or "evidence" in payload
                     or "completion_note" in payload)):
            return self.review_ops.handle(method, action, tenant, user, payload)
        # Stage 17: CI delivery events & engineering-efficiency metrics.
        if action in ("delivery_ingest", "delivery_metrics"):
            now_value = now
            return self.delivery.handle(
                action, tenant, user, payload, now=now_value,
                service=payload.get("service"), days=payload.get("days"))
        # Stage 22: Toil reliability (manual/measured split, estimates labelled).
        if action in ("toil_entry_add", "toil_entry_list", "toil_automation_add",
                      "toil_automation_list", "toil_summary", "toil_snapshot"):
            return self.toil.handle(method, action, tenant, user, payload)
        # Stage 24: SRE report snapshots & byte-identical export.
        if action in ("report_generate", "report_snapshot_save", "report_snapshot_get",
                      "report_export", "report_snapshots_list"):
            return self.report.handle(method, action, tenant, user, payload)
        with self.lock:
            if method == "GET" and action == "services":
                return self.catalog.legacy_list(tenant,payload.get('include_archived')=='1')
            service_id = identifier(payload.get("service"))
            service = self.get(tenant, "service", service_id)
            if method == "POST" and action == "services":
                days = payload.get("days", 30)
                minimum = payload.get("min_events", 10)
                if type(days) is not int or type(minimum) is not int:
                    raise ValueError("窗口与样本下限必须是整数")
                dependencies = payload.get("dependencies", (service or {}).get('dependencies',[]))
                if not isinstance(dependencies, list) or len(dependencies) > 10:
                    raise ValueError("最多支持 10 个直接依赖")
                dependencies = list(dict.fromkeys(identifier(item) for item in dependencies))
                if service_id in dependencies or any(
                        self.get(tenant, "service", item) is None for item in dependencies):
                    raise ValueError("依赖必须是同一租户中已登记的其他服务")
                data = {
                    "name": label(payload.get("name")), "owner": self.catalog.owner(payload.get("owner",(service or {}).get('owner',''))),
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
                with self.platform.repo.transaction():
                    saved=self.catalog.save_legacy(tenant,service_id,service,payload,data,now,user)
                    self.slis.sync_legacy(tenant,service,saved,now,user)
                    return saved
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
        reports={sli:self.slis.report(tenant,service,sli,start,end,now) for sli in SLIS}
        return {"month": month, "from": start, "to": end, "timezone": "UTC",
                "configuration_basis":"event_time_versions", "interval":"[start,end)",
                "slos": {sli: dict(report["summary"],segments=report["segments"]) for sli,report in reports.items()},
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
            incidents = [dict(row,historical_catalog_revision=(row.get('service_ref') or {}).get('catalog_revision')) for row in incidents]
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
        if action not in ('incident','timeline','action_add','action_complete','preview'):
            self.catalog.require_active(tenant,key)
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
            result=self.status(tenant,service,at)
            for sli in SLIS:
                # Preserve the old preview boundary (start,end] while its
                # target facts come from event-time segments, not last target.
                start=math.nextafter(at-service['days']*DAY,math.inf)
                end=math.nextafter(at,math.inf)
                report=self.slis.report(tenant,service,sli,start,end,at)
                disqualified=result['slos'][sli].get('source_quality')=='degraded' or result['slos'][sli].get('definition_quality')
                result['slos'][sli].update(report['summary'],segments=report['segments'],severity=None)
                for window in result['slos'][sli]['windows'].values():
                    window.update(burn=None,calculation_basis='versioned_preview_not_burn_evaluation')
                if disqualified:
                    result['slos'][sli].update(quality='insufficient',qualification_reason='current_source_or_definition')
                if result['service_lifecycle']=='archived':
                    result['slos'][sli].update(quality='insufficient',quality_reason='service_archived')
            values=result['slos'].values()
            result['release']=('hold' if result['service_lifecycle']=='archived' or any(
                r['remaining'] is not None and r['remaining']<=0 for r in values) else
                'insufficient_data' if any(r['quality']!='fresh' for r in values) else 'proceed')
            return dict(result,at=at,execution_mode='preview',configuration_basis='event_time_versions')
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
        self.catalog.require_active(tenant,key)
        if isinstance(payload.get("source"), str) and payload["source"].startswith("obs."):
            raise ValueError("obs.来源命名空间由观测采集器保留")
        external = self.event_key(key, payload)
        # Group by service code. The source event key is hashed.
        ts = number(payload.get("ts"), now - 90 * DAY, now)
        data = {"code": key, "service": key, "ts": ts, "source": payload["source"],
                "event_id": payload["event_id"]}
        if kind == "sample":
            total, good = payload.get("total"), payload.get("good")
            if type(total) is not int or type(good) is not int or not 0 <= good <= total <= 10**9 or (not total and not payload.get("definition_ref")):
                raise ValueError("需要有效的好事件数和总事件数")
            if payload.get("sli") not in self.slis.known(tenant,key):
                raise ValueError("无效 SLI")
            data.update(total=total, good=good, sli=payload["sli"])
            binding=self.slis.bind(tenant,key,payload["sli"],ts,payload.get("definition_ref"))
            if not total and binding["definition_ref"]["version"]==0:
                raise ValueError("零桶须明确已登记定义")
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
        if kind=="sample" and not previous:
            data.update(binding)
        # Persist event time as created for window selection.
        return previous or self.put(tenant, kind, external, dict(data, created=ts), user)

    def tick(self, tenant):
        self.observations.tick(tenant)
        with self.lock:
            now=self.clock();previous_queue=getattr(self,'_notification_queue',None)
            previous_defer=getattr(self,'_defer_alert_decisions',False)
            self._notification_queue={}
            self._defer_alert_decisions=True
            try:
                for service in self.rows(tenant, "service"):
                    if not self.catalog.active(service):continue
                    try:self.assess(tenant, service, now, "sre-scheduler")
                    except Exception:LOGGER.exception("SRE evaluation failed for %s", service["code"])
                if not previous_defer:self.alerts.finalize_round(tenant,now,'sre-scheduler')
                pending=self._notification_queue
            finally:
                self._notification_queue=previous_queue
                self._defer_alert_decisions=previous_defer
            if previous_queue is None:self._flush_notifications(pending)
            else:previous_queue.update(pending)
