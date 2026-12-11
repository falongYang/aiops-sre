# -*- coding: utf-8 -*-
"""R4.3 SRE 可靠性扩展：矩阵、升级、只读聚合与复盘引用不变量。"""
import tempfile
import unittest

from service.db import Repo
from service.ext import PlatformService
from service.sre_catalog import CatalogError
from service.sre_ext import API_PREFIX, GET_ROUTES, POST_ROUTES, SREExtService


class RecordingNotifier:
    """只记录站内信载荷，不触碰真实通知渠道。"""

    def __init__(self):
        self.alerts = []

    def on_alert(self, tenant, alerts):
        self.alerts.extend(alerts)
        return len(alerts)


class SREExtTests(unittest.TestCase):
    def setUp(self):
        self.now = 1796400000
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.url = "sqlite:///" + self.tmp.name + "/sre_ext.db"
        self.repo = Repo(self.url)
        self.addCleanup(self._close)
        self.platform = PlatformService(self.repo, None)
        self.pilot = self.platform.sre_pilot
        self.notifier = RecordingNotifier()
        self.service = SREExtService(
            platform=self.platform, notifier=self.notifier,
            clock=lambda: self.now)
        self.service.ensure()

    def _close(self):
        try:
            self.repo.conn.close()
        except Exception:
            pass

    def reopen(self):
        self.repo.conn.close()
        self.repo = Repo(self.url)
        self.platform = PlatformService(self.repo, None)
        self.pilot = self.platform.sre_pilot
        self.service = SREExtService(
            platform=self.platform, notifier=self.notifier,
            clock=lambda: self.now)
        self.service.ensure()

    def add_service(self, code, **values):
        payload = {"service": code, "name": code, "owner": "sre",
                   "primary": "alice", "backup": "lead"}
        payload.update(values)
        return self.pilot.handle("POST", "services", "hq", "tester", payload)

    def make_policy(self, service="checkout", steps=None, **values):
        steps = steps or [
            {"after_min": 0, "role": "运维值班员", "channel": "sms"},
            {"after_min": 10, "role": "租户管理员", "channel": "phone"},
            {"after_min": 25, "role": "租户管理员", "channel": "chat"},
        ]
        payload = {"name": "默认升级", "service_code": service,
                   "steps": steps, "ack_timeout_min": 15,
                   "repeat_min": 30}
        payload.update(values)
        return self.service.save_policy("hq", payload, "tester")

    def test_default_matrix_covers_sixteen_cells_and_times(self):
        matrix = self.service.severity_matrix("hq")
        self.assertEqual(matrix["count"], 16)
        self.assertEqual(matrix["source"], "default")
        self.assertEqual(matrix["impacts"],
                         ["low", "medium", "high", "critical"])
        self.assertEqual(matrix["urgencies"],
                         ["low", "medium", "high", "critical"])
        expected = {
            ("low", "low"): "SEV4", ("low", "medium"): "SEV4",
            ("low", "high"): "SEV3", ("low", "critical"): "SEV3",
            ("medium", "low"): "SEV4", ("medium", "medium"): "SEV3",
            ("medium", "high"): "SEV3", ("medium", "critical"): "SEV2",
            ("high", "low"): "SEV3", ("high", "medium"): "SEV3",
            ("high", "high"): "SEV2", ("high", "critical"): "SEV1",
            ("critical", "low"): "SEV3", ("critical", "medium"): "SEV2",
            ("critical", "high"): "SEV1", ("critical", "critical"): "SEV1",
        }
        self.assertEqual(len(matrix["matrix"]), 16)
        for impact, row in matrix["grid"].items():
            for urgency, severity in row.items():
                self.assertEqual(severity, expected[(impact, urgency)])
        definitions = {item["severity"]: item for item in matrix["severities"]}
        self.assertEqual(
            (definitions["SEV1"]["response_min"],
             definitions["SEV1"]["announce_min"]), (5, 15))
        self.assertEqual(
            (definitions["SEV2"]["response_min"],
             definitions["SEV2"]["announce_min"]), (15, 30))
        self.assertEqual(
            (definitions["SEV3"]["response_min"],
             definitions["SEV3"]["announce_min"]), (60, 120))
        self.assertEqual(
            (definitions["SEV4"]["response_min"],
             definitions["SEV4"]["announce_min"]), (240, 540))
        self.assertEqual(definitions["SEV4"]["announce_mode"], "next_day_09:00")
        self.assertEqual(definitions["SEV1"]["announce_mode"], "relative")
        self.assertIn("运维值班员", definitions["SEV3"]["notify_roles"])

    def test_classify_and_invalid_enums(self):
        sev1 = self.service.classify("hq", "high", "critical")
        self.assertEqual(sev1["severity"], "SEV1")
        self.assertEqual((sev1["response_min"], sev1["announce_min"]), (5, 15))
        self.assertEqual(sev1["policy"], "default")
        sev4 = self.service.classify("hq", "low", "low")
        self.assertEqual(sev4["severity"], "SEV4")
        self.assertEqual(sev4["announce_mode"], "next_day_09:00")
        for impact, urgency in (("urgent", "high"), ("high", "urgent"),
                                ("", "high"), (None, "high")):
            with self.assertRaises(ValueError):
                self.service.classify("hq", impact, urgency)
        code, payload = self.service.api_post(
            "hq", "tester", API_PREFIX + "severity/classify",
            {"impact": "low", "urgency": "high"})
        self.assertEqual(code, 200)
        self.assertEqual(payload["severity"], "SEV3")

    def test_severity_policy_override_is_persisted_and_isolated(self):
        saved = self.service.save_severity_policy("hq", {
            "matrix": [{"impact": "low", "urgency": "low", "enabled": False}],
            "severities": [{"severity": "SEV4", "response_min": 300,
                            "announce_min": 600,
                            "notify_roles": ["运维值班员"]}],
        }, "tester")
        self.assertEqual(saved["source"], "tenant_overrides")
        self.assertEqual(saved["grid"]["low"]["low"], "SEV4")
        sev4 = [item for item in saved["severities"]
                if item["severity"] == "SEV4"][0]
        self.assertEqual((sev4["response_min"], sev4["announce_min"]),
                         (300, 600))
        cell = [item for item in saved["matrix"]
                if item["impact"] == "low" and item["urgency"] == "low"][0]
        self.assertFalse(cell["enabled"])
        self.assertEqual(cell["source"], "tenant")
        hq = self.service.classify("hq", "low", "low")
        self.assertEqual(hq["policy"], "tenant")
        self.assertEqual(hq["definition"]["response_min"], 300)
        other = self.service.severity_matrix("other")
        self.assertEqual(other["source"], "default")
        other_sev4 = [item for item in other["severities"]
                      if item["severity"] == "SEV4"][0]
        self.assertEqual((other_sev4["response_min"],
                          other_sev4["announce_min"]), (240, 540))
        self.reopen()
        persisted = self.service.severity_matrix("hq")
        self.assertEqual(persisted["source"], "tenant_overrides")
        persisted_sev4 = [item for item in persisted["severities"]
                          if item["severity"] == "SEV4"][0]
        self.assertEqual((persisted_sev4["response_min"],
                          persisted_sev4["announce_min"]), (300, 600))

    def test_severity_policy_rejects_invalid_values(self):
        cases = [
            {"matrix": [{"impact": "urgent", "urgency": "high"}]},
            {"matrix": [{"impact": "high", "urgency": "high",
                         "severity": "SEV5"}]},
            {"matrix": [{"impact": "low", "urgency": "low",
                         "response_min": 10, "announce_min": 5}]},
            {"severities": [{"severity": "SEV1", "response_min": 60,
                             "announce_min": 120}]},
            {"severities": [{"severity": "SEV4", "response_min": 600,
                             "announce_min": 500}]},
            {"matrix": [{"impact": "low", "urgency": "low",
                         "notify_roles": ["不存在角色"]}]},
            {"matrix": [{"impact": "low", "urgency": "low",
                         "severity": "SEV1"}]},
        ]
        for payload in cases:
            with self.assertRaises(ValueError):
                self.service.save_severity_policy("hq", payload, "tester")
        self.assertEqual(
            self.service.severity_matrix("hq")["source"], "default")
        self.assertEqual(
            self.repo._q("SELECT * FROM sre_severity_policy"), [])

    def test_escalation_policy_validation_and_service_filter(self):
        first = self.make_policy("checkout")
        self.assertEqual(first["name"], "默认升级")
        self.assertEqual([step["after_min"] for step in first["steps"]],
                         [0, 10, 25])
        second = self.service.save_policy("hq", {
            "name": "全局策略", "service_code": "",
            "steps": [{"after_min": 0, "role": "运维值班员",
                       "channel": "sms"}],
        }, "tester")
        self.assertEqual(self.service.escalation_policies("hq")["count"], 2)
        filtered = self.service.escalation_policies(
            "hq", {"service": "checkout"})
        self.assertEqual(filtered["count"], 1)
        self.assertEqual(filtered["policies"][0]["id"], first["id"])
        self.assertNotEqual(first["id"], second["id"])
        bad = [
            {"name": "空步骤", "steps": []},
            {"name": "不递增", "steps": [
                {"after_min": 10, "role": "运维值班员", "channel": "sms"},
                {"after_min": 10, "role": "运维值班员", "channel": "sms"}]},
            {"name": "负数", "steps": [
                {"after_min": -1, "role": "运维值班员", "channel": "sms"}]},
            {"name": "角色不存在", "steps": [
                {"after_min": 0, "role": "不存在角色", "channel": "sms"}]},
            {"name": "缺渠道", "steps": [
                {"after_min": 0, "role": "运维值班员", "channel": ""}]},
            {"name": "", "steps": [
                {"after_min": 0, "role": "运维值班员", "channel": "sms"}]},
        ]
        for payload in bad:
            with self.assertRaises(ValueError):
                self.service.save_policy("hq", payload, "tester")
        with self.assertRaises(ValueError):
            self.service.save_policy("hq", [], "tester")

    def test_escalation_preview_timeline_without_persisting(self):
        policy = self.make_policy("checkout")
        preview = self.service.preview("hq", {
            "policy_id": policy["id"], "start": self.now})
        self.assertFalse(preview["persisted"])
        self.assertEqual(preview["policy_id"], policy["id"])
        self.assertEqual([step["after_min"] for step in preview["steps"]],
                         [0, 10, 25])
        self.assertEqual(preview["steps"][1]["due_ts"], self.now + 600)
        self.assertEqual(preview["steps"][2]["due_ts"], self.now + 1500)
        self.assertEqual(preview["steps"][1]["ack_deadline_ts"],
                         self.now + 600 + 900)
        self.assertEqual(
            self.repo._q("SELECT * FROM sre_escalation_state"), [])
        self.assertEqual(
            self.service.escalation_policies("hq")["count"], 1)
        with self.assertRaises(CatalogError) as ctx:
            self.service.preview("hq", {"policy_id": "esc-missing"})
        self.assertEqual(ctx.exception.code, "policy_not_found")
        self.assertEqual(ctx.exception.status, 404)

    def test_tick_advances_steps_delivers_and_is_idempotent(self):
        policy = self.make_policy("checkout")
        started = self.service.start_escalation(
            "hq", "inc-1", policy_id=policy["id"])
        self.assertEqual(started["current_step"], 0)
        self.assertEqual(started["next_due_ts"], self.now)
        first = self.service.tick("hq")
        self.assertEqual((first["advanced"], first["delivered"]), (1, 1))
        self.assertEqual(first["states"][0]["current_step"], 1)
        self.assertEqual(first["states"][0]["attempts"], 1)
        self.assertEqual(
            first["states"][0]["delivery"]["alert"]["dedup_key"],
            "inc-1:0:1")
        self.assertEqual(len(self.notifier.alerts), 1)
        again = self.service.tick("hq")
        self.assertEqual(again["advanced"], 0)
        self.assertEqual(len(self.notifier.alerts), 1)
        self.now += 600
        second = self.service.tick("hq")
        self.assertEqual(second["states"][0]["current_step"], 2)
        self.assertEqual(second["states"][0]["attempts"], 2)
        self.now += 900
        third = self.service.tick("hq")
        self.assertEqual(third["states"][0]["current_step"], 3)
        self.assertEqual(third["states"][0]["attempts"], 3)
        self.now += 1800
        fourth = self.service.tick("hq")
        self.assertEqual(fourth["states"][0]["current_step"], 3)
        self.assertEqual(fourth["states"][0]["attempts"], 4)
        self.assertEqual(fourth["states"][0]["status"], "pending")
        self.assertEqual(
            fourth["states"][0]["delivery"]["alert"]["dedup_key"],
            "inc-1:2:4")
        self.assertEqual(len(self.notifier.alerts), 4)
        stored = self.service._policy("hq", policy["id"])
        fresh = self.service._deliver("hq", "inc-1", stored, 0, 99,
                                      "SEV1", "checkout")
        duplicate = self.service._deliver("hq", "inc-1", stored, 0, 99,
                                          "SEV1", "checkout")
        self.assertFalse(fresh["duplicate"])
        self.assertTrue(duplicate["duplicate"])
        self.reopen()
        persisted = self.service.get_escalation_state("hq", "inc-1")
        self.assertEqual(persisted["current_step"], 3)
        self.assertEqual(persisted["attempts"], 4)
        self.assertEqual(persisted["status"], "pending")

    def test_tick_resolves_closed_incident_without_notifying(self):
        policy = self.make_policy("checkout", steps=[
            {"after_min": 0, "role": "运维值班员", "channel": "sms"}])
        self.service.start_escalation(
            "hq", "inc-closed", policy_id=policy["id"])
        self.pilot.put("hq", "incident", "inc-closed", {
            "ref": "inc-closed", "code": "checkout", "state": "closed",
            "severity": "SEV1"}, "tester")
        result = self.service.tick("hq")
        self.assertEqual(result["advanced"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["states"][0]["status"], "resolved")
        self.assertEqual(result["states"][0]["delivery"]["result"],
                         "incident_closed")
        self.assertEqual(len(self.notifier.alerts), 0)
        state = self.service.get_escalation_state("hq", "inc-closed")
        self.assertEqual(state["status"], "resolved")
        self.assertEqual(state["next_due"], "")

    def test_ack_stops_escalation_and_enforces_oncall(self):
        self.add_service("checkout", primary="alice", backup="lead")
        policy = self.make_policy("checkout")
        self.service.start_escalation(
            "hq", "inc-ack", policy_id=policy["id"])
        self.service.tick("hq")
        with self.assertRaises(CatalogError) as ctx:
            self.service.ack("hq", "inc-ack",
                             {"user": "bob", "roles": ["运维值班员"]})
        self.assertEqual(ctx.exception.code, "forbidden")
        self.assertEqual(ctx.exception.status, 403)
        acked = self.service.ack("hq", "inc-ack", {"user": "alice"})
        self.assertEqual(acked["status"], "acked")
        self.assertEqual(acked["authorization"], "oncall")
        self.assertTrue(acked["stopped"])
        replay = self.service.ack("hq", "inc-ack", {"user": "alice"})
        self.assertTrue(replay["replayed"])
        self.now += 600
        self.assertEqual(self.service.tick("hq")["advanced"], 0)
        state = self.service.get_escalation_state("hq", "inc-ack")
        self.assertEqual(state["status"], "acked")
        self.assertEqual(state["next_due"], "")
        with self.assertRaises(CatalogError) as ctx:
            self.service.ack("hq", "inc-missing", {"user": "alice"})
        self.assertEqual(ctx.exception.status, 404)

    def test_catalog_overview_is_read_only(self):
        self.add_service("db")
        self.add_service("checkout", owner="", cmdb_ref="ci-42",
                         dependencies=["db"], labels={"tier": "1"})
        overview = self.service.catalog_overview("hq")
        self.assertEqual(overview["count"], 2)
        rows = {row["code"]: row for row in overview["services"]}
        self.assertEqual(rows["db"]["owner_state"], "assigned")
        self.assertEqual(rows["checkout"]["owner_state"], "missing")
        self.assertEqual(rows["checkout"]["cmdb_url"],
                         "/cmdb-console?ci=ci-42")
        self.assertEqual(rows["checkout"]["dependency_details"],
                         [{"code": "db", "name": "db"}])
        self.assertEqual(rows["checkout"]["labels"], {"tier": "1"})
        self.assertEqual(
            self.repo._q("SELECT * FROM sre_severity_policy"), [])
        self.assertEqual(
            self.repo._q("SELECT * FROM sre_escalation_policy"), [])
        self.assertEqual(
            self.repo._q("SELECT * FROM sre_escalation_state"), [])

    def test_slo_cards_aggregate_budget_burn_and_quality(self):
        self.add_service("checkout")
        self.add_service("quiet")

        def status(tenant, service, now):
            if service["code"] != "checkout":
                return {"slos": {}}
            return {"release": "r1", "slos": {
                "availability": {
                    "target": 99.9, "actual": 99.5, "remaining": 0.02,
                    "quality": "fresh", "budget_events": 100,
                    "bad_events": 10, "severity": "warning",
                    "windows": {"1h": {"burn": 7}}},
                "latency": {
                    "target": 200, "actual": 250, "remaining": 0,
                    "quality": "fresh", "budget_events": 50,
                    "bad_events": 5, "severity": "critical",
                    "windows": {"5m": {"burn": 1}}},
            }}

        self.pilot.status = status
        result = self.service.slo_cards("hq")
        self.assertEqual(result["summary"], {
            "services": 2, "slos": 2, "at_risk": 1,
            "breached": 1, "unknown": 0})
        cards = {card["service"]: card for card in result["cards"]}
        checkout = cards["checkout"]
        self.assertTrue(checkout["risk"])
        self.assertEqual(checkout["quality"], "fresh")
        self.assertEqual(checkout["release"], "r1")
        items = {item["sli"]: item for item in checkout["slos"]}
        self.assertEqual(items["availability"]["state"], "at_risk")
        self.assertEqual(items["availability"]["burn_rate"], 7)
        self.assertEqual(items["latency"]["state"], "breached")
        quiet = cards["quiet"]
        self.assertFalse(quiet["risk"])
        self.assertEqual(quiet["quality"], "unknown")
        self.assertEqual(quiet["slos"], [])

    def test_postmortem_templates_and_reference_idempotency(self):
        empty = self.service.postmortem_templates("hq")
        self.assertEqual(empty["count"], 0)
        self.assertEqual(empty["status"], "unknown")
        self.assertEqual(
            [section["key"] for section in empty["default_sections"]],
            ["impact", "root_cause", "recovery", "improvement"])
        ticket = {"id": "T-1", "title": "数据库故障",
                  "impact": "全站不可用", "root_cause": "连接池耗尽",
                  "resolution": "扩容连接池", "improvement": "增加连接池监控"}
        first = self.service.from_ticket("hq", {
            "ticket_ref": "T-1", "ticket": ticket}, "tester")
        self.assertFalse(first["replayed"])
        self.assertEqual(first["source"], "ticket")
        self.assertTrue(first["reference"].startswith("pm-ticket-"))
        self.assertEqual(
            first["postmortem"]["fields"]["root_cause"]["value"],
            "连接池耗尽")
        second = self.service.from_ticket("hq", {
            "ticket_ref": "T-1", "ticket": ticket}, "tester")
        self.assertTrue(second["replayed"])
        self.assertEqual(second["reference"], first["reference"])
        self.assertEqual(
            self.pilot.get("hq", "postmortem", first["reference"])
            ["ticket_ref"], "T-1")
        listed = self.service.postmortem_templates("hq")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["templates"][0]["template"], "default")
        self.assertEqual(listed["status"], "recorded")
        self.pilot.put("hq", "incident", "inc-closed", {
            "ref": "inc-closed", "code": "checkout", "name": "支付故障",
            "state": "closed", "severity": "SEV1",
            "postmortem": {"impact": "支付不可用",
                           "root_cause": "数据库主从切换",
                           "recovery": "切换主库", "improvement": "补充演练"},
        }, "tester")
        third = self.service.from_ticket(
            "hq", {"incident_ref": "inc-closed"}, "tester")
        self.assertFalse(third["replayed"])
        self.assertEqual(third["source"], "incident")
        self.assertEqual(third["reference"], "pm-inc-closed")
        self.assertEqual(
            third["postmortem"]["fields"]["impact"]["value"], "支付不可用")
        fourth = self.service.from_ticket(
            "hq", {"incident_ref": "inc-closed"}, "tester")
        self.assertTrue(fourth["replayed"])
        self.assertEqual(fourth["reference"], third["reference"])
        with self.assertRaises(CatalogError) as ctx:
            self.service.from_ticket("hq", {
                "ticket_ref": "T-9", "template": "nope",
                "ticket": {"id": "T-9", "title": "x"}}, "tester")
        self.assertEqual(ctx.exception.code, "template_not_found")

    def test_workbench_cards_include_p1_pending_and_slo_risk(self):
        self.add_service("checkout")
        self.pilot.status = lambda tenant, service, now: {
            "slos": {"availability": {
                "target": 99.9, "actual": 99.0, "remaining": 0,
                "quality": "fresh", "windows": {"5m": {"burn": 20}},
                "budget_events": 10, "bad_events": 10,
                "severity": "critical"}}}
        policy = self.make_policy("checkout", steps=[
            {"after_min": 10, "role": "运维值班员", "channel": "sms"}])
        self.service.start_escalation(
            "hq", "inc-p1", policy_id=policy["id"])
        self.pilot.put("hq", "incident", "inc-p1", {
            "ref": "inc-p1", "code": "checkout", "name": "全站故障",
            "state": "active", "severity": "SEV1",
            "opened_at": self.now - 120}, "tester")
        self.now += 700
        result = self.service.workbench_cards("hq")
        self.assertEqual(result["summary"], {
            "p1_incidents": 1, "pending_escalations": 1,
            "slo_risks": 1})
        self.assertEqual(result["p1_incidents"][0]["ref"], "inc-p1")
        self.assertEqual(result["p1_incidents"][0]["age_seconds"], 820)
        escalation = result["pending_escalations"][0]
        self.assertTrue(escalation["overdue"])
        self.assertEqual(escalation["step"], 1)
        self.assertEqual(escalation["role"], "运维值班员")
        self.assertGreaterEqual(escalation["overdue_seconds"], 100)
        self.assertEqual(result["slo_risks"][0]["service"], "checkout")
        self.assertEqual(
            result["slo_risks"][0]["risk_slos"][0]["sli"], "availability")

    def test_unified_routes_and_unknown_paths(self):
        self.assertEqual(len(GET_ROUTES), 6)
        self.assertEqual(len(POST_ROUTES), 7)
        self.assertEqual(POST_ROUTES.get("escalation/start"), "escalation_start")
        self.assertFalse(set(GET_ROUTES) & set(POST_ROUTES))
        for route in GET_ROUTES:
            code, payload = self.service.api_get(
                "hq", API_PREFIX + route, {})
            self.assertEqual(code, 200)
            self.assertIsInstance(payload, dict)
        code, payload = self.service.api_post(
            "hq", "tester", API_PREFIX + "severity/classify",
            {"impact": "critical", "urgency": "critical"})
        self.assertEqual(code, 200)
        self.assertEqual(payload["severity"], "SEV1")
        with self.assertRaises(CatalogError) as ctx:
            self.service.api_get("hq", API_PREFIX + "unknown", {})
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(CatalogError) as ctx:
            self.service.api_post("hq", "tester",
                                  API_PREFIX + "unknown", {})
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(ValueError):
            self.service.api_post("hq", "tester",
                                  API_PREFIX + "severity/classify", [])


if __name__ == "__main__":
    unittest.main()
