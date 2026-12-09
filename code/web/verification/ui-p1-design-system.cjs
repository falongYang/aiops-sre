/* UI 优化 P1 验收：统一设计系统底座（结构/令牌/兼容性断言）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-p1-design-system.cjs
 * 说明：JSDOM 不加载外链 CSS，故对 CSS 做结构化静态断言；并解析门户 DOM 校验加载顺序。
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const root = path.resolve(__dirname, "../../..");
const web = path.join(root, "code/web");
const dsCss = fs.readFileSync(path.join(web, "design-system.css"), "utf8");
const portalHtml = fs.readFileSync(path.join(web, "portal.html"), "utf8");
let pass = 0;
const ok = (name, fn) => { fn(); pass++; console.log("  ✓ " + name); };

console.log("UI P1 · 设计系统底座验收");

// 1. 权威 token 齐全且取值正确
const REQUIRED = {
  "--ds-brand": "#009B4D", "--ds-brand-600": "#007A3C", "--ds-brand-50": "#E6F6EE",
  "--ds-ok": "#009B4D", "--ds-warn": "#E9871A", "--ds-danger": "#D94B3D", "--ds-info": "#3B7FD4",
  "--ds-ink": "#16241C", "--ds-muted": "#6B7A72", "--ds-line": "#E2E9E5",
  "--ds-bg": "#F4F7F5", "--ds-surface": "#FFFFFF",
  "--ds-r-ctrl": "8px", "--ds-r-card": "12px", "--ds-r-pop": "14px",
  "--ds-fs-body": "14px", "--ds-sp-4": "16px",
  "--ds-z-modal": "1000", "--ds-z-toast": "2000", "--ds-ease": "160ms cubic-bezier(.2, .7, .2, 1)"
};
for (const [k, v] of Object.entries(REQUIRED)) {
  ok("token " + k + " = " + v, () => {
    const m = dsCss.match(new RegExp(k.replace(/[-]/g, "\\-") + "\\s*:\\s*([^;]+);"));
    assert.ok(m, "缺少 token " + k);
    assert.equal(m[1].trim(), v);
  });
}

// 2. 历史 token 全部重绑到 --ds-*（向后兼容）
const ALIASES = ["--green", "--green-d", "--green-l", "--g", "--gd", "--ou-green",
  "--pt-green", "--cx-green", "--ai-green", "--ai-line", "--ink", "--muted", "--line", "--bg", "--card"];
for (const k of ALIASES) {
  ok("兼容别名 " + k + " 映射到 --ds", () => {
    const m = dsCss.match(new RegExp(k.replace(/[-]/g, "\\-") + "\\s*:\\s*([^;]+);"));
    assert.ok(m, "缺少别名 " + k);
    assert.match(m[1], /var\(--ds-/, k + " 必须映射到 --ds token");
  });
}

// 3. CSS 语法健康：花括号平衡
ok("CSS 花括号平衡", () => {
  const open = (dsCss.match(/\{/g) || []).length;
  const close = (dsCss.match(/\}/g) || []).length;
  assert.equal(open, close, "花括号不平衡");
  assert.ok(open > 20, "规则数量异常偏少");
});

// 4. 三态/骨架/reduced-motion 等交互组件类已就位
for (const cls of [".ds-state", ".ds-skeleton-line", "prefers-reduced-motion", ":focus-visible"]) {
  ok("包含增强选择器 " + cls, () => assert.ok(dsCss.includes(cls), "缺少 " + cls));
}

// 5. 门户加载顺序：design-system.css 必须是最后一个样式表
const dom = new JSDOM(portalHtml);
const doc = dom.window.document;
ok("门户最后加载 design-system.css", () => {
  const links = [...doc.querySelectorAll('link[rel="stylesheet"]')].map(l => l.getAttribute("href"));
  assert.equal(links[links.length - 1], "/static/design-system.css", "设计系统必须最后加载");
  // 历史样式表全部保留
  for (const h of ["styles.css", "ui-kit.css", "platform-polish.css", "ai-assistant.css"]) {
    assert.ok(links.some(l => l && l.endsWith(h)), "历史样式表缺失: " + h);
  }
});

// 6. 所有历史样式文件仍存在（未删除）
for (const f of ["styles.css", "workbench.css", "analytics.css", "health.css", "console-ext.css",
  "ops-ui.css", "ui-kit.css", "platform-polish.css", "report-charts.css", "ai-assistant.css"]) {
  ok("历史文件保留 " + f, () => assert.ok(fs.existsSync(path.join(web, f)), "缺失 " + f));
}

console.log("PASS: UI P1 设计系统底座全部断言通过（" + pass + " 项）");
dom.window.close();
