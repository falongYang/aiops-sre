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


class FormEngineStaticTests(unittest.TestCase):
    """T3.1 FormSchema 渲染器契约：类型全集 / 校验 / 联动 / 三档模式 / 双格式兼容。"""

    def _js(self):
        with open(os.path.join(WEB_DIR, "form-engine.js"), encoding="utf-8") as f:
            return f.read()

    def test_type_universe_complete(self):
        js = self._js()
        for t in ("text", "textarea", "number", "select", "radio", "checkbox",
                  "switch", "date", "datetime", "password", "tags", "hidden"):
            self.assertIn('"%s"' % t, js, "缺少字段类型 %s" % t)

    def test_when_operators_supported(self):
        js = self._js()
        for op in ("eq", "ne", "in", "not_in"):
            self.assertIn('"%s" in when' % op, js, "缺少 when 联动算子 %s" % op)
        self.assertIn("隐藏字段不提交", js, "联动隐藏字段不应参与提交")

    def test_three_modes_and_validation_rules(self):
        js = self._js()
        for m in ("view", "edit", "create"):
            self.assertIn('"%s"' % m, js, "缺少表单模式 %s" % m)
        for rule in ("required", "minlen", "maxlen", "pattern"):
            self.assertIn(rule, js, "缺少校验规则 %s" % rule)

    def test_legacy_field_formats_normalized(self):
        # 门户旧格式 {name,label,value,required} 与能力页旧格式
        # {k,title,def,req,full,help,readonly} 均应被规范化
        js = self._js()
        self.assertIn('f.name || f.k', js)
        self.assertIn("f.def", js)
        self.assertIn("f.req", js)
        self.assertIn("f.readonly", js)

    def test_portal_and_console_wire_form_engine(self):
        for name, wire in (("app.js", "window.FormEngine"),
                           ("ops-console.js", "window.FormEngine")):
            with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
                self.assertIn(wire, f.read(), "%s 未接入 FormEngine" % name)
        for page in ("portal.html", "ops-console.html"):
            with open(os.path.join(WEB_DIR, page), encoding="utf-8") as f:
                self.assertIn("form-engine.js", f.read(), "%s 未引入 form-engine.js" % page)


class ConfigCenterT3Tests(unittest.TestCase):
    """T3.3 配置中心升级：版本快照 / diff / 回滚 / 模板 / 导入导出闭环。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        from service.db import Repo
        from service.ext import PlatformService
        self.repo = Repo("sqlite:///" + self.tmp.name + "/cfg.db")
        self.svc = PlatformService(self.repo, None)

    def tearDown(self):
        self.tmp.cleanup()

    def _save_source(self, eid=None, desc="v1", user="alice"):
        item = {"name": "测试接入源", "code": "webhook", "enabled": 1,
                "token": "tk-1", "endpoint": "/api/ext/alert/push", "desc": desc}
        if eid:
            item["id"] = eid
        return self.svc.config_save("hq", "alert_source", item, user)["item"]

    def test_edit_snapshots_and_rollback_restores(self):
        out = self._save_source()
        eid = out["id"]
        self._save_source(eid, "v2", "bob")
        vers = self.svc.config_versions("hq", "alert_source", eid)
        self.assertEqual(len(vers), 1, "编辑一次应留下 1 个旧版本")
        # by = 让旧值成为历史的操作者（bob 的编辑把 alice 的 v1 存为版本）
        self.assertEqual(vers[0]["by"], "bob")
        r = self.svc.config_rollback("hq", "alert_source", vers[0]["id"], "carol")
        self.assertEqual(r["item"]["desc"], "v1", "回滚后应恢复编辑前内容")
        # 回滚前先快照当前 v2，因此历史版本递增为 2
        self.assertEqual(len(self.svc.config_versions("hq", "alert_source", eid)), 2)

    def test_diff_reports_only_changed_fields(self):
        rule = {"name": "CPU 规则", "target": "web", "metric": "cpu_usage",
                "op": ">", "threshold": 80, "level": "严重",
                "enabled": 1, "action": "notify"}
        eid = self.svc.config_save("hq", "alert_rule", rule)["item"]["id"]
        self.svc.config_save("hq", "alert_rule", dict(rule, id=eid, threshold=90), "a")
        self.svc.config_save("hq", "alert_rule", dict(rule, id=eid, threshold=95), "b")
        vers = self.svc.config_versions("hq", "alert_rule", eid)
        self.assertEqual(len(vers), 2)
        dd = self.svc.config_diff("hq", "alert_rule", eid,
                                  vers[1]["id"], vers[0]["id"])
        fields = sorted(x["field"] for x in dd["diffs"])
        self.assertEqual(fields, ["threshold"], "只应报告变更字段")
        d0 = [x for x in dd["diffs"] if x["field"] == "threshold"][0]
        self.assertEqual(d0["from"], 80)
        self.assertEqual(d0["to"], 90)

    def test_template_roundtrip(self):
        snap = {"name": "标准 webhook 源", "code": "webhook", "token": "tk-9"}
        self.svc.config_save_template("hq", "alert_source", "webhook模板", snap)
        tps = self.svc.config_templates("hq", "alert_source")
        self.assertEqual(len(tps), 1)
        self.assertEqual(tps[0]["tpl"]["code"], "webhook")
        self.svc.config_delete_template("hq", "alert_source", "webhook模板")
        self.assertEqual(self.svc.config_templates("hq", "alert_source"), [])

    def test_export_import_roundtrip(self):
        svc = self.svc
        svc.config_save("hq", "sys_config",
                        {"grp": "sre", "key": "exp_t1", "value": "v1"})
        svc.config_save("hq", "sys_config",
                        {"grp": "sre", "key": "exp_t2", "value": "v2"})
        exp = svc.config_export("hq", ["sys_config"])
        mine = [x for x in exp["configs"]["sys_config"]["items"]
                if x.get("key") in ("exp_t1", "exp_t2")]
        self.assertEqual(len(mine), 2)
        self.repo.del_config("sre", "exp_t1")
        self.repo.del_config("sre", "exp_t2")
        r = svc.config_import("hq",
                              {"configs": {"sys_config": {"items": mine}}}, "alice")
        self.assertEqual(r["imported"].get("sys_config"), 2)
        cfgs = {c["key"]: c for c in self.repo.list_configs("sre")}
        self.assertEqual(cfgs["exp_t1"]["value"], "v1")
        self.assertEqual(cfgs["exp_t2"]["value"], "v2")

    def test_version_prune_keeps_20(self):
        out = self._save_source()
        eid = out["id"]
        for i in range(24):
            self._save_source(eid, "r%d" % i)
        vers = self.svc.config_versions("hq", "alert_source", eid)
        self.assertEqual(len(vers), 20, "每对象最多保留 20 个版本")
        rows = [r for r in self.svc.entities("hq", "__config_version")
                if str(r.get("eid")) == str(eid)]
        self.assertEqual(len(rows), 20, "裁剪应物理删除超额版本")


class T4InteractionTests(unittest.TestCase):
    """T4 业务流交互静态断言：处置向导 / 状态机节点条 / 值班工作台 / 批量规范。"""

    def _read(self, name):
        with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
            return f.read()

    def test_wizard_five_steps_skippable(self):
        ac = self._read("alert-console.html")
        self.assertIn("WZ_STEPS", ac, "处置向导应有五步定义")
        for s in ("认领/指派", "根因确认", "抑制同类", "转工单", "标记恢复"):
            self.assertIn(s, ac, "向导缺少步骤「%s」" % s)
        self.assertIn('data-wz="skip"', ac, "每步必须可跳过")
        self.assertIn("WZ_STEPS.length", ac, "末步完成后应进入汇总态")

    def test_step_bar_component_reusable(self):
        wz = self._read("wz-steps.js")
        self.assertIn("WZ.steps", wz, "向导步骤条组件")
        self.assertIn("WZ.flow", wz, "状态机节点条组件")
        oc = self._read("ops-console.js")
        self.assertIn('WZ.flow(host, ["待处理", "处理中", "已恢复", "已关闭"]', oc,
                      "工单行应使用状态机节点条")
        self.assertIn("wz-steps.js", self._read("ops-console.html"),
                      "ops-console.html 应引入 wz-steps.js")

    def test_batch_limited_concurrency_and_progress(self):
        ac = self._read("alert-console.html")
        self.assertIn("async function batchRun", ac, "受限并发批量执行器")
        self.assertIn("concurrency||3", ac, "批量并发默认 3")
        self.assertIn("failed.push", ac, "批量失败项应收集可重试")
        self.assertIn("执行中 ", ac, "批量操作应显示进度")

    def test_workbench_oncall_card(self):
        wb = self._read("workbench.js")
        self.assertIn("wb-duty", wb, "工作台应有「我的值班」聚合卡")
        self.assertIn("dutyHtml(d.oncall)", wb, "值班卡应挂载到工作台渲染")
        self.assertIn("data-mod", wb, "值班卡格子应可点击导航")

    def test_workbench_oncall_payload(self):
        with tempfile.TemporaryDirectory() as d:
            from service.db import Repo
            from service.ext import PlatformService
            repo = Repo("sqlite://%s/wb.db" % d)
            svc = PlatformService(repo, None)
            data = svc.workbench_v2("hq")
            oc = data.get("oncall") or {}
            for k in ("primary", "backup", "shift_end", "my_todos",
                      "burn_risk", "clusters"):
                self.assertIn(k, oc, "值班聚合缺少字段 %s" % k)
            self.assertTrue(oc.get("primary"), "值班人不应为空")


class R3UIConsistencyTests(unittest.TestCase):
    """R3 收尾轮静态断言：断点四档收敛、D08 菜单一致性 CI、
    R3.2 菜单图标映射、R3.3 暗色兜底、R3.5 三态 API、R3.6 a11y、P0 修复。"""

    def _read(self, name):
        with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
            return f.read()

    def test_r34_breakpoints_four_tiers(self):
        """R3.4：散点断点 850/860/1080/1240 清零（含 audit 遗漏的 health.css:117）。"""
        banned = ("max-width:850px", "max-width:860px",
                  "max-width:1080px", "max-width:1240px")
        for name in ("ops-console.html", "console-ext.css", "workbench.css",
                     "styles.css", "health.css"):
            src = self._read(name).replace(" ", "")
            for b in banned:
                self.assertNotIn(b, src, "%s 仍有散点断点 %s" % (name, b))
        self.assertIn("@media(max-width:900px)", self._read("ops-console.html"))
        self.assertIn("@media(max-width:900px)", self._read("health.css"))
        self.assertIn("@media(max-width:1120px)", self._read("workbench.css"))

    def test_d08_menu_full_covers_menu(self):
        """D08 CI 断言：侧栏 MENU 每个入口（含 merge 历史项）在 MENU_FULL 有鉴权点。"""
        from service.iam import MENU, FULL_SUBS
        full = set(FULL_SUBS.keys())
        for m in MENU:
            for s in m["sub"]:
                self.assertIn((m["key"], s["key"]), full,
                              "MENU 入口 %s/%s 缺 MENU_FULL 鉴权点" % (m["key"], s["key"]))
                for old in (s.get("merge") or []):
                    mod, _, sub = old.partition("/")
                    self.assertIn((mod, sub), full,
                                  "merge 历史入口 %s 缺 MENU_FULL 鉴权点" % old)

    def test_r32_menu_icons_have_svg_mapping(self):
        """R3.2：iam.py MENU 全部 icon emoji 在 app.js EMOJI2ICON 有 SVG 映射。"""
        from service.iam import MENU
        app = self._read("app.js")
        m = re.search(r"const EMOJI2ICON = \{([\s\S]*?)\};", app)
        self.assertTrue(m, "EMOJI2ICON 映射表缺失")
        for mod in MENU:
            em = (mod.get("icon") or "").replace("\ufe0f", "")
            if em:
                self.assertIn('"%s":' % em, m.group(1),
                              "EMOJI2ICON 缺少菜单图标 %s" % em)

    def test_r33_dark_tokens_fallback_block(self):
        """R3.3：design-tokens.css 暗色兜底块（标题/表格/hover/浅底容器/v2 缺口）。"""
        dt = self._read("design-tokens.css")
        for pat in ('html[data-theme="dark"] h1', 'html[data-theme="dark"] tr:hover td',
                    'html[data-theme="dark"] .tbox', 'html[data-theme="dark"] .chain .n',
                    'html[data-theme="dark"] .v2-btn', 'html[data-theme="dark"] .v2-tb th',
                    'html[data-theme="dark"] .v2-timeline li::before'):
            self.assertIn(pat, dt, "暗色兜底块缺 %s" % pat)

    def test_r35_ds_state_factories(self):
        """R3.5：ds-tokens.js 暴露 DS.empty/DS.error/DS.skeleton 三态工厂。"""
        ds = self._read("ds-tokens.js")
        for factory in ("function emptyState(", "function errorState(",
                        "function skeletonState("):
            self.assertIn(factory, ds)
        self.assertIn("empty: emptyState, error: errorState, skeleton: skeletonState", ds)

    def test_r36_sidebar_a11y_and_skip_link(self):
        """R3.6：侧栏键盘可达 + aria-current + portal skip-link。"""
        app = self._read("app.js")
        self.assertIn('head.setAttribute("role","button")', app)
        self.assertIn('head.setAttribute("aria-expanded"', app)
        self.assertIn('it.setAttribute("aria-current","page")', app)
        self.assertIn('canvas.setAttribute("role","img")', app)
        portal = self._read("portal.html")
        self.assertIn('class="skip-link" href="#view"', portal)

    def test_p0_1_submit_modal_guard(self):
        """P0-1：submitModal 保存按钮防重（mOk 挂载 + disabled + finally 恢复）。"""
        oc = self._read("ops-console.js")
        html = self._read("ops-console.html")
        self.assertIn('id="mOk"', html)
        self.assertIn('var mOk = $("mOk")', oc)
        self.assertIn('mOk.textContent = "保存中…"', oc)
        self.assertIn('mOk.textContent = "保存"', oc)

    def test_p0_5_viewport_meta(self):
        """P0-5：两控制台补 viewport meta。"""
        for name in ("ops-console.html", "cmdb-console.html"):
            self.assertIn('<meta name="viewport" content="width=device-width,initial-scale=1">',
                          self._read(name))


if __name__ == "__main__":
    unittest.main()
