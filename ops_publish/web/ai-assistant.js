/* ==========================================================================
   全局 AI 运维助手 —— 零依赖，门户与独立能力页通用
   对话 / 提示词模板 / 调用用量三合一；大模型不可用时自动降级本地语义分析
   ========================================================================== */
(function () {
  "use strict";

  var PORTAL = !!document.getElementById("view");
  var IN_FRAME = window.self !== window.top;
  var K = "ops.aiassistant.";
  var SUGGEST = {
    alert_rca: "分析当前视图中告警最多的系统，给出根因假设与处置步骤",
    log_digest: "总结近 24 小时日志的错误模式与噪声，列出需要关注的异常",
    health_review: "评估当前系统健康度，指出短板系统与三条改进建议",
    metric_attribution: "分析近期指标异常的可能维度与影响系统",
    change_risk: "评估本次变更的风险等级、观察指标与回滚预案",
    monthly_report: "生成月度告警汇报提纲，包含部门与系统分布",
    cmdb_review: "梳理配置项依赖，指出单点与数据质量问题",
    shift_handover: "生成值班交接摘要：未闭环事项与下一班优先动作",
  };

  function ls(k, d) { try { var v = localStorage.getItem(K + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } }
  function lsSet(k, v) { try { localStorage.setItem(K + k, JSON.stringify(v)); } catch (e) {} }
  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  function notify(msg, bad) {
    /* P1 交互件收敛：优先委托 OpsUI.toast（单一 DOM），本地 aiToast 仅兜底 */
    if (window.OpsUI && OpsUI.toast) { OpsUI.toast(msg, !!bad); return; }
    var el = document.getElementById("aiToast");
    if (!el) {
      el = document.createElement("div"); el.id = "aiToast";
      el.style.cssText = "position:fixed;z-index:10020;left:50%;bottom:30px;transform:translateX(-50%);" +
        "max-width:420px;padding:8px 15px;border-radius:8px;font-size:12px;box-shadow:0 6px 22px rgba(0,50,25,.2);" +
        "background:var(--ds-brand-50,#EEF6F2);color:var(--ds-brand-600,#006A34);border:1px solid var(--ds-brand-200,#C0EDD6);transition:opacity .2s;opacity:0;" +
        "pointer-events:none";
      document.body.appendChild(el);
    }
    el.textContent = String(msg || "");
    el.style.background = bad ? "#fdecec" : "var(--ds-brand-50,#EEF6F2)";
    el.style.color = bad ? "#c0392b" : "var(--ds-brand-600,#006A34)";
    el.style.borderColor = bad ? "#f3c1c1" : "var(--ds-brand-200,#C0EDD6)";
    el.style.opacity = "1";
    clearTimeout(el.__t);
    el.__t = setTimeout(function () { el.style.opacity = "0"; }, 2600);
  }
  async function api(path, opts) {
    var r = await fetch(path, Object.assign({ credentials: "same-origin" }, opts || {}));
    if (!r.ok) {
      var e = await r.json().catch(function () { return {}; });
      throw new Error(e.error || ("HTTP " + r.status));
    }
    return r.json();
  }
  function post(path, obj) {
    return api(path, { method: "POST", headers: { "Content-Type": "application/json" },
                       body: JSON.stringify(obj || {}) });
  }

  var S = {
    open: false, tab: "chat", busy: false, loaded: false,
    status: null, templates: [], usage: null, probe: null,
    messages: ls("messages", []), templateId: "", ctx: true, data: false,
    strict: ls("strict", false), lastRows: 0,
    canAdmin: false, lastQuestion: "",
  };

  /* ---------------- 轻量 Markdown 渲染（先转义，后解析，防注入） ---------------- */
  function md(src) {
    var lines = String(src || "").replace(/\r/g, "").split("\n");
    var out = [], i = 0, list = null, tbl = [], code = false;
    function inline(s) {
      return esc(s)
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    }
    function flushList() { if (list) { out.push("</" + list + ">"); list = null; } }
    function flushTable() {
      if (!tbl.length) return;
      var rows = tbl.map(function (l) {
        return l.trim().replace(/^\||\|$/g, "").split("|").map(function (c) { return c.trim(); });
      });
      var head = rows[0] || [], body = rows.slice(2);
      var h = "<table><thead><tr>" + head.map(function (c) { return "<th>" + inline(c) + "</th>"; }).join("") + "</tr></thead><tbody>";
      body.forEach(function (r) {
        h += "<tr>" + r.map(function (c) { return "<td>" + inline(c) + "</td>"; }).join("") + "</tr>";
      });
      out.push(h + "</tbody></table>"); tbl = [];
    }
    while (i < lines.length) {
      var l = lines[i], m;
      if (/^```/.test(l)) {
        flushList(); flushTable(); code = !code;
        out.push(code ? "<pre><code>" : "</code></pre>"); i++; continue;
      }
      if (code) { out.push(esc(l) + "\n"); i++; continue; }
      if (/^\s*\|.*\|\s*$/.test(l)) { flushList(); tbl.push(l); i++; continue; }
      flushTable();
      if (!l.trim()) { flushList(); i++; continue; }
      if ((m = l.match(/^(#{2,4})\s+(.*)$/))) {
        flushList(); var lv = Math.min(4, m[1].length);
        out.push("<h" + lv + ">" + inline(m[2]) + "</h" + lv + ">"); i++; continue;
      }
      if (/^\s*(-{3,}|\*{3,})\s*$/.test(l)) { flushList(); out.push("<hr>"); i++; continue; }
      if (/^>\s?/.test(l)) {
        flushList(); out.push("<blockquote><p>" + inline(l.replace(/^>\s?/, "")) + "</p></blockquote>"); i++; continue;
      }
      if ((m = l.match(/^\s*[-*]\s+(.*)$/))) {
        if (list !== "ul") { flushList(); out.push("<ul>"); list = "ul"; }
        out.push("<li>" + inline(m[1]) + "</li>"); i++; continue;
      }
      if ((m = l.match(/^\s*\d+[.)]\s+(.*)$/))) {
        if (list !== "ol") { flushList(); out.push("<ol>"); list = "ol"; }
        out.push("<li>" + inline(m[1]) + "</li>"); i++; continue;
      }
      flushList(); out.push("<p>" + inline(l) + "</p>"); i++;
    }
    flushList(); flushTable();
    if (code) out.push("</code></pre>");
    return out.join("");
  }

  /* ---------------- 上下文 / 表格数据 ---------------- */
  function viewInfo() {
    if (PORTAL) {
      var crumb = ((document.getElementById("crumb") || {}).textContent || "").replace(/[☆★]/g, "").trim();
      var title = ((document.querySelector(".view-title") || {}).textContent || "").trim();
      return {
        view: (crumb + (title ? " / " + title : "")).replace(/\s+/g, " ").trim().slice(0, 120) || "门户",
        context: "当前视图：" + (crumb || "-") + (title ? " / " + title : "") +
                 "\n页面锚点：" + (location.hash || "-"),
      };
    }
    return { view: (document.title || "能力页").slice(0, 120),
             context: "当前页面：" + (document.title || "-") + "（" + location.pathname + "）" };
  }
  function tableCsv() {
    // 与表格工具条保持一致：只取当前筛选后可见的行、未隐藏的列、当前排序后的顺序
    S.lastRows = 0;
    var t = PORTAL ? document.querySelector("#view table") : document.querySelector("table");
    if (!t || !t.tBodies || !t.tBodies[0]) return "";
    var ths = Array.prototype.slice.call(t.querySelectorAll("thead tr th"));
    var cols = ths.map(function (th, i) {
      return { i: i, el: th, name: (th.textContent || "").replace(/[▲▼]/g, "").trim() };
    }).filter(function (c) {
      return c.name && !/操作|动作/.test(c.name) &&
             c.el.style.display !== "none" && !c.el.hidden;
    }).slice(0, 10);
    if (!cols.length) return "";
    function q(s) { return '"' + String(s || "").replace(/"/g, '""').replace(/[\r\n]+/g, " ") + '"'; }
    var lines = [cols.map(function (c) { return q(c.name); }).join(",")];
    var body = t.tBodies[0], taken = 0;
    for (var r = 0; r < body.rows.length && taken < 30; r++) {
      var tr = body.rows[r];
      if (tr.style.display === "none" || tr.hidden) continue;  // 行内筛选隐藏
      lines.push(cols.map(function (c) {
        var td = tr.children[c.i];
        if (!td || td.style.display === "none") return '""';   // 列显隐隐藏
        var v = td.cloneNode(true);
        var bs = v.querySelectorAll("button");
        for (var j = 0; j < bs.length; j++) bs[j].remove();
        return q((v.textContent || "").replace(/\s+/g, " ").trim());
      }).join(","));
      taken++;
    }
    S.lastRows = taken;
    return lines.join("\n");
  }

  /* ---------------- 面板构建 ---------------- */
  var panel = null;
  function build() {
    if (panel) return;
    panel = document.createElement("div");
    panel.id = "aiPanel";
    panel.innerHTML =
      '<div class="ai-hd"><div class="ai-logo">✦</div><div><h3>AI 运维助手</h3>' +
      '<div class="ai-sub">多轮对话 · 提示词模板 · 调用可观测</div></div>' +
      '<button class="ai-x" type="button" title="关闭（Esc）">×</button></div>' +
      '<div class="ai-tabs">' +
      '<button class="ai-tab on" data-tab="chat">💬 对话</button>' +
      '<button class="ai-tab" data-tab="tpl">✦ 模板</button>' +
      '<button class="ai-tab" data-tab="usage">📊 用量</button></div>' +

      '<div class="ai-body on" data-body="chat">' +
      '<div class="ai-status" id="aiStatus"></div>' +
      '<div class="ai-msgs" id="aiMsgs"></div>' +
      '<div class="ai-quicks" id="aiQuicks"></div>' +
      '<div class="ai-compose">' +
      '<textarea id="aiInput" placeholder="询问告警、日志、指标、健康度…（Enter 发送 / Shift+Enter 换行）"></textarea>' +
      '<div class="ai-crow">' +
      '<label><input type="checkbox" id="aiCtx" checked>附带视图上下文</label>' +
      '<label><input type="checkbox" id="aiData" title="按当前筛选、排序与列显隐取可见行">附带可见表格(≤30行)</label>' +
      '<label title="仅依据平台事实卡回答；数据不足直接说明，不补充泛化建议">' +
      '<input type="checkbox" id="aiStrict">严格</label>' +
      '<span class="ai-spacer"></span>' +
      '<button type="button" class="ai-quick" id="aiClear" title="清空当前会话">清空</button>' +
      '<button type="button" class="ai-send" id="aiSend">发送</button></div></div></div>' +

      '<div class="ai-body" data-body="tpl"><div class="ai-pane" id="aiTplPane"></div></div>' +
      '<div class="ai-body" data-body="usage"><div class="ai-pane" id="aiUsagePane"></div></div>';
    document.body.appendChild(panel);

    panel.querySelector(".ai-x").onclick = function () { toggle(false); };
    panel.querySelector(".ai-tabs").addEventListener("click", function (e) {
      var b = e.target.closest("[data-tab]"); if (b) switchTab(b.getAttribute("data-tab"));
    });
    panel.querySelector("#aiSend").onclick = function () {
      var el = panel.querySelector("#aiInput");
      send(el.value); el.value = "";
    };
    panel.querySelector("#aiInput").addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault(); panel.querySelector("#aiSend").click();
      }
    });
    panel.querySelector("#aiCtx").onchange = function (e) { S.ctx = e.target.checked; };
    panel.querySelector("#aiData").onchange = function (e) { S.data = e.target.checked; };
    var st = panel.querySelector("#aiStrict");
    if (st) {
      st.checked = !!S.strict;
      st.onchange = function (e) {
        S.strict = e.target.checked; lsSet("strict", S.strict);
        notify(S.strict ? "严格模式已开启：回答只引用平台事实卡" : "严格模式已关闭");
      };
    }
    panel.querySelector("#aiClear").onclick = function () {
      S.messages = []; S.lastQuestion = ""; persist(); renderMsgs();
      notify("会话已清空");
    };
    panel.querySelector("#aiMsgs").addEventListener("click", onMsgClick);
    panel.querySelector("#aiQuicks").addEventListener("click", onQuickClick);
    panel.querySelector("#aiStatus").addEventListener("click", function (e) {
      if (e.target.closest("[data-ai='selftest']")) runSelftest();
      if (e.target.closest("[data-ai='status']")) loadStatus();
    });
    renderStatus(); renderMsgs(); renderQuicks();
  }

  function toggle(on) {
    build();
    S.open = typeof on === "boolean" ? on : !S.open;
    panel.classList.toggle("on", S.open);
    if (S.open) {
      loadStatus(); loadTemplates();
      setTimeout(function () {
        var el = panel.querySelector("#aiInput"); if (el) el.focus();
        var m = panel.querySelector("#aiMsgs"); if (m) m.scrollTop = m.scrollHeight;
      }, 280);
    }
  }
  function switchTab(tab) {
    S.tab = tab;
    var p = panel || document.getElementById("aiPanel"); if (!p) return;
    p.querySelectorAll(".ai-tab").forEach(function (b) { b.classList.toggle("on", b.getAttribute("data-tab") === tab); });
    p.querySelectorAll(".ai-body").forEach(function (b) { b.classList.toggle("on", b.getAttribute("data-body") === tab); });
    if (tab === "usage") loadUsage();
    if (tab === "tpl") renderTemplates();
  }

  /* ---------------- 状态条 ---------------- */
  function renderStatus() {
    var el = document.getElementById("aiStatus"); if (!el) return;
    var st = S.status || {}, br = st.breaker || {};
    var llm = st.engine === "llm" && !br.open;
    var h = '<span class="ai-chip ' + (llm ? "llm" : "rules") + '">' +
      (llm ? "✦ 大模型 " + esc(st.model || "") : "⚙ 本地语义分析（离线）") + "</span>";
    if (br.open) h += '<span class="ai-chip warn">上游熔断 · ' + br.cooldown_left + "s</span>";
    else if (st.configured && st.engine === "rules") h += '<span class="ai-chip warn">未就绪</span>';
    h += '<span style="flex:1"></span>' +
      '<button type="button" data-ai="status" title="刷新接入状态">↻ 状态</button>' +
      '<button type="button" data-ai="selftest" title="发起一次真实连通性自检">⌁ 自检</button>';
    el.innerHTML = h;
  }
  async function loadStatus() {
    try { S.status = await api("/api/ext/ai/status"); } catch (e) { return; }
    api("/api/me").then(function (me) {
      S.canAdmin = (me.perms || []).some(function (p) { return p === "ext:admin" || p === "*"; });
      if (S.tab === "tpl") renderTemplates();
      if (S.tab === "usage") renderUsage();
    }).catch(function () {});
    renderStatus();
  }

  /* ---------------- 精度信息（意图 / 口径 / 溯源） ---------------- */
  function groundHtml(g, last) {
    if (!g) return "";
    var h = '<div class="ai-ground"><div class="ai-g-chips">';
    h += '<span class="ai-g-chip' + (g.confidence < 0.6 ? " warn" : "") + '">🎯 ' +
      esc(g.intent_label || g.intent || "-") + " · 置信度 " + esc(g.confidence) +
      " " + esc(g.confidence_level || "") + "</span>";
    h += '<span class="ai-g-chip' + (!g.window_explicit ? " muted" : "") + '" title="' +
      esc(g.window_label || "") + '">🕒 ' + esc(g.window_label || "-") + "</span>";
    h += (g.verified
      ? '<span class="ai-g-chip good">✓ 数值已核验</span>'
      : '<span class="ai-g-chip warn">⚠ 未溯源数值：' +
        esc((g.unverified_numbers || []).join("、")) + "</span>");
    h += "</div>";
    if (g.focus) h += '<div class="ai-g-note">🎯 聚焦系统：<b>' + esc(g.focus) + "</b></div>";
    (g.unknown || []).length && (h += '<div class="ai-g-note warn">⚠ 台账查无「' +
      esc(g.unknown.join("、")) + "」，本次按全量数据分析，请核对系统名</div>");
    (g.truncated || []).forEach(function (x) {
      h += '<div class="ai-g-note warn">⚠ ' + esc(x) + "</div>";
    });
    if (!g.window_explicit) {
      h += '<div class="ai-g-note">问题未指定时间范围，按默认窗口统计；' +
        "可说「近 3 天」「上周」「本月」精确限定。</div>";
    }
    if ((g.sources || []).length) {
      h += '<details class="ai-g-src"><summary>数据口径与来源（' + g.sources.length +
        " 项）· 权限：" + esc(g.scope || "-") + "</summary>" +
        '<table class="ai-g-tbl"><thead><tr><th>数据源</th><th>口径</th><th>数值</th><th>备注</th>' +
        "</tr></thead><tbody>";
      g.sources.forEach(function (s) {
        h += "<tr><td>" + esc(s.name) + "</td><td>" + esc(s.kind) +
          "</td><td><b>" + esc(s.value) + "</b></td><td>" + esc(s.note || "-") + "</td></tr>";
      });
      h += "</tbody></table></details>";
    }
    if (last && g.ambiguous && (g.alternatives || []).length) {
      h += '<div class="ai-g-alt">理解有歧义，换个理解：' +
        g.alternatives.map(function (a) {
          return '<button type="button" data-op="alt" data-alt="' + esc(a.key) + '">' +
            esc(a.label) + "</button>";
        }).join("") + "</div>";
    }
    return h + "</div>";
  }

  /* ---------------- 对话 ---------------- */
  function persist() { lsSet("messages", S.messages.slice(-30)); }
  function renderMsgs() {
    var box = document.getElementById("aiMsgs"); if (!box) return;
    if (!S.messages.length) {
      box.innerHTML = '<div class="ai-welcome"><div class="ai-wi">✦</div>' +
        '<h4>AI 运维助手已就绪</h4><p>可以询问告警根因、日志异常、指标归因、健康度短板、月度汇报提纲等。' +
        '<br>未配置大模型时自动使用本地语义分析，结论均来自平台真实数据。</p></div>';
      return;
    }
    var h = "";
    S.messages.forEach(function (m, i) {
      var last = i === S.messages.length - 1;
      if (m.role === "user") {
        h += '<div class="ai-msg user"><div class="ai-bub">' + esc(m.content) + "</div></div>";
      } else {
        h += '<div class="ai-msg bot"><div class="ai-bub ai-md">' + md(m.content) + "</div>" +
          '<div class="ai-meta">' +
          '<span>' + (m.engine === "llm" ? "✦ 大模型 " + esc(m.model || "") : "⚙ 本地语义分析") + "</span>" +
          (m.status === "fallback" ? '<span>· 调用失败已降级</span>' : "") +
          (m.status === "circuit_open" ? '<span>· 熔断跳过</span>' : "") +
          (m.elapsed != null ? "<span>· " + m.elapsed + "s</span>" : "") +
          (m.tokens ? "<span>· " + m.tokens + " tokens</span>" : "") +
          '<button type="button" data-msg="' + i + '" data-op="copy">复制</button>' +
          (last ? '<button type="button" data-msg="' + i + '" data-op="regen">重新生成</button>' : "") +
          "</div>" + groundHtml(m.grounding, last) + "</div>";
      }
    });
    if (S.busy) {
      h += '<div class="ai-msg bot"><div class="ai-bub ai-thinking">' +
        '<i></i><i></i><i></i><span style="margin-left:6px">正在分析平台数据…</span></div></div>';
    }
    box.innerHTML = h;
    box.scrollTop = box.scrollHeight;
  }
  function setCompose() {
    var b = document.getElementById("aiSend"); if (!b) return;
    b.disabled = S.busy; b.textContent = S.busy ? "分析中…" : "发送";
  }
  async function send(text, regen, intentOverride) {
    if (S.busy) return;
    var q = String(text || "").trim();
    if (regen) {
      // 重问 / 换个理解：复用上一轮问题，不重复追加用户消息
      while (S.messages.length && S.messages[S.messages.length - 1].role === "assistant") S.messages.pop();
      q = S.lastQuestion || q;
    }
    if (!q) return;
    if (!regen) {
      S.messages.push({ role: "user", content: q, at: Date.now() });
      S.lastQuestion = q;
    }
    var history = S.messages.slice(-13, -1).map(function (m) {
      return { role: m.role, content: m.content };
    });
    var vi = viewInfo();
    S.busy = true; persist(); renderMsgs(); setCompose();
    try {
      var r = await post("/api/ext/ai/chat", {
        question: q, history: history, template_id: S.templateId,
        intent_override: intentOverride || "", strict: !!S.strict,
        view: vi.view, context: S.ctx ? vi.context : "", data: S.data ? tableCsv() : "",
      });
      S.messages.push({ role: "assistant", content: r.answer, engine: r.engine,
        status: r.status, model: r.model, elapsed: r.elapsed,
        tokens: r.total_tokens, scene: r.scene, grounding: r.grounding,
        strict: r.strict, at: Date.now() });
      if (S.status && r.breaker) { S.status.breaker = r.breaker; renderStatus(); }
    } catch (e) {
      S.messages.push({ role: "assistant", content: "⚠ 请求失败：**" + e.message + "**\n\n请检查登录状态或稍后重试。",
        status: "error" });
    }
    S.busy = false; persist(); renderMsgs(); setCompose();
  }
  function onMsgClick(e) {
    var b = e.target.closest("button[data-op]"); if (!b) return;
    var op = b.getAttribute("data-op");
    if (op === "alt") {
      var key = b.getAttribute("data-alt");
      if (key && !S.busy) send("", true, key);
      return;
    }
    var m = S.messages[Number(b.getAttribute("data-msg"))]; if (!m) return;
    if (op === "copy") {
      var ta = document.createElement("textarea");
      ta.value = m.content; ta.style.cssText = "position:fixed;opacity:0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); notify("已复制回答"); }
      catch (err) { notify("复制失败", true); }
      ta.remove();
    } else if (op === "regen") {
      send(m.content, true);
    }
  }
  function renderQuicks() {
    var box = document.getElementById("aiQuicks"); if (!box) return;
    var items = [
      ["", "平台态势速览"], ["alert_rca", "告警根因"], ["log_digest", "日志异常"],
      ["health_review", "健康度短板"], ["monthly_report", "月报提纲"],
    ];
    box.innerHTML = items.map(function (it) {
      return '<button type="button" class="ai-quick' + (S.templateId === it[0] ? " on" : "") +
        '" data-tid="' + it[0] + '">' + esc(it[1]) + "</button>";
    }).join("");
  }
  function onQuickClick(e) {
    var b = e.target.closest("[data-tid]"); if (!b) return;
    S.templateId = b.getAttribute("data-tid");
    var t = (S.templates || []).find(function (x) { return x.id === S.templateId; });
    var el = document.getElementById("aiInput");
    if (el) { el.value = SUGGEST[S.templateId] || (t ? t.name + "：" : ""); el.focus(); }
    renderQuicks();
    notify(S.templateId ? ("已选用模板「" + (t ? t.name : S.templateId) + "」") : "已切换为自由问答");
  }

  /* ---------------- 模板 ---------------- */
  async function loadTemplates() {
    try {
      var r = await api("/api/ext/ai/templates");
      S.templates = r.templates || []; S.loaded = true;
      renderQuicks(); if (S.tab === "tpl") renderTemplates();
    } catch (e) { notify("模板加载失败：" + e.message, true); }
  }
  function renderTemplates() {
    var box = document.getElementById("aiTplPane"); if (!box) return;
    var h = '<h4>运维提示词模板（' + S.templates.length + '）</h4>';
    h += '<div class="ai-tools"><button type="button" data-tpop="new">＋ 新建自定义模板</button></div>';
    if (!S.templates.length) h += '<div class="ai-empty">暂无模板</div>';
    S.templates.forEach(function (t) {
      h += '<div class="ai-tpl"><div class="ai-tpl-h"><span>' + esc(t.icon || "✦") + '</span>' +
        '<b>' + esc(t.name) + '</b><span class="ai-cat">' + esc(t.category || "通用") + '</span>' +
        '<span class="ai-tpl-ops">' +
        '<button type="button" data-tuse="' + esc(t.id) + '">使用</button>' +
        (t.builtin ? "" :
          '<button type="button" data-tedit="' + esc(t.id) + '">编辑</button>' +
          '<button type="button" data-tdel="' + esc(t.id) + '">删除</button>') +
        '</span></div><p>' + esc(t.desc || "") + '</p>' +
        '<div class="ai-vars">' + (String(t.template || "").match(/\{\{\s*\w+\s*\}\}/g) || [])
          .map(function (v) { return "<span>" + esc(v) + "</span>"; }).join("") + '</div></div>';
    });
    h += '<div id="aiTplForm"></div>';
    box.innerHTML = h;
    box.onclick = onTplClick;
  }
  function tplForm(t) {
    var box = document.getElementById("aiTplForm"); if (!box) return;
    t = t || {};
    box.innerHTML = '<div class="ai-form"><h4 style="margin:0 0 4px">' +
      (t.id ? "编辑模板" : "新建自定义模板") + '</h4>' +
      '<label>名称</label><input id="aiTName" value="' + esc(t.name || "") + '" placeholder="如：值班晨会摘要">' +
      '<label>分类 / 图标</label><div style="display:flex;gap:6px">' +
      '<input id="aiTCat" value="' + esc(t.category || "自定义") + '" style="flex:2">' +
      '<input id="aiTIcon" value="' + esc(t.icon || "✦") + '" style="flex:1;max-width:64px"></div>' +
      '<label>说明</label><input id="aiTDesc" value="' + esc(t.desc || "") + '">' +
      '<label>提示词内容（可用 {{question}} {{context}} {{data}} {{view}}）</label>' +
      '<textarea id="aiTText" placeholder="请分析：{{question}}\n\n数据：{{data}}">' + esc(t.template || "") + '</textarea>' +
      '<div class="ai-frow"><button type="button" data-tpop="cancel">取消</button>' +
      '<button type="button" class="pri" data-tpop="save">保存模板</button></div></div>';
    S._editing = t.id || "";
    box.scrollIntoView({ block: "nearest" });
  }
  function onTplClick(e) {
    var b = e.target.closest("button"); if (!b) return;
    var use = b.getAttribute("data-tuse"), edit = b.getAttribute("data-tedit"),
        del = b.getAttribute("data-tdel"), op = b.getAttribute("data-tpop");
    if (use) {
      S.templateId = use; switchTab("chat"); renderQuicks();
      var el = document.getElementById("aiInput");
      if (el) { el.value = SUGGEST[use] || ""; el.focus(); }
      return;
    }
    if (edit) { tplForm(S.templates.find(function (x) { return x.id === edit; })); return; }
    if (op === "new") { tplForm(null); return; }
    if (op === "cancel") { document.getElementById("aiTplForm").innerHTML = ""; return; }
    if (op === "save") {
      var payload = {
        id: S._editing || "",
        name: (document.getElementById("aiTName") || {}).value || "",
        category: (document.getElementById("aiTCat") || {}).value || "自定义",
        icon: (document.getElementById("aiTIcon") || {}).value || "✦",
        desc: (document.getElementById("aiTDesc") || {}).value || "",
        template: (document.getElementById("aiTText") || {}).value || "",
      };
      post("/api/ext/ai/template/save", payload).then(function () {
        notify("模板已保存"); loadTemplates();
      }).catch(function (err) { notify("保存失败：" + err.message, true); });
      return;
    }
    if (del) {
      post("/api/ext/ai/template/delete", { id: del }).then(function () {
        notify("模板已删除"); if (S.templateId === del) S.templateId = "";
        loadTemplates();
      }).catch(function (err) { notify("删除失败：" + err.message, true); });
    }
  }

  /* ---------------- 用量 ---------------- */
  async function loadUsage() {
    try { S.usage = await api("/api/ext/ai/usage?days=7&limit=20"); }
    catch (e) { notify("用量加载失败：" + e.message, true); }
    renderUsage();
  }
  function bars(map, max) {
    var keys = Object.keys(map || {});
    if (!keys.length) return '<div class="ai-empty">暂无数据</div>';
    var mx = max || Math.max.apply(null, keys.map(function (k) { return map[k]; })) || 1;
    return keys.map(function (k) {
      return '<div class="ai-bar-row"><span class="ai-bl" title="' + esc(k) + '">' + esc(k) +
        '</span><div class="ai-bar"><i style="width:' + Math.max(3, map[k] / mx * 100) + '%"></i></div>' +
        '<span class="ai-bn">' + map[k] + "</span></div>";
    }).join("");
  }
  function renderUsage() {
    var box = document.getElementById("aiUsagePane"); if (!box) return;
    var u = S.usage;
    if (!u) { box.innerHTML = '<div class="ai-empty">加载中…</div>'; return; }
    var down = (u.fallback || 0) + (u.circuit_open || 0) + (u.error || 0);
    var h = '<div class="ai-tools">' +
      '<button type="button" data-uop="refresh">↻ 刷新</button>' +
      '<button type="button" data-uop="selftest">⌁ 连通性自检</button>' +
      (S.canAdmin ? '<button type="button" data-uop="clear">清空记录</button>' : "") + '</div>';
    h += '<div class="ai-kpis">' +
      kpi("总调用（近 7 天）", u.total, "") +
      kpi("大模型成功率", u.success_rate + "%", u.success_rate < 50 ? "warn" : "") +
      kpi("降级 / 熔断", down, down ? "warn" : "") +
      kpi("平均耗时", u.avg_elapsed + "s", "") +
      kpi("累计 tokens", u.total_tokens, "") +
      kpi("离线直接作答", u.offline, "") + "</div>";
    if (S.probe) {
      var p = S.probe;
      h += '<div class="ai-probe"><b>最近自检</b> · ' + esc(p.checked_at || "") + '<br>' +
        '<span class="' + (p.ok ? "good" : "bad") + '">' + (p.ok ? "● 连通成功" : "● " + esc(p.msg || "未连通")) + '</span><br>' +
        "端点：<code>" + esc(p.endpoint || "未配置") + "</code> · 模型：<code>" + esc(p.model || "-") + "</code>" +
        (p.elapsed != null ? " · 耗时 " + p.elapsed + "s" : "") +
        (p.detail ? '<br><span style="color:#93a49a">' + esc(p.detail) + "</span>" : "") + "</div>";
    }
    h += '<div class="ai-sec">按引擎</div>' + bars(u.by_engine);
    h += '<div class="ai-sec">按场景 / 模板</div>' + bars(u.by_scene);
    if ((u.by_day || []).length) {
      var mx = Math.max.apply(null, u.by_day.map(function (d) { return d.total; })) || 1;
      h += '<div class="ai-sec">近 7 天调用趋势</div><div class="ai-days">' +
        u.by_day.map(function (d) {
          return '<div class="ai-day" title="' + d.day + "：成功 " + d.success + " / 降级 " + d.fallback +
            '"><div class="ai-dbar" style="height:' + Math.max(2, d.total / mx * 46) + 'px"></div>' +
            "<span>" + esc(d.day) + "</span></div>";
        }).join("") + "</div>";
    }
    h += '<div class="ai-sec">最近调用</div>';
    if (!(u.recent || []).length) h += '<div class="ai-empty">暂无调用记录</div>';
    else {
      h += '<table class="ai-log"><thead><tr><th>时间</th><th>场景</th><th>引擎</th><th>状态</th><th>耗时</th></tr></thead><tbody>' +
        u.recent.map(function (r) {
          return "<tr><td>" + esc(r.ts) + "</td><td>" + esc(r.scene) + "</td><td>" + esc(r.engine) +
            "</td><td" + (r.status === "success" ? "" : ' class="err"') + ">" + esc(r.status) +
            "</td><td>" + esc(r.elapsed) + "s</td></tr>";
        }).join("") + "</tbody></table>";
    }
    box.innerHTML = h;
    box.onclick = function (e) {
      var b = e.target.closest("button[data-uop]"); if (!b) return;
      var op = b.getAttribute("data-uop");
      if (op === "refresh") loadUsage();
      else if (op === "selftest") runSelftest();
      else if (op === "clear") {
        post("/api/ext/ai/usage/clear", {}).then(function () {
          notify("调用记录已清空"); S.usage = null; loadUsage();
        }).catch(function (err) { notify("清空失败：" + err.message, true); });
      }
    };
  }
  function kpi(k, v, cls) {
    return '<div class="ai-kpi"><div class="k">' + esc(k) + '</div><div class="v ' + cls + '">' + esc(v) + "</div></div>";
  }
  async function runSelftest() {
    notify("正在发起连通性自检…");
    try {
      var r = await post("/api/ext/ai/selftest", {});
      S.probe = r.probe;
      if (S.status && r.probe && r.probe.breaker) S.status.breaker = r.probe.breaker;
      renderStatus();
      notify(r.probe.ok ? "大模型连通成功" : ("自检未通过：" + (r.probe.msg || "")), !r.probe.ok);
      if (S.tab === "usage") { S.usage = null; loadUsage(); }
      else renderUsage();
    } catch (e) { notify("自检失败：" + e.message, true); }
  }

  /* ---------------- 入口与快捷键 ---------------- */
  function buildEntry() {
    var bar = document.querySelector(".topbar-right");
    if (bar && !document.getElementById("aiBtn")) {
      var b = document.createElement("button");
      b.id = "aiBtn"; b.className = "btn-ghost";
      b.title = "打开 AI 运维助手（Ctrl/⌘ + J）";
      b.innerHTML = "✦ AI 助手";
      b.onclick = function () { toggle(true); };
      bar.insertBefore(b, bar.firstChild);
    } else if (!bar && !IN_FRAME && !document.getElementById("aiFab")) {
      var f = document.createElement("button");
      f.id = "aiFab"; f.title = "打开 AI 运维助手（Ctrl/⌘ + J）";
      f.innerHTML = "✦<span class='ai-pulse'></span>";
      f.onclick = function () { toggle(true); };
      document.body.appendChild(f);
    }
  }
  function start() {
    buildEntry();
    document.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && (e.key || "").toLowerCase() === "j") {
        e.preventDefault(); toggle(); return;
      }
      if (e.key === "Escape" && S.open) { toggle(false); }
    });
    // 跨 iframe：能力页内也可通过父窗口按钮唤起（同源）
    window.addEventListener("message", function (e) {
      if (e.data === "ops:ai:toggle") toggle(true);
    });
    window.OpsAI = { open: function () { toggle(true); }, close: function () { toggle(false); },
                     send: function (q) { toggle(true); send(q); } };
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
