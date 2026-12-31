/* OpsKit 前端工具层收敛验收（R7-C 批）：
 * esc XSS 向量 / http mock（200 与非 2xx、silent）/ toast 单 DOM 合并计数 /
 * fmtTime 同年-跨年-相对时间 / $$ 数组化 / 10 页 ops-kit.js 引入顺序 /
 * ops-console.js sys-console 唯一注册点。 */
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const { JSDOM, VirtualConsole } = require("jsdom");

const ROOT = path.resolve(__dirname, "../../..");
const WEB = path.join(ROOT, "code/web");
const read = (name) => fs.readFileSync(path.join(WEB, name), "utf8");

const kitJs = read("ops-kit.js");
const opHtml = read("ops-console.html");
const itsmHtml = read("itsm-console.html");
const cmdbHtml = read("cmdb-console.html");
const opsJs = read("ops-console.js");

function bootKit() {
  const vc = new VirtualConsole();
  const errors = [];
  vc.on("jsdomError", (e) => errors.push(e));
  const dom = new JSDOM("<!DOCTYPE html><html><body><div id='host'><b>x</b><b>y</b></div></body></html>",
    { url: "http://opskit.test/ops-kit", runScripts: "outside-only", virtualConsole: vc });
  dom.window.eval(kitJs);
  return { dom: dom, w: dom.window, doc: dom.window.document, errors: errors };
}

const pad = (n) => (n < 10 ? "0" : "") + n;
const mdhm = (d) => pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " +
  pad(d.getHours()) + ":" + pad(d.getMinutes());

async function main() {
  let passed = 0;
  const ok = (cond, label) => { assert.ok(cond, label); passed++; };

  const { dom, w, doc, errors } = bootKit();
  ok(w.OpsKit && ["esc", "http", "toast", "fmtTime", "$", "$$", "debounce"]
    .every((k) => typeof w.OpsKit[k] === "function"),
  "OpsKit 暴露 esc/http/toast/fmtTime/$/$$/debounce 七个方法");

  /* ---------- esc：XSS 向量与空值 ---------- */
  const evil = '<img src=x onerror=alert(1)>';
  const escaped = w.OpsKit.esc(evil);
  ok(escaped === "&lt;img src=x onerror=alert(1)&gt;" &&
    escaped.indexOf("<") < 0 && escaped.indexOf(">") < 0,
  "esc 全量转义 XSS 向量 <img src=x onerror=alert(1)>");
  ok(w.OpsKit.esc(null) === "" && w.OpsKit.esc(undefined) === "",
  "esc(null)/esc(undefined) → 空串");

  /* ---------- http：200 正常返回 ---------- */
  w.fetch = async (url, init) => {
    assert.equal(init.credentials, "same-origin", "http 应携带同源会话 cookie");
    assert.equal(init.method, "POST", "带 body 未指定 method 时默认 POST");
    assert.equal(init.headers["Content-Type"], "application/json", "JSON 请求头");
    return { ok: true, status: 200, json: async () => ({ saved: true }) };
  };
  const j = await w.OpsKit.http("/api/demo", { body: { a: 1 } });
  ok(j && j.saved === true, "http 200 → 解析 JSON 返回");

  /* ---------- http：非 2xx 抛错 + 自动 toast ---------- */
  w.fetch = async () => ({
    ok: false, status: 500,
    json: async () => ({ error: "内部错误" })
  });
  let thrown = null;
  try { await w.OpsKit.http("/api/demo", { body: {} }); }
  catch (e) { thrown = e; }
  ok(thrown && thrown.status === 500 && thrown.message === "内部错误" &&
    thrown.body && thrown.body.error === "内部错误",
  "http 非 2xx → reject 抛 {status, body}（message 取 error 字段）");

  /* ---------- http：silent 不自动 toast ---------- */
  const fresh = bootKit();
  fresh.w.fetch = async () => ({ ok: false, status: 502, json: async () => ({}) });
  await fresh.w.OpsKit.http("/api/demo", { body: {}, silent: true }).catch(() => {});
  ok(!fresh.doc.getElementById("opskit-toast"),
  "http 非 2xx 且 opts.silent=true → 不自动 toast（无 opskit-toast DOM）");
  fresh.dom.window.close();

  /* ---------- toast：单 DOM + 同 msg 合并计数 + err 样式 ---------- */
  w.OpsKit.toast("保存成功");
  w.OpsKit.toast("保存成功");
  const t1 = doc.getElementById("opskit-toast");
  ok(!!t1 && t1.textContent === "保存成功 ×2" && t1.className === "",
  "toast 两次同 msg → 单 DOM 合并计数（msg ×2，ok 态）");
  w.OpsKit.toast("保存失败", true);
  ok(t1.className === "err" && t1.style.background === "rgb(157, 47, 36)",
  "toast(msg, true) → err 样式 class（红底）");
  w.OpsKit.toast("网络中断", "err");
  ok(t1.className === "err" && t1.textContent === "网络中断",
  "toast(msg, 'err') → err 态且新 msg 重置计数");

  /* ---------- fmtTime：同年 / 跨年 / 相对时间 ---------- */
  const now = Date.now();
  ok(w.OpsKit.fmtTime(Math.floor(now / 1000)) === mdhm(new Date(now)),
  "fmtTime 同年秒级时间戳 → 本地 MM-DD HH:MM");
  const lastYear = new Date(now - 400 * 86400 * 1000);
  const ly = w.OpsKit.fmtTime(Math.floor(lastYear.getTime() / 1000));
  ok(ly === lastYear.getFullYear() + "-" + mdhm(lastYear),
  "fmtTime 跨年时间戳 → YYYY-MM-DD HH:MM");
  ok(w.OpsKit.fmtTime("90s") === mdhm(new Date(now - 90 * 1000)) &&
    w.OpsKit.fmtTime("") === "-",
  "fmtTime 相对时间 90s 正确回退 / 空值返回 -");

  /* ---------- $ / $$ ---------- */
  ok(w.OpsKit.$("#host b", doc) === doc.querySelector("#host b"),
  "$ 等价 querySelector（支持 root）");
  const all = w.OpsKit.$$("#host b");
  ok(Array.isArray(all) && all.length === 2 && all[1].textContent === "y",
  "$$ 返回真 Array 且保持 DOM 顺序");

  /* ---------- 10 页引入完整性与顺序 ---------- */
  for (const [name, html, consumer] of [
    ["ops-console.html", opHtml, "/static/ops-console.js"],
    ["itsm-console.html", itsmHtml, "/static/itsm-console.js"],
    ["cmdb-console.html", cmdbHtml, "/static/cmdb-console.js"]
  ]) {
    const k = html.indexOf('src="/static/ops-kit.js"');
    const c = html.indexOf('src="' + consumer + '"');
    ok(k > 0 && c > 0 && k < c,
      name + " 引入 ops-kit.js 且位于自身脚本之前");
  }
  for (const name of ["glossary.html", "log-explorer.html", "log-ai.html",
    "metric-explorer.html", "ingest-studio.html", "api-docs.html", "alert-console.html"]) {
    const html = read(name);
    ok(html.indexOf('src="/static/ops-kit.js"') <
      html.indexOf('src="/static/v2.js"'),
      name + " 引入 ops-kit.js 且位于 v2.js 之前");
  }

  /* ---------- ops-console.js sys-console 唯一注册点 ---------- */
  ok((opsJs.match(/R\["sys-console"\]/g) || []).length === 1 &&
    opsJs.indexOf("sysConsoleLegacy") > 0,
  "ops-console.js 无双 sys-console 定义（grep 计数=1，legacy 改内部函数）");

  ok(errors.length === 0, "无脚本运行时错误" + (errors.length ? "：" + errors[0].message : ""));
  dom.window.close();
  console.log("PASS test_ops_kit_dom.cjs · " + passed + " assertions");
}

main().catch((e) => {
  console.error("FAIL test_ops_kit_dom.cjs");
  console.error(e && e.stack || e);
  process.exit(1);
});
