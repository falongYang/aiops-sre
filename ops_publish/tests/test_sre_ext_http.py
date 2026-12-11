# -*- coding: utf-8 -*-
"""R4.3 SRE 扩展 HTTP 契约：读放行、写拦截、升级生命周期与聚合接口。"""
import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from service import api
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM


class SREExtHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/sre_ext_http.db")
        self.addCleanup(lambda: self.repo.conn.close())
        self.iam = IAM(self.repo)
        self.platform = PlatformService(self.repo, None, iam=self.iam)
        self.context = patch.object(api, "APP", {"iam": self.iam, "ext": self.platform})
        self.context.start()
        self.addCleanup(self.context.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.writer = self.iam.sessions.create("admin", "hq")
        self.viewer = self.iam.sessions.create("viewer_wang", "hq")
        self.other = self.iam.sessions.create("admin", "prov-a")

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()

    def request(self, method, path, payload=None, sid=None, expected=200):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        connection.request(method, "/api/ext/sre/" + path,
                           json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def save_policy(self, sid=None):
        return self.request("POST", "escalation/policy", {
            "name": "HTTP 多级升级", "service_code": "checkout",
            "steps": [
                {"after_min": 5, "role": "运维值班员", "channel": "im"},
                {"after_min": 15, "role": "租户管理员", "channel": "phone"},
            ],
            "ack_timeout_min": 10, "repeat_min": 5,
        }, sid or self.writer)

    def test_read_like_and_write_permissions(self):
        self.request("GET", "severity/matrix", expected=401)
        matrix = self.request("GET", "severity/matrix", sid=self.viewer)
        self.assertEqual(len(matrix["matrix"]), 16)
        classified = self.request("POST", "severity/classify", {
            "impact": "critical", "urgency": "critical"}, self.viewer)
        self.assertEqual(classified["severity"], "SEV1")
        preview = self.request("POST", "escalation/preview", {
            "policy": {"name": "预览", "steps": [
                {"after_min": 0, "role": "运维值班员", "channel": "im"}]}},
            self.viewer)
        self.assertEqual(len(preview["steps"]), 1)
        self.request("POST", "severity/policy", {
            "matrix": [{"impact": "low", "urgency": "low", "severity": "SEV3"}]},
            self.viewer, expected=403)
        self.request("POST", "escalation/policy", {
            "name": "越权", "steps": [
                {"after_min": 0, "role": "运维值班员", "channel": "im"}]},
            self.viewer, expected=403)

    def test_severity_policy_matrix_and_validation(self):
        saved = self.request("POST", "severity/policy", {
            "severities": [{"severity": "SEV4", "response_min": 240,
                            "announce_min": 600}],
        }, self.writer)
        definition = [item for item in saved["severities"]
                      if item["severity"] == "SEV4"][0]
        self.assertEqual(definition["announce_min"], 600)
        self.assertEqual(len(saved["matrix"]), 16)
        self.request("POST", "severity/policy", {
            "matrix": [{"impact": "urgent", "urgency": "low"}]},
            self.writer, expected=400)
        self.request("POST", "severity/classify", {
            "impact": "urgent", "urgency": "low"}, self.writer, expected=400)

    def test_escalation_lifecycle_and_workbench(self):
        policy = self.save_policy()
        self.assertTrue(policy["id"])
        listed = self.request("GET", "escalation/policies?service=checkout",
                              sid=self.viewer)
        self.assertTrue(any(item["id"] == policy["id"] for item in listed["policies"]))
        started = self.request("POST", "escalation/start", {
            "incident_ref": "inc-http-1", "policy_id": policy["id"]}, self.writer)
        self.assertEqual(started["status"], "pending")
        self.assertEqual(started["current_step"], 0)
        replayed = self.request("POST", "escalation/start", {
            "incident_ref": "inc-http-1", "policy_id": policy["id"]}, self.writer)
        self.assertTrue(replayed["replayed"])
        cards = self.request("GET", "workbench/cards", sid=self.viewer)
        self.assertEqual(cards["summary"]["pending_escalations"], 1)
        self.assertIn("p1_incidents", cards["summary"])
        acked = self.request("POST", "escalation/ack", {
            "incident_ref": "inc-http-1"}, self.writer)
        self.assertEqual(acked["status"], "acked")
        self.assertTrue(acked["stopped"])
        self.assertEqual(self.request("GET", "workbench/cards", sid=self.viewer)
                         ["summary"]["pending_escalations"], 0)

    def test_aggregates_tenant_isolation_and_unknown_route(self):
        for path in ("catalog/overview", "slo/cards", "postmortem/templates"):
            self.assertIsInstance(self.request("GET", path, sid=self.viewer), dict)
        policy = self.save_policy()
        self.request("POST", "escalation/start", {
            "incident_ref": "inc-hq", "policy_id": policy["id"]}, self.writer)
        self.assertEqual(self.request("GET", "escalation/policies", sid=self.other)
                         ["policies"], [])
        self.request("POST", "escalation/start", {
            "incident_ref": "inc-other"}, self.other, expected=404)
        self.request("GET", "unknown/route", sid=self.viewer, expected=404)
        self.request("POST", "unknown/route", {}, self.writer, expected=404)


if __name__ == "__main__":
    unittest.main()
