# -*- coding: utf-8 -*-
"""R5 大屏 v2 渲染引擎 / 全屏展示端静态契约测试（对应设计第六、八节）。

只读取前端源码文本，不启动浏览器；与 service.screen_schema 的
TYPE_WHITELIST / 常量交叉校验，防止前后端契约漂移。
"""
import os
import re
import unittest
from html.parser import HTMLParser

from service import screen_schema as SS

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")

CORE_TYPES = {
    "metric-card", "line", "area", "bar", "hbar", "pie", "donut", "table",
    "scroll-list", "text", "clock", "date", "progress", "liquid", "heatmap",
    "image", "iframe", "divider",
}
EXT_TYPES = {"rank", "sparkline", "lights", "topo"}
COMPAT_TYPES = {"chart", "echart2d", "echart3d"}
FORBIDDEN_BRAND_COLORS = ("#0a7f4b", "#008844", "#2ab381")

REQUIRED_EXPORTS = (
    "SOURCES", "RENDERERS", "TYPE_META",
    "renderPanel", "renderBoard", "renderPage", "renderComponent",
    "normalizeDefinition", "normalizeV2", "migrateDefinition", "buildDefinition",
    "applyTheme", "applyStageScale", "loadComponentData",
    "scheduleRefresh", "componentRefreshSec", "beginCycle",
    "fetchView", "clearCache",
    "resetLinkage", "setLinkedSys", "onLinkChange", "updateLinkBar",
    "ensure3DBatch", "clear3DBatch", "disposeEcharts", "webglOK",
    "spanColumns", "defaultPos", "loadSystems",
)


def _read(name):
    with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
        return f.read()


def _balanced_block(text, marker, start_offset=0):
    """读取 marker 之后第一个 '{' 开始的配对代码块（跳过字符串内括号）。"""
    i = text.find(marker, start_offset)
    if i < 0:
        raise AssertionError("未找到标记：%s" % marker)
    start = text.find("{", i)
    if start < 0:
        raise AssertionError("标记后缺少 '{'：%s" % marker)
    depth = 0
    quote = None
    escaped = False
    for j in range(start, len(text)):
        ch = text[j]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:j + 1]
    raise AssertionError("代码块未闭合：%s" % marker)


class _ShellParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.scripts = []
        self.styles = []
        self.attrs = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.attrs.append((tag, a))
        if a.get("id"):
            self.ids.append(a["id"])
        if tag == "script" and a.get("src"):
            self.scripts.append(a["src"])
        if tag == "link" and a.get("rel") == "stylesheet":
            self.styles.append(a.get("href", ""))


class RendererRegistryTests(unittest.TestCase):
    """RENDERERS / TYPE_META 必须覆盖 18 核心 + 4 扩展 + 3 兼容。"""

    @classmethod
    def setUpClass(cls):
        cls.js = _read("screen-common.js")
        cls.meta_block = _balanced_block(cls.js, "var TYPE_META =")

    def test_renderers_cover_all_whitelisted_types(self):
        assigned = re.findall(r'RENDERERS\["([^"]+)"\]\s*=', self.js)
        self.assertEqual(len(assigned), len(set(assigned)), "渲染器重复注册")
        self.assertEqual(set(assigned) & set(SS.TYPE_WHITELIST), set(SS.TYPE_WHITELIST),
                         "存在未注册渲染器的类型")
        self.assertIn("__placeholder", assigned, "未知类型应降级到占位渲染器")
        self.assertEqual(len(SS.TYPE_WHITELIST), 25)
        self.assertEqual(len(CORE_TYPES), 18)
        self.assertTrue(CORE_TYPES <= set(SS.TYPE_WHITELIST))

    def test_type_meta_has_title_group_size_schema(self):
        entries = re.findall(r'"([a-z0-9-]+)"\s*:\s*\{', self.meta_block)
        self.assertEqual(set(entries), set(SS.TYPE_WHITELIST),
                         "TYPE_META 键与后端白名单不一致")
        allowed_groups = {"数据", "图表", "文本", "媒体", "装饰", "拓扑", "兼容"}
        for name in sorted(SS.TYPE_WHITELIST):
            block = _balanced_block(self.meta_block, '"%s":' % name)
            self.assertIn("group:", block, "%s 缺 group" % name)
            self.assertIn("title:", block, "%s 缺 title" % name)
            self.assertRegex(block, r"defaultSize:\s*\{\s*w:\s*\d+,\s*h:\s*\d+\s*\}",
                             "%s 缺 defaultSize" % name)
            self.assertIn("propsSchema:", block, "%s 缺 propsSchema" % name)
            group = re.search(r'group:\s*"([^"]+)"', block)
            self.assertIsNotNone(group, "%s group 必须为字符串" % name)
            self.assertIn(group.group(1), allowed_groups, "%s group 非法" % name)

    def test_default_sizes_respect_minimums(self):
        for name in SS.TYPE_WHITELIST:
            block = _balanced_block(self.meta_block, '"%s":' % name)
            m = re.search(r"defaultSize:\s*\{\s*w:\s*(\d+),\s*h:\s*(\d+)\s*\}", block)
            self.assertIsNotNone(m, "%s defaultSize 解析失败" % name)
            self.assertGreaterEqual(int(m.group(1)), SS.MIN_COMPONENT_W,
                                    "%s 默认宽度小于 MIN_COMPONENT_W" % name)
            self.assertGreaterEqual(int(m.group(2)), SS.MIN_COMPONENT_H,
                                    "%s 默认高度小于 MIN_COMPONENT_H" % name)


class EngineExportTests(unittest.TestCase):
    """全局导出：v2 新接口齐全，旧接口签名保留，下钻函数不回归。"""

    @classmethod
    def setUpClass(cls):
        cls.js = _read("screen-common.js")
        cls.exports = _balanced_block(cls.js, "global.ScreenCommon =")

    def test_new_and_legacy_exports_present(self):
        for key in REQUIRED_EXPORTS:
            self.assertRegex(self.exports, r"\b%s\s*:" % re.escape(key),
                             "ScreenCommon 缺导出 %s" % key)

    def test_legacy_drill_contract_kept(self):
        self.assertIn("function navigateDrill", self.js)
        self.assertIn("normDrill(p.drill)", self.js)

    def test_global_iife_attaches_window(self):
        self.assertIn("global.ScreenCommon = {", self.js)
        self.assertRegex(self.js, r"\}\)\(window\);\s*$")


class StageScaleTests(unittest.TestCase):
    """自适应舞台：等比缩放 + letterbox + 防抖 + canvas backing store。"""

    @classmethod
    def setUpClass(cls):
        cls.js = _read("screen-common.js")
        cls.body = _balanced_block(cls.js, "function applyStageScale")

    def test_scale_formula_and_transform(self):
        self.assertRegex(self.body, r"Math\.min\(\s*hw\s*/\s*w\s*,\s*hh\s*/\s*h\s*\)",
                         "缩放比必须取 min(hostW/designW, hostH/designH)")
        self.assertIn("translate(-50%,-50%) scale(", self.body)
        self.assertIn('stage.style.left = "50%"', self.body)
        self.assertIn('stage.style.top = "50%"', self.body)

    def test_resize_observers_and_debounce(self):
        self.assertIn("ResizeObserver", self.body)
        self.assertIn('addEventListener("resize"', self.body)
        self.assertIn('addEventListener("fullscreenchange"', self.body)
        self.assertIn("setTimeout(compute, 120)", self.body)
        self.assertIn("_bsRedrawAll", self.body)

    def test_canvas_dpr_backing_store_clamped(self):
        self.assertIn("devicePixelRatio", self.js)
        self.assertRegex(self.js, r"Math\.min\([^)]*2\)", "canvas DPR 需夹取到 2")
        self.assertIn("canvas.width = Math.max(1, Math.round(W * dpr))", self.js)

    def test_stage_scale_exposed(self):
        self.assertIn("applyStageScale: applyStageScale", self.js)


class DataAndSchedulerTests(unittest.TestCase):
    """数据层同周期去重 / in-flight 合并；调度隐藏页暂停、恢复即刷。"""

    @classmethod
    def setUpClass(cls):
        cls.js = _read("screen-common.js")
        cls.sched = _balanced_block(cls.js, "function scheduleRefresh")
        cls.loader = _balanced_block(cls.js, "function loadComponentData")
        cls.fetch_view = _balanced_block(cls.js, "async function fetchView")

    def test_fetch_view_supports_fresh_cache_bypass(self):
        self.assertIn("opts.fresh", self.fetch_view)
        self.assertIn("_cache[qs]", self.fetch_view)
        self.assertIn("fetchView: fetchView", self.js)

    def test_inflight_merge_and_cycle_cache(self):
        self.assertIn("_inflight[ikey]", self.loader)
        self.assertIn("delete _inflight[ikey]", self.loader)
        self.assertIn("_dataCycle.cache[ckey]", self.loader)
        self.assertIn("if (cycleId !== _dataCycle.id)", self.loader)

    def test_3d_batch_cycle_invalidation(self):
        self.assertIn("ensure3DBatch(h3, true, ctx && ctx.cycle)", self.js)
        body = _balanced_block(self.js, "function ensure3DBatch")
        self.assertIn("_3dBatchCycle", body)
        self.assertIn("cycle", body)

    def test_scheduler_pauses_hidden_and_ticks_every_second(self):
        self.assertIn("if (doc.hidden && !force) return;", self.sched)
        self.assertIn('addEventListener("visibilitychange", onVisible)', self.sched)
        self.assertIn("setInterval(function () { scan(false); }, 1000)", self.sched)
        self.assertIn("componentRefreshSec(comp, page)", self.sched)
        self.assertIn("ctx.cycle = (ctx.cycle || 0) + 1", self.sched)
        self.assertIn("_activeSched.stop()", self.sched,
                      "重复调度应停止上一实例，避免设计器重绘累积定时器")

    def test_component_refresh_falls_back_to_page(self):
        body = _balanced_block(self.js, "function componentRefreshSec")
        self.assertIn("data.refreshSec", body)
        self.assertIn("page && page.refreshSec", body)
        self.assertIn("MAX_REFRESH_SEC", self.js)


class StateAndLinkageTests(unittest.TestCase):
    """三态（骨架/空/错误+重试）与联动订阅退订。"""

    @classmethod
    def setUpClass(cls):
        cls.js = _read("screen-common.js")

    def test_three_states_use_ds_factories(self):
        body = _balanced_block(self.js, "function _stateHtml")
        self.assertIn("DS.skeleton", body)
        self.assertIn("DS.empty", body)
        self.assertIn("DS.error", body)
        self.assertIn('actLabel: "重试"', body)
        self.assertIn("data-ds-retry", body)

    def test_retry_delegation_and_link_subscription(self):
        self.assertIn('closest("[data-ds-retry]")', self.js)
        self.assertIn("onLinkChange(function () {", self.js)
        self.assertIn("_bsLinkOff", self.js)

    def test_on_link_change_returns_unsubscribe(self):
        body = _balanced_block(self.js, "function onLinkChange")
        self.assertIn("_link.listeners.push(fn)", body)
        self.assertIn("_link.listeners.indexOf(fn)", body)
        self.assertIn("splice(i, 1)", body)

    def test_reset_linkage_preserves_user_pick(self):
        body = _balanced_block(self.js, "function resetLinkage")
        self.assertIn("if (!_link.userPicked)", body)
        self.assertIn("_link.listeners = []", body)


class MigrationParityTests(unittest.TestCase):
    """前端迁移常量与后端 screen_schema 对齐。"""

    @classmethod
    def setUpClass(cls):
        cls.js = _read("screen-common.js")

    def test_design_constants_match_schema(self):
        self.assertRegex(self.js, r"DEFAULT_SIZE\s*=\s*\{\s*w:\s*1920,\s*h:\s*1080\s*\}")
        self.assertRegex(self.js, r"DEFAULT_PAGE_REFRESH\s*=\s*15\b")
        self.assertRegex(self.js, r"MAX_REFRESH_SEC\s*=\s*3600\b")
        self.assertRegex(self.js, r"MIN_W\s*=\s*40,\s*MIN_H\s*=\s*32")
        self.assertRegex(self.js, r"FREE_CANVAS\s*=\s*\{\s*w:\s*1600,\s*h:\s*900\s*\}")
        self.assertRegex(self.js, r"GRID_COLS\s*=\s*12,\s*GRID_MARGIN\s*=\s*24,\s*GRID_GUTTER\s*=\s*16,\s*GRID_ROW_H\s*=\s*260")

    def test_sources_cover_backend_catalog(self):
        sources = _balanced_block(self.js, "var SOURCES =")
        missing = [item["key"] for item in SS.SOURCE_CATALOG
                   if not re.search(r'"%s"\s*:\s*\{' % re.escape(item["key"]), sources)]
        self.assertEqual(missing, [], "SOURCES 缺少后端目录键：%s" % missing)
        self.assertGreaterEqual(len(SS.SOURCE_CATALOG), 40)

    def test_normalize_v2_handles_v1_and_v2(self):
        body = _balanced_block(self.js, "function normalizeV2")
        self.assertIn("_isV2(raw)", body)
        self.assertIn("_v1ToV2(raw)", body)
        self.assertIn("migrateDefinition: normalizeV2", self.js)


class ScreenViewShellTests(unittest.TestCase):
    """screen-view.html：全屏展示端外壳与交互契约。"""

    @classmethod
    def setUpClass(cls):
        cls.html = _read("screen-view.html")
        cls.parser = _ShellParser()
        cls.parser.feed(cls.html)

    def test_only_local_scripts_no_third_party_charts(self):
        self.assertEqual(self.parser.scripts, [
            "/static/ds-tokens.js",
            "/static/icons.js",
            "/static/screen-common.js",
        ])
        for src in self.parser.scripts:
            self.assertTrue(src.startswith("/static/"), "禁止外链脚本：%s" % src)
        lowered = self.html.lower()
        for bad in ("echarts", "cdn.", "unpkg", "jsdelivr", "googleapis"):
            self.assertNotIn(bad, lowered, "展示端不应引入第三方图表资源：%s" % bad)

    def test_styles_and_required_dom_ids(self):
        self.assertIn("/static/design-tokens.css", self.parser.styles)
        self.assertIn("/static/design-system.css", self.parser.styles)
        for dom_id in ("host", "stage", "boot", "dots", "prevBtn", "nextBtn",
                       "fsBtn", "backLink", "draftBadge", "progWrap", "progFill",
                       "clock", "dashName", "pageName", "pageInfo"):
            self.assertIn(dom_id, self.parser.ids, "展示端缺 #%s" % dom_id)

    def test_engine_api_wiring(self):
        for call in ("SC.normalizeV2(", "SC.renderPage(stage, page, PAGE_CTX)",
                     "SC.scheduleRefresh([page], PAGE_CTX)",
                     "SC.applyStageScale(host, stage", "SC.beginCycle()",
                     "SC.resetLinkage(", "PAGE_CTL.cleanup",
                     "PAGE_CTX.refreshComponent"):
            self.assertIn(call, self.html, "展示端未正确接入 %s" % call)
        self.assertIn('SC.http("/api/dashboards/"', self.html)
        self.assertIn('SC.http("/api/me")', self.html)

    def test_rotation_keyboard_fullscreen_and_idle(self):
        self.assertIn('qs.get("rotate")', self.html)
        self.assertRegex(self.html, r'if \(raw == null \|\| raw === ""\) return 15;')
        self.assertIn("setInterval(rotateStep, 100)", self.html)
        self.assertIn("Date.now() >= rotation.deadline", self.html)
        self.assertIn('doc.hidden', self.html)
        for key in ("ArrowLeft", "ArrowRight", "PageUp", "PageDown", '"f"', '"Escape"'):
            self.assertIn(key, self.html, "键盘交互缺 %s" % key)
        self.assertIn("requestFullscreen", self.html)
        self.assertIn("fullscreenchange", self.html)
        self.assertIn("sv-idle", self.html)
        self.assertIn("cursor:none", self.html)
        self.assertIn("}, 3000);", self.html)

    def test_error_retry_and_draft_gate(self):
        self.assertIn("bootError", self.html)
        self.assertIn("data-ds-retry", self.html)
        self.assertIn("screen:designer", self.html)
        self.assertIn("draftBadge", self.html)
        self.assertIn('status === "published"', self.html)
        self.assertIn("DS.initBrand()", self.html)
        self.assertIn("DS.bindThemeBridge()", self.html)
        self.assertIn("DS.icon", self.html)


class BrandColorTests(unittest.TestCase):
    """新文件不得硬编码品牌绿，颜色须走 DS 令牌 / CSS 变量。"""

    def test_no_hardcoded_brand_green(self):
        for name in ("screen-common.js", "screen-view.html"):
            text = _read(name).lower()
            for color in FORBIDDEN_BRAND_COLORS:
                self.assertNotIn(color, text, "%s 含硬编码品牌色 %s" % (name, color))

    def test_theme_maps_to_css_variables(self):
        js = _read("screen-common.js")
        vars_block = _balanced_block(js, "var THEME_VARS =")
        for var in ("--bs-bg", "--bs-panel", "--bs-text", "--bs-muted",
                    "--bs-accent", "--bs-border"):
            self.assertIn(var, vars_block, "THEME_VARS 缺少 %s 映射" % var)
        body = _balanced_block(js, "function applyTheme")
        self.assertIn("setProperty(THEME_VARS[k]", body)
        self.assertIn("theme.bg", body)
        self.assertIn("theme.text", body)
        self.assertIn("theme.accent", body)


if __name__ == "__main__":
    unittest.main()
