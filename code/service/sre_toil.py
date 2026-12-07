"""Stage 22 — Toil 与可靠性改进（人工录入 / 实测分离，估算非事实）。

Design constraints (all traceable, nothing invented):
  * 持久化只经 Pilot.get/put/rows -> ext_entities；无新表，
    无 MySQL / Prometheus / 厂商 / 生产环境 I/O。
  * 人工声明（manual）与实测（measured）分列统计，永不合并；
    估算节省（estimated）单独存放，绝不计入实测节省，且显式标注「估算（非节省事实）」。
  * 所有「每周」比率统一用固定 7 天口径（WEEK=7*DAY），与窗口大小无关。
  * 整改趋势与责任追踪只读取真实 remediation_action 记录（pilot.rows）；
    无数据即 status="unknown" / None，绝不臆造。
  * 每次写入：request_id 幂等 + expected_version CAS + 不可变历史 + actor + ts；
    每次 get 校验 row.tenant==tenant（租户隔离）。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading

from service.sre_pilot import DAY, label

UNKNOWN = "unknown"
MISSING = "missing"
WEEK = 7 * DAY
ESTIMATE_LABEL = "估算（非节省事实）"
_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")

K_ENTRY = "toil_entry"
K_AUTOMATION = "toil_automation"
K_SNAPSHOT = "toil_snapshot"
K_ACTION = "remediation_action"

CATEGORIES = ("manual", "measured")
WRITE_ACTIONS = ("toil_entry_add", "toil_automation_add", "toil_snapshot")
READ_ACTIONS = ("toil_entry_list", "toil_automation_list", "toil_summary")
ACTIONS = WRITE_ACTIONS + READ_ACTIONS


class ToilError(ValueError):
    """Stage 22 domain error (HTTP status preserved through api.py)."""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise ToilError("invalid_" + field, "%s 必须为 1–80 个字母、数字或 ._:-" % field)
    return value


def _savings(value):
    """工时/节省秒数：非负有限数；非法输入返回 None（缺失不臆造）。"""
    if isinstance(value, bool) or type(value) not in (int, float) or not math.isfinite(value):
        return None
    if value < 0:
        return None
    return float(value)


def _positive(value):
    value = _savings(value)
    if value is None or value <= 0:
        return None
    return value


def _fingerprint(action, tenant, payload):
    body = {k: v for k, v in payload.items()
            if k not in ("expected_version", "request_id")}
    raw = json.dumps({"action": action, "tenant": tenant, "body": body},
                     sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _unknown(reason=MISSING, **extra):
    out = {"status": UNKNOWN, "source": reason}
    out.update(extra)
    return out


def _history(row, action, now, actor, details):
    history = list(row.get("history") or [])
    history.append({"action": action, "ts": now, "actor": actor, "details": details})
    return history


class ToilService:
    """Toil 工时 / 自动化收益 / 整改趋势服务，基于 Pilot 实体存储。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = threading.RLock()

    # ---------- 内部：租户隔离、幂等、CAS、写入 ----------
    def _get(self, tenant, kind, external):
        row = self.pilot.get(tenant, kind, external)
        if row and row.get("tenant") != tenant:
            return None
        return row

    def _replay(self, row, payload, action, tenant):
        request_id = payload.get("request_id")
        if not row or not request_id or row.get("request_id") != request_id:
            return None
        if row.get("request_fingerprint") != _fingerprint(action, tenant, payload):
            raise ToilError("idempotency_conflict", "相同 request_id 的请求内容不同", 409)
        return row

    def _write(self, tenant, kind, external, data, user, action, request_id,
               expected_version=None):
        now = self.clock()
        with self.lock:
            previous = self._get(tenant, kind, external)
            # CAS 优先于幂等重放：即使 request_id 命中，版本不匹配也必须报冲突。
            expected = expected_version
            if expected is not None and previous and int(expected) != int(previous.get("version", 1)):
                raise ToilError("version_conflict", "记录已更新，请刷新后重试", 409,
                                {"current_version": previous.get("version", 1)})
            replay = self._replay(previous, {"request_id": request_id, **data},
                                  action, tenant)
            if replay is not None:
                return replay
            version = int(previous.get("version") or 0) + 1 if previous else 1
            record = dict(previous or {})
            record.update(data)
            record["version"] = version
            record["actor"] = user
            record["ts"] = now
            record["request_id"] = request_id
            record["request_fingerprint"] = _fingerprint(
                action, tenant, {"request_id": request_id, **data})
            record["history"] = _history(previous or {}, action, now, user,
                                         {"version": version})
            with self.platform.repo.transaction():
                self.pilot.put(tenant, kind, external, record, user)
                self._audit(user, action, tenant, external)
            return self._get(tenant, kind, external) or record

    def _audit(self, user, action, tenant, target):
        iam = getattr(self.platform, "iam", None)
        if iam and hasattr(iam, "audit"):
            iam.audit(user, action, "", tenant=tenant, module="sre_toil", target=target)

    # ---------- 写入 ----------
    def add_entry(self, tenant, payload, user):
        service = _ident(payload.get("service"), "service")
        task = _ident(payload.get("task"), "task")
        category = payload.get("category")
        if category not in CATEGORIES:
            raise ToilError("invalid_category", "category 必须为 manual 或 measured")
        duration = _positive(payload.get("duration_seconds"))
        if duration is None:
            raise ToilError("invalid_duration", "duration_seconds 必须为正数")
        evidence = payload.get("evidence")
        if category == "measured":
            if not isinstance(evidence, str) or not evidence.strip():
                raise ToilError("evidence_required", "实测录入必须提供证据引用")
            evidence = label(evidence)
        else:
            evidence = None  # 人工声明不携带实测证据，明确区分
        external = service + ":" + task
        data = {
            "service": service, "task": task, "category": category,
            "duration_seconds": duration, "evidence": evidence,
            "owner": label(payload.get("owner")) if payload.get("owner") else None,
            "note": label(payload.get("note")) if payload.get("note") else None,
            "ts": _savings(payload.get("ts")) or self.clock(),
            "code": service,
        }
        request_id = _ident(payload.get("request_id"), "request_id")
        expected = payload.get("expected_version")
        return self._write(tenant, K_ENTRY, external, data, user,
                           "toil_entry_add", request_id, expected_version=expected)

    def add_automation(self, tenant, payload, user):
        service = _ident(payload.get("service"), "service")
        name = _ident(payload.get("name"), "name")
        category = payload.get("category")
        if category not in CATEGORIES:
            raise ToilError("invalid_category", "category 必须为 manual 或 measured")
        data = {"service": service, "name": name, "category": category,
                "code": service, "evidence": None,
                "book": None, "version": None, "execution_id": None,
                "before_seconds": None, "after_seconds": None,
                "saved_seconds": None, "estimated_savings_seconds": None}
        if category == "measured":
            before = _savings(payload.get("before_seconds"))
            after = _savings(payload.get("after_seconds"))
            if before is None or after is None:
                raise ToilError("invalid_automation", "实测自动化必须提供 before_seconds 与 after_seconds")
            if before - after < 0:
                raise ToilError("invalid_savings", "节省不得为负（after 不得大于 before）")
            evidence = payload.get("evidence")
            if not isinstance(evidence, str) or not evidence.strip():
                raise ToilError("evidence_required", "实测自动化必须提供证据引用")
            book = payload.get("book")
            execution_id = payload.get("execution_id")
            if not (isinstance(book, str) and book.strip() and
                    isinstance(execution_id, str) and execution_id.strip()):
                raise ToilError("invalid_automation", "实测自动化须关联 runbook 执行")
            raw_version = payload.get("version")
            version_value = label(raw_version) if isinstance(raw_version, str) else \
                (raw_version if type(raw_version) in (int, float) else None)
            data.update({"book": label(book), "version": version_value,
                         "execution_id": label(execution_id), "before_seconds": before,
                         "after_seconds": after, "saved_seconds": before - after,
                         "evidence": label(evidence)})
        estimate = payload.get("estimated_savings_seconds")
        if estimate is not None:
            estimate = _savings(estimate)
            if estimate is None:
                raise ToilError("invalid_estimate", "estimated_savings_seconds 必须为非负数")
            data["estimated_savings_seconds"] = estimate
        request_id = _ident(payload.get("request_id"), "request_id")
        expected = payload.get("expected_version")
        external = service + ":" + name
        return self._write(tenant, K_AUTOMATION, external, data, user,
                           "toil_automation_add", request_id, expected_version=expected)

    # ---------- 读取 ----------
    def list_entries(self, tenant, payload):
        rows = self.pilot.rows(tenant, K_ENTRY)
        service = payload.get("service")
        category = payload.get("category")
        ts_from = _savings(payload.get("from"))
        ts_to = _savings(payload.get("to"))
        out = []
        for row in rows:
            if row.get("tenant") != tenant:
                continue
            if service and row.get("service") != service:
                continue
            if category and row.get("category") != category:
                continue
            ts = _savings(row.get("ts"))
            if ts_from is not None and (ts is None or ts < ts_from):
                continue
            if ts_to is not None and (ts is None or ts > ts_to):
                continue
            out.append(row)
        return out

    def list_automations(self, tenant, payload):
        rows = self.pilot.rows(tenant, K_AUTOMATION)
        service = payload.get("service")
        category = payload.get("category")
        out = []
        for row in rows:
            if row.get("tenant") != tenant:
                continue
            if service and row.get("service") != service:
                continue
            if category and row.get("category") != category:
                continue
            out.append(row)
        return out

    # ---------- 汇总 ----------
    def summary(self, tenant, payload):
        window_days = payload.get("window_days", 30)
        # GET params arrive from ext.py as query strings; empty means "not supplied".
        if isinstance(window_days, str):
            if not window_days.strip():
                window_days = 30
            else:
                try:
                    window_days = float(window_days)
                except (TypeError, ValueError):
                    raise ToilError("invalid_window", "window_days 必须在 (0, 366] 区间")
        if isinstance(window_days, bool) or not isinstance(window_days, (int, float)) or \
                window_days <= 0 or window_days > 366:
            raise ToilError("invalid_window", "window_days 必须在 (0, 366] 区间")
        window_days = float(window_days)
        now = self.clock()
        window_seconds = window_days * DAY
        start = now - window_seconds

        entries = self.list_entries(tenant, {"from": start, "to": now})
        automations = self.list_automations(tenant, {})
        measured_entries = [r for r in entries if r.get("category") == "measured"]
        manual_entries = [r for r in entries if r.get("category") == "manual"]
        entry_count = len(entries)
        has_entries = bool(entries)
        has_automation = bool(automations)

        manual_hours = sum(_savings(r.get("duration_seconds")) or 0
                           for r in manual_entries) / 3600 if has_entries else None
        measured_hours = sum(_savings(r.get("duration_seconds")) or 0
                             for r in measured_entries) / 3600 if has_entries else None

        measured_saves = [r.get("saved_seconds") for r in automations
                          if r.get("category") == "measured" and
                          r.get("saved_seconds") is not None]
        estimated_saves = [r.get("estimated_savings_seconds") for r in automations
                           if r.get("estimated_savings_seconds") is not None]
        measured_saved_hours = sum(measured_saves) / 3600 if measured_saves else None
        estimated_saved_hours = sum(estimated_saves) / 3600 if estimated_saves else None

        # 整改趋势：只读真实 remediation_action 行。
        actions = [r for r in self.pilot.rows(tenant, K_ACTION)
                   if r.get("tenant") == tenant]
        done = [r for r in actions if r.get("status") == "done" and
                _savings(r.get("completed_at")) is not None and
                start <= _savings(r.get("completed_at")) <= now]
        buckets = []
        if done:
            week_count = max(1, int((window_seconds + WEEK - 1) // WEEK))
            for index in range(week_count):
                bucket_start = start + index * WEEK
                completed = sum(1 for r in done
                                if bucket_start <= _savings(r.get("completed_at")) <
                                bucket_start + WEEK)
                buckets.append({"index": index + 1,
                                "start": bucket_start,
                                "end": min(bucket_start + WEEK, now),
                                "week_seconds": WEEK,
                                "completed": completed})
            trend = {"status": "recorded", "buckets": buckets,
                     "total_completed": len(done)}
        else:
            trend = _unknown("no_data", buckets=[], total_completed=None)

        open_items = []
        overdue = 0
        for row in actions:
            if row.get("status") == "done":
                continue
            due = _savings(row.get("due"))
            is_overdue = due is not None and now > due
            if is_overdue:
                overdue += 1
            open_items.append({"action_id": row.get("action_id") or row.get("id"),
                               "owner": row.get("owner"),
                               "due": due, "overdue": is_overdue})
        if actions:
            open_items.sort(key=lambda item: (item["due"] is None,
                                              item["due"] if item["due"] is not None else 0))
            responsibility = {"status": "recorded", "open": len(open_items),
                              "overdue": overdue, "items": open_items}
        else:
            responsibility = _unknown("no_data", open=None, overdue=None, items=[])

        status = "recorded" if (has_entries or has_automation or actions) else UNKNOWN
        result = {
            "status": status,
            "source": MISSING if status == UNKNOWN else "ext_entities",
            "tenant": tenant,
            "window_days": window_days,
            "window_seconds": window_seconds,
            "rate_denominator_days": window_days,
            "week_seconds": WEEK,
            "manual_hours": manual_hours,
            "measured_hours": measured_hours,
            "automation_measured_saved_hours": measured_saved_hours,
            "automation_estimated_saved_hours": estimated_saved_hours,
            "estimate_label": ESTIMATE_LABEL,
            "estimate_is_fact": False,
            "estimate_excluded_from_measured": True,
            "remediation_trend": trend,
            "responsibility": responsibility,
            "entry_count": entry_count if has_entries else None,
            "entry_rate_per_week": (entry_count / window_days * 7) if has_entries else None,
            "remediation_rate_per_week": (len(done) / window_days * 7) if done else 0.0,
            "as_of": now,
        }
        return result

    def snapshot(self, tenant, payload):
        summary = self.summary(tenant, payload)
        canonical = json.dumps(summary, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), default=str)
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        external = "snap-" + digest[:32]
        data = {"window_days": payload.get("window_days", 30),
                "digest": digest, "summary": summary, "code": "toil_snapshot"}
        request_id = payload.get("request_id") or external
        row = self._write(tenant, K_SNAPSHOT, external, data,
                          payload.get("_user", "system"), "toil_snapshot", request_id)
        return {"digest": digest, "snapshot": row, "summary": summary}

    # ---------- 分派 ----------
    def handle(self, method, action, tenant, user, payload, **kwargs):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise ToilError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise ToilError("unknown_action", "未知动作", 404)
        if action in WRITE_ACTIONS:
            if self.platform.iam and not self.platform.iam.check(user, "sre_toil:write"):
                raise ToilError("permission_denied", "无 Toil 数据写入权限", 403)
        else:
            if self.platform.iam and not self.platform.iam.check(user, "sre_toil:read"):
                raise ToilError("permission_denied", "无 Toil 数据读取权限", 403)
        if action == "toil_entry_add":
            return self.add_entry(tenant, payload, user)
        if action == "toil_automation_add":
            return self.add_automation(tenant, payload, user)
        if action == "toil_entry_list":
            return self.list_entries(tenant, payload)
        if action == "toil_automation_list":
            return self.list_automations(tenant, payload)
        if action == "toil_summary":
            return self.summary(tenant, payload)
        if action == "toil_snapshot":
            payload["_user"] = user
            return self.snapshot(tenant, payload)
        raise ToilError("unknown_action", "未知动作", 404)
