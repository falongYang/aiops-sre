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


if __name__ == "__main__":
    unittest.main()
