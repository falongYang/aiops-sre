# -*- coding: utf-8 -*-
"""R5 大屏设计器静态/DOM 契约测试（对应设计第五节、第八节、第九节）。"""
import os
import re
import unittest
from html.parser import HTMLParser

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")

CORE_TYPES = {
    "metric-card", "line", "area", "bar", "hbar", "pie", "donut", "table",
    "scroll-list", "text", "clock", "date", "progress", "liquid", "heatmap",
    "image", "iframe", "divider",
}
EXT_TYPES = {"rank", "sparkline", "lights", "topo"}
COMPAT_TYPES = {"chart", "echart2d", "echart3d"}


def _read(name):
    with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
        return f.read()


class _ShellParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.classes = set()
        self.scripts = []
        self.styles = []
        self.start_tags = []
        self.data_align = []
        self.data_view = []
        self.data_pane = []
        self.data_zoom = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.start_tags.append((tag, a))
        if a.get("id"):
            self.ids.append(a["id"])
        if a.get("class"):
            self.classes.update(a["class"].split())
        if tag == "script" and a.get("src"):
            self.scripts.append(a["src"])
        if tag == "link" and a.get("rel") == "stylesheet":
            self.styles.append(a.get("href", ""))
        if a.get("data-align"):
            self.data_align.append(a["data-align"])
        if a.get("data-view"):
            self.data_view.append(a["data-view"])
        if a.get("data-pane"):
            self.data_pane.append(a["data-pane"])
        if a.get("data-zoom"):
            self.data_zoom.append(a["data-zoom"])


class ShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("screen-builder.html")
        cls.parser = _ShellParser()
        cls.parser.feed(cls.html)
        cls.ids = set(cls.parser.ids)

    def test_three_column_shell_and_core_containers(self):
        for cls in ("sb-topbar", "sb-main", "sb-left", "sb-canvas", "sb-props"):
            self.assertIn(cls, self.parser.classes, "缺少三栏骨架类 %s" % cls)
        for dom_id in ("palette", "layerPanel", "viewport", "stage", "stageWrap",
                       "propsPanel", "pageTabs", "rulerX", "rulerY"):
            self.assertIn(dom_id, self.ids, "缺少设计器容器 #%s" % dom_id)

    def test_ids_are_unique(self):
        self.assertEqual(len(self.parser.ids), len(self.ids), "HTML id 必须唯一")

    def test_asset_order_uses_shared_contract(self):
        self.assertEqual(self.parser.styles, [
            "/static/design-tokens.css",
            "/static/design-system.css",
            "/static/screen-builder.css",
        ])
        self.assertEqual(self.parser.scripts, [
            "/static/ds-tokens.js",
            "/static/icons.js",
            "/static/screen-common.js",
            "/static/screen-builder.js",
        ])
        for src in self.parser.scripts:
            self.assertFalse(src.startswith(("http://", "https://")),
                             "设计器不得引入第三方远程脚本")

    def test_property_panel_has_three_tabs_and_v2_fields(self):
        self.assertEqual(set(self.parser.data_view), {"data", "style", "layout"})
        for dom_id in ("propsData", "propsStyle", "propsLayout", "fPageName",
                       "fPageRefresh", "fLinkDefault", "fSource", "paramFields",
                       "extraParams", "addParamBtn", "fStatic", "fRefreshSec",
                       "fSort", "fLimit", "fTitle", "fShowTitle", "fBg", "fColor",
                       "fAccent", "fRadius", "fOpacity", "fX", "fY", "fW", "fH",
                       "fZ", "fLocked", "fHidden", "drillCfg"):
            self.assertIn(dom_id, self.ids, "属性面板缺少 #%s" % dom_id)

    def test_toolbar_zoom_align_snap_grid_and_rulers(self):
        self.assertEqual(set(self.parser.data_zoom), {"fit", "50", "100"})
        self.assertTrue({"left", "hcenter", "right", "top", "vcenter",
                         "bottom", "disth", "distv"}.issubset(
                             set(self.parser.data_align)))
        self.assertIn("snapToggle", self.ids)
        self.assertIn("gridToggle", self.ids)
        self.assertIn("alignTools", self.ids)
        self.assertIn("selCount", self.ids)
        canvases = [a for t, a in self.parser.start_tags if t == "canvas"]
        self.assertEqual({c.get("id") for c in canvases}, {"rulerX", "rulerY"})
        self.assertTrue(all(c.get("height") == "20" or c.get("width") == "20"
                            for c in canvases))

    def test_left_tabs_layers_and_boards(self):
        self.assertEqual(set(self.parser.data_pane), {"palette", "layers", "boards"})
        for dom_id in ("leftTabs", "paletteSearch", "dashList", "tplList",
                       "newName", "createBtn", "refreshTplBtn"):
            self.assertIn(dom_id, self.ids, "左栏缺少 #%s" % dom_id)
        self.assertIn("data-layer-op", self.html)
        for op in ("top", "up", "down", "bottom", "lock", "hide", "delete"):
            self.assertIn('data-layer-op="%s"' % op, self.html)

    def test_preview_modal_and_drill_compat(self):
        for dom_id in ("previewOverlay", "previewStage", "previewTabs",
                       "previewOpenBtn", "previewCloseBtn", "sbModal",
                       "modalOk", "modalCancel", "sbToast"):
            self.assertIn(dom_id, self.ids, "缺少交互容器 #%s" % dom_id)
        self.assertIn("drill-cfg", self.html, "既有回归要求保留 drill-cfg")
        self.assertIn("drillCfg", self.ids)


class BuilderJsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = _read("screen-builder.js")
        cls.css = _read("screen-builder.css")

    def test_es5_and_no_third_party_framework(self):
        self.assertNotIn("=>", self.js, "设计器脚本必须保持 ES5")
        self.assertNotIn("`", self.js, "设计器脚本不得使用模板字符串")
        self.assertIsNone(re.search(r"(?m)^\s*(?:let|const)\s+", self.js),
                          "设计器脚本不得使用 let/const")
        self.assertNotIn("import ", self.js)
        self.assertNotIn("require(", self.js)

    def test_palette_covers_core_ext_and_compat_types(self):
        m = re.search(r"var PALETTE_TYPES = \[(.*?)\];", self.js, re.S)
        self.assertIsNotNone(m, "缺少 PALETTE_TYPES")
        types = re.findall(r'"([^"]+)"', m.group(1))
        self.assertEqual(len(types), 25)
        self.assertEqual(len(set(types)), 25)
        self.assertTrue(CORE_TYPES.issubset(types))
        self.assertTrue(EXT_TYPES.issubset(types))
        self.assertTrue(COMPAT_TYPES.issubset(types))

    def test_eight_way_handles_and_selection_box(self):
        m = re.search(r"var HANDLES = \[([^\]]+)\];", self.js)
        self.assertIsNotNone(m, "缺少 HANDLES 定义")
        handles = re.findall(r'"([^"]+)"', m.group(1))
        self.assertEqual(handles, ["nw", "n", "ne", "e", "se", "s", "sw", "w"])
        for h in handles:
            self.assertIn(".sb-handle.%s" % h, self.css, "缺少 %s 手柄样式" % h)
        self.assertIn(".sb-selbox", self.css)
        self.assertIn("data-handle", self.js)

    def test_canvas_grid_snap_and_smart_guides(self):
        self.assertIn("var GRID_STEP = 8;", self.js)
        self.assertIn("var SNAP = 8;", self.js)
        self.assertIn("var MIN_W = 40;", self.js)
        self.assertIn("var MIN_H = 32;", self.js)
        for name in ("snapMove", "resizeSnap", "showGuides", "hideGuides",
                     "sb-grid-on", "stageGuides", "stageMarquee"):
            self.assertIn(name, self.js, "缺少 %s" % name)
        self.assertIn(".sb-stage.sb-grid-on", self.css)
        self.assertIn(".sb-guide-v", self.css)
        self.assertIn(".sb-guide-h", self.css)

    def test_shared_screen_common_contract_is_used(self):
        for name in ("SC.renderPage", "SC.applyStageScale", "SC.scheduleRefresh",
                     "SC.TYPE_META", "SC.SOURCES", "SC.normalizeDefinition",
                     "ScreenCommon"):
            self.assertIn(name, self.js, "未接入共享契约 %s" % name)

    def test_stage_scale_host_and_renderer_lifecycle(self):
        self.assertIn("SC.applyStageScale(wrap, stage, size)", self.js)
        self.assertIn("function stopStageScale", self.js)
        self.assertIn("function cleanupRendered", self.js)
        self.assertIn("SC.scheduleRefresh([page], ctx)", self.js)
        self.assertIn("renderCompBody(body, comp, false, ctx.cycle)", self.js)

    def test_shortcuts_cover_history_clipboard_and_nudge(self):
        self.assertIn('doc.addEventListener("keydown"', self.js)
        self.assertIn("ev.ctrlKey || ev.metaKey", self.js)
        for key in ('"z"', '"y"', '"c"', '"v"', '"d"', '"a"', '"Escape"'):
            self.assertIn(key, self.js)
        self.assertIn('"Delete"', self.js)
        self.assertIn('"Backspace"', self.js)
        for key in ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"):
            self.assertIn(key, self.js)
        self.assertIn("state.spaceDown", self.js)
        self.assertIn("Ctrl+Z", _read("screen-builder.html"))

    def test_history_limits_undo_redo_and_dirty_guard(self):
        self.assertIn("var HISTORY_MAX = 50;", self.js)
        self.assertIn("var HISTORY_BYTES = 8 * 1024 * 1024;", self.js)
        for name in ("pushHistory", "restoreSnapshot", "undo", "redo",
                     "isDirty", "beforeunload", "confirmDialog"):
            self.assertIn(name, self.js)
        self.assertIn("离开设计器", self.js)

    def test_multi_page_guards_and_reorder(self):
        self.assertIn("var MAX_PAGES = 20;", self.js)
        self.assertIn("至少保留 1 页", self.js)
        self.assertIn("单页组件不能超过 200 个", self.js)
        for name in ("addPage", "deletePage", "switchPage", "onPageTabsDblClick",
                     "onPageTabsDragStart", "onPageTabsDrop", "refreshSec: 15"):
            self.assertIn(name, self.js)

    def test_layer_ops_alignment_and_z_order(self):
        for name in ("top", "up", "down", "bottom", "lock", "hide", "delete"):
            self.assertIn('"%s"' % name, self.js)
        for mode in ("left", "hcenter", "right", "top", "vcenter", "bottom",
                     "disth", "distv"):
            self.assertIn('mode === "%s"' % mode, self.js)
        self.assertIn("num(b.z, 0) - num(a.z, 0)", self.js)
        self.assertIn("clampComp", self.js)

    def test_v2_definition_defaults_and_normalization(self):
        for name in ("legacyToV2", "ensureDef", "flowPositions", "defaultDefinition"):
            self.assertIn(name, self.js)
        self.assertIn("d.version = 2;", self.js)
        self.assertIn("w: clamp(Math.round(num(size.w, 1920)), 320, 7680)", self.js)
        self.assertIn("h: clamp(Math.round(num(size.h, 1080)), 240, 4320)", self.js)
        for key in ("pages", "components", "linkage", "style", "props", "data",
                    "drill", "refreshSec"):
            self.assertIn(key, self.js)
        self.assertIn("normalizeDefinition", self.js)

    def test_persistence_and_preview_endpoints(self):
        for path in ("/api/screen/sources", "/api/screen_templates/", "/clone",
                     "/api/dashboards", "/publish", "/unpublish", "/delete",
                     "/screen-view?id="):
            self.assertIn(path, self.js, "缺少接口 %s" % path)
        self.assertIn('credentials: "same-origin"', self.js)
        self.assertIn("postJSON", self.js)
        self.assertIn("JSON.stringify(payload || {})", self.js)

    def test_preview_uses_local_definition_and_external_after_save(self):
        for name in ("openPreview", "renderPreview", "renderPreviewFallback",
                     "fitPreview", "previewOpenExternal", "saveDraft(true)"):
            self.assertIn(name, self.js)
        self.assertIn("SC.renderPage(stage, page, ctx)", self.js)
        self.assertIn("built.node.removeChild(built.selbox)", self.js)
        self.assertIn("built.node.removeChild(built.shield)", self.js)
        self.assertIn("shield: shield, selbox: selbox", self.js)

    def test_theme_uses_tokens_and_never_hardcodes_brand_green(self):
        for token in ("var(--ds-brand)", "var(--ds-surface)", "var(--ds-line)",
                      "var(--ds-bg)", "var(--ds-ink)"):
            self.assertIn(token, self.css)
        banned = re.compile(r"#(?:0A7F4B|2AB381|008844|34C77B|2DE19F)", re.I)
        self.assertIsNone(banned.search(self.css), "CSS 不得硬编码品牌绿")
        self.assertIsNone(banned.search(self.js), "JS 不得硬编码品牌绿")

    def test_responsive_three_column_layout(self):
        self.assertIn("@media (max-width:1280px)", self.css)
        self.assertIn("@media (max-width:1040px)", self.css)
        self.assertIn("width:272px", self.css)
        self.assertIn("width:320px", self.css)
        self.assertIn(".sb-props.no-sel .sb-comp-only", self.css)


if __name__ == "__main__":
    unittest.main()
