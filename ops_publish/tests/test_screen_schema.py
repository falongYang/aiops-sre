# -*- coding: utf-8 -*-
"""Schema v2 迁移 / 归一化 / 校验 / 数据源目录契约测试（对应设计第三节、第七节）。"""
import json
import math
import os
import re
import unittest

from service import screen_schema as SS

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")

CORE_TYPES = {
    "metric-card", "line", "area", "bar", "hbar", "pie", "donut", "table",
    "scroll-list", "text", "clock", "date", "progress", "liquid", "heatmap",
    "image", "iframe", "divider",
}
EXT_TYPES = {"rank", "sparkline", "lights", "topo"}
COMPAT_TYPES = {"chart", "echart2d", "echart3d"}


def _panel(source="alert_analysis_trend", **extra):
    p = {"source": source, "title": "T", "span": 1, "params": {}, "link": False}
    p.update(extra)
    return p


def _component(**extra):
    c = {
        "id": "c1", "type": "line", "x": 0, "y": 0, "w": 300, "h": 160, "z": 1,
        "locked": False, "hidden": False,
        "style": {"title": "t"}, "props": {},
        "data": {"source": "alert_analysis_trend", "params": {}},
    }
    c.update(extra)
    return c


def _v2(pages=None, **extra):
    d = {"version": 2, "name": "n", "size": {"w": 1920, "h": 1080},
         "pages": pages if pages is not None else [
             {"id": "p1", "name": "主页", "refreshSec": 15,
              "components": [_component()]}]}
    d.update(extra)
    return d


class MigrateV1Tests(unittest.TestCase):
    def test_empty_inputs_become_single_empty_page(self):
        for raw in (None, [], {}, "", 123):
            v2 = SS.migrate(raw)
            self.assertEqual(v2["version"], 2)
            self.assertEqual(v2["size"], SS.DEFAULT_SIZE)
            self.assertEqual(len(v2["pages"]), 1)
            self.assertEqual(v2["pages"][0]["id"], "p1")
            self.assertEqual(v2["pages"][0]["components"], [])

    def test_v1_array_infers_types_and_keeps_title_params(self):
        raw = [
            {"source": "workbench_kpi", "title": "KPI", "span": 3},
            {"source": "alert_list_table", "title": "告警", "span": 2,
             "params": {"limit": 10}, "maxRows": 8},
            {"source": "cmdb_topo_global", "title": "拓扑", "span": 1},
            {"source": "bizops_ops", "title": "iframe", "span": 3},
            {"source": "s3d_flyline", "title": "3D", "span": 3},
            {"source": "echart_alert_trend", "title": "2D", "span": 3},
        ]
        comps = SS.migrate(raw)["pages"][0]["components"]
        self.assertEqual([c["type"] for c in comps],
                         ["metric-card", "table", "topo", "iframe",
                          "echart3d", "echart2d"])
        self.assertEqual(comps[0]["style"]["title"], "KPI")
        self.assertEqual(comps[1]["data"]["params"], {"limit": 10})
        self.assertEqual(comps[1]["props"]["maxRows"], 8)
        self.assertEqual(comps[1]["data"]["transform"]["limit"], 8)

    def test_auto_layout_12_column_span_widths(self):
        raw = [_panel(span=1, title="a"), _panel(span=2, title="b"),
               _panel(span=3, title="c")]
        comps = SS.migrate(raw)["pages"][0]["components"]
        self.assertAlmostEqual(comps[0]["w"], 613, delta=3)
        self.assertAlmostEqual(comps[1]["w"], 1243, delta=3)
        self.assertEqual(comps[2]["w"], 1872)
        self.assertEqual(comps[0]["x"], 24)
        self.assertEqual(comps[0]["y"], 24)
        self.assertEqual(comps[0]["h"], 260)
        # span2 接在 span1 右侧同一行；span3 换行
        self.assertEqual(comps[1]["y"], 24)
        self.assertGreater(comps[1]["x"], comps[0]["x"])
        self.assertEqual(comps[2]["y"], 24 + 260 + 16)

    def test_span_values_are_clamped(self):
        raw = [_panel(span=0), _panel(span=-1), _panel(span=99),
               _panel(span="bad")]
        comps = SS.migrate(raw)["pages"][0]["components"]
        widths = [c["w"] for c in comps]
        self.assertAlmostEqual(widths[0], 613, delta=3)
        self.assertAlmostEqual(widths[1], 613, delta=3)
        self.assertEqual(widths[2], 1872)
        self.assertAlmostEqual(widths[3], 613, delta=3)

    def test_auto_layout_ignores_pos(self):
        raw = {"panels": [_panel(span=1, pos={"x": 1, "y": 2, "w": 3, "h": 4})],
               "layout": "auto"}
        comp = SS.migrate(raw)["pages"][0]["components"][0]
        self.assertEqual((comp["x"], comp["y"]), (24, 24))
        self.assertAlmostEqual(comp["w"], 613, delta=3)

    def test_free_layout_scales_canvas_to_1920(self):
        raw = {"panels": [_panel(span=3, pos={"x": 100, "y": 50, "w": 400,
                                              "h": 200})],
               "layout": "free", "canvas": {"w": 1600, "h": 900}}
        comp = SS.migrate(raw)["pages"][0]["components"][0]
        self.assertEqual((comp["x"], comp["y"], comp["w"], comp["h"]),
                         (120, 64, 480, 240))

    def test_free_layout_rounds_to_8px_and_clamps(self):
        raw = {"panels": [_panel(span=3, pos={"x": 13, "y": 13, "w": 100,
                                              "h": 100})],
               "layout": "free", "canvas": {"w": 1600, "h": 900}}
        comp = SS.migrate(raw)["pages"][0]["components"][0]
        self.assertEqual(comp["x"] % 8, 0)
        self.assertEqual(comp["y"] % 8, 0)
        self.assertEqual(comp["w"] % 8, 0)
        self.assertEqual(comp["h"] % 8, 0)

        bad = {"panels": [_panel(span=3, pos={"x": -999, "y": 99999,
                                              "w": 99999, "h": 99999})],
               "layout": "free", "canvas": {"w": 1600, "h": 900}}
        card = SS.migrate(bad)["pages"][0]["components"][0]
        self.assertEqual(card["x"], 0)
        self.assertLessEqual(card["y"] + card["h"], 1080)
        self.assertLessEqual(card["w"], 1920)
        self.assertLessEqual(card["h"], 1080)

    def test_free_layout_missing_or_bad_pos_uses_flow_fallback(self):
        raw = {"panels": [_panel(span=3), _panel(span=1, pos="bad"),
                          _panel(span=1, pos={})],
               "layout": "free", "canvas": {"w": 1600, "h": 900}}
        comps = SS.migrate(raw)["pages"][0]["components"]
        self.assertEqual(comps[0]["x"], 24)
        self.assertEqual(comps[0]["y"], 24)
        self.assertEqual(comps[0]["w"], 1872)
        self.assertGreater(comps[1]["w"], 0)
        self.assertGreater(comps[2]["w"], 0)

    def test_missing_and_inverted_canvas(self):
        pos = {"x": 0, "y": 0, "w": 1600, "h": 900}
        no_canvas = {"panels": [_panel(pos=pos)], "layout": "free"}
        comp = SS.migrate(no_canvas)["pages"][0]["components"][0]
        self.assertEqual((comp["w"], comp["h"]), (1920, 1080))

        inverted = {"panels": [_panel(pos=pos)], "layout": "free",
                    "canvas": {"w": 900, "h": 1600}}
        comp2 = SS.migrate(inverted)["pages"][0]["components"][0]
        self.assertEqual((comp2["w"], comp2["h"]), (1920, 1080))

    def test_link_token_and_link_flag(self):
        raw = [_panel(source="metric_detail_kpi",
                      params={"sys": "$link", "other": 1}, link=False),
               _panel(source="metric_detail_trend",
                      params={"sys": "容器平台"}, link=True)]
        comps = SS.migrate(raw)["pages"][0]["components"]
        self.assertTrue(comps[0]["link"])
        self.assertEqual(comps[0]["data"]["params"]["sys"], "")
        self.assertEqual(comps[0]["data"]["params"]["other"], 1)
        self.assertTrue(comps[1]["link"])
        self.assertEqual(comps[1]["data"]["params"]["sys"], "容器平台")

    def test_invalid_and_valid_drill(self):
        raw = [_panel(drill={"module": "alert"}),
               _panel(drill={"module": "http://evil", "sub": "x"}),
               _panel(drill={"module": "alert", "sub": "analysis",
                             "params": {"system": "A"}})]
        comps = SS.migrate(raw)["pages"][0]["components"]
        self.assertIsNone(comps[0]["drill"])
        self.assertIsNone(comps[1]["drill"])
        self.assertEqual(comps[2]["drill"]["module"], "alert")
        self.assertEqual(comps[2]["drill"]["params"], {"system": "A"})

    def test_unknown_source_is_dropped_with_warning(self):
        warnings = []
        raw = [{"source": "not_exists"}, _panel()]
        v2 = SS.migrate(raw, warnings)
        self.assertEqual(len(v2["pages"][0]["components"]), 1)
        self.assertEqual(len(warnings), 1)
        self.assertIn("not_exists", warnings[0])

    def test_duplicate_page_and_component_ids_are_regenerated(self):
        raw = {"panels": [_panel(id="dup"), _panel(id="dup"),
                          _panel(id="dup")]}
        comps = SS.migrate(raw)["pages"][0]["components"]
        ids = [c["id"] for c in comps]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[0], "dup")

        v2 = SS.normalize({"version": 2, "size": {"w": 1920, "h": 1080},
                           "pages": [
                               {"id": "p", "components": [_component(id="x")]},
                               {"id": "p", "components": [_component(id="x")]},
                           ]})
        self.assertEqual(len({p["id"] for p in v2["pages"]}), 2)
        self.assertEqual(len({p["components"][0]["id"] for p in v2["pages"]}), 2)

    def test_v2_is_idempotent(self):
        raw = _v2(pages=[
            {"id": "p1", "name": "主页", "refreshSec": 30,
             "components": [_component(id="a", x=1, y=2, w=100, h=80)]},
            {"id": "p2", "name": "第二页", "refreshSec": 0,
             "components": [_component(id="b", type="table")]},
        ])
        once = SS.normalize(raw)
        twice = SS.normalize(once)
        self.assertEqual(once, twice)
        self.assertEqual(json.loads(json.dumps(once, ensure_ascii=False)), once)

    def test_coordinate_size_refresh_clamp_and_bool(self):
        raw = {"version": 2, "size": {"w": 1920, "h": 1080},
               "pages": [{"id": "p1", "refreshSec": 999999,
                          "components": [_component(
                              x=-50, y=99999, w=10, h=20, z=-3,
                              locked="yes", hidden="false",
                              data={"source": "alert_analysis_trend",
                                    "refreshSec": -9})]}]}
        page = SS.normalize(raw)["pages"][0]
        comp = page["components"][0]
        self.assertEqual(page["refreshSec"], SS.MAX_REFRESH_SEC)
        self.assertEqual(comp["w"], SS.MIN_COMPONENT_W)
        self.assertEqual(comp["h"], SS.MIN_COMPONENT_H)
        self.assertEqual(comp["x"], 0)
        self.assertLessEqual(comp["y"] + comp["h"], 1080)
        self.assertEqual(comp["z"], 0)
        self.assertTrue(comp["locked"])
        self.assertFalse(comp["hidden"])
        self.assertEqual(comp["data"]["refreshSec"], 0)

    def test_unknown_type_is_kept_for_strict_write(self):
        v2 = SS.normalize(_v2(pages=[
            {"id": "p1", "components": [_component(type="bogus")]}]))
        self.assertEqual(v2["pages"][0]["components"][0]["type"], "bogus")


class ValidateTests(unittest.TestCase):
    def test_valid_v2_has_no_errors(self):
        self.assertEqual(SS.validate(SS.normalize(_v2())), [])

    def test_non_object_and_bad_version_size(self):
        self.assertEqual(SS.validate("x")[0]["path"], "$")
        errs = SS.validate({"version": 1, "size": {"w": 0, "h": -1},
                            "pages": []})
        paths = {e["path"] for e in errs}
        self.assertIn("version", paths)
        self.assertIn("size.w", paths)
        self.assertIn("size.h", paths)
        self.assertIn("pages", paths)

    def test_pages_max_and_empty(self):
        self.assertTrue(SS.validate(_v2(pages=[])))
        ok = _v2(pages=[{"id": "p%d" % i, "components": []}
                        for i in range(SS.MAX_PAGES)])
        self.assertEqual(SS.validate(ok), [])
        over = _v2(pages=[{"id": "p%d" % i, "components": []}
                          for i in range(SS.MAX_PAGES + 1)])
        errs = SS.validate(over)
        self.assertTrue(any(e["path"] == "pages" and "20" in e["msg"]
                            for e in errs))

    def test_components_max(self):
        ok = _v2(pages=[{"id": "p1", "components":
                         [_component(id="c%d" % i)
                          for i in range(SS.MAX_COMPONENTS)]}])
        self.assertEqual(SS.validate(ok), [])
        over = _v2(pages=[{"id": "p1", "components":
                           [_component(id="c%d" % i)
                            for i in range(SS.MAX_COMPONENTS + 1)]}])
        errs = SS.validate(over)
        self.assertTrue(any(e["path"] == "pages[0].components"
                            and "200" in e["msg"] for e in errs))

    def test_type_whitelist_and_error_path(self):
        errs = SS.validate(_v2(pages=[
            {"id": "p1", "components": [_component(type="bogus")]}]))
        self.assertEqual(errs[0]["path"], "pages[0].components[0].type")

    def test_coordinate_nan_and_min_size(self):
        comp = _component(x=float("nan"), y=float("inf"), w=10, h=20)
        errs = SS.validate(_v2(pages=[{"id": "p1", "components": [comp]}]))
        paths = {e["path"] for e in errs}
        for key in ("x", "y", "w", "h"):
            self.assertIn("pages[0].components[0]." + key, paths)

    def test_source_unknown_and_static_allowed(self):
        bad = SS.validate(_v2(pages=[{"id": "p1", "components": [
            _component(data={"source": "nope", "params": {}})]}]))
        self.assertEqual(bad[0]["path"], "pages[0].components[0].data.source")

        static = _component(type="text", data={"source": "",
                                               "static": {"text": "hi"}})
        self.assertEqual(SS.validate(_v2(pages=[
            {"id": "p1", "components": [static]}])), [])

    def test_style_props_data_must_be_objects(self):
        comp = _component(style="x", props=[], data="y")
        paths = {e["path"] for e in SS.validate(_v2(pages=[
            {"id": "p1", "components": [comp]}]))}
        for key in ("style", "props", "data"):
            self.assertIn("pages[0].components[0]." + key, paths)

    def test_refresh_sec_bounds(self):
        page = {"id": "p1", "refreshSec": 9999,
                "components": [_component(data={
                    "source": "alert_analysis_trend", "refreshSec": 9999})]}
        paths = {e["path"] for e in SS.validate(_v2(pages=[page]))}
        self.assertIn("pages[0].refreshSec", paths)
        self.assertIn("pages[0].components[0].data.refreshSec", paths)

    def test_normalize_and_validate_v1_and_invalid_v2(self):
        v2, errs = SS.normalize_and_validate([_panel()])
        self.assertEqual(errs, [])
        self.assertEqual(v2["version"], 2)

        v2, errs = SS.normalize_and_validate(_v2(pages=[
            {"id": "p1", "components": [_component(type="bogus")]}]))
        self.assertTrue(errs)
        self.assertEqual(v2["pages"][0]["components"][0]["type"], "bogus")


class CatalogTests(unittest.TestCase):
    def test_catalog_shape_count_and_unique_keys(self):
        cat = SS.catalog()
        self.assertEqual(cat["version"], 2)
        sources = cat["sources"]
        self.assertGreaterEqual(len(sources), 40)
        self.assertEqual(len(sources), len(SS.SOURCE_CATALOG))
        keys = [s["key"] for s in sources]
        self.assertEqual(len(keys), len(set(keys)))
        for item in sources:
            for field in ("key", "title", "group", "kind", "needsSys",
                          "paramSchema", "refreshSec"):
                self.assertIn(field, item)
            self.assertIsInstance(item["needsSys"], bool)
            self.assertIsInstance(item["paramSchema"], dict)
            self.assertGreaterEqual(item["refreshSec"], 0)

    def test_catalog_keys_exist_in_screen_common_sources(self):
        with open(os.path.join(WEB_DIR, "screen-common.js"), encoding="utf-8") as f:
            js = f.read()
        missing = []
        for item in SS.SOURCE_CATALOG:
            if not re.search(r'"%s"\s*:\s*\{' % re.escape(item["key"]), js):
                missing.append(item["key"])
        self.assertEqual(missing, [], "SOURCE_CATALOG 存在未登记数据源：%s" % missing)

    def test_param_schema_rules(self):
        by_key = {s["key"]: s for s in SS.SOURCE_CATALOG}
        self.assertEqual(by_key["metric_detail_kpi"]["needsSys"], True)
        self.assertEqual(by_key["metric_detail_kpi"]["paramSchema"]["sys"]["type"],
                         "string")
        heat = by_key["s3d_alert_heat"]["paramSchema"]
        self.assertEqual(heat["hours"]["enum"], [6, 12, 24, 48])
        self.assertEqual(heat["hours"]["type"], "integer")
        self.assertEqual(by_key["cmdb_topo_global"]["paramSchema"]["depth"]["type"],
                         "integer")
        self.assertEqual(by_key["s3d_metric_scatter"]["paramSchema"]["metric_key"]["type"],
                         "string")
        self.assertEqual(by_key["s3d_alert_heat"]["refreshSec"], 60)
        self.assertEqual(by_key["alert_analysis_trend"]["refreshSec"], 30)
        self.assertEqual(by_key["alert_list_table"]["refreshSec"], 60)

    def test_type_whitelist_complete(self):
        self.assertEqual(len(SS.TYPE_WHITELIST), 25)
        self.assertEqual(len(CORE_TYPES), 18)
        self.assertTrue(CORE_TYPES <= SS.TYPE_SET)
        self.assertTrue(EXT_TYPES <= SS.TYPE_SET)
        self.assertTrue(COMPAT_TYPES <= SS.TYPE_SET)

    def test_catalog_returns_copies(self):
        first = SS.catalog()
        first["sources"][0]["title"] = "mutated"
        self.assertNotEqual(SS.catalog()["sources"][0]["title"], "mutated")


if __name__ == "__main__":
    unittest.main()
