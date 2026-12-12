# -*- coding: utf-8 -*-
"""R5 大屏 API 契约：数据源目录、v2 写入/读取、v1 自动迁移、校验 400、克隆与租户隔离。"""
import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from service import api
from service import screen_schema as SS
from service.db import Repo
from service.iam import IAM


def _v2_definition():
    return {
        "version": 2,
        "name": "契约看板",
        "size": {"w": 1920, "h": 1080},
        "theme": {"bg": "#0b1220", "accent": "#2AB381"},
        "linkage": {"enabled": True, "defaultSys": "crm"},
        "pages": [{
            "id": "p1", "name": "总览", "refreshSec": 30,
            "components": [{
                "id": "c1", "type": "metric-card",
                "x": 40, "y": 60, "w": 420, "h": 200, "z": 1,
                "style": {"title": "活跃告警", "showTitle": True},
                "props": {"unit": "条"},
                "data": {"source": "alert_analysis_level",
                         "params": {"hours": 24}, "refreshSec": 30},
                "link": False,
            }],
        }],
    }


class ScreenApiContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/screen.db")
        self.addCleanup(lambda: self.repo.conn.close())
        self.iam = IAM(self.repo)
        self.context = patch.object(api, "APP", {"iam": self.iam, "repo": self.repo})
        self.context.start()
        self.addCleanup(self.context.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.writer = self.iam.sessions.create("admin", "hq")
        self.other = self.iam.sessions.create("admin", "prov-a")

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()

    def request(self, method, path, payload=None, sid=None, expected=200):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        connection.request(method, path,
                           json.dumps(payload) if payload is not None else None,
                           headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, body)
        return body

    def create_dashboard(self, definition=None, name="契约看板", sid=None):
        return self.request("POST", "/api/dashboards", {
            "name": name,
            "definition": definition if definition is not None else _v2_definition(),
        }, sid or self.writer)

    # ---- 数据源目录 ----
    def test_sources_requires_auth(self):
        self.request("GET", "/api/screen/sources", expected=401)

    def test_sources_catalog_shape(self):
        body = self.request("GET", "/api/screen/sources", sid=self.writer)
        self.assertEqual(body["version"], 2)
        sources = body["sources"]
        self.assertGreaterEqual(len(sources), 40)
        keys = [s["key"] for s in sources]
        self.assertEqual(len(keys), len(set(keys)), "source key 必须唯一")
        for item in sources[:5]:
            for field in ("key", "title", "group", "kind"):
                self.assertTrue(item.get(field), "%s 缺 %s" % (item["key"], field))

    # ---- v2 写入/读取 ----
    def test_create_v2_roundtrip(self):
        created = self.create_dashboard()
        self.assertTrue(created["ok"])
        detail = self.request("GET", "/api/dashboards/" + created["id"],
                              sid=self.writer)["dashboard"]
        definition = detail["definition"]
        self.assertEqual(definition["version"], 2)
        self.assertEqual(definition["size"], {"w": 1920, "h": 1080})
        self.assertEqual(detail["linkage"]["defaultSys"], "crm")
        comp = definition["pages"][0]["components"][0]
        self.assertEqual(comp["type"], "metric-card")
        self.assertEqual(comp["x"], 40)
        self.assertEqual(comp["w"], 420)
        self.assertEqual(comp["data"]["source"], "alert_analysis_level")
        self.assertEqual(comp["data"]["params"], {"hours": 24})

    # ---- v1 自动迁移 ----
    def test_create_v1_list_migrates_to_flow_page(self):
        v1 = [{"source": "alert_analysis_top10", "span": 2, "title": "TOP10",
               "link": True, "params": {"hours": 12}}]
        created = self.create_dashboard(definition=v1)
        definition = self.request("GET", "/api/dashboards/" + created["id"],
                                  sid=self.writer)["dashboard"]["definition"]
        self.assertEqual(definition["version"], 2)
        self.assertEqual(len(definition["pages"]), 1)
        comp = definition["pages"][0]["components"][0]
        self.assertEqual(comp["data"]["source"], "alert_analysis_top10")
        self.assertEqual(comp["data"]["params"], {"hours": 12})
        self.assertTrue(comp["link"])
        self.assertGreaterEqual(comp["w"], comp["h"])

    def test_create_v1_free_layout_keeps_positions(self):
        v1 = {"panels": [{"source": "alert_analysis_top10", "title": "TOP10",
                          "pos": {"x": 0, "y": 0, "w": 900, "h": 320},
                          "params": {"hours": 12}}],
              "layout": "free", "canvas": {"w": 1920, "h": 1080},
              "linkage": {"enabled": True, "defaultSys": "crm"}}
        created = self.create_dashboard(definition=v1)
        detail = self.request("GET", "/api/dashboards/" + created["id"],
                              sid=self.writer)["dashboard"]
        self.assertEqual(detail["linkage"]["defaultSys"], "crm")
        comp = detail["definition"]["pages"][0]["components"][0]
        self.assertEqual(comp["x"], 0)
        self.assertEqual(comp["y"], 0)
        self.assertEqual(comp["w"] % 8, 0)
        self.assertEqual(comp["h"], 320)

    # ---- 写入严格校验 ----
    def test_invalid_definition_rejected(self):
        bad = _v2_definition()
        bad["pages"][0]["components"][0]["type"] = "unknown-type"
        body = self.request("POST", "/api/dashboards",
                            {"name": "坏看板", "definition": bad},
                            sid=self.writer, expected=400)
        self.assertIn("details", body)
        paths = [e["path"] for e in body["details"]]
        self.assertTrue(any("components[0].type" in p for p in paths), paths)

    def test_out_of_bounds_is_clamped_not_rejected(self):
        raw = _v2_definition()
        raw["pages"][0]["components"][0].update({"x": 99999, "y": -50, "w": 5, "h": 5})
        created = self.create_dashboard(definition=raw)
        comp = self.request("GET", "/api/dashboards/" + created["id"],
                            sid=self.writer)["dashboard"]["definition"][
                                "pages"][0]["components"][0]
        self.assertLessEqual(comp["x"], 1920)
        self.assertGreaterEqual(comp["y"], 0)
        self.assertGreaterEqual(comp["w"], 40)
        self.assertGreaterEqual(comp["h"], 32)

    # ---- 更新 / 克隆 / 发布 / 删除 ----
    def test_update_name_only_preserves_definition(self):
        created = self.create_dashboard()
        self.request("POST", "/api/dashboards/" + created["id"],
                     {"name": "改名"}, sid=self.writer)
        detail = self.request("GET", "/api/dashboards/" + created["id"],
                              sid=self.writer)["dashboard"]
        self.assertEqual(detail["name"], "改名")
        self.assertEqual(detail["definition"]["pages"][0]["components"][0]["type"],
                         "metric-card")

    def test_clone_publish_unpublish_delete(self):
        created = self.create_dashboard()
        cloned = self.request("POST", "/api/dashboards/%s/clone" % created["id"],
                              {"name": "副本"}, sid=self.writer)
        self.assertTrue(cloned["ok"])
        self.assertNotEqual(cloned["id"], created["id"])
        copy_def = self.request("GET", "/api/dashboards/" + cloned["id"],
                                sid=self.writer)["dashboard"]["definition"]
        self.assertEqual(copy_def["version"], 2)
        self.assertEqual(len(copy_def["pages"]), 1)
        self.request("POST", "/api/dashboards/%s/publish" % cloned["id"], {},
                     sid=self.writer)
        self.assertEqual(
            self.request("GET", "/api/dashboards/" + cloned["id"],
                         sid=self.writer)["dashboard"]["status"], "published")
        self.request("POST", "/api/dashboards/%s/unpublish" % cloned["id"], {},
                     sid=self.writer)
        self.request("POST", "/api/dashboards/%s/delete" % cloned["id"], {},
                     sid=self.writer)
        self.request("GET", "/api/dashboards/" + cloned["id"],
                     sid=self.writer, expected=404)

    # ---- 租户隔离 ----
    def test_tenant_isolation(self):
        created = self.create_dashboard()
        self.request("GET", "/api/dashboards/" + created["id"],
                     sid=self.other, expected=404)
        clone = self.request("POST", "/api/dashboards/%s/clone" % created["id"],
                             {}, sid=self.other, expected=404)
        self.assertEqual(clone["error"], "看板不存在")


if __name__ == "__main__":
    unittest.main()
