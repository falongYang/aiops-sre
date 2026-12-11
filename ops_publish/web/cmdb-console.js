/* CMDB 配置管理控制台 —— 模型/关系/拓扑/自动发现/大模型治理 */
const S = {
  tab: "models", ov: {}, models: [], relTypes: [], cis: [], rels: [],
  rules: [], batches: [], batch: null, topo: null, aiCfg: null,
  zoom: 1, pan: {x: 0, y: 0}, pos: {}, focusNode: null,
  tagResult: null, aiBatch: null, ciFocus: ""
};
const $ = (id) => document.getElementById(id);
const green = () => (window.DS ? (DS.get("brand") || "#0A7F4B") : "#0A7F4B");
const DIMS = ["业务域", "技术栈", "重要等级", "环境", "责任团队", "合规等级"];
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
  (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = (ts) => ts ? new Date(Number(ts) * 1000).toLocaleString("zh-CN", {hour12: false}) : "-";
const cut = (s, n) => { const x = String(s || ""); return x.length > n ? x.slice(0, n) + "…" : x; };

async function api(path, opts) {
  const r = await fetch(path, Object.assign({credentials: "same-origin"}, opts || {}));
  let j = {};
  try { j = await r.json(); } catch (e) { /* ignore */ }
  if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
function post(path, body) {
  return api(path, {method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify(body || {})});
}
function toast(msg, bad) {
  const d = document.createElement("div");
  d.className = "toast"; d.textContent = msg;
  d.style.background = bad ? "#a2372b" : "#173d29";
  document.body.appendChild(d);
  /* P1 交互件收敛：Toast 时长统一 2600ms（与 OpsUI.toast 一致） */
  setTimeout(() => d.remove(), 2600);
}
/* P3 暗色闭环 + T1 品牌色：统一走 DS.bindThemeBridge 接收门户 ops:theme 广播 */
if (window.DS && DS.bindThemeBridge) DS.bindThemeBridge();
else window.addEventListener("message", (e) => {
  const d = e.data || {};
  if (d.type === "ops:theme") {
    document.documentElement.setAttribute("data-theme", d.theme === "dark" ? "dark" : "light");
    if (window.DS && DS.emit) { try { DS.emit(); } catch (err) { /* 通知失败不阻断 */ } }
  }
});
function ok(fn) { return async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } }; }

/* ---------------- 通用弹窗 ---------------- */
/* T3.4：FormEngine 统一渲染（类型全集 + 校验 + 联动显隐）；
   引擎缺失时退回旧朴素渲染。 */
function modal(title, fields, onSubmit) {
  const root = $("modalRoot");
  let ctrl = null;
  root.innerHTML = `<div class="overlay"><div class="modal">
    <div class="mh">${esc(title)}<span id="mClose">×</span></div>
    <div class="mb"></div>
    <div class="mf"><button class="btn gray" id="mCancel">取消</button>
      <button class="btn" id="mOk">确定</button></div></div></div>`;
  const body = root.querySelector(".mb");
  if (window.FormEngine) {
    ctrl = FormEngine.render(body, fields.map(f =>
      Object.assign({}, f, { help: f.help || f.hint || "" })), {});
  } else {
    body.innerHTML = fields.map(f => {
      const v = f.value == null ? "" : f.value;
      let input;
      if (f.type === "textarea") input = `<textarea data-f="${esc(f.name)}" placeholder="${esc(f.placeholder || "")}">${esc(v)}</textarea>`;
      else if (f.type === "select") input = `<select data-f="${esc(f.name)}">${(f.options || []).map(o => {
        const val = typeof o === "object" ? o.value : o, lab = typeof o === "object" ? o.label : o;
        return `<option value="${esc(val)}" ${String(val) === String(v) ? "selected" : ""}>${esc(lab)}</option>`;
      }).join("")}</select>`;
      else input = `<input data-f="${esc(f.name)}" type="${f.type || "text"}" value="${esc(v)}" placeholder="${esc(f.placeholder || "")}">`;
      return `<label class="f">${esc(f.label)}${input}${f.hint ? `<span class="small">${esc(f.hint)}</span>` : ""}</label>`;
    }).join("");
  }
  const close = () => { root.innerHTML = ""; };
  $("mClose").onclick = close; $("mCancel").onclick = close;
  root.querySelector(".overlay").onclick = (e) => { if (e.target.classList.contains("overlay")) close(); };
  $("mOk").onclick = async () => {
    let vals;
    if (ctrl) {
      if (!ctrl.validate()) return;
      vals = ctrl.getValues();
    } else {
      vals = {};
      root.querySelectorAll("[data-f]").forEach(el => { vals[el.dataset.f] = el.value; });
    }
    $("mOk").disabled = true; $("mOk").textContent = "提交中…";
    try { await onSubmit(vals); close(); }
    catch (e) { toast(e.message, true); $("mOk").disabled = false; $("mOk").textContent = "确定"; }
  };
}
async function confirmDo(msg, fn) { if (await confirmModal("删除确认", msg, true)) { try { await fn(); } catch (e) { toast(e.message, true); } } }

/* ---------------- 数据加载 ---------------- */
async function loadCore() {
  const [ov, mdl, cis, rels, rules, aic] = await Promise.all([
    api("/api/cmdb/overview"), api("/api/cmdb/models"), api("/api/cmdb/cis"),
    api("/api/cmdb/rels"), api("/api/cmdb/discovery/rules"), api("/api/cmdb/ai/config")]);
  S.ov = ov.overview; S.models = mdl.models; S.relTypes = mdl.rel_types;
  S.cis = cis.cis; S.rels = rels.rels;
  S.rules = rules.rules; S.batches = rules.batches; S.aiCfg = aic;
  $("statBadge").textContent = `${S.ov.cis} 配置项 · ${S.ov.rels} 关系`;
  $("engineBadge").textContent = aic.available ? "大模型已接入" : "本地语义规则引擎";
  $("engineBadge").className = "badge " + (aic.available ? "" : "amber");
  const dl = $("ciList");
  dl.innerHTML = S.cis.filter(c => c.model_key === "biz_system")
    .map(c => `<option value="${esc(c.name)}">${esc((c.attrs || {}).dept || "")}</option>`).join("");
  $("topoModel").innerHTML = `<option value="">全部模型</option>` +
    S.models.map(m => `<option value="${esc(m.model_key)}">${esc(m.name)}</option>`).join("");
  const depts = [...new Set(S.cis.map(c => (c.attrs || {}).dept).filter(Boolean))].sort();
  $("topoDept").innerHTML = `<option value="">全部部门</option>` +
    depts.map(d => `<option value="${esc(d)}">${esc(d)}</option>`).join("");
  $("relFilter").innerHTML = `<option value="">全部关系类型</option>` +
    S.relTypes.map(r => `<option value="${esc(r.rel_key)}">${esc(r.name)}</option>`).join("");
  $("tagScope").innerHTML = `<option value="all">全部配置项</option>` +
    S.models.map(m => `<option value="model:${esc(m.model_key)}">仅 ${esc(m.name)}</option>`).join("");
  $("tagDims").innerHTML = DIMS.map(d =>
    `<label><input type="checkbox" value="${d}" checked> ${d}</label>`).join("");
  const c = S.aiCfg.config || {};
  $("aiEndpoint").value = c.endpoint || ""; $("aiModel").value = c.model || "";
  $("aiTimeout").value = c.timeout || 20;
}

function switchTab(tab) {
  S.tab = tab;
  document.querySelectorAll("nav button").forEach(b => b.classList.toggle("on", b.dataset.tab === tab));
  document.querySelectorAll("main section").forEach(s => s.classList.toggle("on", s.id === "tab-" + tab));
  if (tab === "models") renderModels();
  if (tab === "relations") renderRelations();
  if (tab === "topology") renderTopology();
  if (tab === "discovery") renderDiscovery();
  if (tab === "ai") renderAI();
}

/* ---------------- 模型管理 ---------------- */
function renderModels() {
  const counts = {};
  S.cis.forEach(c => { counts[c.model_key] = (counts[c.model_key] || 0) + 1; });
  const rc = {};
  S.rels.forEach(r => { rc[r.rel_key] = (rc[r.rel_key] || 0) + 1; });
  $("modelCards").innerHTML = [
    ["CI 模型", S.models.length, "内置 " + S.models.filter(m => m.builtin).length + " / 自定义 " + S.models.filter(m => !m.builtin).length],
    ["关系类型", S.relTypes.length, "定义模型间约束"],
    ["配置项", S.ov.cis, "当前租户"],
    ["关系实例", S.ov.rels, "可追溯来源"],
    ["配置项来源", Object.keys(S.ov.by_source || {}).length, "种子/发现/人工/AI"]
  ].map(([l, v, s]) => `<div class="card"><div class="l">${l}</div><div class="v">${v}</div><div class="s">${esc(s)}</div></div>`).join("");
  $("modelGrid").innerHTML = S.models.map(m => `
    <div class="mcard" style="border-left-color:${esc(m.color || green())}">
      <div class="top"><span class="ico">${esc(m.icon || "•")}</span>
        <span class="nm">${esc(m.name)}</span>
        ${m.builtin ? `<span class="badge gray">内置</span>` : `<span class="badge">自定义</span>`}</div>
      <div class="meta">标识 <span class="mono">${esc(m.model_key)}</span> · 分类 ${esc(m.category)}<br>
        属性 ${(m.attrs || []).length} 项 · 实例 ${counts[m.model_key] || 0} 个<br>
        颜色 <span class="mono">${esc(m.color || green())}</span></div>
      <div class="ops"><button class="mini" data-edit="${esc(m.id)}">编辑</button>
        <button class="mini red" data-del="${esc(m.id)}" ${m.builtin ? "disabled title='内置模型不可删除'" : ""}>删除</button></div>
    </div>`).join("") || `<div class="empty">暂无模型</div>`;
  $("modelGrid").querySelectorAll("[data-edit]").forEach(b => b.onclick = () => editModel(b.dataset.edit));
  $("modelGrid").querySelectorAll("[data-del]").forEach(b => b.onclick = () => confirmDo(
    "确认删除该自定义模型？", ok(async () => {
      await post("/api/cmdb/model/delete", {id: b.dataset.del});
      toast("模型已删除"); await loadCore(); renderModels();
    })));
  $("relTypeTable").innerHTML = `<thead><tr><th>关系</th><th>标识</th><th>源模型约束</th>
    <th>目标模型约束</th><th>方向</th><th>实例数</th><th>操作</th></tr></thead><tbody>` +
    S.relTypes.map(r => `<tr><td><span class="badge" style="background:${esc(r.color || green())}18;color:${esc(r.color || green())};border-color:${esc(r.color || green())}55">${esc(r.name)}</span></td>
      <td class="mono">${esc(r.rel_key)}</td><td class="small">${esc((r.from_models || []).join("、"))}</td>
      <td class="small">${esc((r.to_models || []).join("、"))}</td>
      <td>${r.directed ? "有向" : "无向"}</td><td>${rc[r.rel_key] || 0}</td>
      <td><button class="mini" data-redit="${esc(r.id)}">编辑</button>
        <button class="mini red" data-rdel="${esc(r.id)}" ${rc[r.rel_key] ? "disabled" : ""}>删除</button></td></tr>`).join("") +
    `</tbody>`;
  $("relTypeTable").querySelectorAll("[data-redit]").forEach(b => b.onclick = () => editRelType(b.dataset.redit));
  $("relTypeTable").querySelectorAll("[data-rdel]").forEach(b => b.onclick = () => confirmDo(
    "确认删除该关系类型？", ok(async () => {
      const r = await post("/api/cmdb/rel_type/delete", {id: b.dataset.rdel});
      if (r.error) toast(r.error, true); else toast("已删除");
      await loadCore(); renderModels();
    })));
}
function modelFields(m) {
  return [
    {name: "model_key", label: "模型标识（小写英文）", value: m ? m.model_key : "", hint: "创建后不可修改"},
    {name: "name", label: "模型名称", value: m ? m.name : ""},
    {name: "category", label: "分类", value: m ? m.category : "自定义"},
    {name: "icon", label: "图标", value: m ? m.icon : "🧩"},
    {name: "color", label: "颜色", value: m ? m.color : green(), hint: "十六进制，如 #008844"},
    {name: "attrs", label: "属性定义（JSON 数组）", type: "textarea",
     value: JSON.stringify(m ? (m.attrs || []) : [
       {key: "sn", title: "序列号", type: "text", required: false}], null, 2),
     hint: "每项含 key/title/type(text|num|select|textarea)/options/required"}
  ];
}
function parseAttrs(v) {
  try { const a = JSON.parse(v); if (!Array.isArray(a)) throw new Error("需为数组"); return a; }
  catch (e) { throw new Error("属性定义 JSON 无效：" + e.message); }
}
function editModel(id) {
  const m = S.models.find(x => x.id === id); if (!m) return;
  modal("编辑 CI 模型 · " + m.name, modelFields(m), ok(async (v) => {
    await post("/api/cmdb/model", {id: m.id, model_key: m.model_key, name: v.name,
      category: v.category, icon: v.icon, color: v.color, attrs: parseAttrs(v.attrs)});
    toast("模型已更新"); await loadCore(); renderModels();
  }));
}
function editRelType(id) {
  const r = S.relTypes.find(x => x.id === id); if (!r) return;
  modal("编辑关系类型 · " + r.name, [
    {name: "rel_key", label: "关系标识", value: r.rel_key, hint: "创建后不可修改"},
    {name: "name", label: "关系名称", value: r.name},
    {name: "from_models", label: "源模型（逗号分隔）", value: (r.from_models || []).join(",")},
    {name: "to_models", label: "目标模型（逗号分隔）", value: (r.to_models || []).join(",")},
    {name: "color", label: "连线颜色", value: r.color || "#4A90D9"}
  ], ok(async (v) => {
    await post("/api/cmdb/rel_type", {id: r.id, rel_key: r.rel_key, name: v.name,
      from_models: v.from_models, to_models: v.to_models, color: v.color, directed: 1});
    toast("关系类型已更新"); await loadCore(); renderModels();
  }));
}

/* ---------------- 关系管理 ---------------- */
function renderRelations() {
  const byKey = {};
  S.rels.forEach(r => { byKey[r.rel_key] = (byKey[r.rel_key] || 0) + 1; });
  $("relCards").innerHTML = [
    ["关系总数", S.rels.length, "当前租户"],
    ["关系类型", S.relTypes.length, "元模型定义"],
    ["自动发现", S.rels.filter(r => r.source === "discovery").length, "来源可追溯"],
    ["人工录入", S.rels.filter(r => r.source === "manual").length, "人工对接"]
  ].map(([l, v, s]) => `<div class="card"><div class="l">${l}</div><div class="v">${v}</div><div class="s">${s}</div></div>`).join("");
  const f = $("relFilter").value, q = ($("relSearch").value || "").trim().toLowerCase();
  let rows = S.rels.filter(r => (!f || r.rel_key === f) &&
    (!q || (r.src_name || "").toLowerCase().includes(q) || (r.dst_name || "").toLowerCase().includes(q)));
  $("relCount").textContent = `显示 ${Math.min(rows.length, 200)} / ${rows.length} 条`;
  rows = rows.slice(0, 200);
  $("relTable").innerHTML = `<thead><tr><th>源配置项</th><th>关系</th><th>目标配置项</th>
    <th>来源</th><th>置信度</th><th>创建时间</th><th>操作</th></tr></thead><tbody>` +
    (rows.map(r => `<tr><td>${esc(cut(r.src_name, 26))}<div class="small mono">${esc(r.src_model)}</div></td>
      <td><span class="badge blue">${esc(r.rel_name)}</span></td>
      <td>${esc(cut(r.dst_name, 26))}<div class="small mono">${esc(r.dst_model)}</div></td>
      <td><span class="badge ${r.source === "manual" ? "" : "gray"}">${esc(r.source || "-")}</span></td>
      <td>${(Number(r.confidence || 1)).toFixed(2)}</td><td class="small">${fmt(r.created)}</td>
      <td><button class="mini red" data-rdel2="${esc(r.id)}">删除</button></td></tr>`).join("") ||
      `<tr><td colspan="7" class="empty">无匹配关系</td></tr>`) + `</tbody>`;
  $("relTable").querySelectorAll("[data-rdel2]").forEach(b => b.onclick = () => confirmDo(
    "确认删除这条关系？", ok(async () => {
      await post("/api/cmdb/rel/delete", {id: b.dataset.rdel2});
      toast("关系已删除"); await loadCore(); renderRelations();
    })));
}

/* ---------------- 拓扑 ---------------- */
async function loadTopo() {
  const mode = $("topoMode").value;
  const qs = new URLSearchParams({mode: mode, depth: $("topoDepth").value});
  if (mode === "focus") {
    qs.set("ci", $("topoCi").value.trim());
    if ($("topoModel").value) qs.set("model", $("topoModel").value);
    if ($("topoDept").value) qs.set("dept", $("topoDept").value);
  }
  const r = await api("/api/cmdb/topology?" + qs.toString());
  S.topo = r.topology;
  S.zoom = 1; S.pan = {x: 0, y: 0}; S.focusNode = null;
  drawSvg();
}
function layout(nodes, mode) {
  const cx = 550, cy = 330, pos = {};
  if (mode === "global") {
    const groups = {};
    nodes.forEach(n => { (groups[n.layer] = groups[n.layer] || []).push(n); });
    Object.keys(groups).forEach(layer => {
      const arr = groups[layer], h = Math.max(1, 520 / arr.length);
      arr.forEach((n, i) => { pos[n.id] = {x: 90 + Number(layer) * 235, y: 55 + h * i + h / 2}; });
    });
    return pos;
  }
  const groups = {};
  nodes.forEach(n => { (groups[n.layer] = groups[n.layer] || []).push(n); });
  const layers = Object.keys(groups).map(Number).sort((a, b) => a - b);
  layers.forEach(layer => {
    const arr = groups[layer].sort((a, b) => a.model_key.localeCompare(b.model_key));
    if (layer === 0 && arr.length === 1) { pos[arr[0].id] = {x: cx, y: cy}; return; }
    const radius = layer === 0 ? 110 : 180 + (layer - 1) * 135;
    arr.forEach((n, i) => {
      const ang = -Math.PI / 2 + (i * 2 * Math.PI / arr.length);
      pos[n.id] = {x: cx + radius * Math.cos(ang), y: cy + radius * Math.sin(ang) * 0.82};
    });
  });
  return pos;
}
function applyTransform() {
  $("viewport").setAttribute("transform",
    `translate(${S.pan.x},${S.pan.y}) scale(${S.zoom})`);
}
function drawSvg() {
  const t = S.topo; if (!t) return;
  S.pos = layout(t.nodes, t.mode);
  const w = 138, h = 42;
  const eg = t.edges.map(e => {
    const a = S.pos[e.src], b = S.pos[e.dst]; if (!a || !b) return "";
    return `<line data-edge="${esc(e.id)}" data-s="${esc(e.src)}" data-d="${esc(e.dst)}"
      x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}"
      stroke="${esc(e.color || "#9aa9a1")}" stroke-width="${e.count > 1 ? 2.2 : 1.4}"
      stroke-opacity="0.65" marker-end="url(#arrow)"><title>${esc(e.rel_name)} ${e.count > 1 ? "×" + e.count : ""}</title></line>`;
  }).join("");
  const ng = t.nodes.map(n => {
    const p = S.pos[n.id], bad = ["预警", "告警", "离线"].includes(n.status);
    const label = cut(n.name, 11);
    return `<g class="node" data-node="${esc(n.id)}" transform="translate(${p.x - w / 2},${p.y - h / 2})">
      <rect width="${w}" height="${h}" rx="9" fill="#fff" stroke="${bad ? "#d94b3d" : esc(n.color || green())}"
        stroke-width="1.6"></rect>
      <text x="11" y="19" font-size="14">${esc(n.icon || "•")}</text>
      <text x="31" y="18" font-size="11.5" font-weight="600" fill="#17211c">${esc(label)}</text>
      <text x="11" y="34" font-size="9.5" fill="#718078">${esc(n.model_name)}${n.count > 1 ? " ×" + n.count : ""}</text>
      <title>${esc(n.name)} · ${esc(n.model_name)} · ${esc(n.status)}</title></g>`;
  }).join("");
  $("edges").innerHTML = eg; $("nodes").innerHTML = ng;
  applyTransform();
  $("topoLegend").innerHTML = [...new Map(t.nodes.map(n => [n.model_key, n])).values()]
    .map(n => `<span><i style="background:${esc(n.color || green())}"></i>${esc(n.model_name)}</span>`).join("") +
    ` <span class="small">节点 ${t.stats.nodes} · 关系 ${t.stats.edges} · 全库 ${t.stats.cis} CI / ${t.stats.rels} 关系</span>`;
  const focusTxt = (t.focus && t.focus.length) ? t.focus.join("、")
    : (t.mode === "global" ? "全局分层" : "-");
  $("topoDetail").innerHTML = `<h3>节点详情</h3><div class="small">聚焦：${esc(focusTxt)}<br>点击节点查看属性、标签与关联关系。</div>`;
  $("nodes").querySelectorAll("[data-node]").forEach(g => g.onclick = (e) => {
    e.stopPropagation(); highlight(g.dataset.node); showDetail(g.dataset.node);
  });
}
function highlight(id) {
  S.focusNode = id;
  const related = new Set([id]);
  (S.topo.edges || []).forEach(e => {
    if (e.src === id) related.add(e.dst);
    if (e.dst === id) related.add(e.src);
  });
  $("nodes").querySelectorAll("[data-node]").forEach(g =>
    g.setAttribute("opacity", related.has(g.dataset.node) ? "1" : "0.16"));
  $("edges").querySelectorAll("[data-edge]").forEach(l =>
    l.setAttribute("stroke-opacity", (l.dataset.s === id || l.dataset.d === id) ? "0.95" : "0.07"));
}
function showDetail(id) {
  const n = (S.topo.nodes || []).find(x => x.id === id); if (!n) return;
  const rels = (S.topo.edges || []).filter(e => e.src === id || e.dst === id);
  const other = (e) => (S.topo.nodes || []).find(x => x.id === (e.src === id ? e.dst : e.src));
  $("topoDetail").innerHTML = `<h3>${esc(n.icon || "•")} ${esc(n.name)}</h3>
    <div class="small" style="margin-bottom:8px">${esc(n.model_name)} ·
      <span class="badge ${["预警", "告警", "离线"].includes(n.status) ? "red" : ""}">${esc(n.status)}</span></div>
    ${Object.entries(n.attrs || {}).slice(0, 8).map(([k, v]) =>
      `<div class="kv"><span>${esc(k)}</span><span>${esc(cut(v, 20))}</span></div>`).join("") || `<div class="small">无扩展属性</div>`}
    <div style="margin:10px 0 5px;font-weight:600">标签</div>
    <div class="tags">${Object.entries(n.tags || {}).map(([k, v]) =>
      `<span class="tag">${esc(k)}:${esc(v)}</span>`).join("") || `<span class="small">未打标</span>`}</div>
    <div style="margin:10px 0 5px;font-weight:600">关联关系 (${rels.length})</div>
    <div class="small">${rels.slice(0, 14).map(e =>
      `<div style="padding:3px 0;border-bottom:1px dashed #eef2ef">${e.src === id ? "→" : "←"}
      ${esc(e.rel_name)} · ${esc(cut((other(e) || {}).name, 14))}</div>`).join("") || "无"}</div>`;
}
function bindSvg() {
  const svg = $("topoSvg");
  svg.addEventListener("wheel", (e) => {
    e.preventDefault();
    S.zoom = Math.max(0.5, Math.min(2.8, S.zoom * (e.deltaY > 0 ? 0.9 : 1.1)));
    applyTransform();
  }, {passive: false});
  let drag = null;
  svg.addEventListener("mousedown", (e) => {
    if (e.target.closest && e.target.closest(".node")) return;
    drag = {x: e.clientX, y: e.clientY, px: S.pan.x, py: S.pan.y};
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    S.pan.x = drag.px + (e.clientX - drag.x) / S.zoom;
    S.pan.y = drag.py + (e.clientY - drag.y) / S.zoom;
    applyTransform();
  });
  window.addEventListener("mouseup", () => { drag = null; });
  svg.addEventListener("click", (e) => {
    if (e.target.closest && e.target.closest(".node")) return;
    $("nodes").querySelectorAll("[data-node]").forEach(g => g.setAttribute("opacity", "1"));
    $("edges").querySelectorAll("[data-edge]").forEach(l => l.setAttribute("stroke-opacity", "0.65"));
    S.focusNode = null;
  });
}
function renderTopology() {
  if (!S.topo) loadTopo().catch(e => toast(e.message, true));
}

/* ---------------- 自动发现 ---------------- */
function renderDiscovery() {
  $("ruleList").innerHTML = S.rules.map(r => `<div class="rule">
    <input type="checkbox" value="${esc(r.key)}" checked>
    <div><div class="rn">${esc(r.name)} <span class="badge gray">${esc(r.key)}</span></div>
      <div class="rd">${esc(r.desc)}</div><div class="rs">数据源：${esc(r.source)}</div></div></div>`).join("");
  fillBatches();
}
function fillBatches() {
  $("batchSel").innerHTML = S.batches.length
    ? S.batches.map(b => `<option value="${esc(b.id)}">${fmt(b.created)} · ${esc(b.kind)} · ${b.candidate_count} 候选 · ${esc(b.status)}</option>`).join("")
    : `<option value="">暂无批次，请先执行发现</option>`;
  $("batchTable").innerHTML = `<thead><tr><th>批次</th><th>类型</th><th>规则</th><th>候选</th>
    <th>已采纳</th><th>状态</th><th>时间</th></tr></thead><tbody>` +
    (S.batches.map(b => `<tr><td class="mono">${esc(cut(b.id, 18))}</td><td>${esc(b.kind)}</td>
      <td class="small">${esc((b.rules || []).join("、"))}</td><td>${b.candidate_count}</td>
      <td>${b.applied_count}</td><td><span class="badge ${b.status === "applied" ? "" : "gray"}">${esc(b.status)}</span></td>
      <td class="small">${fmt(b.created)}</td></tr>`).join("") ||
      `<tr><td colspan="7" class="empty">暂无记录</td></tr>`) + `</tbody>`;
}
async function refreshBatches() {
  const r = await api("/api/cmdb/discovery/rules");
  S.batches = r.batches; fillBatches();
}
async function openBatch(id) {
  if (!id) { S.batch = null; $("candTable").innerHTML = ""; $("batchInfo").textContent = ""; return; }
  const r = await api("/api/cmdb/discovery/batch?id=" + encodeURIComponent(id));
  S.batch = r.batch; renderCands();
}
function renderCands() {
  const b = S.batch; if (!b) return;
  $("batchInfo").textContent = `${b.counts.total} 候选 · 待处理 ${b.counts.pending} · 已采纳 ${b.counts.applied} · 已忽略 ${b.counts.ignored}`;
  const label = (c) => c.action === "add_rel"
    ? `${esc(cut(c.src_name, 16))} → ${esc(cut(c.dst_name, 16))}`
    : esc(cut(c.name || c.ci_id, 24));
  const act = {add_ci: ["新增配置项", ""], update_ci: ["属性更新", "amber"],
    add_rel: ["新增关系", "blue"], quality: ["数据质量", "amber"], duplicate: ["已存在", "gray"]};
  $("candTable").innerHTML = `<thead><tr><th style="width:34px"><input type="checkbox" id="candAll"></th>
    <th>动作</th><th>规则</th><th>对象</th><th>依据 / 理由</th><th>置信度</th><th>状态</th></tr></thead><tbody>` +
    (b.candidates.map(c => {
      const [txt, cls] = act[c.action] || [c.action, "gray"];
      return `<tr><td><input type="checkbox" class="candChk" value="${esc(c.id)}" ${c.state !== "pending" ? "disabled" : ""}></td>
        <td><span class="badge ${cls}">${txt}</span></td><td class="small mono">${esc(c.rule)}</td>
        <td>${label(c)}<div class="small">${esc(c.model_key || c.rel_key || "")}</div></td>
        <td class="small">${esc(cut(c.reason, 40))}<div style="color:#9aa9a1">${esc(cut(c.evidence, 40))}</div></td>
        <td>${Number(c.confidence || 0).toFixed(2)}</td>
        <td><span class="badge ${c.state === "applied" ? "" : c.state === "failed" ? "red" : "gray"}">${esc(c.state)}</span></td></tr>`;
    }).join("") || `<tr><td colspan="7" class="empty">该批次没有候选差异</td></tr>`) + `</tbody>`;
  const all = $("candAll");
  if (all) all.onchange = () => $("candTable").querySelectorAll(".candChk:not(:disabled)")
    .forEach(x => { x.checked = all.checked; });
}
function selectedCands() {
  return [...$("candTable").querySelectorAll(".candChk:checked")].map(x => x.value);
}

/* ---------------- 智能治理 ---------------- */
function renderAI() {
  const c = S.aiCfg || {}, cfg = c.config || {};
  $("aiStatus").className = "notice " + (c.available ? "ok" : "");
  $("aiStatus").innerHTML = c.available
    ? `<b>大模型已接入</b> · 模型 <span class="mono">${esc(cfg.model)}</span> · 端点 <span class="mono">${esc(cut(cfg.endpoint, 48))}</span><br>自动发现与自动打标签将由大模型推理，失败时自动降级本地规则引擎。`
    : `<b>当前使用本地语义规则引擎</b>（离线可用）· 未配置大模型端点/密钥。<br>在下方填写 OpenAI 兼容的 <span class="mono">/chat/completions</span> 地址与密钥即可切换为大模型推理；密钥不会回显。`;
  loadJobs();
}
async function loadJobs() {
  const r = await api("/api/cmdb/ai/jobs");
  $("jobTable").innerHTML = `<thead><tr><th>任务</th><th>引擎</th><th>模型</th><th>状态</th>
    <th>处理 / 成功</th><th>耗时</th><th>时间</th><th>说明</th></tr></thead><tbody>` +
    ((r.jobs || []).map(j => `<tr><td>${j.job_type === "tags" ? "自动打标签" : "智能发现"}</td>
      <td><span class="badge ${j.engine === "llm" ? "" : "amber"}">${esc(j.engine)}</span></td>
      <td class="mono">${esc(j.model || "-")}</td><td>${esc(j.status)}</td>
      <td>${j.total} / ${j.success}</td><td>${Number(j.elapsed || 0).toFixed(3)}s</td>
      <td class="small">${fmt(j.created)}</td><td class="small">${esc(cut((j.detail || {}).note, 34))}</td></tr>`).join("") ||
      `<tr><td colspan="8" class="empty">暂无智能任务</td></tr>`) + `</tbody>`;
}
function renderAiCands(res) {
  S.aiBatch = res.batch_id;
  const cs = res.candidates || [];
  $("aiDiscoverInfo").innerHTML = `引擎 <b>${esc(res.engine)}</b> · 新增 CI ${res.counts.cis} · 关系 ${res.counts.rels} · 已存在 ${res.counts.duplicate}
    ${res.applied ? ` · <span style="color:var(--ds-brand-600,#006A34)">已直接入库 ${res.applied.applied} 条</span>` :
      ` &nbsp;<button class="mini" id="btnAiAdopt">一键采纳候选</button>`}`;
  $("aiCandTable").innerHTML = `<thead><tr><th>动作</th><th>对象</th><th>类型</th>
    <th>依据</th><th>置信度</th></tr></thead><tbody>` +
    (cs.map(c => `<tr><td><span class="badge ${c.action === "duplicate" ? "gray" : ""}">${esc(c.action)}</span></td>
      <td>${esc(cut(c.name || ((c.src_name || "") + " → " + (c.dst_name || "")), 34))}</td>
      <td class="mono">${esc(c.model_key || c.rel_key || "-")}</td>
      <td class="small">${esc(cut(c.evidence || c.reason, 46))}</td>
      <td>${Number(c.confidence || 0).toFixed(2)}</td></tr>`).join("") ||
      `<tr><td colspan="5" class="empty">未解析出候选项，试试更具体的系统/依赖描述</td></tr>`) + `</tbody>`;
  const b = $("btnAiAdopt");
  if (b) b.onclick = ok(async () => {
    const r = await post("/api/cmdb/discovery/apply", {batch_id: res.batch_id});
    toast(`已采纳 ${r.applied} 条候选`);
    await loadCore(); await loadJobs(); renderAI();
  });
}
async function runTags(apply) {
  const dims = [...$("tagDims").querySelectorAll("input:checked")].map(x => x.value);
  const scope = $("tagScope").value;
  const r = await post("/api/cmdb/ai/tags", {scope: scope, dims: dims, apply: apply});
  S.tagResult = r;
  $("tagInfo").innerHTML = `引擎 <b>${esc(r.engine)}</b> · 扫描 ${r.scanned} · 建议 ${r.suggested} · 应用 ${r.applied}
    ${r.note ? `<span class="small">（${esc(cut(r.note, 46))}）</span>` : ""}`;
  $("tagTable").innerHTML = `<thead><tr><th>配置项</th><th>建议标签</th><th>原有标签</th></tr></thead><tbody>` +
    ((r.items || []).map(it => `<tr><td>${esc(cut(it.name, 24))}</td>
      <td><div class="tags">${Object.entries(it.tags).map(([k, v]) =>
        `<span class="tag">${esc(k)}:${esc(v)}</span>`).join("")}</div></td>
      <td class="small">${esc(cut(JSON.stringify(it.old_tags || {}), 46))}</td></tr>`).join("") ||
      `<tr><td colspan="3" class="empty">无建议</td></tr>`) + `</tbody>`;
  if (apply) { await loadCore(); toast(`已为 ${r.applied} 个配置项写入标签`); }
  await loadJobs();
}

/* ---------------- 事件绑定 ---------------- */
function bind() {
  $("nav").querySelectorAll("button").forEach(b => b.onclick = () => switchTab(b.dataset.tab));
  $("btnNewModel").onclick = () => modal("新建 CI 模型", modelFields(null), ok(async (v) => {
    await post("/api/cmdb/model", {model_key: v.model_key, name: v.name,
      category: v.category, icon: v.icon, color: v.color, attrs: parseAttrs(v.attrs)});
    toast("模型已创建"); await loadCore(); renderModels();
  }));
  $("btnNewRelType").onclick = () => modal("新建关系类型", [
    {name: "rel_key", label: "关系标识（小写英文）", placeholder: "monitors"},
    {name: "name", label: "关系名称", placeholder: "监控"},
    {name: "from_models", label: "源模型（逗号分隔）", value: "biz_system"},
    {name: "to_models", label: "目标模型（逗号分隔）", value: "biz_system"},
    {name: "color", label: "连线颜色", value: "#4A90D9"}
  ], ok(async (v) => {
    await post("/api/cmdb/rel_type", Object.assign({directed: 1}, v));
    toast("关系类型已创建"); await loadCore(); renderModels();
  }));
  $("btnExport").onclick = () => window.open("/api/cmdb/export?type=all", "_blank");
  $("relFilter").onchange = renderRelations;
  $("relSearch").oninput = renderRelations;
  $("btnNewRel").onclick = () => modal("新建关系实例", [
    {name: "rel_key", label: "关系类型", type: "select",
     options: S.relTypes.map(r => ({value: r.rel_key, label: r.name}))},
    {name: "src_name", label: "源配置项名称", placeholder: "如：渠道服务系统", hint: "输入时有候选提示，需与 CMDB 中名称一致"},
    {name: "dst_name", label: "目标配置项名称", placeholder: "如：统一门户"},
    {name: "desc", label: "备注（可选）"}
  ], ok(async (v) => {
    await post("/api/cmdb/rel", {rel_key: v.rel_key, src_name: v.src_name,
      dst_name: v.dst_name, attrs: {desc: v.desc}});
    toast("关系已创建"); await loadCore(); renderRelations();
  }));
  $("btnTopo").onclick = ok(loadTopo);
  $("btnTopoReset").onclick = () => { S.zoom = 1; S.pan = {x: 0, y: 0}; applyTransform(); };
  $("topoMode").onchange = () => {
    const g = $("topoMode").value === "global";
    ["topoCi", "topoDepth", "topoModel", "topoDept"].forEach(id => { $(id).disabled = g; });
  };
  $("topoCi").onkeydown = (e) => { if (e.key === "Enter") loadTopo().catch(x => toast(x.message, true)); };
  $("btnAllRules").onclick = () => $("ruleList").querySelectorAll("input").forEach(x => { x.checked = true; });
  $("btnRunDisc").onclick = ok(async () => {
    const rules = [...$("ruleList").querySelectorAll("input:checked")].map(x => x.value);
    if (!rules.length) throw new Error("请至少选择一条发现规则");
    const r = await post("/api/cmdb/discovery/run", {rules: rules});
    await refreshBatches();
    $("batchSel").value = r.batch.id;
    await openBatch(r.batch.id);
    toast(`发现完成：${r.batch.counts.total} 条候选差异`);
  });
  $("batchSel").onchange = ok(async () => openBatch($("batchSel").value));
  $("btnApplySel").onclick = ok(async () => {
    const ids = selectedCands(); if (!ids.length) throw new Error("请先勾选候选");
    const r = await post("/api/cmdb/discovery/apply", {batch_id: S.batch.id, candidate_ids: ids});
    toast(`已采纳 ${r.applied} 条`); await refreshBatches(); await openBatch(S.batch.id); await loadCore();
  });
  $("btnApplyAll").onclick = ok(async () => {
    if (!S.batch) throw new Error("请先选择批次");
    const r = await post("/api/cmdb/discovery/apply", {batch_id: S.batch.id});
    toast(`已采纳 ${r.applied} 条`); await refreshBatches(); await openBatch(S.batch.id); await loadCore();
  });
  $("btnIgnoreSel").onclick = ok(async () => {
    const ids = selectedCands(); if (!ids.length || !S.batch) throw new Error("请先勾选候选");
    await post("/api/cmdb/discovery/ignore", {batch_id: S.batch.id, candidate_ids: ids});
    toast("已忽略"); await openBatch(S.batch.id);
  });
  $("btnSaveAi").onclick = ok(async () => {
    await post("/api/cmdb/ai/config", {
      ai_endpoint: $("aiEndpoint").value.trim(), ai_model: $("aiModel").value.trim(),
      ai_api_key: $("aiKey").value, ai_timeout: $("aiTimeout").value,
      ai_provider: $("aiEndpoint").value.trim() ? "llm" : "rules"});
    $("aiKey").value = "";
    await loadCore(); renderAI(); toast("大模型配置已保存");
  });
  $("btnTestAi").onclick = ok(async () => { await loadCore(); renderAI(); toast("状态已刷新"); });
  $("btnAiDiscover").onclick = ok(async () => {
    const text = $("aiText").value.trim(); if (text.length < 8) throw new Error("请输入至少 8 个字的描述");
    const r = await post("/api/cmdb/ai/discover", {text: text, apply: false});
    renderAiCands(r); await loadJobs(); toast(`解析完成（${r.engine}）`);
  });
  $("btnAiDiscoverApply").onclick = ok(async () => {
    const text = $("aiText").value.trim(); if (text.length < 8) throw new Error("请输入至少 8 个字的描述");
    const r = await post("/api/cmdb/ai/discover", {text: text, apply: true});
    renderAiCands(r); await loadCore(); await loadJobs(); toast(`已入库 ${(r.applied || {}).applied || 0} 条`);
  });
  $("btnTagPreview").onclick = ok(() => runTags(false));
  $("btnTagApply").onclick = ok(() => runTags(true));
  bindSvg();
}

/* ---------------- 启动 ---------------- */
(async function boot() {
  try {
    await loadCore();
    bind();
    const qs = new URLSearchParams(location.search);
    const tab = qs.get("tab") || "models";
    S.ciFocus = qs.get("ci") || "";
    if (S.ciFocus) $("topoCi").value = S.ciFocus;
    switchTab(["models", "relations", "topology", "discovery", "ai"].includes(tab) ? tab : "models");
    if (S.ciFocus) loadTopo().catch(e => toast(e.message, true));
    if (S.batches.length) openBatch(S.batches[0].id).catch(() => {});
  } catch (e) {
    document.querySelector("main").innerHTML =
      `<div class="notice">CMDB 控制台初始化失败：${esc(e.message)}</div>`;
  }
})();
