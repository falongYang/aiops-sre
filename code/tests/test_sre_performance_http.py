"""Stage 26 — real loopback HTTP tests for the performance service.

Mirrors test_sre_toil_http.py: patch the fixture Pilot.handle *at the instance
level* so perf actions dispatch to PerformanceService.handle.  Central wiring
(api.py/ext.py/sre_pilot.py) is owned by the lead and deliberately untouched.
No MySQL / Prometheus / production / real-browser I/O — only a loopback HTTP
server over temporary SQLite.
"""
import http.client
import json
import os
import unittest

import test_sre_integration as integration
from service import sre_performance as perf
from service.sre_collectors import Collectors

NOW = 1_760_000_000.0
SECRET = "s" * 40  # >=32 chars; injected only into the collector credential env var


class PerformanceHTTPTests(unittest.TestCase):
    ROUTES = set(perf.ROUTES)

    def setUp(self):
        self.fx = integration.SREIntegrationTests(
            "test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self.fx.platform.iam = self.fx.iam
        original = self.fx.pilot.handle
        self.svc = perf.PerformanceService(self.fx.pilot, platform=self.fx.platform,
                                           clock=lambda: NOW)

        def handle(method, action, tenant, user, payload):
            if action in self.ROUTES:
                return self.svc.handle(method, action, tenant, user, payload, NOW)
            return original(method, action, tenant, user, payload)

        self.fx.pilot.handle = handle
        self.fx.register()

    def request(self, method, action, payload=None, sid=None, expected=200,
                authorization=None):
        connection = http.client.HTTPConnection(*self.fx.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        if authorization:
            headers["Authorization"] = authorization
        connection.request(method, "/api/ext/sre/pilot/" + action,
                           json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def test_index_plan_and_measure_over_loopback(self):
        plan = self.request("GET", "perf_index_plan", sid=self.fx.viewer)
        self.assertEqual(plan["status"], "ok")
        self.assertEqual(plan["count"], 3)
        self.assertEqual(plan["environment"], "local-substitute")
        self.assertEqual(len(plan["indexes"]), 3)
        names = {item["name"] for item in plan["indexes"]}
        self.assertIn("idx_perf_ext_entities_tenant_kind_name", names)
        self.assertIn("idx_perf_ext_events_tenant_ts", names)
        self.assertIn("idx_perf_audit_actor_ts", names)

        measured = self.request("POST", "perf_measure", {
            "service": "checkout", "state": "post-change",
            "samples": list(range(1, 101)),
            "target_p95_ms": 95.05, "target_p99_ms": 99.01,
        }, sid=self.fx.writer)
        self.assertEqual(measured["status"], "ok")
        self.assertEqual(measured["p95_ms"], 95.05)
        self.assertEqual(measured["p99_ms"], 99.01)
        self.assertEqual(measured["sample_count"], 100)
        self.assertEqual(measured["environment"], "local-substitute")
        self.assertEqual(measured["hardware"], "unknown")
        self.assertEqual(measured["os"], "unknown")
        self.assertEqual(measured["data_volume"], "unknown")

    def test_viewer_cannot_mutate_and_machine_token_cannot_mutate(self):
        # viewer_wang has ext:read (GET) but not ext:admin (POST): coarse layer 403.
        self.request("GET", "perf_index_plan", sid=self.fx.viewer)
        body = self.request("POST", "perf_indexes_apply", {}, sid=self.fx.viewer,
                            expected=403)
        self.assertIn("无权限", body.get("error", ""))
        body2 = self.request("POST", "perf_cas_probe", {
            "kind": "perf_probe", "external": "x", "data": {"v": 1},
            "expected_version": 1,
        }, sid=self.fx.viewer, expected=403)
        self.assertIn("无权限", body2.get("error", ""))
        # admin can apply local SQLite indexes through the loopback.
        applied = self.request("POST", "perf_indexes_apply", {}, sid=self.fx.writer)
        self.assertEqual(applied["status"], "ok")
        self.assertEqual(len(applied["applied"]), 2)
        self.assertEqual(applied["errors"], [])

        # machine token is an exclusive principal: collector routes only allow
        # sample/collect/health, so perf mutations are rejected with 403.
        identity_id = self.fx.pilot.key("hq", Collectors.KIND if hasattr(Collectors, "KIND")
                                        else "collector_identity", "perf-collector")
        env_name = "OPS_SRE_COLLECTOR_" + identity_id[6:30].upper() + "_SECRET"
        os.environ[env_name] = SECRET
        self.addCleanup(os.environ.pop, env_name, None)
        self.fx.pilot.collectors.manage("POST", "collector_identities", "hq", "admin", {
            "collector": "perf-collector", "services": ["checkout"], "actions": ["sample"],
        }, NOW)
        self.fx.pilot.collectors.manage("POST", "collector_activate", "hq", "admin", {
            "collector": "perf-collector",
        }, NOW)
        token = "Bearer srec.%s.%s" % (identity_id, SECRET)
        denied = self.request("POST", "perf_indexes_apply", {},
                              authorization=token, expected=403)
        self.assertIn("采集身份不可访问该接口", denied.get("error", ""))

    def test_tenant_isolation_of_cas_and_report(self):
        created = self.request("POST", "perf_cas_probe", {
            "kind": "perf_probe", "external": "probe-tenant",
            "data": {"value": 1}, "expected_version": 1,
            "request_id": "req-http-tenant",
        }, sid=self.fx.writer)
        self.assertEqual(created["status"], "ok")
        self.assertEqual(created["version"], 2)
        # other tenant (admin, prov-a) cannot see hq rows via pilot.get.
        self.assertIsNone(self.fx.pilot.get("prov-a", "perf_probe", "probe-tenant"))
        # report for another tenant must not borrow hq measurements.
        report = self.request("POST", "perf_report", {
            "service": "checkout", "source": "local-sample", "sample_scale": "3",
            "samples": [1, 2, 3], "target_p95_ms": 10, "target_p99_ms": 10,
        }, sid=self.fx.other)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["tenant"], "prov-a")
        self.assertEqual(report["measurement"]["tenant"], "prov-a")
        self.assertEqual(report["bounded_queries"]["returned_rows"], 0)
        stale = self.request("POST", "perf_cas_probe", {
            "kind": "perf_probe", "external": "probe-tenant",
            "data": {"value": 2}, "expected_version": 1,
            "request_id": "req-http-tenant-2",
        }, sid=self.fx.writer)
        self.assertEqual(stale["status"], "error")
        self.assertEqual(stale["code"], "version_conflict")
        self.assertEqual(stale["details"]["current_version"], 2)
        replay = self.request("POST", "perf_cas_probe", {
            "kind": "perf_probe", "external": "probe-tenant",
            "data": {"value": 1}, "expected_version": 2,
            "request_id": "req-http-tenant",
        }, sid=self.fx.writer)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["version"], 2)


if __name__ == "__main__":
    unittest.main()
