// Stage 34 — 知识库推荐 JSDOM 验证：mock w.fetch + w.eval + tick 延时断言。
// 断言真实渲染、空态 unknown、error 态、后续动作只引用不执行、过期请求隔离。
const { JSDOM } = require("jsdom");
const fs = require("fs");
const assert = require("assert");

const dom = new JSDOM(fs.readFileSync("code/web/sre-pilot.html", "utf8"), {
  url: "http://localhost", runScripts: "outside-only",
});
const w = dom.window;
const d = w.document;
// lead 完成中心接线后这些容器会在 HTML 中；此处幂等注入以独立验证本模块。
for (const id of ["knowledge-state", "knowledge-list", "knowledge-empty",
                  "knowledge-sources", "knowledge-service", "knowledge-reason",
                  "knowledge-refresh", "knowledge-sources-refresh"]) {
  if (!d.getElementById(id)) {
    const n = d.createElement(id === "knowledge-service" ? "input" :
                              id === "knowledge-reason" ? "textarea" : "div");
    n.id = id; d.body.appendChild(n);
  }
}
const tick = () => new Promise(r => setTimeout(r, 10));

const recorded = {
  status: "recorded", count: 1,
  recommendations: [{
    type: "runbook", title: "安全重启",
    evidence: { kind: "runbook", id: "restart", version: 1, tenant: "hq",
                reference: "runbook:restart@1" },
    similarity: { total: 0.8, service: 1, term: 0.666667 },
    detail: "checkout config drift 恢复",
    follow_up: { action: "runbook_dry_run", execution_mode: "dry_run", api: "/api/ext/sre/pilot/runbook_dry_run" },
  }],
};
const empty = { status: "unknown", count: 0, recommendations: [] };

async function main() {
  w.fetch = async () => ({ ok: true, status: 200, json: async () => recorded });
  w.eval(fs.readFileSync("code/web/sre-knowledge.js", "utf8"));
  await w.refreshSREKnowledge();
  await tick();
  assert.match(d.getElementById("knowledge-state").textContent, /已读取真实来源/);
  const list = d.getElementById("knowledge-list").textContent;
  assert.match(list, /安全重启/);
  assert.match(list, /runbook:restart@1/);
  assert.match(list, /相似度：0\.800/);
  assert.match(list, /仅引用，未执行/);
  assert.match(list, /未自动执行，无外部副作用/);

  await w.refreshSREKnowledgeSources();
  await tick();
  w.fetch = async () => ({ ok: true, status: 200, json: async () =>
    ({ status: "unknown", runbooks: 0, postmortems: 0 }) });
  await w.refreshSREKnowledgeSources();
  await tick();
  assert.match(d.getElementById("knowledge-sources").textContent, /unknown（无来源）/);

  // Empty / unknown state: explicit, never fabricates.
  w.fetch = async () => ({ ok: true, status: 200, json: async () => empty });
  await w.refreshSREKnowledge();
  await tick();
  assert.match(d.getElementById("knowledge-state").textContent, /无匹配 \/ unknown/);
  assert.match(d.getElementById("knowledge-empty").textContent, /不臆造推荐/);
  assert.match(d.getElementById("knowledge-list").textContent, /无匹配推荐/);

  // 403 error state.
  w.fetch = async () => ({ ok: false, status: 403, json: async () => ({}) });
  await w.refreshSREKnowledge();
  await tick();
  assert.match(d.getElementById("knowledge-state").textContent, /无读取权限/);
  assert.match(d.getElementById("knowledge-empty").textContent, /不推断无推荐/);

  // Stale-request isolation: slow earlier response must not overwrite newer one.
  let resolveSlow;
  w.fetch = () => new Promise(r => { resolveSlow = r; });
  const stale = w.refreshSREKnowledge();
  w.fetch = async () => ({ ok: true, status: 200, json: async () => recorded });
  await w.refreshSREKnowledge();
  await tick();
  if (resolveSlow) resolveSlow({ ok: true, status: 200, json: async () => empty });
  await stale;
  await tick();
  assert.match(d.getElementById("knowledge-list").textContent, /安全重启/);

  console.log("PASS: stage34-knowledge JSDOM verification");
  w.close();
}

main().catch(error => { console.error(error); process.exitCode = 1; w.close(); });
