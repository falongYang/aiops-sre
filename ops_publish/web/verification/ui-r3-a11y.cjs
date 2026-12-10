/* UI R3.6 + 审计 P0/P1 交互与可访问性验收
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-a11y.cjs
 * 覆盖：侧栏 mod-head/sub-item 键盘可达与 aria-expanded/aria-current；
 *       quick-item aria-current；drawChart canvas role=img；
 *       portal.html skip-link；th scope=col（4 处）；
 *       P0-1 submitModal 防重；P1 wzModal Esc 泄漏修复 / confirmModal 转义 + okLabel。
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

console.log("UI R3.6 + 审计 P0/P1 · 可访问性与交互验收");

const appJs = read("app.js"), ocJs = read("ops-console.js"),
      ceJs = read("console-ext.js"), ocHtml = read("ops-console.html"),
      cmHtml = read("cmdb-console.html"), acHtml = read("alert-console.html"),
      portalHtml = read("portal.html"), dsCss = read("design-system.css"),
      cmJs = read("confirm-modal.js");

/* ---------- 1. 侧栏键盘可达（app.js renderSidebar） ---------- */
ok("mod-head 键盘可达：role=button + tabindex=0 + aria-expanded", () => {
  assert.match(appJs, /head\.setAttribute\("role","button"\)/);
  assert.match(appJs, /head\.setAttribute\("tabindex","0"\)/);
  assert.match(appJs, /head\.setAttribute\("aria-expanded"/);
});
ok("mod-head onclick 同步 aria-expanded 状态", () =>
  assert.match(appJs, /head\.setAttribute\("aria-expanded", mod\.classList\.contains\("open"\)\?"true":"false"\);/));
ok("sub-item 键盘可达 + 当前视图 aria-current=page", () => {
  assert.match(appJs, /it\.setAttribute\("role","button"\)/);
  assert.match(appJs, /it\.setAttribute\("tabindex","0"\)/);
  assert.match(appJs, /it\.setAttribute\("aria-current","page"\)/);
});
ok("sub-item active 切换同步 aria-current（切换视图播报当前位置）", () => {
  assert.match(appJs, /if\(on\) el\.setAttribute\("aria-current","page"\);/);
  assert.match(appJs, /else el\.removeAttribute\("aria-current"\);/);
});
ok("quick-item 当前项 aria-current=page", () =>
  assert.match(appJs, /' aria-current="page"':""/));

/* ---------- 2. 侧栏键盘委托（Enter/Space → click 同路径） ---------- */
ok("键盘委托扩展至 .mod-head / .sub-item（Enter/Space 激活）", () =>
  assert.match(appJs, /el\.classList\.contains\("mod-head"\) \|\| el\.classList\.contains\("sub-item"\)/));

/* ---------- 3. drawChart canvas aria ---------- */
ok("drawChart canvas 补 role=img + aria-label（图表可感知）", () => {
  assert.match(appJs, /canvas\.setAttribute\("role","img"\)/);
  assert.match(appJs, /canvas\.setAttribute\("aria-label", ch\.title\|\|"数据图表"\)/);
});

/* ---------- 4. skip-link ---------- */
ok("portal.html body 首行 skip-link（跳到主内容）", () => {
  const d = new JSDOM(portalHtml).window.document;
  const a = d.querySelector("body > .skip-link");
  assert.ok(a, "缺少 skip-link");
  assert.equal(a.getAttribute("href"), "#view");
  assert.ok(/跳到主内容/.test(a.textContent));
});
ok("design-system.css .skip-link 视觉隐藏 + :focus 可见", () => {
  assert.match(dsCss, /\.skip-link \{/);
  assert.match(dsCss, /\.skip-link:focus \{/);
});

/* ---------- 5. 表头语义（th scope=col，4 处） ---------- */
ok("ops-console.js table() 表头 scope=col", () =>
  assert.match(ocJs, /'<th scope="col">' \+ esc\(c\[1\]\)/));
ok("console-ext.js tblHtml() 表头 scope=col", () =>
  assert.match(ceJs, /'<th scope="col">' \+ esc0\(c\[1\]\)/));
ok("app.js renderTable() 表头 scope=col", () =>
  assert.match(appJs, /<th scope="col" class="col-\$\{col\.key\}">/));
ok("alert-console.html 列表表头 scope=col", () =>
  assert.match(acHtml, /<thead><tr><th scope="col"><\/th><th scope="col">时间<\/th>/));

/* ---------- 6. P0-1：submitModal 防重 ---------- */
ok("P0-1 submitModal 保存按钮防重（disabled + 保存中… + finally 恢复）", () => {
  assert.match(ocJs, /var mOk = \$\("mOk"\);/);
  assert.match(ocJs, /if \(mOk\) \{ mOk\.disabled = true; mOk\.textContent = "保存中…"; \}/);
  assert.match(ocJs, /finally \{ if \(mOk\) \{ mOk\.disabled = false; mOk\.textContent = "保存"; \} \}/);
  assert.match(ocHtml, /<button class="btn" id="mOk" onclick="OC\.submitModal\(\)">保存<\/button>/);
});

/* ---------- 7. P1：wzModal Esc 泄漏修复 + 焦点归还 ---------- */
ok("P1 wzModal Esc 监听与弹窗同生命周期（ov._esc 统一摘除）", () => {
  assert.match(acHtml, /ov\._esc=function\(e\)\{ if\(e\.key==="Escape"\)\{ e\.preventDefault\(\); wzClose\(ov\); \} \};/);
  assert.match(acHtml, /document\.addEventListener\("keydown",ov\._esc\);/);
});
ok("P1 wzClose 统一摘除 Esc 监听（多路径关闭均不残留）", () => {
  assert.match(acHtml, /if\(ov\._esc\)\{ document\.removeEventListener\("keydown",ov\._esc\); ov\._esc=null; \}/);
});
ok("P1 wzModal 焦点归还打开前元素（document.contains 防悬挂）", () =>
  assert.match(acHtml, /if\(ov\._prev&&ov\._prev\.focus&&document\.contains\(ov\._prev\)\)/));

/* ---------- 8. P1：confirmModal message 转义 + okLabel ---------- */
ok("P1 confirm-modal.js message 统一 esc 转义", () => {
  assert.match(cmJs, /'<div class="cx-body">' \+ esc\(message \|\| ""\) \+ "<\/div>"/);
});
ok("P1 confirm-modal.js danger 场景支持第四参 okLabel", () =>
  assert.match(cmJs, /esc\(danger \? \(okLabel \|\| "确认删除"\) : "确认"\)/));
ok("P1 ops-console.js 本地 confirmModal 优先委托全局单源实现", () =>
  assert.match(ocJs, /if \(window\.confirmModal\) return window\.confirmModal\(title, message, danger, okLabel\);/));
ok("P1 回滚/归档 okLabel 文案（不再误显「确认删除」）", () => {
  assert.match(ocJs, /true, "确认回滚"\)\)/);
  assert.match(ceJs, /true, "确认执行"\)\)/);
});
ok("ops-console.html 补引 confirm-modal.js（icons.js 之后）", () => {
  const s = [...new JSDOM(ocHtml).window.document.querySelectorAll("script[src]")]
    .map(x => x.getAttribute("src"));
  assert.ok(s.includes("/static/confirm-modal.js"));
  assert.ok(s.indexOf("/static/confirm-modal.js") > s.indexOf("/static/icons.js"));
});

/* ---------- 9. JSDOM：confirmModal 端到端（转义 + okLabel） ---------- */
{
  const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>",
    { url: "http://localhost/", runScripts: "outside-only" });
  const w = dom.window;
  w.eval(cmJs);
  w.confirmModal("回滚", "<b>确认回滚？</b>", true, "确认回滚");
  const ov = w.document.querySelector(".cx-mask");
  ok("JSDOM：danger okLabel 按钮文案 + message 转义不破结构", () => {
    assert.ok(ov.querySelector("button") || ov, "弹窗挂载");
    assert.ok(ov.innerHTML.includes("&lt;b&gt;确认回滚？&lt;/b&gt;"), "message 未转义");
    assert.ok(ov.innerHTML.includes("确认回滚</button>"), "okLabel 未生效");
  });
  dom.window.close();
}

console.log("PASS: UI R3.6 + 审计 P0/P1 可访问性与交互 " + pass + " 项断言全部通过");
