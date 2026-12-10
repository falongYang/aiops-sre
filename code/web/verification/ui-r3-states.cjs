/* UI R3.5 验收：空态 / 骨架 / 错误态三态统一（DS.empty / DS.error / DS.skeleton）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-states.cjs
 * 覆盖：三态工厂 API 与输出（role=status/alert、data-ds-retry、esc 转义）；
 *       design-system.css .ds-state.error 变体；app.js renderView catch 接入；
 *       alert-console.html loadDetail 三态 + loadSeq/detailSeq 并发守卫。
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

console.log("UI R3.5 · 空态/骨架/错误态三态统一验收");

const dsJs = read("ds-tokens.js"), appJs = read("app.js"),
      acHtml = read("alert-console.html"), dsCss = read("design-system.css");

/* ---------- 1. JSDOM：三态工厂 API ---------- */
const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>",
  { url: "http://localhost/", runScripts: "outside-only" });
const w = dom.window;
w.eval(dsJs);

ok("DS.empty / DS.error / DS.skeleton 三态工厂挂 DS 命名空间", () => {
  for (const m of ["empty", "error", "skeleton"]) {
    assert.equal(typeof w.DS[m], "function", "缺少 DS." + m);
  }
});
ok("DS.empty：.ds-state.ds-empty + role=status + 标题/描述", () => {
  const h = w.DS.empty({ title: "暂无告警", desc: "当前筛选条件下没有记录" });
  assert.match(h, /class="ds-state ds-empty"/);
  assert.match(h, /role="status"/);
  assert.match(h, /ds-state-title">暂无告警</);
  assert.match(h, /ds-state-desc">当前筛选条件下没有记录</);
});
ok("DS.empty：esc 转义（title 注入 <script> 不破结构）", () => {
  const h = w.DS.empty({ title: "<script>x</script>" });
  assert.ok(!h.includes("<script>"), "未转义");
  assert.ok(h.includes("&lt;script&gt;"));
});
ok("DS.error：role=alert + data-ds-retry 重试按钮", () => {
  const h = w.DS.error({ title: "加载失败", desc: "网络超时", actLabel: "重试" });
  assert.match(h, /class="ds-state error"/);
  assert.match(h, /role="alert"/);
  assert.match(h, /data-ds-retry="1">重试</);
});
ok("DS.error：无 actLabel 时不渲染重试按钮", () => {
  const h = w.DS.error({ title: "加载失败", desc: "x" });
  assert.ok(!h.includes("data-ds-retry"));
});
ok("DS.skeleton(n)：n 条 .ds-skeleton-line", () => {
  const h = w.DS.skeleton(3);
  assert.equal((h.match(/ds-skeleton-line/g) || []).length, 3);
});
ok("DS.skeleton()：默认 4 条", () =>
  assert.equal((w.DS.skeleton().match(/ds-skeleton-line/g) || []).length, 4));

/* ---------- 2. design-system.css error 变体 ---------- */
ok("design-system.css .ds-state.error 变体（danger 色）", () => {
  assert.match(dsCss, /\.ds-state\.error \.ds-state-ico \{ color: var\(--ds-danger\); \}/);
  assert.match(dsCss, /\.ds-state\.error \.ds-state-title \{ color: var\(--ds-danger\); \}/);
});
ok("design-system.css .ds-state-act.ghost 次级按钮变体", () =>
  assert.match(dsCss, /\.ds-state \.ds-state-act\.ghost \{/));

/* ---------- 3. app.js renderView catch 接入（错误态带重试） ---------- */
ok("app.js renderView catch 分支消费 DS.error + data-ds-retry 重试", () => {
  assert.match(appJs, /if\(window\.DS && DS\.error\)\{\s*\n\s*viewEl\.innerHTML=DS\.error\(\{icon:"warn", title:"加载失败", desc:ex\.message, actLabel:"重试"\}\);/);
  assert.match(appJs, /viewEl\.querySelectorAll\("\[data-ds-retry\]"\)\.forEach\(b=>\{\s*\n\s*b\.onclick=\(\)=>renderView\(module, sub, params\);/);
});

/* ---------- 4. alert-console.html loadDetail 三态 + 并发守卫 ---------- */
ok("alert-console.html loadDetail 骨架屏 DS.skeleton(5)", () =>
  assert.match(acHtml, /DS\.skeleton\)\?DS\.skeleton\(5\)/));
ok("alert-console.html loadDetail 空态 DS.empty({icon:\"alert\"})", () =>
  assert.match(acHtml, /DS\.empty\)\?DS\.empty\(\{icon:"alert"/));
ok("alert-console.html loadDetail 错误态 DS.error + 重试绑定", () => {
  assert.match(acHtml, /DS\.error\)\?DS\.error\(\{title:"详情加载失败", desc:e\.message, actLabel:"重试"\}\)/);
  assert.match(acHtml, /dp\.querySelectorAll\("\[data-ds-retry\]"\)\.forEach/);
});
ok("loadList/loadDetail 并发守卫（seq 序号，旧响应丢弃）", () => {
  assert.match(acHtml, /var seq=\+\+loadSeq;/);
  assert.match(acHtml, /var seq=\+\+detailSeq;/);
  assert.match(acHtml, /if\(seq!==loadSeq\) return;/);
  assert.match(acHtml, /if\(seq!==detailSeq\) return;/);
});

/* ---------- 5. ui-enhance.js 空表空态消费 ---------- */
ok("ui-enhance.js 空表空态消费 DS.empty 工厂", () =>
  assert.match(read("ui-enhance.js"), /DS\.empty\(\{/, "ui-enhance.js 未消费 DS.empty"));

console.log("PASS: UI R3.5 三态统一 " + pass + " 项断言全部通过");
dom.window.close();
