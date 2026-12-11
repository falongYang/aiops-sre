/* 智能运维工作台 v2 —— 全模块核心态势 + 可解释运行分析
   数据由 /api/view?module=workbench&sub=overview 一次性返回（type=workbench）。
   本文件只做渲染与交互，不自行造数；所有算法说明来自后端 formulas 字段。 */
(function () {
  "use strict";

  var AMBER = "#FF9F40", RED = "#E84C3D", BLUE = "#4A90D9";
  function brandColor() { return window.DS ? (DS.get("brand") || "#0A7F4B") : "#0A7F4B"; }
  var tipEl = null, resizeTimer = null, autoTimer = null, lastCtx = null, autoOn = false;

  /* T4.3 值班工作台样式（幂等注入）：以人为中心的聚合入口 */
  if (!document.getElementById("wb-duty-style")) {
    var ds = document.createElement("style");
    ds.id = "wb-duty-style";
    ds.textContent =
      ".wb-duty{margin:14px 0;padding:14px 16px;border:1px solid #d8e2da;border-radius:12px;" +
      "background:linear-gradient(90deg,#f2faf5,#fbfdfc);display:flex;flex-wrap:wrap;" +
      "gap:12px;align-items:center}" +
      ".wb-duty-head{font-size:14px;font-weight:650;color:#123c27;min-width:200px}" +
      ".wb-duty-sub{display:block;font-size:11px;color:#6b7a71;font-weight:400;margin-top:3px}" +
      ".wb-duty-cells{display:flex;gap:10px;flex:1;min-width:260px;justify-content:flex-end}" +
      ".wb-duty-cell{border:1px solid #d8e2da;border-radius:10px;background:#fff;padding:8px 14px;" +
      "cursor:pointer;text-align:center;transition:all .15s;min-width:96px}" +
      ".wb-duty-cell:hover{border-color:var(--ds-brand,#0A7F4B);box-shadow:0 2px 10px color-mix(in srgb, var(--ds-brand,#0A7F4B) 14%, transparent)}" +
      ".wb-duty-cell b{display:block;font-size:20px;color:#123c27;line-height:1.15}" +
      ".wb-duty-cell span{font-size:10.5px;color:#6b7a71}" +
      ".wb-duty-cell.hot b{color:#E84C3D}" +
      "@media(max-width:860px){.wb-duty-cells{justify-content:flex-start}}";
    document.head.appendChild(ds);
  }

  /* R4 服务台 / 可靠性卡片样式（幂等注入） */
  if (!document.getElementById("wb-ops-style")) {
    var os = document.createElement("style");
    os.id = "wb-ops-style";
    os.textContent =
      ".wb-ops{margin:14px 0;display:grid;grid-template-columns:1.15fr 1fr;gap:14px}" +
      ".wb-ops-card{border:1px solid #d8e2da;border-radius:12px;background:#fff;padding:14px 16px;min-width:0}" +
      ".wb-ops-h{display:flex;align-items:center;gap:8px;font-size:14px;font-weight:650;color:#123c27}" +
      ".wb-ops-h .x{margin-left:auto;font-size:11px;font-weight:400;color:#6b7a71}" +
      ".wb-ops-cells{display:flex;gap:10px;margin-top:12px;flex-wrap:wrap}" +
      ".wb-ops-cell{flex:1;min-width:86px;border:1px solid #e3ebe6;border-radius:10px;background:#fafcfb;" +
      "padding:9px 12px;cursor:pointer;text-align:center;transition:all .15s}" +
      ".wb-ops-cell:hover{border-color:var(--ds-brand,#0A7F4B);box-shadow:0 2px 10px color-mix(in srgb,var(--ds-brand,#0A7F4B) 12%,transparent)}" +
      ".wb-ops-cell b{display:block;font-size:20px;line-height:1.15;color:#123c27}" +
      ".wb-ops-cell span{font-size:10.5px;color:#6b7a71}" +
      ".wb-ops-cell.hot b{color:#E84C3D}" +
      ".wb-ops-list{margin-top:12px;border-top:1px dashed #e3ebe6;padding-top:8px}" +
      ".wb-ops-item{display:flex;gap:8px;align-items:center;padding:6px 4px;border-radius:8px;cursor:pointer;" +
      "font-size:12px;color:#374151}" +
      ".wb-ops-item:hover{background:#f2faf5}" +
      ".wb-ops-item .p{font-size:10px;font-weight:600;color:#E84C3D;min-width:26px}" +
      ".wb-ops-item .t{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
      ".wb-ops-item .s{font-size:10px;color:#9ca3af}" +
      ".wb-ops-empty{font-size:11.5px;color:#9ca3af;margin-top:10px}" +
      ".wb-ops-tag{display:inline-block;font-size:10px;padding:1px 6px;border-radius:6px;background:#eef7f1;color:#0A7F4B}" +
      "@media(max-width:980px){.wb-ops{grid-template-columns:1fr}}";
    document.head.appendChild(os);
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function n(v, d) { var x = parseFloat(v); return isNaN(x) ? (d || 0) : x; }
  function fmt(v) { return String(v == null ? "-" : v); }
  function qm(text) {
    if (!text) return "";
    return '<span class="wb-qm" data-tip="' + esc(text) + '">?</span>';
  }
  function toneColor(t) { return t === "bad" ? RED : t === "warn" ? AMBER : brandColor(); }

  // ---------------- T4.3 值班卡（以人为中心的聚合入口） ----------------
  function dutyCell(label, v, mod, sub) {
    var hot = n(v) > 0;
    return '<button type="button" class="wb-duty-cell' + (hot ? " hot" : "") +
      '" data-mod="' + esc(mod) + '" data-sub="' + esc(sub) + '" title="点击进入处理">' +
      "<b>" + esc(v == null ? 0 : v) + "</b><span>" + esc(label) + "</span></button>";
  }
  function dutyHtml(oc) {
    if (!oc || !oc.primary) return "";
    return '<div class="wb-duty"><div class="wb-duty-head">🧑‍🔧 我的值班 · ' + esc(oc.primary) +
      '<span class="wb-duty-sub">主值班（' + esc(oc.primary_group || "") + '）· 下一班 ' +
      esc(oc.primary_next || "—") + " · 备值班 " + esc(oc.backup || "—") +
      " · 本班次至 " + esc(oc.shift_end || "—") + "</span></div>" +
      '<div class="wb-duty-cells">' +
      dutyCell("待处理工单", oc.my_todos, "alert", "ticket") +
      dutyCell("燃尽风险 SLO", oc.burn_risk, "sre", "slo") +
      dutyCell("待处理告警簇", oc.clusters, "alert", "smart") +
      "</div></div>";
  }

  // ---------------- 悬浮解释框（全局单例） ----------------
  function tip() {
    if (!tipEl) {
      tipEl = document.createElement("div");
      tipEl.className = "wb-tip";
      document.body.appendChild(tipEl);
    }
    return tipEl;
  }
  function placeTip(anchor, box) {
    var r = anchor.getBoundingClientRect();
    box.style.display = "block";
    var w = box.offsetWidth, h = box.offsetHeight;
    var left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left + r.width / 2 - w / 2));
    var top = r.bottom + 9;
    if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 9);
    box.style.left = left + "px";
    box.style.top = top + "px";
  }
  document.addEventListener("mouseover", function (e) {
    var q = e.target.closest ? e.target.closest(".wb-qm") : null;
    if (!q) return;
    var box = tip();
    box.textContent = q.getAttribute("data-tip") || "";
    placeTip(q, box);
  });
  document.addEventListener("mouseout", function (e) {
    var q = e.target.closest ? e.target.closest(".wb-qm") : null;
    if (q && tipEl) tipEl.style.display = "none";
  });
  window.addEventListener("scroll", function () { if (tipEl) tipEl.style.display = "none"; }, true);

  // ---------------- 迷你趋势线 ----------------
  // 汇总类图表统一收拢到「报表中心 · 汇总图表中心」，工作台 KPI 卡仅保留数值与环比。
  function spark() { return ""; }

  // ---------------- 运行趋势明细表 ----------------
  // 汇总类折线图已统一收拢到「报表中心 · 汇总图表中心」，此处以逐日明细表呈现同一份数据。
  function drawTrend(svgHost, trend, anomalies) {
    if (!svgHost) return;
    var labels = trend.labels || [], series = trend.series || [];
    if (!labels.length || !series.length) {
      svgHost.innerHTML = '<div class="wb-empty">暂无趋势数据</div>';
      return;
    }
    var marks = {};
    (anomalies || []).forEach(function (a) { marks[a.date] = a; });
    var head = "<tr><th>日期</th>" + series.map(function (s) {
      return "<th>" + esc(s.label || s.key) + (s.unit ? "（" + esc(s.unit) + "）" : "") + "</th>";
    }).join("") + "<th>标记</th></tr>";
    var rows = labels.map(function (l, i) {
      return "<tr><td>" + esc(l) + "</td>" + series.map(function (s) {
        var v = (s.values || [])[i];
        return "<td>" + esc(v == null ? "—" : v) + "</td>";
      }).join("") + "<td>" + (marks[l] ? "异常 z=" + esc(marks[l].z) : "—") + "</td></tr>";
    }).join("");
    svgHost.innerHTML = '<div class="dt-scroll"><table class="dt-tbl"><thead>' + head +
      "</thead><tbody>" + rows + "</tbody></table></div>";
  }

  // ---------------- 片段渲染 ----------------
  function kpiHtml(k, F) {
    var d = k.delta, dc = "flat", dt = "—";
    if (d !== null && d !== undefined) {
      dc = d > 0.5 ? "up" : d < -0.5 ? "down" : "flat";
      dt = (d > 0 ? "+" : "") + d + "%";
    }
    var col = toneColor(k.tone);
    return '<div class="wb-kpi ' + esc(k.tone || "good") + '" data-mod="' + esc(k.link && k.link.module) +
      '" data-sub="' + esc(k.link && k.link.sub) + '">' +
      '<div class="kpi-top">' + esc(k.label) + (k.key === "errrate" ? qm(F.log_health) : "") + '</div>' +
      '<div class="kpi-main"><span class="kpi-val">' + esc(fmt(k.value)) + '</span><span class="kpi-unit">' + esc(k.unit) +
      '</span><span class="kpi-delta ' + dc + '">' + dt + '</span></div>' +
      '<div class="kpi-foot"><span class="kpi-sub">' + esc(k.sub) + '</span>' +
      spark(k.spark, col) + '</div></div>';
  }

  function healthHtml(h, F) {
    var dims = (h.dimensions || []).map(function (d) {
      var col = n(d.score) >= 80 ? brandColor() : n(d.score) >= 65 ? AMBER : RED;
      return '<div class="wb-dim"><div class="wb-dim-top"><span class="wb-dim-name">' + esc(d.label) +
        '<span class="wb-dim-w">' + Math.round(n(d.weight) * 100) + '%</span></span>' +
        '<span class="wb-dim-score">' + d.score + '</span></div>' +
        '<div class="wb-dim-bar"><i style="width:' + Math.max(0, Math.min(100, n(d.score))) +
        '%;background:' + col + '" title="' + esc(d.why) + '"></i></div></div>';
    }).join("");
    var loss = (h.deductions || []).map(function (d, i) {
      return (i ? '<br>' : '') + '<b>' + esc(d.label) + '</b> −' + d.lost + ' 分：' + esc(d.why);
    }).join("");
    return '<div class="wb-card"><div class="wb-card-h"><span class="wb-card-t">综合健康度</span>' +
      qm(F.health) + '<span class="wb-card-x">五维加权 · 0-100</span></div>' +
      '<div class="wb-health-top"><div style="min-width:118px;text-align:center;padding:8px 18px;' +
      'border-right:1px solid #eef0f2"><div class="wb-ring-num" style="color:' + h.color + '">' +
      h.score + '</div><div class="wb-ring-grade" style="color:' + h.color + '">' +
      esc(h.grade) + '</div><div style="font-size:10px;color:#9ca3af;margin-top:4px">百分制</div></div>' +
      '<div class="wb-health-meta">当前评级 <strong>' + esc(h.grade) + '</strong><br>' +
      '评分口径：可用性 / 告警压力 / 日志 / SLO / 处置效率<br>' +
      '<span style="color:#9ca3af">悬停维度条可查看计算依据</span></div></div>' +
      '<div class="wb-dims">' + dims + '</div>' +
      '<div class="wb-loss">主要失分项' + qm("扣分 =(100 − 维度分) × 权重，按扣分从大到小排序，用于定位最值得优先改进的一项。") +
      '<br>' + loss + '</div></div>';
  }

  function trendHtml(t, a, A, F) {
    var chips = [
      '<span class="wb-chip b">趋势 ' + esc(A.trend_text) + '（b=' + A.slope + ' 起/天）</span>',
      '<span class="wb-chip ' + (n(A.correlation) >= 0.6 ? "r" : "g") + '">告警×错误 r=' + A.correlation + '</span>',
      '<span class="wb-chip">μ=' + A.mean_alerts + ' σ=' + A.sigma + '</span>',
      '<span class="wb-chip ' + ((a || []).length ? "r" : "g") + '">异常日 ' + (a || []).length + ' 个</span>'
    ].join("");
    return '<div class="wb-card"><div class="wb-card-h"><span class="wb-card-t">运行趋势明细</span>' +
      qm("逐日明细数据；汇总类趋势图已统一收拢到报表中心 · 汇总图表中心。") +
      '<span class="wb-card-x">近 ' + (t.labels || []).length + ' 日 · ' + (t.series || []).length + ' 项指标</span></div>' +
      '<div id="wbTrendSvg" style="width:100%"></div>' +
      '<div class="wb-trend-note">' + chips + '</div></div>';
  }

  function analysisHtml(d, F) {
    var cmp = d.compare || {}, A = d.analysis || {}, dist = d.distribution || {};
    var C = A.concentration || {};
    var cmpRows = (cmp.items || []).map(function (it) {
      var dv = it.delta, good = dv === null || dv === undefined ? null :
        (it.good_when === "up" ? dv > 0 : dv < 0);
      var cls = good === null ? "flat" : good ? "good" : "bad";
      var txt = dv === null || dv === undefined ? "—" : (dv > 0 ? "+" : "") + dv + "%";
      return '<div class="wb-cmp-row"><span class="wb-cmp-l">' + esc(it.label) + '</span>' +
        '<span class="wb-cmp-v">' + it.prev + ' → ' + it.cur + esc(it.unit) + '</span>' +
        '<span class="wb-cmp-d ' + cls + '">' + txt + '</span></div>';
    }).join("");
    var anom = d.anomalies || [];
    var anomRows = anom.length ? anom.map(function (x) {
      return '<div class="wb-an-li"><span class="n">' + esc(x.date) + '</span><span>' + esc(x.level) +
        ' ' + x.value + ' 起</span><span class="v" style="color:' + (x.z > 0 ? RED : BLUE) + '">z=' + x.z + '</span></div>';
    }).join("") : '<div class="wb-empty">窗口内未检出显著偏离（|z| &lt; 1.6）</div>';
    var dep = (dist.dept || []).slice().sort(function (a, b) { return b.value - a.value; }).slice(0, 5);
    var bars = dep.length ? '<table class="dt-tbl"><thead><tr><th>部门</th><th>告警数</th></tr></thead><tbody>' +
      dep.map(function (x) { return "<tr><td>" + esc(x.name) + "</td><td>" + esc(x.value) + "</td></tr>"; }).join("") +
      "</tbody></table>" : '<div class="wb-empty">暂无部门分布数据</div>';
    var lv = dist.level || [];
    var lvRows = lv.map(function (x) {
      return '<div class="wb-an-li"><span class="n">' + esc(x.name) + '</span><span class="v">' + x.value + ' 起</span></div>';
    }).join("") || '<div class="wb-empty">近 7 日无告警记录</div>';
    return '' +
      '<div class="wb-card wb-an"><div class="wb-an-h">环比对比' + qm(F.compare) +
      '<span style="margin-left:auto;font-size:10.5px">' + esc(cmp.period) + '</span></div>' +
      '<div class="wb-cmp">' + cmpRows + '</div></div>' +
      '<div class="wb-card wb-an"><div class="wb-an-h">异常检测' + qm(F.zscore) + '</div>' +
      '<div class="wb-an-num">' + anom.length + '<small>个异常日 · |z|≥1.6</small></div>' +
      '<div class="wb-an-list" style="margin-top:10px">' + anomRows + '</div></div>' +
      '<div class="wb-card wb-an"><div class="wb-an-h">告警分布' + qm(F.cr3) + '</div>' +
      '<div class="wb-an-num">' + (C.cr3 || 0) +
      '<small>% CR3 · ' + esc(C.level || "较均衡") + '</small></div>' +
      '<div style="margin-top:10px">' + bars + '</div>' +
      '<div style="font-size:10.5px;color:#9ca3af;margin-top:6px">按部门告警数降序，点击模块卡片可下钻</div></div>' +
      '<div class="wb-card wb-an"><div class="wb-an-h">相关性与波动' + qm(F.pearson) + '</div>' +
      '<div class="wb-an-num">' + A.correlation + '<small>Pearson r</small></div>' +
      '<div class="wb-an-list" style="margin-top:10px">' +
      '<div class="wb-an-li"><span class="n">趋势斜率</span><span class="v">' + A.slope + ' 起/天' + qm(F.slope) + '</span></div>' +
      '<div class="wb-an-li"><span class="n">标准差 σ</span><span class="v">' + A.sigma + '</span></div>' +
      '<div class="wb-an-li"><span class="n">日均告警</span><span class="v">' + A.mean_alerts + ' 起</span></div>' +
      '<div class="wb-an-li"><span class="n">告警级别</span><span class="v">' + lv.length + ' 类</span></div>' +
      '</div><div style="font-size:11px;color:#6b7280;line-height:1.6;margin-top:8px">' +
      esc(A.correlation_text) + '；' + esc(A.trend_text) + '。</div>' +
      '<div style="margin-top:8px">' + lvRows + '</div></div>';
  }

  function moduleHtml(m) {
    var metrics = (m.metrics || []).map(function (x) {
      return '<div class="wb-mod-m"><span class="l">' + esc(x.label) + '</span><span class="v">' + esc(fmt(x.value)) + '</span></div>';
    }).join("");
    var prog = m.progress ? '<div class="wb-mod-prog"><span>' + esc(m.progress.label) + '</span>' +
      '<span class="wb-prog"><i style="width:' + Math.max(0, Math.min(100, n(m.progress.pct))) + '%"></i></span>' +
      '<span>' + n(m.progress.pct) + '%</span></div>' : '<span></span>';
    return '<div class="wb-mod" data-mod="' + esc(m.link && m.link.module) + '" data-sub="' + esc(m.link && m.link.sub) + '">' +
      '<div class="wb-mod-h"><span class="wb-mod-ico">' + esc(m.icon) + '</span>' +
      '<span class="wb-mod-title">' + esc(m.title) + '</span><span class="wb-mod-tone ' + esc(m.tone) + '"></span>' +
      '<span class="wb-mod-go">›</span></div>' +
      '<div class="wb-mod-main"><span class="l">' + esc(m.headline.label) + '</span>' +
      '<span class="v">' + esc(fmt(m.headline.value)) + '</span><span class="u">' + esc(m.headline.unit) + '</span></div>' +
      '<div class="wb-mod-metrics">' + metrics + '</div>' +
      '<div class="wb-mod-note">' + esc(m.note) + '</div>' +
      '<div class="wb-mod-foot">' + prog + spark(m.spark, toneColor(m.tone), 58, 20) + '</div></div>';
  }

  function insightsHtml(d) {
    var list = (d.insights || []).map(function (x) {
      return '<div class="wb-ins" data-mod="' + esc(x.link && x.link.module) + '" data-sub="' + esc(x.link && x.link.sub) + '">' +
        '<span class="wb-ins-lv lv-' + esc(x.level) + '">' + esc(x.level) + '</span>' +
        '<div class="wb-ins-body"><div class="wb-ins-t">' + esc(x.title) +
        '<span class="wb-ins-tag">' + esc(x.tag) + '</span>' + qm(x.algo) + '</div>' +
        '<div class="wb-ins-d">' + esc(x.detail) + '</div>' +
        '<div class="wb-ins-e">' + esc(x.evidence) + '</div></div></div>';
    }).join("") || '<div class="wb-empty">暂无洞察结论</div>';
    return '<div class="wb-card"><div class="wb-card-h"><span class="wb-card-t">智能洞察</span>' +
      qm("洞察由环比、Z-score 异常检测、最小二乘趋势、Pearson 相关、CR3 集中度与五维健康度共同生成；每条结论均附证据公式与算法说明（悬停 ？ 查看）。") +
      '<span class="wb-card-x">' + (d.insights || []).length + ' 条 · 点击查看对应模块</span></div>' +
      '<div class="wb-ins-list">' + list + '</div></div>';
  }

  function sideHtml(d, F) {
    var todos = (d.todos || []).map(function (t) {
      var c = t.level === "高" ? "h" : t.level === "中" ? "m" : "l";
      return '<div class="wb-todo ' + c + '" data-mod="' + esc(t.link && t.link.module) + '" data-sub="' +
        esc(t.link && t.link.sub) + '"><span class="n">' + esc(t.name) + '</span>' +
        '<span class="c">' + t.count + '</span></div>';
    }).join("");
    var comps = (d.components || []).map(function (c) {
      var off = ["在线", "运行中", "已接入"].indexOf(c.status) < 0;
      return '<div class="wb-comp-i' + (off ? " off" : "") + '" title="' + esc(c.detail) + '"><i></i>' +
        esc(c.name) + ' · ' + esc(c.status) + '</div>';
    }).join("");
    var cs = d.config_summary || {};
    var cfgRows = (cs.detail || []).slice().sort(function (a, b) { return b.total - a.total; }).slice(0, 5).map(function (x) {
      var pct = x.total ? n(x.enabled) / n(x.total) * 100 : 0;
      return "<tr><td>" + esc(x.title) + "</td><td>" + esc(x.total) + "</td><td>" +
        esc(x.enabled) + "</td><td>" + pct.toFixed(1) + "%</td></tr>";
    }).join("");
    if (cfgRows) cfgRows = '<table class="dt-tbl"><thead><tr><th>类别</th><th>总数</th><th>已启用</th>' +
      "<th>启用率</th></tr></thead><tbody>" + cfgRows + "</tbody></table>";
    var acts = (d.activity || []).map(function (a) {
      return '<div class="wb-act"><span class="t">' + esc(a.time) + '</span>' +
        '<span class="a" title="' + esc(a.detail) + '">' + esc(a.user) + ' · ' + esc(a.action) + '</span></div>';
    }).join("") || '<div class="wb-empty">暂无操作记录</div>';
    return '<div class="wb-side">' +
      '<div class="wb-card"><div class="wb-card-h"><span class="wb-card-t">待办聚焦</span>' +
      qm(F.efficiency) + '<span class="wb-card-x">按优先级</span></div>' +
      '<div class="wb-todos">' + todos + '</div></div>' +
      '<div class="wb-card"><div class="wb-card-h"><span class="wb-card-t">平台组件</span>' +
      '<span class="wb-card-x">' + (d.components || []).length + ' 项</span></div>' +
      '<div class="wb-comp">' + comps + '</div></div>' +
      '<div class="wb-card"><div class="wb-card-h"><span class="wb-card-t">配置中心</span>' +
      '<span class="wb-card-x">' + (cs.kinds || 0) + ' 类 / ' + (cs.total || 0) + ' 项</span></div>' +
      '<div style="font-size:11.5px;color:#4b5563;margin-bottom:9px">已启用 <b style="color:#000">' +
      (cs.enabled || 0) + '</b> 项，启用率 ' + (cs.total ? Math.round(n(cs.enabled) / n(cs.total) * 100) : 0) + '%</div>' +
      cfgRows + '</div>' +
      '<div class="wb-card"><div class="wb-card-h"><span class="wb-card-t">最近操作</span>' +
      '<span class="wb-card-x">审计留痕</span></div>' + acts + '</div></div>';
  }

  var FORMULA_LABELS = {
    health: "综合健康度", availability: "系统可用性", alert_pressure: "告警压力",
    log_health: "日志健康", slo: "SLO 达标", efficiency: "处置效率",
    compare: "环比变化", zscore: "Z-score 异常检测", slope: "趋势斜率",
    pearson: "Pearson 相关系数", cr3: "CR3 集中度", baseline: "历史基线生成"
  };
  function formulasHtml(F) {
    var items = Object.keys(F || {}).map(function (k) {
      return '<div class="wb-fitem"><div class="wb-ft">' + esc(FORMULA_LABELS[k] || k) + qm(F[k]) + '</div>' +
        '<div class="wb-fd">' + esc(F[k]) + '</div></div>';
    }).join("");
    return '<div class="wb-card wb-formulas" id="wbFormulas" style="display:none">' +
      '<div class="wb-card-h"><span class="wb-card-t">算法与口径字典</span>' +
      '<span class="wb-card-x">全部分析结论的计算逻辑 · 共 ' + Object.keys(F || {}).length + ' 项</span></div>' +
      '<div class="wb-fgrid">' + items + '</div></div>';
  }

  // ---------------- R4 服务台 / 可靠性卡片 ----------------
  function opsCell(label, v, url, hot) {
    return '<button type="button" class="wb-ops-cell' + (hot && n(v) > 0 ? " hot" : "") +
      '" data-url="' + esc(url) + '" title="点击进入处理">' +
      "<b>" + esc(v == null ? 0 : v) + "</b><span>" + esc(label) + "</span></button>";
  }
  function itsmList(items) {
    if (!items || !items.length) return '<div class="wb-ops-empty">暂无待处理工单</div>';
    return '<div class="wb-ops-list">' + items.map(function (it) {
      return '<div class="wb-ops-item" data-url="' + esc(it.url || "/itsm-console?tab=tickets&solo=ITSM") + '">' +
        '<span class="p">' + esc(it.priority || "—") + '</span>' +
        '<span class="t">' + esc(it.code || "") + " " + esc(it.title || "") + '</span>' +
        '<span class="s">' + esc(it.sla === "breached" ? "SLA 超时" : it.sla === "at_risk" ? "SLA 风险" : "") + '</span></div>';
    }).join("") + "</div>";
  }
  function sreList(kind, items) {
    if (!items || !items.length) {
      return '<div class="wb-ops-empty">' +
        (kind === "p1" ? "当前无 P1 事故" : kind === "esc" ? "无待确认升级" : "无 SLO 风险") + "</div>";
    }
    return '<div class="wb-ops-list">' + items.map(function (it) {
      if (kind === "p1") {
        return '<div class="wb-ops-item" data-url="/sre-console?sec=escalation&solo=SRE">' +
          '<span class="p">' + esc(it.severity || "P1") + '</span>' +
          '<span class="t">' + esc(it.title || it.ref || "") + '</span>' +
          '<span class="s">' + esc(it.service || "") + '</span></div>';
      }
      if (kind === "esc") {
        return '<div class="wb-ops-item" data-url="/sre-console?sec=escalation&solo=SRE">' +
          '<span class="p">' + (it.overdue ? "超时" : "第" + esc(it.step || 1) + "级") + '</span>' +
          '<span class="t">' + esc(it.incident_ref || "") + '</span>' +
          '<span class="s">' + esc(it.role || it.policy_name || "") + '</span></div>';
      }
      return '<div class="wb-ops-item" data-url="/sre-console?sec=slo&solo=SRE">' +
        '<span class="p">' + esc((it.risk_slos || []).length) + '</span>' +
        '<span class="t">' + esc(it.service || "") + " " + esc(it.name || "") + '</span>' +
        '<span class="s">' + esc(it.owner || "") + '</span></div>';
    }).join("") + "</div>";
  }
  function opsHtml(d) {
    var i = d.itsm, s = d.sre;
    if (!i && !s) return "";
    i = i || {}; s = s || {};
    return '<div class="wb-ops">' +
      '<div class="wb-ops-card"><div class="wb-ops-h">🗂️ ITSM 服务台' +
      '<span class="x">待办 / 积压 / SLA 风险 / 今日关闭</span></div>' +
      '<div class="wb-ops-cells">' +
      opsCell("我的待办", i.my_todo, "/itsm-console?tab=tickets&mine=1&solo=ITSM", true) +
      opsCell("队列积压", i.queue_backlog, "/itsm-console?tab=queues&solo=ITSM", true) +
      opsCell("SLA 风险", i.sla_risk, "/itsm-console?tab=tickets&overdue=1&solo=ITSM", true) +
      opsCell("今日关闭", i.closed_today, "/itsm-console?tab=stats&solo=ITSM", false) +
      "</div>" + itsmList(i.todo_items) + "</div>" +
      '<div class="wb-ops-card"><div class="wb-ops-h">🛡️ SRE 可靠性' +
      '<span class="x">左列事故，右侧升级与 SLO 风险</span></div>' +
      '<div class="wb-ops-cells">' +
      opsCell("P1 事故", s.p1_incidents, "/sre-console?sec=escalation&solo=SRE", true) +
      opsCell("升级待确认", s.pending_escalations, "/sre-console?sec=escalation&solo=SRE", true) +
      opsCell("SLO 风险", s.slo_risks, "/sre-console?sec=slo&solo=SRE", true) +
      "</div>" +
      sreList("p1", s.p1_items) + sreList("esc", s.escalation_items) +
      sreList("slo", s.slo_items) + "</div></div>";
  }

  // ---------------- 主渲染 ----------------
  function render(host, d, ctx) {
    lastCtx = ctx || {};
    window.__WB_DATA = d;
    if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
    var F = d.formulas || {};
    var days = n(d.window_days, 14);
    var opts = [7, 14, 30].map(function (x) {
      return '<option value="' + x + '"' + (x === days ? " selected" : "") + '>近 ' + x + ' 日</option>';
    }).join("");
    host.innerHTML = '<div class="wb">' +
      '<div class="wb-head"><div><div class="wb-title"><span class="wb-dot"></span>' + esc(d.title) +
      qm(F.health) + '</div><div class="wb-sub">' + esc(d.desc) + ' · 租户 <b>' + esc(d.tenant_name) +
      '</b> · ' + (d.modules || []).length + ' 个业务模块 / ' + (d.capabilities || []).length + ' 项能力</div></div>' +
      '<div class="wb-actions"><label class="wb-auto"><input type="checkbox" id="wbAuto"' +
      (autoOn ? " checked" : "") + '> 60s 自动刷新</label>' +
      '<select class="wb-sel" id="wbDays">' + opts + '</select>' +
      '<button type="button" class="wb-btn ghost" id="wbDict">算法字典</button>' +
      '<button type="button" class="wb-btn ghost" id="wbPrint">打印 / 导出</button>' +
      '<button type="button" class="wb-btn" id="wbRefresh">刷新数据</button></div></div>' +
      '<div class="wb-kpis">' + (d.kpis || []).map(function (k) { return kpiHtml(k, F); }).join("") + '</div>' +
      dutyHtml(d.oncall) +
      opsHtml(d) +
      '<div class="wb-row a">' + healthHtml(d.health || {}, F) + trendHtml(d.trend || {}, d.anomalies, d.analysis || {}, F) + '</div>' +
      '<div class="wb-sec-h"><h3>运行分析</h3><span>环比 · 异常 · 分布 · 相关性，全部结论可解释</span></div>' +
      '<div class="wb-analysis">' + analysisHtml(d, F) + '</div>' +
      '<div class="wb-sec-h"><h3>模块核心态势</h3><span>共 ' + (d.modules || []).length +
      ' 个模块 · 展示各模块主指标与关键分项，点击卡片进入对应功能</span></div>' +
      '<div class="wb-modules">' + (d.modules || []).map(moduleHtml).join("") + '</div>' +
      '<div class="wb-row b">' + insightsHtml(d) + sideHtml(d, F) + '</div>' +
      formulasHtml(F) +
      '<div class="wb-foot"><span>📌 ' + esc(d.data_note) + '</span>' +
      '<span>生成时间 <b>' + esc(d.generated) + '</b></span>' +
      '<span>数据口径 <b>' + days + ' 日窗口</b></span>' +
      '<span>分析算法 <b>' + Object.keys(F).length + ' 项</b></span></div></div>';

    drawTrend(host.querySelector("#wbTrendSvg"), d.trend || {}, d.anomalies);

    // 图例开关
    host.querySelectorAll(".wb-lg").forEach(function (b) {
      b.addEventListener("click", function () {
        var off = b.classList.toggle("off");
        var g = host.querySelector('#wbTrendSvg g[data-series="' + b.dataset.key + '"]');
        if (g) g.style.display = off ? "none" : "";
      });
    });

    // 导航：卡片 / KPI / 洞察 / 待办统一事件委托（用 onclick 赋值，避免刷新后重复绑定）
    host.onclick = function (e) {
      var direct = e.target.closest ? e.target.closest("[data-url]") : null;
      if (direct && direct.dataset.url) {
        window.location.href = direct.dataset.url;
        return;
      }
      var el = e.target.closest ? e.target.closest("[data-mod]") : null;
      if (!el || !el.dataset.mod || !lastCtx.go) return;
      lastCtx.go(el.dataset.mod, el.dataset.sub);
    };

    function reload(force) {
      var sel = host.querySelector("#wbDays");
      var nd = sel ? parseInt(sel.value, 10) : days;
      var btn = host.querySelector("#wbRefresh");
      if (btn) { btn.disabled = true; btn.textContent = "刷新中…"; }
      if (lastCtx.reload) {
        Promise.resolve(lastCtx.reload(nd, force)).catch(function () {}).then(function () {
          if (btn) { btn.disabled = false; btn.textContent = "刷新数据"; }
        });
      }
    }
    host.querySelector("#wbDays").addEventListener("change", function () { reload(true); });
    host.querySelector("#wbRefresh").addEventListener("click", function () { reload(true); });
    host.querySelector("#wbDict").addEventListener("click", function () {
      var p = host.querySelector("#wbFormulas");
      if (!p) return;
      p.style.display = p.style.display === "none" ? "block" : "none";
      if (p.style.display === "block") p.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
    host.querySelector("#wbPrint").addEventListener("click", function () { window.print(); });
    function startAuto() {
      if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
      if (!autoOn) return;
      autoTimer = setInterval(function () {
        if (document.body.contains(host)) reload(false);
        else { clearInterval(autoTimer); autoTimer = null; }
      }, 60000);
    }
    host.querySelector("#wbAuto").addEventListener("change", function (e) {
      autoOn = !!e.target.checked;
      startAuto();
    });
    startAuto();
  }

  window.WB = { render: render };
})();
