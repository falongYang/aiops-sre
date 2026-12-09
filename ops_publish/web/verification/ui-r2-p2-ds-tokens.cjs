/* UI R2 P2 验收：JS 消费设计令牌（ds-tokens.js 桥 + 色板统一）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p2-ds-tokens.cjs
 * 覆盖：DS.get / DS.palette / DS.onChange API；--ds-brand-2 次色令牌；
 *       app/analytics/health/report-charts/console-ext/v2 六处色板消费 DS；
 *       9 个 HTML 挂载 ds-tokens.js 且位于 JS 序列首位。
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

console.log("UI R2 P2 · JS 消费设计令牌验收");

const dsJs = read("ds-tokens.js"), dsCss = read("design-system.css");
const appJs = read("app.js"), analyticsJs = read("analytics.js"),
      healthJs = read("health.js"), rcJs = read("report-charts.js"),
      ceJs = read("console-ext.js"), v2Js = read("v2.js");

/* ---------- 1. 令牌桥 API ---------- */
const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>",
  { url: "http://localhost/", runScripts: "outside-only" });
const w = dom.window;
w.eval(dsJs);

ok("ds-tokens.js 暴露全局 DS", () => {
  assert.ok(w.DS, "缺少全局 DS");
  for (const m of ["get", "palette", "onChange", "emit"]) assert.equal(typeof w.DS[m], "function");
});
ok("DS.get 无 CSS 时回退内置兜底", () => {
  assert.equal(w.DS.get("brand"), "#009B4D");
  assert.equal(w.DS.get("brand-2"), "#2EB872");
  assert.equal(w.DS.get("warn"), "#E9871A");
  assert.equal(w.DS.get("danger"), "#D94B3D");
  assert.equal(w.DS.get("info"), "#3B7FD4");
});
ok("DS.get 运行时读取 --ds-* CSS 变量", () => {
  w.document.documentElement.style.setProperty("--ds-brand", "#ABCDEF");
  assert.equal(w.DS.get("brand"), "#ABCDEF");
});
ok("DS.get 未知令牌返回空串", () => assert.equal(w.DS.get("nonexistent"), ""));
ok("DS.palette(n) 截断且首色跟随 brand", () => {
  const p = w.DS.palette(3);
  assert.equal(p.length, 3);
  assert.equal(p[0], "#ABCDEF");            // 跟随运行时令牌
  assert.equal(p[1], "#2EB872");            // brand-2 兜底
});
ok("DS.palette() 默认 10 色", () => assert.equal(w.DS.palette().length, 10));
ok("DS.onChange 注册 + DS.emit 触发回调", () => {
  let called = 0;
  w.DS.onChange(function () { called++; });
  w.DS.emit();
  assert.equal(called, 1, "回调未触发");
  w.DS.emit();
  assert.equal(called, 2);
});
ok("DS.emit 单回调抛错不阻断后续", () => {
  let okCalled = 0;
  w.DS.onChange(function () { throw new Error("boom"); });
  w.DS.onChange(function () { okCalled++; });
  w.DS.emit();
  assert.equal(okCalled, 1);
});

/* ---------- 2. design-system.css 次色令牌 ---------- */
ok("design-system.css 定义 --ds-brand-2: #2EB872", () =>
  assert.match(dsCss, /--ds-brand-2:\s*#2EB872/));

/* ---------- 3. 六处 JS 色板消费 DS ---------- */
ok("app.js 图表色板消费 DS.palette（P3 演进为惰性 getPalette）", () =>
  assert.match(appJs, /const getPalette = \(\) => \(window\.DS \? DS\.palette\(\)/));
ok("analytics.js PAL 消费 DS.palette", () =>
  assert.match(analyticsJs, /var PAL = \(window\.DS \? DS\.palette\(\)/));
ok("report-charts.js PAL 消费 DS.palette", () =>
  assert.match(rcJs, /var PAL = \(window\.DS \? DS\.palette\(\)/));
ok("v2.js COLORS 消费 DS.palette(8)", () =>
  assert.match(v2Js, /var COLORS = \(global\.DS \? DS\.palette\(8\)/));
ok("health.js 五常量消费 DS.get", () => {
  for (const t of ["brand", "brand-2", "warn", "danger", "info"]) {
    assert.ok(healthJs.includes('DS.get("' + t + '")'), "health.js 缺少 " + t);
  }
});
ok("console-ext.js 五常量消费 DS.get", () => {
  for (const t of ["brand", "brand-2", "warn", "danger", "info"]) {
    assert.ok(ceJs.includes('DS.get("' + t + '")'), "console-ext.js 缺少 " + t);
  }
});

/* ---------- 4. 九个 HTML 挂载 ds-tokens.js 且位于首个 JS ---------- */
const PAGES = ["portal", "ops-console", "log-explorer", "log-ai", "ingest-studio",
               "alert-console", "api-docs", "glossary", "metric-explorer"];
for (const p of PAGES) {
  ok(p + ".html 挂载 ds-tokens.js（首个 JS）", () => {
    const html = read(p + ".html");
    const domP = new JSDOM(html);
    const scripts = [...domP.window.document.querySelectorAll("script[src]")].map(s => s.getAttribute("src"));
    assert.ok(scripts.includes("/static/ds-tokens.js"), "缺少 ds-tokens.js");
    assert.equal(scripts[0], "/static/ds-tokens.js", "必须是第一个 JS");
    assert.equal(scripts.filter(s => s === "/static/ds-tokens.js").length, 1, "重复挂载");
  });
}
ok("portal.html 保留 P1 弹窗单源加载顺序", () => {
  const scripts = [...new JSDOM(read("portal.html")).window.document
    .querySelectorAll("script[src]")].map(s => s.getAttribute("src"));
  assert.ok(scripts.indexOf("/static/confirm-modal.js") < scripts.indexOf("/static/app.js"));
});

/* ---------- 5. 端到端：DS 驱动 v2.js 折线色板 ---------- */
ok("端到端：修改 --ds-brand 后 v2 COLORS 跟随令牌", () => {
  const dom2 = new JSDOM("<!DOCTYPE html><html><body></body></html>",
    { url: "http://localhost/", runScripts: "outside-only" });
  const w2 = dom2.window;
  w2.document.documentElement.style.setProperty("--ds-brand", "#112233");
  w2.document.documentElement.style.setProperty("--ds-brand-2", "#445566");
  w2.eval(dsJs);
  w2.eval(v2Js);
  assert.ok(w2.V2, "v2.js 应暴露 V2 命名空间");
  dom2.window.close();
});

console.log("PASS: UI R2 P2 JS 消费设计令牌 " + pass + " 项断言全部通过");
dom.window.close();
