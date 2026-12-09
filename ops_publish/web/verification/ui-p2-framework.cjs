/* UI 优化 P2 验收：主框架（登录/顶栏/侧栏/内容区/通用组件）的结构与设计规则
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-p2-framework.cjs
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const root = path.resolve(__dirname, "../../..");
const web = path.join(root, "code/web");
const css = fs.readFileSync(path.join(web, "design-system.css"), "utf8");
const html = fs.readFileSync(path.join(web, "portal.html"), "utf8");
const appJs = fs.readFileSync(path.join(web, "app.js"), "utf8");
let pass = 0;
const ok = (name, fn) => { fn(); pass++; console.log("  ✓ " + name); };

console.log("UI P2 · 主框架验收");

const dom = new JSDOM(html);
const doc = dom.window.document;

// 1. 主框架 DOM 齐备
for (const id of ["login", "loginForm", "app", "sidebar", "content", "crumb", "quickBar", "sectionBar", "view", "tenantSel", "logoutBtn"]) {
  ok("主框架节点 #" + id, () => assert.ok(doc.getElementById(id), "缺少 #" + id));
}
ok("顶栏与选择器", () => {
  assert.ok(doc.querySelector("header.topbar"), "缺少 header.topbar");
  assert.ok(doc.querySelector(".brand-name"), "缺少品牌名");
  assert.ok(doc.querySelector(".sidebar"), "缺少 .sidebar");
});

// 2. 登录页演示账号提示存在（不伪造功能）
ok("登录演示账号提示保留", () => {
  const hint = doc.querySelector(".login-hint");
  assert.ok(hint && /admin/.test(hint.textContent), "演示账号提示缺失");
});

// 3. app.js 渲染侧栏所依赖的类名仍存在（向后兼容）
for (const cls of ["sb-tools", "sb-list", "sb-extras", "mod", "mod-head", "sub", "sub-item", "sb-foot"]) {
  ok("侧栏渲染类名 " + cls, () => assert.ok(appJs.includes(cls), "app.js 未使用 " + cls));
}

// 4. P2 增强样式规则存在
for (const rule of [
  ".login-wrap", ".login-card", ".login-form input:focus", ".login-form button:active",
  ".topbar { background", ".tenant-sel, .btn-ghost", ".sb-brand-txt",
  ".mod-head .ico", ".sub-item .sub-bullet", ".sub-item.active .sub-bullet",
  ".view-title { font-size"
]) {
  ok("P2 样式规则 " + rule, () => assert.ok(css.includes(rule), "缺少规则: " + rule));
}

// 5. 交互增强：焦点可达、动效、减少动效
ok("键盘焦点可达规则", () => assert.ok(css.includes(":focus-visible")));
ok("减少动效偏好", () => assert.ok(css.includes("prefers-reduced-motion")));

// 6. CSS 花括号仍平衡
ok("CSS 花括号平衡", () => {
  assert.equal((css.match(/\{/g) || []).length, (css.match(/\}/g) || []).length);
});

console.log("PASS: UI P2 主框架全部断言通过（" + pass + " 项）");
dom.window.close();
