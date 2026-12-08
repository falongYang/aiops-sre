"""Stage 40-B — 智能运维助手 单元测试（只读、只引用、不臆造）。"""
import tempfile
import unittest

from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot
from service import sre_assistant as sa

TENANT = "hq"
OTHER = "prov-a"
NOW = 1_800_000_000.0


class AssistantTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/assistant.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = sa.AssistantService(self.pilot, platform=self.platform,
                                       clock=lambda: NOW)
        self.seed()

    def call(self, action, tenant=TENANT, user="admin", method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload)

    def seed(self):
        self.pilot.put(TENANT, "service", "checkout", {
            "code": "checkout", "name": "Checkout 支付", "status": "启用",
            "owner": "payments", "description": "checkout 支付服务配置漂移",
        }, "admin")
        self.pilot.put(TENANT, "incident", "inc-1", {
            "code": "inc-1", "ref": "INC-1", "service": "checkout",
            "state": "已关闭", "severity": "P1",
            "summary": "配置漂移导致超时",
        }, "admin")
        self.pilot.put(TENANT, "postmortem", "pm-INC-1", {
            "ref": "pm-INC-1", "incident_ref": "INC-1", "service": "checkout",
            "fields": {
                "root_cause": {"value": "配置漂移导致接口超时", "status": "recorded",
                               "source": "postmortem"},
                "impact": {"value": "checkout 降级", "status": "recorded",
                           "source": "postmortem"},
            },
        }, "admin")
        # 另一租户的同名服务，不能被 hq 看到。
        self.pilot.put(OTHER, "service", "checkout", {
            "code": "checkout", "name": "SECRET 外部租户", "status": "启用",
            "description": "prov-a 私有配置漂移",
        }, "admin")

    # ---------- 验收点 ----------
    def test_answer_only_from_registered_facts_with_evidence(self):
        result = self.call("assistant_ask", question="checkout 配置漂移 超时")
        self.assertEqual(result["status"], "recorded")
        self.assertTrue(result["facts"])
        self.assertTrue(result["answer"])
        for fact in result["facts"]:
            ev = fact["evidence"]
            self.assertIn(ev["source"], ("service", "incident", "postmortem",
                                         "report_snapshot", "remediation_action",
                                         "knowledge"))
            self.assertIsNotNone(ev["ref"])
            self.assertEqual(ev["tenant"], TENANT)
        self.assertIsInstance(result["evidence"], list)
        self.assertTrue(result["evidence"])

    def test_no_evidence_returns_unknown_without_fabricating(self):
        result = self.call("assistant_ask", question="完全无关的问题 zzzz qqqq")
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["answer"])
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["facts"], [])
        self.assertIsNone(result["count"])

    def test_deterministic_same_question_same_answer(self):
        a = self.call("assistant_ask", question="checkout 配置漂移 超时")
        b = self.call("assistant_ask", question="checkout 配置漂移 超时")
        self.assertEqual(a, b)

    def test_reference_only_never_executes_or_writes(self):
        result = self.call("assistant_ask", question="checkout 配置漂移")
        self.assertEqual(sa.WRITE_ACTIONS, ())
        for fact in result["facts"]:
            self.assertIn("evidence", fact)
        follow = result.get("follow_up")
        if follow is not None:
            self.assertIs(follow.get("executed"), False)
            self.assertIs(follow.get("external_writes"), False)

    def test_tenant_isolation_payload_forgery_ignored(self):
        result = self.call("assistant_ask", tenant=OTHER,
                           question="checkout 配置漂移", tenant_forged=TENANT,
                           user_forged="admin")
        self.assertEqual(result["tenant"], OTHER)
        # 每条证据的 tenant 必须是会话 tenant（prov-a），不采信伪造字段。
        for fact in result["facts"]:
            self.assertEqual(fact["evidence"]["tenant"], OTHER)
        ids = [f["evidence"]["ref"] for f in result["facts"]]
        # hq 的 INC-1 / pm-INC-1 证据不应出现在 prov-a 结果里。
        self.assertNotIn("INC-1", ids)
        self.assertNotIn("pm-INC-1", ids)

    def test_viewer_can_read_fail_closed_without_iam(self):
        view = self.call("assistant_ask", user="viewer_wang", question="checkout")
        self.assertIn(view["status"], ("recorded", "unknown"))
        self.platform.iam = None
        with self.assertRaises(sa.AssistantError) as ctx:
            self.call("assistant_ask", question="checkout")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, "permission_denied")

    def test_service_filter_and_scope(self):
        result = self.call("assistant_ask", question="配置漂移", service="payments")
        refs = [f["evidence"]["ref"] for f in result["facts"]]
        self.assertTrue(all("checkout" in ref or r"pm" in ref or "INC" in ref
                            for ref in refs))
        result2 = self.call("assistant_ask", question="配置漂移", scope="postmortem")
        self.assertTrue(all(f["evidence"]["source"] == "postmortem"
                            for f in result2["facts"]))

    def test_bad_inputs_rejected(self):
        with self.assertRaises(sa.AssistantError):
            self.call("assistant_ask", question="")
        with self.assertRaises(sa.AssistantError):
            self.call("assistant_ask", question=object())
        with self.assertRaises(sa.AssistantError):
            self.call("unknown_action", question="x")
        with self.assertRaises(sa.AssistantError):
            self.svc.handle("DELETE", "assistant_ask", TENANT, "admin", {})

    def test_sources_lists_registered_counts(self):
        result = self.call("assistant_sources")
        self.assertIn("sources", result)
        self.assertGreaterEqual(result["sources"]["service"], 1)
        self.assertGreaterEqual(result["sources"]["incident"], 1)
        self.assertGreaterEqual(result["sources"]["postmortem"], 1)


if __name__ == "__main__":
    unittest.main()
