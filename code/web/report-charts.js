/* 报表中心 · 汇总图表中心（window.RC）
   全站各业务模块的柱状图 / 饼图 / 排行 / 折线汇总图统一在此渲染。
   业务模块不再展示汇总图表，但底层视图数据仍由 /api/ext/report/charts 提供，
   因此这里可以完整还原所有统计口径，并支持主题筛选、搜索与数据导出。
   纯原生 SVG，无第三方依赖；绿白主题、黑色标题。 */
(function () {
  "use strict";
  /* P2：色彩经 ds-tokens.js 统一消费 --ds-* 令牌（缺脚本时回退原固定值） */
  var G = (window.DS ? DS.get("brand") : "#0A7F4B");
  var PAL = (window.DS ? DS.palette() : ["#0A7F4B", "#2AB381", "#7FD1A6", "#4A90D9", "#FF9F40",
             "#E84C3D", "#F2C94C", "#9B59B6", "#1ABC9C", "#34495E"]);
  var TYPE_CN = { bar: "柱状图", pie: "饼图", line: "趋势图" };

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
  function short(s, n) {
    s = String(s == null ? "" : s);
    return s.length > (n || 6) ? s.slice(0, n) + "…" : s;
  }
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
    var s = '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet">' + axis(W, H, pad);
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
    return s + "</svg>";
  }
  function svgLine(ch) {
    var W = 520, H = 190, pad = { l: 34, r: 12, t: 14, b: 34 };
    var vals = (ch.values || []).map(num), labs = ch.labels || [];
    var max = Math.max.apply(null, vals.concat([1])) * 1.15;
    var min = Math.min.apply(null, vals.concat([0]));
    var cw = W - pad.l - pad.r, chh = H - pad.t - pad.b;
    var pts = vals.map(function (v, i) {
      return [pad.l + (vals.length <= 1 ? cw / 2 : i * cw / (vals.length - 1)),
              pad.t + chh - (v - min) / ((max - min) || 1) * chh];
    });
    var s = '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet">' + axis(W, H, pad);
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
    var s = '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet">', ang = -Math.PI / 2;
    vals.forEach(function (v, i) {
      if (v <= 0) return;
      var a2 = ang + v / total * Math.PI * 2;
      var c = (ch.colors && ch.colors[i]) || PAL[i % PAL.length];
      var x1 = cx + R * Math.cos(ang), y1 = cy + R * Math.sin(ang);
      var x2 = cx + R * Math.cos(a2), y2 = cy + R * Math.sin(a2);
      var x3 = cx + r * Math.cos(a2), y3 = cy + r * Math.sin(a2);
      var x4 = cx + r * Math.cos(ang), y4 = cy + r * Math.sin(ang);
      var big = (a2 - ang) > Math.PI ? 1 : 0;
      s += '<path d="M' + x1.toFixed(1) + "," + y1.toFixed(1) + " A" + R + "," + R + " 0 " + big + ",1 " +
        x2.toFixed(1) + "," + y2.toFixed(1) + " L" + x3.toFixed(1) + "," + y3.toFixed(1) +
        " A" + r + "," + r + " 0 " + big + ",0 " + x4.toFixed(1) + "," + y4.toFixed(1) +
        ' Z" fill="' + c + '"><title>' + esc(labs[i] || "") + "：" + v + "（" +
        (v / total * 100).toFixed(1) + "%）</title></path>";
      ang = a2;
    });
    s += '<text x="' + cx + '" y="' + (cy + 1) +
      '" text-anchor="middle" font-size="19" font-weight="700" fill="#111827">' + esc(total) +
      '</text><text x="' + cx + '" y="' + (cy + 17) +
      '" text-anchor="middle" font-size="10" fill="#6b7280">合计</text>';
    vals.forEach(function (v, i) {
      var y = 26 + i * 21;
      if (y > H - 12) return;
      var c = (ch.colors && ch.colors[i]) || PAL[i % PAL.length];
      s += '<rect x="236" y="' + (y - 9) + '" width="9" height="9" rx="2" fill="' + c + '"/>' +
        '<text x="252" y="' + y + '" font-size="11" fill="#374151">' + esc(short(labs[i], 8)) + "</text>" +
        '<text x="470" y="' + y + '" font-size="11" text-anchor="end" font-weight="600" fill="#111827">' +
        esc(v) + " · " + (v / total * 100).toFixed(1) + "%</text>";
    });
    return s + "</svg>";
  }
  function chartSvg(ch) {
    if (ch.type === "pie") return svgPie(ch);
    if (ch.type === "line") return svgLine(ch);
    return svgBar(ch);
  }
  function dataTable(ch) {
    var labs = ch.labels || [], vals = ch.values || [];
    if (!labs.length && !vals.length) return '<div class="rc-tbl-empty">暂无明细数据</div>';
    var rows = "";
    for (var i = 0; i < vals.length; i++) {
      rows += "<tr><td>" + esc(labs[i] == null ? i + 1 : labs[i]) + "</td><td>" +
        esc(vals[i]) + "</td><td>" + (ch.type === "pie" ? "占比" : "数值") + "</td></tr>";
    }
    return '<div class="rc-tbl-wrap"><table class="rc-tbl"><thead><tr><th>分类</th><th>数值</th><th>口径</th></tr></thead>' +
      "<tbody>" + rows + "</tbody></table></div>";
  }
  function csvCell(v) {
    var s = String(v == null ? "" : v);
    return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }
  function download(rows, name) {
    var csv = "\ufeff" + rows.map(function (r) {
      return r.map(csvCell).join(",");
    }).join("\r\n");
    var url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    var a = document.createElement("a");
    a.href = url; a.download = name; document.body.appendChild(a); a.click();
    setTimeout(function () { a.remove(); URL.revokeObjectURL(url); }, 0);
  }
  function flatten(groups) {
    var out = [];
    groups.forEach(function (g) { (g.charts || []).forEach(function (c) { out.push(c); }); });
    return out;
  }

  var STATE = { data: null, group: "", type: "", kw: "", err: "" };

  function cardHtml(ch, idx) {
    var t = TYPE_CN[ch.type] || "汇总图";
    return '<div class="rc-card" data-i="' + idx + '">' +
      '<div class="rc-card-h"><h4>' + esc(ch.title || "汇总图表") + "</h4>" +
      '<span class="rc-type">' + esc(t) + "</span></div>" +
      '<div class="rc-src">来源：' + esc(ch.source || ch.source_view || "-") +
      " · " + esc(ch.group || "") + "</div>" +
      '<div class="rc-svg">' + chartSvg(ch) + "</div>" +
      '<div class="rc-card-f"><button type="button" class="rc-mini" data-act="data">▤ 查看数据</button>' +
      '<button type="button" class="rc-mini" data-act="csv">⬇ 导出 CSV</button>' +
      '<span class="rc-n">' + (ch.values || []).length + " 个数据点</span></div>" +
      '<div class="rc-data" hidden>' + dataTable(ch) + "</div></div>";
  }

  function render(box, view, opts) {
    opts = opts || {};
    box.innerHTML = '<div class="rc"><div class="rc-head">' +
      '<div><div class="rc-title"><span class="rc-dot"></span>汇总图表中心</div>' +
      '<div class="rc-desc">' + esc((view && view.desc) || "全站汇总类图表统一入口") + "</div></div>" +
      '<div class="rc-actions"><button type="button" class="rc-btn" data-act="refresh">↻ 刷新数据</button>' +
      '<button type="button" class="rc-btn ghost" data-act="csvall">⬇ 导出全部</button></div></div>' +
      '<div class="rc-tools"><label>主题 <select id="rcGroup"><option value="">全部主题</option></select></label>' +
      '<label>类型 <select id="rcType"><option value="">全部类型</option>' +
      '<option value="bar">柱状图</option><option value="pie">饼图</option><option value="line">趋势图</option></select></label>' +
      '<label class="rc-search">⌕ <input id="rcKw" type="search" placeholder="搜索图表标题 / 来源…" autocomplete="off"></label>' +
      '<span class="rc-count" id="rcCount"></span></div>' +
      '<div id="rcBody" class="rc-body"><div class="rc-loading">正在汇总各业务模块图表…</div></div></div>';

    var root = box.querySelector(".rc");
    var body = box.querySelector("#rcBody");
    var gSel = box.querySelector("#rcGroup");
    var tSel = box.querySelector("#rcType");
    var kwInp = box.querySelector("#rcKw");
    var countEl = box.querySelector("#rcCount");

    function load() {
      body.innerHTML = '<div class="rc-loading">正在汇总各业务模块图表…</div>';
      fetch("/api/ext/report/charts", { credentials: "same-origin" })
        .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
        .then(function (d) {
          STATE.data = d; STATE.err = "";
          var groups = (d && d.groups) || [];
          var cur = gSel.value;
          gSel.innerHTML = '<option value="">全部主题</option>' + groups.map(function (g) {
            return '<option value="' + esc(g.title) + '">' + esc(g.title) + "（" +
              (g.charts || []).length + "）</option>";
          }).join("");
          if (groups.some(function (g) { return g.title === cur; })) gSel.value = cur;
          paint();
        })
        .catch(function (e) {
          STATE.err = e.message || "加载失败";
          body.innerHTML = '<div class="rc-empty">⚠ 汇总图表加载失败：' + esc(STATE.err) + "</div>";
        });
    }
    function paint() {
      var d = STATE.data || { groups: [] };
      var kw = STATE.kw.trim().toLowerCase();
      var groups = (d.groups || []).map(function (g) {
        return { title: g.title, charts: (g.charts || []).filter(function (c) {
          if (STATE.group && g.title !== STATE.group) return false;
          if (STATE.type && c.type !== STATE.type) return false;
          if (kw) {
            var hay = [c.title, c.source, c.source_view, g.title].join(" ").toLowerCase();
            if (hay.indexOf(kw) < 0) return false;
          }
          return true;
        }) };
      }).filter(function (g) { return g.charts.length; });
      var all = flatten(groups);
      countEl.textContent = "共 " + all.length + " 张图表 · " + groups.length + " 个主题" +
        (d.generated ? " · 更新于 " + d.generated : "");
      if (!all.length) {
        body.innerHTML = '<div class="rc-empty">当前筛选条件下没有图表，试试切换主题或清空搜索词。</div>';
        return;
      }
      var n = 0;
      body.innerHTML = groups.map(function (g) {
        return '<section class="rc-sec"><div class="rc-sec-h"><span class="rc-sec-t">' + esc(g.title) +
          '</span><span class="rc-sec-n">' + g.charts.length + " 张</span></div>" +
          '<div class="rc-grid">' + g.charts.map(function (c) { return cardHtml(c, n++); }).join("") +
          "</div></section>";
      }).join("");
      body._charts = all;
      body.querySelectorAll(".rc-card").forEach(function (card) {
        var ch = all[Number(card.dataset.i)];
        card.querySelectorAll(".rc-mini").forEach(function (b) {
          b.onclick = function () {
            if (b.dataset.act === "data") {
              var d2 = card.querySelector(".rc-data");
              d2.hidden = !d2.hidden;
              b.textContent = d2.hidden ? "▤ 查看数据" : "▴ 收起数据";
            } else {
              var rows = [["图表", "类型", "主题", "来源", "分类", "数值"]];
              (ch.labels || []).forEach(function (l, i) {
                rows.push([ch.title, TYPE_CN[ch.type] || ch.type, ch.group, ch.source,
                           l == null ? i + 1 : l, (ch.values || [])[i]]);
              });
              download(rows, "汇总图表_" + String(ch.title || "chart").replace(/[\\/:*?"<>|]/g, "_") + ".csv");
              if (opts.toast) opts.toast("已导出「" + ch.title + "」数据");
            }
          };
        });
      });
    }
    gSel.onchange = function () { STATE.group = gSel.value; paint(); };
    tSel.onchange = function () { STATE.type = tSel.value; paint(); };
    kwInp.oninput = function () { STATE.kw = kwInp.value || ""; paint(); };
    root.querySelectorAll(".rc-actions .rc-btn").forEach(function (b) {
      b.onclick = function () {
        if (b.dataset.act === "refresh") { load(); if (opts.toast) opts.toast("正在刷新汇总图表"); }
        else {
          var all = body._charts || flatten((STATE.data || {}).groups || []);
          var rows = [["图表", "类型", "主题", "来源", "分类", "数值"]];
          all.forEach(function (ch) {
            (ch.values || []).forEach(function (v, i) {
              rows.push([ch.title, TYPE_CN[ch.type] || ch.type, ch.group, ch.source,
                         (ch.labels || [])[i] == null ? i + 1 : ch.labels[i], v]);
            });
          });
          download(rows, "汇总图表中心_全量数据.csv");
          if (opts.toast) opts.toast("已导出 " + all.length + " 张图表的数据");
        }
      };
    });
    load();
  }

  window.RC = { render: render };
})();
