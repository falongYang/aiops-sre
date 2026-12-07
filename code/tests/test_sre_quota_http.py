"""Stage 31 — 多租户配额：真实环回 HTTP 验收。

Mirror test_sre_faults_http.py: patch the fixture Pilot.handle at the instance
level so quota actions dispatch to QuotaService.handle. Central wiring is owned
by the lead and deliberately untouched. No MySQL / Prometheus / production /
real-browser I/O — only a loopback HTTP server over temporary SQLite.
"""
import http.client
import json
import unittest

import test_sre_integration as integration
from service import sre_quota as quota

NOW = 1_760_000_000.0


class QuotaHTTPTests(unittest.TestCase):
    ROUTES = set(quota.ACTIONS)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = quota.QuotaService(self.fx.pilot, platform=self.fx.platform,
                                      clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload, NOW)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200):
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

    def seed_samples(self, tenant, count):
        for i in range(count):
            self.fx.pilot.put(tenant, "sample", "%s-sample-%d" % (tenant, i),
                              {"code": "checkout", "created": NOW - 10 + i}, "admin")

    def test_policy_check_usage_and_no_data_unknown(self):
        # 缺配额：全部 unknown，不无限放行。
        for action in ("quota_policy_get", "quota_policy_list", "quota_usage"):
            out = self.request("GET", action, {}, self.fx.viewer)
            self.assertEqual(out["status"], "unknown")
        denied = self.request("POST", "quota_check", {"kind": "sample"}, self.fx.writer)
        self.assertFalse(denied["allowed"])
        self.assertEqual(denied["status"], "unknown")

        policy = self.request("POST", "quota_policy_set", {
            "limits": {"sample": 3, "event": 1},
            "request_id": "rq-http-quota-1",
        }, self.fx.writer)
        self.assertEqual(policy["status"], "ok")
        self.assertEqual(policy["version"], 1)
        self.seed_samples("hq", 2)
        usage = self.request("GET", "quota_usage", {}, self.fx.viewer)
        self.assertEqual(usage["status"], "ok")
        by_kind = {i["kind"]: i for i in usage["items"]}
        self.assertEqual(by_kind["sample"]["used"], 2)
        self.assertEqual(by_kind["sample"]["remaining"], 1)
        self.assertEqual(by_kind["event"]["used"], 0)  # 真实空表回源

        allowed = self.request("POST", "quota_check", {
            "kind": "sample", "cost": 1, "request_id": "rq-http-check-allow",
        }, self.fx.writer)
        self.assertTrue(allowed["allowed"])
        self.assertEqual(allowed["used"], 2)
        self.assertEqual(allowed["tokens"], 1)
        self.assertEqual(allowed["caliber"]["filters"]["tenant"], "hq")
        self.assertEqual(allowed["actor"], "admin")
        recorded = self.fx.pilot.get("hq", "quota_check", "rq-http-check-allow")
        self.assertTrue(recorded["allowed"])
        self.assertEqual(recorded["target_kind"], "sample")
        blocked = self.request("POST", "quota_check", {"kind": "sample", "cost": 2},
                               self.fx.writer)
        self.assertFalse(blocked["allowed"])
        self.assertEqual(blocked["reason"], "quota_exhausted")
        self.assertEqual(len(self.fx.pilot.rows("hq", "sample", None, None, None)), 2)

        # 审计 detail 是 json.dumps 字符串。
        audits = self.fx.repo._q("SELECT detail FROM audit WHERE module='sre_quota'")
        self.assertGreaterEqual(len(audits), 1)
        self.assertIsInstance(audits[0]["detail"], str)
        self.assertIn("sample", json.loads(audits[0]["detail"])["limits"])

    def test_viewer_post_403_and_anonymous_401(self):
        self.request("GET", "quota_policy_get", {}, self.fx.viewer)
        for action in ("quota_policy_set", "quota_check"):
            out = self.request("POST", action, {"limits": {"sample": 1}, "kind": "sample"},
                               self.fx.viewer, expected=403)
            self.assertIn("权限", out.get("error", ""))
        self.request("GET", "quota_policy_get", {}, None, expected=401)
        self.request("POST", "quota_check", {"kind": "sample"}, None, expected=401)

    def test_tenant_isolation_idempotent_replay_and_cas_conflict(self):
        policy = {
            "limits": {"sample": 2}, "request_id": "rq-http-tenant",
        }
        self.request("POST", "quota_policy_set", policy, self.fx.writer)
        replay = self.request("POST", "quota_policy_set", policy, self.fx.writer)
        self.assertEqual(replay["version"], 1)
        self.assertEqual(replay["request_id"], "rq-http-tenant")
        updated = self.request("POST", "quota_policy_set", {
            "limits": {"sample": 5}, "expected_version": 1,
            "request_id": "rq-http-updated",
        }, self.fx.writer)
        self.assertEqual(updated["status"], "ok")
        self.assertEqual(updated["version"], 2)
        conflict = self.request("POST", "quota_policy_set", {
            "limits": {"sample": 9}, "expected_version": 1,
            "request_id": "rq-http-conflict",
        }, self.fx.writer)
        self.assertEqual(conflict["status"], "error")
        self.assertEqual(conflict["code"], "version_conflict")
        self.assertEqual(conflict["details"]["current_version"], 2)

        # 另一个租户会话看不到 hq 的配额与样本口径。
        other = self.request("GET", "quota_policy_get", {}, self.fx.other)
        self.assertEqual(other["status"], "unknown")
        self.assertIsNone(self.fx.pilot.get("prov-a", quota.K_POLICY, "prov-a"))
        self.seed_samples("hq", 1)
        self.seed_samples("prov-a", 9)
        hq_check = self.request("POST", "quota_check", {"kind": "sample"}, self.fx.writer)
        other_check = self.request("POST", "quota_check", {"kind": "sample"}, self.fx.other)
        self.assertTrue(hq_check["allowed"])
        self.assertEqual(other_check["status"], "unknown")
        self.assertFalse(other_check["allowed"])


if __name__ == "__main__":
    unittest.main()
