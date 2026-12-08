"""Stage 15 — postmortem templates, action items, overdue follow-up, duplicates.

TDD first: this file is written before sre_review_ops.py exists.
All evidence is produced against a temporary SQLite database and a fixed clock;
no MySQL / Prometheus / vendor / production endpoint is contacted.
"""
import json
import tempfile
import unittest

from service import sre_review_ops as ops
from service.db import Repo
from service.ext import PlatformService
from service.sre_pilot import Pilot

try:
    import test_sre_integration as integration
except ImportError:  # running as tests.test_sre_review_ops
    from tests import test_sre_integration as integration


TENANT = "hq"
OTHER = "prov-a"
NOW = 1796400000  # fixed clock, 2026-12-04T02:40:00Z
DAY = 86400


class ReviewOpsTests(unittest.TestCase):
    """Direct module tests: fixed clock + temporary SQLite, no external I/O."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.url = "sqlite:///" + self.tmp.name + "/review.db"
        self.now = NOW
        self.open()
        self.addCleanup(lambda: self.repo.conn.close())

    def open(self):
        self.repo = Repo(self.url)
        self.platform = PlatformService(self.repo, None)
        self.pilot = Pilot(self.platform, clock=lambda: self.now,
                           sender=lambda p: "accepted")
        self.platform.sre_pilot = self.pilot
        self.ops = ops.ReviewOps(self.pilot)
        self.pilot.handle("POST", "services", TENANT, "tester", {
            "service": "checkout", "name": "Checkout", "owner": "payments",
            "primary": "day", "backup": "lead"})

    def call(self, op, tenant=TENANT, user="tester", **payload):
        return self.ops.handle("POST", op, tenant, user, payload)

    def incident(self, ref="INC-1", state="closed", fields=None, actions=None,
                 tenant=TENANT):
        data = {
            "ref": ref, "code": "checkout", "service": "checkout",
            "sli": "availability", "state": state, "severity": "page",
            "version": 1, "actions": actions or [], "postmortem": fields or {},
            "timeline": [{"state": "open", "ts": self.now - 100},
                         {"state": state, "ts": self.now - 10}],
        }
        self.pilot.put(tenant, "incident", ref, data, "tester")
        return data

    def template(self, code="default", tenant=TENANT):
        return self.call("postmortem_template_save", tenant=tenant,
                         template=code, name="Standard postmortem",
                         sections=ops.DEFAULT_SECTIONS, request_id="tpl-" + code)

    def postmortem(self, ref="INC-1", template="default", tenant=TENANT,
                   request_id="pm-INC-1", fields=None):
        return self.call("postmortem_create", tenant=tenant, ref=ref,
                         template=template, request_id=request_id,
                         fields=fields or {})

    def action(self, postmortem="pm-INC-1", action_id="A-1", due=None,
               tenant=TENANT, owner="sre", action="patch config"):
        return self.call("action_add", tenant=tenant, postmortem=postmortem,
                         action_id=action_id, owner=owner, action=action,
                         due=self.now + (due if due is not None else 10 * DAY),
                         request_id="req-" + action_id)

    # ---------- template ----------
    def test_template_sections_trace_to_existing_incident_postmortem_fields(self):
        saved = self.template()
        self.assertEqual([s["key"] for s in saved["sections"]],
                         ["impact", "root_cause", "recovery", "improvement"])
        self.assertEqual(saved["version"], 1)
        listed = self.call("postmortem_template_list")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["templates"][0]["template"], "default")
        self.assertEqual(listed["source"], "records")
        empty = self.call("postmortem_template_list", tenant=OTHER)
        self.assertEqual(empty["templates"], [])
        self.assertEqual(empty["status"], "unknown")

    def test_template_update_keeps_history_and_cas(self):
        self.template()
        first = self.call("postmortem_template_get", template="default")
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("postmortem_template_save", template="default",
                      name="changed", sections=ops.DEFAULT_SECTIONS,
                      expected_version=99)
        self.assertEqual(raised.exception.code, "version_conflict")
        updated = self.call("postmortem_template_save", template="default",
                            name="changed", sections=ops.DEFAULT_SECTIONS,
                            expected_version=first["version"], request_id="tpl-2")
        self.assertEqual(updated["version"], 2)
        self.assertEqual(len(updated["history"]), 2)
        self.assertEqual(updated["history"][1]["actor"], "tester")

    # ---------- postmortem / unknown / false completion ----------
    def test_missing_fields_are_unknown_and_cannot_be_falsely_submitted(self):
        self.incident(fields={"impact": "checkout degraded"})
        self.template()
        pm = self.postmortem(fields={})
        self.assertEqual(pm["fields"]["impact"]["source"], "incident")
        for key in ("root_cause", "recovery", "improvement"):
            self.assertEqual(pm["fields"][key]["status"], "unknown")
            self.assertEqual(pm["fields"][key]["source"], "missing")
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("postmortem_submit", ref="pm-INC-1", expected_version=pm["version"])
        self.assertEqual(raised.exception.code, "incomplete")
        self.assertEqual(sorted(raised.exception.details["unknown_fields"]),
                         ["improvement", "recovery", "root_cause"])
        patched = self.call("postmortem_update", ref="pm-INC-1",
                            expected_version=pm["version"],
                            fields={"root_cause": "config drift",
                                    "recovery": "rollback", "improvement": "guard"})
        submitted = self.call("postmortem_submit", ref="pm-INC-1",
                              expected_version=patched["version"])
        self.assertEqual(submitted["status"], "submitted")
        self.assertEqual(len(submitted["history"]), 3)

    def test_postmortem_requires_closed_incident_and_same_tenant(self):
        self.incident(ref="INC-open", state="resolved")
        self.template()
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("postmortem_create", ref="INC-open", template="default",
                      request_id="pm-open")
        self.assertEqual(raised.exception.code, "incident_not_closed")
        self.incident(ref="INC-x", tenant=OTHER)
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("postmortem_create", tenant=OTHER, ref="INC-1",
                      template="default", request_id="pm-x")
        self.assertEqual(raised.exception.code, "not_found")
        missing = self.call("postmortem_get", ref="pm-absent")
        self.assertEqual(missing["status"], "unknown")
        self.assertEqual(missing["source"], "missing")

    # ---------- action items ----------
    def test_action_requires_evidence_and_cannot_be_falsely_completed(self):
        self.incident(fields={"impact": "x", "root_cause": "y",
                              "recovery": "z", "improvement": "w"})
        self.template()
        self.postmortem()
        item = self.action()
        self.assertEqual(item["status"], "pending")
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("action_complete", action_id="A-1",
                      expected_version=item["version"], evidence="")
        self.assertEqual(raised.exception.code, "evidence_required")
        pm = self.call("postmortem_get", ref="pm-INC-1")
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("postmortem_submit", ref="pm-INC-1",
                      expected_version=pm["version"])
        self.assertEqual(raised.exception.code, "incomplete")
        self.assertEqual(raised.exception.details["incomplete_actions"], ["A-1"])
        done = self.call("action_complete", action_id="A-1",
                         expected_version=item["version"],
                         evidence="commit abc123", note="verified")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["evidence"], "commit abc123")
        repeated = self.call("action_complete", action_id="A-1",
                             expected_version=done["version"], evidence="again")
        self.assertEqual(repeated["completed_at"], done["completed_at"])
        changed = self.call("action_update", action_id="A-1",
                            expected_version=done["version"], owner="lead")
        self.assertEqual(changed["owner"], "lead")
        self.assertEqual(len(changed["history"]), 3)

    def test_overdue_followup_requires_overdue_and_open_action(self):
        self.incident(fields={"impact": "x", "root_cause": "y",
                              "recovery": "z", "improvement": "w"})
        self.template()
        self.postmortem()
        self.action(due=10 * DAY)
        self.assertEqual(self.call("overdue_actions")["count"], 0)
        self.now += 11 * DAY
        overdue = self.call("overdue_actions", postmortem="pm-INC-1")
        self.assertEqual(overdue["count"], 1)
        self.assertEqual(overdue["actions"][0]["action_id"], "A-1")
        self.assertEqual(overdue["actions"][0]["overdue_seconds"], DAY)
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("action_followup", action_id="A-1", expected_version=99, note="ping")
        self.assertEqual(raised.exception.code, "version_conflict")
        item = self.call("action_get", action_id="A-1")
        followed = self.call("action_followup", action_id="A-1",
                             expected_version=item["version"], note="ping owner")
        self.assertEqual(followed["followups"][0]["note"], "ping owner")
        done = self.call("action_complete", action_id="A-1",
                         expected_version=followed["version"], evidence="link")
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("action_followup", action_id="A-1",
                      expected_version=done["version"], note="late")
        self.assertEqual(raised.exception.code, "not_overdue")
        self.assertEqual(self.call("overdue_actions")["count"], 0)

    # ---------- duplicates / idempotency ----------
    def test_duplicate_link_idempotent_and_cross_tenant_blocked(self):
        self.incident(fields={"impact": "x", "root_cause": "y",
                              "recovery": "z", "improvement": "w"})
        self.incident(ref="INC-2")
        self.template()
        self.postmortem()
        self.postmortem(ref="INC-2", request_id="pm-INC-2")
        group = self.call("duplicate_link", source="pm-INC-1", target="pm-INC-2",
                          reason="same root cause", request_id="dup-1")
        self.assertEqual(group["members"], ["pm-INC-1", "pm-INC-2"])
        again = self.call("duplicate_link", source="pm-INC-2", target="pm-INC-1",
                          reason="same root cause", request_id="dup-2")
        self.assertEqual(again["id"], group["id"])
        self.assertEqual(again["version"], 1)
        found = self.call("duplicates", ref="pm-INC-1")
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["groups"][0]["reason"], "same root cause")
        empty = self.call("duplicates", ref="pm-absent")
        self.assertEqual(empty["status"], "unknown")
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("duplicate_link", source="pm-INC-1", target="pm-other",
                      reason="cross tenant", request_id="dup-x")
        self.assertEqual(raised.exception.code, "not_found")

    def test_cas_conflict_and_create_idempotency(self):
        self.incident(fields={"impact": "x", "root_cause": "y",
                              "recovery": "z", "improvement": "w"})
        self.template()
        first = self.postmortem()
        replay = self.postmortem()
        self.assertEqual(replay["id"], first["id"])
        self.assertEqual(replay["version"], 1)
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("postmortem_create", ref="INC-1", template="default",
                      request_id="pm-INC-1", fields={"impact": "different"})
        self.assertEqual(raised.exception.code, "idempotency_conflict")
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("postmortem_update", ref="pm-INC-1", expected_version=99,
                      fields={"impact": "z"})
        self.assertEqual(raised.exception.code, "version_conflict")
        self.assertEqual(raised.exception.details["current_version"], 1)

    # ---------- separate counts ----------
    def test_summary_separates_incident_close_from_remediation_complete(self):
        self.incident(fields={"impact": "x", "root_cause": "y",
                              "recovery": "z", "improvement": "w"})
        self.incident(ref="INC-2", fields={"impact": "x", "root_cause": "y",
                                           "recovery": "z", "improvement": "w"})
        self.template()
        self.postmortem()
        self.postmortem(ref="INC-2", request_id="pm-INC-2")
        item = self.action()
        self.call("action_complete", action_id="A-1",
                  expected_version=item["version"], evidence="link")
        pm = self.call("postmortem_get", ref="pm-INC-1")
        self.call("postmortem_submit", ref="pm-INC-1", expected_version=pm["version"])
        summary = self.call("review_summary")
        self.assertEqual(summary["incidents_closed"], 2)
        self.assertEqual(summary["postmortems_submitted"], 1)
        self.assertEqual(summary["remediation_completed"], 1)
        self.assertEqual(summary["actions_total"], 1)
        self.assertEqual(summary["actions_done"], 1)
        self.assertEqual(summary["actions_overdue"], 0)
        self.assertEqual(summary["duplicate_groups"], 0)
        self.assertEqual(summary["source"], "computed_from_records")
        empty = self.call("review_summary", tenant=OTHER)
        self.assertEqual(empty["incidents_closed"], 0)
        self.assertEqual(empty["remediation_completed"], 0)
        self.assertEqual(empty["status"], "unknown")

    def test_history_survives_reopen_and_unknown_action_rejected(self):
        self.incident(fields={"impact": "x", "root_cause": "y",
                              "recovery": "z", "improvement": "w"})
        self.template()
        pm = self.postmortem()
        self.call("postmortem_update", ref="pm-INC-1",
                  expected_version=pm["version"], fields={"impact": "changed"})
        self.repo.conn.close()
        self.open()
        stored = self.call("postmortem_get", ref="pm-INC-1")
        self.assertEqual(stored["fields"]["impact"]["value"], "changed")
        self.assertEqual(len(stored["history"]), 2)
        with self.assertRaises(ops.ReviewError) as raised:
            self.call("not_a_stage15_action")
        self.assertEqual(raised.exception.code, "unknown_action")


class Stage15HTTPTests(unittest.TestCase):
    """Real loopback HTTP dispatcher, patched at the fixture level only.

    Central wiring (api.py / ext.py / sre_pilot.py) is owned by the lead and is
    deliberately untouched here; the instance-level patch is test-local.
    """

    ROUTES = {
        "postmortem_template_save", "postmortem_template_get", "postmortem_template_list",
        "postmortem_create", "postmortem_get", "postmortem_update", "postmortem_submit",
        "action_add", "action_get", "action_list", "action_update", "action_complete",
        "action_followup", "overdue_actions", "duplicate_link", "duplicates",
        "review_summary",
    }

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        original = self.fx.pilot.handle
        self.ops = ops.ReviewOps(self.fx.pilot)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.ops.handle(method, action, tenant, user, payload)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
        import http.client
        connection = http.client.HTTPConnection(*self.fx.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        connection.request(method, "/api/ext/sre/pilot/" + action,
                           json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def incident(self, ref="INC-1", fields=None):
        data = {"ref": ref, "code": "checkout", "service": "checkout",
                "sli": "availability", "state": "closed", "severity": "page",
                "version": 1, "actions": [], "postmortem": fields or {},
                "timeline": [{"state": "open", "ts": self.fx.now - 100},
                             {"state": "closed", "ts": self.fx.now - 10}]}
        self.fx.pilot.put("hq", "incident", ref, data, "tester")
        return data

    def test_http_template_postmortem_action_and_tenant_isolation(self):
        self.incident(fields={"impact": "x", "root_cause": "y",
                              "recovery": "z", "improvement": "w"})
        tpl = self.request("POST", "postmortem_template_save",
                           {"template": "default", "name": "Standard",
                            "sections": ops.DEFAULT_SECTIONS, "request_id": "tpl-http"},
                           self.fx.writer)
        self.assertEqual(tpl["version"], 1)
        pm = self.request("POST", "postmortem_create",
                          {"ref": "INC-1", "template": "default",
                           "request_id": "pm-http"}, self.fx.writer)
        self.assertEqual(pm["status"], "draft")
        item = self.request("POST", "action_add",
                            {"postmortem": "pm-INC-1", "action_id": "A-1",
                             "owner": "sre", "action": "patch",
                             "due": self.fx.now + DAY, "request_id": "a-http"},
                            self.fx.writer)
        self.assertEqual(item["status"], "pending")
        done = self.request("POST", "action_complete",
                            {"action_id": "A-1", "expected_version": item["version"],
                             "evidence": "commit abc", "note": "done"},
                            self.fx.writer)
        self.assertEqual(done["status"], "done")
        summary = self.request("POST", "review_summary", {}, self.fx.writer)
        self.assertEqual(summary["incidents_closed"], 1)
        # Read-only viewer cannot write; other tenant never sees hq records.
        self.request("POST", "postmortem_template_save",
                     {"template": "x", "name": "x", "sections": ops.DEFAULT_SECTIONS},
                     self.fx.viewer, expected=403)
        other = self.request("POST", "review_summary", {}, self.fx.other)
        self.assertEqual(other["incidents_closed"], 0)
        self.assertEqual(other["status"], "unknown")
        self.assertEqual(self.request("POST", "postmortem_get",
                                      {"ref": "pm-INC-1"}, self.fx.other)["status"],
                         "unknown")
        bad = self.request("POST", "postmortem_submit",
                           {"ref": "pm-INC-1", "expected_version": 99},
                           self.fx.writer, expected=409)
        self.assertEqual(bad["code"], "version_conflict")


if __name__ == "__main__":
    unittest.main()
