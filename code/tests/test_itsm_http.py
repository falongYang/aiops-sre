# -*- coding: utf-8 -*-
"""R4.4 ITSM HTTP 契约：真实分派、权限、租户隔离与核心写路径。"""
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


class ITSMHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/itsm.db")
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
        connection.request(method, path, json.dumps(payload) if payload is not None else None,
                           headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def create_ticket(self, sid=None, title="VPN 无法连接"):
        return self.request("POST", "/api/ext/itsm/ticket", {
            "type": "request", "title": title, "catalog_item": "VPN",
            "impact": "high", "urgency": "high",
        }, sid or self.writer)

    def test_auth_read_write_permissions(self):
        self.request("GET", "/api/ext/itsm/meta", expected=401)
        self.request("POST", "/api/ext/itsm/ticket", {"type": "request"},
                     self.viewer, expected=403)
        meta = self.request("GET", "/api/ext/itsm/meta", sid=self.viewer)
        self.assertEqual(len(meta["types"]), 4)
        ticket = self.create_ticket()
        self.assertTrue(ticket["id"].startswith("tk-"))
        self.assertEqual(ticket["priority"], "P2")
        listed = self.request("GET", "/api/ext/itsm/tickets?page=1&size=10",
                              sid=self.writer)
        self.assertEqual(listed["total"], 1)
        detail = self.request("GET", "/api/ext/itsm/ticket?id=" + ticket["id"],
                              sid=self.writer)
        self.assertEqual(detail["id"], ticket["id"])
        self.assertEqual(detail["priority"], "P2")
        workbench = self.request("GET", "/api/ext/workbench/v2?days=7", sid=self.writer)
        self.assertIn("itsm", workbench)
        self.assertIn("sre", workbench)
        self.assertGreaterEqual(workbench["itsm"]["queue_backlog"], 0)

    def test_status_machine_assign_comment_and_stats(self):
        ticket = self.create_ticket(title="状态机")
        tid = ticket["id"]
        self.request("POST", "/api/ext/itsm/ticket/assign", {
            "id": tid, "assignee": "viewer_wang", "mode": "user"}, self.writer)
        self.request("POST", "/api/ext/itsm/ticket/transition", {
            "id": tid, "to": "in_progress", "body": "开始处理"}, self.writer)
        self.request("POST", "/api/ext/itsm/ticket/event", {
            "id": tid, "kind": "comment", "body": "已定位为证书过期",
            "visibility": "public"}, self.writer)
        detail = self.request("GET", "/api/ext/itsm/ticket?id=" + tid, sid=self.writer)
        self.assertEqual(detail["status"], "in_progress")
        self.assertTrue(detail["first_response_at"])
        kinds = [item["kind"] for item in detail["events"]]
        self.assertIn("comment", kinds)
        self.request("POST", "/api/ext/itsm/ticket/transition", {
            "id": tid, "to": "resolved", "body": "已续期"}, self.writer)
        stats = self.request("GET", "/api/ext/itsm/stats", sid=self.writer)
        self.assertGreaterEqual(stats["total"], 1)
        self.assertIn("by_status", stats)

    def test_from_alert_idempotent_and_tenant_isolation(self):
        first = self.request("POST", "/api/ext/itsm/ticket/from_alert", {
            "alert_id": "alert-r4-1", "title": "磁盘满", "level": "严重",
            "system": "db-01", "impact_scope": "订单库"}, self.writer)
        second = self.request("POST", "/api/ext/itsm/ticket/from_alert", {
            "alert_id": "alert-r4-1", "title": "磁盘满", "level": "严重",
            "system": "db-01", "impact_scope": "订单库"}, self.writer)
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["ticket_id"], second["ticket_id"])
        self.assertEqual(first["priority"], "P2")
        foreign = self.request("POST", "/api/ext/itsm/ticket", {
            "type": "request", "title": "其他租户", "catalog_item": "VPN"},
            self.other)
        self.request("GET", "/api/ext/itsm/ticket?id=" + foreign["id"],
                     sid=self.writer, expected=404)
        foreign_list = self.request("GET", "/api/ext/itsm/tickets", sid=self.other)
        self.assertEqual(foreign_list["total"], 1)

    def test_queue_sla_kb_and_validation_errors(self):
        self.request("POST", "/api/ext/itsm/ticket", {
            "type": "request", "title": "缺字段"}, self.writer, expected=400)
        self.request("POST", "/api/ext/itsm/ticket", {
            "type": "unknown", "title": "类型错误"}, self.writer, expected=400)
        queue = self.request("POST", "/api/ext/itsm/queue", {
            "name": "一线支持", "members": ["viewer_wang"],
            "services": ["VPN"], "assign_strategy": "round_robin"}, self.writer)
        self.assertTrue(queue["id"])
        queues = self.request("GET", "/api/ext/itsm/queue", sid=self.writer)
        self.assertTrue(any(item["id"] == queue["id"] for item in queues["queues"]))
        sla = self.request("POST", "/api/ext/itsm/sla", {
            "name": "P3 标准", "response_min": 60, "resolve_min": 600}, self.writer)
        self.assertTrue(sla["id"])
        slas = self.request("GET", "/api/ext/itsm/sla", sid=self.writer)
        self.assertTrue(any(item["id"] == sla["id"] for item in slas["slas"]))
        kb = self.request("GET", "/api/ext/itsm/kb/suggest?q=VPN", sid=self.writer)
        self.assertIn("recommendations", kb)
        self.request("GET", "/api/ext/itsm/unknown", sid=self.writer, expected=404)
        self.request("POST", "/api/ext/itsm/unknown", {}, self.writer, expected=404)


if __name__ == "__main__":
    unittest.main()
