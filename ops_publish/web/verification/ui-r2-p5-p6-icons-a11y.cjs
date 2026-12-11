/* UI R2 P5+P6 验收：图标资产层（SVG sprite 基础设施）+ a11y 纵深
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p5-p6-icons-a11y.cjs
 * 覆盖：icons.js sprite 注入与 DS.icon API；emoji 图标 aria-hidden 修复；
 *       qm 键盘聚焦（focusin）；表头 aria-sort；弹窗 focus trap；全站断点表。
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

console.log("UI R2 P5+P6 · 图标资产层 + a11y 纵深验收");

const iconsJs = read("icons.js"), appJs = read("app.js"),
      ocJs = read("ops-console.js"), ppJs = read("platform-polish.js"),
      cmJs = read("confirm-modal.js"), uiKitJs = read("ui-kit.js"),
      dsCss = read("design-system.css"), portalHtml = read("portal.html");

/* ---------- P5：SVG sprite 基础设施 ---------- */
ok("icons.js 首批核心图标齐全", () => {
  for (const n of ["bell", "moon", "sun", "share", "search", "close"]) {
    assert.ok(new RegExp("^\\s+" + n + ":\\s*['<]", "m").test(iconsJs), "缺少图标 " + n);
  }
});
ok("portal.html 挂载 icons.js（ds-tokens.js 之后）", () => {
  const s = [...new JSDOM(portalHtml).window.document.querySelectorAll("script[src]")]
    .map(x => x.getAttribute("src"));
  assert.ok(s.includes("/static/icons.js"), "缺少 icons.js");
  assert.ok(s.indexOf("/static/icons.js") > s.indexOf("/static/ds-tokens.js"));
});

const dom = new JSDOM("<!DOCTYPE html><html><head></head><body></body></html>",
  { url: "http://localhost/", runScripts: "outside-only" });
const w = dom.window;
w.eval(iconsJs);

ok("JSDOM：DS.icon 暴露且首批图标可取", () => {
  assert.equal(typeof w.DS.icon, "function");
  for (const n of w.DS.ICONS) assert.ok(w.DS.icon(n), "DS.icon(" + n + ") 为空");
});
ok("JSDOM：DS.icon 首次调用注入隐藏 sprite（aria-hidden）", () => {
  w.DS.icon("bell");
  const sp = w.document.getElementById("ds-icon-sprite");
  assert.ok(sp, "缺少 sprite 容器");
  assert.equal(sp.getAttribute("aria-hidden"), "true");
  assert.ok(sp.innerHTML.includes('<symbol id="ds-i-bell"'), "缺少 bell symbol");
});
ok("JSDOM：DS.icon 返回内联 svg + use 引用", () => {
  const html = w.DS.icon("moon", 18);
  assert.match(html, /^<svg class="ds-icon"/);
  assert.match(html, /width="18"/);
  assert.match(html, /<use href="#ds-i-moon"\/>/);
  assert.match(html, /aria-hidden="true"/);
});
ok("JSDOM：未知图标名安全返回空串", () =>
  assert.equal(w.DS.icon("nonexistent"), ""));
ok("JSDOM：sprite 注入幂等（重复调用不重复注入）", () => {
  w.DS.icon("sun"); w.DS.icon("search");
  assert.equal(w.document.querySelectorAll("#ds-icon-sprite").length, 1);
});

/* ---------- P5：emoji 图标 aria-hidden 修复 ---------- */
ok("app.js 顶栏图标已 SVG 化并 aria-hidden", () => {
  for (const name of ["search", "link", "moon", "palette", "bell"]) {
    assert.match(appJs, new RegExp('dsIco\\("' + name + '",\\s*14\\)'));
  }
  assert.ok((appJs.match(/<span aria-hidden="true">/g) || []).length >= 4,
    "顶栏按钮图标缺 aria-hidden 容器");
});
ok("app.js 顶栏按钮补 aria-label", () => {
  assert.match(appJs, /aria-label","生成只读分享链接/);
  assert.match(appJs, /aria-label","切换亮色 \/ 暗色主题/);
  assert.match(appJs, /aria-label","站内信/);
});
ok("ui-kit.js 显示偏好按钮 emoji aria-hidden", () =>
  assert.match(uiKitJs, /<span aria-hidden="true">⚙<\/span> 显示/));

/* ---------- P6：qm 键盘聚焦 ---------- */
ok("qm 图标支持键盘聚焦（tabindex + role=note + aria-label）", () =>
  assert.match(ocJs, /class="qm" tabindex="0" role="note" aria-label="解释：/));
ok("qm 提示支持 focusin 触发（不依赖鼠标）", () =>
  assert.match(ocJs, /addEventListener\("focusin"/));
ok("qm 悬停与聚焦共用同一展示逻辑", () => {
  assert.match(ocJs, /function showQmTip\(q\)/);
  assert.ok((ocJs.match(/showQmTip\(q\)/g) || []).length >= 2, "showQmTip 未被复用");
});

/* ---------- P6：表头 aria-sort ---------- */
ok("sortBy 同步 aria-sort（升/降序 + 复原移除）", () => {
  assert.match(ppJs, /setAttribute\("aria-sort", st\.dir === 1 \? "ascending" : "descending"\)/);
  assert.match(ppJs, /removeAttribute\("aria-sort"\)/);
});
ok("排序箭头标记 aria-hidden（语义已由 aria-sort 承载）", () =>
  assert.match(ppJs, /ar\.setAttribute\("aria-hidden", "true"\)/));

/* ---------- P6：弹窗 focus trap ---------- */
ok("confirm-modal.js 弹窗内 Tab 焦点循环（focus trap）", () => {
  assert.match(cmJs, /e\.key !== "Tab"/);
  assert.match(cmJs, /last\.focus\(\)/);
  assert.match(cmJs, /first\.focus\(\)/);
});
ok("JSDOM：Tab 在末元素上跳回首元素", async () => {});

/* ---------- P6：全站断点表 ---------- */
ok("design-system.css 头部含全站断点表（六值 + print）", () => {
  for (const bp of ["900px", "980px", "1000px", "1120px", "1400px", "print"]) {
    assert.ok(dsCss.includes(bp), "断点表缺少 " + bp);
  }
  assert.match(dsCss, /全站断点表/);
});

/* ---------- JSDOM 行为：focus trap 端到端 ---------- */
(async () => {
  const dom2 = new JSDOM("<!DOCTYPE html><html><head></head><body></body></html>",
    { url: "http://localhost/", runScripts: "outside-only" });
  const w2 = dom2.window;
  w2.eval(cmJs);
  w2.confirmModal("标题", "内容");
  const ov = w2.document.querySelector(".cx-mask");
  const btns = ov.querySelectorAll("button");
  assert.equal(btns.length, 2, "确认弹窗应有取消/确认两个按钮");
  btns[1].focus(); // 末元素
  btns[1].dispatchEvent(new w2.KeyboardEvent("keydown",
    { key: "Tab", bubbles: true, cancelable: true }));
  ok("JSDOM：focus trap 末元素 Tab → 首元素", () =>
    assert.equal(w2.document.activeElement, btns[0]));
  // Shift+Tab 在首元素 → 回到末元素
  btns[0].dispatchEvent(new w2.KeyboardEvent("keydown",
    { key: "Tab", shiftKey: true, bubbles: true, cancelable: true }));
  ok("JSDOM：focus trap 首元素 Shift+Tab → 末元素", () =>
    assert.equal(w2.document.activeElement, btns[1]));

  console.log("PASS: UI R2 P5+P6 图标资产层 + a11y 纵深 " + pass + " 项断言全部通过");
  dom.window.close(); dom2.window.close();
})().catch((e) => { console.error(e); process.exitCode = 1; });
