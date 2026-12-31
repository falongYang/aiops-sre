"use strict";

/* telecom-console 四分区 DOM 验收：四 Tab 切换、重保模式（等级三色徽标 /
 * 状态三态 / 详情日志时间线与战报 by_sev·vs_baseline_pct / 新建 / 关闭）、
 * 告警治理（四 KPI / 7 列趋势柱 / 风暴 ack / RCA 置信度与证据链 / 静默规则）、
 * 数据接入（通道卡令牌脱敏 / 测试推送 / 轮换 / 停用开关）、安全合规
 * （脱敏演示 138****5678 / 登录策略表单 / 登录尝试记录 / 等保 12 项清单
 * 与备注留痕 / score 10/12）；API 契约路径 ≥8 与零第三方依赖。全接口本地 fixture 回放。 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM, VirtualConsole } = require("jsdom");

const root = path.resolve(__dirname, "../..");
const html = fs.readFileSync(path.join(root, "web/telecom-console.html"), "utf8");
const inlineScript = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const tokens = fs.readFileSync(path.join(root, "web/ds-tokens.js"), "utf8");
const icons = fs.readFileSync(path.join(root, "web/icons.js"), "utf8");
const formEngine = fs.readFileSync(path.join(root, "web/form-engine.js"), "utf8");
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms || 10));

/* ---------------------------------------------------------------- fixtures */
const SPRING_REPORT = {
  closed_at: 1771353600,
  owner: "王五",
  level: "二级",
  alerts_total: 128,
  by_sev: { SEV1: 2, SEV2: 5, SEV3: 38, SEV4: 83 },
  boosted: 14,
  logs: 2,
  baseline_daily_avg: 6.4,
  vs_baseline_pct: -18,
  timeline: [
    { ts: 1770662700, actor: "王五", action: "start", detail: "重保启动，boss 扩容完成" },
    { ts: 1771353600, actor: "system", action: "closed", detail: "窗口结束自动关闭" }
  ]
};

const PLANS = { plans: [
  { id: 1, name: "国庆重保", level: "special", start_ts: "2026-09-30T00:00:00",
    end_ts: "2026-10-08T23:59:59", systems: ["boss", "crm"], status: "active",
    owner: "张三", in_window: true },
  { id: 2, name: "两会重保", level: "level1", start_ts: "2027-02-25T00:00:00",
    end_ts: "2027-03-05T00:00:00", systems: ["boss"], status: "draft",
    owner: "李四", in_window: false },
  { id: 3, name: "春节重保", level: "level2", start_ts: "2026-02-10T00:00:00",
    end_ts: "2026-02-18T00:00:00", systems: ["crm"], status: "closed",
    owner: "王五", in_window: false, report: SPRING_REPORT }
] };

const PLAN_DETAIL = {
  plan: PLANS.plans[2],
  logs: [
    { id: 1, ts: "2026-02-10T00:05:00", actor: "王五", action: "start", detail: "重保启动，boss 扩容完成" },
    { id: 2, ts: "2026-02-18T00:00:00", actor: "system", action: "close", detail: "窗口结束自动关闭" }
  ]
};

const GOV = {
  days: 7,
  series: Array.from({ length: 7 }, (_, i) => ({
    ts: `2026-12-${24 + i}T12:00:00`,
    received: 100 + i * 10, silenced: 20, compressed: 30, stored: 50 + i * 10
  })),
  totals: { received: 910, silenced: 140, compressed: 210, stored: 595 },
  storms: 2,
  rcas: 1
};

const STORMS = { storms: [
  { id: 1, tenant: "t1", window_start: "2026-12-28T10:00:00", window_end: "2026-12-28T10:05:00",
    peak_rate: 260, avg_rate: 180, systems: "boss,crm", status: "open" },
  { id: 2, tenant: "t1", window_start: "2026-12-25T08:00:00", window_end: "2026-12-25T08:05:00",
    peak_rate: 150, avg_rate: 90, systems: "boss", status: "recovered" }
] };

const RCAS = { rcas: [
  { id: 1, ts: "2026-12-28T10:03:00", system: "boss", root_alert_id: "a-1001",
    confidence: 0.85, status: "open",
    evidence: [
      { type: "同源聚集", detail: "boss 5 分钟内 5 条不同规则 +0.4" },
      { type: "级别权重", detail: "SEV1 +0.2" }
    ] }
] };

const SILENCES = { silences: [
  { id: 1, sys: "boss", level: "SEV2", start_ts: "2026-12-29T00:00:00",
    end_ts: "2026-12-30T00:00:00", reason: "变更窗口", enabled: true,
    source: "manual", created_by: "张三" }
] };

const CHANNELS = { channels: [
  { id: 1, key: "nm-north", name: "网管北向", protocol: "webhook",
    token: "tok-secret-9f2a", rate_per_sec: 50, enabled: true,
    desc: "网管告警北向接入", created: "2026-12-01T08:00:00" }
] };

const INGEST_STATS = {
  series: [{ ts: "2026-12-30T00:00:00", received: 320, stored: 300, dropped: 20 }],
  drops_by_reason: { rate_limit: 12, bad_token: 3 },
  channels: [{ key: "nm-north", received: 320, dropped: 20 }]
};

const MASK = { enabled: true };
const POLICY = { min_length: 8, require_complex: true, lockout_threshold: 5, lockout_minutes: 15 };

const ATTEMPTS = {
  attempts: [
    { ts: "2026-12-30T09:00:00", username: "admin", ip: "10.0.0.1", ok: true },
    { ts: "2026-12-30T09:05:00", username: "admin", ip: "10.1.2.3", ok: false },
    { ts: "2026-12-30T09:06:00", username: "ops", ip: "10.1.2.4", ok: false }
  ],
  failed_by_user: { admin: 1, ops: 1 }
};

const CHECKLIST = { items: [
  { id: "sec-01", domain: "身份鉴别", title: "登录口令长度与复杂度", status: "pass",
    current: "min_length=8 且 require_complex=true", hint: "应对登录的用户进行身份标识和鉴别" },
  { id: "sec-02", domain: "身份鉴别", title: "登录失败锁定", status: "pass",
    current: "连续 5 次失败锁定 15 分钟", hint: "应具有登录失败处理功能" },
  { id: "sec-03", domain: "身份鉴别", title: "唯一身份标识", status: "pass",
    current: "用户名全局唯一", hint: "身份标识应具有唯一性" },
  { id: "sec-04", domain: "访问控制", title: "最小权限授权", status: "pass",
    current: "iam 角色按岗位划分", hint: "应对访问控制进行细粒度授权" },
  { id: "sec-05", domain: "访问控制", title: "默认拒绝", status: "pass",
    current: "未授权接口返回 403", hint: "默认访问应为拒绝" },
  { id: "sec-06", domain: "访问控制", title: "越权访问控制", status: "pass",
    current: "租户数据隔离校验", hint: "应校验跨租户越权访问" },
  { id: "sec-07", domain: "安全审计", title: "用户行为审计", status: "pass",
    current: "写操作全量落审计日志", hint: "应覆盖到每个用户" },
  { id: "sec-08", domain: "安全审计", title: "审计记录保护", status: "fail",
    current: "审计日志未做防篡改保护", hint: "应防止审计记录受到非授权删除、修改或覆盖" },
  { id: "sec-09", domain: "入侵防范", title: "入侵防范措施", status: "pass",
    current: "登录锁定 + 输入过滤", hint: "应遵循最小安装原则并采取攻击防护" },
  { id: "sec-10", domain: "入侵防范", title: "漏洞扫描与整改", status: "warn",
    current: "每季度扫描，高危漏洞 7 日内修复待落实", hint: "应能发现并修复漏洞" },
  { id: "sec-11", domain: "数据完整", title: "传输完整性", status: "pass",
    current: "HTTPS + 反向代理", hint: "应采用校验技术保证通信过程中数据的完整性" },
  { id: "sec-12", domain: "数据完整", title: "备份恢复", status: "pass",
    current: "SQLite 文件级每日备份", hint: "应提供重要数据的备份功能" }
], passed: 10, total: 12, score: 83 };

function clone(value) { return JSON.parse(JSON.stringify(value)); }
function maskText(text) {
  return String(text).replace(/(1[3-9]\d)\d{4}(\d{4})/g, "$1****$2");
}

/* ---------------------------------------------------------------- window 工厂 */
function makeWindow(search) {
  const errors = [];
  const calls = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (error) => errors.push(error.message));
  const dom = new JSDOM(html, {
    url: "http://fixture.invalid/telecom-console" + (search || ""),
    runScripts: "outside-only",
    virtualConsole
  });
  const w = dom.window;

  w.fetch = async (url, options) => {
    const parsed = new URL(String(url), w.location.href);
    const path = parsed.pathname;
    const method = (options && options.method) || "GET";
    const body = options && options.body ? JSON.parse(options.body) : null;
    calls.push({ path, method, body: options && options.body });
    const key = method + " " + path;
    let data;
    switch (key) {
      case "GET /api/ext/assurance/plans":
        data = PLANS; break;
      case "GET /api/ext/assurance/plan":
        data = PLAN_DETAIL; break;
      case "POST /api/ext/assurance/plan":
        PLANS.plans.push({ id: 99, name: body.name, level: body.level,
          start_ts: body.start_ts, end_ts: body.end_ts, systems: body.systems,
          status: "draft", owner: body.owner, in_window: false });
        data = { ok: true, id: 99 }; break;
      case "POST /api/ext/assurance/plan/close": {
        const plan = PLANS.plans.find((p) => String(p.id) === String(body.id));
        if (plan) plan.status = "closed";
        if (plan && !plan.report) {
          plan.report = { total: 96, by_sev: { SEV1: 1, SEV2: 3, SEV3: 20, SEV4: 72 },
            mtta_min: 5, mttr_min: 38, vs_baseline_pct: 12, timeline: [] };
        }
        data = { plan: plan, report: plan && plan.report }; break;
      }
      case "GET /api/ext/alertgov/stats":
        data = GOV; break;
      case "GET /api/ext/alertgov/storms":
        data = STORMS; break;
      case "GET /api/ext/alertgov/rcas":
        data = RCAS; break;
      case "GET /api/ext/alertgov/silences":
        data = SILENCES; break;
      case "POST /api/ext/alertgov/storm/ack": {
        const storm = STORMS.storms.find((s) => String(s.id) === String(body.id));
        if (storm) storm.status = "recovered";
        data = { storm: storm }; break;
      }
      case "POST /api/ext/alertgov/rca/confirm":
      case "POST /api/ext/alertgov/rca/dismiss": {
        const rca = RCAS.rcas[0];
        if (rca) rca.status = key.endsWith("confirm") ? "confirmed" : "dismissed";
        data = { rca: rca }; break;
      }
      case "POST /api/ext/alertgov/silence":
        SILENCES.silences.push({ id: 2, sys: body.sys, level: body.level,
          start_ts: body.start_ts, end_ts: body.end_ts, reason: body.reason,
          enabled: true, source: "manual", created_by: "fixture" });
        data = { ok: true }; break;
      case "POST /api/ext/alertgov/silence/disable": {
        const silence = SILENCES.silences.find((s) => String(s.id) === String(body.id));
        if (silence) silence.enabled = false;
        data = { ok: true }; break;
      }
      case "GET /api/ext/ingest/channels":
        data = CHANNELS; break;
      case "GET /api/ext/ingest/stats":
        data = INGEST_STATS; break;
      case "POST /api/ext/ingest/channel":
        data = { channel: { id: 2, key: body.key, name: body.name,
          protocol: body.protocol, token: "••••7777", rate_per_sec: body.rate_per_sec,
          enabled: true, desc: body.desc }, token: "tok-new-7777abcdef" }; break;
      case "POST /api/ext/ingest/channel/rotate":
        data = { token: "tok-rot-987654" }; break;
      case "POST /api/ext/ingest/channel/disable":
      case "POST /api/ext/ingest/channel/enable": {
        const channel = CHANNELS.channels[0];
        if (channel) channel.enabled = key.endsWith("enable");
        data = { ok: true }; break;
      }
      case "POST /api/ext/ingest/channel/test":
        data = { accepted: 3, dropped: 1 }; break;
      case "GET /api/ext/security/mask-config":
        data = MASK; break;
      case "POST /api/ext/security/mask-config":
        MASK.enabled = body.enabled;
        data = { enabled: body.enabled }; break;
      case "GET /api/ext/security/mask-text":
        data = { masked: maskText(parsed.searchParams.get("text") || "") }; break;
      case "GET /api/ext/security/login-policy":
        data = POLICY; break;
      case "POST /api/ext/security/login-policy":
        Object.assign(POLICY, body);
        data = POLICY; break;
      case "GET /api/ext/security/login-attempts":
        data = ATTEMPTS; break;
      case "GET /api/ext/security/checklist":
        data = CHECKLIST; break;
      case "POST /api/ext/security/checklist/note":
        data = { ok: true }; break;
      default:
        throw new Error("unrecorded request: " + key);
    }
    return { ok: true, status: 200, json: async () => clone(data) };
  };

  w.eval(tokens);
  w.eval(icons);
  w.eval(formEngine);
  w.eval(inlineScript);
  return { dom, w, d: w.document, errors, calls };
}

async function waitFor(check, label) {
  for (let i = 0; i < 120; i++) {
    if (check()) return;
    await pause(10);
  }
  throw new Error("timeout: " + label);
}

function tab(d, sec) { return d.querySelector('#tcTabs [data-sec="' + sec + '"]'); }
function json(call) { return call && JSON.parse(call.body); }

/* ---------------------------------------------------------------- 断言主线 */
async function main() {
  const first = makeWindow();
  const { dom, w, d, errors, calls } = first;
  let second = null;
  try {
    await waitFor(() => d.querySelectorAll("[data-plan-card]").length === 3, "plans initial render");

    /* 1. 四分区标签 / 容器与默认可见性 */
    assert.ok(
      d.querySelectorAll("#tcTabs [data-sec]").length === 4 &&
      d.querySelectorAll("#tcView .tc-sec").length === 4 &&
      d.getElementById("sec-assurance").hidden === false &&
      d.getElementById("sec-gov").hidden === true &&
      d.getElementById("sec-ingest").hidden === true &&
      d.getElementById("sec-security").hidden === true &&
      errors.length === 0,
      "应渲染四个分区，默认仅重保模式可见且无脚本错误"
    );

    /* 2. 计划卡三张 + 等级徽标三色（特级红 / 一级橙 / 二级蓝） */
    assert.ok(
      d.querySelectorAll("[data-plan-card]").length === 3 &&
      d.querySelectorAll("#sec-assurance .tc-lv.lv-special").length === 1 &&
      d.querySelectorAll("#sec-assurance .tc-lv.lv-1").length === 1 &&
      d.querySelectorAll("#sec-assurance .tc-lv.lv-2").length === 1,
      "等级徽标应渲染特级红 / 一级橙 / 二级蓝三色各一枚"
    );

    /* 3. 状态徽标三态 + 窗口内标记 */
    assert.ok(
      d.querySelectorAll("#sec-assurance .tc-st.st-active").length === 1 &&
      d.querySelectorAll("#sec-assurance .tc-st.st-draft").length === 1 &&
      d.querySelectorAll("#sec-assurance .tc-st.st-closed").length === 1 &&
      d.querySelector('[data-plan-card="1"]').textContent.includes("窗口内") &&
      d.querySelectorAll('[data-act="plan-close"]').length === 2,
      "状态徽标应含 active / draft / closed 三态，未关闭计划带关闭按钮"
    );

    /* 4. 详情弹窗：重保日志时间线 + 战报（by_sev 柱状 / vs_baseline_pct / 总数） */
    d.querySelector('[data-act="plan-detail"][data-id="3"]').click();
    await waitFor(() => !d.getElementById("tcModalMask").hidden, "plan detail modal");
    const modalBody = d.getElementById("tcModalBody");
    assert.ok(
      modalBody.querySelectorAll(".tc-timeline li").length === 4 &&
      modalBody.querySelectorAll(".tc-hbar-row").length === 4 &&
      modalBody.textContent.includes("-18%") &&
      modalBody.textContent.includes("128") &&
      modalBody.textContent.includes("升档告警") &&
      modalBody.textContent.includes("基线日均"),
      "详情弹窗应含重保日志 + 战报时间线共 4 条、by_sev 四档柱状、vs 基线 -18%、总数 128 与升档 / 基线日均 KPI"
    );
    d.getElementById("tcModalX").click();

    /* 5. 新建重保（R7 D 批 FormEngine 弹窗）：POST /api/ext/assurance/plan，中文等级 / epoch 时间戳 / 系统多选 */
    d.querySelector('[data-act="plan-create"]').click();
    await waitFor(() => !d.getElementById("tcModalMask").hidden, "plan create modal open");
    d.getElementById("fe_name").value = "中秋重保";
    d.getElementById("fe_level").value = "一级";
    d.getElementById("fe_start_ts").value = "2026-09-24T00:00";
    d.getElementById("fe_end_ts").value = "2026-09-28T00:00";
    d.getElementById("fe_owner").value = "赵六";
    d.getElementById("fe_systems").value = "boss, crm";
    d.querySelector('[data-act="plan-save"]').click();
    await waitFor(() => d.querySelectorAll("[data-plan-card]").length === 4, "plan created render");
    const createCall = calls.find((c) => c.path === "/api/ext/assurance/plan" && c.method === "POST");
    assert.ok(
      createCall &&
      json(createCall).name === "中秋重保" &&
      json(createCall).level === "一级" &&
      json(createCall).start_ts === Math.round(new Date("2026-09-24T00:00:00").getTime() / 1000) &&
      json(createCall).end_ts === Math.round(new Date("2026-09-28T00:00:00").getTime() / 1000) &&
      json(createCall).systems.length === 2,
      "新建重保应 POST /api/ext/assurance/plan 且中文等级、epoch 时间戳与系统解析正确"
    );

    /* 6. 关闭重保：POST plan/close 携带 id，状态转 closed */
    d.querySelector('[data-act="plan-close"][data-id="1"]').click();
    await waitFor(() => d.querySelectorAll('[data-plan-card] .tc-st.st-closed').length === 2, "plan closed render");
    const closeCall = calls.find((c) => c.path === "/api/ext/assurance/plan/close");
    assert.ok(
      closeCall && json(closeCall).id === 1 &&
      d.querySelectorAll('[data-plan-card] .tc-st.st-closed').length === 2,
      "关闭重保应 POST /api/ext/assurance/plan/close 携带 id 且状态流转 closed"
    );
    d.getElementById("tcModalX").click();

    /* 7. 告警治理：四 KPI + 7 列趋势柱 + 风暴 open/recovered 双状态 */
    tab(d, "gov").click();
    await waitFor(() => d.querySelectorAll("#sec-gov .tc-bar-col").length === 7, "gov bars render");
    const govPanel = d.getElementById("sec-gov");
    assert.ok(
      govPanel.querySelectorAll(".tc-kpi").length === 4 &&
      govPanel.querySelector(".tc-kpi .v").textContent === "910" &&
      govPanel.querySelectorAll(".tc-bar-col").length === 7 &&
      govPanel.querySelectorAll('[data-act="storm-ack"]').length === 1 &&
      govPanel.querySelectorAll(".tc-st.st-recovered").length === 1 &&
      govPanel.querySelectorAll(".tc-st.st-open").length >= 1,
      "治理区应含接收/静默/压缩/入库四 KPI、7 列趋势柱与风暴 open / recovered 状态"
    );

    /* 8. 风暴确认：POST storm/ack 携带 id */
    d.querySelector('[data-act="storm-ack"]').click();
    await waitFor(() => calls.some((c) => c.path === "/api/ext/alertgov/storm/ack"), "storm ack call");
    const ackCall = calls.find((c) => c.path === "/api/ext/alertgov/storm/ack");
    assert.ok(ackCall && json(ackCall).id === 1, "确认风暴应 POST /api/ext/alertgov/storm/ack 携带 id");

    /* 9. RCA：置信度 85% + 证据链 2 条 + 确认（POST rca/confirm） */
    const rcaCard = d.querySelector("[data-rca-card]");
    assert.ok(
      rcaCard &&
      rcaCard.querySelector(".tc-conf").textContent.includes("85%") &&
      rcaCard.querySelectorAll(".tc-chip").length === 2 &&
      !!rcaCard.querySelector('[data-act="rca-confirm"]'),
      "RCA 卡应渲染置信度 85%、2 条证据链与确认按钮"
    );
    rcaCard.querySelector('[data-act="rca-confirm"]').click();
    await waitFor(() => calls.some((c) => c.path === "/api/ext/alertgov/rca/confirm"), "rca confirm call");
    const rcaCall = calls.find((c) => c.path === "/api/ext/alertgov/rca/confirm");
    assert.ok(rcaCall && json(rcaCall).id === 1, "确认根因应 POST /api/ext/alertgov/rca/confirm 携带 id");

    /* 10. 静默规则（R7 D 批 FormEngine 弹窗）：新建（POST silence，系统/级别/epoch 时间窗）+ 停用按钮 */
    d.querySelector('[data-act="silence-create"]').click();
    await waitFor(() => !d.getElementById("tcModalMask").hidden, "silence create modal open");
    d.getElementById("fe_sys").value = "crm";
    d.getElementById("fe_level").value = "SEV1";
    d.getElementById("fe_start_ts").value = "2026-12-31T00:00";
    d.getElementById("fe_end_ts").value = "2027-01-01T00:00";
    d.getElementById("fe_reason").value = "跨年窗口静默";
    d.querySelector('[data-act="silence-save"]').click();
    await waitFor(() => d.querySelectorAll('[data-act="silence-disable"]').length === 2, "silence created");
    const silCall = calls.find((c) => c.path === "/api/ext/alertgov/silence" && c.method === "POST");
    assert.ok(
      silCall &&
      json(silCall).sys === "crm" &&
      json(silCall).level === "SEV1" &&
      json(silCall).start_ts === Math.round(new Date("2026-12-31T00:00:00").getTime() / 1000) &&
      json(silCall).reason === "跨年窗口静默",
      "新建静默应 POST /api/ext/alertgov/silence 且系统 / 级别 / epoch 时间窗 / 原因正确"
    );

    /* 11. 数据接入：通道卡 + 令牌脱敏 + 三 KPI + drops_by_reason */
    tab(d, "ingest").click();
    await waitFor(() => d.querySelectorAll("[data-ch-card]").length === 1, "channel card render");
    const chCard = d.querySelector("[data-ch-card]");
    assert.ok(
      chCard &&
      !chCard.textContent.includes("secret") &&
      chCard.textContent.includes("9f2a") &&
      d.getElementById("sec-ingest").querySelectorAll(".tc-kpi").length === 3 &&
      d.getElementById("sec-ingest").textContent.includes("rate_limit") &&
      d.getElementById("sec-ingest").textContent.includes("bad_token"),
      "接入区应含通道卡、令牌脱敏（不含完整令牌）、三 KPI 与 drops_by_reason 两类原因"
    );

    /* 12. 测试推送：POST channel/test + toast 接受/丢弃结果 */
    d.querySelector('[data-act="ch-test"]').click();
    await waitFor(
      () => d.getElementById("tcToast").classList.contains("show") &&
        d.getElementById("tcToast").textContent.includes("接受 3 条"),
      "test toast"
    );
    assert.ok(
      calls.some((c) => c.path === "/api/ext/ingest/channel/test") &&
      d.getElementById("tcToast").textContent.includes("接受 3 条") &&
      d.getElementById("tcToast").textContent.includes("丢弃 1 条"),
      "测试推送应 POST /api/ext/ingest/channel/test 并 toast 接受 / 丢弃结果"
    );

    /* 13. 轮换令牌：POST channel/rotate + 弹窗完整展示新令牌 */
    d.querySelector('[data-act="ch-rotate"]').click();
    await waitFor(() => d.getElementById("tcModalBody").textContent.includes("tok-rot-987654"), "rotate token modal");
    const rotCall = calls.find((c) => c.path === "/api/ext/ingest/channel/rotate");
    assert.ok(
      rotCall && json(rotCall).id === 1 &&
      d.getElementById("tcModalBody").textContent.includes("tok-rot-987654"),
      "轮换令牌应 POST /api/ext/ingest/channel/rotate 携带 id 并完整展示新令牌"
    );
    d.getElementById("tcModalX").click();

    /* 14. 停用开关：change → POST channel/disable */
    const chToggle = d.querySelector('[data-act="ch-toggle"]');
    chToggle.checked = false;
    chToggle.dispatchEvent(new w.Event("change", { bubbles: true }));
    await waitFor(() => calls.some((c) => c.path === "/api/ext/ingest/channel/disable"), "ch disable call");
    const disCall = calls.find((c) => c.path === "/api/ext/ingest/channel/disable");
    assert.ok(disCall && json(disCall).id === 1, "停用开关应 POST /api/ext/ingest/channel/disable 携带 id");

    /* 15. 安全合规：脱敏开关 + 登录策略表单 + 登录尝试记录 + failed_by_user */
    tab(d, "security").click();
    await waitFor(() => d.querySelectorAll("#sec-security .tc-cl-item").length === 12, "checklist render");
    const secPanel = d.getElementById("sec-security");
    assert.ok(
      secPanel.querySelector('[data-act="mask-toggle"]').checked === true &&
      secPanel.querySelector("#tcPolicyMinLen").value === "8" &&
      secPanel.querySelector("#tcPolicyThreshold").value === "5" &&
      secPanel.querySelectorAll("table.tc-tb tbody tr").length >= 3 &&
      secPanel.textContent.includes("admin") &&
      secPanel.textContent.includes("失败 1 次"),
      "安全区应含脱敏开关开启、登录策略表单默认值、3 条登录尝试与 failed_by_user 汇总"
    );

    /* 16. 等保自查：5 域分组 + score 10/12 + pass/warn/fail 三色徽标 */
    assert.ok(
      d.querySelectorAll("#sec-security .tc-cl-group").length === 5 &&
      d.querySelector("#sec-security .tc-score .big").textContent === "10 / 12" &&
      d.getElementById("sec-security").textContent.includes("score 83%") &&
      d.querySelectorAll("#sec-security .tc-cl-status.is-ok").length >= 10 &&
      d.querySelectorAll("#sec-security .tc-cl-status.is-warn").length >= 1 &&
      d.querySelectorAll("#sec-security .tc-cl-status.is-bad").length >= 1,
      "等保自查应渲染 5 域 12 项、score 10/12 与 83%、pass 绿 / warn 黄 / fail 红徽标"
    );

    /* 17. 脱敏演示：GET mask-text → 138****5678 */
    d.getElementById("tcMaskInput").value = "联系人手机号 13812345678";
    d.querySelector('[data-act="mask-demo"]').click();
    await waitFor(() => d.getElementById("tcMaskOut").textContent.includes("138****5678"), "mask demo result");
    const maskCall = calls.find((c) => c.path === "/api/ext/security/mask-text");
    assert.ok(
      maskCall &&
      d.getElementById("tcMaskOut").textContent.includes("138****5678"),
      "脱敏演示应调 GET /api/ext/security/mask-text 并展示 138****5678"
    );

    /* 18. 备注留痕（R7 D 批 FormEngine 弹窗替代 prompt）：POST checklist/note 携带 item_id 与 note */
    d.querySelector('[data-act="cl-note"]').click();
    await waitFor(() => !d.getElementById("tcModalMask").hidden, "note modal open");
    d.getElementById("fe_note").value = "已整改：联系安全组补齐哈希链";
    d.querySelector('[data-act="note-save"]').click();
    await waitFor(() => calls.some((c) => c.path === "/api/ext/security/checklist/note"), "note call");
    const noteCall = calls.find((c) => c.path === "/api/ext/security/checklist/note");
    assert.ok(
      noteCall &&
      json(noteCall).item_id === "sec-01" &&
      json(noteCall).note === "已整改：联系安全组补齐哈希链",
      "备注弹窗应 POST /api/ext/security/checklist/note 携带 item_id 与备注内容"
    );

    /* 19. API 契约路径（≥8）：assurance / alertgov / ingest / security */
    const API_PATHS = [
      "/api/ext/assurance/plans",
      "/api/ext/assurance/plan/close",
      "/api/ext/alertgov/stats",
      "/api/ext/alertgov/silences",
      "/api/ext/ingest/channels",
      "/api/ext/ingest/stats",
      "/api/ext/security/checklist",
      "/api/ext/security/mask-text",
      "/api/ext/security/login-policy",
      "/api/ext/security/login-attempts"
    ];
    assert.ok(
      API_PATHS.every((p) => inlineScript.includes(p)),
      "内嵌 JS 应包含全部 10 个 API 契约路径（assurance/alertgov/ingest/security）"
    );

    /* 20. 零第三方依赖：仅本地脚本（R7 D 批白名单 + ops-kit.js / form-engine.js），禁止 CDN */
    const srcScripts = Array.from(html.matchAll(/<script src="([^"]+)"/g), (m) => m[1]);
    assert.ok(
      srcScripts.length === 4 &&
      srcScripts.every((s) => /ds-tokens\.js$/.test(s) || /icons\.js$/.test(s) ||
        /ops-kit\.js$/.test(s) || /form-engine\.js$/.test(s)) &&
      !/cdn\.|echarts|jquery/i.test(html),
      "仅允许 ds-tokens.js / icons.js / ops-kit.js / form-engine.js 本地脚本，禁止 CDN / ECharts / jQuery 第三方依赖"
    );

    /* 21. R7 D 批：form-engine.js / ops-kit.js 引入且在主逻辑之前 */
    const mainPos = html.indexOf("telecom-console 主逻辑");
    assert.ok(
      html.includes('src="/static/form-engine.js"') &&
      html.includes('src="/static/ops-kit.js"') &&
      html.indexOf('src="/static/form-engine.js"') < mainPos &&
      html.indexOf('src="/static/ops-kit.js"') < mainPos,
      "应在主逻辑前引入 ops-kit.js + form-engine.js"
    );

    /* 22. R7 D 批：FormEngine.render 调用（新建重保/静默/通道/备注四表单 schema 化） */
    assert.ok(
      inlineScript.includes("FormEngine.render") &&
      inlineScript.includes('data-act="plan-save"') &&
      inlineScript.includes('data-act="silence-save"') &&
      inlineScript.includes('data-act="ch-save"') &&
      inlineScript.includes('data-act="note-save"'),
      "新建重保/静默/通道/备注四表单应经 FormEngine.render schema 化并保留原保存路径"
    );

    /* 23. R7 D 批：deprecated 横幅不在本页（dashboard-view 专属弃用标记） */
    assert.ok(
      !html.includes("dv-deprecated") && !html.includes("该预览页已由大屏展示端取代"),
      "telecom-console 不应出现 dashboard-view 的 deprecated 横幅"
    );

    /* 24. R7 D 批：OpsKit 优先双保险别名存在（本地实现兜底，不硬依赖 C 批时序） */
    assert.ok(
      inlineScript.includes("esc = (global.OpsKit && global.OpsKit.esc) || esc;") &&
      /const opsHttp = global\.OpsKit && global\.OpsKit\.http;/.test(inlineScript) &&
      /const opsToast = global\.OpsKit && global\.OpsKit\.toast;/.test(inlineScript),
      "esc/http/toast 应写 OpsKit 优先双保险别名（本地实现保留兜底）"
    );

    /* 25. ?sec=ingest 深链直达 */
    second = makeWindow("?sec=ingest");
    await waitFor(
      () => second.d.getElementById("sec-ingest").hidden === false &&
        second.d.querySelectorAll("[data-ch-card]").length === 1,
      "deep link ingest"
    );
    assert.ok(
      second.d.getElementById("sec-ingest").hidden === false &&
      second.d.getElementById("sec-assurance").hidden === true &&
      second.d.getElementById("tab-ingest").classList.contains("on") &&
      errors.length === 0 && second.errors.length === 0,
      "?sec=ingest 应直达数据接入分区且双窗口零脚本错误"
    );

    console.log("PASS: 26 assertions (4 tabs, plan badges/detail/close, gov KPI/storm/RCA/silence, channel token/test/rotate, security mask/policy/checklist/note, 10 API paths, no 3rd-party, deep link, R7-D FormEngine modal + OpsKit alias)");
  } finally {
    if (second) second.dom.window.close();
    dom.window.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
}).finally(() => {
  // jsdom 解析 <link rel="stylesheet"> 时会对 .invalid 域名发起内部请求，
  // DNS 挂起导致进程不退出（断言已全部完成）；显式退出避免悬挂。
  process.exit(process.exitCode || 0);
});
