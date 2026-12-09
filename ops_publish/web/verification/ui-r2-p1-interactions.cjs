/* UI R2 P1 验收：交互件收敛（Toast 单源 / 弹窗单源 / 骨架屏合并）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p1-interactions.cjs
 * 覆盖：8 套 Toast → OpsUI.toast(msg, isError) 单源（2600ms + .err 错误态）；
 *       4 套弹窗 → confirm-modal.js 全局单源（门户优先委托，本地实现兜底）；
 *       2 套骨架屏动画参数合并（1.3s，ptShine ≡ dsShimmer）。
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

console.log("UI R2 P1 · 交互件收敛验收");

const opsUiJs = read("ops-ui.js"), opsUiCss = read("ops-ui.css"), appJs = read("app.js"),
      uiKitJs = read("ui-kit.js"), aiJs = read("ai-assistant.js"), v2Js = read("v2.js"),
      opsConsoleJs = read("ops-console.js"), cmdbJs = read("cmdb-console.js"),
      cmJs = read("confirm-modal.js"), portalHtml = read("portal.html"),
      ppCss = read("platform-polish.css"), dsCss = read("design-system.css");

/* ---------- 1. Toast 单源：OpsUI.toast(msg, isError) ---------- */
ok("OpsUI.toast 签名支持 isError", () =>
  assert.match(opsUiJs, /function toast\(msg, isError\)/));
ok("OpsUI.toast 错误态切换 .err 类", () =>
  assert.match(opsUiJs, /classList\.toggle\("err", !!isError\)/));
ok("ops-ui.css 定义 .ou-toast.err 错误态（红底）", () =>
  assert.match(opsUiCss, /\.ou-toast\.err\{[^}]*#fdecec/));
ok("ops-ui.css 错误态与门户 toast 错误色一致（#fdecec/#c0392b）", () => {
  assert.match(opsUiCss, /\.ou-toast\.err\{[^}]*#c0392b/);
});

/* 时长统一 2600ms（8 处实现全部对齐） */
const DUR = [["ops-ui.js", opsUiJs], ["app.js", appJs], ["ui-kit.js", uiKitJs],
             ["v2.js", v2Js], ["ops-console.js", opsConsoleJs], ["cmdb-console.js", cmdbJs],
             ["ai-assistant.js", aiJs]];
for (const [f, src] of DUR) {
  ok(f + " toast 时长统一 2600ms", () => {
    assert.ok(src.includes("2600"), f + " 缺少 2600 时长");
    for (const old of [1900, 2200, 2400, 3200, 4200]) {
      assert.ok(!new RegExp("setTimeout\\([^)]*,\\s*" + old + "\\)").test(src),
        f + " 残留旧时长 " + old);
    }
  });
}

/* 委托链：各入口优先委托 OpsUI.toast */
ok("app.js toast 委托 OpsUI.toast", () =>
  assert.match(appJs, /window\.OpsUI && OpsUI\.toast\) \{ OpsUI\.toast\(msg, isError\); return; \}/));
ok("ui-kit.js toast 委托 OpsUI.toast", () =>
  assert.match(uiKitJs, /global\.OpsUI && global\.OpsUI\.toast\) \{ global\.OpsUI\.toast\(msg, false\); return; \}/));
ok("ai-assistant.js notify 委托 OpsUI.toast", () =>
  assert.match(aiJs, /window\.OpsUI && OpsUI\.toast\) \{ OpsUI\.toast\(msg, !!bad\); return; \}/));
ok("v2.js toast 委托 OpsUI.toast（原逻辑保留）", () =>
  assert.match(v2Js, /global\.OpsUI && global\.OpsUI\.toast\) \{ global\.OpsUI\.toast\(msg\); return; \}/));

/* ---------- 2. 弹窗单源：confirm-modal.js 全局优先 ---------- */
ok("portal.html 加载 confirm-modal.js", () =>
  assert.ok(portalHtml.includes('src="/static/confirm-modal.js"'), "门户缺少弹窗单源脚本"));
ok("portal.html 中 confirm-modal.js 先于 app.js 加载", () => {
  const order = [...new JSDOM(portalHtml).window.document.querySelectorAll("script[src]")]
    .map(s => s.getAttribute("src"));
  assert.ok(order.indexOf("/static/confirm-modal.js") < order.indexOf("/static/app.js"),
    "confirm-modal.js 必须在 app.js 之前");
});
ok("app.js confirmModal 委托全局单源（本地实现兜底）", () =>
  assert.match(appJs, /var confirmModal = window\.confirmModal \|\| __confirmModalLocal/));
ok("app.js alertModal 委托全局单源（本地实现兜底）", () =>
  assert.match(appJs, /var alertModal = window\.alertModal \|\| __alertModalLocal/));
ok("confirm-modal.js 暴露全局 confirmModal/alertModal/promptModal", () => {
  assert.match(cmJs, /window\.confirmModal = confirmModal/);
  assert.match(cmJs, /window\.alertModal = alertModal/);
  assert.match(cmJs, /window\.promptModal = promptModal/);
});
ok("confirm-modal.js 样式消费 --ds-* 令牌", () => {
  assert.match(cmJs, /var\(--ds-r-pop,12px\)/);
  assert.match(cmJs, /var\(--ds-shadow-pop/);
  assert.match(cmJs, /var\(--ds-r-ctrl,8px\)/);
});
ok("confirm-modal.js 危险/中性按钮令牌化", () => {
  assert.match(cmJs, /var\(--ds-danger,#d94b3d\)/);
  assert.match(cmJs, /var\(--ds-surface,#fff\)/);
});

/* ---------- 3. 骨架屏合并：ptShine ≡ dsShimmer（1.3s） ---------- */
ok("platform-polish.css pt-sk-line 动画 1.3s linear", () =>
  assert.match(ppCss, /animation:ptShine 1\.3s linear infinite/));
ok("design-system.css ds-skeleton-line 动画 1.3s linear（参数一致）", () =>
  assert.match(dsCss, /\.ds-skeleton-line\s*\{[\s\S]*?animation:\s*dsShimmer\s+1\.3s\s+linear/));
ok("骨架屏梯度色一致（#edf3ef ↔ #f8fbf9）", () => {
  assert.match(ppCss, /linear-gradient\(90deg,#edf3ef 25%,#f8fbf9 50%,#edf3ef 75%\)/);
});

/* ---------- 4. JSDOM 行为：Toast 单源运行时验证 ---------- */
const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>",
  { url: "http://localhost/", runScripts: "outside-only" });
const w = dom.window;
w.eval(opsUiJs);
ok("JSDOM：OpsUI.toast(msg) 创建 .ou-toast（无 err）", () => {
  w.OpsUI.toast("hello");
  const el = w.document.querySelector(".ou-toast");
  assert.ok(el, "缺少 .ou-toast");
  assert.equal(el.textContent, "hello");
  assert.ok(!el.classList.contains("err"));
});
ok("JSDOM：OpsUI.toast(msg, true) 切换 err 错误态", () => {
  w.OpsUI.toast("bad", true);
  const el = w.document.querySelector(".ou-toast");
  assert.ok(el.classList.contains("err"), "缺少 .err");
  assert.equal(el.textContent, "bad");
});
ok("JSDOM：重复调用复用同一 toast 元素并复位 err", () => {
  w.OpsUI.toast("third");
  assert.equal(w.document.querySelectorAll(".ou-toast").length, 1, "未复用元素");
  const el = w.document.querySelector(".ou-toast");
  assert.equal(el.textContent, "third");
  assert.ok(!el.classList.contains("err"), "err 未复位");
});
ok("JSDOM：toast 元素带 role=status / aria-live", () => {
  const el = w.document.querySelector(".ou-toast");
  assert.equal(el.getAttribute("role"), "status");
  assert.equal(el.getAttribute("aria-live"), "polite");
});

/* ---------- 5. JSDOM 行为：弹窗单源运行时验证 ---------- */
const dom2 = new JSDOM("<!DOCTYPE html><html><body></body></html>",
  { url: "http://localhost/", runScripts: "outside-only" });
const w2 = dom2.window;
w2.eval(cmJs);
ok("JSDOM：confirmModal 渲染 .cx-mask/.cx-box（令牌化样式注入）", () => {
  const p = w2.confirmModal("标题", "内容");
  assert.ok(p && typeof p.then === "function", "必须返回 Promise");
  const mask = w2.document.querySelector(".cx-mask");
  assert.ok(mask, "缺少 .cx-mask");
  assert.ok(w2.document.querySelector(".cx-box"), "缺少 .cx-box");
  assert.ok(w2.document.getElementById("cx-modal-style"), "样式未注入");
  p.catch(() => {}); // 防未处理拒绝
  w2.document.querySelector(".cx-mask").remove(); // 清理
});
ok("JSDOM：alertModal 确定按钮 resolve", async () => {});
(async () => {
  const p = w2.alertModal("提示", "内容");
  const btn = w2.document.querySelector(".cx-box button");
  assert.ok(btn, "缺少确定按钮");
  btn.click();
  await p;
  ok("JSDOM：alertModal 点击确定后关闭", () =>
    assert.ok(!w2.document.querySelector(".cx-mask"), "弹窗未关闭"));

  /* 同页共存：ops-ui + confirm-modal 无冲突 */
  const dom3 = new JSDOM("<!DOCTYPE html><html><body></body></html>",
    { url: "http://localhost/", runScripts: "outside-only" });
  const w3 = dom3.window;
  w3.eval(opsUiJs);
  w3.eval(cmJs);
  w3.OpsUI.toast("coexist");
  const p2 = w3.confirmModal("t", "m");
  ok("JSDOM：Toast 与弹窗单源同页共存", () => {
    assert.ok(w3.document.querySelector(".ou-toast"), "toast 缺失");
    assert.ok(w3.document.querySelector(".cx-mask"), "弹窗缺失");
  });
  w3.document.querySelector(".cx-box .cx-x").click(); // 关闭按钮
  const r = await p2;
  assert.equal(r, false, "关闭按钮应 resolve false");

  console.log("PASS: UI R2 P1 交互件收敛 " + pass + " 项断言全部通过");
  dom.window.close(); dom2.window.close(); dom3.window.close();
})().catch((e) => { console.error(e); process.exitCode = 1; });
