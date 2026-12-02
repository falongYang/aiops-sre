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

async function request(path, payload, apiBase = base) {
  const url = new URL(apiBase + path, location.origin);
  if (shareCode) url.searchParams.set("sharecode", shareCode);
  const response = await fetch(url, payload ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
  } : {});
  if (response.status === 401) throw new Error("请先登录统一门户。");
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "请求失败");
  return body;
}

const percent = value => value == null ? "—" : value.toFixed(3) + "%";
const time = value => new Date(value * 1000).toLocaleString();
const seconds = value => value == null ? "—" : value.toFixed(1) + " 秒";
function node(tag, text) {
  const item = document.createElement(tag);
  item.textContent = text;
  return item;
}
function lines(id, values, tag = "p") {
  el(id).replaceChildren(...values.map(value => node(tag, value)));
}
function failed(error) { el("message").textContent = error.message; }

function fillEditor() {
  const service = directory.find(item => item.code === el("services").value);
  const form = el("service-form");
  form.reset();
  if (!service) return;
  for (const field of form.querySelectorAll("input")) {
    const value = field.name === "service" ? service.code : service[field.name];
    field.value = Array.isArray(value) ? value.join(",") : (value ?? field.defaultValue);
  }
}

async function loadServices(selected) {
  ({services: directory} = await request("services"));
  el("services").replaceChildren(...directory.map(service => new Option(service.name, service.code)));
  if (directory.some(service => service.code === selected)) el("services").value = selected;
  el("diagnose").disabled = !directory.length;
  fillEditor();
  renderReview();
  if (!directory.length) failed(new Error("当前租户尚未登记服务。"));
  await render();
}

function renderIncident(container, incident, service) {
  const article = document.createElement("article");
  article.append(node("strong", `${incident.name} · ${states[incident.state]}`));
  const timeline = document.createElement("ul");
  for (const event of incident.timeline) {
    timeline.append(node("li", `${time(event.ts)} · ${states[event.state]} · ${event.actor} ${event.note || ""}`));
  }
  for (const notification of incident.notifications) {
    timeline.append(node("li", `${time(notification.ts)} · ${notification.route} · ${notification.result}`));
  }
  article.append(timeline);
  const followup = incident.actions[0];
  if (followup) {
    article.append(node("p", `${followup.action} · ${followup.owner} · ${time(followup.due)} · ${followup.completed_at ? "已完成" : "待完成"}`));
  }
  if (canWrite) {
    const next = {open: "acknowledged", acknowledged: "resolved", resolved: "closed"}[incident.state];
    const completing = !next && followup && !followup.completed_at;
    if (next || completing) {
      const form = document.createElement("form");
      const fields = next === "closed" ? [["note", "复盘说明"], ["owner", "责任人"],
        ["action", "整改行动"], ["due", "截止时间"]] : [["note", "处理说明"]];
      for (const [name, text] of fields) {
        const label = node("label", text);
        const input = document.createElement("input");
        input.name = name;
        input.required = true;
        input.maxLength = 240;
        if (name === "due") input.type = "datetime-local";
        label.append(input);
        form.append(label);
      }
      const submit = node("button", completing ? "完成行动项" : states[next]);
      form.append(submit);
      form.addEventListener("submit", async event => {
        event.preventDefault();
        submit.disabled = true;
        try {
          const payload = Object.fromEntries(new FormData(form));
          if (payload.due) payload.due = new Date(payload.due).getTime() / 1000;
          await request(completing ? "action_complete" : "incident",
            {...payload, service, ref: incident.ref, state: next});
          el("message").textContent = "已保存。";
          await render();
          renderReview();
        } catch (error) { failed(error); }
        finally { submit.disabled = false; }
      });
      article.append(form);
    }
    const button = node("button", "围绕此事故诊断");
    button.type = "button";
    button.addEventListener("click", () => runDiagnostics(incident.ref));
    article.append(button);
  }
  container.append(article);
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
      report.month + "（UTC） · 按当前 SLO 目标复算",
      ...Object.entries(slos).map(([key, slo]) =>
        `${names[key]} · 实测 ${percent(slo.actual)} · 目标 ${percent(slo.target)} · ${slo.total} 个事件 · 坏事件 ${slo.bad} / 预算 ${slo.budget_events.toFixed(2)}`),
      `当月开启 ${incidents.opened} 起事故 · 已恢复 ${incidents.restored} 起 · 平均确认 ${seconds(incidents.mean_ack_seconds)} · 平均恢复 ${seconds(incidents.mean_restore_seconds)}`,
      `发布 ${delivery.deployments} 次 · 变更失败率 ${percent(delivery.change_failure_rate)} · 失败部署恢复 ${seconds(delivery.failure_recovery_seconds)}`,
      `期末待办 ${incidents.pending} 项 · 逾期 ${incidents.overdue} 项`
    ]);
    lines("review-actions", incidents.pending_actions.map(item =>
      `${item.overdue ? "逾期 · " : ""}${item.action} · ${item.owner} · ${time(item.due)} · ${item.incident}`), "li");
  } catch (error) {
    if (el("services").value === service && el("review-month").value === month) {
      el("review-summary").textContent = error.message;
    }
  }
}

async function render() {
  const service = el("services").value;
  if (!service) return;
  const query = "?service=" + encodeURIComponent(service);
  const [status, incidents, delivery, diagnosis, runs] = await Promise.all(
    ["status", "incidents", "delivery", "diagnosis", "runs"].map(path => request(path + query))
  );
  if (el("services").value !== service) return;
  const slos = [];
  for (const [key, slo] of Object.entries(status.slos)) {
    slos.push(`${names[key]} · 目标 ${percent(slo.target)} · 实测 ${percent(slo.actual)} · 预算剩余 ${percent(slo.remaining)} · ${{fresh:"最新", stale:"过期", insufficient:"不足"}[slo.quality]}`);
    slos.push(`坏事件 ${slo.bad_events} / 预算 ${slo.budget_events.toFixed(2)} · 燃尽 ${Object.entries(slo.windows).map(([window, data]) => window + " " + (data.burn?.toFixed(2) ?? "—")).join(" / ")}`);
    slos.push("日窗口达标率 " + slo.daily.map(day => percent(day.actual)).join(" / "));
  }
  lines("slos", slos);
  el("release").textContent = "发布建议 · " + ({
    hold: "暂停常规发布", proceed: "可继续评估发布", insufficient_data: "当前数据不足"
  })[status.release];
  lines("incidents", [`平均确认 ${seconds(incidents.mean_ack_seconds)} · 平均恢复 ${seconds(incidents.mean_restore_seconds)}`]);
  for (const incident of incidents.incidents) renderIncident(el("incidents"), incident, service);
  lines("delivery", [`近 30 天发布 ${delivery.deployments} 次 · 每周 ${delivery.per_week.toFixed(1)} 次 · 失败率 ${percent(delivery.change_failure_rate)}`,
    `平均交付前置 ${seconds(delivery.lead_seconds)} · 失败部署恢复 ${seconds(delivery.failure_recovery_seconds)}`,
    ...delivery.events.map(item => `${time(item.ts)} · ${item.version} · ${item.failed ? "失败" : "未报告失败"}`)]);
  const selected = runs.runs.find(run => run.id === incidentReference);
  showEvidence(selected?.result || diagnosis);
  el("runs").replaceChildren(...runs.runs.map(run => {
    const item = node("li", "");
    const button = node("button", `${time(run.ts)} · ${run.actor} · ${run.result.incident || "服务诊断"}`);
    button.type = "button";
    button.addEventListener("click", () => {
      incidentReference = run.id;
      showEvidence(run.result);
    });
    item.append(button);
    return item;
  }));
}

function showEvidence(diagnosis) {
  lines("evidence", diagnosis.evidence.map(item =>
    `${time(item.ts)} · ${item.service} · ${item.summary || item.version} · ${item.reference || item.event_id}`), "li");
}

async function runDiagnostics(ref) {
  try {
    const service = el("services").value;
    if (!service) return;
    const run = await request("run", {service, ref, playbook: "collect_diagnostics"});
    if (el("services").value !== service) return;
    incidentReference = run.id;
    el("message").textContent = "只读诊断已执行，结果已留存。";
    await render();
  } catch (error) { failed(error); }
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
el("new-service").addEventListener("click", () => el("service-form").reset());
el("diagnose").addEventListener("click", () => runDiagnostics());
el("service-form").addEventListener("submit", async event => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(event.target));
  for (const key of numeric) payload[key] = Number(payload[key]);
  payload.dependencies = payload.dependencies.split(",").map(item => item.trim()).filter(Boolean);
  try {
    await request("services", payload);
    el("message").textContent = "服务已保存。";
    await loadServices(payload.service);
  } catch (error) { failed(error); }
});

(async () => {
  if (locationParams.get("embedded")) document.querySelector("header").hidden = true;
  const account = await request("me", null, "/api/");
  canWrite = (account.perms || []).some(perm => ["*", "ext:*", "ext:admin"].includes(perm));
  el("service-editor").hidden = !canWrite;
  el("diagnose").hidden = !canWrite;
  await loadServices();
})().catch(failed);
