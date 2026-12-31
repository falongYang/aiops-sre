/* ITSM 前端控制台 DOM 验收：四 tab、抽屉、SLA 倒计时、类型联动、优先级预览、深链与只读旧工单。 */
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const { JSDOM, VirtualConsole } = require("jsdom");

const ROOT = path.resolve(__dirname, "../../..");
const WEB = path.join(ROOT, "code/web");
const read = (name) => fs.readFileSync(path.join(WEB, name), "utf8");

const now = Date.now();
const iso = (ms) => new Date(ms).toISOString().replace("T", " ").slice(0, 19);

function sla(base, total, state, due) {
  return {
    remaining_min: base,
    total_min: total,
    state: state,
    due: due || iso(now + base * 60000),
    met_at: state === "met" ? iso(now - 3600000) : ""
  };
}

const META = {
  types: [
    { key: "incident", name: "事件", fields: ["system", "impact_scope"] },
    { key: "request", name: "服务请求", fields: ["catalog_item"] },
    { key: "change", name: "变更", fields: ["change_window", "rollback_plan", "risk_level"] },
    { key: "problem", name: "问题", fields: ["affected_services"] }
  ],
  statuses: ["new", "assigned", "in_progress", "pending", "resolved", "closed"],
  priorities: [
    { key: "P1", response_min: 15, resolve_min: 240 },
    { key: "P2", response_min: 30, resolve_min: 480 }
  ],
  impacts: ["low", "medium", "high", "critical"],
  urgencies: ["low", "medium", "high", "critical"],
  queues: [
    { id: "q1", name: "一线服务台", members: ["alice", "bob"], services: ["核心交易"],
      assign_strategy: "round_robin", enabled: 1, open_count: 2 },
    { id: "q2", name: "二线专家", members: [], services: [], assign_strategy: "manual",
      enabled: 1, open_count: 0 }
  ],
  slas: [
    { id: "sla1", name: "标准 SLA", response_min: 30, resolve_min: 480,
      pause_on_pending: 1, enabled: 1,
      calendar: { tz: "Asia/Shanghai", days: [1, 2, 3, 4, 5],
        windows: [["09:00", "18:00"]], holidays: [] } }
  ],
  oncall: { primary: { current: "bob" }, backup: { current: "carol" } },
  ci: [{ id: "ci-1", name: "核心交易系统", model_key: "biz", model_name: "业务系统" }],
  auto_close_hours: 72,
  now: "2026-12-11 12:00:00"
};

function ticket(id, code, title, status, priority, type, extra) {
  return Object.assign({
    id: id, code: code, title: title, description: "用户反馈接口超时",
    status: status, priority: priority, type: type, queue_id: "q1",
    queue: { id: "q1", name: "一线服务台" }, assignee: "bob", reporter: "alice",
    system: "核心交易系统", impact: "high", urgency: "high", sla_id: "sla1",
    created: "2026-12-11 09:00:00", updated: "2026-12-11 10:00:00",
    next: [], sla: {
      response: sla(12, 30, "at_risk"),
      resolve: sla(480, 480, "pending")
    }
  }, extra || {});
}

const T1 = ticket("tk-1", "ITSM-0001", "核心交易接口超时", "new", "P1", "incident", {
  next: ["assigned", "in_progress"]
});
const T2 = ticket("tk-2", "ITSM-0002", "VPN 权限申请", "in_progress", "P2", "request", {
  assignee: "alice", next: ["pending", "resolved"],
  sla: { response: sla(0, 30, "met"), resolve: sla(18, 480, "at_risk") }
});
const T3 = ticket("tk-3", "ITSM-0003", "发布回滚窗口", "closed", "P3", "change", {
  assignee: "", next: [], csat_score: 5, csat_allowed: false,
  sla: { response: sla(0, 240, "met"), resolve: sla(0, 4320, "met") }
});

const DETAIL = Object.assign({}, T1, {
  events: [
    { id: "e1", at: "2026-12-11 09:00:00", actor: "alice", kind: "created", body: "工单创建", visibility: "public", meta: {} },
    { id: "e2", at: "2026-12-11 09:20:00", actor: "bob", kind: "comment", body: "已介入排查", visibility: "internal", meta: {} }
  ],
  links: [{ id: "l1", ticket_id: "tk-1", ref_type: "alert", ref_id: "al-9", label: "支付超时告警", link_type: "source" }],
  ci: { ci: { id: "ci-1", name: "核心交易系统", model_name: "业务系统", status: "运行" }, rels: [{ id: "r1" }] },
  knowledge: { status: "ok", items: [{ title: "接口超时排查手册", score: 0.92, id: "kb-1" }] }
});

const LIST = {
  total: 3, page: 1, size: 20, rows: [T1, T2, T3],
  summary: { total: 3, open: 2, overdue: 2, by_status: { new: 1, in_progress: 1, closed: 1 } }
};

const STATS = {
  total: 12, open: 5, overdue: 2, closed: 7,
  by_status: { new: 3, in_progress: 2, closed: 7 },
  by_type: { incident: 6, request: 4, change: 2 },
  by_priority: { P1: 2, P2: 4, P3: 6 },
  by_queue: { q1: 8, "": 4 },
  trend: [
    { date: "2026-12-05", created: 3, closed: 2 },
    { date: "2026-12-06", created: 4, closed: 3 },
    { date: "2026-12-07", created: 2, closed: 5 }
  ],
  agents: [{ assignee: "bob", total: 6, open: 2, closed: 4 },
    { assignee: "alice", total: 4, open: 2, closed: 2 }],
  avg_response_min: 42.5, avg_resolve_min: 300,
  sla_achievement: 88.9, csat_avg: 4.6, csat_count: 5
};

const MY = {
  todo: [T1, T2], handling: [T1, T2], reported: [T3], pending_csat: [],
  counts: { todo: 2, handling: 2, reported: 1, pending_csat: 0 }
};

const QUEUES = META.queues;
const SLAS = [Object.assign({}, META.slas[0], {
  calendar: { tz: "Asia/Shanghai", days: [1, 2, 3, 4, 5], windows: [["09:00", "18:00"]], holidays: [] }
})];

async function main() {
  const virtualConsole = new VirtualConsole();
  const errors = [];
  virtualConsole.on("jsdomError", (e) => errors.push(e));
  virtualConsole.on("error", (e) => errors.push(e));

  const dom = new JSDOM(read("itsm-console.html"), {
    url: "http://itsm.test/itsm-console?tab=board&solo=ITSM",
    runScripts: "outside-only",
    pretendToBeVisual: true,
    virtualConsole
  });
  const w = dom.window;
  const doc = w.document;
  const calls = [];

  const json = (data, status) => ({
    ok: (status || 200) === 200,
    status: status || 200,
    json: async () => JSON.parse(JSON.stringify(data))
  });

  w.fetch = async function (url, opts) {
    const u = new URL(url, "http://itsm.test");
    const method = (opts && opts.method) || "GET";
    let body = {};
    try { body = opts && opts.body ? JSON.parse(opts.body) : {}; } catch (e) { body = {}; }
    calls.push({ path: u.pathname, search: u.search, method: method, body: body });
    if (u.pathname === "/api/me") return json({ username: "alice", perms: ["ext:admin"] });
    if (u.pathname === "/api/ext/itsm/meta") return json(META);
    if (u.pathname === "/api/ext/itsm/tickets") return json(LIST);
    if (u.pathname === "/api/ext/itsm/ticket") {
      const id = u.searchParams.get("id");
      return json(id === "tk-2" ? Object.assign({}, DETAIL, T2) : DETAIL);
    }
    if (u.pathname === "/api/ext/itsm/stats") return json(STATS);
    if (u.pathname === "/api/ext/itsm/my") return json(MY);
    if (u.pathname === "/api/ext/itsm/queue") return json({ queues: QUEUES });
    if (u.pathname === "/api/ext/itsm/sla") return json({ slas: SLAS });
    if (u.pathname === "/api/ext/itsm/ticket/transition") return json({ ok: true, ticket: DETAIL });
    if (u.pathname === "/api/ext/itsm/ticket/assign") return json({ ok: true, ticket: DETAIL });
    if (u.pathname === "/api/ext/itsm/ticket/event") return json({ ok: true });
    if (u.pathname === "/api/ext/itsm/ticket") return json({ id: "tk-9", code: "ITSM-0009" });
    return json({ ok: true });
  };

  /* R7-C：itsm-console.js 的 esc/http/toast 收敛到 OpsKit，加载序列须先 eval ops-kit.js */
  ["ds-tokens.js", "ops-kit.js", "form-engine.js", "icons.js", "confirm-modal.js", "itsm-console.js"]
    .forEach((name) => w.eval(read(name)));

  const waitFor = async (fn, label, timeout) => {
    const end = Date.now() + (timeout || 4000);
    while (Date.now() < end) {
      if (fn()) return true;
      await new Promise((r) => setTimeout(r, 30));
    }
    throw new Error("等待超时：" + label);
  };

  let passed = 0;
  const ok = (cond, label) => { assert.ok(cond, label); passed++; };

  const html = read("itsm-console.html");
  const scripts = ["ds-tokens.js", "ops-kit.js", "form-engine.js", "icons.js", "confirm-modal.js", "itsm-console.js"]
    .map((s) => html.indexOf("/static/" + s));
  ok(scripts.every((n) => n > 0) && scripts.join(",") === scripts.slice().sort((a, b) => a - b).join(","),
    "脚本按 ds-tokens → ops-kit → form-engine → icons → confirm-modal → itsm-console 顺序加载");

  const tabs = [...doc.querySelectorAll("#itsmTabs [data-tab]")];
  ok(tabs.length === 4 && tabs.map((b) => b.dataset.tab).join(",") === "tickets,board,queues,stats",
    "四个 tab 完整：tickets/board/queues/stats");

  await waitFor(() => doc.querySelector(".itsm-board .itsm-col"), "看板渲染");
  ok(doc.querySelectorAll(".itsm-board .itsm-col").length === 6 &&
    doc.querySelectorAll(".itsm-card[data-id]").length === 3,
    "深链 ?tab=board 渲染 6 列状态看板与 3 张卡片");

  const boardBtn = doc.querySelector('.itsm-card[data-id="tk-1"] [data-act="btrans"][data-to="in_progress"]');
  ok(!!boardBtn, "看板卡片提供受控状态流转按钮");
  boardBtn.click();
  await waitFor(() => calls.some((c) => c.path.endsWith("/ticket/transition") &&
    c.body.id === "tk-1" && c.body.to === "in_progress"), "看板流转请求");

  const sv1 = w.ITSM.slaValue({ base: 20, total: 30, state: "at_risk", at: now }, now);
  const sv2 = w.ITSM.slaValue({ base: -5, total: 30, state: "breached", at: now }, now);
  const sv3 = w.ITSM.slaValue({ base: 60, total: 480, state: "paused", at: now }, now);
  ok(sv1.state === "at_risk" && /^剩余/.test(sv1.text) && sv2.state === "breached" &&
    /超时/.test(sv2.text) && sv3.state === "paused" && /暂停/.test(sv3.text) &&
    calls.some((c) => c.path.endsWith("/ticket/transition") && c.body.to === "in_progress"),
    "SLA 三态文案 + 看板流转请求已落库");

  await w.ITSM.switchTab("tickets");
  await waitFor(() => doc.querySelectorAll("#ticketResult tbody tr").length === 3, "工单表格");
  const listCall = calls.filter((c) => c.path.endsWith("/itsm/tickets")).pop();
  ok(doc.querySelectorAll("#fStatus, #fType, #fPriority, #fQueue, #fAssignee, #fKeyword, #fOverdue")
    .length === 7 && doc.querySelectorAll("#ticketResult .itsm-sla").length >= 3 &&
    listCall && listCall.search.indexOf("page=1") >= 0 && listCall.search.indexOf("size=20") >= 0,
    "工单筛选栏 7 个控件 + 表格 SLA 徽标 + 分页请求参数");

  await w.ITSM.openDrawer("tk-1");
  await waitFor(() => doc.querySelectorAll("#drawerBody .itsm-sla-line").length === 2, "抽屉 SLA");
  const transBtn = doc.querySelector('#drawerBody [data-act="trans"][data-to="in_progress"]');
  const line = doc.querySelector('#drawerBody [data-sla-line][data-sla-state="at_risk"]');
  ok(doc.getElementById("drawer").classList.contains("on") &&
    doc.querySelectorAll("#drawerBody .itsm-sla-line").length === 2 &&
    doc.querySelectorAll("#drawerBody [data-act='trans']").length === 1 &&
    doc.querySelectorAll("#drawerBody .itsm-ev").length === 2 &&
    doc.getElementById("drawerTitle").textContent.indexOf("核心交易接口超时") >= 0 &&
    doc.getElementById("drawerBody").textContent.indexOf("核心交易系统") >= 0 &&
    transBtn && transBtn.className.indexOf("danger") < 0 &&
    line && line.getAttribute("data-sla-label") === "响应 SLA",
    "详情抽屉含 SLA 双计时/标签、非危险流转、时间线与 CI 关联");

  await w.ITSM.openCreate();
  await waitFor(() => doc.getElementById("prioPreview"), "新建工单表单");
  ok(doc.getElementById("modalMask").classList.contains("on") &&
    doc.getElementById("fe_type").value === "incident" &&
    doc.querySelector('.fe-fld[data-key="system"]').style.display !== "none" &&
    doc.querySelector('.fe-fld[data-key="catalog_item"]').style.display === "none",
    "新建工单默认事件类型，类型专属字段按 when 显隐");

  const typeSel = doc.getElementById("fe_type");
  typeSel.value = "change";
  typeSel.dispatchEvent(new w.Event("change", { bubbles: true }));
  doc.getElementById("fe_impact").value = "critical";
  doc.getElementById("fe_urgency").value = "critical";
  doc.getElementById("fe_urgency").dispatchEvent(new w.Event("change", { bubbles: true }));
  ok(doc.querySelector('.fe-fld[data-key="change_window"]').style.display !== "none" &&
    doc.querySelector('.fe-fld[data-key="system"]').style.display === "none" &&
    /变更/.test(typeSel.options[typeSel.selectedIndex].textContent) &&
    /P1/.test(doc.getElementById("prioPreview").textContent),
    "类型联动隐藏事件字段，影响×紧急程度前端预览 P1");
  w.ITSM.closeModal();

  w.postMessage({ type: "ops:theme", theme: "dark", brand: null }, "*");
  await waitFor(() => doc.documentElement.dataset.theme === "dark", "主题桥");
  ok(doc.documentElement.dataset.theme === "dark", "DS.bindThemeBridge 接收 dark 主题消息");

  await w.ITSM.switchTab("stats");
  await waitFor(() => doc.querySelectorAll("#statsBody .v2-kpi").length === 7, "统计 KPI");
  ok(doc.querySelector("#statsBody svg.itsm-trend") &&
    /近 7 天趋势/.test(doc.getElementById("statsBody").textContent) &&
    /我的 ITSM 待办/.test(doc.getElementById("statsBody").textContent),
    "统计 tab 渲染 7 个 KPI、纯 SVG 趋势与我的待办");

  await w.ITSM.switchTab("queues");
  await waitFor(() => doc.querySelectorAll("#itsmView [data-act='queueEdit']").length === 2, "队列表格");
  doc.querySelector("#itsmView [data-act='queueEdit']").click();
  await waitFor(() => doc.getElementById("modalMask").classList.contains("on"), "队列编辑弹窗");
  ok(/SLA 策略/.test(doc.getElementById("itsmView").textContent) &&
    doc.querySelectorAll("#itsmView [data-act='slaEdit']").length === 1 &&
    doc.getElementById("fe_name").value === "一线服务台",
    "队列与 SLA 两类配置同屏，队列编辑复用 FormEngine 并回填");

  const ops = read("ops-console.js");
  const opHtml = read("ops-console.html");
  ok(["itsm-tickets", "itsm-board", "itsm-queues", "itsm-stats"].every((k) => ops.indexOf(k) >= 0) &&
    ops.indexOf("告警工单（旧）") >= 0 && ops.indexOf("只读归档视图") >= 0 &&
    opHtml.indexOf(".oc-frame") >= 0 && ops.indexOf("oc-frame") >= 0,
    "ops-console 注册 ITSM 组 iframe 深链，旧工单改名并只读");

  const probe = doc.createElement("div");
  const evil = '"><img src=x onerror=alert(1)>';
  probe.innerHTML = "<span>" + w.ITSM.esc(evil) + "</span>";
  ok(!probe.querySelector("img") && w.ITSM.esc(evil).indexOf("<") < 0 &&
    w.ITSM.esc(evil).indexOf("&quot;") >= 0,
    "esc 转义标题中的 HTML 注入");

  const brandRe = /#009B4D|#2EB872|rgba\(0,\s*155,\s*77|rgba\(46,\s*184,\s*114/i;
  const brandFiles = ["itsm-console.html", "itsm-console.js", "itsm-console.css"].map(read)
    .concat([opHtml, ops]);
  ok(brandFiles.every((text) => !brandRe.test(text)) && errors.length === 0,
    "无硬编码品牌绿且无脚本运行时错误" + (errors.length ? "：" + errors[0].message : ""));

  w.close();
  console.log("PASS test_itsm_console_dom.cjs · " + passed + " assertions");
}

main().catch((e) => {
  console.error("FAIL test_itsm_console_dom.cjs");
  console.error(e && e.stack || e);
  process.exit(1);
});
