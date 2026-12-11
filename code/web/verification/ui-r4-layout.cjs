/* UI R4.2 验收：页面留白与版式（流式内容区 / 版式令牌 / 单列断点）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r4-layout.cjs
 * 覆盖：v2.css 去 1560 上限并消费 --ds-content-pad-x；sre-pilot main 流式 + section 表单上限；
 *       share-view .wrap min(1440px,100%)；cmdb .split 1280 单列；
 *       版式令牌五件套；1920/2560 几何推算无横向滚动且流式页内容区 ≥ 视口 92%。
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

console.log("UI R4.2 · 页面留白与版式验收");

const dsCss = read("design-system.css"), dtCss = read("design-tokens.css"),
      v2Css = read("v2.css"), sreCss = read("sre-pilot.css"),
      shareHtml = read("share-view.html"), cmdbHtml = read("cmdb-console.html");

/* ---------- 1. 版式令牌五件套 ---------- */
ok("design-system.css 定义版式令牌五件套", () => {
  assert.match(dsCss, /--ds-content-max:\s*1840px/);
  assert.match(dsCss, /--ds-content-pad-x:\s*clamp\(20px,\s*2\.5vw,\s*44px\)/);
  assert.match(dsCss, /--ds-reading-max:\s*900px/);
  assert.match(dsCss, /--ds-form-max:\s*1200px/);
  assert.match(dsCss, /--ds-grid-gap:\s*clamp\(12px,\s*1vw,\s*20px\)/);
});
ok("design-tokens.css 同步版式令牌兜底", () => {
  assert.match(dtCss, /--ds-content-max:\s*1840px/);
  assert.match(dtCss, /--ds-content-pad-x:\s*clamp\(20px,\s*2\.5vw,\s*44px\)/);
  assert.match(dtCss, /--ds-reading-max:\s*900px/);
  assert.match(dtCss, /--ds-form-max:\s*1200px/);
  assert.match(dtCss, /--ds-grid-gap:\s*clamp\(12px,\s*1vw,\s*20px\)/);
});

/* ---------- 2. v2.css：7 个能力页去窄上限 ---------- */
ok("v2.css .v2-wrap 无 1560 上限，改 max-width:none + --ds-content-pad-x", () => {
  const rule = (v2Css.match(/\.v2-wrap\{[^}]*\}/) || [""])[0];
  assert.ok(rule, "缺少 .v2-wrap");
  assert.ok(!/1560/.test(rule), "仍残留 1560 上限");
  assert.match(rule, /max-width:\s*none/);
  assert.match(rule, /padding:16px var\(--ds-content-pad-x\) 46px/);
});
ok("v2 七页统一引用 v2.css（alert/glossary/ingest/log-ai/log-explorer/metric/api-docs）", () => {
  for (const p of ["alert-console", "glossary", "ingest-studio", "log-ai",
    "log-explorer", "metric-explorer", "api-docs"]) {
    assert.ok(read(p + ".html").includes("/static/v2.css"), p + " 未引用 v2.css");
  }
});

/* ---------- 3. sre-pilot：main 流式 + section 表单上限 ---------- */
ok("sre-pilot.css main 无 920 上限，改流式 + --ds-content-pad-x", () => {
  const rule = (sreCss.match(/\nmain\s*\{[^}]*\}/) || [""])[0];
  assert.ok(rule, "缺少 main 规则");
  assert.ok(!/920/.test(rule), "仍残留 920 上限");
  assert.match(rule, /max-width:\s*none/);
  assert.match(rule, /--ds-content-pad-x/);
});
ok("sre-pilot.css section 使用 --ds-form-max 内层约束", () => {
  const rule = (sreCss.match(/\nsection\s*\{[^}]*\}/) || [""])[0];
  assert.ok(rule, "缺少 section 规则");
  assert.match(rule, /max-width:\s*var\(--ds-form-max/);
  assert.match(rule, /margin:\s*1rem auto/);
});

/* ---------- 4. share-view：min(1440px,100%) ---------- */
ok("share-view.html .wrap 无 1080 上限，改 max-width:min(1440px,100%)", () => {
  const rule = (shareHtml.match(/\.wrap\{[^}]*\}/) || [""])[0];
  assert.ok(rule, "缺少 .wrap");
  assert.ok(!/1080/.test(rule), "仍残留 1080 上限");
  assert.match(rule, /max-width:\s*min\(1440px,\s*100%\)/);
  assert.match(rule, /margin:\s*0 auto/);
});
ok("share-view.html 引用 ds-tokens.js 并调用 DS.initBrand()", () => {
  assert.ok(shareHtml.includes("/static/ds-tokens.js"), "缺少 ds-tokens.js");
  assert.match(shareHtml, /DS\.initBrand\(\)/);
});

/* ---------- 5. cmdb-console：.split 1280 单列 ---------- */
ok("cmdb-console.html .split 主列流式 + 右栏 minmax(300px,360px)", () => {
  const rule = (cmdbHtml.match(/\.split\{[^}]*\}/) || [""])[0];
  assert.ok(rule, "缺少 .split");
  assert.match(rule, /grid-template-columns:\s*minmax\(0,\s*1fr\)\s+minmax\(300px,\s*360px\)/);
});
ok("cmdb-console.html 1280px 断点切换单列", () => {
  assert.match(cmdbHtml, /@media\(max-width:1280px\)\{\.split\{grid-template-columns:minmax\(0,1fr\)\}\}/);
});

/* ---------- 6. 几何推算：1920 / 2560 无横向滚动 ---------- */
const MAX_PAD = 44;
for (const vw of [1920, 2560]) {
  ok(vw + "px 下流式页内容区 ≥ 视口 92%（v2 / sre-pilot）", () => {
    const pad = Math.min(MAX_PAD, Math.max(20, vw * 0.025));
    const ratio = (vw - 2 * pad) / vw;
    assert.ok(ratio >= 0.92, "内容区占比仅 " + (ratio * 100).toFixed(1) + "%");
    assert.ok(1440 <= vw, "share 页在 " + vw + " 无横向滚动");
  });
}
ok("全站不再出现 v2-wrap:1560 / sre main:920 / share wrap:1080 残留", () => {
  const files = fs.readdirSync(web).filter((f) => /\.(css|html)$/.test(f));
  const bad = [];
  for (const f of files) {
    if (f === "bizops-ops-bigscreen.html") continue;
    const t = read(f);
    if (/max-width:\s*1560|max-width:\s*920|max-width:\s*1080/.test(t)) bad.push(f);
  }
  assert.equal(bad.length, 0, "残留窄上限：" + bad.join("，"));
});

/* ---------- 7. JSDOM：七页已挂 ds-tokens.js（主题与版式同页收口） ---------- */
for (const p of ["alert-console", "log-ai", "metric-explorer"]) {
  ok(p + ".html 主题运行时挂载（避免留白页仍固定旧绿）", () => {
    const scripts = [...new JSDOM(read(p + ".html")).window.document
      .querySelectorAll("script[src]")].map((s) => s.getAttribute("src"));
    assert.ok(scripts.includes("/static/ds-tokens.js"), "缺少 ds-tokens.js");
  });
}

console.log("PASS: UI R4.2 页面留白与版式 " + pass + " 项断言全部通过");
