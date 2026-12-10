# -*- coding: utf-8 -*-
"""UI 升级回归测试（T1 起）。

覆盖：
- user_prefs 用户偏好存储（SQLite / MySQL 共用接口，双后端幂等建表）
- 设计令牌一致性（门户 design-system.css 与能力页 design-tokens.css 默认品牌色不漂移）
- views 契约下钻字段（T2 起逐阶段追加）
"""
import json
import os
import re
import tempfile
import unittest

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")


class UserPrefsRepoTests(unittest.TestCase):
    def test_roundtrip_upsert_and_user_isolation(self):
        from service.db import Repo
        with tempfile.TemporaryDirectory() as d:
            repo = Repo("sqlite:///" + d + "/t.db")
            repo.save_user_pref("alice", "theme", json.dumps("dark"))
            repo.save_user_pref("alice", "brand", json.dumps("#2563EB"))
            prefs = {r["key"]: r["value"] for r in repo.list_user_prefs("alice")}
            self.assertEqual(json.loads(prefs["theme"]), "dark")
            self.assertEqual(json.loads(prefs["brand"]), "#2563EB")

            # upsert：同 (username,key) 覆盖不新增
            repo.save_user_pref("alice", "theme", json.dumps("auto"))
            themes = [r["value"] for r in repo.list_user_prefs("alice") if r["key"] == "theme"]
            self.assertEqual(len(themes), 1)
            self.assertEqual(json.loads(themes[0]), "auto")

            # 用户隔离：bob 只能看到自己的偏好
            repo.save_user_pref("bob", "theme", json.dumps("light"))
            self.assertEqual([r["key"] for r in repo.list_user_prefs("bob")], ["theme"])
            self.assertEqual(len(repo.list_user_prefs("alice")), 2)

            # 删除
            repo.delete_user_pref("alice", "theme")
            self.assertEqual(sorted(r["key"] for r in repo.list_user_prefs("alice")), ["brand"])

    def test_reopen_keeps_prefs(self):
        from service.db import Repo
        with tempfile.TemporaryDirectory() as d:
            url = "sqlite:///" + d + "/t.db"
            repo = Repo(url)
            repo.save_user_pref("carol", "theme", json.dumps("dark"))
            repo2 = Repo(url)
            rows = repo2.list_user_prefs("carol")
            self.assertEqual(json.loads(rows[0]["value"]), "dark")


class DesignTokenConsistencyTests(unittest.TestCase):
    """两份令牌文件的静态默认值必须一致（品牌色运行时注入会覆盖这些兜底值）。"""

    def _brand_default(self, name):
        with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
            m = re.search(r"--ds-brand:\s*(#[0-9A-Fa-f]{6})", f.read())
        self.assertTrue(m, "%s 缺少 --ds-brand 定义" % name)
        return m.group(1).upper()

    def test_brand_token_default_consistent(self):
        self.assertEqual(self._brand_default("design-system.css"),
                         self._brand_default("design-tokens.css"))

    def test_brand_engine_presets_complete(self):
        """ds-tokens.js 预设主题注册表：至少 6 套且 hex 均合法。"""
        with open(os.path.join(WEB_DIR, "ds-tokens.js"), encoding="utf-8") as f:
            text = f.read()
        hexes = re.findall(r'\{ key: "(\w+)",\s*name: "([^"]+)",\s*hex: "(#[0-9A-Fa-f]{6})" \}', text)
        self.assertGreaterEqual(len(hexes), 6, "预设主题不足 6 套")
        for key, name, hexv in hexes:
            self.assertTrue(re.match(r"^#[0-9A-Fa-f]{6}$", hexv), "非法色值 %s" % hexv)

    def test_portal_loads_theme_panel(self):
        with open(os.path.join(WEB_DIR, "portal.html"), encoding="utf-8") as f:
            self.assertIn("theme-panel.js", f.read(), "门户未加载主题设置面板")


class DrillContractTests(unittest.TestCase):
    """T2 统一下钻契约：DrillSpec={module,sub,params}，显式声明优先。

    - 显式 drill 不被兜底覆盖；"drill": None 显式不可下钻同样不被覆盖
    - 未声明的卡按 _DRILL_PREFER 兜底到本模块明细入口；无命中则保持不可点
    - drillmap（MENU_ALIASES/MENU_SECTIONS/MENU_TITLES）三者自洽，
      前端导航重定向有据可依
    """

    def _apply(self, module, cards):
        from service.views import ViewFactory
        v = {"summary": cards}
        return ViewFactory._apply_summary_drills(None, module, v)["summary"]

    def test_explicit_drill_wins_and_none_is_kept(self):
        cards = [
            {"label": "A", "drill": {"module": "x", "sub": "y"}},
            {"label": "B", "drill": None},
            {"label": "C"},
        ]
        out = self._apply("alert", cards)
        self.assertEqual(out[0]["drill"], {"module": "x", "sub": "y"})
        self.assertIsNone(out[1]["drill"])
        # alert 模块 _DRILL_PREFER 命中 analysis（侧栏入口）
        self.assertEqual(out[2]["drill"], {"module": "alert", "sub": "analysis"})

    def test_no_fallback_module_keeps_card_plain(self):
        # cmdb 侧栏入口（assets/models/appmap/impact/changes）均不在
        # _DRILL_PREFER 中：未声明且模块无明细入口时保持不可点
        out = self._apply("cmdb", [{"label": "变更单"}])
        self.assertNotIn("drill", out[0], "无明细入口的模块不应强行兜底")

    def test_drillmap_entries_cover_aliases(self):
        from service.iam import MENU_ALIASES, MENU_SECTIONS, MENU_TITLES
        for alias, target in MENU_ALIASES.items():
            self.assertIn(alias, MENU_SECTIONS[target],
                          "别名 %s 未挂到入口 %s 的分区" % (alias, target))
            self.assertIn(alias, MENU_TITLES, "别名 %s 缺标题" % alias)

    def test_drill_helper_drops_empty_params(self):
        from service.views import _drill
        self.assertEqual(_drill("a", "b", level="", q=None),
                         {"module": "a", "sub": "b"})
        self.assertEqual(_drill("a", "b", level="紧急")["params"], {"level": "紧急"})


class FrontendDrillContractTests(unittest.TestCase):
    """T2 前端下钻链路静态断言：命名猜测退役、DrillSpec 渲染、键盘可达。"""

    def _read(self, name):
        with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
            return f.read()

    def test_app_js_no_guessing_left(self):
        app = self._read("app.js")
        self.assertNotIn("pickDetailSub", app, "前端命名猜测逻辑应已退役")
        self.assertIn('parseHash()', app, "深链应支持 ?params")
        self.assertIn('"popstate"', app, "应支持历史栈回放")
        self.assertIn("crumb-params", app, "面包屑应展示下钻参数上下文")
        self.assertIn('classList.contains("card")', app, "卡片下钻应键盘可达")

    def test_screen_drill_off_by_default(self):
        sc = self._read("screen-common.js")
        self.assertIn("navigateDrill", sc, "大屏面板下钻应有导航函数")
        self.assertIn('normDrill(p.drill)', sc, "面板 drill 应规范化（默认 null=关）")
        sb = self._read("screen-builder.html")
        self.assertIn("drill-cfg", sb, "设计器应提供下钻配置（默认关）")


if __name__ == "__main__":
    unittest.main()
