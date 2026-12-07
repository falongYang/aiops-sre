// Stage 22 — Toil 前端 JSDOM 验证。
// 加载 sre-pilot.html（若尚未接线 Toil 容器则注入），mock fetch 返回 toil_summary，
// w.eval(sre-toil.js) 后断言 DOM：人工/实测分离、估算标注非事实、分母口径、
// 空数据 unknown、403 处理、过期请求隔离。真实浏览器/ production 不涉及。
const { JSDOM } = require("jsdom");
const fs = require("fs");
const assert = require("assert");

const dom = new JSDOM(fs.readFileSync("code/web/sre-pilot.html", "utf8"), {
  url: "http://localhost", runScripts: "outside-only",
});
const w = dom.window;
const d = w.document;
// lead 完成中心接线后这些容器会在 HTML 中；此处幂等注入以独立验证本模块。
for (const id of ["toil-state", "toil-manual", "toil-measured", "toil-automation",
                  "toil-trend", "toil-responsibility"]) {
  if (!d.getElementById(id)) {
    const n = d.createElement("div"); n.id = id; d.body.appendChild(n);
  }
}
const tick = () => new Promise(r => setTimeout(r, 10));

const recorded = {
  status: "recorded",
  manual_hours: 1.5,
  measured_hours: 2.0,
  automation_measured_saved_hours: 0.72,
  automation_estimated_saved_hours: 2.0,
  estimate_label: "估算（非节省事实）",
  estimate_is_fact: false,
  remediation_trend: { status: "recorded", buckets: [
    { index: 1, completed: 2, week_seconds: 604800 },
  ] },
  responsibility: { status: "recorded", open: 3, overdue: 1, items: [] },
};
const unknown = {
  status: "unknown",
  manual_hours: null, measured_hours: null,
  automation_measured_saved_hours: null, automation_estimated_saved_hours: null,
  estimate_label: "估算（非节省事实）", estimate_is_fact: false,
  remediation_trend: { status: "unknown", buckets: [] },
  responsibility: { status: "unknown", open: null, overdue: null, items: [] },
};

async function main() {
  w.fetch = async () => ({ ok: true, status: 200, json: async () => recorded });
  w.eval(fs.readFileSync("code/web/sre-toil.js", "utf8"));
  await w.refreshSREToil();
  await tick();
  assert.match(d.getElementById("toil-manual").textContent, /人工录入工时：1\.50 小时/);
  assert.match(d.getElementById("toil-measured").textContent, /实测工时：2\.00 小时/);
  assert.match(d.getElementById("toil-automation").textContent, /自动化实测节省：0\.72 小时/);
  assert.match(d.getElementById("toil-automation").textContent, /估算（非节省事实）/);
  assert.match(d.getElementById("toil-automation").textContent, /不计入实测节省/);
  assert.match(d.getElementById("toil-trend").textContent, /统计口径：每7天/);
  assert.match(d.getElementById("toil-trend").textContent, /第1周：2项完成/);
  assert.match(d.getElementById("toil-responsibility").textContent, /逾期 1 项/);

  // Empty / unknown state: explicit, never implies zero savings.
  w.fetch = async () => ({ ok: true, status: 200, json: async () => unknown });
  await w.refreshSREToil();
  await tick();
  assert.match(d.getElementById("toil-manual").textContent, /未知/);
  assert.match(d.getElementById("toil-measured").textContent, /未知/);
  assert.match(d.getElementById("toil-automation").textContent, /不代表节省为零/);
  assert.match(d.getElementById("toil-trend").textContent, /不臆造趋势/);
  assert.match(d.getElementById("toil-state").textContent, /无数据（unknown）/);

  // 403: graceful, no fabricated zeros.
  w.fetch = async () => ({ ok: false, status: 403, json: async () => ({}) });
  await w.refreshSREToil();
  await tick();
  assert.match(d.getElementById("toil-state").textContent, /无读取权限/);
  assert.match(d.getElementById("toil-automation").textContent, /未知/);

  // Stale-request isolation: a slow earlier response must not overwrite a newer one.
  let resolveSlow;
  w.fetch = () => new Promise(r => { resolveSlow = r; });
  const stale = w.refreshSREToil();
  w.fetch = async () => ({ ok: true, status: 200, json: async () => recorded });
  await w.refreshSREToil();
  await tick();
  if (resolveSlow) resolveSlow({ ok: true, status: 200, json: async () => unknown });
  await stale;
  await tick();
  assert.match(d.getElementById("toil-manual").textContent, /人工录入工时：1\.50 小时/);

  console.log("PASS: stage22-toil JSDOM verification");
  w.close();
}

main().catch(error => { console.error(error); process.exitCode = 1; w.close(); });
