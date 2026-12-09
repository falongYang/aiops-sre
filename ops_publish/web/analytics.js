/* 分析与报表统一视图渲染器（window.AN）
   与工作台 v2 共用一套绿白设计语言：黑标题、企业绿主色、卡片化、算法可解释。
   输入为 /api/view 返回的 type=analysis 富视图；渲染完全在前端，不依赖第三方库。 */
(function () {
  "use strict";
  /* P2：色彩经 ds-tokens.js 统一消费 --ds-* 令牌（缺脚本时回退原固定值） */
  var G = (window.DS ? DS.get("brand") : "#009B4D"), AMBER = "#FF9F40", RED = "#E84C3D", BLUE = "#4A90D9";
  var PAL = (window.DS ? DS.palette() : ["#009B4D", "#2EB872", "#7FD1A6", "#4A90D9", "#FF9F40",
             "#E84C3D", "#F2C94C", "#9B59B6", "#1ABC9C", "#34495E"]);

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(v) {
    if (typeof v === "number") return v;
    var x = parseFloat(String(v == null ? "" : v).replace(/[,%\s]/g, ""));
    return isNaN(x) ? 0 : x;
  }
  function qm(text) {
    return '<span class="an-qm" data-tip="' + esc(text) + '">?</span>';
  }
  function short(s, n) {
    s = String(s == null ? "" : s);
    return s.length > (n || 6) ? s.slice(0, n) + "…" : s;
  }
  function pct(v) {
    var x = num(v);
    if (x <= 1.5) x *= 100;
    return Math.max(0, Math.min(100, x));
  }

  /* ---------------- SVG 图表 ---------------- */
  function axis(W, H, pad) {
    var s = "";
    for (var i = 0; i <= 4; i++) {
      var y = pad.t + (H - pad.t - pad.b) * i / 4;
      s += '<line x1="' + pad.l + '" x2="' + (W - pad.r) + '" y1="' + y + '" y2="' + y +
        '" stroke="#eef1f3" stroke-width="1"/>';
    }
    return s;
  }
  function svgBar(ch) {
    var W = 520, H = 190, pad = { l: 34, r: 12, t: 14, b: 42 };
    var vals = (ch.values || []).map(num), labs = ch.labels || [];
    var n = vals.length || 1;
    var max = Math.max.apply(null, vals.concat([1])) * 1.16;
    var cw = (W - pad.l - pad.r) / n, bw = Math.min(38, cw * 0.6);
    var s = '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet">' + axis(W, H, pad);
    vals.forEach(function (v, i) {
      var h = (H - pad.t - pad.b) * v / max;
      var x = pad.l + i * cw + (cw - bw) / 2, y = H - pad.b - h;
      var c = (ch.colors && ch.colors[i]) || PAL[i % PAL.length];
      s += '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + bw.toFixed(1) +
        '" height="' + Math.max(1, h).toFixed(1) + '" rx="3" fill="' + c + '"><title>' +
        esc(labs[i] || "") + "：" + v + "</title></rect>";
      s += '<text x="' + (x + bw / 2).toFixed(1) + '" y="' + (y - 4).toFixed(1) +
        '" text-anchor="middle" font-size="10" fill="#374151">' + esc(v) + "</text>";
      s += '<text x="' + (x + bw / 2).toFixed(1) + '" y="' + (H - pad.b + 15) +
        '" text-anchor="middle" font-size="10" fill="#6b7280">' + esc(short(labs[i], 5)) + "</text>";
    });
    s += '<text x="4" y="' + (pad.t + 4) + '" font-size="10" fill="#9ca3af">' +
      esc(Math.round(max)) + "</text></svg>";
    return s;
  }
  function svgLine(ch) {
    var W = 520, H = 190, pad = { l: 34, r: 12, t: 14, b: 34 };
    var vals = (ch.values || []).map(num), labs = ch.labels || [];
    var max = Math.max.apply(null, vals.concat([1])) * 1.15;
    var min = Math.min.apply(null, vals.concat([0]));
    var cw = W - pad.l - pad.r, chh = H - pad.t - pad.b;
    var pts = vals.map(function (v, i) {
      var x = pad.l + (vals.length <= 1 ? cw / 2 : i * cw / (vals.length - 1));
      var y = pad.t + chh - (v - min) / ((max - min) || 1) * chh;
      return [x, y];
    });
    var s = '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet">' + axis(W, H, pad);
    var c = (ch.colors && ch.colors[0]) || G;
    if (pts.length > 1) {
      var area = "M" + pts[0][0] + "," + (H - pad.b) + " " +
        pts.map(function (p) { return "L" + p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ") +
        " L" + pts[pts.length - 1][0].toFixed(1) + "," + (H - pad.b) + " Z";
      s += '<path d="' + area + '" fill="' + c + '" opacity="0.08"/>';
      s += '<polyline fill="none" stroke="' + c + '" stroke-width="2.2" stroke-linejoin="round" points="' +
        pts.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ") + '"/>';
    }
    pts.forEach(function (p, i) {
      s += '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="3" fill="#fff" stroke="' +
        c + '" stroke-width="2"><title>' + esc(labs[i] || "") + "：" + vals[i] + "</title></circle>";
      if (i % Math.max(1, Math.ceil(pts.length / 8)) === 0) {
        s += '<text x="' + p[0].toFixed(1) + '" y="' + (H - 10) +
          '" text-anchor="middle" font-size="10" fill="#6b7280">' + esc(short(labs[i], 8)) + "</text>";
      }
    });
    return s + "</svg>";
  }
  function svgPie(ch) {
    var W = 520, H = 190, cx = 130, cy = 94, R = 68, r = 40;
    var vals = (ch.values || []).map(num), labs = ch.labels || [];
    var total = vals.reduce(function (a, b) { return a + b; }, 0) || 1;
    var s = '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet">', ang = -Math.PI / 2;
    vals.forEach(function (v, i) {
      if (v <= 0) return;
      var a2 = ang + v / total * Math.PI * 2;
      var c = (ch.colors && ch.colors[i]) || PAL[i % PAL.length];
      var x1 = cx + R * Math.cos(ang), y1 = cy + R * Math.sin(ang);
      var x2 = cx + R * Math.cos(a2), y2 = cy + R * Math.sin(a2);
      var x3 = cx + r * Math.cos(a2), y3 = cy + r * Math.sin(a2);
      var x4 = cx + r * Math.cos(ang), y4 = cy + r * Math.sin(ang);
      var big = (a2 - ang) > Math.PI ? 1 : 0;
      s += '<path d="M' + x1.toFixed(1) + ',' + y1.toFixed(1) + ' A' + R + ',' + R + ' 0 ' + big + ',1 ' +
        x2.toFixed(1) + ',' + y2.toFixed(1) + ' L' + x3.toFixed(1) + ',' + y3.toFixed(1) +
        ' A' + r + ',' + r + ' 0 ' + big + ',0 ' + x4.toFixed(1) + ',' + y4.toFixed(1) +
        ' Z" fill="' + c + '"><title>' + esc(labs[i] || "") + "：" + v + "（" +
        (v / total * 100).toFixed(1) + "%）</title></path>";
      ang = a2;
    });
    s += '<text x="' + cx + '" y="' + (cy + 1) + '" text-anchor="middle" font-size="19" font-weight="700" fill="#111827">' +
      esc(total) + '</text><text x="' + cx + '" y="' + (cy + 17) +
      '" text-anchor="middle" font-size="10" fill="#6b7280">合计</text>';
    vals.forEach(function (v, i) {
      var y = 26 + i * 21;
      if (y > H - 12) return;
      var c = (ch.colors && ch.colors[i]) || PAL[i % PAL.length];
      s += '<rect x="236" y="' + (y - 9) + '" width="9" height="9" rx="2" fill="' + c + '"/>' +
        '<text x="252" y="' + y + '" font-size="11" fill="#374151">' + esc(short(labs[i], 8)) + '</text>' +
        '<text x="470" y="' + y + '" font-size="11" text-anchor="end" font-weight="600" fill="#111827">' +
        esc(v) + " · " + (v / total * 100).toFixed(1) + "%</text>";
    });
    return s + "</svg>";
  }
  function chartHtml(ch) {
    var body = ch.type === "pie" ? svgPie(ch) : ch.type === "line" ? svgLine(ch) : svgBar(ch);
    var legend = "";
    if (ch.type !== "pie" && ch.labels && ch.labels.length) {
      legend = '<div class="an-legend">' + (ch.colors || []).slice(0, 6).map(function (c, i) {
        return "<span><i style=\"background:" + esc(c) + "\"></i>" +
          esc(short(ch.labels[i], 10)) + "</span>";
      }).join("") + "</div>";
    }
    return '<div class="an-chart"><div class="an-chart-h">' + esc(ch.title || "趋势图") +
      qm("图表基于本页真实数据绘制；柱/折线/环图分别用于对比、趋势与结构占比分析。鼠标悬停可查看具体数值。") +
      "</div>" + body + legend + "</div>";
  }

  /* ---------------- 表格 ---------------- */
  function cell(col, val) {
    if (val == null) return "";
    if (col.type === "status" || col.type === "level") {
      var t = String(val);
      var cls = /紧急|ERROR|FATAL|告警|失败|离线|停用|已回滚|高风险/.test(t) ? "bad" :
        /严重|WARN|预警|处理中|关注|中风险/.test(t) ? "warn" :
          /正常|启用|成功|健康|已达标|在线|已恢复/.test(t) ? "" : "gray";
      return '<span class="an-tag ' + cls + '">' + esc(t) + "</span>";
    }
    if (col.type === "bar") {
      var p = pct(val);
      var c = p >= 90 ? G : p >= 75 ? AMBER : RED;
      return '<span class="an-bar"><i style="width:' + p.toFixed(0) + "%;background:" + c +
        '"></i></span><span class="an-num">' + p.toFixed(0) + "%</span>";
    }
    if (col.type === "num") return '<span class="an-num">' + esc(val) + "</span>";
    return esc(val);
  }
  function tableHtml(tb, idx) {
    var cols = tb.columns || [], rows = tb.rows || [];
    var h = '<div class="an-card an-sec"><div class="an-sec-h"><div class="an-sec-t">' +
      esc(tb.title || "明细数据") + "</div><span class=\"an-sec-x\">共 " + rows.length + " 条</span></div>" +
      '<div class="an-table-wrap"><table><thead><tr>';
    cols.forEach(function (c) { h += "<th>" + esc(c.title) + "</th>"; });
    h += "</tr></thead><tbody>";
    rows.slice(0, 200).forEach(function (r) {
      h += "<tr>";
      cols.forEach(function (c) { h += "<td>" + cell(c, r[c.key]) + "</td>"; });
      h += "</tr>";
    });
    h += "</tbody></table></div>";
    if (rows.length > 200) h += '<div class="an-foot">仅展示前 200 条，导出可获取全量</div>';
    return h + "</div>";
  }

  /* ---------------- 主渲染 ---------------- */
  var tipEl = null;
  function ensureTip() {
    if (tipEl && document.body.contains(tipEl)) return tipEl;
    tipEl = document.createElement("div");
    tipEl.className = "an-tip";
    document.body.appendChild(tipEl);
    document.addEventListener("mouseover", function (e) {
      var q = e.target.closest ? e.target.closest(".an-qm") : null;
      if (!q || !q.dataset.tip) return;
      tipEl.textContent = q.getAttribute("data-tip");
      tipEl.style.display = "block";
      var r = q.getBoundingClientRect();
      var x = r.left, y = r.bottom + 6, vw = document.documentElement.clientWidth;
      if (x + 360 > vw) x = Math.max(8, vw - 372);
      var th = tipEl.offsetHeight || 100;
      if (y + th > window.innerHeight - 8) y = Math.max(8, r.top - th - 6);
      tipEl.style.left = x + "px"; tipEl.style.top = y + "px";
    });
    document.addEventListener("mouseout", function (e) {
      var q = e.target.closest ? e.target.closest(".an-qm") : null;
      if (q && tipEl) tipEl.style.display = "none";
    });
    return tipEl;
  }

  function render(box, v, ctx) {
    ctx = ctx || {};
    ensureTip();
    var summary = v.summary || [], charts = v.charts || [], tables = v.tables || [];
    var insights = v.insights || [], formulas = v.formulas || [], actions = v.actions || [];
    var h = '<div class="an">';

    /* 头部 */
    h += '<div class="an-head"><div><div class="an-title"><span class="an-dot"></span>' +
      esc(v.title || "分析视图") + '<span class="an-badge">' + esc(v.badge || "分析报表") + "</span></div>" +
      '<div class="an-sub">' + esc(v.desc || "") + "</div>" +
      '<div class="an-meta"><span>数据来源：<b>' + esc(v.source || "平台数据底座") + "</b></span>" +
      "<span>数据范围：<b>" + esc(v.scope || "全部数据") + "</b></span>" +
      "<span>生成时间：<b>" + esc(v.generated || "-") + "</b></span>" +
      "<span>指标 <b>" + summary.length + "</b> · 图表 <b>" + charts.length +
      "</b> · 洞察 <b>" + insights.length + "</b></span></div></div>" +
      '<div class="an-actions"><button class="an-btn ghost" id="anRefresh">刷新数据</button>' +
      '<button class="an-btn ghost" id="anPrint">打印 / 导出 PDF</button>';
    actions.forEach(function (a, i) {
      h += '<button class="an-btn' + (a.kind === "ghost" ? " ghost" : "") +
        '" data-an-act="' + i + '">' + esc(a.label) + "</button>";
    });
    h += "</div></div>";

    /* KPI */
    if (summary.length) {
      h += '<div class="an-sec"><div class="an-sec-h"><div class="an-sec-t">核心指标</div>' +
        '<span class="an-sec-x">' + esc(v.group || "") + " · 实时快照</span></div>" +
        '<div class="an-kpis">';
      summary.forEach(function (s) {
        var t = String(s.trend || "");
        var cls = /↑|上升|需关注|关注/.test(t) ? "bad" : /↓|下降/.test(t) ? "" : "";
        var tc = /↑|上升|需关注|关注|紧急|异常/.test(t) ? "warn" : "";
        h += '<div class="an-kpi ' + cls + '"><div class="an-kpi-l">' + esc(s.label) + "</div>" +
          '<div class="an-kpi-v">' + esc(s.value) + "</div>" +
          '<div class="an-kpi-f">' + (t ? '<span class="an-trend ' + tc + '">' + esc(t) + "</span>" : "") +
          (s.sub ? '<span class="an-kpi-s">' + esc(s.sub) + "</span>" : "") + "</div></div>";
      });
      h += "</div></div>";
    }

    /* 智能洞察 */
    if (insights.length) {
      h += '<div class="an-sec"><div class="an-sec-h"><div class="an-sec-t">智能洞察</div>' +
        qm("洞察由本页图表与表格自动派生：结构集中度、前后半段趋势、CR3 集中度、低于阈值的对象。每条均附计算依据，可悬停查看。") +
        '<span class="an-sec-x">自动派生 · 可解释</span></div><div class="an-insights">';
      insights.forEach(function (x) {
        h += '<div class="an-ins ' + esc(x.level || "info") + '"><div class="an-ins-t">' +
          esc(x.title || "洞察") + qm(x.evidence || "基于本页数据计算") + "</div>" +
          '<div class="an-ins-x">' + esc(x.text || "") + "</div>" +
          '<div class="an-ins-e">依据：' + esc(x.evidence || "-") + "</div></div>";
      });
      h += "</div></div>";
    }

    /* 图表：业务模块的汇总类图表已统一收拢到报表中心，此处仅报表模块保留 */
    if (charts.length) {
      h += '<div class="an-sec"><div class="an-sec-h"><div class="an-sec-t">可视化分析</div>' +
        '<span class="an-sec-x">绿白主题 · 悬停查看数值</span></div><div class="an-charts">';
      charts.forEach(function (ch) { h += chartHtml(ch); });
      h += "</div></div>";
    } else {
      h += '<div class="an-sec"><div class="an-card an-empty">' +
        '汇总类图表已统一收拢至「报表中心 · 汇总图表中心」，本页保留指标卡、洞察结论与明细表格。' +
        "</div></div>";
    }

    /* 表格 */
    if (tables.length) {
      h += '<div class="an-sec-h"><div class="an-sec-t">明细数据</div>' +
        '<span class="an-sec-x">共 ' + tables.length + " 组</span></div>";
      tables.forEach(function (tb, i) { h += tableHtml(tb, i); });
    }
    if (!summary.length && !charts.length && !tables.length) {
      h += '<div class="an-card an-empty">当前数据范围下暂无可用数据</div>';
    }

    /* 算法字典 */
    if (formulas.length) {
      h += '<div class="an-sec" style="margin-top:18px"><div class="an-sec-h"><div class="an-sec-t">算法与口径字典</div>' +
        qm("解释本页涉及的全部统计口径，避免把基线模拟数据误读为生产实测。") +
        '<span class="an-sec-x">共 ' + formulas.length + " 条</span></div><div class=\"an-formulas\">";
      formulas.forEach(function (f) {
        h += '<div class="an-formula"><b>' + esc(f.term) + "</b><p>" + esc(f.desc) + "</p></div>";
      });
      h += "</div></div>";
    }
    h += '<div class="an-foot">智能运维监控平台 · 统一分析视图　|　历史基线为确定性模拟，当日数值为平台实时统计</div></div>';
    box.innerHTML = h;

    /* 交互 */
    var rf = box.querySelector("#anRefresh");
    if (rf) rf.onclick = function () { if (ctx.refresh) ctx.refresh(); };
    var pr = box.querySelector("#anPrint");
    if (pr) pr.onclick = function () { window.print(); };
    window.__lastActions = actions;
    box.querySelectorAll("[data-an-act]").forEach(function (b) {
      b.onclick = async function () {
        var a = actions[Number(b.dataset.anAct)];
        if (!a) return;
        if (a.target === "open") { window.open(a.api, "_blank"); return; }
        if (a.target === "download") {
          fetch(a.api, { method: a.method || "GET", credentials: "same-origin" }).then(function (r) {
            return r.blob();
          }).then(function (blob) {
            var url = URL.createObjectURL(blob);
            var x = document.createElement("a");
            x.href = url; x.download = a.filename || "report.html"; x.click();
            URL.revokeObjectURL(url);
          });
          return;
        }
        if (a.confirm) { if (!(await confirmModal("确认操作", a.confirm, true))) return; }
        fetch(a.api, { method: a.method || "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(a.body || {}) }).then(function () {
            if (ctx.refresh) ctx.refresh();
          });
      };
    });
  }

  window.AN = { render: render };
})();
