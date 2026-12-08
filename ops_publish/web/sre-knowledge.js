"use strict";
(() => {
  const el = id => document.getElementById(id);
  const node = (tag, text) => { const n = document.createElement(tag); n.textContent = text; return n; };
  const text = (id, value) => { const target = el(id); if (target) target.textContent = value; };
  const UNKNOWN = "未知";
  let sequence = 0;

  async function api(action, params) {
    const url = new URL("/api/ext/sre/pilot/" + action, location.origin);
    const share = new URLSearchParams(location.search).get("sharecode");
    if (share) url.searchParams.set("sharecode", share);
    for (const [key, value] of Object.entries(params || {})) {
      if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, value);
    }
    const r = await fetch(url);
    if (!r.ok) throw Error(r.status === 403 ? "无读取权限" : r.status === 401 ? "请先登录" : "读取失败（" + r.status + "）");
    return r.json();
  }

  function renderList(data) {
    const list = el("knowledge-list");
    if (!list) return;
    list.replaceChildren();
    const recs = Array.isArray(data.recommendations) ? data.recommendations : [];
    if (!recs.length) {
      list.append(node("p", "无匹配推荐：来源不足或检索无结果，状态未知（不臆造）。"));
      return;
    }
    for (const rec of recs) {
      const card = node("div", "");
      const ev = rec.evidence || {};
      card.append(node("h4", (rec.title || "推荐") + " · " + (ev.kind || UNKNOWN)));
      const sim = rec.similarity || {};
      card.append(node("p", "相似度：" + (typeof sim.total === "number" ? sim.total.toFixed(3) : UNKNOWN) +
        " · 服务 " + (sim.service ?? UNKNOWN) + " · 词元 " + (sim.term ?? UNKNOWN)));
      let evidence = ev.reference || [ev.kind, ev.id, ev.version].filter(Boolean).join(":");
      if (!evidence) evidence = UNKNOWN;
      card.append(node("p", "依据（仅引用，未执行）：" + evidence + " · 租户 " + (ev.tenant || UNKNOWN)));
      if (rec.follow_up && rec.follow_up.api) {
        card.append(node("p", "后续动作：" + rec.follow_up.action + " · " + rec.follow_up.execution_mode +
          " · 仅引用，未自动执行，无外部副作用"));
      }
      if (rec.detail) card.append(node("p", rec.detail));
      list.append(card);
    }
  }

  async function refresh() {
    const stamp = ++sequence;
    text("knowledge-state", "正在读取…");
    const list = el("knowledge-list");
    if (list) list.replaceChildren();
    text("knowledge-empty", "");
    const service = el("knowledge-service") ? el("knowledge-service").value.trim() : "";
    const reason = el("knowledge-reason") ? el("knowledge-reason").value.trim() : "";
    try {
      const data = await api("knowledge_recommend", { service: service, reason: reason });
      if (stamp !== sequence) return; // stale response isolation
      if (!data || typeof data !== "object") throw Error("响应不完整");
      renderList(data);
      if (data.status === "recorded") {
        text("knowledge-state", "已读取真实来源 · 命中 " + (data.count ?? UNKNOWN) + " 条 · " +
          new Date().toISOString());
      } else {
        text("knowledge-state", "无匹配 / unknown · 不臆造推荐");
        text("knowledge-empty", "无匹配或来源不足：返回空列表，状态 unknown，不臆造推荐，绝不生成新事实。");
      }
    } catch (error) {
      if (stamp !== sequence) return;
      if (list) list.replaceChildren();
      text("knowledge-state", error.message + " · 状态未知，不推断无推荐");
      text("knowledge-empty", "读取失败或权限不足；不推断无推荐、不臆造事实。");
    }
  }

  async function refreshSources() {
    const stamp = ++sequence;
    text("knowledge-sources", "正在读取…");
    try {
      const data = await api("knowledge_sources", {});
      if (stamp !== sequence) return;
      text("knowledge-sources", "来源统计：" + (data.status === "recorded" ?
        "runbook " + data.runbooks + " · 复盘 " + data.postmortems : "unknown（无来源）"));
    } catch (error) {
      if (stamp !== sequence) return;
      text("knowledge-sources", error.message + " · 来源状态未知");
    }
  }

  window.refreshSREKnowledge = refresh;
  window.refreshSREKnowledgeSources = refreshSources;
  if (el("knowledge-refresh")) el("knowledge-refresh").addEventListener("click", refresh);
  if (el("knowledge-sources-refresh")) el("knowledge-sources-refresh").addEventListener("click", refreshSources);
})();
