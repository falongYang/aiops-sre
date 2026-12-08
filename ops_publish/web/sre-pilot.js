"use strict";
const el = id => document.getElementById(id);
const base = "/api/ext/sre/pilot/";
const locationParams = new URLSearchParams(location.search);
const shareCode = locationParams.get("sharecode");
const names = { availability: "可用性", latency: "延迟" };
const states = { open: "待确认", acknowledged: "处理中", resolved: "已恢复", closed: "已关闭" };
const numeric = ["availability", "latency", "days", "min_events", "escalate_seconds"];
let canWrite = false;
let incidentReference = null;
let directory = [];
let renderSequence = 0;
const activeMutations = new Set();

async function mutate(key, controls, operation) {
  if (!canWrite || activeMutations.has(key)) return;
  activeMutations.add(key);
  const elements = Array.from(controls);
  const previous = elements.map(control => control.disabled);
  elements.forEach(control => { control.disabled = true; });
  try { return await operation(); }
  catch (error) { failed(error); }
  finally {
    activeMutations.delete(key);
    elements.forEach((control, index) => { control.disabled = previous[index]; });
  }
}

function currentService() {
  const service = el("services").value;
  if (!service) throw new Error("请先登记并选择服务。");
  return service;
}
function localDatetime(value) {
  const date = new Date(value);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
function message(text, error = false) {
  el("message").textContent = text;
  el("message").classList.toggle("error", error);
}
function clearPanels(text) {
  for (const id of ["slos", "incidents", "delivery", "evidence", "runs", "oncall", "gate-history"]) lines(id, [text]);
  el("release").textContent = "";
  el("review-summary").textContent = "";
  el("review-actions").replaceChildren();
}


async function request(path, payload, apiBase = base) {
  const url = new URL(apiBase + path, location.origin);
  if (shareCode) url.searchParams.set("sharecode", shareCode);
  const response = await fetch(url, payload ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
  } : {});
  if (response.status === 401) throw new Error("请先登录统一门户。");
  if (response.status === 403) throw new Error("当前账号没有此操作权限，请联系管理员。");
  let body;
  try { body = await response.json(); }
  catch { throw new Error("服务器返回了无法读取的响应，请刷新或稍后重试。"); }
  if (!response.ok) throw new Error(body.error || "请求失败");
  return body;
}

const knownNumber = value => typeof value === "number" && Number.isFinite(value);
const decimal = (value, digits = 2) => knownNumber(value) ? value.toFixed(digits) : "未知";
const count = value => knownNumber(value) && Number.isInteger(value) && value >= 0 ? String(value) : "未知";
const percent = value => knownNumber(value) ? decimal(value, 3) + "%" : "未知";
const seconds = value => knownNumber(value) ? decimal(value, 1) + " 秒" : "未知";
function time(value) {
  const date = knownNumber(value) ? new Date(value * 1000) : null;
  return date && Number.isFinite(date.getTime()) ? date.toLocaleString() : "未知时间";
}
function instant(value) {
  const date = knownNumber(value) ? new Date(value * 1000) : null;
  return date && Number.isFinite(date.getTime()) ? date.toISOString() : "未知时间";
}
function qualityText(slo) {
  if (slo.quality_reason === "service_archived") return "服务已归档";
  if (slo.definition_quality) return "定义未知或不可比较";
  if (slo.source_quality === "degraded") return "来源降级，不能判为达标";
  if (slo.traffic === "no_data" && slo.quality !== "zero_traffic") return "无数据，不判为成功";
  return ({fresh:"数据新鲜", stale:"数据过期", insufficient:"样本不足或资格不明",
    missing:"缺失数据", no_data:"无数据", zero_traffic:"零流量，不判为成功",
    target_unknown:"历史目标未知", definition_mismatch:"定义不可比较"})[slo.quality]
    || (slo.traffic === "no_data" ? "无数据" : "数据质量未知");
}
function targetText(slo) {
  const segments = Array.isArray(slo.segments) ? slo.segments : [];
  const versions = new Set(segments.filter(part => knownNumber(part.target_ref?.version)).map(part => part.target_ref.version));
  const targets = new Set(segments.filter(part => knownNumber(part.target)).map(part => part.target));
  return slo.mixed_targets || versions.size > 1 || targets.size > 1
    ? "多个目标版本（按事件时间分段）" : "目标 " + percent(slo.target);
}
function segmentLines(slo, interval = null) {
  const segments = Array.isArray(slo.segments) ? slo.segments : [];
  if (!segments.length) return [];
  const unknown = segments.filter(part => !knownNumber(part.target) || part.quality === "target_unknown").length;
  const result = unknown ? [`历史目标未知：${unknown} 段，不使用当前目标回填。`] : [];
  const intervalKnown = interval === "[start,end)" || interval === "(start,end]";
  const left = interval === "(start,end]" ? "(" : "[", right = interval === "(start,end]" ? "]" : ")";
  for (const part of segments.slice(0, 100)) {
    const version = !knownNumber(part.target) || part.quality === "target_unknown" ? "历史目标未知"
      : knownNumber(part.target_ref?.version) ? "目标版本 v" + part.target_ref.version : "目标版本 未记录";
    const definition = knownNumber(part.definition_ref?.version) ? "定义版本 v" + part.definition_ref.version : "定义版本 未知";
    const bad = part.bad_events === undefined ? part.bad : part.bad_events;
    const range = intervalKnown ? `${left}${instant(part.from)}, ${instant(part.to)}${right}`
      : `${instant(part.from)} 至 ${instant(part.to)}（边界未记录）`;
    result.push(`${version} · ${definition} · 版本区间 ${range} · 目标 ${percent(part.target)} · 实测 ${percent(part.actual)} · ${count(part.total)} 个事件 · 坏事件 ${count(bad)} / 预算 ${decimal(part.budget_events)} · 预算剩余 ${percent(part.remaining)} · ${qualityText(part)}`);
  }
  if (segments.length > 100) result.push(`共 ${segments.length} 段，仅展示前 100 段；请在历史接口缩小查询范围查看。`);
  return result;
}
function node(tag, text) {
  const item = document.createElement(tag);
  item.textContent = text;
  return item;
}
function lines(id, values, tag = "p") {
  el(id).replaceChildren(...values.map(value => node(tag, value)));
}
function failed(error) { message(error.message || "请求失败，请稍后重试。", true); }

const configurationFields = {
  shifts: [["start","开始时间","time"],["end","结束时间","time"],["primary","主值班","text"],["backup","备值班","text"]],
  overrides: [["start","替班开始","datetime-local"],["end","替班结束","datetime-local"],["primary","主值班","text"],["backup","备值班","text"]],
  policy: [["short","短窗口","window"],["long","长窗口","window"],["threshold","燃尽阈值","number"],["severity","响应级别","severity"]]
};
function configurationRow(kind, value = {}) {
  const row = document.createElement("fieldset"); row.dataset.kind = kind;
  row.append(node("legend", {shifts:"每日班次",overrides:"临时替班",policy:"燃尽规则"}[kind]));
  for (const [key, title, type] of configurationFields[kind]) {
    const label = node("label", title);
    const input = document.createElement(["window","severity"].includes(type) ? "select" : "input");
    input.dataset.field = key;
    if (input.tagName === "SELECT") {
      const options = type === "window" ? ["5m","30m","1h","6h"] : ["page","ticket"];
      for (const option of options) input.append(new Option(option === "page" ? "紧急响应" : option === "ticket" ? "工单" : option, option));
    } else { input.type = type; input.required = key !== "backup"; }
    if (type === "number") { input.min = "0.01"; input.max = "100000"; input.step = "any"; }
    if (value[key] != null) input.value = type === "datetime-local" ? localDatetime(value[key] * 1000) : value[key];
    label.append(input); row.append(label);
  }
  const remove = node("button", "移除此项"); remove.type = "button";
  remove.addEventListener("click", () => row.remove()); row.append(remove);
  el(kind + "-rows").append(row);
}
function fillConfiguration(service = {}) {
  el("service-form").elements.timezone.value = service.timezone || "UTC";
  for (const kind of Object.keys(configurationFields)) {
    el(kind + "-rows").replaceChildren();
    const values = service[kind] || (kind === "policy" ? [{short:"5m",long:"1h",threshold:14.4,severity:"page"},{short:"30m",long:"6h",threshold:6,severity:"page"}] : []);
    for (const value of values) configurationRow(kind, value);
  }
}
function readConfiguration() {
  const result = {};
  for (const kind of Object.keys(configurationFields)) {
    result[kind] = Array.from(el(kind + "-rows").children, row => Object.fromEntries(
      Array.from(row.querySelectorAll("[data-field]"), input => [input.dataset.field,
        input.type === "datetime-local" ? new Date(input.value).getTime()/1000 : input.type === "number" ? Number(input.value) : input.value])));
  }
  if (!result.policy.length) throw Error("至少保留一条燃尽规则。");
  return result;
}

function fillEditor() {
  const service = directory.find(item => item.code === el("services").value);
  const form = el("service-form");
  form.reset();
  form.elements.service.readOnly = Boolean(service);
  fillConfiguration(service);
  if (!service) return;
  for (const field of form.querySelectorAll("input[name]")) {
    const value = field.name === "service" ? service.code : service[field.name];
    field.value = Array.isArray(value) ? value.join(",") : (value ?? field.defaultValue);
  }
}

function filteredDirectory() {
  const query = el("service-search").value.trim().toLowerCase();
  return directory.filter(service => [service.name,service.code,service.owner,service.environment].some(value => String(value || "").toLowerCase().includes(query)));
}
function selectDirectory(selected) {
  const services = filteredDirectory();
  el("services").replaceChildren(...services.map(service => new Option(service.name,service.code)));
  if (services.some(service => service.code === selected)) el("services").value = selected;
  el("services").disabled = !services.length;
  el("diagnose").disabled = !services.length;
  el("deployment-editor").hidden = !canWrite || !services.length;
  el("gate-editor").hidden = !canWrite || !services.length;
  fillEditor();
}
function inRecordWindow(timestamp) {
  const days = Number(el("record-window").value);
  return !days || Number(timestamp) >= Date.now()/1000 - days * 86400;
}

async function loadServices(selected) {
  ({services: directory} = await request("services"));
  selectDirectory(selected);
  renderReview();
  if (!directory.length) {
    clearPanels("暂无服务数据。");
    message(canWrite ? "当前租户尚未登记服务，可展开服务表单创建。" : "当前租户尚未登记服务。");
  }
  await render();
}

function renderIncident(container, incident, service) {
  const article = document.createElement("article");
  article.append(node("strong", `${incident.name} · ${states[incident.state]}`));
  const timeline = document.createElement("ul");
  for (const event of incident.timeline || []) {
    timeline.append(node("li", `${time(event.ts)} · ${event.event === "note" ? "补录" : states[event.state] || event.state} · ${event.actor} ${event.note || ""}`));
  }
  for (const notification of incident.notifications || []) {
    timeline.append(node("li", `${time(notification.ts)} · ${notification.route} · ${notification.result}`));
  }
  article.append(timeline);
  for (const item of incident.actions || []) {
    if (item.completion_note) article.append(node("p", `完成证据 · ${item.completion_note} · ${item.completed_by || "—"}`));
  }
  for (const item of incident.actions || []) {
    article.append(node("p", `${item.action} · ${item.owner} · ${time(item.due)} · ${item.completed_at ? "已完成" : item.due < Date.now() / 1000 ? "逾期" : "待完成"}`));
    if (canWrite && !item.completed_at) incidentForm(article, incident, service, "action_complete", "完成行动项", [["note", "完成证据"]], {action_id: item.action_id});
  }
  if (incident.postmortem) for (const [key, label] of Object.entries({impact:"影响", root_cause:"根因", recovery:"恢复", improvement:"改进"})) {
    article.append(node("p", `${label} · ${incident.postmortem[key] || "—"}`));
  }
  if (canWrite) {
    const next = {open:"acknowledged", acknowledged:"resolved", resolved:"closed"}[incident.state];
    if (next) incidentForm(article, incident, service, "incident", states[next], next === "closed" ?
      [["note","复盘说明"],["impact","影响"],["root_cause","根因"],["recovery","恢复过程"],["improvement","改进措施"],["owner","责任人"],["action","整改行动"],["due","截止时间"]] : [["note","处理说明"]], {state:next});
    incidentForm(article, incident, service, "timeline", "补录时间线", [["event_id","事件 ID"],["note","记录内容"]]);
    incidentForm(article, incident, service, "action_add", "新增行动项", [["action_id","行动项 ID"],["owner","责任人"],["action","整改行动"],["due","截止时间"]]);
    const button = node("button", "围绕此事故诊断");
    button.type = "button";
    button.addEventListener("click", () => runDiagnostics(incident.ref, button));
    article.append(button);
  }
  container.append(article);
}

function incidentForm(container, incident, service, endpoint, title, fields, extra = {}) {
  const details = document.createElement("details");
  details.append(node("summary", title));
  const form = document.createElement("form");
  for (const [name, title] of fields) {
    const label = node("label", title), input = document.createElement("input");
    input.name = name; input.required = true; input.maxLength = 240;
    if (name === "due") input.type = "datetime-local";
    if (name.endsWith("_id")) { input.maxLength = 80; input.pattern = "[A-Za-z0-9_.:-]+"; }
    label.append(input); form.append(label);
  }
  form.append(node("button", title));
  form.addEventListener("submit", async event => {
    event.preventDefault(); if (!form.reportValidity()) return;
    const payload = {...Object.fromEntries(new FormData(form)), ...extra, service, ref:incident.ref, expected_version:incident.version || 1};
    if (payload.due) {
      payload.due = new Date(payload.due).getTime() / 1000;
      if (!(payload.due > Date.now() / 1000)) return failed(new Error("截止时间应晚于当前时间。"));
    }
    await mutate("incident:" + incident.ref, form.querySelectorAll("input,button"), async () => {
      await request(endpoint, payload); message("事故记录已保存。");
      if (el("services").value === service) { await render(); await renderReview(); }
    });
  });
  details.append(form); container.append(details);
}

async function renderReview() {
  const service = el("services").value;
  const month = el("review-month").value;
  if (!service || !el("review-panel").open) return;
  el("review-summary").textContent = "正在读取月报…";
  el("review-actions").replaceChildren();
  try {
    const query = new URLSearchParams({service, month});
    const report = await request("review?" + query);
    if (el("services").value !== service || el("review-month").value !== month) return;
    const {slos, incidents, delivery} = report;
    lines("review-summary", [
      `${report.month}（${report.timezone || "时区未知"}） · ${report.configuration_basis === "event_time_versions" ? "按事件时间历史版本分段，未知历史不回填" : report.counterfactual ? "反事实预览，不代表历史达标" : "统计口径以接口版本证据为准"}`,
      ...Object.entries(slos).flatMap(([key, slo]) => [
        `${names[key] || key} · 实测 ${percent(slo.actual)} · ${targetText(slo)} · ${count(slo.total)} 个事件 · 坏事件 ${count(slo.bad)} / 预算 ${decimal(slo.budget_events)} · 预算剩余 ${percent(slo.remaining)} · ${qualityText(slo)}`,
        ...segmentLines(slo, report.interval).map(line => `${names[key] || key} · ${line}`)]),
      `当月开启 ${count(incidents.opened)} 起事故 · 已恢复 ${count(incidents.restored)} 起 · 平均确认 ${seconds(incidents.mean_ack_seconds)} · 平均恢复 ${seconds(incidents.mean_restore_seconds)}`,
      `发布 ${count(delivery.deployments)} 次 · 变更失败率 ${percent(delivery.change_failure_rate)} · 失败部署恢复 ${seconds(delivery.failure_recovery_seconds)}`,
      `期末待办 ${count(incidents.pending)} 项 · 逾期 ${count(incidents.overdue)} 项`
    ]);
    if (!incidents.pending_actions.length) lines("review-actions", ["当前月份无待办整改。"], "li");
    else lines("review-actions", incidents.pending_actions.map(item =>
      `${item.overdue ? "逾期 · " : ""}${item.action} · ${item.owner} · ${time(item.due)} · ${item.incident}`), "li");
  } catch (error) {
    if (el("services").value === service && el("review-month").value === month) {
      el("review-summary").textContent = error.message;
    }
  }
}

async function render() {
  window.refreshSREObservation?.();
  window.refreshSRESourceEditor?.(canWrite);
  window.refreshSREOncall?.(canWrite);
  window.refreshSREIncidents?.(canWrite);
  window.refreshSRETopology?.();
  const service = el("services").value;
  if (!service) {
    ++renderSequence;
    clearPanels("暂无服务数据。");
    return;
  }
  const sequence = ++renderSequence;
  clearPanels("正在加载…");
  const query = "?service=" + encodeURIComponent(service);
  let results;
  try { results = await Promise.all(
    ["status", "incidents", "delivery", "diagnosis", "runs", "oncall", "deployment_checks"].map(path => request(path + query))
  ); } catch (error) {
    if (el("services").value === service && sequence === renderSequence) {
      clearPanels("数据加载失败，请刷新重试。");
      failed(error);
    }
    return;
  }
  const [status, incidents, delivery, diagnosis, runs, oncall, gates] = results;
  if (el("services").value !== service || sequence !== renderSequence) return;
  lines("oncall", [`${oncall.quality === "assigned" ? "已分配" : "无人值守"} · 主值班 ${oncall.primary || "—"} · 备值班 ${oncall.backup || "—"} · 时区 ${oncall.timezone} · 策略版本 ${oncall.policy_version}`]);
  gates.checks = gates.checks.filter(item => inRecordWindow(item.created_at));
  lines("gate-history", gates.checks.length ? gates.checks.map(check => `${time(check.created_at)} · ${check.version} · ${check.allowed ? "评估允许" : "拒绝"} · ${check.reasons.join("；") || "预算满足"} · SLO版本 ${check.slo_version} / 策略版本 ${check.policy_version} · 样本截止 ${check.sample_cutoff ? time(check.sample_cutoff) : "无样本"} · 有效至 ${time(check.expires_at)}${check.expires_at <= Date.now()/1000 ? "（已过期）" : ""} · ${check.actor} · 仅评估`) : ["暂无准入评估记录。"], "li");
  incidents.incidents = incidents.incidents.filter(item => inRecordWindow(item.timeline?.[0]?.ts));
  delivery.events = delivery.events.filter(item => inRecordWindow(item.ts));
  runs.runs = runs.runs.filter(item => inRecordWindow(item.ts));
  const slos = [];
  for (const [key, slo] of Object.entries(status.slos)) {
    slos.push(`${names[key] || key} · ${targetText(slo)} · 实测 ${percent(slo.actual)} · 预算剩余 ${percent(slo.remaining)} · ${qualityText(slo)}`);
    slos.push(`坏事件 ${count(slo.bad_events)} / 预算 ${decimal(slo.budget_events)} · 燃尽 ${Object.entries(slo.windows || {}).map(([window, data]) => window + " " + decimal(data.burn)).join(" / ") || "未知"}`);
    slos.push("日窗口达标率 " + (slo.daily || []).map(day => percent(day.actual)).join(" / "));
    slos.push(...segmentLines(slo, status.interval).map(line => `${names[key] || key} · ${line}`));
  }
  for (const [key, slo] of Object.entries(status.slos)) {
    for (const rule of slo.policy || []) slos.push(`${names[key] || key} · ${rule.long}/${rule.short} 同时达到 ${knownNumber(rule.threshold) ? rule.threshold : "未知"} 倍才触发${rule.severity === "page" ? "紧急响应" : "工单"}`);
    if (knownNumber(slo.remaining) && slo.remaining <= 0) slos.push(`${names[key] || key} · 预算已耗尽，负值表示超额消耗。`);
  }
  lines("slos", slos);
  el("release").textContent = "发布建议 · " + ({
    hold: "暂停常规发布", proceed: "可继续评估发布", insufficient_data: "当前数据不足"
  })[status.release];
  lines("incidents", [`平均确认 ${seconds(incidents.mean_ack_seconds)} · 平均恢复 ${seconds(incidents.mean_restore_seconds)}`]);
  if (!incidents.incidents.length) el("incidents").append(node("p", "当前服务暂无事故。"));
  for (const incident of incidents.incidents) renderIncident(el("incidents"), incident, service);
  lines("delivery", [`近 30 天发布 ${count(delivery.deployments)} 次 · 每周 ${decimal(delivery.per_week, 1)} 次 · 失败率 ${percent(delivery.change_failure_rate)}`,
    `平均交付前置 ${seconds(delivery.lead_seconds)} · 失败部署恢复 ${seconds(delivery.failure_recovery_seconds)}`,
    ...delivery.events.map(item => `${time(item.ts)} · ${item.version} · ${item.failed ? "失败" : "未报告失败"}`)]);
  if (!delivery.events.length) el("delivery").append(node("p", "近 30 天暂无部署记录。"));
  if (canWrite) {
    for (const deployment of delivery.events) renderDeployment(el("delivery"), deployment, service);
  }
  const selected = runs.runs.find(run => run.id === incidentReference);
  showEvidence(selected?.result || diagnosis);
  el("runs").replaceChildren(...runs.runs.map(run => {
    const item = node("li", "");
    const button = node("button", `${time(run.ts)} · ${run.actor} · ${run.execution_mode || "模式未记录"} / ${run.status || "状态未记录"} · ${run.result.incident || "服务诊断"}`);
    button.type = "button";
    button.addEventListener("click", () => {
      incidentReference = run.id;
      showEvidence(run.result);
    });
    item.append(button);
    return item;
  }));
  if (!runs.runs.length) lines("runs", ["暂无执行记录。"], "li");
}

function showEvidence(diagnosis) {
  lines("evidence", (diagnosis.evidence || []).filter(item => inRecordWindow(item.ts)).map(item =>
    `${time(item.ts)} · ${item.service} · ${item.summary || item.version} · ${item.reference || item.event_id}`), "li");
  if (!(diagnosis.evidence || []).some(item => inRecordWindow(item.ts))) lines("evidence", ["当前时间窗口暂无诊断证据。"], "li");
}

function renderDeployment(container, deployment, service) {
  const details = document.createElement("details");
  details.append(node("summary", "补录失败结果 · " + deployment.version));
  const form = document.createElement("form");
  const label = node("label", "恢复时长（秒，可留空）");
  const input = document.createElement("input");
  input.type = "number";
  input.min = "0";
  input.max = "31536000";
  input.step = "any";
  input.name = "recovery_seconds";
  if (deployment.recovery_seconds != null) {
    input.value = deployment.recovery_seconds;
    input.readOnly = true;
  }
  label.append(input);
  form.append(label, node("button", "保存失败结果"));
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    const payload = {service, source: deployment.source, event_id: deployment.event_id};
    if (input.value !== "") payload.recovery_seconds = Number(input.value);
    await mutate("deployment:" + service + ":" + deployment.event_id,
      form.querySelectorAll("input,button"), async () => {
        await request("deployment_outcome", payload);
        message("发布失败结果已保存。");
        if (el("services").value === service) await render();
      });
  });
  details.append(form);
  container.append(details);
}

async function runDiagnostics(ref, trigger = el("diagnose")) {
  let service;
  try { service = currentService(); } catch (error) { failed(error); return; }
  await mutate("diagnose:" + service, [trigger, el("diagnose")], async () => {
    const run = await request("run", {service, ref, playbook: "collect_diagnostics"});
    if (el("services").value !== service) return;
    incidentReference = run.id;
    message(`诊断返回：${run.execution_mode === "read_only" ? "只读" : "未知模式"} · ${run.status === "completed" ? "已完成" : run.status || "状态未知"}`);
    await render();
  });
}

el("services").addEventListener("change", () => {
  incidentReference = null;
  fillEditor();
  renderReview();
  render().catch(failed);
});
const utcMonth = new Date().toISOString().slice(0, 7);
el("review-month").value = utcMonth;
el("review-month").max = utcMonth;
el("review-month").addEventListener("change", renderReview);
el("review-panel").addEventListener("toggle", renderReview);
el("new-service").addEventListener("click", () => {
  const form = el("service-form");
  form.reset();
  form.elements.service.readOnly = false;
  fillConfiguration();
  form.elements.service.focus();
});
el("refresh").addEventListener("click", async () => {
  const button = el("refresh");
  if (button.disabled) return;
  button.disabled = true;
  message("正在刷新…");
  try {
    await loadServices(el("services").value);
    if (directory.length) message("数据已刷新。");
  } catch (error) { clearPanels("数据加载失败，请刷新重试。"); failed(error); }
  finally { button.disabled = false; }
});
el("diagnose").addEventListener("click", () => runDiagnostics());
el("service-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.target;
  if (!form.reportValidity()) return;
  const payload = Object.fromEntries(new FormData(form));
  try { Object.assign(payload, readConfiguration()); } catch (error) { failed(error); return; }
  for (const key of numeric) payload[key] = Number(payload[key]);
  payload.dependencies = payload.dependencies.split(",").map(item => item.trim()).filter(Boolean);
  if (payload.dependencies.includes(payload.service)) return failed(new Error("服务不能依赖自身。"));
  await mutate("service-save", form.querySelectorAll("input,button"), async () => {
    await request("services", payload);
    message("服务已保存。");
    await loadServices(payload.service);
  });
});
el("deployment-form").elements.ts.value = localDatetime(Date.now());
el("deployment-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.target;
  if (!form.reportValidity()) return;
  const payload = Object.fromEntries(new FormData(form));
  try { payload.service = currentService(); } catch (error) { failed(error); return; }
  payload.ts = new Date(payload.ts).getTime() / 1000;
  if (!Number.isFinite(payload.ts) || payload.ts > Date.now() / 1000) {
    return failed(new Error("部署时间应为当前或过去时间。"));
  }
  payload.failed = payload.failed === "true";
  for (const field of ["lead_seconds", "recovery_seconds"]) {
    if (payload[field] === "") delete payload[field];
    else payload[field] = Number(payload[field]);
  }
  if (!payload.failed && payload.recovery_seconds != null) {
    return failed(new Error("恢复时长仅适用于失败部署。"));
  }
  await mutate("deployment-save", form.querySelectorAll("input,select,button"), async () => {
    await request("deployment", payload);
    message("外部发布事件已导入；未执行部署，也未作准入许可。");
    form.reset();
    form.elements.ts.value = localDatetime(Date.now());
    if (el("services").value === payload.service) await render();
  });
});

(async () => {
  if (locationParams.get("embedded")) document.querySelector("header").hidden = true;
  const account = await request("me", null, "/api/");
  canWrite = (account.perms || []).some(perm => ["*", "ext:*", "ext:admin"].includes(perm));
  el("access").textContent = canWrite ? "可维护服务与事故" : "只读访问";
  el("gate-editor").hidden = !canWrite;
  el("service-editor").hidden = !canWrite;
  el("diagnose").hidden = !canWrite;
  clearPanels("正在加载…");
  await loadServices();
})().catch(error => {
  clearPanels("数据加载失败。");
  el("diagnose").hidden = true;
  failed(error);
});

el("gate-form").addEventListener("submit", async event => {
  event.preventDefault(); const form = event.target;
  if (!form.reportValidity()) return;
  const payload = Object.fromEntries(new FormData(form));
  try { payload.service = currentService(); } catch (error) { failed(error); return; }
  await mutate("gate-check", form.querySelectorAll("input,button"), async () => {
    const check = await request("deployment_check", payload);
    message(`仅准入评估：${check.allowed ? "允许" : "拒绝"} · ${check.reasons.join("；") || "预算满足"}；未执行部署。`);
    if (el("services").value === payload.service) await render();
  });
});

for (const kind of Object.keys(configurationFields)) el("add-" + kind).addEventListener("click", () => configurationRow(kind));

el("service-search").addEventListener("input", () => {
  const selected = el("services").value;
  selectDirectory(selected); incidentReference = null;
  renderReview(); render().catch(failed);
});
el("record-window").addEventListener("change", () => { incidentReference = null; render().catch(failed); });
