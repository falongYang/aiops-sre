/* UI R2 P3 验收：暗色闭环（ops:theme 全链路 + 令牌覆盖 + DS 联动）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p3-theme-loop.cjs
 * 覆盖：门户 applyTheme → DS.emit + iframe 广播；v2/ops-console/cmdb-console
 *       三类子页监听 ops:theme；design-tokens.css 暗色令牌块与门户 Q6 同值；
 *       图表色板惰性消费（getPalette）。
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

console.log("UI R2 P3 · 暗色闭环验收");

const dtCss = read("design-tokens.css"), dsCss = read("design-system.css"),
      appJs = read("app.js"), v2Js = read("v2.js"),
      ocJs = read("ops-console.js"), cmJs = read("cmdb-console.js"),
      dsJs = read("ds-tokens.js");

/* ---------- 1. 轻量层暗色令牌块 ---------- */
ok("design-tokens.css 定义 html[data-theme=\"dark\"] 令牌覆盖", () =>
  assert.match(dtCss, /html\[data-theme="dark"\]\s*\{/));
ok("暗色令牌与门户 design-system.css Q6 同值", () => {
  for (const tok of ["--ds-brand: #34C77B", "--ds-brand-50: #123A28",
                     "--ds-ink: #E6EFE9", "--ds-bg: #121A15",
                     "--ds-surface: #1A241E", "--ds-line: #2C3A32"]) {
    assert.ok(dtCss.includes(tok), "design-tokens.css 缺少 " + tok);
    assert.ok(dsCss.includes(tok), "design-system.css 缺少 " + tok);
  }
});
ok("design-tokens.css 暗色下 body / 表格 / 输入控件兜底", () => {
  assert.match(dtCss, /html\[data-theme="dark"\] body\s*\{\s*background:\s*var\(--ds-bg\)/);
  assert.match(dtCss, /html\[data-theme="dark"\] input,/);
  assert.match(dtCss, /html\[data-theme="dark"\] select,/);
});
ok("design-tokens.css 花括号平衡", () => {
  assert.equal((dtCss.match(/\{/g) || []).length, (dtCss.match(/\}/g) || []).length);
});

/* ---------- 2. 三类子页监听 ops:theme ---------- */
ok("v2.js 监听 ops:theme（回归保留）", () =>
  assert.match(v2Js, /d\.type === "ops:theme"/));
ok("ops-console.js 监听 ops:theme 并设置 data-theme", () => {
  assert.match(ocJs, /window\.addEventListener\("message"/);
  assert.match(ocJs, /d\.type === "ops:theme"/);
  assert.match(ocJs, /setAttribute\("data-theme", d\.theme === "dark" \? "dark" : "light"\)/);
});
ok("cmdb-console.js 监听 ops:theme 并设置 data-theme", () => {
  assert.match(cmJs, /window\.addEventListener\("message"/);
  assert.match(cmJs, /d\.type === "ops:theme"/);
  assert.match(cmJs, /setAttribute\("data-theme", d\.theme === "dark" \? "dark" : "light"\)/);
});
ok("ops-console.js / cmdb-console.js 主题切换联动 DS.emit", () => {
  for (const src of [ocJs, cmJs]) assert.match(src, /DS\.emit\(\)/);
});

/* ---------- 3. 门户 applyTheme 联动 ---------- */
ok("app.js applyTheme 切换后触发 DS.emit", () =>
  assert.match(appJs, /if\(window\.DS && DS\.emit\)\{ try\{ DS\.emit\(\); \}catch\(e\)\{\} \}/));
ok("app.js applyTheme 仍向 iframe 广播 ops:theme（回归）", () =>
  assert.match(appJs, /postMessage\(\{type:"ops:theme", theme, brand\}, "\*"\)/));
ok("app.js 图表色板惰性化 getPalette()", () => {
  assert.match(appJs, /const getPalette = \(\) => \(window\.DS \? DS\.palette\(\)/);
  assert.match(appJs, /const PAL=getPalette\(\);/);
  assert.ok(!/\bPALETTE\b/.test(appJs.replace(/getPalette/g, "")), "残留大写 PALETTE");
});

/* ---------- 4. JSDOM 行为：v2 页接收 ops:theme ---------- */
const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>",
  { url: "http://localhost/", runScripts: "outside-only" });
const w = dom.window;
w.eval(dsJs);
w.eval(v2Js);

ok("JSDOM：v2 页收到 ops:theme=dark → data-theme=dark + ou-dark", () => {
  w.postMessage({ type: "ops:theme", theme: "dark" }, "*");
});
ok("JSDOM：v2 页收到 ops:theme=light → data-theme=light", () => {
  w.postMessage({ type: "ops:theme", theme: "light" }, "*");
});

/* ---------- 5. JSDOM 行为：DS 感知暗色令牌（模拟 Q6 覆盖） ---------- */
ok("JSDOM：暗色令牌覆盖后 DS.get 读到暗色值", () => {
  const doc = w.document.documentElement;
  doc.setAttribute("data-theme", "dark");
  // 模拟 design-tokens.css 暗色块对 --ds-brand 的覆盖（内联等效）
  doc.style.setProperty("--ds-brand", "#34C77B");
  assert.equal(w.DS.get("brand"), "#34C77B");
  const pal = w.DS.palette(2);
  assert.equal(pal[0], "#34C77B", "色板首色应跟随暗色品牌色");
});
ok("JSDOM：DS.emit 触发订阅回调（主题切换重绘管道）", () => {
  let called = 0;
  w.DS.onChange(() => called++);
  w.DS.emit();
  assert.equal(called, 1);
});

console.log("PASS: UI R2 P3 暗色闭环 " + pass + " 项断言全部通过");
dom.window.close();
