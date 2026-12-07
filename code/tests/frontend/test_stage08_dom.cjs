"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { JSDOM, VirtualConsole } = require("jsdom");
const root = path.resolve(__dirname, "../../..");
const fixtureText = fs.readFileSync(path.join(__dirname, "stage08-api-fixture.json"), "utf8");
const fixture = JSON.parse(fixtureText);
const html = fs.readFileSync(path.join(root, "code/web/sre-pilot.html"), "utf8");
const script = fs.readFileSync(path.join(root, "code/web/sre-pilot.js"), "utf8");
const pause = () => new Promise(resolve => setTimeout(resolve, 5));

async function renderScenario(name, mutate) {
  const scenario = structuredClone(fixture.scenarios[name]);
  if (mutate) mutate(scenario.responses);
  const errors = [], calls = [];
  const console = new VirtualConsole();
  console.on("jsdomError", error => errors.push(error.message));
  const dom = new JSDOM(html, { url: "http://fixture.invalid/static/sre-pilot.html", runScripts: "outside-only", virtualConsole: console });
  const w = dom.window, d = w.document;
  try {
    w.fetch = async (url, options) => {
      const endpoint = new URL(url).pathname.split("/").pop();
      calls.push({ endpoint, method: options?.method || "GET" });
      const response = endpoint === "me" ? fixture.account : scenario.responses[endpoint];
      assert.ok(response, "unrecorded request: " + endpoint);
      return { status: 200, ok: true, json: async () => structuredClone(response) };
    };
    // Test access is appended in the same strict-script lexical scope.
    w.eval(script + "\nwindow.__sreTest = { render, renderReview };\n");
    for (let i = 0; i < 100 && !d.querySelector("#slos").textContent.includes("预算"); i++) await pause();
    await w.__sreTest.render();
    d.querySelector("#review-month").value = scenario.month;
    d.querySelector("#review-panel").open = true;
    await pause(); // Drain the real details/toggle event before closing DOM.
    await w.__sreTest.renderReview();
    await pause();
    assert.deepEqual(errors, []);
    assert.ok(calls.every(call => call.method === "GET"), "rendering must not mutate API state");
    return { status: d.querySelector("#slos").textContent, review: d.querySelector("#review-summary").textContent,
             delivery: d.querySelector("#delivery").textContent,
             injected: d.querySelector("#review-summary").querySelector("img,script") !== null,
             message: d.querySelector("#message").textContent, calls };
  } finally {
    d.querySelector("#review-panel").removeEventListener("toggle", w.__sreTest?.renderReview);
    w.close();
  }
}

async function main() {
  const tests = [];
  for (const name of process.argv.includes("--null-only") ? ["mixed_unknown"] : Object.keys(fixture.scenarios)) {
    const result = await renderScenario(name);
    assert.doesNotMatch(result.status + result.review, /NaN|Infinity|toFixed|Cannot read|undefined/);
    assert.doesNotMatch(result.review, /按当前\s*SLO\s*目标复算/);
    assert.match(result.review, /事件时间|历史版本/);
    if (name === "mixed_unknown") {
      assert.match(result.status, /预算 未知/);
      assert.match(result.review, /预算 未知/);
      assert.match(result.review, /历史目标未知/);
      assert.match(result.review, /目标版本 v1/);
      assert.match(result.review, /目标版本 v2/);
      assert.match(result.review, /\[2026-11-[0-9T:.Z-]+, 2026-11-[0-9T:.Z-]+\)/);
    }
    if (name === "mixed_known") assert.match(result.review, /多个目标版本/);
    if (name === "known_negative") assert.match(result.status, /预算剩余 -1900/);
    if (name === "missing") assert.match(result.status, /预算剩余 未知/);
    tests.push({ name, ok: true, dom: { status: result.status, review: result.review } });
  }
  const malformed = await renderScenario("mixed_unknown", responses => {
    const slo = responses.status.slos.availability;
    slo.budget_events = NaN; slo.remaining = Infinity; slo.actual = "99";
    slo.windows["5m"].burn = NaN;
    slo.policy[0].threshold = NaN;
    slo.policy[1].threshold = 0.014;
    responses.delivery.per_week = null;
    responses.review.slos.availability.budget_events = undefined;
    responses.review.incidents.opened = null;
    responses.review.interval = null;
  });
  assert.doesNotMatch(malformed.status + malformed.review + malformed.message, /NaN|Infinity|toFixed|Cannot read|undefined/);
  assert.match(malformed.status, /预算 未知/);
  assert.match(malformed.status, /预算剩余 未知/);
  assert.match(malformed.delivery, /每周 未知 次/);
  assert.match(malformed.review, /当月开启 未知 起/);
  assert.match(malformed.review, /边界未记录/);
  assert.match(malformed.status, /0\.014 倍/);
  tests.push({ name: "synthetic_nonfinite_missing_numeric_fields", ok: true });
  const bounded = await renderScenario("mixed_known", responses => {
    const slo = responses.review.slos.availability;
    const template = slo.segments.find(part => typeof part.target === "number");
    slo.segments = Array.from({ length: 105 }, () => structuredClone(template));
    slo.mixed_targets = true;
    slo.segments[104].target = null;
    slo.segments[104].target_ref = null;
  });
  assert.match(bounded.review, /多个目标版本/);
  assert.match(bounded.review, /历史目标未知：1 段/);
  assert.match(bounded.review, /共 105 段，仅展示前 100 段/);
  assert.equal(bounded.injected, false);
  tests.push({ name: "synthetic_bounded_segments_unknown_beyond_visible_range", ok: true });
  const result = { environment: "jsdom " + require("jsdom/package.json").version,
    javascript_sha256: crypto.createHash("sha256").update(script).digest("hex"),
    html_sha256: crypto.createHash("sha256").update(html).digest("hex"),
    fixture_sha256: crypto.createHash("sha256").update(fixtureText).digest("hex"),
    api_fixture: fixture.provenance.kind, network_during_dom: false,
    browser_visual_keyboard_mobile: "not_executed", tests };
  fs.writeFileSync(path.join(__dirname, "stage08-dom-result.json"), JSON.stringify(result, null, 2) + "\n");
  console.log("PASS: " + tests.length + " DOM scenarios using actual HTML/JS; real HTTP snapshots replayed via simulated fetch");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
