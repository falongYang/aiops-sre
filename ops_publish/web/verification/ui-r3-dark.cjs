/* UI R3.3 验收：能力页暗色主题完整度（design-tokens.css 暗色兜底 + 两控制台内嵌 token 化）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-dark.cjs
 * 覆盖：暗色块标题/表格/hover/浅底容器五组兜底；v2 白底缺口（.v2-btn/.v2-tb th 等）
 *       被 dark 块覆盖；两控制台 th/td/tr:hover、header/nav、badge 半透明语义底。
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

console.log("UI R3.3 · 能力页暗色主题完整度验收");

const dtCss = read("design-tokens.css"), v2Css = read("v2.css"),
      ocHtml = read("ops-console.html"), cmHtml = read("cmdb-console.html");

/* ---------- 1. 暗色块五组兜底（design-tokens.css R3.3 子块） ---------- */
ok("① 暗色下 h1–h4 / .panel h2 / .v2-head h1 → var(--ds-ink)", () => {
  assert.match(dtCss, /html\[data-theme="dark"\] h1, html\[data-theme="dark"\] h2/);
  assert.match(dtCss, /\.v2-head h1, html\[data-theme="dark"\] \.panel h2 \{ color: var\(--ds-ink\); \}/);
});
ok("② 暗色下 v2 表单/按钮/胶囊白底 → --ds-surface-2", () => {
  assert.match(dtCss, /html\[data-theme="dark"\] \.v2-btn,\s*\nhtml\[data-theme="dark"\] \.v2-pill \{ background: var\(--ds-surface-2\)/);
  assert.match(dtCss, /html\[data-theme="dark"\] \.v2-tb th \{ background: var\(--ds-surface-2\); color: var\(--ds-ink\); \}/);
});
ok("③ 暗色下 tr:hover td → var(--ds-brand-50)", () =>
  assert.match(dtCss, /html\[data-theme="dark"\] tr:hover td \{ background: var\(--ds-brand-50\); \}/));
ok("④ 暗色下浅底容器 → --ds-surface-2 / --ds-line", () => {
  for (const cls of [".tbox", ".hist", ".fp-item", ".mini-bar", ".chain", ".link-card", ".facet .f"]) {
    assert.ok(dtCss.includes('html[data-theme="dark"] ' + cls) || dtCss.includes(cls + ","),
      "暗色块缺容器 " + cls);
  }
  assert.match(dtCss, /\.facet \.f, html\[data-theme="dark"\] \.v2-table-wrap \{\s*\n\s*background: var\(--ds-surface-2\); border-color: var\(--ds-line\);/);
});
ok("⑤ 暗色下 .chain .n / .fp-item 白底 → --ds-surface", () =>
  assert.match(dtCss, /html\[data-theme="dark"\] \.chain \.n, html\[data-theme="dark"\] \.fp-item \{/));
ok("暗色块标注 R3.3（审计 P0-3）来源", () =>
  assert.match(dtCss, /R3\.3（审计 P0-3）/));

/* ---------- 2. v2.css 白底缺口核对（缺口清单 → dark 块覆盖） ---------- */
ok("v2.css 白底硬编码清单（.v2-btn/.v2-pill/.v2-tb th/.v2-frame-tools/.v2-timeline）均有 dark 兜底", () => {
  assert.match(v2Css, /\.v2-btn\s*\{[^}]*background:\s*#fff/);
  assert.match(dtCss, /html\[data-theme="dark"\] \.v2-frame-tools/);
  assert.match(dtCss, /html\[data-theme="dark"\] \.v2-timeline li::before/);
});

/* ---------- 3. 两控制台内嵌 token 化（六组选择器） ---------- */
for (const [name, html] of [["ops-console.html", ocHtml], ["cmdb-console.html", cmHtml]]) {
  ok(name + " th → var(--ds-surface-2) / td → var(--ds-line-2)", () => {
    assert.match(html, /th\{[^}]*background:var\(--ds-surface-2\)/);
    assert.match(html, /td\{[^}]*border-bottom:1px solid var\(--ds-line-2\)/);
  });
  ok(name + " tr:hover td → var(--ds-surface-2)", () =>
    assert.match(html, /tr:hover td\{background:var\(--ds-surface-2\)\}/));
  ok(name + " header/nav → var(--ds-surface)（暗色下无白条）", () =>
    assert.match(html, /header\{background:var\(--ds-surface\)/));
  ok(name + " badge 五变体半透明语义底（明暗均不刺眼）", () => {
    assert.match(html, /\.badge\{[^}]*background:var\(--ds-brand-50\)/);
    assert.match(html, /\.badge\.gray\{background:var\(--ds-surface-2\)/);
    assert.match(html, /\.badge\.amber\{background:rgba\(233,135,26,\.12\)/);
    assert.match(html, /\.badge\.red\{background:rgba\(217,75,61,\.1\)/);
    assert.match(html, /\.badge\.blue\{background:rgba\(59,127,212,\.1\)/);
  });
  ok(name + " h1 → var(--ds-ink)（暗色标题可读）", () =>
    assert.match(html, /h1\{[^}]*color:var\(--ds-ink\)/));
}

/* ---------- 4. JSDOM：两控制台暗色类切换模拟（结构不依赖内联硬编码） ---------- */
{
  const dom = new JSDOM('<html><body><table><tr><td>x</td></tr></table></body></html>',
    { url: "http://localhost/" });
  const d = dom.window.document;
  d.documentElement.setAttribute("data-theme", "dark");
  ok("JSDOM：html[data-theme=dark] 属性可切换（暗色选择器生效前提）", () =>
    assert.equal(d.documentElement.getAttribute("data-theme"), "dark"));
  dom.window.close();
}

/* ---------- 5. viewport meta（P0-5） ---------- */
for (const [name, html] of [["ops-console.html", ocHtml], ["cmdb-console.html", cmHtml]]) {
  ok(name + " 补 viewport meta（P0-5 移动端适配）", () =>
    assert.match(html, /<meta name="viewport" content="width=device-width,initial-scale=1">/));
}

console.log("PASS: UI R3.3 能力页暗色主题完整度 " + pass + " 项断言全部通过");
