# -*- coding: utf-8 -*-
"""R6 电信契合缺口补齐：HTTP 集成契约。

覆盖探活端点、重保计划（创建/流转/战报）、告警治理管道
（静默/压缩/风暴/RCA）、数据接入（通道/令牌/限流/推送）、
安全合规（脱敏/策略/清单）与 telecom-console 页面路由。
"""
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from service import api
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM


class TelecomHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/telecom.db")
        self.addCleanup(lambda: self.repo.conn.close())
        self.iam = IAM(self.repo)
        self.platform = PlatformService(self.repo, None, iam=self.iam)
        web_dir = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "web")
        self.context = patch.object(api, "APP", {
            "iam": self.iam, "ext": self.platform, "repo": self.repo,
            "web_dir": web_dir})
        self.context.start()
        self.addCleanup(self.context.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.admin = self.iam.sessions.create("admin", "hq")

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()

    def request(self, method, path, payload=None, sid=None, expected=200):
        connection = http.client.HTTPConnection(*self.server.server_address,
                                                timeout=10)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        connection.request(method, path,
                           json.dumps(payload) if payload is not None else None,
                           headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        self.assertEqual(response.status, expected,
                         "%s %s -> %s %s" % (method, path,
                                             response.status, raw[:200]))
        return json.loads(raw) if raw else {}

    # ---------- 探活端点 ----------
    def test_healthz_readyz(self):
        body = self.request("GET", "/healthz")
        self.assertTrue(body["ok"])
        self.assertGreaterEqual(body["uptime"], 0)
        body = self.request("GET", "/readyz")
        self.assertTrue(body["ok"])
        self.assertEqual(body["db"], "up")

    def test_telecom_console_page(self):
        # 页面路由返回 HTML（非 JSON），单独探测状态码
        connection = http.client.HTTPConnection(*self.server.server_address,
                                                timeout=10)
        connection.request("GET", "/telecom-console",
                           headers={"Cookie": "sid=" + self.admin})
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        self.assertEqual(response.status, 200, raw[:120])
        self.assertIn(b"telecom", raw.lower())

    # ---------- 重保模式 ----------
    def test_assurance_full_chain(self):
        now = time.time()
        created = self.request(
            "POST", "/api/ext/assurance/plan",
            {"name": "两会重保", "level": "特级", "owner": "值班长",
             "start_ts": now - 3600, "end_ts": now + 3600,
             "systems": ["crm", "billing"]}, sid=self.admin)
        pid = created["plan"]["id"]
        listed = self.request("GET", "/api/ext/assurance/plans",
                              sid=self.admin)["plans"]
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["in_window"])
        self.assertEqual(listed[0]["level"], "特级")
        self.request("POST", "/api/ext/assurance/log",
                     {"id": pid, "action": "启动保障",
                      "detail": "双人到岗"}, sid=self.admin)
        detail = self.request("GET", "/api/ext/assurance/plan?id=" + pid,
                              sid=self.admin)
        self.assertGreaterEqual(len(detail["logs"]), 1)
        closed = self.request("POST", "/api/ext/assurance/plan/close",
                              {"id": pid}, sid=self.admin)
        report = closed["report"]
        self.assertIn("by_sev", report)
        self.assertIn("timeline", report)

    def test_assurance_validation(self):
        self.request("POST", "/api/ext/assurance/plan",
                     {"name": "", "level": "特级"}, sid=self.admin,
                     expected=400)
        self.request("GET", "/api/ext/assurance/plan?id=as-none",
                     sid=self.admin, expected=404)

    # ---------- 告警治理 ----------
    def test_alertgov_pipeline_via_http(self):
        now = time.time()
        self.request("POST", "/api/ext/alertgov/silence",
                     {"sys": "legacy", "level": "all",
                      "start_ts": now - 60, "end_ts": now + 3600,
                      "reason": "退役系统静默"}, sid=self.admin)
        silenced = self.request(
            "POST", "/api/ext/alertgov/process",
            {"alert": {"ts": now, "system": "legacy", "rule": "cpu_high",
                       "level": "high", "message": "已静默"}}, sid=self.admin)
        self.assertIn("silenced", silenced["actions"])
        compressed = 0
        for _ in range(3):
            out = self.request(
                "POST", "/api/ext/alertgov/process",
                {"alert": {"ts": now, "system": "crm", "rule": "latency_p99",
                           "level": "critical", "message": "p99 超阈值"}},
                sid=self.admin)
            compressed += 1 if "compressed" in out["actions"] else 0
        self.assertGreaterEqual(compressed, 2, "重复告警应被压缩")
        stats = self.request("GET", "/api/ext/alertgov/stats?days=1",
                             sid=self.admin)
        self.assertGreaterEqual(stats["totals"]["silenced"], 1)
        self.assertGreaterEqual(stats["totals"]["compressed"], 2)

    def test_alertgov_rca_confirm(self):
        now = time.time()
        for i in range(3):
            self.request("POST", "/api/ext/alertgov/process",
                         {"alert": {"ts": now, "system": "billing",
                                    "rule": "r%d" % i, "level": "critical",
                                    "message": "x"}}, sid=self.admin)
        rcas = self.request("GET", "/api/ext/alertgov/rcas?status=open",
                            sid=self.admin)["rcas"]
        self.assertTrue(rcas)
        self.request("POST", "/api/ext/alertgov/rca/confirm",
                     {"id": rcas[0]["id"], "by": "admin"}, sid=self.admin)
        confirmed = self.request("GET", "/api/ext/alertgov/rcas?status=confirmed",
                                 sid=self.admin)["rcas"]
        self.assertEqual(len(confirmed), 1)

    # ---------- 数据接入 ----------
    def test_ingest_channel_lifecycle(self):
        created = self.request(
            "POST", "/api/ext/ingest/channel",
            {"key": "netmgr", "name": "网管北向", "protocol": "webhook",
             "rate_per_sec": 50, "desc": "省网管告警推送"}, sid=self.admin)
        token = created["token"]
        self.assertTrue(token)
        channels = self.request("GET", "/api/ext/ingest/channels",
                                sid=self.admin)["channels"]
        self.assertEqual(len(channels), 1)
        self.assertNotIn(token, json.dumps(channels), "列表中令牌必须脱敏")
        pushed = self.request(
            "POST", "/api/ext/ingest/channel/test",
            {"id": created["channel"]["id"]}, sid=self.admin)
        self.assertGreaterEqual(pushed.get("accepted", 0), 1)
        self.request("POST", "/api/ext/ingest/channel/rotate",
                     {"id": created["channel"]["id"]}, sid=self.admin)
        stats = self.request("GET", "/api/ext/ingest/stats?days=1",
                             sid=self.admin)
        received = sum(b.get("received", 0) for b in stats["series"])
        self.assertGreaterEqual(received, 1, "接入统计应包含测试推送: %s" % stats)
        self.request("POST", "/api/ext/ingest/channel/disable",
                     {"id": created["channel"]["id"]}, sid=self.admin)
        listed = self.request("GET", "/api/ext/ingest/channels",
                              sid=self.admin)["channels"]
        self.assertFalse(listed[0]["enabled"])

    # ---------- 安全合规 ----------
    def test_security_mask_and_checklist(self):
        self.request("POST", "/api/ext/security/mask-config",
                     {"enabled": True}, sid=self.admin)
        masked = self.request(
            "GET", "/api/ext/security/mask-text?text=%E5%80%BC%E7%8F%AD%E7%94%B5%E8%AF%9D13812345678",
            sid=self.admin)
        self.assertIn("****", json.dumps(masked))
        policy = self.request("GET", "/api/ext/security/login-policy",
                              sid=self.admin)
        self.assertIn("min_length", json.dumps(policy))
        checklist = self.request("GET", "/api/ext/security/checklist",
                                 sid=self.admin)
        self.assertGreaterEqual(checklist["total"], 12)
        self.assertIn("score", checklist)
        self.request("POST", "/api/ext/security/checklist/note",
                     {"item_id": "sec-https", "note": "已挂 SLB 终结 TLS"},
                     sid=self.admin)

    def test_security_requires_auth(self):
        self.request("GET", "/api/ext/security/checklist", expected=401)

    # ---------- 门户入口可达性（R6 入口补齐契约） ----------
    def test_portal_menu_has_telecom_entry(self):
        """门户侧栏必须存在「电信增强」顶级模块，四个分区入口齐全。"""
        me = self.request("GET", "/api/me", sid=self.admin)
        mod = next((m for m in me["menu"] if m["key"] == "telecom"), None)
        self.assertIsNotNone(mod, "门户菜单缺少 telecom 模块")
        self.assertEqual(mod["title"], "电信增强")
        self.assertEqual([s["key"] for s in mod["sub"]],
                         ["assurance", "gov", "ingest", "security"])
        self.assertEqual([s["title"] for s in mod["sub"]],
                         ["重保模式", "告警治理", "数据接入", "安全合规"])

    def test_all_builtin_roles_can_see_telecom_entry(self):
        """内置角色随版本自动补齐 telecom:view，非超管也能在侧栏看到入口。"""
        for uname in ("ops_admin", "dev_zhang", "operator_li", "viewer_wang"):
            sid = self.iam.sessions.create(uname, "hq")
            me = self.request("GET", "/api/me", sid=sid)
            keys = [m["key"] for m in me["menu"]]
            self.assertIn("telecom", keys, "%s 看不到电信增强入口" % uname)

    def test_telecom_view_and_frontend_entry_contract(self):
        """入口契约：views 映射 focus + ops-console 四深链 + app.js solo 收敛。"""
        from service.views import OPS_CONSOLE_SUBS, OPS_CONSOLE_TITLES
        expect = {"assurance": "telecom-assurance", "gov": "telecom-gov",
                  "ingest": "telecom-ingest", "security": "telecom-security"}
        for sub, focus in expect.items():
            self.assertEqual(OPS_CONSOLE_SUBS.get(("telecom", sub)), focus)
            self.assertIn(focus, OPS_CONSOLE_TITLES)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "web", "ops-console.js"), encoding="utf-8") as fh:
            oc = fh.read()
        for sec in expect:
            self.assertIn("/telecom-console?sec=" + sec, oc,
                          "ops-console 缺少 %s 深链" % sec)
        with open(os.path.join(root, "web", "app.js"), encoding="utf-8") as fh:
            app = fh.read()
        self.assertIn('module==="telecom"', app,
                      "门户打开 telecom 模块需带 solo 收敛到电信增强组")


if __name__ == "__main__":
    unittest.main()
