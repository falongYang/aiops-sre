"use strict";

/* sre-console 五个分区 DOM 验收：五分区切换、矩阵 16 格、预览时间轴、
 * classify 防重、主题桥与 ?sec= 深链。所有接口以本地 fixture 回放。 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM, VirtualConsole } = require("jsdom");

const root = path.resolve(__dirname, "../..");
const html = fs.readFileSync(path.join(root, "web/sre-console.html"), "utf8");
const script = fs.readFileSync(path.join(root, "web/sre-console.js"), "utf8");
const tokens = fs.readFileSync(path.join(root, "web/ds-tokens.js"), "utf8");
const icons = fs.readFileSync(path.join(root, "web/icons.js"), "utf8");
const confirmJs = fs.readFileSync(path.join(root, "web/confirm-modal.js"), "utf8");
const formEngine = fs.readFileSync(path.join(root, "web/form-engine.js"), "utf8");
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms || 10));

const IMPACTS = ["low", "medium", "high", "critical"];
const SEVS = ["SEV1", "SEV2", "SEV3", "SEV4"];
const MATRIX_MAP = {
  "low|low": "SEV4", "low|medium": "SEV4", "low|high": "SEV3", "low|critical": "SEV3",
  "medium|low": "SEV4", "medium|medium": "SEV3", "medium|high": "SEV3", "medium|critical": "SEV2",
  "high|low": "SEV3", "high|medium": "SEV3", "high|high": "SEV2", "high|critical": "SEV1",
  "critical|low": "SEV3", "critical|medium": "SEV2", "critical|high": "SEV1", "critical|critical": "SEV1"
};
const DEFS = {
  SEV1: { response_min: 5, announce_min: 15, notify_roles: ["租户管理员", "运维值班员"] },
  SEV2: { response_min: 15, announce_min: 30, notify_roles: ["租户管理员", "运维值班员"] },
  SEV3: { response_min: 60, announce_min: 120, notify_roles: ["运维值班员"] },
  SEV4: { response_min: 240, announce_min: 540, notify_roles: ["运维值班员"] }
};

function clone(value) { return JSON.parse(JSON.stringify(value)); }

function matrixFixture() {
  const cells = [], grid = {};
  IMPACTS.forEach((impact) => {
    grid[impact] = {};
    IMPACTS.forEach((urgency) => {
      const severity = MATRIX_MAP[impact + "|" + urgency];
      grid[impact][urgency] = severity;
      cells.push({
        impact, urgency, severity,
        response_min: DEFS[severity].response_min,
        announce_min: DEFS[severity].announce_min,
        notify_roles: DEFS[severity].notify_roles.slice(),
        announce_mode: severity === "SEV4" ? "next_day_09:00" : "relative",
        enabled: true, updated: "2026-12-11T03:00:00Z", source: "tenant"
      });
    });
  });
  return {
    impacts: IMPACTS, urgencies: IMPACTS, matrix: cells, grid, count: 16,
    severities: SEVS.map((severity) => ({
      severity,
      response_min: DEFS[severity].response_min,
      announce_min: DEFS[severity].announce_min,
      announce_mode: severity === "SEV4" ? "next_day_09:00" : "relative",
      notify_roles: DEFS[severity].notify_roles.slice()
    })),
    updated: "2026-12-11T03:00:00Z", source: "tenant_overrides"
  };
}

const POLICIES = {
  policies: [
    {
      id: "esc-pay", service_code: "checkout", name: "支付核心升级",
      steps: [
        { step: 0, after_min: 0, role: "运维值班员", channel: "站内信" },
        { step: 1, after_min: 10, role: "运维值班员", channel: "电话" },
        { step: 2, after_min: 30, role: "租户管理员", channel: "短信" }
      ],
      ack_timeout_min: 15, repeat_min: 30, enabled: true, updated: "2026-12-11T03:00:00Z"
    },
    {
      id: "esc-all", service_code: "", name: "全局兜底升级",
      steps: [{ step: 0, after_min: 5, role: "运维值班员", channel: "站内信" }],
      ack_timeout_min: 10, repeat_min: 20, enabled: true, updated: "2026-12-10T09:00:00Z"
    }
  ],
  count: 2
};

const PREVIEW = {
  policy_id: "esc-pay", policy: "支付核心升级",
  start: "2026-12-11T03:00:00Z", start_ts: 1765422000,
  steps: [
    { step: 1, after_min: 0, due: "2026-12-11T03:00:00Z", due_ts: 1765422000, role: "运维值班员", channel: "站内信", ack_deadline: "2026-12-11T03:15:00Z" },
    { step: 2, after_min: 10, due: "2026-12-11T03:10:00Z", due_ts: 1765422600, role: "运维值班员", channel: "电话", ack_deadline: "2026-12-11T03:25:00Z" },
    { step: 3, after_min: 30, due: "2026-12-11T03:30:00Z", due_ts: 1765423800, role: "租户管理员", channel: "短信", ack_deadline: "2026-12-11T03:45:00Z" }
  ],
  ack_timeout_min: 15, repeat_min: 30, repeat_until: "ack",
  mode: "preview", persisted: false
};

const CATALOG = {
  services: [
    {
      code: "checkout", name: "交易结算", owner: "张三", owner_state: "assigned",
      environment: "prod", dependencies: ["pay", "risk"],
      dependency_details: [{ code: "pay", name: "支付网关" }, { code: "risk", name: "风控服务" }],
      cmdb_ref: "CI-1001", cmdb_url: "/cmdb-console?ci=CI-1001",
      labels: { tier: "p0" }, lifecycle: "active", catalog_revision: 3, warnings: [],
      slo: {
        quality: "fresh", risk: false,
        slos: { availability: { target: 99.9, actual: 99.95, remaining: 0.4, quality: "fresh", burn_rate: 1.2, state: "healthy" } }
      }
    },
    {
      code: "pay", name: "支付网关", owner: "", owner_state: "missing",
      environment: "prod", dependencies: [], dependency_details: [],
      cmdb_ref: "", cmdb_url: "", labels: {}, lifecycle: "active", catalog_revision: 1, warnings: [],
      slo: {
        quality: "unknown", risk: true,
        slos: { latency: { target: 99, actual: null, remaining: null, quality: "unknown", burn_rate: null, state: "unknown" } }
      }
    }
  ],
  count: 2,
  slo_summary: { services: 2, at_risk: 1, healthy: 1 },
  cmdb_link: "/cmdb-console?ci=", generated_at: "2026-12-11T03:00:00Z"
};

const SLO = {
  cards: [
    {
      service: "checkout", name: "交易结算", owner: "张三", environment: "prod",
      labels: {}, lifecycle: "active", risk: true, quality: "fresh", release: null,
      slos: [
        { sli: "availability", target: 99.9, actual: 99.95, remaining: 0.4, budget_events: 1000, bad_events: 2, burn_rate: 1.2, quality: "fresh", state: "healthy" },
        { sli: "latency", target: 99, actual: 98.7, remaining: 0, budget_events: 1000, bad_events: 4, burn_rate: 7.5, quality: "fresh", state: "breached" }
      ],
      budget: { policy_revision: "r3", window: "30d" },
      burn_evaluation: { decision: "clear", quality: "fresh" }
    },
    {
      service: "pay", name: "支付网关", owner: "", environment: "prod",
      labels: {}, lifecycle: "active", risk: true, quality: "unknown", release: null,
      slos: [{ sli: "availability", target: 99, actual: null, remaining: null, quality: "unknown", state: "unknown" }],
      budget: { policy_revision: null, window: "30d" },
      burn_evaluation: null
    }
  ],
  summary: { services: 2, slos: 3, at_risk: 2, breached: 1, unknown: 1 },
  external: [], generated_at: "2026-12-11T03:00:00Z"
};

const TEMPLATES = {
  templates: [
    {
      template: "default", name: "标准复盘模板", version: 2,
      updated_at: "2026-12-11T03:00:00Z",
      sections: [
        { key: "impact", label: "影响范围", required: true },
        { key: "root_cause", label: "根因", required: true },
        { key: "recovery", label: "恢复过程", required: true },
        { key: "improvement", label: "改进措施", required: true }
      ]
    },
    {
      template: "security", name: "安全事件复盘", version: 1,
      updated_at: "2026-12-10T03:00:00Z",
      sections: [
        { key: "impact", label: "影响范围", required: true },
        { key: "root_cause", label: "根因", required: true },
        { key: "recovery", label: "恢复过程", required: true },
        { key: "improvement", label: "改进措施", required: true }
      ]
    }
  ],
  count: 2, status: "recorded", source: "records", default_sections: []
};

function classifyResponse(body) {
  const critical = body.impact === "critical" && body.urgency === "critical";
  const severity = critical ? "SEV1" : "SEV3";
  return {
    impact: body.impact, urgency: body.urgency, severity,
    response_min: DEFS[severity].response_min,
    announce_min: DEFS[severity].announce_min,
    announce_mode: "relative", notify_roles: DEFS[severity].notify_roles.slice(),
    enabled: true, policy: "tenant",
    definition: Object.assign({ severity }, DEFS[severity]),
    cell: { impact: body.impact, urgency: body.urgency, severity }
  };
}

function makeWindow(search) {
  const errors = [], calls = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (error) => errors.push(error.message));
  const dom = new JSDOM(html, {
    url: "http://fixture.invalid/static/sre-console.html" + (search || ""),
    runScripts: "outside-only",
    virtualConsole
  });
  const w = dom.window;
  const responses = {
    "/api/ext/sre/severity/matrix": matrixFixture(),
    "/api/ext/sre/escalation/policies": POLICIES,
    "/api/ext/sre/escalation/policy": POLICIES,
    "/api/ext/sre/escalation/preview": PREVIEW,
    "/api/ext/sre/catalog/overview": CATALOG,
    "/api/ext/sre/slo/cards": SLO,
    "/api/ext/sre/postmortem/templates": TEMPLATES
  };
  w.fetch = async (url, options) => {
    const parsed = new URL(String(url), w.location.href);
    const endpoint = parsed.pathname;
    calls.push({ path: endpoint, method: (options && options.method) || "GET", body: options && options.body });
    let data = responses[endpoint];
    if (endpoint.endsWith("/severity/classify")) {
      data = classifyResponse(JSON.parse((options && options.body) || "{}"));
    }
    if (!data) throw new Error("unrecorded request: " + endpoint);
    return { ok: true, status: 200, json: async () => clone(data) };
  };
  w.eval(tokens);
  w.eval(icons);
  w.eval(confirmJs);
  w.eval(formEngine);
  w.eval(script);
  return { dom, w, d: w.document, errors, calls };
}

async function waitFor(check, label) {
  for (let i = 0; i < 120; i++) {
    if (check()) return;
    await pause(10);
  }
  throw new Error("timeout: " + label);
}

function tab(d, sec) { return d.querySelector('#sreTabs [data-sec="' + sec + '"]'); }

async function main() {
  const first = makeWindow();
  const { dom, w, d, errors, calls } = first;
  let second = null;
  try {
    await waitFor(() => d.querySelectorAll(".sre-cell").length === 16, "matrix initial render");

    /* 1. 五个分区标签/容器与首屏可见性 */
    assert.ok(
      d.querySelectorAll("#sreTabs [data-sec]").length === 5 &&
      d.querySelectorAll("#sreView .sre-sec").length === 5 &&
      d.getElementById("sec-matrix").hidden === false &&
      d.getElementById("sec-escalation").hidden === true &&
      errors.length === 0,
      "应渲染五个分区，默认仅矩阵可见且无脚本错误"
    );

    /* 2. 矩阵 16 格 */
    assert.equal(d.querySelectorAll(".sre-cell").length, 16, "矩阵应为 4×4 共 16 格");

    /* 3. 点格选中并出现 4 个 SEV 选项 */
    d.querySelector(".sre-cell").click();
    const selected = d.querySelector(".sre-cell.sel");
    assert.ok(selected && d.querySelectorAll("[data-pick-sev]").length === 4, "点击单元格应选中并显示 4 个 SEV 选项");

    /* 4. 选 SEV2 后格内徽标更新 */
    d.querySelector('[data-pick-sev="SEV2"]').click();
    assert.equal(d.querySelector(".sre-cell.sel .sre-sev").textContent, "SEV2", "点选 SEV2 后单元格徽标应更新");

    /* 5. classify 结果 + 防重只发一次请求 */
    const classifyBefore = calls.filter((call) => call.path.endsWith("/severity/classify")).length;
    d.getElementById("sreClassifyImpact").value = "critical";
    d.getElementById("sreClassifyUrgency").value = "critical";
    const classifyBtn = d.getElementById("sreClassifyBtn");
    classifyBtn.click();
    classifyBtn.click();
    await waitFor(
      () => (d.getElementById("sreClassifyResult") || {}).textContent.includes("SEV1"),
      "classify result"
    );
    const classifyAfter = calls.filter((call) => call.path.endsWith("/severity/classify")).length;
    assert.ok(
      d.getElementById("sreClassifyResult").textContent.includes("SEV1") &&
      classifyAfter - classifyBefore === 1,
      "classify 应返回 SEV1，且双击只发起一次请求"
    );

    /* 6. 升级策略列表 */
    tab(d, "escalation").click();
    await waitFor(() => d.querySelectorAll('[data-act="preview-policy"]').length === 2, "policies");
    assert.equal(d.querySelectorAll('[data-act="preview-policy"]').length, 2, "升级策略列表应展示 2 条策略");

    /* 7. 预览时间轴 3 级 */
    d.querySelector('[data-act="preview-policy"]').click();
    await waitFor(() => d.querySelectorAll('.sre-timeline [data-testid="preview-step"]').length === 3, "preview timeline");
    assert.equal(d.querySelectorAll('.sre-timeline [data-testid="preview-step"]').length, 3, "预览时间轴应渲染 3 个步骤");
    d.getElementById("sreModalX").click();

    /* 7a. R7 D 批：sre-console.html 应在 sre-console.js 前引入 ops-kit.js + form-engine.js */
    const consolePos = html.indexOf('src="/static/sre-console.js"');
    assert.ok(
      html.includes('src="/static/form-engine.js"') &&
      html.includes('src="/static/ops-kit.js"') &&
      html.indexOf('src="/static/form-engine.js"') < consolePos &&
      html.indexOf('src="/static/ops-kit.js"') < consolePos,
      "sre-console.html 应在 sre-console.js 前引入 ops-kit.js + form-engine.js"
    );

    /* 7b. R7 D 批：policy 表单弹窗由 openModal(body 函数) 走 FormEngine.render 渲染 */
    d.querySelector('[data-act="new-policy"]').click();
    await waitFor(() => !d.getElementById("sreModalMask").hidden, "policy modal open");
    const feModalBody = d.getElementById("sreModalBody");
    assert.ok(
      feModalBody.querySelector(".fe-grid") &&
      d.getElementById("fe_name") && d.getElementById("fe_service_code") &&
      d.getElementById("fe_ack_timeout_min") && d.getElementById("fe_repeat_min") &&
      d.getElementById("fe_enabled") && d.getElementById("sreSteps") &&
      d.querySelectorAll("#sreSteps [data-step-row]").length === 1,
      "policy 弹窗应由 FormEngine.render 渲染 schema（name/service_code/ack_timeout_min/repeat_min/enabled + 默认 1 步骤行）"
    );

    /* 7c. R7 D 批：FormEngine required 校验——空策略名标红且不发请求 */
    d.querySelector('[data-act="save-policy"]').click();
    assert.ok(
      feModalBody.querySelector('.fe-fld[data-key="name"]').classList.contains("fe-bad") &&
      !calls.some((call) => call.path === "/api/ext/sre/escalation/policy" && call.method === "POST"),
      "空策略名应被 FormEngine required 校验拦截（fe-bad 且不发请求）"
    );

    /* 7d. R7 D 批：保存路径不变——填名保存 → 确认 → POST /api/ext/sre/escalation/policy */
    d.getElementById("fe_name").value = "FE 收敛策略";
    d.querySelector('[data-act="save-policy"]').click();
    await waitFor(() => d.querySelector(".cx-mask"), "save policy confirm modal");
    d.querySelector('.cx-mask [data-r="1"]').click();
    await waitFor(
      () => calls.some((call) => call.path === "/api/ext/sre/escalation/policy" && call.method === "POST"),
      "save policy call"
    );
    const savedCall = calls.find((call) => call.path === "/api/ext/sre/escalation/policy" && call.method === "POST");
    const savedBody = savedCall && JSON.parse(savedCall.body);
    assert.ok(
      savedBody && savedBody.name === "FE 收敛策略" &&
      Array.isArray(savedBody.steps) && savedBody.steps.length === 1 &&
      savedBody.ack_timeout_min === 15 && savedBody.repeat_min === 30 &&
      savedBody.enabled === true,
      "保存路径应保持 POST /api/ext/sre/escalation/policy 且 body 字段语义不变"
    );

    /* 8. 服务目录卡片 + CMDB 跳转 */
    tab(d, "catalog").click();
    await waitFor(() => d.querySelectorAll(".sre-cat-card").length === 2, "catalog");
    const cmdbLink = d.querySelector(".sre-cat-card .sre-link");
    assert.ok(
      d.querySelectorAll(".sre-cat-card").length === 2 &&
      cmdbLink && cmdbLink.getAttribute("href").includes("/cmdb-console?ci=CI-1001"),
      "服务目录应展示 2 张卡片并带 CMDB 跳转"
    );

    /* 9. SLO 卡片质量三色 */
    tab(d, "slo").click();
    await waitFor(() => d.querySelectorAll(".sre-slo-card").length === 2, "slo");
    assert.ok(
      d.querySelectorAll(".sre-slo-card").length === 2 &&
      d.querySelectorAll(".sre-q.is-ok").length >= 1 &&
      d.querySelectorAll(".sre-q.is-bad").length >= 1 &&
      d.querySelectorAll(".sre-q.is-muted").length >= 1,
      "SLO 卡片应渲染 2 张并包含健康/耗尽/未知三色状态"
    );

    /* 10. 复盘模板 + 章节预览 */
    tab(d, "postmortem").click();
    await waitFor(() => d.querySelectorAll(".sre-tpl").length === 2, "templates");
    assert.ok(
      d.querySelectorAll(".sre-tpl").length === 2 &&
      d.querySelectorAll(".sre-tpl-sec").length === 4,
      "复盘模板应展示 2 个模板与 4 个章节"
    );

    /* 10b. R7 D 批：postmortem 表单弹窗 FormEngine schema 化（schema 字段存在） */
    d.querySelector('[data-act="new-postmortem"]').click();
    await waitFor(() => !d.getElementById("sreModalMask").hidden, "postmortem modal open");
    assert.ok(
      d.getElementById("fe_ticket") && d.getElementById("fe_incident") &&
      d.getElementById("fe_template") && d.getElementById("fe_service") &&
      d.getElementById("fe_impact") && d.getElementById("fe_root_cause") &&
      d.getElementById("fe_recovery") && d.getElementById("fe_improvement") &&
      d.getElementById("srePmErr") &&
      script.includes("/api/ext/sre/postmortem/from_ticket"),
      "postmortem 弹窗 schema 应含 ticket/incident/template/service + impact/root_cause/recovery/improvement，保存路径 /api/ext/sre/postmortem/from_ticket 不变"
    );
    d.getElementById("sreModalX").click();

    /* 11. 主题桥：ops:theme 切换暗色与品牌 */
    w.dispatchEvent(new w.MessageEvent("message", {
      data: { type: "ops:theme", theme: "dark", brand: "#2563EB" }
    }));
    await waitFor(() => d.documentElement.dataset.theme === "dark", "theme bridge");
    assert.ok(
      d.documentElement.dataset.theme === "dark" &&
      w.DS.brand() === "#2563EB" &&
      !!d.documentElement.style.getPropertyValue("--ds-brand"),
      "主题桥应接收暗色与品牌色"
    );

    /* 12. ?sec=slo 深链 */
    second = makeWindow("?sec=slo");
    await waitFor(
      () => second.d.getElementById("sec-slo").hidden === false &&
        second.d.querySelectorAll(".sre-slo-card").length === 2,
      "deep link slo"
    );
    assert.ok(
      second.d.getElementById("sec-slo").hidden === false &&
      second.d.getElementById("sec-matrix").hidden === true &&
      second.d.getElementById("tab-slo").classList.contains("on") &&
      errors.length === 0 && second.errors.length === 0,
      "?sec=slo 应直达 SLO 分区且保持零脚本错误"
    );

    console.log("PASS: 17 assertions (5 sections, 16 cells, preview timeline, classify dedupe, theme bridge, deep link, R7-D FormEngine modal/schema/save-path)");
  } finally {
    if (second) second.dom.window.close();
    dom.window.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
