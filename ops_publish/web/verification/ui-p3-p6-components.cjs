/* UI 优化 P3–P6 验收：通用组件 / 独立页令牌层 / 交互增强
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-p3-p6-components.cjs
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const root = path.resolve(__dirname, "../../..");
const web = path.join(root, "code/web");
const css = fs.readFileSync(path.join(web, "design-system.css"), "utf8");
const tokens = fs.readFileSync(path.join(web, "design-tokens.css"), "utf8");
const enhance = fs.readFileSync(path.join(web, "ui-enhance.js"), "utf8");
const portal = fs.readFileSync(path.join(web, "portal.html"), "utf8");
let pass = 0;
const ok = (name, fn) => { fn(); pass++; console.log("  ✓ " + name); };

console.log("UI P3–P6 · 通用组件与交互验收");

// 1. 所有独立页都加载令牌层（最后一个样式表）——R7 起 19 页（R5 screen-view + R6 telecom-console 等）
const pages = fs.readdirSync(web).filter(f => f.endsWith(".html") && f !== "portal.html");
ok("独立页数量 ≥ 15（当前 " + pages.length + "）", () => assert.ok(pages.length >= 15));
pages.forEach(function (f) {
  ok("令牌层 " + f, function () {
    const s = fs.readFileSync(path.join(web, f), "utf8");
    assert.ok(s.includes("/static/design-tokens.css"), "未加载令牌层");
    const head = s.slice(0, s.indexOf("</head>"));
    assert.ok(head.indexOf("design-tokens.css") > head.indexOf("<title") || !head.includes("<title"),
      "令牌层应位于 head 内");
  });
});

// 2. 令牌层无组件几何规则（安全约束）
ok("令牌层不含激进组件规则", function () {
  assert.ok(!/\.(card|panel|btn|table|mod)\s*\{/.test(tokens), "令牌层不应包含组件几何规则");
  assert.ok(tokens.includes("--ds-brand") && tokens.includes("--green:"), "令牌重绑应齐全");
  assert.ok(tokens.includes("prefers-reduced-motion") && tokens.includes(":focus-visible"));
});

// 3. 设计系统通用组件规则齐备（P2 续 + P3–P6）
for (const rule of [
  ".vact, .export-btn, .btn-ghost", ".ov-cards .card", ".panel table thead th",
  ".b-normal, .b-ok", ".modal-overlay", ".modal-body .fld input:focus",
  ".sidebar .sub-item.active", ".chart-moved-tip", ".err-box", ".ds-state",
  ".ds-skeleton-line", ".ds-dot", ".ds-empty", ".ds-trend-up", ".ds-trend-down",
  "@media (max-width: 900px)"
]) {
  ok("组件规则 " + rule, () => assert.ok(css.includes(rule), "缺少规则: " + rule));
}

// 4. 交互增强脚本：加载位置 + 关键函数
ok("门户加载 ui-enhance.js", () => {
  const dom = new JSDOM(portal);
  const scripts = [...dom.window.document.querySelectorAll("script[src]")].map(s => s.getAttribute("src"));
  assert.ok(scripts.includes("/static/ui-enhance.js"));
  assert.ok(scripts.includes("/static/platform-polish.js"));
});
for (const token of ["dsUiEnhance", "MutationObserver", "ds-empty", "ds-dot", "seen"]) {
  ok("ui-enhance 关键标识 " + token, () => assert.ok(enhance.includes(token), "缺少 " + token));
}

// 5. 真实 DOM 行为：把增强脚本注入模拟视图，验证空态与圆点注入
(function () {
  const dom = new JSDOM('<!doctype html><html><body><div id="view"></div></body></html>', { runScripts: "outside-only" });
  const w = dom.window;
  const view = w.document.getElementById("view");
  view.innerHTML = '<div class="panel"><table><tbody></tbody></table></div>' +
    '<div class="chart-box"><h4>测试图</h4><canvas></canvas></div>';
  w.eval(enhance);
  // JSDOM 中 readyState 停在 loading，脚本注册了 DOMContentLoaded 监听；这里显式派发以模拟真实浏览器
  w.document.dispatchEvent(new w.Event("DOMContentLoaded"));
  ok("空表注入 .ds-empty", () => assert.ok(view.querySelector(".ds-empty"), "未注入空态"));
  ok("图表标题注入 .ds-dot", () => assert.ok(view.querySelector(".chart-box h4 .ds-dot"), "未注入圆点"));
  // 幂等：重复调用不应重复注入
  w.dsUiEnhance(); w.dsUiEnhance();
  ok("重复调用幂等（空态仅 1 个）", () => assert.equal(view.querySelectorAll(".ds-empty").length, 1));
  ok("重复调用幂等（圆点仅 1 个）", () => assert.equal(view.querySelectorAll(".ds-dot").length, 1));
  // 有数据时不应注入空态
  view.innerHTML = '<div class="panel"><table><tbody><tr><td>1</td></tr></tbody></table></div>';
  // 新 DOM 节点未被 WeakSet 标记，MutationObserver 回调可能异步；直接调用刷新
  w.dsUiEnhance();
  ok("有数据不注入空态", () => assert.equal(view.querySelectorAll(".ds-empty").length, 0));
  dom.window.close();
})();

console.log("PASS: UI P3–P6 通用组件与交互全部断言通过（" + pass + " 项）");
