"use strict";
const el = id => document.getElementById(id);
const base = "/api/ext/sre/pilot/";
const names = { availability: "可用性", latency: "延迟" };
const states = { open: "待确认", acknowledged: "处理中", resolved: "已恢复", closed: "已关闭" };
async function request(path, payload) {
  const response = await fetch(base + path, payload ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
  } : {});
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "请求失败");
  return body;
}
const percent = value => value == null ? "数据不足" : value.toFixed(3) + "%";
function lines(id, values, tag = "p") {
  el(id).replaceChildren(...values.map(value => {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
  }));
}
async function render() {
  const service = el("services").value;
  if (!service) return;
  const query = "?service=" + encodeURIComponent(service);
  const [status, incidents, delivery, diagnosis] = await Promise.all(
    ["status", "incidents", "delivery", "diagnosis"].map(path => request(path + query))
  );
  if (el("services").value !== service) return;
  lines("slos", Object.entries(status.slos).map(([key, slo]) =>
    `${names[key]}　目标 ${percent(slo.target)}　实测 ${percent(slo.actual)}　预算剩余 ${percent(slo.remaining)}　样本 ${slo.total}`));
  el("release").textContent = "发布建议 · " + ({
    hold: "暂停常规发布", proceed: "可继续评估发布", insufficient_data: "当前数据不足"
  })[status.release];
  lines("incidents", incidents.incidents.map(incident =>
    `${incident.ref}　${states[incident.state]}　通知记录 ${incident.notifications.length}`));
  lines("delivery", [`近 30 天发布 ${delivery.deployments} 次　变更失败率 ${percent(delivery.change_failure_rate)}`]);
  lines("evidence", diagnosis.evidence.map(item =>
    `${new Date(item.ts * 1000).toLocaleString()}　${item.summary || item.version}　${item.reference || item.event_id}`), "li");
}
function failed(error) { el("message").textContent = error.message; }
el("services").addEventListener("change", () => render().catch(failed));
el("diagnose").addEventListener("click", async () => {
  try {
    const service = el("services").value;
    if (!service) return;
    await request("run", {service, playbook: "collect_diagnostics"});
    el("message").textContent = "只读诊断已执行，结果已留存。";
    await render();
  } catch (error) { failed(error); }
});
request("services").then(async ({services}) => {
  for (const service of services) el("services").add(new Option(service.name, service.code));
  el("diagnose").disabled = !services.length;
  if (!services.length) el("message").textContent = "当前租户尚未登记试点服务。";
  await render();
}).catch(failed);
