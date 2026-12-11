# -*- coding: utf-8 -*-
"""R4.4 ITSM 服务台单测：优先级/状态机/SLA/CSAT/类型/迁移/可见性。"""
import json
import os
import tempfile
import unittest

from service.db import Repo
from service.itsm import (ItsmError, ItsmService, STATUSES, priority_for,
                          work_minutes_between, add_work_minutes)
from datetime import datetime, timezone

TENANT = "hq"
BASE_TS = 1796522400.0  # 2026-12-06 02:00:00 UTC
CAL_24X7 = {"tz": "UTC", "days": [1, 2, 3, 4, 5, 6, 7],
            "windows": [["00:00", "24:00"]], "holidays": []}


class Clock:
    def __init__(self, now=BASE_TS):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, minutes):
        self.now += float(minutes) * 60


class FakeIAM:
    def __init__(self, perms=None):
        self.perms = perms or {}
        self.calls = []

    def perms_of(self, username):
        return list(self.perms.get(username, []))

    def audit(self, username, action, detail="", tenant="", module="",
              target="", ip="", level="info"):
        self.calls.append({"user": username, "action": action, "detail": detail,
                           "tenant": tenant, "module": module, "target": target})


class FakePlatform:
    def __init__(self, iam):
        self.iam = iam
        self.repo = None
        self.cmdb = None
        self.notify = None
        self.sre_pilot = None

    def sre_oncall_current(self, tenant):
        return {"now": BASE_TS, "primary": {"current": "oncaller"},
                "backup": {"current": "backup"}, "schedules": []}


def _perms():
    return {"root": ["*"], "agent": ["ext:read"], "member": ["ext:read"],
            "bob": ["ext:read"], "outsider": ["ext:read"],
            "alice": ["ext:read"], "oncaller": ["ext:read"]}


class ItsmTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo("sqlite:///" + os.path.join(self.tmp.name, "itsm.db"))
        self.iam = FakeIAM(_perms())
        self.clock = Clock()
        self.platform = FakePlatform(self.iam)
        self.svc = ItsmService(self.repo, iam=self.iam, platform=self.platform,
                               clock=self.clock)
        self.svc.save_sla(TENANT, "root", {
            "id": "sla-24x7", "name": "7x24", "response_min": 15,
            "resolve_min": 60, "calendar": CAL_24X7, "pause_on_pending": 1})

    def mk(self, user="bob", **overrides):
        payload = {
            "type": "incident", "title": "测试工单",
            "form_data": {"system": "pay", "impact_scope": "all"},
            "impact": "medium", "urgency": "medium", "sla_id": "sla-24x7",
            "reporter": "bob",
        }
        payload.update(overrides)
        return self.svc.create(TENANT, user, payload)


class PriorityTests(ItsmTestBase):
    def test_priority_matrix_16_combinations(self):
        expected = {
            ("low", "low"): "P4", ("low", "medium"): "P4",
            ("low", "high"): "P4", ("low", "critical"): "P3",
            ("medium", "low"): "P4", ("medium", "medium"): "P3",
            ("medium", "high"): "P3", ("medium", "critical"): "P2",
            ("high", "low"): "P4", ("high", "medium"): "P3",
            ("high", "high"): "P2", ("high", "critical"): "P1",
            ("critical", "low"): "P3", ("critical", "medium"): "P2",
            ("critical", "high"): "P1", ("critical", "critical"): "P1",
        }
        for (impact, urgency), priority in expected.items():
            self.assertEqual(priority_for(impact, urgency), priority,
                             "%s x %s" % (impact, urgency))

    def test_invalid_impact_rejected(self):
        with self.assertRaises(ItsmError):
            self.mk(impact="urgent")
        with self.assertRaises(ItsmError):
            self.mk(urgency="unknown")

    def test_creation_uses_server_priority_and_due(self):
        ticket = self.mk(impact="high", urgency="critical")
        self.assertEqual(ticket["priority"], "P1")
        self.assertNotEqual(ticket["response_due"], "")
        self.assertNotEqual(ticket["resolve_due"], "")
        self.assertLess(ticket["response_due"], ticket["resolve_due"])


class StateMachineTests(ItsmTestBase):
    def test_legal_transitions_and_reopen(self):
        ticket = self.mk()
        self.assertEqual(ticket["status"], "new")
        chain = ["assigned", "in_progress", "pending", "resolved", "closed"]
        for target in chain:
            ticket = self.svc.transition(TENANT, "bob", ticket["id"], target)
            self.assertEqual(ticket["status"], target)
        self.assertEqual(ticket["version"], 6)
        reopened = self.svc.transition(TENANT, "bob", ticket["id"], "in_progress")
        self.assertEqual(reopened["status"], "in_progress")
        self.assertEqual(reopened["resolved_at"], "")
        self.assertEqual(reopened["closed_at"], "")
        self.assertEqual(reopened["csat_score"], 0)

    def test_illegal_transitions_rejected(self):
        ticket = self.mk()
        for target in ("resolved", "pending", "closed"):
            with self.assertRaises(ItsmError) as ctx:
                self.svc.transition(TENANT, "bob", ticket["id"], target)
            self.assertEqual(ctx.exception.code, "invalid_transition")
        ticket = self.svc.transition(TENANT, "bob", ticket["id"], "assigned")
        with self.assertRaises(ItsmError):
            self.svc.transition(TENANT, "bob", ticket["id"], "resolved")
        with self.assertRaises(ItsmError):
            self.svc.transition(TENANT, "bob", ticket["id"], "not_a_status")

    def test_transition_writes_event(self):
        ticket = self.mk()
        self.svc.transition(TENANT, "bob", ticket["id"], "assigned")
        events = self.svc.detail(TENANT, "bob", ticket["id"])["events"]
        kinds = [event["kind"] for event in events]
        self.assertIn("created", kinds)
        self.assertIn("transition", kinds)
        self.assertTrue(any(event["meta"].get("to") == "assigned" for event in events))


class ResponseSlaTests(ItsmTestBase):
    def test_public_reply_sets_first_response_met(self):
        ticket = self.mk()
        self.clock.advance(10)
        self.svc.event(TENANT, "bob", ticket["id"], "reply", "已收到", "public")
        detail = self.svc.detail(TENANT, "bob", ticket["id"])
        self.assertNotEqual(detail["first_response_at"], "")
        self.assertEqual(detail["sla"]["response"]["state"], "met")

    def test_late_public_reply_is_breached(self):
        ticket = self.mk()
        self.clock.advance(20)
        self.svc.event(TENANT, "bob", ticket["id"], "reply", "迟到的回复", "public")
        detail = self.svc.detail(TENANT, "bob", ticket["id"])
        self.assertEqual(detail["sla"]["response"]["state"], "breached")

    def test_internal_note_is_not_first_response(self):
        ticket = self.mk()
        self.svc.event(TENANT, "bob", ticket["id"], "note", "内部备注", "internal")
        detail = self.svc.detail(TENANT, "bob", ticket["id"])
        self.assertEqual(detail["first_response_at"], "")
        self.assertNotEqual(detail["sla"]["response"]["state"], "met")

    def test_pending_does_not_pause_response(self):
        ticket = self.mk()
        self.clock.advance(10)
        detail = self.svc.transition(TENANT, "bob", ticket["id"], "assigned")
        before = detail["response_due"]
        self.clock.advance(10)
        detail = self.svc.transition(TENANT, "bob", ticket["id"], "in_progress")
        detail = self.svc.transition(TENANT, "bob", ticket["id"], "pending")
        self.assertEqual(detail["response_due"], before)
        self.assertEqual(detail["sla"]["response"]["state"], "breached")


class PendingPauseTests(ItsmTestBase):
    def test_pause_accumulates_and_extends_resolve_due(self):
        ticket = self.mk()
        created_due = ticket["resolve_due"]
        self.clock.advance(10)
        pending = self.svc.transition(TENANT, "bob", ticket["id"], "assigned")
        pending = self.svc.transition(TENANT, "bob", ticket["id"], "in_progress")
        pending = self.svc.transition(TENANT, "bob", ticket["id"], "pending")
        self.assertEqual(pending["sla"]["resolve"]["state"], "paused")
        self.clock.advance(20)
        paused_detail = self.svc.detail(TENANT, "bob", ticket["id"])
        self.assertEqual(paused_detail["sla"]["resolve"]["state"], "paused")
        resumed = self.svc.transition(TENANT, "bob", ticket["id"], "in_progress")
        self.assertEqual(resumed["pause_total"], 20)
        self.assertNotEqual(resumed["resolve_due"], created_due)
        self.assertIn("03:20:00", resumed["resolve_due"])
        self.assertEqual(resumed["sla"]["resolve"]["state"], "pending")

    def test_pause_total_accumulates_over_multiple_pauses(self):
        ticket = self.mk()
        self.svc.transition(TENANT, "bob", ticket["id"], "assigned")
        self.svc.transition(TENANT, "bob", ticket["id"], "in_progress")
        self.clock.advance(5)
        self.svc.transition(TENANT, "bob", ticket["id"], "pending")
        self.clock.advance(10)
        self.svc.transition(TENANT, "bob", ticket["id"], "in_progress")
        self.clock.advance(5)
        self.svc.transition(TENANT, "bob", ticket["id"], "pending")
        self.clock.advance(15)
        resumed = self.svc.transition(TENANT, "bob", ticket["id"], "in_progress")
        self.assertEqual(resumed["pause_total"], 25)


class TickTests(ItsmTestBase):
    def test_breach_events_are_idempotent(self):
        ticket = self.mk()
        self.clock.advance(120)
        first = self.svc.tick(TENANT)
        second = self.svc.tick(TENANT)
        self.assertEqual(first["breaches"], 2)
        self.assertEqual(second["breaches"], 0)
        rows = self.repo._q(
            "SELECT * FROM itsm_ticket_events WHERE tenant=? AND ticket_id=? "
            "AND kind='sla_breach'", (TENANT, ticket["id"]))
        self.assertEqual(len(rows), 2)
        metas = sorted(itsm_meta(row)["key"] for row in rows)
        self.assertEqual(metas, ["sla:resolve", "sla:response"])

    def test_resolved_auto_closed_after_72h(self):
        ticket = self.mk()
        for target in ("assigned", "in_progress", "resolved"):
            self.svc.transition(TENANT, "bob", ticket["id"], target)
        self.clock.advance(73 * 60)
        result = self.svc.tick(TENANT)
        self.assertEqual(result["closed"], 1)
        detail = self.svc.detail(TENANT, "bob", ticket["id"])
        self.assertEqual(detail["status"], "closed")
        self.assertNotEqual(detail["closed_at"], "")

    def test_auto_close_zero_disables(self):
        ticket = self.mk()
        for target in ("assigned", "in_progress", "resolved"):
            self.svc.transition(TENANT, "bob", ticket["id"], target)
        self.repo.set_config("itsm", "itsm_auto_close_hours", "0")
        self.clock.advance(200 * 60)
        result = self.svc.tick(TENANT)
        self.assertEqual(result["closed"], 0)
        detail = self.svc.detail(TENANT, "bob", ticket["id"])
        self.assertEqual(detail["status"], "resolved")


def itsm_meta(row):
    import json
    return json.loads(row.get("meta") or "{}")


class CsatTests(ItsmTestBase):
    def _closed(self, reporter="bob"):
        ticket = self.mk(reporter=reporter)
        for target in ("assigned", "in_progress", "resolved", "closed"):
            self.svc.transition(TENANT, "bob", ticket["id"], target)
        return ticket

    def test_csat_once_and_reporter_only(self):
        ticket = self._closed()
        with self.assertRaises(ItsmError) as ctx:
            self.svc.csat(TENANT, "outsider", ticket["id"], 5)
        self.assertEqual(ctx.exception.status, 403)
        self.svc.csat(TENANT, "bob", ticket["id"], 5, "很好")
        with self.assertRaises(ItsmError) as ctx:
            self.svc.csat(TENANT, "bob", ticket["id"], 4)
        self.assertEqual(ctx.exception.code, "csat_exists")

    def test_csat_requires_closed(self):
        ticket = self.mk()
        with self.assertRaises(ItsmError) as ctx:
            self.svc.csat(TENANT, "bob", ticket["id"], 5)
        self.assertEqual(ctx.exception.code, "csat_not_closed")

    def test_admin_can_csat_and_invalid_score_rejected(self):
        ticket = self._closed()
        with self.assertRaises(ItsmError):
            self.svc.csat(TENANT, "root", ticket["id"], 6)
        saved = self.svc.csat(TENANT, "root", ticket["id"], 4)
        self.assertEqual(saved["csat_score"], 4)


class TypeFieldTests(ItsmTestBase):
    def test_required_fields_per_type(self):
        with self.assertRaises(ItsmError) as ctx:
            self.mk(type="incident", form_data={"system": "pay"})
        self.assertEqual(ctx.exception.code, "field_required")
        with self.assertRaises(ItsmError):
            self.mk(type="request", form_data={"system": "pay"})
        with self.assertRaises(ItsmError):
            self.mk(type="change", form_data={"change_window": "今晚"})
        with self.assertRaises(ItsmError):
            self.mk(type="problem", form_data={})
        with self.assertRaises(ItsmError):
            self.mk(type="unknown")

    def test_valid_form_data_accepted(self):
        self.assertEqual(self.mk(type="request",
                                 form_data={"catalog_item": "VPN"})["type"], "request")
        self.assertEqual(self.mk(type="change", form_data={
            "change_window": "22:00-23:00", "rollback_plan": "回滚",
            "risk_level": "low"})["type"], "change")
        self.assertEqual(self.mk(type="problem", form_data={
            "affected_services": ["pay", "order"]})["type"], "problem")


class MigrationTests(unittest.TestCase):
    def test_legacy_migration_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo("sqlite:///" + os.path.join(tmp, "legacy.db"))
            iam = FakeIAM(_perms())
            clock = Clock()
            base = BASE_TS
            legacy = [
                ("TK-L1", "待处理", "紧急", "alice"),
                ("TK-L2", "处理中", "严重", "bob"),
                ("TK-L3", "已恢复", "一般", "alice"),
                ("TK-L4", "已关闭", "提示", "bob"),
            ]
            for index, (ticket_id, status, level, owner) in enumerate(legacy):
                repo.save_ticket({
                    "id": ticket_id, "tenant": TENANT,
                    "title": "历史工单 %d" % index, "system": "sys%d" % index,
                    "level": level, "owner": owner, "status": status,
                    "created": base + index * 60, "updated": base + index * 60,
                    "alert_id": "ALT-%d" % index,
                    "history": [{"time": "2026-12-06 10:00",
                                 "action": "创建工单", "by": owner}],
                })
            svc = ItsmService(repo, iam=iam, clock=clock)
            rows = repo._q("SELECT * FROM itsm_tickets WHERE tenant=?", (TENANT,))
            self.assertEqual(len(rows), 4)
            by_id = {row["id"]: row for row in rows}
            self.assertEqual(by_id["TK-L1"]["status"], "new")
            self.assertEqual(by_id["TK-L2"]["status"], "in_progress")
            self.assertEqual(by_id["TK-L3"]["status"], "pending")
            self.assertEqual(by_id["TK-L4"]["status"], "closed")
            self.assertEqual(by_id["TK-L1"]["priority"], "P1")
            self.assertEqual(by_id["TK-L2"]["priority"], "P2")
            self.assertEqual(by_id["TK-L3"]["priority"], "P3")
            self.assertEqual(by_id["TK-L4"]["priority"], "P4")
            self.assertEqual(by_id["TK-L1"]["assignee"], "alice")
            self.assertEqual(by_id["TK-L1"]["source"], "legacy")
            self.assertEqual(by_id["TK-L1"]["code"], "ITSM-LEGACY-TK-L1")
            self.assertEqual(by_id["TK-L1"]["alert_id"], "ALT-0")
            self.assertEqual(json.loads(by_id["TK-L1"]["form_data"])["system"], "sys0")
            events = repo._q(
                "SELECT * FROM itsm_ticket_events WHERE tenant=? AND kind='legacy'",
                (TENANT,))
            self.assertEqual(len(events), 4)
            svc._ensured = False
            svc.ensure()
            self.assertEqual(len(repo._q("SELECT * FROM itsm_tickets")), 4)
            again = ItsmService(repo, iam=iam, clock=clock)
            self.assertEqual(len(repo._q("SELECT * FROM itsm_tickets")), 4)
            self.assertEqual(len(repo._q(
                "SELECT * FROM itsm_ticket_events WHERE kind='legacy'")), 4)


class TenantAndVisibilityTests(ItsmTestBase):
    def test_tenant_isolation(self):
        ticket = self.mk()
        other = self.svc.create("t2", "root", {
            "type": "incident", "title": "其他租户",
            "form_data": {"system": "s", "impact_scope": "a"},
            "reporter": "root"})
        self.assertEqual(self.svc.list("t2", "root")["total"], 1)
        self.assertEqual(self.svc.stats("t2", "root")["total"], 1)
        with self.assertRaises(ItsmError) as ctx:
            self.svc.detail("t2", "root", ticket["id"])
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(self.svc.detail(TENANT, "root", ticket["id"])["id"],
                         ticket["id"])
        self.assertNotEqual(other["id"], ticket["id"])

    def test_visibility_scope(self):
        self.svc.save_queue(TENANT, "root", {
            "id": "q-ops", "name": "运维队列",
            "members": ["agent", "member"], "services": ["pay"]})
        ticket = self.mk(queue_id="q-ops")
        self.assertEqual(self.svc.detail(TENANT, "root", ticket["id"])["id"],
                         ticket["id"])
        self.assertEqual(self.svc.detail(TENANT, "agent", ticket["id"])["id"],
                         ticket["id"])
        self.assertEqual(self.svc.detail(TENANT, "member", ticket["id"])["id"],
                         ticket["id"])
        with self.assertRaises(ItsmError) as ctx:
            self.svc.detail(TENANT, "outsider", ticket["id"])
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(self.svc.list(TENANT, "outsider")["total"], 0)
        self.assertEqual(self.svc.list(TENANT, "bob")["total"], 1)
        self.assertEqual(self.svc.list(TENANT, "agent")["total"], 1)

    def test_assignee_can_view(self):
        ticket = self.mk(assignee="alice")
        self.assertEqual(self.svc.detail(TENANT, "alice", ticket["id"])["id"],
                         ticket["id"])


class AlertAndAssignTests(ItsmTestBase):
    def test_from_alert_priority_mapping_and_idempotency(self):
        expected = {"紧急": "P1", "严重": "P2", "一般": "P3", "提示": "P4"}
        ids = {}
        for index, (level, priority) in enumerate(expected.items()):
            result = self.svc.from_alert(TENANT, "bob", {
                "alert_id": "ALT-%d" % index, "title": "告警 %s" % level,
                "level": level, "system": "pay",
                "ci_id": "ci-pay" if index == 0 else ""})
            self.assertTrue(result["created"])
            self.assertEqual(result["priority"], priority)
            self.assertEqual(result["ticket"]["priority"], priority)
            ids[level] = result["ticket_id"]
        again = self.svc.from_alert(TENANT, "bob", {
            "alert_id": "ALT-0", "title": "重复告警", "level": "紧急",
            "system": "pay"})
        self.assertFalse(again["created"])
        self.assertEqual(again["ticket_id"], ids["紧急"])
        self.assertEqual(self.svc.list(TENANT, "bob")["total"], 4)
        first = self.svc.detail(TENANT, "bob", ids["紧急"])
        self.assertEqual(len(first["links"]), 1)
        self.assertEqual(first["links"][0]["ref_type"], "ci")
        self.assertEqual(first["links"][0]["ref_id"], "ci-pay")

    def test_assign_user_auto_oncall(self):
        self.svc.save_queue(TENANT, "root", {
            "id": "q-ops", "name": "运维队列", "members": ["a", "b"]})
        first = self.mk(queue_id="q-ops")
        second = self.mk(queue_id="q-ops")
        third = self.mk(queue_id="q-ops")
        assigned = self.svc.assign(TENANT, "root", first["id"], assignee="a")
        self.assertEqual(assigned["assignee"], "a")
        self.assertEqual(assigned["status"], "assigned")
        auto = self.svc.assign(TENANT, "root", second["id"], mode="auto")
        self.assertEqual(auto["assignee"], "b")
        oncall = self.svc.assign(TENANT, "root", third["id"], mode="oncall")
        self.assertEqual(oncall["assignee"], "oncaller")
        with self.assertRaises(ItsmError):
            self.svc.assign(TENANT, "root", first["id"], mode="user")


class ConfigAndKnowledgeTests(ItsmTestBase):
    def test_meta_contract(self):
        self.svc.save_queue(TENANT, "root", {"id": "q1", "name": "队列1",
                                            "members": ["agent"]})
        meta = self.svc.meta(TENANT, "root")
        self.assertEqual(len(meta["types"]), 4)
        self.assertEqual(tuple(meta["statuses"]), STATUSES)
        self.assertEqual(len(meta["priorities"]), 4)
        self.assertEqual(meta["oncall"]["primary"]["current"], "oncaller")
        self.assertEqual(len(meta["queues"]), 1)
        self.assertEqual(len(meta["slas"]), 1)
        self.assertEqual(meta["ci"], [])

    def test_queue_and_sla_save_validation(self):
        queue = self.svc.save_queue(TENANT, "root", {
            "id": "q1", "name": "队列1", "members": "agent, member"})
        self.assertEqual(queue["members"], ["agent", "member"])
        self.assertEqual(self.svc.queues(TENANT)[0]["id"], "q1")
        with self.assertRaises(ItsmError):
            self.svc.save_queue(TENANT, "root", {"id": "q2", "name": "",
                                                "members": []})
        with self.assertRaises(ItsmError):
            self.svc.save_queue(TENANT, "root", {"id": "q2", "name": "q",
                                                "assign_strategy": "nope"})
        with self.assertRaises(ItsmError):
            self.svc.save_sla(TENANT, "root", {"name": "bad", "response_min": -1})
        saved = self.svc.save_sla(TENANT, "root", {
            "id": "sla-x", "name": "自定义", "response_min": 10,
            "resolve_min": 120, "calendar": CAL_24X7, "pause_on_pending": 0})
        self.assertEqual(saved["response_min"], 10)
        self.assertEqual(saved["calendar"]["tz"], "UTC")
        self.assertEqual(sorted(item["id"] for item in self.svc.sla_list(TENANT)),
                         ["sla-24x7", "sla-x"])

    def test_kb_draft_and_suggest_without_knowledge(self):
        ticket = self.mk()
        draft = self.svc.kb_draft(TENANT, "bob", {
            "ticket_id": ticket["id"], "title": "支付超时处置",
            "body": "重启网关", "tags": ["pay"]})
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["tags"], ["pay"])
        self.assertEqual(len(self.repo._q(
            "SELECT * FROM itsm_kb_drafts WHERE tenant=?", (TENANT,))), 1)
        result = self.svc.kb_suggest(TENANT, "bob", {"ticket_id": ticket["id"]})
        self.assertEqual(result["status"], "missing")
        self.assertEqual(result["recommendations"], [])

    def test_my_cards(self):
        ticket = self.mk(assignee="alice")
        mine = self.svc.my(TENANT, "alice")
        self.assertEqual(mine["counts"]["todo"], 1)
        self.assertEqual(mine["counts"]["handling"], 1)
        self.assertEqual(self.svc.my(TENANT, "bob")["counts"]["reported"], 1)
        self.assertEqual(self.svc.my(TENANT, "bob")["counts"]["todo"], 0)
        self.assertEqual(ticket["assignee"], "alice")


class CalendarTests(unittest.TestCase):
    def test_work_minutes_skip_nights_and_weekends(self):
        cal = {"tz": "UTC", "days": [1, 2, 3, 4, 5],
               "windows": [["09:00", "18:00"]], "holidays": []}
        friday_evening = datetime(2026, 12, 4, 17, 0, tzinfo=timezone.utc)
        due = add_work_minutes(friday_evening, 120, cal)
        self.assertEqual(due, datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc))
        spent = work_minutes_between(friday_evening, due, cal)
        self.assertEqual(spent, 120)


if __name__ == "__main__":
    unittest.main()
