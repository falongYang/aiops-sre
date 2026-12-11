# -*- coding: utf-8 -*-
"""R4.3 SRE 可靠性扩展：严重度矩阵、多级升级、只读聚合与复盘引用。

对外仅三个统一入口：``api_get(tenant, path, query)``、
``api_post(tenant, user, path, body)``、``tick(tenant)``。
所有新增数据落在三张 ``sre_*`` 表；目录/SLO/事故/复盘复用既有服务，
通过构造注入或惰性获取，避免与 sre_pilot / ext_sre 形成循环依赖。
"""
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import quote

from service.sre_catalog import CatalogError

IMPACTS = ("low", "medium", "high", "critical")
URGENCIES = IMPACTS
SEVERITIES = ("SEV1", "SEV2", "SEV3", "SEV4")

DEFAULT_MATRIX = {
    ("low", "low"): "SEV4", ("low", "medium"): "SEV4",
    ("low", "high"): "SEV3", ("low", "critical"): "SEV3",
    ("medium", "low"): "SEV4", ("medium", "medium"): "SEV3",
    ("medium", "high"): "SEV3", ("medium", "critical"): "SEV2",
    ("high", "low"): "SEV3", ("high", "medium"): "SEV3",
    ("high", "high"): "SEV2", ("high", "critical"): "SEV1",
    ("critical", "low"): "SEV3", ("critical", "medium"): "SEV2",
    ("critical", "high"): "SEV1", ("critical", "critical"): "SEV1",
}

DEFAULT_SEVERITIES = {
    "SEV1": {"response_min": 5, "announce_min": 15,
             "notify_roles": ["租户管理员", "运维值班员"]},
    "SEV2": {"response_min": 15, "announce_min": 30,
             "notify_roles": ["租户管理员", "运维值班员"]},
    "SEV3": {"response_min": 60, "announce_min": 120,
             "notify_roles": ["运维值班员"]},
    "SEV4": {"response_min": 240, "announce_min": 540,
             "notify_roles": ["运维值班员"]},
}

TERMINAL_INCIDENT_STATES = ("resolved", "closed", "已恢复", "已关闭")
P1_SEVERITIES = ("SEV1", "P1", "page")

API_PREFIX = "/api/ext/sre/"
GET_ROUTES = {
    "severity/matrix": "severity_matrix",
    "escalation/policies": "escalation_policies",
    "catalog/overview": "catalog_overview",
    "slo/cards": "slo_cards",
    "postmortem/templates": "postmortem_templates",
    "workbench/cards": "workbench_cards",
}
POST_ROUTES = {
    "severity/policy": "severity_policy",
    "severity/classify": "severity_classify",
    "escalation/policy": "escalation_policy",
    "escalation/preview": "escalation_preview",
    "escalation/start": "escalation_start",
    "escalation/ack": "escalation_ack",
    "postmortem/from_ticket": "postmortem_from_ticket",
}

_SEV_COLS = ("tenant", "impact", "urgency", "severity", "response_min",
             "announce_min", "notify_roles", "enabled", "updated")
_ESC_COLS = ("tenant", "id", "service_code", "name", "steps",
             "ack_timeout_min", "repeat_min", "enabled", "updated")
_STATE_COLS = ("tenant", "incident_ref", "policy_id", "current_step",
               "next_due", "status", "attempts", "acked_at", "updated")
_IDENT = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def _parse_ts(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except (TypeError, ValueError):
        pass
    try:
        parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
        return parsed.replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _json_load(value, default):
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    return default


def _identifier(value, field="标识"):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise ValueError("%s必须为 1–64 个字母、数字或 ._:-" % field)
    return value


def _text(value, field, limit=240, required=True):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError("%s必须为文本" % field)
    value = value.strip()
    if required and not value:
        raise ValueError("请填写%s" % field)
    if len(value) > limit:
        raise ValueError("%s最多 %d 字" % (field, limit))
    return value


def _int(value, field, low=0, high=None):
    if type(value) is not int:
        raise ValueError("%s必须为整数" % field)
    if value < low or (high is not None and value > high):
        raise ValueError("%s超出允许范围" % field)
    return value


def _roles(value):
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [item.strip() for item in value.split(",") if item.strip()]
    if not isinstance(value, list) or len(value) > 32:
        raise ValueError("通知角色必须为最多 32 个文本")
    out = []
    for item in value:
        out.append(_text(item, "通知角色", 80))
    return list(dict.fromkeys(out))


def _q(query, key, default=""):
    value = (query or {}).get(key)
    if isinstance(value, (list, tuple)):
        value = value[0] if value else default
    return default if value in (None, "") else value


def _actor(user):
    if isinstance(user, dict):
        return user.get("user") or user.get("username") or user.get("id") or "system"
    return user or "system"


def _admin(user):
    if not isinstance(user, dict):
        return str(user) in ("admin", "超级管理员") or "管理员" in str(user)
    roles = user.get("roles") or []
    if isinstance(roles, str):
        roles = [roles]
    perms = user.get("perms") or []
    if isinstance(perms, str):
        perms = [perms]
    return ("*" in perms or "ext:admin" in perms or
            any(role in ("超级管理员", "租户管理员") for role in roles) or
            user.get("is_admin") is True)


def _announce_mode(severity, announce_min):
    return "next_day_09:00" if severity == "SEV4" and announce_min == 540 else "relative"


class SREExtService:
    def __init__(self, platform=None, pilot=None, repo=None, notifier=None,
                 review_ops=None, ticket_lookup=None, role_lookup=None,
                 clock=None, auto_start=False):
        self.platform = platform
        self.pilot = pilot
        self.repo = repo
        self.notifier = notifier
        self.review_ops = review_ops
        self.ticket_lookup = ticket_lookup
        self.role_lookup = role_lookup
        self.clock = clock or time.time
        self.auto_start = auto_start
        self.lock = threading.RLock()
        self._ensured_repo = None
        self._delivered = set()

    # ---------------------------------------------------------------- 基础设施
    def _get_platform(self):
        return self.platform

    def _get_pilot(self):
        if self.pilot is not None:
            return self.pilot
        platform = self._get_platform()
        return getattr(platform, "sre_pilot", None) if platform is not None else None

    def _get_repo(self):
        repo = self.repo
        if repo is not None:
            return repo
        platform = self._get_platform()
        if platform is not None and getattr(platform, "repo", None) is not None:
            return platform.repo
        pilot = self._get_pilot()
        if pilot is not None and getattr(pilot, "platform", None) is not None:
            return getattr(pilot.platform, "repo", None)
        return None

    def _get_notifier(self):
        if self.notifier is not None:
            return self.notifier
        platform = self._get_platform()
        return getattr(platform, "notify", None) if platform is not None else None

    def _get_review_ops(self):
        if self.review_ops is not None:
            return self.review_ops
        pilot = self._get_pilot()
        if pilot is not None and getattr(pilot, "review_ops", None) is not None:
            return pilot.review_ops
        if pilot is None:
            return None
        from service.sre_review_ops import ReviewOps
        self.review_ops = ReviewOps(pilot)
        return self.review_ops

    def _get_catalog(self):
        pilot = self._get_pilot()
        return getattr(pilot, "catalog", None) if pilot is not None else None

    @staticmethod
    def _exec(repo, sql, params=()):
        if hasattr(repo, "_exec"):
            return repo._exec(sql, params)
        with repo.transaction() as transaction:
            cursor = transaction.cursor()
            cursor.execute(sql, params)
            try:
                cursor.close()
            except Exception:
                pass
        return None

    def _q(self, sql, params=()):
        repo = self._get_repo()
        if repo is None:
            return []
        try:
            return repo._q(sql, params)
        except Exception:
            return []

    def ensure(self):
        repo = self._get_repo()
        if repo is None:
            raise RuntimeError("SRE 可靠性扩展需要持久层")
        with self.lock:
            if self._ensured_repo is repo:
                return self
            sqlite = bool(getattr(repo, "_is_sqlite", True))
            if sqlite:
                ddl = [
                    """CREATE TABLE IF NOT EXISTS sre_severity_policy (
                        tenant TEXT NOT NULL, impact TEXT NOT NULL, urgency TEXT NOT NULL,
                        severity TEXT NOT NULL, response_min INTEGER NOT NULL DEFAULT 30,
                        announce_min INTEGER NOT NULL DEFAULT 15, notify_roles TEXT,
                        enabled INTEGER NOT NULL DEFAULT 1, updated TEXT NOT NULL,
                        PRIMARY KEY (tenant, impact, urgency))""",
                    """CREATE TABLE IF NOT EXISTS sre_escalation_policy (
                        tenant TEXT NOT NULL, id TEXT NOT NULL,
                        service_code TEXT NOT NULL DEFAULT '', name TEXT NOT NULL,
                        steps TEXT, ack_timeout_min INTEGER NOT NULL DEFAULT 15,
                        repeat_min INTEGER NOT NULL DEFAULT 30,
                        enabled INTEGER NOT NULL DEFAULT 1, updated TEXT NOT NULL,
                        PRIMARY KEY (tenant, id))""",
                    """CREATE TABLE IF NOT EXISTS sre_escalation_state (
                        tenant TEXT NOT NULL, incident_ref TEXT NOT NULL,
                        policy_id TEXT NOT NULL, current_step INTEGER NOT NULL DEFAULT 0,
                        next_due TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0, acked_at TEXT NOT NULL DEFAULT '',
                        updated TEXT NOT NULL, PRIMARY KEY (tenant, incident_ref))""",
                ]
            else:
                ddl = [
                    """CREATE TABLE IF NOT EXISTS sre_severity_policy (
                        tenant VARCHAR(64) NOT NULL, impact VARCHAR(16) NOT NULL,
                        urgency VARCHAR(16) NOT NULL, severity VARCHAR(8) NOT NULL,
                        response_min INT NOT NULL DEFAULT 30,
                        announce_min INT NOT NULL DEFAULT 15, notify_roles TEXT,
                        enabled INT NOT NULL DEFAULT 1, updated VARCHAR(32) NOT NULL,
                        PRIMARY KEY (tenant, impact, urgency))
                        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
                    """CREATE TABLE IF NOT EXISTS sre_escalation_policy (
                        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
                        service_code VARCHAR(80) NOT NULL DEFAULT '',
                        name VARCHAR(120) NOT NULL, steps TEXT,
                        ack_timeout_min INT NOT NULL DEFAULT 15,
                        repeat_min INT NOT NULL DEFAULT 30,
                        enabled INT NOT NULL DEFAULT 1, updated VARCHAR(32) NOT NULL,
                        PRIMARY KEY (tenant, id))
                        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
                    """CREATE TABLE IF NOT EXISTS sre_escalation_state (
                        tenant VARCHAR(64) NOT NULL, incident_ref VARCHAR(96) NOT NULL,
                        policy_id VARCHAR(64) NOT NULL,
                        current_step INT NOT NULL DEFAULT 0,
                        next_due VARCHAR(32) NOT NULL DEFAULT '',
                        status VARCHAR(16) NOT NULL DEFAULT 'pending',
                        attempts INT NOT NULL DEFAULT 0,
                        acked_at VARCHAR(32) NOT NULL DEFAULT '',
                        updated VARCHAR(32) NOT NULL,
                        PRIMARY KEY (tenant, incident_ref),
                        KEY idx_sre_esc_state_due (tenant, status, next_due))
                        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
                ]
            for statement in ddl:
                self._exec(repo, statement)
            self._ensured_repo = repo
        return self

    def _upsert(self, table, cols, values):
        repo = self._get_repo()
        if repo is None:
            raise RuntimeError("SRE 可靠性扩展需要持久层")
        if hasattr(repo, "_upsert"):
            return repo._upsert(table, cols, values)
        placeholders = ",".join("?" for _ in cols)
        columns = ",".join("`%s`" % col for col in cols)
        self._exec(repo, "REPLACE INTO %s(%s) VALUES(%s)" % (
            table, columns, placeholders), values)

    def _audit(self, user, action, detail, tenant):
        platform = self._get_platform()
        iam = getattr(platform, "iam", None) if platform is not None else None
        if iam is None:
            return
        try:
            iam.audit(_actor(user), action, detail, tenant=tenant, module="sre")
        except Exception:
            pass

    @staticmethod
    def _route(path):
        route = str(path or "").split("?", 1)[0].strip("/")
        if route.startswith("api/ext/sre/"):
            route = route[len("api/ext/sre/"):]
        return route

    # ---------------------------------------------------------------- 严重度矩阵
    def _sev_rows(self, tenant):
        return self._q(
            "SELECT * FROM sre_severity_policy WHERE tenant=? ORDER BY impact,urgency",
            (tenant,))

    def _effective_severity(self, tenant):
        cells = {}
        for impact in IMPACTS:
            for urgency in URGENCIES:
                severity = DEFAULT_MATRIX[(impact, urgency)]
                definition = DEFAULT_SEVERITIES[severity]
                cells[(impact, urgency)] = {
                    "impact": impact, "urgency": urgency, "severity": severity,
                    "response_min": definition["response_min"],
                    "announce_min": definition["announce_min"],
                    "notify_roles": list(definition["notify_roles"]),
                    "enabled": True, "updated": "", "source": "default",
                }
        for row in self._sev_rows(tenant):
            key = (row.get("impact"), row.get("urgency"))
            if key not in cells:
                continue
            cell = cells[key]
            cell.update({
                "severity": row.get("severity") or cell["severity"],
                "response_min": int(row.get("response_min") if row.get("response_min") is not None else cell["response_min"]),
                "announce_min": int(row.get("announce_min") if row.get("announce_min") is not None else cell["announce_min"]),
                "notify_roles": _roles(_json_load(row.get("notify_roles"), [])),
                "enabled": bool(row.get("enabled", 1)),
                "updated": row.get("updated") or "",
                "source": "tenant",
            })
        definitions = {}
        for severity in SEVERITIES:
            group = [cell for cell in cells.values() if cell["severity"] == severity]
            definition = dict(DEFAULT_SEVERITIES[severity])
            if group:
                times = {(cell["response_min"], cell["announce_min"]) for cell in group}
                if len(times) == 1:
                    response_min, announce_min = next(iter(times))
                    definition.update(response_min=response_min,
                                      announce_min=announce_min)
                roles = _roles(group[0]["notify_roles"])
                if roles:
                    definition["notify_roles"] = roles
            definitions[severity] = definition
        return cells, definitions

    def _severity_payload(self, tenant):
        cells, definitions = self._effective_severity(tenant)
        updated = max([cell["updated"] for cell in cells.values() if cell["updated"]] or [""])
        matrix = []
        grid = {}
        for impact in IMPACTS:
            grid[impact] = {}
            for urgency in URGENCIES:
                cell = dict(cells[(impact, urgency)])
                cell["announce_mode"] = _announce_mode(cell["severity"], cell["announce_min"])
                matrix.append(cell)
                grid[impact][urgency] = cell["severity"]
        severities = []
        for severity in SEVERITIES:
            definition = definitions[severity]
            severities.append({
                "severity": severity,
                "response_min": definition["response_min"],
                "announce_min": definition["announce_min"],
                "announce_mode": _announce_mode(severity, definition["announce_min"]),
                "notify_roles": list(definition["notify_roles"]),
            })
        return {
            "impacts": list(IMPACTS), "urgencies": list(URGENCIES),
            "severities": severities, "matrix": matrix, "grid": grid,
            "count": len(matrix), "updated": updated,
            "source": "tenant_overrides" if any(
                cell["source"] == "tenant" for cell in cells.values()) else "default",
        }

    def severity_matrix(self, tenant, query=None):
        return self._severity_payload(tenant)

    def classify(self, tenant, impact, urgency):
        if not isinstance(impact, str) or impact.lower() not in IMPACTS:
            raise ValueError("impact 仅支持 low/medium/high/critical")
        if not isinstance(urgency, str) or urgency.lower() not in URGENCIES:
            raise ValueError("urgency 仅支持 low/medium/high/critical")
        impact, urgency = impact.lower(), urgency.lower()
        cells, definitions = self._effective_severity(tenant)
        cell = dict(cells[(impact, urgency)])
        definition = definitions[cell["severity"]]
        return {
            "impact": impact, "urgency": urgency,
            "severity": cell["severity"],
            "response_min": cell["response_min"],
            "announce_min": cell["announce_min"],
            "announce_mode": _announce_mode(cell["severity"], cell["announce_min"]),
            "notify_roles": list(cell["notify_roles"]),
            "enabled": bool(cell["enabled"]),
            "policy": "tenant" if cell["source"] == "tenant" else "default",
            "definition": {
                "severity": cell["severity"],
                "response_min": definition["response_min"],
                "announce_min": definition["announce_min"],
                "notify_roles": list(definition["notify_roles"]),
            },
            "cell": cell,
        }

    def _known_roles(self):
        lookup = self.role_lookup
        if callable(lookup):
            try:
                roles = lookup()
                if roles:
                    return set(roles)
            except Exception:
                pass
        platform = self._get_platform()
        iam = getattr(platform, "iam", None) if platform is not None else None
        roles = getattr(iam, "roles", None) if iam is not None else None
        if isinstance(roles, dict) and roles:
            return set(roles)
        rows = self._q("SELECT name FROM roles", ())
        if rows:
            return {row.get("name") for row in rows if row.get("name")}
        try:
            from service.iam import ROLE_PERMS
            return set(ROLE_PERMS)
        except Exception:
            return set()

    def _validate_roles(self, values):
        roles = _roles(values)
        known = self._known_roles()
        if known:
            unknown = [role for role in roles if role not in known]
            if unknown:
                raise ValueError("通知角色不存在: %s" % ",".join(unknown))
        return roles

    @staticmethod
    def _validate_monotonic(definitions):
        ordered = [definitions[severity] for severity in SEVERITIES]
        for definition in ordered:
            if definition["response_min"] > definition["announce_min"]:
                raise ValueError("确认时限不能晚于通告时限")
        for stricter, looser in zip(ordered, ordered[1:]):
            if stricter["response_min"] > looser["response_min"]:
                raise ValueError("时限必须随严重度递减而单调放宽")
            if stricter["announce_min"] > looser["announce_min"]:
                raise ValueError("时限必须随严重度递减而单调放宽")

    @staticmethod
    def _matrix_items(value):
        if value in (None, ""):
            return []
        items = []
        if isinstance(value, list):
            items = list(value)
        elif isinstance(value, dict):
            for impact, row in value.items():
                if isinstance(row, dict) and set(row) & set(URGENCIES):
                    for urgency, cell in row.items():
                        if isinstance(cell, dict):
                            items.append(dict(cell, impact=impact, urgency=urgency))
                        else:
                            items.append({"impact": impact, "urgency": urgency,
                                          "severity": cell})
                else:
                    for urgency, cell in row.items() if isinstance(row, dict) else []:
                        if isinstance(cell, dict):
                            items.append(dict(cell, impact=impact, urgency=urgency))
                        else:
                            items.append({"impact": impact, "urgency": urgency,
                                          "severity": cell})
        else:
            raise ValueError("matrix 必须为数组或对象")
        return items

    @staticmethod
    def _severity_items(value):
        if value in (None, ""):
            return []
        if isinstance(value, list):
            return list(value)
        if isinstance(value, dict):
            out = []
            for severity, item in value.items():
                if isinstance(item, dict):
                    out.append(dict(item, severity=severity))
                else:
                    out.append({"severity": severity, "response_min": item})
            return out
        raise ValueError("severities 必须为数组或对象")

    def save_severity_policy(self, tenant, payload, user="system"):
        self.ensure()
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        with self.lock:
            cells, definitions = self._effective_severity(tenant)
            for item in self._matrix_items(payload.get("matrix") or payload.get("cells")):
                if not isinstance(item, dict):
                    raise ValueError("matrix 项必须为对象")
                impact = str(item.get("impact") or "").lower()
                urgency = str(item.get("urgency") or "").lower()
                if impact not in IMPACTS or urgency not in URGENCIES:
                    raise ValueError("impact/urgency 仅支持 low/medium/high/critical")
                cell = cells[(impact, urgency)]
                if "severity" in item:
                    severity = str(item.get("severity") or "").upper()
                    if severity not in SEVERITIES:
                        raise ValueError("severity 仅支持 SEV1–SEV4")
                    cell["severity"] = severity
                if "response_min" in item:
                    cell["response_min"] = _int(item["response_min"], "确认时限", 0, 525600)
                if "announce_min" in item:
                    cell["announce_min"] = _int(item["announce_min"], "通告时限", 0, 525600)
                if "notify_roles" in item:
                    cell["notify_roles"] = self._validate_roles(item["notify_roles"])
                if "enabled" in item:
                    cell["enabled"] = bool(item["enabled"])
            for item in self._severity_items(payload.get("severities")):
                if not isinstance(item, dict):
                    raise ValueError("severities 项必须为对象")
                severity = str(item.get("severity") or "").upper()
                if severity not in SEVERITIES:
                    raise ValueError("severity 仅支持 SEV1–SEV4")
                definition = definitions[severity]
                if "response_min" in item:
                    definition["response_min"] = _int(item["response_min"], "确认时限", 0, 525600)
                if "announce_min" in item:
                    definition["announce_min"] = _int(item["announce_min"], "通告时限", 0, 525600)
                if "notify_roles" in item:
                    definition["notify_roles"] = self._validate_roles(item["notify_roles"])
                for cell in cells.values():
                    if cell["severity"] == severity:
                        cell["response_min"] = definition["response_min"]
                        cell["announce_min"] = definition["announce_min"]
                        cell["notify_roles"] = list(definition["notify_roles"])
                        if "enabled" in item:
                            cell["enabled"] = bool(item["enabled"])
            for cell in cells.values():
                if cell["response_min"] > cell["announce_min"]:
                    raise ValueError("确认时限不能晚于通告时限")
            derived = {}
            for severity in SEVERITIES:
                group = [cell for cell in cells.values() if cell["severity"] == severity]
                definition = dict(definitions[severity])
                if group:
                    times = {(cell["response_min"], cell["announce_min"]) for cell in group}
                    if len(times) > 1:
                        raise ValueError("同一严重度的确认/通告时限必须一致")
                    if times:
                        definition["response_min"], definition["announce_min"] = next(iter(times))
                    roles = _roles(group[0]["notify_roles"])
                    if roles:
                        definition["notify_roles"] = roles
                self._validate_roles(definition["notify_roles"])
                derived[severity] = definition
            self._validate_monotonic(derived)
            now = self.clock()
            stamp = _iso(now)
            repo = self._get_repo()
            with repo.transaction():
                for cell in cells.values():
                    self._upsert("sre_severity_policy", _SEV_COLS, (
                        tenant, cell["impact"], cell["urgency"], cell["severity"],
                        cell["response_min"], cell["announce_min"],
                        json.dumps(cell["notify_roles"], ensure_ascii=False),
                        1 if cell["enabled"] else 0, stamp))
        self._audit(user, "sre_severity_policy", "matrix=16", tenant)
        return self._severity_payload(tenant)

    def severity_policy(self, tenant, payload, user):
        return self.save_severity_policy(tenant, payload, user)

    def severity_classify(self, tenant, payload, user):
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        return self.classify(tenant, payload.get("impact"), payload.get("urgency"))

    # ---------------------------------------------------------------- 升级策略
    @staticmethod
    def _policy_view(row):
        steps = _json_load(row.get("steps"), [])
        if not isinstance(steps, list):
            steps = []
        return {
            "id": row.get("id"), "service_code": row.get("service_code") or "",
            "name": row.get("name") or "",
            "steps": steps,
            "ack_timeout_min": int(row.get("ack_timeout_min") or 0),
            "repeat_min": int(row.get("repeat_min") or 0),
            "enabled": bool(row.get("enabled", 1)),
            "updated": row.get("updated") or "",
        }

    def _policy_rows(self, tenant, service=None):
        sql = "SELECT * FROM sre_escalation_policy WHERE tenant=?"
        params = [tenant]
        if service not in (None, ""):
            sql += " AND service_code=?"
            params.append(service)
        return [self._policy_view(row) for row in self._q(sql + " ORDER BY updated,id", tuple(params))]

    def _policy(self, tenant, policy_id):
        rows = self._q(
            "SELECT * FROM sre_escalation_policy WHERE tenant=? AND id=?",
            (tenant, policy_id))
        return self._policy_view(rows[0]) if rows else None

    def _validate_steps(self, value):
        if not isinstance(value, list) or not 1 <= len(value) <= 10:
            raise ValueError("steps 必须为 1–10 个升级步骤")
        steps = []
        previous = None
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                raise ValueError("升级步骤必须为对象")
            after_min = _int(item.get("after_min"), "after_min", 0, 525600)
            if previous is not None and after_min <= previous:
                raise ValueError("steps.after_min 必须严格递增")
            previous = after_min
            role = _text(item.get("role"), "升级角色", 80)
            channel = _text(item.get("channel"), "升级渠道", 64)
            self._validate_roles([role])
            steps.append({"after_min": after_min, "role": role,
                          "channel": channel, "step": index})
        return steps

    def _policy_payload_from_body(self, payload):
        return {
            "id": payload.get("id") or payload.get("policy_id"),
            "service_code": payload.get("service_code") or payload.get("service") or "",
            "name": payload.get("name"),
            "steps": payload.get("steps"),
            "ack_timeout_min": payload.get("ack_timeout_min", 15),
            "repeat_min": payload.get("repeat_min", 30),
            "enabled": payload.get("enabled", True),
        }

    def save_policy(self, tenant, payload, user="system"):
        self.ensure()
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        with self.lock:
            draft = self._policy_payload_from_body(payload)
            policy_id = draft["id"]
            if policy_id in (None, ""):
                seed = "|".join((tenant, str(draft["service_code"]), str(draft["name"]),
                                 str(time.time_ns())))
                policy_id = "esc-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]
            policy_id = _identifier(policy_id, "策略 ID")
            name = _text(draft["name"], "策略名称", 120)
            service_code = _text(draft["service_code"], "服务编码", 80, required=False)
            steps = self._validate_steps(draft["steps"])
            ack_timeout = _int(draft["ack_timeout_min"], "确认时限", 0, 1440)
            repeat_min = _int(draft["repeat_min"], "重复提醒间隔", 0, 1440)
            row = {
                "tenant": tenant, "id": policy_id, "service_code": service_code,
                "name": name, "steps": json.dumps(steps, ensure_ascii=False),
                "ack_timeout_min": ack_timeout, "repeat_min": repeat_min,
                "enabled": 1 if draft["enabled"] else 0, "updated": _iso(self.clock()),
            }
            self._upsert("sre_escalation_policy", _ESC_COLS,
                         tuple(row[col] for col in _ESC_COLS))
        self._audit(user, "sre_escalation_policy", "id=" + policy_id, tenant)
        return self._policy(tenant, policy_id)

    def escalation_policy(self, tenant, payload, user):
        return self.save_policy(tenant, payload, user)

    def escalation_policies(self, tenant, query=None):
        policies = self._policy_rows(tenant, _q(query, "service") or None)
        return {"policies": policies, "count": len(policies)}

    def preview(self, tenant, payload):
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        if isinstance(payload.get("policy"), dict):
            draft = self._policy_payload_from_body(payload["policy"])
            steps = self._validate_steps(draft["steps"])
            policy = {
                "id": draft["id"] or "", "name": _text(draft["name"], "策略名称", 120),
                "service_code": draft["service_code"],
                "steps": steps,
                "ack_timeout_min": _int(draft["ack_timeout_min"], "确认时限", 0, 1440),
                "repeat_min": _int(draft["repeat_min"], "重复提醒间隔", 0, 1440),
                "enabled": True,
            }
        else:
            policy_id = payload.get("policy_id") or payload.get("id")
            if policy_id:
                policy = self._policy(tenant, _identifier(policy_id, "策略 ID"))
            else:
                service = payload.get("service")
                rows = [item for item in self._policy_rows(tenant, service) if item["enabled"]]
                policy = rows[0] if rows else None
            if policy is None:
                raise CatalogError("policy_not_found", "升级策略不存在", 404)
            steps = policy["steps"]
        start = payload.get("start", payload.get("at", self.clock()))
        start_ts = _parse_ts(start)
        if start_ts is None:
            raise ValueError("start 必须为时间戳或 ISO 时间")
        timeline = []
        for index, step in enumerate(steps):
            due = start_ts + step["after_min"] * 60
            timeline.append({
                "step": index + 1, "after_min": step["after_min"],
                "due": _iso(due), "due_ts": due,
                "role": step["role"], "channel": step["channel"],
                "ack_deadline": _iso(due + policy["ack_timeout_min"] * 60),
                "ack_deadline_ts": due + policy["ack_timeout_min"] * 60,
            })
        return {
            "policy_id": policy.get("id"), "policy": policy["name"],
            "start": _iso(start_ts), "start_ts": start_ts,
            "steps": timeline, "ack_timeout_min": policy["ack_timeout_min"],
            "repeat_min": policy["repeat_min"], "repeat_until": "ack",
            "mode": "preview", "persisted": False,
        }

    def escalation_preview(self, tenant, payload, user):
        return self.preview(tenant, payload)

    def _state_row(self, tenant, incident_ref):
        rows = self._q(
            "SELECT * FROM sre_escalation_state WHERE tenant=? AND incident_ref=?",
            (tenant, incident_ref))
        return rows[0] if rows else None

    @staticmethod
    def _state_view(row):
        due_ts = _parse_ts(row.get("next_due"))
        return {
            "incident_ref": row.get("incident_ref"),
            "policy_id": row.get("policy_id"),
            "current_step": int(row.get("current_step") or 0),
            "next_due": row.get("next_due") or "",
            "next_due_ts": due_ts,
            "status": row.get("status") or "pending",
            "attempts": int(row.get("attempts") or 0),
            "acked_at": row.get("acked_at") or "",
            "updated": row.get("updated") or "",
        }

    def get_escalation_state(self, tenant, incident_ref):
        row = self._state_row(tenant, incident_ref)
        return self._state_view(row) if row else None

    def start_escalation(self, tenant, incident_ref, policy_id=None,
                         service_code=None, user="system"):
        self.ensure()
        incident_ref = _text(incident_ref, "事故引用", 96)
        with self.lock:
            policy = None
            if policy_id not in (None, ""):
                policy = self._policy(tenant, _identifier(policy_id, "策略 ID"))
            elif service_code not in (None, ""):
                rows = [item for item in self._policy_rows(tenant, service_code)
                        if item["enabled"]]
                policy = rows[0] if rows else None
                if policy is None:
                    rows = [item for item in self._policy_rows(tenant)
                            if item["enabled"] and item["service_code"] == ""]
                    policy = rows[0] if rows else None
            else:
                rows = [item for item in self._policy_rows(tenant) if item["enabled"]]
                policy = rows[0] if rows else None
            if policy is None or not policy["enabled"]:
                raise CatalogError("policy_not_found", "升级策略不存在或已停用", 404)
            if not policy["steps"]:
                raise CatalogError("policy_empty", "升级策略没有步骤", 409)
            current = self._state_row(tenant, incident_ref)
            if current is not None:
                if current.get("status") == "pending" and current.get("policy_id") != policy["id"]:
                    raise CatalogError("escalation_active", "该事故已有进行中的升级", 409)
                return dict(self._state_view(current), replayed=True,
                            policy=self._policy_view(policy))
            now = self.clock()
            due = now + policy["steps"][0]["after_min"] * 60
            row = {
                "tenant": tenant, "incident_ref": incident_ref,
                "policy_id": policy["id"], "current_step": 0,
                "next_due": _iso(due), "status": "pending", "attempts": 0,
                "acked_at": "", "updated": _iso(now),
            }
            self._upsert("sre_escalation_state", _STATE_COLS,
                         tuple(row[col] for col in _STATE_COLS))
        self._audit(user, "sre_escalation_start", "incident=" + incident_ref, tenant)
        stored = self._state_row(tenant, incident_ref)
        return dict(self._state_view(stored), replayed=False,
                    policy=self._policy_view(policy))

    def _oncall_names(self, tenant, policy, incident_ref):
        names = set()
        pilot = self._get_pilot()
        service = None
        if pilot is not None:
            service_code = policy.get("service_code") if policy else ""
            if not service_code:
                incident = pilot.get(tenant, "incident", incident_ref)
                service_code = (incident or {}).get("service") or (incident or {}).get("code")
            if service_code:
                try:
                    service = pilot.get(tenant, "service", service_code)
                    if service is not None:
                        routing = pilot.oncall(service, self.clock())
                        for key in ("primary", "backup"):
                            if routing.get(key):
                                names.add(routing[key])
                except Exception:
                    pass
        platform = self._get_platform()
        if not names and platform is not None and hasattr(platform, "sre_oncall_current"):
            try:
                current = platform.sre_oncall_current(tenant)
                for key in ("primary", "backup"):
                    entry = current.get(key) or {}
                    if entry.get("current"):
                        names.add(entry["current"])
            except Exception:
                pass
        return names

    def _authorized(self, tenant, policy, incident_ref, user):
        if _admin(user):
            return True, "admin"
        names = self._oncall_names(tenant, policy, incident_ref)
        actor = _actor(user)
        if names:
            return (actor in names), ("oncall" if actor in names else "forbidden")
        step_roles = set()
        steps = (policy or {}).get("steps") or []
        if steps:
            step_roles.add(steps[0].get("role"))
        roles = user.get("roles") if isinstance(user, dict) else []
        if isinstance(roles, str):
            roles = [roles]
        if step_roles & set(roles):
            return True, "role"
        return True, "unverified"

    def ack(self, tenant, incident_ref, user, payload=None):
        self.ensure()
        incident_ref = _text(incident_ref, "事故引用", 96)
        with self.lock:
            row = self._state_row(tenant, incident_ref)
            if row is None:
                raise CatalogError("not_found", "升级状态不存在", 404)
            if row.get("status") == "acked":
                return dict(self._state_view(row), replayed=True, stopped=True)
            policy = self._policy(tenant, row.get("policy_id"))
            allowed, reason = self._authorized(tenant, policy, incident_ref, user)
            if not allowed:
                raise CatalogError("forbidden", "仅当值人员或管理员可确认", 403)
            now = self.clock()
            updated = dict(row)
            updated.update(status="acked", next_due="", acked_at=_iso(now),
                           updated=_iso(now))
            self._upsert("sre_escalation_state", _STATE_COLS,
                         tuple(updated[col] for col in _STATE_COLS))
        self._audit(user, "sre_escalation_ack", "incident=" + incident_ref, tenant)
        stored = self._state_row(tenant, incident_ref)
        return dict(self._state_view(stored), replayed=False, stopped=True,
                    authorization=reason)

    def escalation_start(self, tenant, payload, user):
        """HTTP 启动入口：统一 POST 载荷到 start_escalation。"""
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        incident_ref = payload.get("incident_ref") or payload.get("ref") or ""
        return self.start_escalation(
            tenant, incident_ref, payload.get("policy_id"),
            payload.get("service_code"), user or "system")

    def escalation_ack(self, tenant, payload, user):
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        ref = payload.get("incident_ref") or payload.get("ref")
        return self.ack(tenant, ref, user, payload)

    @staticmethod
    def _level_for(severity):
        return {"SEV1": "紧急", "SEV2": "严重", "SEV3": "一般",
                "SEV4": "提示", "P1": "紧急", "page": "紧急"}.get(severity, "严重")

    def _deliver(self, tenant, incident_ref, policy, step_index, attempt,
                 severity, service_code):
        key = "%s:%s:%s" % (incident_ref, step_index, attempt)
        if key in self._delivered:
            return {"key": key, "duplicate": True, "result": "deduplicated"}
        self._delivered.add(key)
        alert = {
            "id": key, "tenant": tenant, "system": service_code or incident_ref,
            "level": self._level_for(severity), "rule_name": "sre_escalation",
            "title": "事故升级 %s · %s · 第 %d 级" % (
                incident_ref, policy.get("name") or policy.get("id"), step_index + 1),
            "message": "role=%s channel=%s attempt=%d" % (
                policy["steps"][step_index]["role"],
                policy["steps"][step_index]["channel"], attempt),
            "dedup_key": key,
        }
        notifier = self._get_notifier()
        if notifier is None:
            return {"key": key, "duplicate": False, "result": "state_only", "alert": alert}
        try:
            if hasattr(notifier, "on_alert"):
                made = notifier.on_alert(tenant, [alert])
                return {"key": key, "duplicate": False,
                        "result": "queued", "delivered": made, "alert": alert}
            if hasattr(notifier, "send"):
                notifier.send(tenant, alert)
                return {"key": key, "duplicate": False,
                        "result": "sent", "alert": alert}
            if callable(notifier):
                notifier(tenant, alert)
                return {"key": key, "duplicate": False,
                        "result": "sent", "alert": alert}
        except Exception as exc:
            return {"key": key, "duplicate": False,
                    "result": "failed", "error": str(exc)[:120], "alert": alert}
        return {"key": key, "duplicate": False, "result": "unconfigured", "alert": alert}

    def _incident_closed(self, tenant, incident_ref):
        pilot = self._get_pilot()
        if pilot is None:
            return False
        try:
            incident = pilot.get(tenant, "incident", incident_ref)
        except Exception:
            return False
        return bool(incident and incident.get("state") in TERMINAL_INCIDENT_STATES)

    def tick(self, tenant):
        self.ensure()
        now = self.clock()
        stamp = _iso(now)
        advanced = delivered = skipped = 0
        states = []
        with self.lock:
            rows = self._q(
                "SELECT * FROM sre_escalation_state WHERE tenant=? AND status='pending'"
                " AND next_due<>'' AND next_due<=? ORDER BY next_due,incident_ref",
                (tenant, stamp))
            for row in rows:
                if self._incident_closed(tenant, row.get("incident_ref")):
                    updated = dict(row)
                    updated.update(status="resolved", next_due="", updated=stamp)
                    self._upsert("sre_escalation_state", _STATE_COLS,
                                 tuple(updated[col] for col in _STATE_COLS))
                    skipped += 1
                    states.append(dict(self._state_view(updated),
                                       delivery={"result": "incident_closed"}))
                    continue
                policy = self._policy(tenant, row.get("policy_id"))
                if policy is None or not policy["enabled"] or not policy["steps"]:
                    updated = dict(row)
                    updated.update(status="policy_missing", next_due="", updated=stamp)
                    self._upsert("sre_escalation_state", _STATE_COLS,
                                 tuple(updated[col] for col in _STATE_COLS))
                    skipped += 1
                    states.append(dict(self._state_view(updated),
                                       delivery={"result": "policy_missing"}))
                    continue
                steps = policy["steps"]
                current_step = int(row.get("current_step") or 0)
                if current_step < len(steps):
                    step_index = current_step
                    following = current_step + 1
                else:
                    step_index = len(steps) - 1
                    following = current_step
                attempt = int(row.get("attempts") or 0) + 1
                incident = None
                pilot = self._get_pilot()
                if pilot is not None:
                    try:
                        incident = pilot.get(tenant, "incident", row.get("incident_ref"))
                    except Exception:
                        incident = None
                severity = (incident or {}).get("severity") or ""
                delivery = self._deliver(
                    tenant, row.get("incident_ref"), policy, step_index, attempt,
                    severity, policy.get("service_code") or
                    (incident or {}).get("service") or "")
                if following < len(steps):
                    delta = max(0, steps[following]["after_min"] - steps[step_index]["after_min"])
                    next_due = _iso(now + delta * 60)
                    status = "pending"
                elif policy["repeat_min"] > 0:
                    next_due = _iso(now + policy["repeat_min"] * 60)
                    status = "pending"
                else:
                    next_due = ""
                    status = "exhausted"
                updated = dict(row)
                updated.update(current_step=following, next_due=next_due,
                               status=status, attempts=attempt, updated=stamp)
                self._upsert("sre_escalation_state", _STATE_COLS,
                             tuple(updated[col] for col in _STATE_COLS))
                advanced += 1
                if delivery.get("result") in ("queued", "sent", "state_only"):
                    delivered += 1
                states.append(dict(self._state_view(updated), delivery=delivery))
        return {"at": stamp, "at_ts": now, "advanced": advanced,
                "delivered": delivered, "skipped": skipped, "states": states}

    # ---------------------------------------------------------------- 只读聚合
    def _catalog_services(self, tenant, include_archived=False):
        catalog = self._get_catalog()
        if catalog is None:
            return []
        if not include_archived and hasattr(catalog, "legacy_list"):
            result = catalog.legacy_list(tenant)
            services = result.get("services", []) if isinstance(result, dict) else result
            return list(services or [])
        if hasattr(catalog, "all"):
            rows = catalog.all(tenant)
            ring = set()
            if hasattr(catalog, "graph"):
                try:
                    ring, _ = __import__("service.sre_catalog", fromlist=["cycles"]).cycles(
                        catalog.graph(rows))
                except Exception:
                    ring = set()
            if hasattr(catalog, "view"):
                return [catalog.view(row, ring, rows) for row in rows
                        if include_archived or catalog.active(row)]
            return [dict(row) for row in rows
                    if include_archived or row.get("lifecycle", "active") == "active"]
        return []

    def _service_status(self, tenant, service):
        pilot = self._get_pilot()
        if pilot is None or not hasattr(pilot, "status"):
            return None
        try:
            return pilot.status(tenant, service, self.clock())
        except Exception as exc:
            return {"slos": {}, "error": str(exc)[:120]}

    @staticmethod
    def _slo_item(sli, result):
        windows = result.get("windows") or {}
        burn = None
        for name in ("5m", "1h", "6h", "30m"):
            candidate = (windows.get(name) or {}).get("burn")
            if candidate is not None:
                burn = candidate
                break
        remaining = result.get("remaining")
        quality = result.get("quality") or "unknown"
        if quality != "fresh":
            state = "unknown"
        elif remaining is not None and remaining <= 0:
            state = "breached"
        elif burn is not None and burn >= 6:
            state = "at_risk"
        else:
            state = "healthy"
        return {
            "sli": sli, "target": result.get("target"),
            "actual": result.get("actual"), "remaining": remaining,
            "budget_events": result.get("budget_events"),
            "bad_events": result.get("bad_events"),
            "burn_rate": burn, "severity": result.get("severity"),
            "quality": quality, "state": state,
        }

    def _slo_summary(self, tenant, service):
        status = self._service_status(tenant, service)
        if not status or not status.get("slos"):
            return {"quality": "unknown", "risk": False, "slos": {}}
        items = {sli: self._slo_item(sli, result)
                 for sli, result in status["slos"].items()}
        qualities = [item["quality"] for item in items.values()]
        quality = ("fresh" if qualities and all(item == "fresh" for item in qualities)
                   else "unknown" if not qualities else "degraded")
        risk = any(item["state"] in ("breached", "at_risk", "unknown")
                   for item in items.values())
        return {"quality": quality, "risk": risk,
                "slos": {sli: {
                    "target": item["target"], "actual": item["actual"],
                    "remaining": item["remaining"], "quality": item["quality"],
                    "burn_rate": item["burn_rate"], "state": item["state"],
                } for sli, item in items.items()}}

    def catalog_overview(self, tenant, query=None):
        include_archived = str(_q(query, "include_archived", "0")).lower() in ("1", "true", "yes")
        services = self._catalog_services(tenant, include_archived)
        rows = []
        for service in services:
            code = service.get("code")
            cmdb_ref = service.get("cmdb_ref") or ""
            rows.append({
                "code": code, "name": service.get("name") or code,
                "owner": service.get("owner") or "",
                "owner_state": service.get("owner_state") or (
                    "assigned" if (service.get("owner") or "").strip() else "missing"),
                "environment": service.get("environment") or "",
                "dependencies": list(service.get("dependencies") or []),
                "dependency_details": [
                    {"code": dep, "name": (
                        (self._service_entity(tenant, dep) or {}).get("name") or dep)}
                    for dep in (service.get("dependencies") or [])],
                "cmdb_ref": cmdb_ref,
                "cmdb_url": ("/cmdb-console?ci=" + quote(str(cmdb_ref), safe=""))
                            if cmdb_ref else "",
                "labels": dict(service.get("labels") or {}),
                "lifecycle": service.get("lifecycle") or "active",
                "catalog_revision": service.get("catalog_revision", 1),
                "warnings": list(service.get("warnings") or []),
                "slo": self._slo_summary(tenant, service),
            })
        risks = sum(1 for row in rows if row["slo"]["risk"])
        return {"services": rows, "count": len(rows),
                "slo_summary": {"services": len(rows), "at_risk": risks,
                                "healthy": len(rows) - risks},
                "cmdb_link": "/cmdb-console?ci=", "generated_at": _iso(self.clock())}

    def _service_entity(self, tenant, code):
        pilot = self._get_pilot()
        if pilot is None:
            return None
        try:
            return pilot.get(tenant, "service", code)
        except Exception:
            return None

    def _budget_info(self, tenant, service):
        pilot = self._get_pilot()
        info = {"policy_revision": None, "window": None}
        if pilot is None:
            return info
        budgets = getattr(pilot, "budgets", None)
        if budgets is not None and hasattr(budgets, "policy_rows"):
            try:
                rows = budgets.policy_rows(pilot, tenant, service.get("code"))
                if rows:
                    info["policy_revision"] = rows[-1].get("revision")
                    info["window"] = rows[-1].get("window")
            except Exception:
                pass
        burns = getattr(pilot, "burns", None)
        if burns is not None and hasattr(burns, "at"):
            try:
                policy = burns.at(tenant, service.get("code"), self.clock())
                info["burn_policy"] = (policy or {}).get("revision")
            except Exception:
                pass
        return info

    def _burn_evaluation(self, tenant, service):
        pilot = self._get_pilot()
        burns = getattr(pilot, "burns", None) if pilot is not None else None
        if burns is None or not hasattr(burns, "point"):
            return None
        try:
            return burns.point(tenant, service, self.clock(), self.clock())
        except Exception:
            return None

    def slo_cards(self, tenant, query=None):
        service_filter = _q(query, "service")
        cards = []
        for service in self._catalog_services(tenant):
            if service_filter and service.get("code") != service_filter:
                continue
            status = self._service_status(tenant, service) or {}
            slos = [self._slo_item(sli, result)
                    for sli, result in (status.get("slos") or {}).items()]
            risk = any(item["state"] in ("breached", "at_risk", "unknown")
                       for item in slos)
            cards.append({
                "service": service.get("code"), "name": service.get("name"),
                "owner": service.get("owner") or "",
                "environment": service.get("environment") or "",
                "labels": dict(service.get("labels") or {}),
                "lifecycle": service.get("lifecycle") or "active",
                "slos": slos, "risk": risk,
                "budget": self._budget_info(tenant, service),
                "burn_evaluation": self._burn_evaluation(tenant, service),
                "release": status.get("release"),
                "quality": ("unknown" if not slos else
                            "fresh" if all(item["quality"] == "fresh" for item in slos)
                            else "degraded"),
            })
        external = self._ext_slo_snapshot(tenant)
        summary = {
            "services": len(cards),
            "slos": sum(len(card["slos"]) for card in cards),
            "at_risk": sum(1 for card in cards if card["risk"]),
            "breached": sum(1 for card in cards for item in card["slos"]
                            if item["state"] == "breached"),
            "unknown": sum(1 for card in cards for item in card["slos"]
                           if item["state"] == "unknown"),
        }
        return {"cards": cards, "summary": summary,
                "external": external, "generated_at": _iso(self.clock())}

    def _ext_slo_snapshot(self, tenant):
        platform = self._get_platform()
        if platform is None or not hasattr(platform, "sre_slos"):
            return []
        try:
            slos = platform.sre_slos(tenant).get("slos") or []
        except Exception:
            return []
        out = []
        for item in slos:
            remaining = item.get("error_budget_remaining")
            quality = item.get("quality") or "unknown"
            out.append({
                "id": item.get("id"), "name": item.get("name"),
                "service": item.get("service"), "sli_type": item.get("sli_type"),
                "target": item.get("target"), "actual": item.get("attainment"),
                "remaining": remaining, "burn_rate": item.get("burn_rate"),
                "quality": quality, "state": item.get("status") or "unknown",
                "source": "ext_sre",
            })
        return out

    def postmortem_templates(self, tenant, user="system", query=None):
        review = self._get_review_ops()
        if review is None:
            return {"templates": [], "count": 0, "status": "unknown",
                    "source": "missing", "default_sections": []}
        result = review.handle("GET", "postmortem_template_list", tenant, user, {})
        templates = result.get("templates") or []
        return {"templates": templates, "count": len(templates),
                "status": result.get("status") or ("recorded" if templates else "unknown"),
                "source": result.get("source") or ("records" if templates else "missing"),
                "default_sections": self._default_sections()}

    @staticmethod
    def _default_sections():
        try:
            from service.sre_review_ops import DEFAULT_SECTIONS
            return list(DEFAULT_SECTIONS)
        except Exception:
            return []

    def _ensure_template(self, tenant, user, requested=None):
        review = self._get_review_ops()
        if review is None:
            return requested or "default"
        listed = review.handle("GET", "postmortem_template_list", tenant, user, {})
        templates = listed.get("templates") or []
        keys = {item.get("template") for item in templates if item.get("template")}
        if requested:
            requested = _identifier(requested, "复盘模板")
            if requested in keys:
                return requested
            if templates:
                raise CatalogError("template_not_found", "复盘模板不存在", 404)
        elif "default" in keys:
            return "default"
        elif keys:
            return sorted(keys)[0]
        review.handle("POST", "postmortem_template_save", tenant, user, {
            "template": requested or "default",
            "name": "默认复盘模板",
            "sections": self._default_sections(),
            "request_id": "sre-ext-default-template",
        })
        return requested or "default"

    def _lookup_ticket(self, tenant, ticket_ref):
        loader = self.ticket_lookup
        if callable(loader):
            try:
                return loader(tenant, ticket_ref)
            except TypeError:
                return loader(ticket_ref)
        platform = self._get_platform()
        holders = [getattr(platform, "tickets", None) if platform is not None else None,
                   getattr(platform, "itsm", None) if platform is not None else None]
        for holder in holders:
            if holder is None:
                continue
            for name in ("get_ticket", "ticket", "get"):
                method = getattr(holder, name, None)
                if not callable(method):
                    continue
                try:
                    result = method(tenant, ticket_ref)
                except TypeError:
                    continue
                except Exception:
                    result = None
                if isinstance(result, dict):
                    return result.get("ticket") or result
            if hasattr(holder, "list"):
                try:
                    for item in holder.list(tenant) or []:
                        if ticket_ref in (item.get("id"), item.get("code"),
                                          item.get("ticket_id")):
                            return item
                except Exception:
                    pass
            if hasattr(holder, "api_get"):
                try:
                    result = holder.api_get(
                        tenant, "/api/ext/itsm/ticket", {"id": ticket_ref})
                    if isinstance(result, tuple) and len(result) == 2:
                        result = result[1]
                    if isinstance(result, dict):
                        return result.get("ticket") or result
                except Exception:
                    pass
        return None

    @staticmethod
    def _field(value, source):
        if isinstance(value, dict):
            value = value.get("value")
        if isinstance(value, str) and value.strip():
            return {"value": value.strip()[:240], "status": "recorded",
                    "source": source}
        return {"value": None, "status": "unknown", "source": "missing"}

    def _draft_fields(self, source, values, incident=None, ticket=None):
        incident = incident or {}
        ticket = ticket or {}
        supplied = values if isinstance(values, dict) else {}
        postmortem = incident.get("postmortem") or {}
        defaults = {
            "impact": (postmortem.get("impact") or incident.get("impact") or
                       ticket.get("impact") or ticket.get("title") or
                       incident.get("title")),
            "root_cause": (postmortem.get("root_cause") or incident.get("root_cause") or
                           ticket.get("root_cause") or ticket.get("cause")),
            "recovery": (postmortem.get("recovery") or incident.get("resolution") or
                         ticket.get("resolution") or ticket.get("solution")),
            "improvement": (postmortem.get("improvement") or
                            ticket.get("improvement") or ticket.get("action")),
        }
        out = {}
        for key in ("impact", "root_cause", "recovery", "improvement"):
            if key in supplied:
                out[key] = self._field(supplied[key], "postmortem")
            else:
                out[key] = self._field(defaults.get(key), source)
        return out

    def _direct_draft(self, tenant, user, external, source, incident_ref,
                      ticket_ref, template, fields, now, extra=None):
        pilot = self._get_pilot()
        if pilot is None:
            raise RuntimeError("复盘需要 SRE Pilot 存储")
        previous = pilot.get(tenant, "postmortem", external)
        if previous is not None:
            return previous, True
        data = {
            "ref": external, "incident_ref": incident_ref or "",
            "ticket_ref": ticket_ref or "", "template": template,
            "template_version": 1, "fields": fields, "status": "draft",
            "version": 1, "actor": _actor(user), "source": source,
            "created_at": now, "updated_at": now,
            "history": [{"action": "postmortem_from_ticket", "ts": now,
                         "actor": _actor(user),
                         "details": {"incident_ref": incident_ref or "",
                                     "ticket_ref": ticket_ref or ""}}],
        }
        if extra:
            data.update(extra)
        return pilot.put(tenant, "postmortem", external, data, user), False

    def _ext_incident(self, tenant, ref):
        platform = self._get_platform()
        if platform is None:
            return None
        if hasattr(platform, "entity"):
            try:
                row = platform.entity(tenant, "incident", ref)
                if row:
                    return row
            except Exception:
                pass
        if hasattr(platform, "sre_incidents"):
            try:
                rows = platform.sre_incidents(tenant).get("incidents") or []
                for row in rows:
                    if ref in (row.get("id"), row.get("code")):
                        return row
            except Exception:
                pass
        return None

    def from_ticket(self, tenant, payload, user="system"):
        self.ensure()
        if not isinstance(payload, dict):
            raise ValueError("JSON 内容必须为对象")
        ticket_ref = payload.get("ticket_ref") or payload.get("ticket_id") or ""
        if ticket_ref not in ("", None):
            ticket_ref = _text(ticket_ref, "工单引用", 96, required=False)
        incident_ref = payload.get("incident_ref") or payload.get("ref") or ""
        if incident_ref not in ("", None):
            incident_ref = _text(incident_ref, "事故引用", 96, required=False)
        ticket = payload.get("ticket") if isinstance(payload.get("ticket"), dict) else None
        if ticket is None and ticket_ref:
            ticket = self._lookup_ticket(tenant, ticket_ref)
        if ticket is None and ticket_ref:
            ticket = {"id": ticket_ref, "title": payload.get("title") or ticket_ref}
        if ticket and not incident_ref:
            incident_ref = (ticket.get("incident_ref") or ticket.get("pilot_ref") or
                            ticket.get("incident") or "")
        if not incident_ref and not ticket_ref:
            raise ValueError("需要 incident_ref 或 ticket_ref")
        template = self._ensure_template(tenant, user, payload.get("template"))
        values = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        pilot = self._get_pilot()
        incident = None
        if incident_ref and pilot is not None:
            try:
                incident = pilot.get(tenant, "incident", incident_ref)
            except Exception:
                incident = None
        review = self._get_review_ops()
        if incident is not None and review is not None:
            external = "pm-" + incident_ref
            existing = review.handle("GET", "postmortem_get", tenant, user,
                                     {"ref": external})
            if existing and existing.get("status") != "unknown":
                return {"ok": True, "source": "incident", "reference": external,
                        "postmortem": existing, "replayed": True,
                        "links": {"incident_ref": incident_ref, "ticket_ref": ticket_ref}}
            request = {"ref": incident_ref, "template": template,
                       "fields": values}
            if payload.get("request_id"):
                request["request_id"] = payload["request_id"]
            created = review.handle("POST", "postmortem_create", tenant, user, request)
            return {"ok": True, "source": "incident", "reference": created.get("ref"),
                    "postmortem": created, "replayed": False,
                    "links": {"incident_ref": incident_ref, "ticket_ref": ticket_ref}}
        if not incident_ref:
            incident = self._ext_incident(tenant, ticket_ref) if ticket_ref else None
            if incident:
                incident_ref = incident.get("id") or incident.get("code") or ticket_ref
        source = "incident" if incident_ref else "ticket"
        if incident is None and incident_ref:
            incident = self._ext_incident(tenant, incident_ref) or {}
        now = self.clock()
        if incident_ref:
            digest = hashlib.sha256(("%s|%s" % (tenant, incident_ref)).encode("utf-8")).hexdigest()[:24]
            external = "pm-ext-" + digest
        else:
            digest = hashlib.sha256(("%s|%s" % (tenant, ticket_ref)).encode("utf-8")).hexdigest()[:24]
            external = "pm-ticket-" + digest
        fields = self._draft_fields(source, values, incident=incident, ticket=ticket)
        created, replayed = self._direct_draft(
            tenant, user, external, source, incident_ref, ticket_ref,
            template, fields, now, extra={"service": payload.get("service") or
                                          (incident or {}).get("service") or ""})
        self._audit(user, "sre_postmortem_from_ticket",
                    "ref=%s ticket=%s" % (created.get("ref"), ticket_ref), tenant)
        return {"ok": True, "source": source, "reference": created.get("ref"),
                "postmortem": created, "replayed": replayed,
                "links": {"incident_ref": incident_ref, "ticket_ref": ticket_ref}}

    def postmortem_from_ticket(self, tenant, payload, user):
        return self.from_ticket(tenant, payload, user)

    def _pilot_p1_incidents(self, tenant):
        pilot = self._get_pilot()
        if pilot is None or not hasattr(pilot, "rows"):
            return []
        out = []
        try:
            rows = pilot.rows(tenant, "incident")
        except Exception:
            return []
        for row in rows:
            state = row.get("state")
            if state in TERMINAL_INCIDENT_STATES:
                continue
            severity = row.get("severity")
            priority = row.get("priority")
            if severity not in P1_SEVERITIES and priority not in ("P1", "SEV1"):
                continue
            opened = row.get("opened_at") or (
                row.get("timeline") or [{}])[0].get("ts") or row.get("created")
            out.append({
                "ref": row.get("ref") or row.get("id"),
                "service": row.get("service") or row.get("code") or "",
                "title": row.get("name") or row.get("title") or "",
                "severity": severity or priority, "state": state,
                "opened_at": _iso(opened) if opened else "",
                "opened_ts": opened,
                "age_seconds": max(0, self.clock() - float(opened)) if opened else None,
                "commander": row.get("commander") or "",
                "source": "pilot",
            })
        return out

    def _ext_p1_incidents(self, tenant):
        platform = self._get_platform()
        if platform is None or not hasattr(platform, "entities"):
            return []
        try:
            rows = platform.entities(tenant, "incident")
        except Exception:
            return []
        out = []
        for row in rows:
            if row.get("status") in TERMINAL_INCIDENT_STATES:
                continue
            if row.get("severity") not in P1_SEVERITIES and row.get("priority") not in ("P1", "SEV1"):
                continue
            opened = row.get("created") or row.get("detected")
            out.append({
                "ref": row.get("id") or row.get("code"),
                "service": row.get("service") or "",
                "title": row.get("title") or row.get("name") or "",
                "severity": row.get("severity") or row.get("priority"),
                "state": row.get("status"), "opened_at": _iso(opened) if opened else "",
                "opened_ts": opened,
                "age_seconds": max(0, self.clock() - float(opened)) if opened else None,
                "commander": row.get("commander") or "",
                "source": "ext_sre",
            })
        return out

    def _pending_escalations(self, tenant):
        rows = self._q(
            "SELECT * FROM sre_escalation_state WHERE tenant=? AND status='pending'"
            " ORDER BY next_due,incident_ref", (tenant,))
        out = []
        now = self.clock()
        for row in rows:
            state = self._state_view(row)
            policy = self._policy(tenant, row.get("policy_id")) or {"steps": []}
            steps = policy.get("steps") or []
            index = min(max(state["current_step"], 0), max(len(steps) - 1, 0))
            step = steps[index] if steps else {}
            due_ts = state["next_due_ts"]
            out.append(dict(state, policy_name=policy.get("name") or policy.get("id"),
                            step=index + 1, role=step.get("role") or "",
                            channel=step.get("channel") or "",
                            overdue=bool(due_ts is not None and due_ts <= now),
                            overdue_seconds=(max(0, now - due_ts)
                                             if due_ts is not None else None)))
        return out

    def workbench_cards(self, tenant, query=None):
        p1 = self._pilot_p1_incidents(tenant) + self._ext_p1_incidents(tenant)
        seen = set()
        unique = []
        for item in p1:
            key = item.get("ref")
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        escalations = self._pending_escalations(tenant)
        cards = self.slo_cards(tenant).get("cards") or []
        slo_risks = []
        for card in cards:
            if not card.get("risk"):
                continue
            slo_risks.append({
                "service": card["service"], "name": card["name"],
                "owner": card["owner"], "release": card.get("release"),
                "risk_slos": [item for item in card["slos"]
                              if item["state"] in ("breached", "at_risk", "unknown")],
            })
        return {
            "p1_incidents": unique,
            "pending_escalations": escalations,
            "slo_risks": slo_risks,
            "summary": {"p1_incidents": len(unique),
                        "pending_escalations": len(escalations),
                        "slo_risks": len(slo_risks)},
            "generated_at": _iso(self.clock()),
        }

    # ---------------------------------------------------------------- 统一入口
    def api_get(self, tenant, path, query=None):
        self.ensure()
        route = self._route(path)
        target = GET_ROUTES.get(route)
        if target is None:
            raise CatalogError("not_found", "未知 SRE 扩展接口", 404)
        handler = getattr(self, target)
        if target in ("severity_matrix",):
            payload = handler(tenant, query)
        elif target in ("postmortem_templates",):
            payload = handler(tenant, "system", query)
        else:
            payload = handler(tenant, query)
        return 200, payload

    def api_post(self, tenant, user, path, body):
        self.ensure()
        route = self._route(path)
        target = POST_ROUTES.get(route)
        if target is None:
            raise CatalogError("not_found", "未知 SRE 扩展接口", 404)
        if not isinstance(body, dict):
            raise ValueError("JSON 内容必须为对象")
        handler = getattr(self, target)
        payload = handler(tenant, body, user)
        return 200, payload
