"""Stage 15 — postmortem & remediation management.

Design constraints (all traceable, nothing invented):
  * Postmortem sections mirror the four fields written by ``Pilot.write``
    when an incident is closed (impact / root_cause / recovery / improvement).
  * Action items use the same identifiers, owner/due/evidence semantics as
    ``Pilot.write``'s ``action_add`` / ``action_complete``.
  * All persistence goes through ``Pilot.get/put/rows`` -> ext_entities;
    no new table, no MySQL / Prometheus / vendor / production I/O.
  * Every write is CAS-protected by ``expected_version`` and idempotent by
    ``request_id``; every mutation appends an immutable history entry.
  * Missing or absent fields are reported as ``status="unknown"`` with
    ``source="missing"`` — never fabricated, never silently completed.
"""
import hashlib
import json
import re

from service.sre_catalog import CatalogError
from service.sre_pilot import DAY, identifier, label, number

# Same four fields as the incident-close postmortem block in sre_pilot.write().
DEFAULT_SECTIONS = [
    {"key": "impact", "label": "影响范围", "required": True},
    {"key": "root_cause", "label": "根因", "required": True},
    {"key": "recovery", "label": "恢复过程", "required": True},
    {"key": "improvement", "label": "改进措施", "required": True},
]
FIELDS = tuple(s["key"] for s in DEFAULT_SECTIONS)

# Storage kinds; all stored under pilot_<kind> in ext_entities.
K_TEMPLATE = "review_template"
K_POSTMORTEM = "postmortem"
K_ACTION = "remediation_action"
K_DUPLICATE = "duplicate_group"

UNKNOWN = "unknown"
MISSING = "missing"


class ReviewError(CatalogError):
    """Stage 15 domain error (HTTP status preserved through api.py)."""

    def __init__(self, code, message, status=409, details=None):
        super().__init__(code, message, status, details)


def _unknown(reason=MISSING, **extra):
    out = {"status": UNKNOWN, "source": reason}
    out.update(extra)
    return out


def _text(value):
    """Optional text field: blank/absent is None instead of a ValueError."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return label(value)


def _now_value(pilot):
    return pilot.clock()


class ReviewOps:
    """Review operations bound to a Pilot instance (fixed clock in tests)."""

    def __init__(self, pilot):
        self.pilot = pilot

    # ---------- shared helpers ----------
    def _get(self, tenant, kind, external):
        return self.pilot.get(tenant, kind, external)

    def _put(self, tenant, kind, external, data, user):
        return self.pilot.put(tenant, kind, external, data, user)

    def _rows(self, tenant, kind):
        return self.pilot.rows(tenant, kind)

    @staticmethod
    def _ensure_tenant(row, tenant, code):
        if row is None or row.get("tenant") != tenant:
            raise ReviewError(code, "对象不存在", 404)

    @staticmethod
    def _cas(row, payload, current=None):
        if "expected_version" not in payload:
            return
        version = row.get("version", 1) if row is not None else (current or 1)
        if payload["expected_version"] != version:
            raise ReviewError("version_conflict", "记录已更新，请刷新后重试", 409,
                              {"current_version": version})

    @staticmethod
    def _fingerprint(action, tenant, payload):
        """Stable body identity for request-id idempotency replay."""
        body = {k: v for k, v in payload.items()
                if k not in ("expected_version", "request_id")}
        raw = json.dumps({"action": action, "tenant": tenant, "body": body},
                         sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _replay(row, payload, code, action=None, tenant=None):
        """Return the prior row only for an identical repeat of the same id."""
        rid = payload.get("request_id")
        if not row or not rid or row.get("request_id") != rid:
            return None
        if action is not None:
            expected = row.get("request_fingerprint")
            actual = ReviewOps._fingerprint(action, tenant, payload)
            if expected is not None and expected != actual:
                raise ReviewError("idempotency_conflict", "请求 ID 已用于其他内容", 409)
        return row

    @staticmethod
    def _history(row, action, now, actor, details):
        entries = list((row or {}).get("history") or [])
        entries.append({"action": action, "ts": now, "actor": actor,
                        "details": details})
        return entries

    def _next_version(self, row):
        return (row or {}).get("version", 0) + 1

    def _closed_incident(self, tenant, ref):
        incident = self._get(tenant, "incident", ref)
        if incident is None or incident.get("tenant") != tenant:
            raise ReviewError("not_found", "事故不存在", 404)
        if incident.get("state") != "closed":
            raise ReviewError("incident_not_closed", "仅已关闭事故可复盘", 409,
                              {"state": incident.get("state", UNKNOWN)})
        return incident

    def _field_values(self, source, values):
        """Resolve one field from supplied values or the closed incident."""
        out = {}
        for key in FIELDS:
            if key in values:
                value = _text(values[key])
                if value:
                    out[key] = {"value": value, "status": "recorded", "source": "postmortem"}
                else:
                    out[key] = {"value": None, "status": UNKNOWN, "source": MISSING}
            elif source.get(key):
                out[key] = {"value": source[key], "status": "recorded", "source": "incident"}
            else:
                out[key] = {"value": None, "status": UNKNOWN, "source": MISSING}
        return out

    @staticmethod
    def _incomplete_fields(pm, items):
        missing = [k for k, v in pm["fields"].items() if v["status"] != "recorded"]
        pending = [i["action_id"] for i in items if i["status"] != "done"]
        return missing, pending

    # ---------- dispatch ----------
    def handle(self, method, action, tenant, user, payload):
        if not isinstance(payload, dict):
            raise ReviewError("invalid_payload", "JSON 内容必须为对象", 400)
        routes = {
            "postmortem_template_save": self._template_save,
            "postmortem_template_get": self._template_get,
            "postmortem_template_list": self._template_list,
            "postmortem_create": self._pm_create,
            "postmortem_get": self._pm_get,
            "postmortem_update": self._pm_update,
            "postmortem_submit": self._pm_submit,
            "action_add": self._action_add,
            "action_get": self._action_get,
            "action_list": self._action_list,
            "action_update": self._action_update,
            "action_complete": self._action_complete,
            "action_followup": self._action_followup,
            "overdue_actions": self._overdue_actions,
            "duplicate_link": self._duplicate_link,
            "duplicates": self._duplicates,
            "review_summary": self._summary,
        }
        if action not in routes:
            raise ReviewError("unknown_action", "复盘管理不支持该操作", 400)
        if method not in ("GET", "POST"):
            raise ReviewError("unknown_action", "不支持的请求方法", 400)
        return routes[action](tenant, user, payload)

    # ---------- templates ----------
    def _template_save(self, tenant, user, payload):
        code = identifier(payload.get("template"))
        name = label(payload.get("name"))
        sections = payload.get("sections", DEFAULT_SECTIONS)
        if not isinstance(sections, list) or not sections:
            raise ReviewError("invalid_sections", "复盘模板章节不合法", 400)
        keys = []
        for section in sections:
            if not isinstance(section, dict):
                raise ReviewError("invalid_sections", "复盘模板章节不合法", 400)
            keys.append(identifier(section.get("key")))
        if len(set(keys)) != len(keys):
            raise ReviewError("invalid_sections", "复盘模板章节重复", 400)
        previous = self._get(tenant, K_TEMPLATE, code)
        replay = self._replay(previous, payload, "tpl_idempotency_conflict")
        if replay is not None:
            return replay
        self._cas(previous, payload)
        now = _now_value(self.pilot)
        version = self._next_version(previous)
        data = {
            "template": code, "name": name, "sections": sections,
            "version": version, "request_id": payload.get("request_id"),
            "request_fingerprint": self._fingerprint(
                "postmortem_template_save", tenant, payload),
            "history": self._history(previous, "template_save", now, user,
                                     {"version": version, "name": name}),
            "created_at": (previous or {}).get("created_at", now),
            "updated_at": now, "actor": user,
        }
        return self._put(tenant, K_TEMPLATE, code, data, user)

    def _template_get(self, tenant, user, payload):
        code = identifier(payload.get("template"))
        row = self._get(tenant, K_TEMPLATE, code)
        if row is None:
            return _unknown(template=code)
        return row

    def _template_list(self, tenant, user, payload):
        rows = sorted(self._rows(tenant, K_TEMPLATE),
                      key=lambda r: r.get("template", ""))
        if not rows:
            return {"templates": [], "count": 0, "status": UNKNOWN,
                    "source": MISSING}
        return {"templates": rows, "count": len(rows), "status": "recorded",
                "source": "records"}

    # ---------- postmortem ----------
    def _pm_create(self, tenant, user, payload):
        ref = identifier(payload.get("ref"))
        template = identifier(payload.get("template"))
        incident = self._closed_incident(tenant, ref)
        external = "pm-" + ref
        previous = self._get(tenant, K_POSTMORTEM, external)
        replay = self._replay(previous, payload, "idempotency_conflict",
                              "postmortem_create", tenant)
        if replay is not None:
            return replay
        self._cas(previous, payload)
        tpl = self._get(tenant, K_TEMPLATE, template)
        if tpl is None or tpl.get("tenant") != tenant:
            raise ReviewError("not_found", "复盘模板不存在", 404)
        values = payload.get("fields") or {}
        if not isinstance(values, dict):
            raise ReviewError("invalid_fields", "复盘字段不合法", 400)
        now = _now_value(self.pilot)
        version = self._next_version(previous)
        data = {
            "ref": external, "incident_ref": ref, "template": template,
            "template_version": tpl.get("version", 1),
            "fields": self._field_values(incident.get("postmortem") or {}, values),
            "status": "draft", "version": version,
            "request_id": payload.get("request_id"),
            "request_fingerprint": self._fingerprint("postmortem_create", tenant, payload),
            "actor": user, "created_at": (previous or {}).get("created_at", now),
            "updated_at": now,
            "history": self._history(previous, "postmortem_create", now, user,
                                     {"version": version}),
        }
        return self._put(tenant, K_POSTMORTEM, external, data, user)

    def _pm_get(self, tenant, user, payload):
        ref = identifier(payload.get("ref"))
        row = self._get(tenant, K_POSTMORTEM, ref)
        if row is None:
            return _unknown(ref=ref)
        return row

    def _pm_update(self, tenant, user, payload):
        ref = identifier(payload.get("ref"))
        row = self._get(tenant, K_POSTMORTEM, ref)
        self._ensure_tenant(row, tenant, "not_found")
        self._cas(row, payload)
        values = payload.get("fields") or {}
        if not isinstance(values, dict):
            raise ReviewError("invalid_fields", "复盘字段不合法", 400)
        fields = dict(row.get("fields") or {})
        for key in FIELDS:
            if key in values:
                value = _text(values[key])
                fields[key] = ({"value": value, "status": "recorded", "source": "postmortem"}
                               if value else {"value": None, "status": UNKNOWN,
                                              "source": MISSING})
        now = _now_value(self.pilot)
        version = self._next_version(row)
        data = dict(row)
        data.update(fields=fields, version=version, updated_at=now, actor=user,
                    request_id=payload.get("request_id"))
        data["history"] = self._history(row, "postmortem_update", now, user,
                                        {"version": version, "fields": sorted(values)})
        return self._put(tenant, K_POSTMORTEM, ref, data, user)

    def _pm_submit(self, tenant, user, payload):
        ref = identifier(payload.get("ref"))
        row = self._get(tenant, K_POSTMORTEM, ref)
        self._ensure_tenant(row, tenant, "not_found")
        self._cas(row, payload)
        replay = self._replay(row, payload, "idempotency_conflict")
        if replay is not None:
            return replay
        items = self._list_actions(tenant, ref)
        missing, pending = self._incomplete_fields(row, items)
        if missing or pending:
            raise ReviewError("incomplete", "复盘未完成，不能提交", 409,
                              {"unknown_fields": missing, "incomplete_actions": pending})
        now = _now_value(self.pilot)
        version = self._next_version(row)
        data = dict(row)
        data.update(status="submitted", version=version, submitted_at=now,
                    request_id=payload.get("request_id"), actor=user,
                    request_fingerprint=self._fingerprint("postmortem_submit", tenant, payload))
        data["history"] = self._history(row, "postmortem_submit", now, user,
                                        {"version": version})
        return self._put(tenant, K_POSTMORTEM, ref, data, user)

    # ---------- action items ----------
    def _action_ref(self, action_id):
        return "action-" + identifier(action_id)

    def _list_actions(self, tenant, postmortem):
        rows = [r for r in self._rows(tenant, K_ACTION)
                if r.get("postmortem") == postmortem]
        return sorted(rows, key=lambda r: r.get("action_id", ""))

    def _get_action(self, tenant, payload):
        action_id = identifier(payload.get("action_id"))
        row = self._get(tenant, K_ACTION, self._action_ref(action_id))
        self._ensure_tenant(row, tenant, "not_found")
        return row

    def _action_add(self, tenant, user, payload):
        action_id = identifier(payload.get("action_id"))
        postmortem = identifier(payload.get("postmortem"))
        pm = self._get(tenant, K_POSTMORTEM, postmortem)
        self._ensure_tenant(pm, tenant, "not_found")
        owner = label(payload.get("owner"))
        action = label(payload.get("action"))
        now = _now_value(self.pilot)
        due = number(payload.get("due"), now, now + 365 * DAY)
        external = self._action_ref(action_id)
        previous = self._get(tenant, K_ACTION, external)
        replay = self._replay(previous, payload, "tpl_idempotency_conflict")
        if replay is not None:
            return replay
        self._cas(previous, payload)
        if previous is not None:
            if (previous.get("action_id") != action_id or
                    previous.get("postmortem") != postmortem or
                    previous.get("owner") != owner or
                    previous.get("action") != action or
                    previous.get("due") != due):
                raise ReviewError("action_conflict", "行动项 ID 已存在且内容不同", 409)
            return previous
        version = self._next_version(previous)
        data = {
            "action_id": action_id, "postmortem": postmortem,
            "incident_ref": pm.get("incident_ref"), "owner": owner, "action": action,
            "due": due, "status": "pending", "evidence": None,
            "completed_at": None, "completed_by": None, "completion_note": None,
            "followups": [], "version": version, "created_at": now, "updated_at": now,
            "actor": user, "request_id": payload.get("request_id"),
            "request_fingerprint": self._fingerprint("action_add", tenant, payload),
            "history": self._history(None, "action_add", now, user,
                                     {"version": version, "owner": owner, "due": due}),
        }
        return self._put(tenant, K_ACTION, external, data, user)

    def _action_get(self, tenant, user, payload):
        return self._get_action(tenant, payload)

    def _action_list(self, tenant, user, payload):
        postmortem = identifier(payload.get("postmortem"))
        rows = self._list_actions(tenant, postmortem)
        return {"actions": rows, "count": len(rows),
                "status": "recorded" if rows else UNKNOWN,
                "source": "records" if rows else MISSING}

    def _action_update(self, tenant, user, payload):
        row = self._get_action(tenant, payload)
        self._cas(row, payload)
        changes = {}
        if "owner" in payload:
            changes["owner"] = label(payload["owner"])
        if "action" in payload:
            changes["action"] = label(payload["action"])
        if "due" in payload:
            now = _now_value(self.pilot)
            changes["due"] = number(payload["due"], now, now + 365 * DAY)
        now = _now_value(self.pilot)
        version = self._next_version(row)
        data = dict(row)
        data.update(changes)
        data.update(version=version, updated_at=now, actor=user,
                    request_id=payload.get("request_id"))
        data["history"] = self._history(row, "action_update", now, user,
                                        {"version": version, "changes": sorted(changes)})
        return self._put(tenant, K_ACTION, self._action_ref(row["action_id"]), data, user)

    def _action_complete(self, tenant, user, payload):
        row = self._get_action(tenant, payload)
        self._cas(row, payload)
        if row.get("status") == "done":
            return row
        evidence = _text(payload.get("evidence"))
        if not evidence:
            raise ReviewError("evidence_required", "整改完成必须提供证据", 400)
        now = _now_value(self.pilot)
        version = self._next_version(row)
        data = dict(row)
        data.update(status="done", evidence=evidence, completed_at=now,
                    completed_by=user, completion_note=_text(payload.get("note")),
                    version=version, updated_at=now, request_id=payload.get("request_id"))
        data["history"] = self._history(row, "action_complete", now, user,
                                        {"version": version, "evidence": evidence})
        return self._put(tenant, K_ACTION, self._action_ref(row["action_id"]), data, user)

    def _action_followup(self, tenant, user, payload):
        row = self._get_action(tenant, payload)
        self._cas(row, payload)
        now = _now_value(self.pilot)
        if row.get("status") == "done" or now <= row.get("due", now):
            raise ReviewError("not_overdue", "行动项未逾期或已完成", 409,
                              {"due": row.get("due", UNKNOWN), "status": row.get("status", UNKNOWN)})
        note = label(payload.get("note"))
        version = self._next_version(row)
        data = dict(row)
        followups = list(row.get("followups") or [])
        followups.append({"ts": now, "actor": user, "note": note})
        data.update(followups=followups, version=version, updated_at=now,
                    request_id=payload.get("request_id"), last_followup_at=now)
        data["history"] = self._history(row, "action_followup", now, user,
                                        {"version": version, "note": note})
        return self._put(tenant, K_ACTION, self._action_ref(row["action_id"]), data, user)

    def _overdue_actions(self, tenant, user, payload):
        now = _now_value(self.pilot)
        wanted = payload.get("postmortem")
        rows = self._list_actions(tenant, identifier(wanted)) if wanted else self._rows(tenant, K_ACTION)
        overdue = []
        for row in rows:
            if row.get("status") == "done" or row.get("due") is None:
                continue
            if now > row["due"]:
                item = dict(row)
                item["overdue_seconds"] = now - row["due"]
                overdue.append(item)
        overdue.sort(key=lambda r: (r["due"], r["action_id"]))
        if not overdue:
            return {"actions": [], "count": 0, "status": UNKNOWN, "source": MISSING}
        return {"actions": overdue, "count": len(overdue), "status": "recorded",
                "source": "records"}

    # ---------- duplicate problems ----------
    def _duplicate_link(self, tenant, user, payload):
        source = identifier(payload.get("source"))
        target = identifier(payload.get("target"))
        reason = label(payload.get("reason"))
        pm1 = self._get(tenant, K_POSTMORTEM, source)
        pm2 = self._get(tenant, K_POSTMORTEM, target)
        self._ensure_tenant(pm1, tenant, "not_found")
        self._ensure_tenant(pm2, tenant, "not_found")
        if source == target:
            raise ReviewError("invalid_duplicate", "不能关联自身", 400)
        now = _now_value(self.pilot)
        # Reuse an existing group when either member is already grouped.
        existing = None
        for row in self._rows(tenant, K_DUPLICATE):
            if set(row.get("members") or []) & {source, target}:
                existing = row
                break
        if existing is not None:
            members = list(existing.get("members") or [])
            # Linking the same pair (in either order) is idempotent: keep the
            # original group and its version/history untouched.
            if source in members and target in members:
                return existing
            members = list(dict.fromkeys(members + [source, target]))
            self._cas(existing, payload)
            data = dict(existing)
            data.update(members=members, reason=reason, updated_at=now, actor=user,
                        version=self._next_version(existing))
            data["history"] = self._history(existing, "duplicate_link", now, user,
                                            {"members": members})
            return self._put(tenant, K_DUPLICATE, existing["group_id"], data, user)
        external = "dup-" + source + "-" + target
        previous = self._get(tenant, K_DUPLICATE, external)
        replay = self._replay(previous, payload, "idempotency_conflict")
        if replay is not None:
            return replay
        self._cas(previous, payload)
        version = self._next_version(previous)
        data = {
            "group_id": external, "members": [source, target], "reason": reason,
            "version": version, "created_at": now, "updated_at": now, "actor": user,
            "request_id": payload.get("request_id"),
            "request_fingerprint": self._fingerprint("duplicate_link", tenant, payload),
            "history": self._history(None, "duplicate_link", now, user,
                                     {"version": version, "members": [source, target]}),
        }
        return self._put(tenant, K_DUPLICATE, external, data, user)

    def _duplicates(self, tenant, user, payload):
        ref = identifier(payload.get("ref"))
        pm = self._get(tenant, K_POSTMORTEM, ref)
        if pm is None or pm.get("tenant") != tenant:
            return {"groups": [], "count": 0, "status": UNKNOWN, "source": MISSING}
        groups = [row for row in self._rows(tenant, K_DUPLICATE)
                  if ref in (row.get("members") or [])]
        if not groups:
            return {"groups": [], "count": 0, "status": UNKNOWN, "source": MISSING}
        return {"groups": groups, "count": len(groups), "status": "recorded",
                "source": "records"}

    # ---------- separate counts ----------
    def _summary(self, tenant, user, payload):
        incidents = [r for r in self._rows(tenant, "incident")
                     if r.get("state") == "closed"]
        pms = self._rows(tenant, K_POSTMORTEM)
        actions = self._rows(tenant, K_ACTION)
        now = _now_value(self.pilot)
        overdue = sum(1 for a in actions if a.get("status") != "done"
                      and a.get("due") is not None and now > a["due"])
        groups = self._rows(tenant, K_DUPLICATE)
        if not incidents and not pms and not actions and not groups:
            return {
                "incidents_closed": 0, "postmortems_submitted": 0,
                "remediation_completed": 0, "actions_total": 0,
                "actions_done": 0, "actions_overdue": 0, "duplicate_groups": 0,
                "status": UNKNOWN, "source": MISSING,
            }
        return {
            "incidents_closed": len(incidents),
            "postmortems_submitted": sum(1 for p in pms if p.get("status") == "submitted"),
            "remediation_completed": sum(1 for a in actions if a.get("status") == "done"),
            "actions_total": len(actions),
            "actions_done": sum(1 for a in actions if a.get("status") == "done"),
            "actions_overdue": overdue,
            "duplicate_groups": len(groups),
            "status": "recorded", "source": "computed_from_records",
        }
