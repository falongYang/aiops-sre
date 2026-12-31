/* UI R3.2 验收：存量 emoji → SVG 迁移（icons.js 48 图标 + 六文件消费点 + 映射完整性）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-icons.cjs
 * 覆盖：① 图标全集 48（含 R3.2 新增 21）；② OV_ICONS / CARD_ICONS 值全为合法 icon name；
 *       ③ EMOJI2ICON 覆盖 service/iam.py MENU 全部 16 个 icon emoji（FE0F 剥离后，R7 增电信增强📡）；
 *       ④ app.js / ops-console.js / theme-panel.js / ui-enhance.js /
 *          alert-console.html / cmdb-console.html 六文件消费点；⑤ emoji 回退保留。
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const root = path.resolve(__dirname, "../../..");
const web = path.join(root, "code/web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");
let pass = 0;
const ok = (name, fn) => { fn(); pass++; console.log("  ✓ " + name); };

console.log("UI R3.2 · 存量 emoji → SVG 迁移验收");

const iconsJs = read("icons.js"), appJs = read("app.js"),
      ocJs = read("ops-console.js"), tpJs = read("theme-panel.js"),
      ueJs = read("ui-enhance.js"), acHtml = read("alert-console.html"),
      cmHtml = read("cmdb-console.html"), portalHtml = read("portal.html"),
      iamPy = fs.readFileSync(path.join(root, "code/service/iam.py"), "utf8");

/* ---------- 1. 图标全集数量（设计口径 47，实际 48 = 既有 27 + 新增 21） ---------- */
const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>",
  { url: "http://localhost/", runScripts: "outside-only" });
const w = dom.window;
w.eval(iconsJs);
ok("DS.ICONS.length === 48（设计文档口径 47 少计与 close 重复的 x）", () =>
  assert.equal(w.DS.ICONS.length, 48, "图标数量不符"));
ok("R3.2 新增 21 图标全部注册", () => {
  for (const n of ["home","heart","scroll","trending-up","archive","shield","monitor",
    "satellite","wrench","book","help-circle","palette","link","menu","building","key",
    "ticket","mail","rocket","puzzle","trending-down"]) {
    assert.ok(w.DS.icon(n), "缺少新增图标 " + n);
  }
});
ok("JSDOM：新增图标 DS.icon 返回 <svg class=ds-icon> + use", () => {
  const html = w.DS.icon("home", 16);
  assert.match(html, /^<svg class="ds-icon"/);
  assert.match(html, /<use href="#ds-i-home"\/>/);
});
ok("icons.js 头部注释同步为 48 全集", () =>
  assert.match(iconsJs, /48 个 = 既有 27 \+ R3\.2 新增 21/));

/* ---------- 2. OV_ICONS / CARD_ICONS 值合法性（^[a-z][a-z-]*$） ---------- */
ok("app.js OV_ICONS 18 组值全部为合法 icon name", () => {
  const m = appJs.match(/const OV_ICONS = \[([\s\S]*?)\];/);
  assert.ok(m, "OV_ICONS 未找到");
  const vals = m[1].match(/, *"?([a-z][a-z-]*)"?\]|, *"([a-z][a-z-]*)"/g) || [];
  const names = (m[1].match(/"(?:[a-z][a-z-]*)"/g) || []).map(s => s.slice(1, -1));
  assert.equal(names.length, 18, "OV_ICONS 应为 18 组，实际 " + names.length);
  for (const name of names) assert.ok(w.DS.icon(name), "OV_ICONS 值 " + name + " 未注册");
});
ok("app.js overviewIcon 模块兜底表（13 项）全部为合法 icon name", () => {
  const m = appJs.match(/return \(\{([\s\S]*?)\}\)\[module\] \|\| "list"/);
  assert.ok(m, "overviewIcon 兜底表未找到");
  const pairs = m[1].match(/[a-z]+:"([a-z-]+)"/g) || [];
  assert.equal(pairs.length, 13, "兜底表应为 13 项，实际 " + pairs.length);
  for (const p of pairs) {
    const name = p.match(/:"([a-z-]+)"/)[1];
    assert.ok(w.DS.icon(name), "兜底表值 " + name + " 未注册");
  }
  assert.match(appJs, /\|\| "list"/, "兜底应为 list");
});
ok("ops-console.js CARD_ICONS 16 组值全部为合法 icon name", () => {
  const m = ocJs.match(/var CARD_ICONS = \[([\s\S]*?)\];/);
  assert.ok(m, "CARD_ICONS 未找到");
  const names = (m[1].match(/"(?:bell|scroll|trending-up|monitor|heart|building|user|key|ticket|clock|chart|archive|mail|settings|puzzle|rocket)"/g) || []);
  assert.equal(names.length, 16, "CARD_ICONS 应为 16 组 icon name，实际 " + names.length);
  for (const n of new Set(names)) assert.ok(w.DS.icon(n.slice(1, -1)), "CARD_ICONS 值 " + n + " 未注册");
});

/* ---------- 3. EMOJI2ICON 覆盖 iam.py MENU 全部 icon emoji ---------- */
ok("EMOJI2ICON 覆盖 service/iam.py MENU 全部 16 个 icon emoji", () => {
  const menuEmojis = [...new Set((iamPy.match(/"icon": "([^"]+)"/g) || [])
    .map(s => s.replace(/"icon": "|"/g, "").replace(/\uFE0F/g, "")))];
  assert.equal(menuEmojis.length, 16, "MENU icon emoji 应为 16 个，实际 " + menuEmojis.length);
  const m = appJs.match(/const EMOJI2ICON = \{([\s\S]*?)\};/);
  assert.ok(m, "EMOJI2ICON 未找到");
  for (const em of menuEmojis) {
    assert.ok(m[1].includes('"' + em + '":'), "EMOJI2ICON 缺少 MENU emoji " + em);
  }
});
ok("menuIcon() 未映射 emoji 时转义回退（不丢字符）", () =>
  assert.match(appJs, /function menuIcon\(ico, size\)\{[\s\S]*?return escHtml\(ico\)/));

/* ---------- 4. 六文件消费点 ---------- */
ok("app.js 侧栏 mod-head 消费 menuIcon(m.icon)（SVG + emoji 回退）", () =>
  assert.match(appJs, /menuIcon\(m\.icon\)/));
ok("app.js 顶栏 5 按钮 dsIco 图标（search/link/moon/palette/bell）", () => {
  for (const n of ["search", "link", "moon", "palette", "bell"]) {
    assert.ok(appJs.includes('dsIco("' + n + '"'), "顶栏缺 " + n);
  }
});
ok("app.js 概览卡 / 导出 / 批量按钮消费 dsIco + download + list", () => {
  assert.match(appJs, /dsIco\(overviewIcon\(c\.label\|\|"", module\), 20\)/);
  assert.match(appJs, /dsIco\("download",12\)/);
  assert.match(appJs, /dsIco\("list",12\)/);
});
ok("app.js 命令面板分组 / 条目经 menuIcon() 渲染", () =>
  assert.match(appJs, /menuIcon\((?:g|it)\.icon/));
ok("ops-console.js cards() 渲染走 dsIco（emoji 回退保留）", () => {
  assert.match(ocJs, /function dsIco\(name, size\)/);
  assert.match(ocJs, /dsIco\(cardIcon\(c\[0\]\), 16\)/);
  assert.match(ocJs, /CARD_FALLBACK\[name\] \|\| "▦"/);
});
ok("theme-panel.js ico() 辅助 + palette/sun/moon/monitor/settings 消费", () => {
  assert.match(tpJs, /function ico\(name, size, fb\)/);
  assert.match(tpJs, /ico\("palette", 16, "🎨"\)/);
  assert.match(tpJs, /ico\("sun", 14, "☀️"\)/);
  assert.match(tpJs, /ico\("moon", 14, "🌙"\)/);
  assert.match(tpJs, /ico\("monitor", 14, "🖥"\)/);
  assert.match(tpJs, /ico\("settings", 13, "⚙"\)/);
});
ok("ui-enhance.js 空表空态消费 DS.empty（archive 图标回退 🗂️）", () =>
  assert.match(ueJs, /DS\.empty\(\{/));
ok("alert-console.html exportBtn ⬇ / batchIcon 消费 download/close/check", () => {
  assert.match(acHtml, /exportBtn"\)\.innerHTML=\(window\.DS&&DS\.icon\)\?DS\.icon\("download",13\)/);
  assert.match(acHtml, /batchIcon=function\(on\)\{[\s\S]*?on\?DS\.icon\("close",13\):DS\.icon\("list",13\)/);
  assert.match(acHtml, /return on\?"✕ 退出批量":"☑ 批量";/);
});
ok("alert-console.html 挂载 icons.js", () =>
  assert.ok(acHtml.includes("/static/icons.js")));
ok("cmdb-console.html 补挂 icons.js（form-engine.js 之前）", () => {
  const s = [...new JSDOM(cmHtml).window.document.querySelectorAll("script[src]")]
    .map(x => x.getAttribute("src"));
  assert.ok(s.includes("/static/icons.js"), "缺少 icons.js");
  assert.ok(s.indexOf("/static/icons.js") < s.indexOf("/static/cmdb-console.js"));
});
ok("portal.html 挂载 icons.js（ds-tokens.js 之后）", () => {
  const s = [...new JSDOM(portalHtml).window.document.querySelectorAll("script[src]")]
    .map(x => x.getAttribute("src"));
  assert.ok(s.indexOf("/static/icons.js") > s.indexOf("/static/ds-tokens.js"));
});

/* ---------- 5. DS 缺脚本时 emoji 回退（无脚本环境不破） ---------- */
ok("消费点保留 window.DS 存在性判断 + 字符回退（DS 缺失不白屏）", () => {
  assert.match(appJs, /window\.DS && DS\.icon/);
  assert.match(appJs, /function dsIco\(name, size, fb\)/);
  assert.match(ocJs, /CARD_FALLBACK\[name\] \|\| "▦"/);
  assert.match(acHtml, /"⬇ 导出 CSV"/);
  assert.match(acHtml, /return on\?"✕ 退出批量":"☑ 批量";/);
});

console.log("PASS: UI R3.2 存量 emoji → SVG 迁移 " + pass + " 项断言全部通过");
dom.window.close();
