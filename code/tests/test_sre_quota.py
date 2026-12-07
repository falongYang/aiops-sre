"""Stage 31 unit tests — quota policy CAS/audit, token bucket, tenant isolation."""
import json
import os
import shutil
import tempfile
import unittest

from service import sre_quota as quota
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

NOW = 1_760_000_000.0


class QuotaUnitTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        from service.db import Repo
        self.repo = Repo("sqlite:///" + os.path.join(self.dir, "quota.db"))
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW, sender=lambda _: "accepted")
        self.svc = quota.QuotaService(self.pilot, platform=self.platform, clock=lambda: NOW)

    def seed_samples(self, tenant, kind, count, service="checkout"):
        for i in range(count):
            self.pilot.put(tenant, kind, "%s-%s-%d" % (tenant, kind, i),
                           {"code": service, "created": NOW - 10 + i}, "admin")

    def set_policy(self, limits, tenant="hq", expected_version=None, request_id=None, user="admin"):
        payload = {"limits": limits}
        if expected_version is not None:
            payload["expected_version"] = expected_version
        if request_id is not None:
            payload["request_id"] = request_id
        return self.svc.handle("POST", "quota_policy_set", tenant, user, payload, NOW)

    def test_policy_set_cas_audit_and_forged_user_override(self):
        out = self.set_policy({"sample": 5, "event": 3},
                              request_id="rq-unit-1", user="admin")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["limits"]["sample"], 5)
        self.assertEqual(out["version"], 1)
        row = self.pilot.get("hq", quota.K_POLICY, "hq")
        self.assertEqual(row["user"], "admin")
        self.assertEqual(row["actor"], "admin")
        # 载荷 user 伪造不影响审计主体：_handle 用会话用户覆盖。
        self.svc.handle("POST", "quota_policy_set", "hq", "admin",
                        {"limits": {"sample": 6}, "user": "evil", "expected_version": 1}, NOW)
        self.assertEqual(self.pilot.get("hq", quota.K_POLICY, "hq")["user"], "admin")
        self.assertEqual(self.pilot.get("hq", quota.K_POLICY, "hq")["actor"], "admin")
        audits = self.repo._q("SELECT detail FROM audit WHERE module='sre_quota' AND action='quota_policy_set'")
        self.assertEqual(len(audits), 2)
        for audit in audits:
            self.assertIsInstance(audit["detail"], str)
            parsed = json.loads(audit["detail"])
            self.assertEqual(parsed["tenant"], "hq")
        # stale version rejected as data (status=error), not HTTP exception.
        stale = self.set_policy({"sample": 9}, expected_version=1)
        self.assertEqual(stale["status"], "error")
        self.assertEqual(stale["code"], "version_conflict")
        self.assertEqual(stale["details"]["current_version"], 2)
        no_baseline = self.set_policy({"sample": 7})
        self.assertEqual(no_baseline["status"], "error")
        self.assertEqual(no_baseline["details"]["current_version"], 2)
        self.assertEqual(self.set_policy({"sample": 7}, expected_version=2)["status"], "ok")

    def test_policy_get_list_unknown_without_policy(self):
        before = self.svc.handle("GET", "quota_policy_get", "hq", "viewer_wang", {}, NOW)
        self.assertEqual(before["status"], "unknown")
        self.assertEqual(before["source"], "missing")
        listing = self.svc.handle("GET", "quota_policy_list", "hq", "viewer_wang", {}, NOW)
        self.assertEqual(listing["status"], "unknown")
        self.assertEqual(listing["policies"], [])
        self.set_policy({"sample": 10, "event": 4})
        got = self.svc.handle("GET", "quota_policy_get", "hq", "viewer_wang",
                              {"kind": "sample"}, NOW)
        self.assertEqual(got["status"], "ok")
        self.assertEqual(got["limit"], 10)
        self.assertEqual(got["source"], "pilot.get:quota_policy")
        missing_kind = self.svc.handle("GET", "quota_policy_get", "hq", "viewer_wang",
                                       {"kind": "report"}, NOW)
        self.assertEqual(missing_kind["status"], "unknown")
        self.assertEqual(missing_kind["reason"], "kind_not_configured")
        listed = self.svc.handle("GET", "quota_policy_list", "hq", "viewer_wang", {}, NOW)
        self.assertEqual(listed["status"], "ok")
        self.assertEqual(listed["count"], 1)

    def test_check_token_bucket_rejects_over_limit_without_dropping(self):
        self.set_policy({"sample": 3})
        self.seed_samples("hq", "sample", 2)
        before = len(self.pilot.rows("hq", "sample", None, None, None))
        allowed = self.svc.handle("POST", "quota_check", "hq", "admin",
                                  {"kind": "sample", "cost": 1}, NOW)
        self.assertTrue(allowed["allowed"])
        self.assertEqual(allowed["used"], 2)
        self.assertEqual(allowed["tokens"], 1)
        self.assertEqual(allowed["remaining"], 0)
        self.assertEqual(allowed["reason"], "within_quota")
        self.assertEqual(allowed["caliber"]["filters"]["tenant"], "hq")
        denied = self.svc.handle("POST", "quota_check", "hq", "admin",
                                 {"kind": "sample", "cost": 2}, NOW)
        self.assertFalse(denied["allowed"])
        self.assertEqual(denied["reason"], "quota_exhausted")
        self.assertEqual(denied["remaining"], 1)
        after = len(self.pilot.rows("hq", "sample", None, None, None))
        self.assertEqual(after, before)  # 只拒绝，不丢弃已接收数据
        self.assertEqual(allowed["actor"], "admin")

    def test_check_records_decision_and_audit(self):
        self.set_policy({"sample": 1})
        self.seed_samples("hq", "sample", 1)
        before = len(self.pilot.rows("hq", "sample", None, None, None))
        verdict = self.svc.handle("POST", "quota_check", "hq", "admin",
                                  {"kind": "sample", "request_id": "rq-check-1"}, NOW)
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["reason"], "quota_exhausted")
        record = self.pilot.get("hq", "quota_check", "rq-check-1")
        self.assertEqual(record["decision"], "quota_exhausted")
        self.assertIs(record["allowed"], False)
        audits = self.repo._q("SELECT detail FROM audit WHERE module='sre_quota' AND action='quota_check'")
        self.assertEqual(len(audits), 1)
        self.assertEqual(json.loads(audits[0]["detail"])["decision"], "quota_exhausted")
        self.assertEqual(len(self.pilot.rows("hq", "sample", None, None, None)), before)

    def test_check_unknown_without_policy_or_kind(self):
        no_policy = self.svc.handle("POST", "quota_check", "hq", "admin",
                                    {"kind": "sample"}, NOW)
        self.assertEqual(no_policy["status"], "unknown")
        self.assertFalse(no_policy["allowed"])
        self.assertEqual(no_policy["reason"], "no_quota_policy")
        self.set_policy({"sample": 5})
        no_kind = self.svc.handle("POST", "quota_check", "hq", "admin",
                                  {"kind": "event"}, NOW)
        self.assertEqual(no_kind["status"], "unknown")
        self.assertFalse(no_kind["allowed"])
        self.assertEqual(no_kind["reason"], "kind_not_configured")

    def test_usage_backed_by_real_rows_and_unknown(self):
        self.set_policy({"sample": 4, "event": 2})
        self.seed_samples("hq", "sample", 3)
        usage = self.svc.handle("GET", "quota_usage", "hq", "viewer_wang", {}, NOW)
        self.assertEqual(usage["status"], "ok")
        by_kind = {item["kind"]: item for item in usage["items"]}
        self.assertEqual(by_kind["sample"]["used"], 3)
        self.assertEqual(by_kind["sample"]["limit"], 4)
        self.assertEqual(by_kind["sample"]["remaining"], 1)
        self.assertEqual(by_kind["event"]["used"], 0)  # 0 来自真实空表回源
        self.assertEqual(by_kind["event"]["status"], "ok")
        no_policy = self.svc.handle("GET", "quota_usage", "prov-a", "viewer_wang", {}, NOW)
        self.assertEqual(no_policy["status"], "unknown")

    def test_tenant_isolation(self):
        self.set_policy({"sample": 2}, tenant="hq")
        hq = self.svc.handle("GET", "quota_policy_get", "hq", "viewer_wang", {}, NOW)
        other = self.svc.handle("GET", "quota_policy_get", "prov-a", "viewer_wang", {}, NOW)
        self.assertEqual(hq["status"], "ok")
        self.assertEqual(other["status"], "unknown")
        self.assertIsNone(self.pilot.get("prov-a", quota.K_POLICY, "prov-a"))
        self.seed_samples("hq", "sample", 1)
        self.seed_samples("prov-a", "sample", 9)
        hq_check = self.svc.handle("POST", "quota_check", "hq", "admin",
                                   {"kind": "sample"}, NOW)
        other_check = self.svc.handle("POST", "quota_check", "prov-a", "admin",
                                      {"kind": "sample"}, NOW)
        self.assertTrue(hq_check["allowed"])
        self.assertEqual(other_check["status"], "unknown")
        self.assertFalse(other_check["allowed"])

    def test_idempotent_replay(self):
        payload = {"limits": {"sample": 7}, "request_id": "rq-unit-replay"}
        first = self.set_policy(payload["limits"], request_id="rq-unit-replay")
        replay = self.set_policy(payload["limits"], request_id="rq-unit-replay")
        self.assertEqual(first["status"], "ok")
        self.assertEqual(replay["status"], "ok")
        self.assertEqual(replay["version"], first["version"])
        conflict = self.set_policy({"sample": 8}, request_id="rq-unit-replay")
        self.assertEqual(conflict["status"], "error")
        self.assertEqual(conflict["code"], "idempotency_conflict")
        self.assertEqual(self.repo._q("SELECT detail FROM audit WHERE module='sre_quota'").__len__(), 1)

    def test_permissions_fail_closed_and_methods(self):
        # sre:* 不匹配 sre_health:read，但契约要求显式放行只读访客。
        self.assertTrue(self.iam.check("viewer_wang", "sre:*"))
        self.assertFalse(self.iam.check("viewer_wang", "sre_health:read"))
        with self.assertRaises(quota.QuotaError) as denied:
            self.svc.handle("POST", "quota_policy_set", "hq", "viewer_wang",
                            {"limits": {"sample": 1}}, NOW)
        self.assertEqual(denied.exception.status, 403)
        with self.assertRaises(quota.QuotaError) as unauth:
            self.svc.handle("POST", "quota_policy_set", "hq", "outsider",
                            {"limits": {"sample": 1}}, NOW)
        self.assertEqual(unauth.exception.status, 403)
        reader = self.svc.handle("GET", "quota_policy_get", "hq", "viewer_wang", {}, NOW)
        self.assertEqual(reader["status"], "unknown")
        with self.assertRaises(quota.QuotaError):
            self.svc.handle("PUT", "quota_policy_get", "hq", "admin", {}, NOW)
        with self.assertRaises(quota.QuotaError):
            self.svc.handle("GET", "quota_unknown", "hq", "admin", {}, NOW)
        no_iam = quota.QuotaService(self.pilot, platform=object(), clock=lambda: NOW)
        with self.assertRaises(quota.QuotaError) as closed:
            no_iam.handle("GET", "quota_policy_get", "hq", "admin", {}, NOW)
        self.assertEqual(closed.exception.status, 403)

    def test_invalid_limits(self):
        for bad in ({}, {"sample": -1}, {"bad kind!": 1}, {"sample": 1.5}):
            out = self.set_policy(bad)
            self.assertEqual(out["status"], "error")
            self.assertIn(out["code"], ("invalid_limits", "invalid_limit", "invalid_kind"))


if __name__ == "__main__":
    unittest.main()
