"""Stage 34 — knowledge / runbook recommendation (unit tests).

Deterministic, reproducible, reference-only. Fixture: temp SQLite + fixed clock.
Only registered runbooks (Stage 19) and real postmortem rows (Stage 15) are
searchable; no external facts are generated.
"""
import tempfile
import unittest

from service import sre_knowledge as kn
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

TENANT = "hq"
OTHER = "prov-a"
NOW = 1_796_400_000.0


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo("sqlite:///" + self.tmp.name + "/knowledge.db")
        self.addCleanup(lambda: self.repo.conn.close())
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda p: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = kn.KnowledgeService(self.pilot, platform=self.platform,
                                       clock=lambda: NOW)

    def call(self, action, tenant=TENANT, user="admin", method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload)

    def runbook(self, book_id="restart", tenant=TENANT, **overrides):
        book = {
            "id": book_id, "version": 1, "name": "安全重启",
            "risk": "medium", "description": "处理配置漂移导致的超时",
            "allowed_targets": ["checkout", "payments"],
            "approver_roles": ["sre-lead"],
            "steps": [{"id": "drain", "executor": "http_get",
                       "timeout_seconds": 15,
                       "schema": {"url": {"type": "str", "required": True,
                                          "max_len": 120}},
                       "rollback": "re-enable traffic", "description": "摘流量"}],
        }
        book.update(overrides)
        return self.pilot.runbooks.register(tenant, book, "admin")

    def postmortem(self, ref="INC-1", tenant=TENANT, root_cause="配置漂移导致接口超时",
                   service="checkout"):
        data = {
            "ref": "pm-" + ref, "incident_ref": ref, "service": service,
            "template": "default", "template_version": 1,
            "fields": {
                "impact": {"value": "checkout 降级", "status": "recorded",
                           "source": "postmortem"},
                "root_cause": {"value": root_cause, "status": "recorded",
                               "source": "postmortem"},
                "recovery": {"value": "回滚配置", "status": "recorded",
                             "source": "postmortem"},
                "improvement": {"value": "增加校验", "status": "recorded",
                                "source": "postmortem"},
            },
            "status": "submitted", "version": 1, "actor": "admin",
            "created_at": NOW, "updated_at": NOW,
        }
        return self.pilot.put(tenant, "postmortem", "pm-" + ref, data, "admin")

    def recommend(self, tenant=TENANT, **payload):
        return self.call("knowledge_recommend", tenant=tenant, method="GET", **payload)

    # ---------- 1. 只从已登记来源检索，引用优先 ----------
    def test_recommendations_only_from_registered_sources_with_traceable_evidence(self):
        book = self.runbook()
        pm = self.postmortem()
        result = self.recommend(service="checkout", reason="配置漂移导致超时")
        self.assertEqual(result["status"], "recorded")
        kinds = {(r["evidence"]["kind"], r["evidence"]["id"]) for r in result["recommendations"]}
        self.assertIn(("runbook", book["id"]), kinds)
        self.assertIn(("postmortem", pm["ref"]), kinds)
        for rec in result["recommendations"]:
            self.assertTrue(rec["reference_only"])
            self.assertFalse(rec["executed"])
            self.assertEqual(rec["evidence"]["tenant"], TENANT)
            self.assertIn("similarity", rec)
            if rec["evidence"]["kind"] == "runbook":
                self.assertEqual(rec["evidence"]["version"], book["version"])
                self.assertEqual(rec["evidence"]["fingerprint"], book["fingerprint"])

    # ---------- 2. 相似度确定性、可复算、可解释 ----------
    def test_similarity_is_deterministic_explainable_and_stably_ordered(self):
        self.runbook("restart")
        self.runbook("rollback", name="回滚配置", description="撤销错误配置漂移")
        self.postmortem()
        payload = dict(service="checkout", reason="配置漂移导致超时")
        first = self.recommend(**payload)
        second = self.recommend(**payload)
        self.assertEqual(first, second)
        self.assertEqual(first["criteria"], kn.SIMILARITY_CRITERIA)
        scores = [r["similarity"]["total"] for r in first["recommendations"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        keys = [(r["similarity"]["total"], r["evidence"]["kind"],
                 r["evidence"]["id"]) for r in first["recommendations"]]
        self.assertEqual(keys, sorted(keys, key=lambda k: (-k[0], k[1], k[2])))
        for rec in first["recommendations"]:
            sim = rec["similarity"]
            self.assertEqual(sim["total"],
                             round(sim["service"] * kn.SERVICE_WEIGHT +
                                   sim["term"] * kn.TERM_WEIGHT, 6))
            self.assertEqual(sim["matched_terms"], sorted(sim["matched_terms"]))

    # ---------- 3. 无匹配 -> 空 + unknown ----------
    def test_no_match_returns_empty_recommendations_and_unknown(self):
        self.runbook()
        result = self.recommend(service="payments", reason="无关主题 xyzzy")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["recommendations"], [])
        self.assertIsNone(result["top_score"])
        self.assertEqual(result["source"], "missing")

    def test_no_registered_sources_returns_unknown(self):
        result = self.recommend(service="checkout", reason="配置漂移")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["recommendations"], [])

    # ---------- 4. 只引用不执行，后续动作仅 dry_run 引用提示 ----------
    def test_reference_only_recommendations_never_execute(self):
        book = self.runbook()
        before = self.pilot.runbooks.list(TENANT)
        result = self.recommend(service="checkout", reason="配置漂移导致超时")
        self.assertEqual(self.pilot.runbooks.list(TENANT), before)
        runbook_recs = [r for r in result["recommendations"]
                        if r["evidence"]["kind"] == "runbook"]
        self.assertTrue(runbook_recs)
        for rec in runbook_recs:
            follow = rec["follow_up"]
            self.assertEqual(follow["action"], "runbook_dry_run")
            self.assertEqual(follow["book"], book["id"])
            self.assertEqual(follow["version"], book["version"])
            self.assertFalse(follow["executed"])
            self.assertIn("/api/ext/sre/pilot/runbook_dry_run", follow["api"])
        # 复盘推荐不得携带任何执行提示。
        for rec in result["recommendations"]:
            if rec["evidence"]["kind"] == "postmortem":
                self.assertIsNone(rec.get("follow_up"))

    # ---------- 5. 跨租户隔离 + 载荷伪造 tenant 无效 ----------
    def test_tenant_isolation_and_payload_tenant_forgery_ignored(self):
        self.runbook("restart", tenant=TENANT)
        self.postmortem(tenant=TENANT)
        forged = self.recommend(tenant=OTHER, service="checkout",
                                reason="配置漂移导致超时", tenant_forged=TENANT)
        self.assertEqual(forged["tenant"], OTHER)
        self.assertEqual(forged["status"], "unknown")
        self.assertEqual(forged["recommendations"], [])
        other_book = self.runbook("other-book", tenant=OTHER, description="配置漂移")
        own = self.recommend(tenant=OTHER, service="checkout", reason="配置漂移")
        self.assertEqual(own["status"], "recorded")
        self.assertTrue(all(r["evidence"]["tenant"] == OTHER
                            for r in own["recommendations"]))
        self.assertIn(other_book["id"], [r["evidence"].get("id")
                                         for r in own["recommendations"]])

    # ---------- 6. 复盘根因关键词参与匹配 ----------
    def test_postmortem_root_cause_keywords_drive_match(self):
        self.postmortem()
        hit = self.recommend(service="checkout", reason="漂移")
        self.assertEqual(hit["status"], "recorded")
        rec = next(r for r in hit["recommendations"]
                   if r["evidence"]["kind"] == "postmortem")
        self.assertTrue(rec["similarity"]["matched_terms"])
        self.assertIn("漂移", rec["similarity"]["matched_terms"])

    # ---------- 7. 反馈写入：幂等 + CAS + actor + 伪造 user 覆盖 ----------
    def test_feedback_idempotency_cas_and_actor_override(self):
        payload = {"ref": "rec-1", "useful": True, "request_id": "fb-1"}
        first = self.call("knowledge_feedback", user="admin", **payload)
        self.assertEqual(first["version"], 1)
        self.assertEqual(first["actor"], "admin")
        replay = self.call("knowledge_feedback", user="admin", **payload)
        self.assertEqual(replay["id"], first["id"])
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.call("knowledge_feedback", user="admin", ref="rec-1",
                      useful=False, request_id="fb-1")
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.call("knowledge_feedback", user="admin", ref="rec-1",
                      useful=True, request_id="fb-2", expected_version=99)
        self.assertEqual(ctx.exception.code, "version_conflict")
        # 载荷中伪造的 user 不得覆盖会话身份。
        forged = self.svc.handle("POST", "knowledge_feedback", TENANT, "admin",
                                 {"ref": "rec-2", "useful": True,
                                  "request_id": "fb-3", "user": "attacker"})
        self.assertEqual(forged["actor"], "admin")

    # ---------- 8. 权限：fail-closed、viewer 可读、writer 才可写 ----------
    def test_permissions_fail_closed_and_viewer_can_read_only(self):
        viewer_read = self.call("knowledge_recommend", user="viewer_wang", method="GET",
                                service="checkout", reason="配置漂移")
        self.assertEqual(viewer_read["status"], "unknown")  # 无来源但读动作允许
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.call("knowledge_feedback", user="viewer_wang", ref="x",
                      useful=True, request_id="fb-v")
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.platform.iam = None
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.svc.handle("GET", "knowledge_recommend", TENANT, "admin", {})
        self.assertEqual(ctx.exception.code, "permission_denied")
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.svc.handle("POST", "knowledge_feedback", TENANT, "admin", {})
        self.assertEqual(ctx.exception.code, "permission_denied")

    # ---------- 9. 坏输入 ----------
    def test_bad_inputs_rejected(self):
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.svc.handle("DELETE", "knowledge_recommend", TENANT, "admin", {})
        self.assertEqual(ctx.exception.code, "invalid_method")
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.svc.handle("GET", "unknown_action", TENANT, "admin", {})
        self.assertEqual(ctx.exception.code, "unknown_action")
        with self.assertRaises(kn.KnowledgeError) as ctx:
            self.call("knowledge_feedback", ref="x", useful=True, request_id="bad-id!")
        self.assertEqual(ctx.exception.code, "invalid_request_id")

    # ---------- 10. 来源清点 ----------
    def test_sources_lists_only_registered_counts(self):
        self.runbook()
        self.postmortem()
        sources = self.call("knowledge_sources", method="GET")
        self.assertEqual(sources["status"], "recorded")
        self.assertEqual(sources["runbooks"], 1)
        self.assertEqual(sources["postmortems"], 1)
        empty = self.call("knowledge_sources", tenant=OTHER, method="GET")
        self.assertEqual(empty["status"], "unknown")
        self.assertEqual(empty["runbooks"], 0)


if __name__ == "__main__":
    unittest.main()
