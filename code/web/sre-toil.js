"use strict";
(() => {
  const el = id => document.getElementById(id);
  const node = (tag, text) => { const n = document.createElement(tag); n.textContent = text; return n; };
  const text = (id, value) => { const target = el(id); if (target) target.textContent = value; };
  const UNKNOWN = "未知";
  let sequence = 0;

  // 统一统计口径：每 7 天。估算永不作为节省事实。
  const DENOM = "统计口径：每7天";
  const ESTIMATE = "估算（非节省事实）";

  function hours(value) {
    return typeof value === "number" && Number.isFinite(value)
      ? value.toFixed(2) + " 小时" : UNKNOWN;
  }

  function rate(value) {
    return typeof value === "number" && Number.isFinite(value)
      ? value.toFixed(2) + " 次/周" : UNKNOWN;
  }

  async function api(path) {
    const url = new URL("/api/ext/sre/pilot/" + path, location.origin);
    const share = new URLSearchParams(location.search).get("sharecode");
    if (share) url.searchParams.set("sharecode", share);
    const r = await fetch(url);
    if (!r.ok) throw Error(r.status === 403 ? "无读取权限" : r.status === 401 ? "请先登录" : "读取失败（" + r.status + "）");
    return r.json();
  }

  function renderSummary(data) {
    const stamp = sequence; // stale isolation guard for future async extensions
    void stamp;
    // Manual vs measured: separate figures, never merged.
    text("toil-manual", "人工录入工时：" + hours(data.manual_hours));
    text("toil-measured", "实测工时：" + hours(data.measured_hours));

    const measuredSaved = data.automation_measured_saved_hours;
    const estimatedSaved = data.automation_estimated_saved_hours;
    let auto = "自动化实测节省：" + hours(measuredSaved);
    if (typeof estimatedSaved === "number" && Number.isFinite(estimatedSaved)) {
      auto += " · " + ESTIMATE + "：" + hours(estimatedSaved) + "（明确不计入实测节省）";
    } else {
      auto += " · " + ESTIMATE + "：" + UNKNOWN + "（无估算数据，不代表节省为零）";
    }
    text("toil-automation", auto);

    // Remediation trend: real buckets or explicit unknown.
    const trend = data.remediation_trend || {};
    if (trend.status === "recorded" && Array.isArray(trend.buckets)) {
      const parts = trend.buckets.map(b => "第" + b.index + "周：" + b.completed + "项完成");
      text("toil-trend", "整改趋势：" + (parts.join("；") || "无已完成项") + " · " + DENOM);
    } else {
      text("toil-trend", "整改趋势：" + UNKNOWN + "（无真实完成记录，不臆造趋势） · " + DENOM);
    }

    // Responsibility: open / overdue, explicit unknown.
    const resp = data.responsibility || {};
    if (resp.status === "recorded") {
      text("toil-responsibility", "责任追踪：未完成 " + (resp.open ?? UNKNOWN) +
        " 项 · 逾期 " + (resp.overdue ?? UNKNOWN) + " 项");
    } else {
      text("toil-responsibility", "责任追踪：" + UNKNOWN + "（无真实整改记录）");
    }
  }

  function clearAll() {
    for (const id of ["toil-manual", "toil-measured", "toil-automation", "toil-trend", "toil-responsibility"]) {
      text(id, UNKNOWN);
    }
  }

  async function refresh() {
    const stamp = ++sequence;
    const windowDays = 30;
    clearAll();
    text("toil-state", "正在读取…");
    try {
      const data = await api("toil_summary?" + new URLSearchParams({ window_days: String(windowDays) }));
      if (stamp !== sequence) return; // stale response isolation
      if (!data || typeof data !== "object") throw Error("响应不完整");
      renderSummary(data);
      const status = data.status === "recorded" ? "已读取真实记录" : "无数据（unknown）";
      text("toil-state", status + " · " + DENOM + " · " + new Date().toISOString());
    } catch (error) {
      if (stamp !== sequence) return;
      clearAll();
      text("toil-state", error.message + " · " + UNKNOWN + "，不推断无 Toil 或无节省");
    }
  }

  window.refreshSREToil = refresh;
  if (el("toil-refresh")) el("toil-refresh").addEventListener("click", refresh);
})();
