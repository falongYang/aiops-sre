"""Stage 27 演练动作的**真实 loopback HTTP** 测试。

沿用 test_sre_toil_http.py / test_sre_report_http.py 的夹具口径：
真实 ThreadingHTTPServer + api.Handler + SQLite 临时库；仅在实例级打桩
platform.api_get/api_post，把 6 个 drill 动作派发到 DrillService.handle。
没有真机/容器/MySQL I/O；缺环境一律返回 external_blocker。
"""

import http.client
import json
import unittest

import test_sre_integration as integration

import service.sre_drill as drill

NOW = 1_760_000_000.0
ENV = {"os": "Ubuntu 22.04", "version": "1.0.0", "host": "node-1", "mysql_version": "8.0.36"}
STEPS = [
    {"step": "install", "command": "bash install.sh", "expected_checks": ["exit=0"], "timeout_seconds": 60},
    {"step": "upgrade", "command": "bash upgrade.sh", "expected_checks": ["exit=0"], "timeout_seconds": 60},
    {"step": "stop_start", "command": "systemctl restart sre", "expected_checks": ["healthy"], "timeout_seconds": 30},
    {"step": "recovery", "command": "bash restore.sh", "expected_checks": ["rows>0"], "timeout_seconds": 120},
]
ACTIONS = {"drill_plan", "drill_plan_get", "drill_record", "drill_snapshot", "drill_verify", "drill_report"}


class DrillHttpTests(unittest.TestCase):
    def setUp(self):
        self.fx = integration.SREIntegrationTests("test_authentication_read_only_and_tenant_scope")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.now = NOW
        self._grant_drill_roles()
        import service.iam as iam_mod
        self.fx.iam = iam_mod.IAM(self.fx.repo)
        self.fx.platform.iam = self.fx.iam
        self.svc = drill.DrillService(self.fx.pilot, platform=self.fx.platform, clock=lambda: NOW)
        self.orig_get = self.fx.platform.api_get
        self.orig_post = self.fx.platform.api_post

        def api_get(path, qs, session):
            action = path.rsplit("/", 1)[-1]
            if action in ACTIONS:
                try:
                    return 200, self.svc.handle("GET", action, session["tenant"], session["user"], qs, NOW)
                except drill.DrillError as exc:
                    return exc.status, {"error": exc.message, "code": exc.code}
            return self.orig_get(path, qs, session)

        def api_post(path, p, session):
            action = path.rsplit("/", 1)[-1]
            if action in ACTIONS:
                try:
                    return 200, self.svc.handle("POST", action, session["tenant"], session["user"], p, NOW)
                except drill.DrillError as exc:
                    return exc.status, {"error": exc.message, "code": exc.code}
            return self.orig_post(path, p, session)

        self.fx.platform.api_get = api_get
        self.fx.platform.api_post = api_post
        self.fx.register()

    def _grant_drill_roles(self):
        """按任务口径注入细粒度权限，不触碰共享文件。"""
        for name, perms in (("drill_writer", ["sre_source:configure", "sre_health:read"]),
                            ("drill_viewer", ["sre_health:read"])):
            self.fx.repo.save_role(name, perms)
        for username, role in (("admin", "drill_writer"), ("viewer_wang", "drill_viewer")):
            row = self.fx.repo.get_user(username)
            roles = json.loads(row["roles"])
            if role not in roles:
                roles.append(role)
            self.fx.repo.save_user(username, row["password"], row["tenant"], roles)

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

    def test_http_01_plan_without_environment_is_200_external_blocker(self):
        body = self.request("POST", "drill_plan", {"plan_id": "hp-missing", "steps": STEPS}, self.fx.writer)
        self.assertEqual(body["status"], "external_blocker")
        self.assertEqual(body["blockers"], ["os", "version", "host", "mysql_version"])
        self.assertIn("plan", body)

    def test_http_02_writer_can_post_viewer_can_get_report_unauthorized_403(self):
        posted = self.request("POST", "drill_plan", {"plan_id": "hp-full", "environment": ENV, "steps": STEPS},
                              self.fx.writer)
        self.assertEqual(posted["status"], "ok")
        report = self.request("GET", "drill_report", None, self.fx.viewer)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["environment_status"], "external_blocker")
        self.assertEqual(report["counts"]["plans"], 1)
        self.assertTrue(any("MySQL" in x for x in report["limitations"]))
        denied = self.request("POST", "drill_plan", {"plan_id": "hp-denied", "steps": STEPS},
                              self.fx.viewer, expected=403)
        self.assertIn("无权限", denied["error"])
        self.request("GET", "drill_report", None, expected=401)

    def test_http_03_tenant_isolation_and_record_snapshot_verify(self):
        self.request("POST", "drill_plan", {"plan_id": "hp-hq", "environment": ENV, "steps": STEPS}, self.fx.writer)
        other = self.request("GET", "drill_report", None, self.fx.other)
        self.assertEqual(other["counts"]["plans"], 0)
        rec = self.request("POST", "drill_record", {
            "record_id": "hr-1", "environment": ENV, "started_at": 100, "finished_at": 160,
            "log_ref": "log://1", "recovery_point": "rp-1", "recovery_duration_seconds": 60,
            "result": "success"}, self.fx.writer)
        self.assertEqual(rec["status"], "unknown")
        self.assertEqual(rec["record"]["mode"], "local-substitute")
        entries = [{"entity_kind": "slo", "entity_id": "a", "fingerprint": "f1"}]
        for sid, side in ((self.fx.writer, "before"), (self.fx.writer, "after")):
            self.request("POST", "drill_snapshot", {"snapshot_id": "hs-" + side, "side": side, "entries": entries}, sid)
        verified = self.request("POST", "drill_verify", {
            "verify_id": "hv-1", "before_snapshot_id": "hs-before", "after_snapshot_id": "hs-after"}, self.fx.writer)
        self.assertTrue(verified["identical"])
        final = self.request("GET", "drill_report", None, self.fx.writer)
        self.assertEqual(final["environment_status"], "external_blocker")
        self.assertFalse(final["real_machine_drill_executed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
