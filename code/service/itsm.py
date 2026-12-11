# -*- coding: utf-8 -*-
"""R4.4 ITSM 服务台：队列 / SLA / 工单 / 事件 / 关联 / 知识草稿。

DDL 由 ``ItsmService.ensure()`` 幂等创建，旧 ``tickets`` 表只读迁移；
不修改 ``db.py`` / ``ext.py``，由集成批注册与分派。
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime, time as _time, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9 fallback
    ZoneInfo = None


STATUSES = ("new", "assigned", "in_progress", "pending", "resolved", "closed")
ALLOWED = {
    "new": ("assigned", "in_progress"),
    "assigned": ("in_progress", "pending"),
    "in_progress": ("pending", "resolved"),
    "pending": ("in_progress", "resolved"),
    "resolved": ("closed", "in_progress"),
    "closed": ("in_progress",),
}

PRIORITIES = ("P1", "P2", "P3", "P4")
PRIORITY_ORDER = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}
SLA_DEFAULTS = {
    "P1": (15, 240),
    "P2": (30, 480),
    "P3": (240, 4320),
    "P4": (480, 7200),
}

TYPES = ("incident", "request", "change", "problem")
TYPE_NAMES = {
    "incident": "事件",
    "request": "服务请求",
    "change": "变更",
    "problem": "问题",
}
TYPE_FIELDS = {
    "incident": ("system", "impact_scope"),
    "request": ("catalog_item",),
    "change": ("change_window", "rollback_plan", "risk_level"),
    "problem": ("affected_services",),
}

DEFAULT_CALENDAR = {
    "tz": "Asia/Shanghai",
    "days": [1, 2, 3, 4, 5],
    "windows": [["09:00", "18:00"]],
    "holidays": [],
}

_IMPACT_ALIASES = {
    "low": "low", "medium": "medium", "high": "high", "critical": "critical",
    "低": "low", "中": "medium", "高": "high", "紧急": "critical",
}
_LEVEL_PRIORITY = {
    "紧急": "P1", "严重": "P2", "一般": "P3", "提示": "P4",
    "critical": "P1", "high": "P2", "medium": "P3", "low": "P4",
    "p1": "P1", "p2": "P2", "p3": "P3", "p4": "P4",
}
_PRIORITY_LEVEL = {
    "P1": ("critical", "critical"),
    "P2": ("high", "high"),
    "P3": ("medium", "medium"),
    "P4": ("low", "low"),
}
_LEGACY_STATUS = {
    "待处理": "new",
    "处理中": "in_progress",
    "已恢复": "pending",
    "已关闭": "closed",
}

_TICKET_COLS = (
    "tenant", "id", "code", "type", "title", "description", "status",
    "priority", "impact", "urgency", "queue_id", "reporter", "assignee",
    "source", "alert_id", "ci_id", "sla_id", "response_due", "resolve_due",
    "first_response_at", "paused_at", "pause_total", "resolved_at",
    "closed_at", "csat_score", "csat_comment", "form_data", "tags",
    "solution", "sla_response_state", "sla_resolve_state", "version",
    "created", "updated",
)
_EVENT_COLS = ("tenant", "id", "ticket_id", "at", "actor", "kind", "body",
               "visibility", "meta")
_QUEUE_COLS = ("tenant", "id", "name", "description", "members", "services",
               "assign_strategy", "enabled", "created", "updated")
_SLA_COLS = ("tenant", "id", "name", "calendar", "response_min", "resolve_min",
             "pause_on_pending", "enabled", "created", "updated")
_DRAFT_COLS = ("tenant", "id", "ticket_id", "title", "body", "tags", "status",
               "created", "updated")

_DDL = (
    """CREATE TABLE IF NOT EXISTS itsm_queues(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        name VARCHAR(120) NOT NULL, description TEXT, members TEXT,
        services TEXT, assign_strategy VARCHAR(16) NOT NULL DEFAULT 'round_robin',
        enabled INT NOT NULL DEFAULT 1, created VARCHAR(32) NOT NULL,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_sla_policies(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        name VARCHAR(120) NOT NULL, calendar TEXT,
        response_min INT NOT NULL DEFAULT 30, resolve_min INT NOT NULL DEFAULT 480,
        pause_on_pending INT NOT NULL DEFAULT 1, enabled INT NOT NULL DEFAULT 1,
        created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL,
        PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_tickets(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        code VARCHAR(40) NOT NULL, type VARCHAR(16) NOT NULL,
        title VARCHAR(240) NOT NULL, description TEXT, status VARCHAR(16) NOT NULL,
        priority VARCHAR(8) NOT NULL, impact VARCHAR(16) NOT NULL DEFAULT '',
        urgency VARCHAR(16) NOT NULL DEFAULT '', queue_id VARCHAR(64) NOT NULL DEFAULT '',
        reporter VARCHAR(80) NOT NULL DEFAULT '', assignee VARCHAR(80) NOT NULL DEFAULT '',
        source VARCHAR(16) NOT NULL DEFAULT 'manual', alert_id VARCHAR(96) NOT NULL DEFAULT '',
        ci_id VARCHAR(96) NOT NULL DEFAULT '', sla_id VARCHAR(64) NOT NULL DEFAULT '',
        response_due VARCHAR(32) NOT NULL DEFAULT '',
        resolve_due VARCHAR(32) NOT NULL DEFAULT '',
        first_response_at VARCHAR(32) NOT NULL DEFAULT '',
        paused_at VARCHAR(32) NOT NULL DEFAULT '', pause_total INT NOT NULL DEFAULT 0,
        resolved_at VARCHAR(32) NOT NULL DEFAULT '',
        closed_at VARCHAR(32) NOT NULL DEFAULT '', csat_score INT NOT NULL DEFAULT 0,
        csat_comment TEXT, form_data TEXT, tags TEXT, solution TEXT,
        sla_response_state VARCHAR(16) NOT NULL DEFAULT 'pending',
        sla_resolve_state VARCHAR(16) NOT NULL DEFAULT 'pending',
        version INT NOT NULL DEFAULT 1, created VARCHAR(32) NOT NULL,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_ticket_events(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        ticket_id VARCHAR(64) NOT NULL, at VARCHAR(32) NOT NULL,
        actor VARCHAR(80) NOT NULL DEFAULT '', kind VARCHAR(24) NOT NULL,
        body TEXT, visibility VARCHAR(16) NOT NULL DEFAULT 'internal', meta TEXT,
        PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_links(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        ticket_id VARCHAR(64) NOT NULL, link_type VARCHAR(24) NOT NULL,
        ref_type VARCHAR(24) NOT NULL, ref_id VARCHAR(96) NOT NULL,
        label VARCHAR(160) NOT NULL DEFAULT '', created VARCHAR(32) NOT NULL,
        PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_kb_drafts(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        ticket_id VARCHAR(64) NOT NULL DEFAULT '', title VARCHAR(200) NOT NULL,
        body TEXT, tags TEXT, status VARCHAR(16) NOT NULL DEFAULT 'draft',
        created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL,
        PRIMARY KEY (tenant, id))""",
)

_INDEX_SQLITE = (
    "CREATE INDEX IF NOT EXISTS idx_itsm_t_status ON itsm_tickets(tenant,status,updated)",
    "CREATE INDEX IF NOT EXISTS idx_itsm_t_assignee ON itsm_tickets(tenant,assignee,status)",
    "CREATE INDEX IF NOT EXISTS idx_itsm_t_code ON itsm_tickets(tenant,code)",
    "CREATE INDEX IF NOT EXISTS idx_itsm_t_queue ON itsm_tickets(tenant,queue_id,status)",
    "CREATE INDEX IF NOT EXISTS idx_itsm_t_alert ON itsm_tickets(tenant,alert_id)",
    "CREATE INDEX IF NOT EXISTS idx_itsm_ev_ticket ON itsm_ticket_events(tenant,ticket_id,at)",
    "CREATE INDEX IF NOT EXISTS idx_itsm_links_ticket ON itsm_links(tenant,ticket_id)",
    "CREATE INDEX IF NOT EXISTS idx_itsm_links_ref ON itsm_links(tenant,ref_type,ref_id)",
)

_INDEX_MYSQL = (
    ("idx_itsm_t_status", "itsm_tickets", ("tenant", "status", "updated")),
    ("idx_itsm_t_assignee", "itsm_tickets", ("tenant", "assignee", "status")),
    ("idx_itsm_t_code", "itsm_tickets", ("tenant", "code")),
    ("idx_itsm_t_queue", "itsm_tickets", ("tenant", "queue_id", "status")),
    ("idx_itsm_t_alert", "itsm_tickets", ("tenant", "alert_id")),
    ("idx_itsm_ev_ticket", "itsm_ticket_events", ("tenant", "ticket_id", "at")),
    ("idx_itsm_links_ticket", "itsm_links", ("tenant", "ticket_id")),
    ("idx_itsm_links_ref", "itsm_links", ("tenant", "ref_type", "ref_id")),
)


class ItsmError(ValueError):
    """带 HTTP 语义的 ITSM 业务异常。"""

    def __init__(self, message, status=400, code="itsm_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _j(value, default):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    if value is None:
        return default
    return value


def _js(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def _present(value):
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return value is not None and str(value).strip() != ""


def _normalize_level(value, label="影响范围"):
    key = str(value or "").strip().lower()
    if key in _IMPACT_ALIASES:
        return _IMPACT_ALIASES[key]
    raise ItsmError("%s无效: %s" % (label, value), code="invalid_%s" % label)


def _normalize_impact(value):
    return _normalize_level(value, "影响范围")


def _normalize_urgency(value):
    return _normalize_level(value, "紧急程度")


def priority_for(impact, urgency):
    """impact × urgency 权重矩阵：score 1-16 → P1-P4。"""
    score = ({"low": 1, "medium": 2, "high": 3, "critical": 4}[_normalize_impact(impact)]
             * {"low": 1, "medium": 2, "high": 3, "critical": 4}[_normalize_urgency(urgency)])
    if score >= 12:
        return "P1"
    if score >= 8:
        return "P2"
    if score >= 4:
        return "P3"
    return "P4"


def _tzobj(name):
    name = str(name or "Asia/Shanghai")
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    if name in ("UTC", "Etc/UTC", "GMT"):
        return timezone.utc
    return timezone(timedelta(hours=8))


def _calendar(value):
    cal = {
        "tz": DEFAULT_CALENDAR["tz"],
        "days": list(DEFAULT_CALENDAR["days"]),
        "windows": [list(w) for w in DEFAULT_CALENDAR["windows"]],
        "holidays": [],
    }
    data = _j(value, {})
    if isinstance(data, dict):
        for key in ("tz", "days", "windows", "holidays"):
            if key in data and data[key] not in (None, ""):
                cal[key] = data[key]
    try:
        if isinstance(cal["days"], str):
            cal["days"] = [int(x) for x in cal["days"].split(",") if str(x).strip()]
        else:
            cal["days"] = [int(x) for x in cal["days"]]
    except (TypeError, ValueError):
        cal["days"] = list(DEFAULT_CALENDAR["days"])
    if isinstance(cal["holidays"], str):
        cal["holidays"] = [x.strip() for x in cal["holidays"].split(",") if x.strip()]
    elif not isinstance(cal["holidays"], list):
        cal["holidays"] = []
    if not isinstance(cal["windows"], list) or not cal["windows"]:
        cal["windows"] = [list(w) for w in DEFAULT_CALENDAR["windows"]]
    return cal


def _day_start(day, tz):
    return datetime.combine(day, _time(0, 0), tzinfo=tz)


def _is_workday(base, cal):
    if base.isoweekday() not in set(cal.get("days") or DEFAULT_CALENDAR["days"]):
        return False
    return base.strftime("%Y-%m-%d") not in set(str(x) for x in cal.get("holidays") or [])


def _windows(base, cal):
    out = []
    for pair in cal.get("windows") or DEFAULT_CALENDAR["windows"]:
        try:
            start = str(pair[0]).split(":")
            end = str(pair[1]).split(":")
            sh, sm = int(start[0]), int(start[1]) if len(start) > 1 else 0
            eh, em = int(end[0]), int(end[1]) if len(end) > 1 else 0
        except (IndexError, TypeError, ValueError):
            continue
        begin = base + timedelta(hours=sh, minutes=sm)
        finish = base + timedelta(hours=eh, minutes=em)
        if finish > begin:
            out.append((begin, finish))
    out.sort(key=lambda item: item[0])
    return out


def add_work_minutes(start, minutes, cal=None):
    """按工作日历从 start 起累加 work minutes（纯 Python）。"""
    cal = _calendar(cal)
    minutes = float(minutes or 0)
    if minutes <= 0:
        return start
    tz = _tzobj(cal.get("tz"))
    cur = start.astimezone(tz) if start.tzinfo else start.replace(tzinfo=tz)
    remaining = minutes
    guard = 0
    while remaining > 0 and guard < 4000:
        base = _day_start(cur.date(), tz)
        if _is_workday(base, cal):
            for begin, finish in _windows(base, cal):
                if finish <= cur:
                    continue
                begin = max(begin, cur)
                avail = (finish - begin).total_seconds() / 60.0
                if avail <= 0:
                    continue
                if avail >= remaining:
                    return begin + timedelta(minutes=remaining)
                remaining -= avail
        cur = _day_start(cur.date() + timedelta(days=1), tz)
        guard += 1
    return cur


def work_minutes_between(start, end, cal=None):
    """两个时间点之间的有效工作分钟数（end <= start 返回 0）。"""
    if start is None or end is None or end <= start:
        return 0.0
    cal = _calendar(cal)
    tz = _tzobj(cal.get("tz"))
    cur = start.astimezone(tz) if start.tzinfo else start.replace(tzinfo=tz)
    stop = end.astimezone(tz) if end.tzinfo else end.replace(tzinfo=tz)
    if stop <= cur:
        return 0.0
    total = 0.0
    guard = 0
    while cur < stop and guard < 4000:
        base = _day_start(cur.date(), tz)
        if _is_workday(base, cal):
            for begin, finish in _windows(base, cal):
                if finish <= cur:
                    continue
                if begin >= stop:
                    break
                left = max(begin, cur)
                right = min(finish, stop)
                if right > left:
                    total += (right - left).total_seconds() / 60.0
        cur = _day_start(cur.date() + timedelta(days=1), tz)
        guard += 1
    return total


def _members(value):
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            rows = json.loads(text)
        except (TypeError, ValueError):
            rows = [x.strip() for x in text.split(",") if x.strip()]
    else:
        rows = _j(value, [])
    if isinstance(rows, str):
        rows = [x.strip() for x in rows.split(",") if x.strip()]
    if isinstance(rows, dict):
        rows = list(rows.keys())
    out = []
    for row in rows or []:
        if isinstance(row, dict):
            row = row.get("user") or row.get("username") or row.get("name") or ""
        row = str(row or "").strip()
        if row and row not in out:
            out.append(row)
    return out


class ItsmService:
    """ITSM 服务台服务：工单生命周期、SLA、可见性与迁移。"""

    def __init__(self, repo=None, iam=None, platform=None, clock=None, notify=None):
        self.repo = repo if repo is not None else getattr(platform, "repo", None)
        self.platform = platform
        self.iam = iam if iam is not None else getattr(platform, "iam", None)
        self.notify = notify if notify is not None else getattr(platform, "notify", None)
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._ensured = False
        self.ensure()

    # ------------------------------------------------------------------
    # 建表与迁移
    # ------------------------------------------------------------------
    def ensure(self):
        """幂等创建 ITSM 表，并在首次空表时迁移旧 tickets。"""
        with self._lock:
            if self._ensured:
                return self
            repo = self.repo
            if repo is None:
                return self
            sqlite = bool(getattr(repo, "_is_sqlite", True))
            suffix = "" if sqlite else " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            for sql in _DDL:
                repo._exec(sql + suffix)
            if sqlite:
                for sql in _INDEX_SQLITE:
                    repo._exec(sql)
            else:
                for name, table, cols in _INDEX_MYSQL:
                    try:
                        repo._exec("CREATE INDEX %s ON %s(%s)" % (
                            name, table, ",".join("`%s`" % c for c in cols)))
                    except Exception:
                        pass
            self._migrate_legacy()
            self._ensured = True
        return self

    def _migrate_legacy(self):
        repo = self.repo
        try:
            if repo._q("SELECT id FROM itsm_tickets LIMIT 1"):
                return
        except Exception:
            return
        try:
            rows = repo._q("SELECT * FROM tickets")
        except Exception:
            return
        if not rows:
            return
        try:
            rows = sorted(rows, key=lambda row: float(row.get("created") or 0))
        except (TypeError, ValueError):
            pass
        now = self._now()
        cal = _calendar(None)
        tz = _tzobj(cal.get("tz"))
        for row in rows:
            tid = str(row.get("id") or ("legacy-%s" % uuid.uuid4().hex[:10]))
            tenant = str(row.get("tenant") or "hq")
            level = str(row.get("level") or "")
            priority = _LEVEL_PRIORITY.get(level.strip().lower(), "P3")
            impact, urgency = _PRIORITY_LEVEL.get(priority, ("medium", "medium"))
            created = self._legacy_time(row.get("created"), now, tz)
            updated = self._legacy_time(row.get("updated"), now, tz)
            ticket = {
                "tenant": tenant, "id": tid,
                "code": ("ITSM-LEGACY-%s" % tid)[:40],
                "type": "incident", "title": str(row.get("title") or ("历史工单 %s" % tid))[:240],
                "description": "", "status": _LEGACY_STATUS.get(str(row.get("status") or ""), "new"),
                "priority": priority, "impact": impact, "urgency": urgency,
                "queue_id": "", "reporter": "",
                "assignee": str(row.get("owner") or "")[:80],
                "source": "legacy", "alert_id": str(row.get("alert_id") or "")[:96],
                "ci_id": "", "sla_id": "", "response_due": "", "resolve_due": "",
                "first_response_at": "", "paused_at": "", "pause_total": 0,
                "resolved_at": "", "closed_at": "", "csat_score": 0,
                "csat_comment": "", "form_data": {"system": str(row.get("sys_name") or "")},
                "tags": [], "solution": "", "sla_response_state": "pending",
                "sla_resolve_state": "pending", "version": 1,
                "created": created, "updated": updated,
            }
            self._save_ticket(ticket)
            history = _j(row.get("history"), [])
            if not isinstance(history, list):
                history = []
            for index, item in enumerate(history):
                entry = item if isinstance(item, dict) else {"action": str(item)}
                body = str(entry.get("action") or entry.get("note") or "")
                actor = str(entry.get("by") or entry.get("actor") or "")
                at = str(entry.get("time") or entry.get("at") or created)
                self._add_event(tenant, tid, at, actor, "legacy", body, "internal",
                                {"legacy": True}, event_id="legacy:%s:%d" % (tid, index),
                                ignore=True)

    @staticmethod
    def _legacy_time(value, fallback, tz):
        try:
            return datetime.fromtimestamp(float(value), tz).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError):
            return str(value or datetime.fromtimestamp(float(fallback), tz).strftime(
                "%Y-%m-%d %H:%M:%S"))

    # ------------------------------------------------------------------
    # 基础读写
    # ------------------------------------------------------------------
    def _now(self):
        return float(self.clock())

    def _now_dt(self, now=None, cal=None):
        return datetime.fromtimestamp(float(now if now is not None else self._now()),
                                      _tzobj(_calendar(cal).get("tz")))

    @staticmethod
    def _fmt(dt):
        return dt.strftime("%Y-%m-%d %H:%M:%S")

    def _fmt_now(self, now=None, cal=None):
        return self._fmt(self._now_dt(now, cal))

    @staticmethod
    def _parse_dt(value, cal=None):
        if value in (None, ""):
            return None
        tz = _tzobj(_calendar(cal).get("tz"))
        if isinstance(value, (int, float)):
            try:
                return datetime.fromtimestamp(float(value), tz)
            except (ValueError, OSError):
                return None
        text = str(value).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=tz)
            except ValueError:
                continue
        try:
            return datetime.fromtimestamp(float(text), tz)
        except (TypeError, ValueError, OSError):
            return None

    def _insert_ignore(self, table, cols, values):
        verb = "INSERT OR IGNORE" if getattr(self.repo, "_is_sqlite", True) else "INSERT IGNORE"
        sql = "%s INTO %s(%s) VALUES(%s)" % (
            verb, table, ",".join("`%s`" % c for c in cols),
            ",".join(["?"] * len(cols)))
        self.repo._exec(sql, tuple(values))

    def _save_ticket(self, ticket):
        values = []
        for col in _TICKET_COLS:
            value = ticket.get(col)
            if col in ("form_data", "tags"):
                default = {} if col == "form_data" else []
                value = _js(value if value is not None else default)
            if value is None:
                value = ""
            values.append(value)
        self.repo._upsert("itsm_tickets", list(_TICKET_COLS), tuple(values))

    @staticmethod
    def _decode_ticket(row):
        ticket = dict(row)
        ticket["form_data"] = _j(ticket.get("form_data"), {})
        ticket["tags"] = _j(ticket.get("tags"), [])
        ticket["version"] = int(ticket.get("version") or 1)
        ticket["pause_total"] = int(ticket.get("pause_total") or 0)
        ticket["csat_score"] = int(ticket.get("csat_score") or 0)
        return ticket

    def _get_ticket(self, tenant, ticket_id):
        rows = self.repo._q(
            "SELECT * FROM itsm_tickets WHERE tenant=? AND id=?", (tenant, ticket_id))
        return self._decode_ticket(rows[0]) if rows else None

    def _get_queue(self, tenant, queue_id):
        if not queue_id:
            return None
        rows = self.repo._q(
            "SELECT * FROM itsm_queues WHERE tenant=? AND id=?", (tenant, queue_id))
        if not rows:
            return None
        queue = dict(rows[0])
        queue["members"] = _members(queue.get("members"))
        queue["services"] = _members(queue.get("services"))
        queue["enabled"] = int(queue.get("enabled") or 0)
        return queue

    def _get_sla(self, tenant, sla_id):
        if not sla_id:
            return None
        rows = self.repo._q(
            "SELECT * FROM itsm_sla_policies WHERE tenant=? AND id=?", (tenant, sla_id))
        return dict(rows[0]) if rows else None

    def _policy(self, tenant, sla_id, priority):
        row = self._get_sla(tenant, sla_id)
        if row:
            return {
                "id": row.get("id") or "",
                "name": row.get("name") or "",
                "response_min": int(row.get("response_min") or 0),
                "resolve_min": int(row.get("resolve_min") or 0),
                "pause_on_pending": bool(int(row.get("pause_on_pending") or 0)),
                "calendar": _calendar(row.get("calendar")),
            }
        response_min, resolve_min = SLA_DEFAULTS.get(priority or "P3", SLA_DEFAULTS["P3"])
        return {
            "id": "default-%s" % str(priority or "P3").lower(),
            "name": "默认 SLA - %s" % (priority or "P3"),
            "response_min": response_min,
            "resolve_min": resolve_min,
            "pause_on_pending": True,
            "calendar": _calendar(None),
        }

    def _ticket_calendar(self, tenant, ticket):
        return self._policy(tenant, ticket.get("sla_id") or "",
                            ticket.get("priority") or "P3")["calendar"]

    def _add_event(self, tenant, ticket_id, at, actor, kind, body="",
                   visibility="internal", meta=None, event_id=None, ignore=False):
        event = {
            "tenant": tenant, "id": event_id or ("ev-" + uuid.uuid4().hex[:16]),
            "ticket_id": ticket_id, "at": str(at or self._fmt_now()),
            "actor": str(actor or ""), "kind": str(kind or "comment"),
            "body": body or "", "visibility": visibility or "internal",
            "meta": meta or {},
        }
        values = tuple(_js(event[c]) if c == "meta" else event[c] for c in _EVENT_COLS)
        if ignore:
            self._insert_ignore("itsm_ticket_events", _EVENT_COLS, values)
        else:
            self.repo._upsert("itsm_ticket_events", list(_EVENT_COLS), values)
        return event

    def _events(self, tenant, ticket_id):
        rows = self.repo._q(
            "SELECT * FROM itsm_ticket_events WHERE tenant=? AND ticket_id=? "
            "ORDER BY at, id", (tenant, ticket_id))
        out = []
        for row in rows:
            event = dict(row)
            event["meta"] = _j(event.get("meta"), {})
            out.append(event)
        return out

    def _audit(self, user, action, detail, tenant, target=""):
        if not self.iam:
            return
        try:
            self.iam.audit(user or "system", action, detail, tenant=tenant,
                           module="itsm", target=str(target or "")[:80])
        except TypeError:
            try:
                self.iam.audit(user or "system", action, detail)
            except Exception:
                pass
        except Exception:
            pass

    def _inbox(self, tenant, user, title, data):
        if not user:
            return False
        put = getattr(self.platform, "_msg_put", None)
        if not callable(put):
            return False
        try:
            mid = "itsm:%s:%s:%s" % (tenant, user, uuid.uuid4().hex[:12])
            put(tenant, mid, str(title)[:120], dict(data or {}))
            return True
        except Exception:
            return False

    def _perms(self, user):
        if not self.iam or not user:
            return []
        try:
            return list(self.iam.perms_of(user) or [])
        except Exception:
            return []

    def _is_admin(self, user, perms=None):
        perms = perms if perms is not None else self._perms(user)
        return "*" in perms or "ext:admin" in perms or "itsm:admin" in perms

    def _can_view(self, tenant, user, ticket, perms=None):
        if user and self._is_admin(user, perms):
            return True
        if user and user in (ticket.get("reporter"), ticket.get("assignee")):
            return True
        queue = self._get_queue(tenant, ticket.get("queue_id"))
        return bool(queue and user in queue.get("members", []))

    def _require_visible(self, tenant, user, ticket_id):
        ticket = self._get_ticket(tenant, ticket_id)
        if not ticket or not self._can_view(tenant, user, ticket):
            raise ItsmError("工单不存在", 404, "ticket_not_found")
        return ticket

    # ------------------------------------------------------------------
    # SLA
    # ------------------------------------------------------------------
    def _sla_view(self, ticket, now):
        policy = self._policy(ticket.get("tenant") or "", ticket.get("sla_id") or "",
                              ticket.get("priority") or "P3")
        cal = policy["calendar"]
        tz = _tzobj(cal.get("tz"))
        now_dt = datetime.fromtimestamp(float(now), tz)

        def risk_state(remaining, total):
            if remaining <= 0:
                return "breached"
            if remaining < 30 or (total > 0 and remaining < float(total) * 0.2):
                return "at_risk"
            return "pending"

        response_due = self._parse_dt(ticket.get("response_due"), cal)
        first = self._parse_dt(ticket.get("first_response_at"), cal)
        if not response_due:
            response = {"due": "", "state": "pending", "remaining_min": None,
                        "total_min": policy["response_min"],
                        "met_at": ticket.get("first_response_at") or ""}
        elif first:
            response = {
                "due": ticket.get("response_due"),
                "state": "met" if first <= response_due else "breached",
                "remaining_min": 0.0, "total_min": policy["response_min"],
                "met_at": ticket.get("first_response_at") or "",
            }
        else:
            remaining = (work_minutes_between(now_dt, response_due, cal)
                         if now_dt < response_due else 0.0)
            response = {
                "due": ticket.get("response_due"),
                "state": risk_state(remaining, policy["response_min"]),
                "remaining_min": round(remaining, 1),
                "total_min": policy["response_min"], "met_at": "",
            }

        resolve_due = self._parse_dt(ticket.get("resolve_due"), cal)
        finish = (self._parse_dt(ticket.get("resolved_at"), cal)
                  or self._parse_dt(ticket.get("closed_at"), cal))
        paused_at = self._parse_dt(ticket.get("paused_at"), cal)
        paused = bool(policy["pause_on_pending"] and ticket.get("status") == "pending"
                      and paused_at)
        if not resolve_due:
            resolve = {"due": "", "state": "pending", "remaining_min": None,
                       "total_min": policy["resolve_min"], "met_at": ""}
        elif finish:
            resolve = {
                "due": ticket.get("resolve_due"),
                "state": "met" if finish <= resolve_due else "breached",
                "remaining_min": 0.0, "total_min": policy["resolve_min"],
                "met_at": ticket.get("resolved_at") or ticket.get("closed_at") or "",
            }
        elif paused:
            remaining = (work_minutes_between(paused_at, resolve_due, cal)
                         if paused_at < resolve_due else 0.0)
            resolve = {
                "due": ticket.get("resolve_due"),
                "state": "breached" if remaining <= 0 else "paused",
                "remaining_min": round(remaining, 1),
                "total_min": policy["resolve_min"], "met_at": "",
            }
        else:
            remaining = (work_minutes_between(now_dt, resolve_due, cal)
                         if now_dt < resolve_due else 0.0)
            resolve = {
                "due": ticket.get("resolve_due"),
                "state": risk_state(remaining, policy["resolve_min"]),
                "remaining_min": round(remaining, 1),
                "total_min": policy["resolve_min"], "met_at": "",
            }

        return {
            "response": response, "resolve": resolve,
            "policy": {"id": policy["id"], "name": policy["name"],
                       "response_min": policy["response_min"],
                       "resolve_min": policy["resolve_min"],
                       "pause_on_pending": policy["pause_on_pending"]},
            "pause_total": int(ticket.get("pause_total") or 0),
            "now": self._fmt(now_dt),
        }

    def _apply_sla(self, ticket, now, persist=False):
        view = self._sla_view(ticket, now)
        old = (ticket.get("sla_response_state"), ticket.get("sla_resolve_state"))
        ticket["sla_response_state"] = view["response"]["state"]
        ticket["sla_resolve_state"] = view["resolve"]["state"]
        if persist and old != (ticket["sla_response_state"], ticket["sla_resolve_state"]):
            self.repo._exec(
                "UPDATE itsm_tickets SET sla_response_state=?, sla_resolve_state=? "
                "WHERE tenant=? AND id=?",
                (ticket["sla_response_state"], ticket["sla_resolve_state"],
                 ticket.get("tenant"), ticket.get("id")))
        return view

    def _ticket_view(self, ticket, tenant, now, persist=True):
        row = self._decode_ticket(ticket) if "form_data" not in ticket or \
            isinstance(ticket.get("form_data"), str) else dict(ticket)
        row["sla"] = self._apply_sla(row, now, persist=persist)
        row["next"] = list(ALLOWED.get(row.get("status"), ()))
        row["csat_allowed"] = bool(row.get("status") == "closed"
                                   and int(row.get("csat_score") or 0) == 0)
        queue = self._get_queue(tenant, row.get("queue_id"))
        row["queue"] = ({"id": queue["id"], "name": queue["name"]}
                        if queue else None)
        return row

    # ------------------------------------------------------------------
    # 公开 API
    # ------------------------------------------------------------------
    def meta(self, tenant, user):
        self.ensure()
        now = self._now()
        queues = self.queues(tenant, user)
        slas = self.sla_list(tenant, user)
        oncall = {}
        try:
            if self.platform and hasattr(self.platform, "sre_oncall_current"):
                oncall = self.platform.sre_oncall_current(tenant) or {}
        except Exception:
            oncall = {}
        cis = []
        try:
            if self.platform and getattr(self.platform, "cmdb", None):
                for ci in self.platform.cmdb.cis(tenant, limit=50):
                    cis.append({"id": ci.get("id"), "name": ci.get("name"),
                                "model_key": ci.get("model_key"),
                                "model_name": ci.get("model_name")})
        except Exception:
            cis = []
        return {
            "types": [{"key": key, "name": TYPE_NAMES[key],
                       "fields": list(TYPE_FIELDS[key])} for key in TYPES],
            "type_fields": {key: list(value) for key, value in TYPE_FIELDS.items()},
            "statuses": list(STATUSES),
            "priorities": [{"key": key, "response_min": SLA_DEFAULTS[key][0],
                            "resolve_min": SLA_DEFAULTS[key][1]} for key in PRIORITIES],
            "impacts": ["low", "medium", "high", "critical"],
            "urgencies": ["low", "medium", "high", "critical"],
            "queues": queues, "slas": slas, "oncall": oncall, "ci": cis,
            "auto_close_hours": self._auto_close_hours(),
            "calendar": _calendar(None), "now": self._fmt_now(now),
        }

    def list(self, tenant, user, filters=None):
        self.ensure()
        f = dict(filters or {})
        now = self._now()
        perms = self._perms(user)
        rows = self.repo._q(
            "SELECT * FROM itsm_tickets WHERE tenant=? ORDER BY updated DESC", (tenant,))
        out = []
        for raw in rows:
            ticket = self._decode_ticket(raw)
            if not self._can_view(tenant, user, ticket, perms):
                continue
            self._apply_sla(ticket, now, persist=True)
            if not self._match_filters(ticket, f):
                continue
            out.append(self._ticket_view(ticket, tenant, now, persist=True))
        summary = self._summary(out)
        try:
            page = max(1, int(f.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            size = min(200, max(1, int(f.get("size") or 20)))
        except (TypeError, ValueError):
            size = 20
        start = (page - 1) * size
        return {"total": len(out), "rows": out[start:start + size],
                "summary": summary, "page": page, "size": size}

    def _match_filters(self, ticket, f):
        status = f.get("status")
        if status not in (None, "", "all"):
            wanted = status if isinstance(status, (list, tuple, set)) else \
                [x.strip() for x in str(status).split(",") if x.strip()]
            if ticket.get("status") not in wanted:
                return False
        for key, column in (("type", "type"), ("priority", "priority"),
                            ("assignee", "assignee"), ("reporter", "reporter")):
            value = f.get(key)
            if value not in (None, "") and ticket.get(column) != value:
                return False
        queue_id = f.get("queue") or f.get("queue_id")
        if queue_id not in (None, "") and ticket.get("queue_id") != queue_id:
            return False
        overdue = f.get("overdue")
        if overdue not in (None, "", False, 0, "0", "false", "False"):
            if (ticket.get("sla_response_state") != "breached"
                    and ticket.get("sla_resolve_state") != "breached"):
                return False
        keyword = str(f.get("keyword") or "").strip().lower()
        if keyword:
            haystack = " ".join(str(ticket.get(key) or "") for key in (
                "id", "code", "title", "description", "assignee", "reporter"))
            haystack += " " + _js(ticket.get("form_data") or {})
            if keyword not in haystack.lower():
                return False
        lower = self._bound(f.get("from"))
        upper = self._bound(f.get("to"), end=True)
        if lower or upper:
            created = self._parse_dt(ticket.get("created"))
            if created is None:
                return False
            if lower and created < lower:
                return False
            if upper and created > upper:
                return False
        return True

    @staticmethod
    def _bound(value, end=False):
        if value in (None, ""):
            return None
        tz = _tzobj(DEFAULT_CALENDAR["tz"])
        text = str(value).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=tz)
            except ValueError:
                continue
        try:
            if len(text) <= 10:
                day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=tz)
                return day + timedelta(days=1, seconds=-1) if end else day
        except ValueError:
            pass
        try:
            return datetime.fromtimestamp(float(text), tz)
        except (TypeError, ValueError, OSError):
            return None

    @staticmethod
    def _summary(rows):
        by_status, by_priority, by_type = {}, {}, {}
        open_count = overdue = 0
        for row in rows:
            by_status[row["status"]] = by_status.get(row["status"], 0) + 1
            by_priority[row["priority"]] = by_priority.get(row["priority"], 0) + 1
            by_type[row["type"]] = by_type.get(row["type"], 0) + 1
            if row["status"] != "closed":
                open_count += 1
            if "breached" in (row["sla_response_state"], row["sla_resolve_state"]):
                overdue += 1
        return {"total": len(rows), "open": open_count, "overdue": overdue,
                "by_status": by_status, "by_priority": by_priority,
                "by_type": by_type}

    def detail(self, tenant, user, ticket_id):
        self.ensure()
        ticket = self._require_visible(tenant, user, ticket_id)
        now = self._now()
        view = self._ticket_view(ticket, tenant, now, persist=True)
        view["events"] = self._events(tenant, ticket_id)
        links = self.repo._q(
            "SELECT * FROM itsm_links WHERE tenant=? AND ticket_id=? ORDER BY created",
            (tenant, ticket_id))
        view["links"] = [dict(row) for row in links]
        view["ci"] = self._ci_summary(tenant, ticket.get("ci_id"))
        view["knowledge"] = self._kb_for_ticket(tenant, user, view)
        return view

    def _ci_summary(self, tenant, ci_id):
        if not ci_id or not self.platform or not getattr(self.platform, "cmdb", None):
            return None
        try:
            ci = self.platform.cmdb.ci(tenant, ci_id)
            rels = self.platform.cmdb.rels(tenant, ci_id=ci_id)
            return {"ci": ci, "rels": rels[:20]}
        except Exception:
            return None

    def create(self, tenant, user, payload):
        self.ensure()
        p = dict(payload or {})
        ticket_type = str(p.get("type") or "").strip().lower()
        if ticket_type not in TYPE_FIELDS:
            raise ItsmError("工单类型无效: %s" % p.get("type"), code="invalid_type")
        title = str(p.get("title") or "").strip()
        if not title:
            raise ItsmError("工单标题不能为空", code="title_required")
        form = p.get("form_data") or {}
        if isinstance(form, str):
            form = _j(form, {})
        if not isinstance(form, dict):
            form = {}
        form = dict(form)
        for key in ("system", "impact_scope", "catalog_item", "change_window",
                    "rollback_plan", "risk_level", "affected_services"):
            if key in p and _present(p.get(key)) and not _present(form.get(key)):
                form[key] = p[key]
        missing = [key for key in TYPE_FIELDS[ticket_type] if not _present(form.get(key))]
        if missing:
            raise ItsmError("缺少必填字段: %s" % ",".join(missing),
                            code="field_required")

        impact = _normalize_impact(p.get("impact") or "medium")
        urgency = _normalize_urgency(p.get("urgency") or "medium")
        priority = priority_for(impact, urgency)
        queue_id = str(p.get("queue_id") or "").strip()
        if queue_id and not self._get_queue(tenant, queue_id):
            raise ItsmError("队列不存在: %s" % queue_id, 404, "queue_not_found")
        sla_id = str(p.get("sla_id") or "").strip()
        if sla_id and not self._get_sla(tenant, sla_id):
            raise ItsmError("SLA 策略不存在: %s" % sla_id, 404, "sla_not_found")

        now = self._now()
        policy = self._policy(tenant, sla_id, priority)
        cal = policy["calendar"]
        now_dt = self._now_dt(now, cal)
        created = self._fmt(now_dt)
        response_due = self._fmt(add_work_minutes(now_dt, policy["response_min"], cal))
        resolve_due = self._fmt(add_work_minutes(now_dt, policy["resolve_min"], cal))
        reporter = str(p.get("reporter") or user or "")[:80]
        assignee = str(p.get("assignee") or "")[:80]
        tags = _j(p.get("tags"), [])
        if not isinstance(tags, (list, dict)):
            tags = []
        ticket_id = "tk-" + uuid.uuid4().hex[:12]
        code = "ITSM-%s-%s" % (now_dt.strftime("%Y%m%d"), uuid.uuid4().hex[:4].upper())
        ticket = {
            "tenant": tenant, "id": ticket_id, "code": code,
            "type": ticket_type, "title": title[:240],
            "description": str(p.get("description") or ""),
            "status": "assigned" if assignee else "new",
            "priority": priority, "impact": impact, "urgency": urgency,
            "queue_id": queue_id, "reporter": reporter, "assignee": assignee,
            "source": str(p.get("source") or "manual")[:16],
            "alert_id": str(p.get("alert_id") or "")[:96],
            "ci_id": str(p.get("ci_id") or "")[:96], "sla_id": sla_id,
            "response_due": response_due, "resolve_due": resolve_due,
            "first_response_at": "", "paused_at": "", "pause_total": 0,
            "resolved_at": "", "closed_at": "", "csat_score": 0,
            "csat_comment": "", "form_data": form,
            "tags": tags,
            "solution": str(p.get("solution") or ""),
            "sla_response_state": "pending", "sla_resolve_state": "pending",
            "version": 1, "created": created, "updated": created,
        }
        self._apply_sla(ticket, now, persist=False)
        self._save_ticket(ticket)
        if ticket["ci_id"]:
            self._insert_ignore(
                "itsm_links", ("tenant", "id", "ticket_id", "link_type",
                               "ref_type", "ref_id", "label", "created"),
                (tenant, "link-ci:%s" % ticket_id, ticket_id, "ci", "ci",
                 ticket["ci_id"], str(form.get("system") or "")[:160], created))
        event = self._add_event(
            tenant, ticket_id, created, user, "created", "",
            "internal", {"type": ticket_type, "priority": priority,
                         "source": ticket["source"]})
        self._audit(user, "itsm_ticket_create", "id=%s priority=%s" % (ticket_id, priority),
                    tenant, ticket_id)
        if assignee:
            self._inbox(tenant, assignee, "ITSM 工单分派: %s" % title,
                        {"ticket_id": ticket_id, "code": code,
                         "event_id": event["id"], "kind": "itsm_assign"})
        return self._ticket_view(ticket, tenant, now, persist=False)

    def transition(self, tenant, user, ticket_id, to, body=""):
        self.ensure()
        ticket = self._require_visible(tenant, user, ticket_id)
        target = str(to or "").strip()
        if target not in STATUSES:
            raise ItsmError("目标状态无效: %s" % to, code="invalid_status")
        current = ticket.get("status")
        if target not in ALLOWED.get(current, ()):
            raise ItsmError("非法状态迁移: %s -> %s" % (current, target),
                            code="invalid_transition")
        now = self._now()
        policy = self._policy(tenant, ticket.get("sla_id") or "",
                              ticket.get("priority") or "P3")
        cal = policy["calendar"]
        at = self._fmt_now(now, cal)
        if current == "pending" and target in ("in_progress", "resolved", "closed"):
            if policy["pause_on_pending"]:
                paused = self._parse_dt(ticket.get("paused_at"), cal)
                if paused:
                    minutes = work_minutes_between(paused, self._now_dt(now, cal), cal)
                    if minutes > 0:
                        ticket["pause_total"] = int(round(
                            float(ticket.get("pause_total") or 0) + minutes))
                        due = self._parse_dt(ticket.get("resolve_due"), cal)
                        if due:
                            ticket["resolve_due"] = self._fmt(
                                add_work_minutes(due, minutes, cal))
            ticket["paused_at"] = ""
            ticket["resolved_at"] = ""
        if target == "pending":
            ticket["paused_at"] = at
        if target == "resolved":
            ticket["resolved_at"] = at
        if target == "closed":
            ticket["closed_at"] = at
        if target == "in_progress" and current in ("resolved", "closed"):
            ticket["resolved_at"] = ""
            ticket["closed_at"] = ""
            ticket["csat_score"] = 0
            ticket["csat_comment"] = ""
            due = self._parse_dt(ticket.get("resolve_due"), cal)
            if due is None or due <= self._now_dt(now, cal):
                ticket["resolve_due"] = self._fmt(add_work_minutes(
                    self._now_dt(now, cal), policy["resolve_min"], cal))
            ticket["sla_resolve_state"] = "pending"
        ticket["status"] = target
        ticket["updated"] = at
        ticket["version"] = int(ticket.get("version") or 1) + 1
        self._apply_sla(ticket, now, persist=False)
        self._save_ticket(ticket)
        self._add_event(tenant, ticket_id, at, user, "transition", body or "",
                        "internal", {"from": current, "to": target,
                                     "reason": body or ""})
        self._audit(user, "itsm_ticket_transition",
                    "id=%s %s->%s" % (ticket_id, current, target), tenant, ticket_id)
        view = self._ticket_view(ticket, tenant, now, persist=False)
        if target in ("assigned", "in_progress") and ticket.get("assignee"):
            self._inbox(tenant, ticket["assignee"], "ITSM 工单更新: %s" % ticket.get("title"),
                        {"ticket_id": ticket_id, "code": ticket.get("code"),
                         "kind": "itsm_transition", "status": target})
        return view

    def assign(self, tenant, user, ticket_id, assignee=None, mode="user", queue_id=None):
        self.ensure()
        ticket = self._require_visible(tenant, user, ticket_id)
        mode = str(mode or "user").strip().lower()
        if mode not in ("user", "oncall", "auto"):
            raise ItsmError("分派模式无效: %s" % mode, code="invalid_assign_mode")
        target_queue = str(queue_id or ticket.get("queue_id") or "").strip()
        if queue_id:
            if not self._get_queue(tenant, target_queue):
                raise ItsmError("队列不存在: %s" % target_queue, 404, "queue_not_found")
            ticket["queue_id"] = target_queue
        if mode == "user":
            who = str(assignee or "").strip()
            if not who:
                raise ItsmError("指定分派需提供 assignee", code="assignee_required")
        elif mode == "oncall":
            who = self._oncall_user(tenant)
            if not who:
                who = self._auto_assignee(tenant, target_queue)
        else:
            who = self._auto_assignee(tenant, target_queue)
        if not who:
            raise ItsmError("无可用分派人", code="no_assignee")
        now = self._now()
        at = self._fmt_now(now, self._ticket_calendar(tenant, ticket))
        old_status = ticket.get("status")
        ticket["assignee"] = str(who)[:80]
        if old_status == "new":
            ticket["status"] = "assigned"
        ticket["updated"] = at
        ticket["version"] = int(ticket.get("version") or 1) + 1
        self._apply_sla(ticket, now, persist=False)
        self._save_ticket(ticket)
        self._add_event(tenant, ticket_id, at, user, "assigned", "",
                        "internal", {"assignee": ticket["assignee"], "mode": mode,
                                     "queue_id": ticket.get("queue_id") or "",
                                     "from": old_status, "to": ticket["status"]})
        self._audit(user, "itsm_ticket_assign",
                    "id=%s assignee=%s mode=%s" % (ticket_id, ticket["assignee"], mode),
                    tenant, ticket_id)
        self._inbox(tenant, ticket["assignee"], "ITSM 工单分派: %s" % ticket.get("title"),
                    {"ticket_id": ticket_id, "code": ticket.get("code"),
                     "kind": "itsm_assign"})
        return self._ticket_view(ticket, tenant, now, persist=False)

    def _oncall_user(self, tenant):
        try:
            data = self.platform.sre_oncall_current(tenant) if self.platform else {}
        except Exception:
            data = {}
        for key in ("primary", "backup"):
            item = (data or {}).get(key) or {}
            who = str(item.get("current") or "").strip()
            if who:
                return who
        return ""

    def _auto_assignee(self, tenant, queue_id):
        queue = self._get_queue(tenant, queue_id)
        candidates = queue.get("members", []) if queue else []
        if not candidates:
            return self._oncall_user(tenant)
        rows = self.repo._q(
            "SELECT assignee,status FROM itsm_tickets WHERE tenant=? AND queue_id=?",
            (tenant, queue_id))
        counts = {name: 0 for name in candidates}
        for row in rows:
            if row.get("status") == "closed":
                continue
            who = row.get("assignee")
            if who in counts:
                counts[who] += 1
        return min(candidates, key=lambda name: (counts.get(name, 0),
                                                 candidates.index(name)))

    def event(self, tenant, user, ticket_id, kind="comment", body="",
              visibility="internal", meta=None):
        self.ensure()
        ticket = self._require_visible(tenant, user, ticket_id)
        kind = str(kind or "comment").strip().lower()
        if kind not in ("comment", "note", "reply", "attachment"):
            raise ItsmError("事件类型无效: %s" % kind, code="invalid_event_kind")
        visibility = str(visibility or "internal").strip().lower()
        if visibility not in ("internal", "public"):
            raise ItsmError("可见性无效: %s" % visibility, code="invalid_visibility")
        text = str(body or "").strip()
        if not text:
            raise ItsmError("事件内容不能为空", code="event_body_required")
        now = self._now()
        at = self._fmt_now(now, self._ticket_calendar(tenant, ticket))
        first_response = bool(visibility == "public" and not ticket.get("first_response_at"))
        if first_response:
            ticket["first_response_at"] = at
            ticket["updated"] = at
            ticket["version"] = int(ticket.get("version") or 1) + 1
            self._apply_sla(ticket, now, persist=False)
            self._save_ticket(ticket)
        else:
            ticket["updated"] = at
            self._save_ticket(ticket)
        event = self._add_event(tenant, ticket_id, at, user, kind, text,
                                visibility, meta or {})
        self._audit(user, "itsm_ticket_event", "id=%s kind=%s" % (ticket_id, kind),
                    tenant, ticket_id)
        if visibility == "public":
            for who in {ticket.get("reporter"), ticket.get("assignee")}:
                if who and who != user:
                    self._inbox(tenant, who, "ITSM 工单回复: %s" % ticket.get("title"),
                                {"ticket_id": ticket_id, "code": ticket.get("code"),
                                 "event_id": event["id"], "kind": "itsm_reply"})
        return event

    def csat(self, tenant, user, ticket_id, score, comment=""):
        self.ensure()
        ticket = self._get_ticket(tenant, ticket_id)
        if not ticket:
            raise ItsmError("工单不存在", 404, "ticket_not_found")
        if not (self._is_admin(user) or user == ticket.get("reporter")):
            raise ItsmError("仅上报人或管理员可评价", 403, "csat_forbidden")
        if ticket.get("status") != "closed":
            raise ItsmError("仅已关闭工单可评价", code="csat_not_closed")
        try:
            value = int(score)
        except (TypeError, ValueError):
            raise ItsmError("评分必须为 1-5 的整数", code="invalid_csat")
        if value < 1 or value > 5:
            raise ItsmError("评分必须为 1-5 的整数", code="invalid_csat")
        if int(ticket.get("csat_score") or 0) > 0:
            raise ItsmError("该工单已评价", code="csat_exists")
        now = self._now()
        at = self._fmt_now(now, self._ticket_calendar(tenant, ticket))
        ticket["csat_score"] = value
        ticket["csat_comment"] = str(comment or "")
        ticket["updated"] = at
        ticket["version"] = int(ticket.get("version") or 1) + 1
        self._save_ticket(ticket)
        self._add_event(tenant, ticket_id, at, user, "csat", str(comment or ""),
                        "internal", {"score": value})
        self._audit(user, "itsm_ticket_csat", "id=%s score=%d" % (ticket_id, value),
                    tenant, ticket_id)
        return self._ticket_view(ticket, tenant, now, persist=False)

    def from_alert(self, tenant, user, payload):
        self.ensure()
        p = dict(payload or {})
        alert_id = str(p.get("alert_id") or p.get("id") or "").strip()
        if not alert_id:
            raise ItsmError("缺少 alert_id", code="alert_required")
        rows = self.repo._q(
            "SELECT * FROM itsm_tickets WHERE tenant=? AND alert_id=? "
            "ORDER BY created LIMIT 1", (tenant, alert_id))
        if rows:
            ticket = self._decode_ticket(rows[0])
            view = self._ticket_view(ticket, tenant, self._now())
            return {"ok": True, "created": False, "ticket": view,
                    "ticket_id": ticket["id"], "code": ticket.get("code"),
                    "priority": ticket.get("priority")}
        level = str(p.get("level") or "一般")
        impact, urgency = _PRIORITY_LEVEL.get(
            _LEVEL_PRIORITY.get(level.strip().lower(), "P3"), ("medium", "medium"))
        system = str(p.get("system") or "-")[:160]
        form = {
            "system": system,
            "impact_scope": str(p.get("impact_scope") or system)[:400],
            "alert_level": level,
        }
        view = self.create(tenant, user, {
            "type": "incident",
            "title": str(p.get("title") or ("告警处置工单 %s" % alert_id))[:240],
            "description": str(p.get("description") or p.get("message") or ""),
            "source": "alert", "alert_id": alert_id,
            "ci_id": p.get("ci_id") or "", "queue_id": p.get("queue_id") or "",
            "assignee": p.get("assignee") or "",
            "tags": _j(p.get("tags"), ["告警"]) or ["告警"],
            "form_data": form, "impact": impact, "urgency": urgency,
            "sla_id": p.get("sla_id") or "",
        })
        self._audit(user, "itsm_ticket_from_alert",
                    "alert=%s ticket=%s" % (alert_id, view.get("id")),
                    tenant, view.get("id"))
        return {"ok": True, "created": True, "ticket": view,
                "ticket_id": view.get("id"), "code": view.get("code"),
                "priority": view.get("priority")}

    def stats(self, tenant, user, filters=None):
        self.ensure()
        f = dict(filters or {})
        now = self._now()
        perms = self._perms(user)
        rows = self.repo._q(
            "SELECT * FROM itsm_tickets WHERE tenant=? ORDER BY created", (tenant,))
        tickets = []
        for raw in rows:
            ticket = self._decode_ticket(raw)
            if not self._can_view(tenant, user, ticket, perms):
                continue
            ticket["sla"] = self._apply_sla(ticket, now, persist=False)
            if not self._match_filters(ticket, f):
                continue
            tickets.append(ticket)
        by_status, by_type, by_priority, by_queue = {}, {}, {}, {}
        trend, agents = {}, {}
        response_total, resolve_total = 0.0, 0.0
        response_count = resolve_count = 0
        met = breached = csat_total = csat_count = open_count = overdue = 0
        for ticket in tickets:
            status = ticket.get("status") or ""
            by_status[status] = by_status.get(status, 0) + 1
            by_type[ticket.get("type") or ""] = by_type.get(ticket.get("type") or "", 0) + 1
            by_priority[ticket.get("priority") or ""] = \
                by_priority.get(ticket.get("priority") or "", 0) + 1
            by_queue[ticket.get("queue_id") or ""] = \
                by_queue.get(ticket.get("queue_id") or "", 0) + 1
            if status != "closed":
                open_count += 1
            if "breached" in (ticket.get("sla_response_state"),
                              ticket.get("sla_resolve_state")):
                overdue += 1
            day = str(ticket.get("created") or "")[:10]
            item = trend.setdefault(day, {"date": day, "created": 0, "closed": 0})
            item["created"] += 1
            if status == "closed":
                item["closed"] += 1
            cal = self._policy(tenant, ticket.get("sla_id") or "",
                               ticket.get("priority") or "P3")["calendar"]
            created = self._parse_dt(ticket.get("created"), cal)
            first = self._parse_dt(ticket.get("first_response_at"), cal)
            if created and first:
                response_total += work_minutes_between(created, first, cal)
                response_count += 1
            finish = self._parse_dt(ticket.get("resolved_at"), cal) or \
                self._parse_dt(ticket.get("closed_at"), cal)
            if created and finish:
                resolve_total += work_minutes_between(created, finish, cal)
                resolve_count += 1
            resolve_state = ticket.get("sla_resolve_state")
            if resolve_state == "met":
                met += 1
            elif resolve_state == "breached":
                breached += 1
            if int(ticket.get("csat_score") or 0) > 0:
                csat_total += int(ticket["csat_score"])
                csat_count += 1
            who = ticket.get("assignee") or "未分派"
            agent = agents.setdefault(who, {"assignee": who, "total": 0,
                                            "open": 0, "closed": 0})
            agent["total"] += 1
            agent["open"] += 1 if status != "closed" else 0
            agent["closed"] += 1 if status == "closed" else 0
        total_sla = met + breached
        return {
            "total": len(tickets), "open": open_count, "overdue": overdue,
            "closed": by_status.get("closed", 0),
            "by_status": by_status, "by_type": by_type,
            "by_priority": by_priority, "by_queue": by_queue,
            "trend": [trend[key] for key in sorted(trend)],
            "agents": sorted(agents.values(), key=lambda item: -item["total"]),
            "avg_response_min": round(response_total / response_count, 1)
                                 if response_count else 0.0,
            "avg_resolve_min": round(resolve_total / resolve_count, 1)
                               if resolve_count else 0.0,
            "sla_achievement": round(met / total_sla * 100, 1) if total_sla else 0.0,
            "csat_avg": round(csat_total / csat_count, 2) if csat_count else 0.0,
            "csat_count": csat_count,
        }

    def queues(self, tenant, user=None):
        self.ensure()
        rows = self.repo._q(
            "SELECT * FROM itsm_queues WHERE tenant=? ORDER BY created", (tenant,))
        out = []
        for row in rows:
            queue = dict(row)
            queue["members"] = _members(queue.get("members"))
            queue["services"] = _members(queue.get("services"))
            queue["enabled"] = int(queue.get("enabled") or 0)
            counts = self.repo._q(
                "SELECT status FROM itsm_tickets WHERE tenant=? AND queue_id=?",
                (tenant, queue["id"]))
            queue["open_count"] = sum(1 for item in counts
                                      if item.get("status") != "closed")
            out.append(queue)
        return out

    def save_queue(self, tenant, user, payload):
        self.ensure()
        p = dict(payload or {})
        name = str(p.get("name") or "").strip()
        if not name:
            raise ItsmError("队列名称不能为空", code="queue_name_required")
        queue_id = str(p.get("id") or "").strip() or ("q-" + uuid.uuid4().hex[:10])
        old = self._get_queue(tenant, queue_id) or {}
        strategy = str(p.get("assign_strategy") or old.get("assign_strategy")
                       or "round_robin").strip()
        if strategy not in ("round_robin", "least_open", "manual"):
            raise ItsmError("分配策略无效: %s" % strategy, code="invalid_strategy")
        now = self._fmt_now()
        row = {
            "tenant": tenant, "id": queue_id, "name": name[:120],
            "description": str(p.get("description", old.get("description", "")) or ""),
            "members": _members(p.get("members", old.get("members", []))),
            "services": _members(p.get("services", old.get("services", []))),
            "assign_strategy": strategy,
            "enabled": 1 if p.get("enabled", old.get("enabled", 1)) else 0,
            "created": old.get("created") or now, "updated": now,
        }
        values = tuple(_js(row[c]) if c in ("members", "services") else row[c]
                       for c in _QUEUE_COLS)
        self.repo._upsert("itsm_queues", list(_QUEUE_COLS), values)
        self._audit(user, "itsm_queue_save", "id=%s name=%s" % (queue_id, name),
                    tenant, queue_id)
        saved = self._get_queue(tenant, queue_id) or row
        return saved

    def sla_list(self, tenant, user=None):
        self.ensure()
        rows = self.repo._q(
            "SELECT * FROM itsm_sla_policies WHERE tenant=? ORDER BY created", (tenant,))
        out = []
        for row in rows:
            item = dict(row)
            item["calendar"] = _calendar(item.get("calendar"))
            item["response_min"] = int(item.get("response_min") or 0)
            item["resolve_min"] = int(item.get("resolve_min") or 0)
            item["pause_on_pending"] = int(item.get("pause_on_pending") or 0)
            item["enabled"] = int(item.get("enabled") or 0)
            out.append(item)
        return out

    def save_sla(self, tenant, user, payload):
        self.ensure()
        p = dict(payload or {})
        name = str(p.get("name") or "").strip()
        if not name:
            raise ItsmError("SLA 名称不能为空", code="sla_name_required")
        sla_id = str(p.get("id") or "").strip() or ("sla-" + uuid.uuid4().hex[:10])
        old = self._get_sla(tenant, sla_id) or {}
        try:
            response_min = int(p.get("response_min", old.get("response_min", 30)))
            resolve_min = int(p.get("resolve_min", old.get("resolve_min", 480)))
        except (TypeError, ValueError):
            raise ItsmError("SLA 时限必须为整数分钟", code="invalid_sla_minutes")
        if response_min < 0 or resolve_min < 0:
            raise ItsmError("SLA 时限不能为负数", code="invalid_sla_minutes")
        cal = _calendar(p.get("calendar", old.get("calendar")))
        now = self._fmt_now()
        row = {
            "tenant": tenant, "id": sla_id, "name": name[:120],
            "calendar": _js(cal), "response_min": response_min,
            "resolve_min": resolve_min,
            "pause_on_pending": 1 if p.get("pause_on_pending",
                                           old.get("pause_on_pending", 1)) else 0,
            "enabled": 1 if p.get("enabled", old.get("enabled", 1)) else 0,
            "created": old.get("created") or now, "updated": now,
        }
        values = tuple(row[c] for c in _SLA_COLS)
        self.repo._upsert("itsm_sla_policies", list(_SLA_COLS), values)
        self._audit(user, "itsm_sla_save", "id=%s name=%s" % (sla_id, name),
                    tenant, sla_id)
        item = dict(row)
        item["calendar"] = cal
        return item

    def kb_suggest(self, tenant, user, payload=None):
        self.ensure()
        p = dict(payload or {})
        ticket_id = str(p.get("ticket_id") or p.get("id") or "").strip()
        if ticket_id:
            ticket = self._require_visible(tenant, user, ticket_id)
            p["service"] = p.get("service") or (ticket.get("form_data") or {}).get("system") or ""
            p["reason"] = p.get("reason") or ("%s %s" % (ticket.get("title") or "",
                                                         ticket.get("description") or ""))[:240]
        return self._kb_recommend(tenant, user, p)

    def _kb_recommend(self, tenant, user, payload):
        pilot = getattr(self.platform, "sre_pilot", None) if self.platform else None
        knowledge = getattr(pilot, "knowledge", None) if pilot else None
        if knowledge is None:
            return {"status": "missing", "source": "none", "count": 0,
                    "recommendations": [], "tenant": tenant}
        try:
            return knowledge.handle("POST", "knowledge_recommend", tenant, user,
                                    dict(payload or {}))
        except Exception as exc:
            return {"status": "error", "source": "unavailable", "count": 0,
                    "recommendations": [], "tenant": tenant,
                    "error": str(exc)[:160]}

    def _kb_for_ticket(self, tenant, user, ticket):
        payload = {
            "service": (ticket.get("form_data") or {}).get("system") or "",
            "reason": ("%s %s" % (ticket.get("title") or "",
                                  ticket.get("description") or ""))[:240],
            "limit": 5,
        }
        return self._kb_recommend(tenant, user, payload)

    def kb_draft(self, tenant, user, payload):
        self.ensure()
        p = dict(payload or {})
        title = str(p.get("title") or "").strip()
        if not title:
            raise ItsmError("知识草稿标题不能为空", code="draft_title_required")
        ticket_id = str(p.get("ticket_id") or "").strip()
        if ticket_id:
            self._require_visible(tenant, user, ticket_id)
        now = self._fmt_now()
        row = {
            "tenant": tenant, "id": str(p.get("id") or "").strip()
            or ("kb-" + uuid.uuid4().hex[:12]),
            "ticket_id": ticket_id, "title": title[:200],
            "body": str(p.get("body") or ""),
            "tags": _js(p.get("tags") if isinstance(p.get("tags"), (list, dict)) else []),
            "status": "draft", "created": now, "updated": now,
        }
        self.repo._upsert("itsm_kb_drafts", list(_DRAFT_COLS),
                          tuple(row[c] for c in _DRAFT_COLS))
        self._audit(user, "itsm_kb_draft", "id=%s ticket=%s" % (row["id"], ticket_id),
                    tenant, row["id"])
        saved = dict(row)
        saved["tags"] = _j(saved.get("tags"), [])
        return saved

    def my(self, tenant, user):
        self.ensure()
        now = self._now()
        rows = self.repo._q(
            "SELECT * FROM itsm_tickets WHERE tenant=? ORDER BY updated DESC", (tenant,))
        todo, handling, reported, pending_csat = [], [], [], []
        for raw in rows:
            ticket = self._decode_ticket(raw)
            if user == ticket.get("assignee"):
                view = self._ticket_view(ticket, tenant, now)
                handling.append(view)
                if ticket.get("status") in ("assigned", "in_progress", "pending"):
                    todo.append(view)
            if user == ticket.get("reporter"):
                view = self._ticket_view(ticket, tenant, now)
                reported.append(view)
                if ticket.get("status") == "closed" and int(ticket.get("csat_score") or 0) == 0:
                    pending_csat.append(view)
        return {
            "todo": todo[:100], "handling": handling[:100],
            "reported": reported[:100], "pending_csat": pending_csat[:100],
            "counts": {"todo": len(todo), "handling": len(handling),
                       "reported": len(reported), "pending_csat": len(pending_csat)},
        }

    # ------------------------------------------------------------------
    # 周期任务
    # ------------------------------------------------------------------
    def _auto_close_hours(self):
        value = None
        if self.repo:
            try:
                row = self.repo.get_config("itsm_auto_close_hours")
                value = row.get("value") if row else None
            except Exception:
                value = None
        if value in (None, ""):
            value = os.environ.get("OPS_ITSM_AUTO_CLOSE_HOURS")
        try:
            hours = int(float(value)) if value not in (None, "") else 72
        except (TypeError, ValueError):
            hours = 72
        return max(0, hours)

    def tick(self, tenant=None, user="system", now=None):
        self.ensure()
        now = float(now if now is not None else self._now())
        hours = self._auto_close_hours()
        if tenant:
            tenants = [tenant]
        else:
            tenants = [row["tenant"] for row in self.repo._q(
                "SELECT DISTINCT tenant FROM itsm_tickets")]
        checked = closed = breaches = 0
        for current in tenants:
            rows = self.repo._q(
                "SELECT * FROM itsm_tickets WHERE tenant=?", (current,))
            seen = {row["id"] for row in self.repo._q(
                "SELECT id FROM itsm_ticket_events WHERE tenant=? AND kind='sla_breach'",
                (current,))}
            for raw in rows:
                ticket = self._decode_ticket(raw)
                checked += 1
                cal = self._ticket_calendar(current, ticket)
                at = self._fmt_now(now, cal)
                view = self._apply_sla(ticket, now, persist=True)
                for key, block in (("response", view["response"]),
                                   ("resolve", view["resolve"])):
                    if block.get("state") != "breached":
                        continue
                    event_id = "sla:%s:%s" % (key, ticket["id"])
                    if event_id in seen:
                        continue
                    self._add_event(
                        current, ticket["id"], at, "system",
                        "sla_breach", "%s SLA 违约" % key, "internal",
                        {"key": "sla:%s" % key, "due": block.get("due") or ""},
                        event_id=event_id, ignore=True)
                    seen.add(event_id)
                    breaches += 1
                if hours <= 0 or ticket.get("status") != "resolved":
                    continue
                resolved = self._parse_dt(ticket.get("resolved_at"), cal)
                if resolved is None or now - resolved.timestamp() < hours * 3600:
                    continue
                ticket["status"] = "closed"
                ticket["closed_at"] = at
                ticket["updated"] = at
                ticket["version"] = int(ticket.get("version") or 1) + 1
                self._apply_sla(ticket, now, persist=False)
                self._save_ticket(ticket)
                self._add_event(current, ticket["id"], at, "system", "auto_close",
                                "resolved 超时自动关闭", "internal",
                                {"hours": hours},
                                event_id="auto-close:%s" % ticket["id"], ignore=True)
                self._audit("system", "itsm_auto_close",
                            "id=%s hours=%d" % (ticket["id"], hours),
                            current, ticket["id"])
                if ticket.get("assignee"):
                    self._inbox(current, ticket["assignee"],
                                "ITSM 工单自动关闭: %s" % ticket.get("title"),
                                {"ticket_id": ticket["id"],
                                 "code": ticket.get("code"),
                                 "kind": "itsm_closed"})
                closed += 1
        self._audit(user or "system", "itsm_tick",
                    "checked=%d closed=%d breaches=%d" % (checked, closed, breaches),
                    tenant or "all")
        return {"ok": True, "checked": checked, "closed": closed,
                "breaches": breaches, "auto_close_hours": hours}

    # ------------------------------------------------------------------
    # ext.py 分派辅助
    # ------------------------------------------------------------------
    def handle(self, method, action, tenant, user, payload=None):
        p = dict(payload or {})
        action = str(action or "").strip().strip("/")
        if method == "GET":
            if action == "meta":
                return self.meta(tenant, user)
            if action == "tickets":
                return self.list(tenant, user, p)
            if action == "ticket":
                ticket_id = p.get("id") or p.get("ticket_id")
                if not ticket_id:
                    raise ItsmError("缺少工单 id", code="ticket_id_required")
                return self.detail(tenant, user, ticket_id)
            if action == "stats":
                return self.stats(tenant, user, p)
            if action == "queue":
                return {"queues": self.queues(tenant, user)}
            if action == "sla":
                return {"slas": self.sla_list(tenant, user)}
            if action in ("kb/suggest", "kb_suggest", "kb"):
                return self.kb_suggest(tenant, user, p)
            if action == "my":
                return self.my(tenant, user)
        else:
            if action == "ticket":
                return self.create(tenant, user, p)
            if action == "ticket/transition":
                return self.transition(tenant, user, p.get("id") or p.get("ticket_id"),
                                       p.get("to"), p.get("body") or "")
            if action == "ticket/assign":
                return self.assign(tenant, user, p.get("id") or p.get("ticket_id"),
                                   p.get("assignee"), p.get("mode") or "user",
                                   p.get("queue_id"))
            if action == "ticket/event":
                return self.event(tenant, user, p.get("id") or p.get("ticket_id"),
                                  p.get("kind") or "comment", p.get("body") or "",
                                  p.get("visibility") or "internal", p.get("meta"))
            if action == "ticket/csat":
                return self.csat(tenant, user, p.get("id") or p.get("ticket_id"),
                                 p.get("score"), p.get("comment") or "")
            if action == "ticket/from_alert":
                return self.from_alert(tenant, user, p)
            if action == "queue":
                return self.save_queue(tenant, user, p)
            if action == "sla":
                return self.save_sla(tenant, user, p)
            if action in ("kb/draft", "kb_draft"):
                return self.kb_draft(tenant, user, p)
            if action == "tick":
                return self.tick(tenant, user)
        raise ItsmError("未知 ITSM 动作: %s %s" % (method, action),
                        404, "unknown_action")
