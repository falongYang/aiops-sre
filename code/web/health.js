/* 业务系统健康度：多层聚合加权模型（总览 / 逐系统下钻 / 权重配置 / 健康分析） */
(function () {
  "use strict";
  /* P2：色彩经 ds-tokens.js 统一消费 --ds-* 令牌（缺脚本时回退原固定值） */
  var G = (window.DS ? DS.get("brand") : "#0A7F4B"), G2 = (window.DS ? DS.get("brand-2") : "#2AB381"),
      AM = (window.DS ? DS.get("warn") : "#e9871a"), RD = (window.DS ? DS.get("danger") : "#d94b3d"),
      BL = (window.DS ? DS.get("info") : "#3b7fd4");
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  var num = function (v, d) { var x = Number(v); return isNaN(x) ? (d || 0) : x; };
  var short = function (s, n) { s = String(s == null ? "" : s); n = n || 40; return s.length > n ? s.slice(0, n) + "…" : s; };
  var fmt = function (t) {
    if (!t) return "-";
    var d = new Date(Number(t) * 1000);
    return isNaN(d.getTime()) ? String(t) : d.toLocaleString("zh-CN", { hour12: false });
  };
  function color(score) { return score >= 85 ? G : score >= 70 ? AM : RD; }
  function badge(grade) {
    var cls = grade === "健康" ? "" : grade === "关注" ? "amber" : "red";
    return '<span class="hp-tag ' + cls + '">' + esc(grade) + "</span>";
  }
  function bar(pct, c) {
    pct = Math.max(0, Math.min(100, num(pct)));
    return '<span class="hp-bar"><i style="width:' + pct + '%;background:' + (c || color(pct)) + '"></i></span>';
  }
  function qm(tip) { return '<span class="hp-qm" data-tip="' + esc(tip) + '">?</span>'; }
  function kpis(items) {
    return '<div class="hp-kpis">' + items.map(function (x) {
      return '<div class="hp-kpi ' + (x[3] || "") + '"><div class="l">' + esc(x[0]) +
        '</div><div class="v">' + esc(x[1]) + '</div><div class="s">' + esc(x[2] || "") + "</div></div>";
    }).join("") + "</div>";
  }
  function iconGrid(items) {
    return '<div class="hp-icons">' + items.map(function (x) {
      return '<div class="hp-ico"><div class="b">' + (x.icon || "▦") +
        '</div><div class="t"><div class="n">' + esc(x.name) + '</div><div class="v">' +
        esc(x.value) + '</div><div class="s">' + esc(x.sub || "") + "</div></div></div>";
    }).join("") + "</div>";
  }
  function panel(title, hint, body, right) {
    return '<div class="hp-panel"><div class="hp-ph"><h3>' + esc(title) + "</h3>" +
      (right || "") + "</div>" + (hint ? '<p class="hp-hint">' + hint + "</p>" : "") +
      (body || "") + "</div>";
  }
  function table(cols, rows, acts) {
    if (!rows || !rows.length) return '<div class="hp-empty">暂无数据</div>';
    var h = '<div class="hp-scroll"><table class="hp-table"><thead><tr>' +
      cols.map(function (c) { return "<th>" + esc(c[1]) + "</th>"; }).join("") +
      (acts && acts.length ? "<th>操作</th>" : "") + "</tr></thead><tbody>";
    rows.forEach(function (r, i) {
      h += "<tr>" + cols.map(function (c) {
        return "<td>" + (typeof c[2] === "function" ? c[2](r, i) : esc(short(r[c[0]], c[3] || 60))) + "</td>";
      }).join("");
      if (acts && acts.length) h += '<td style="white-space:nowrap">' + acts.map(function (a) {
        return '<button class="hp-mini ' + (a.cls || "") + '" data-act="' + a.act +
          '" data-i="' + i + '">' + esc(a.label) + "</button>";
      }).join("") + "</td>";
      h += "</tr>";
    });
    return h + "</tbody></table></div>";
  }
  function svgLine(labels, values, opts) {
    opts = opts || {};
    var W = 720, H = 170, pl = 36, pr = 16, pt = 14, pb = 26;
    var n = labels.length, max = Math.max.apply(null, values.concat([100])), min = Math.min.apply(null, values.concat([0]));
    if (max === min) max = min + 1;
    var X = function (i) { return pl + (W - pl - pr) * (n <= 1 ? 0.5 : i / (n - 1)); };
    var Y = function (v) { return pt + (H - pt - pb) * (1 - (v - min) / (max - min)); };
    var s = '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">';
    for (var g = 0; g <= 4; g++) {
      var y = pt + (H - pt - pb) * g / 4;
      s += '<line x1="' + pl + '" y1="' + y + '" x2="' + (W - pr) + '" y2="' + y + '" stroke="#e8eeea"/>';
      s += '<text x="3" y="' + (y + 3) + '" font-size="9" fill="#8a9991">' +
        Math.round(max - (max - min) * g / 4) + "</text>";
    }
    // 85 / 70 参考线
    [85, 70].forEach(function (ref) {
      if (ref >= min && ref <= max) {
        s += '<line x1="' + pl + '" y1="' + Y(ref) + '" x2="' + (W - pr) + '" y2="' + Y(ref) +
          '" stroke="' + (ref === 85 ? G : "#f6dcc0") + '" stroke-opacity="' + (ref === 85 ? ".35" : "1") +
          '" stroke-dasharray="4 4"/>';
      }
    });
    var pts = values.map(function (v, i) { return X(i) + "," + Y(v); }).join(" ");
    s += '<polygon points="' + pl + ',' + (H - pb) + " " + pts + " " + X(n - 1) + ',' + (H - pb) +
      '" fill="' + G + '" fill-opacity=".07"/>';
    s += '<polyline points="' + pts + '" fill="none" stroke="' + (opts.color || G) + '" stroke-width="2.2"/>';
    values.forEach(function (v, i) {
      s += '<circle cx="' + X(i) + '" cy="' + Y(v) + '" r="2.8" fill="#fff" stroke="' +
        (opts.color || G) + '" stroke-width="1.8"/>';
      if (n <= 16 || i % 2 === 0) s += '<text x="' + X(i) + '" y="' + (H - 7) +
        '" text-anchor="middle" font-size="9" fill="#6b7a72">' + esc(labels[i]) + "</text>";
    });
    return s + "</svg>";
  }
  // 汇总类柱状图已统一收拢到「报表中心 · 汇总图表中心」；
  // 这里以等值明细表呈现同一份数据，保证统计口径不丢失。
  function svgBars(labels, values) {
    if (!labels || !labels.length) return '<div class="hp-empty">暂无数据</div>';
    return '<div class="dt-scroll"><table class="dt-tbl"><thead><tr>' +
      "<th>分类</th><th>数值</th></tr></thead><tbody>" +
      labels.map(function (l, i) {
        return "<tr><td>" + esc(l) + "</td><td>" +
          esc(values[i] == null ? "—" : values[i]) + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }

  var CTX = null, HOST = null, VIEW = null, CACHE = {};

  function get(path) { return CTX.api("/api/ext/health/" + path); }
  function post(path, body) {
    return CTX.api("/api/ext/health/" + path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    });
  }
  function paint(html, bind) {
    HOST.innerHTML = '<div class="hp-wrap">' + html + "</div>";
    if (bind) bind(HOST);
    HOST.querySelectorAll("[data-act]").forEach(function (b) {
      b.onclick = function () {
        var h = (bind || {})[b.dataset.act];
        if (h) {
          b.disabled = true;
          Promise.resolve(h(b.dataset, b)).catch(function (e) {
            alertModal("操作失败", e.message || String(e));
          }).then(function () { b.disabled = false; });
        }
      };
    });
  }
  function head(title, desc, right) {
    return '<div class="hp-head"><div><h2>' + esc(title) + "</h2><p>" + desc + "</p></div>" +
      (right || "") + "</div>";
  }
  function seg(focus) {
    return '<div class="hp-seg">' + [["overview", "健康总览"], ["model", "权重配置"],
      ["analysis", "健康分析"]].map(function (x) {
      return '<button data-nav="' + x[0] + '" class="' + (focus === x[0] ? "on" : "") + '">' + x[1] + "</button>";
    }).join("") + "</div>";
  }
  function bindNav() {
    HOST.querySelectorAll("[data-nav]").forEach(function (b) {
      b.onclick = function () { CTX.go("health", { overview: "overview", model: "model",
        analysis: "analysis" }[b.dataset.nav] || "overview"); };
    });
  }

  /* ---------------- 总览 ---------------- */
  function overview(focus, opts) {
    opts = opts || {};
    var days = opts.days || 14, q = opts.q || "", dept = opts.dept || "", grade = opts.grade || "";
    HOST.innerHTML = '<div class="hp-wrap"><div class="hp-loading">正在按多层加权模型计算健康度…</div></div>';
    var url = "systems?days=" + encodeURIComponent(days) + "&q=" + encodeURIComponent(q) +
      "&dept=" + encodeURIComponent(dept) + "&grade=" + encodeURIComponent(grade);
    return get(url).then(function (d) {
      CACHE.systems = d;
      var rows = d.systems || [];
      var dist = {};
      (d.distribution || []).forEach(function (x) { dist[x.name] = x.value; });
      var html = head("业务系统健康总览",
        "多层聚合加权 · 层与指标均可配置 · 数据取自指标时序、告警事件、日志质量、SLO 与工单　" +
        qm("全局分 = 全局公式(各层分 × 层权重)；层分 = 层公式(各指标分 × 层内权重)。无数据指标自动剔除并重新归一权重。"),
        '<span class="hp-badge">' + esc(d.scope || "全部数据") + " · " + esc(d.generated || "") + "</span>") +
        seg(focus) +
        '<div class="hp-toolbar">' +
        '<input id="hpQ" placeholder="搜索系统 / 部门" value="' + esc(q) + '">' +
        '<select id="hpDept"><option value="">全部部门</option>' + (d.depts || []).map(function (x) {
          return '<option value="' + esc(x) + '"' + (x === dept ? " selected" : "") + ">" + esc(x) + "</option>";
        }).join("") + "</select>" +
        '<select id="hpGrade"><option value="">全部等级</option>' + ["健康", "关注", "风险"].map(function (x) {
          return '<option value="' + x + '"' + (x === grade ? " selected" : "") + ">" + x + "</option>";
        }).join("") + "</select>" +
        '<select id="hpDays">' + [7, 14, 30].map(function (x) {
          return '<option value="' + x + '"' + (x === num(days, 14) ? " selected" : "") + ">近 " + x + " 天</option>";
        }).join("") + "</select>" +
        '<button class="hp-btn" data-act="filter">筛选</button>' +
        '<button class="hp-btn ghost" data-act="refresh">刷新</button>' +
        '<span class="spacer"></span><span class="hp-muted">全局公式：' +
        esc(d.formula === "conservative" ? "保守模式" : d.formula === "min" ? "短板模式" : "层加权") + "</span></div>" +
        kpis([["业务系统", d.total, "当前可见范围"],
              ["平均健康度", d.avg, "满分 100", d.avg < 70 ? "bad" : d.avg < 85 ? "warn" : ""],
              ["最低健康度", d.min, "需优先处置", "bad"],
              ["最高健康度", d.max, "运行良好"]]) +
        iconGrid([
          { icon: "💚", name: "健康", value: dist["健康"] || 0, sub: "达到良好线" },
          { icon: "🟠", name: "关注", value: dist["关注"] || 0, sub: "需跟踪优化" },
          { icon: "🔴", name: "风险", value: dist["风险"] || 0, sub: "建议立即排查" },
          { icon: "🧮", name: "参与层级", value: (d.layers || []).length, sub: "可配置权重" },
          { icon: "📊", name: "参与指标", value: (CACHE.config ? CACHE.config.indicators.length : "—"), sub: "关联真实数据" }
        ]) +
        '<div class="hp-row">' +
          panel("各层平均得分", "层分按各系统同层得分算术平均；层权重在「权重配置」中调整",
            svgBars((d.layers || []).map(function (x) { return x.name; }),
              (d.layers || []).map(function (x) { return x.avg; }),
              (d.layers || []).map(function (x) { return color(x.avg); }))) +
          panel("健康度等级分布", "等级阈值可在权重配置中调整（良好线 / 关注线）",
            svgBars(["健康", "关注", "风险"], [dist["健康"] || 0, dist["关注"] || 0, dist["风险"] || 0],
              [G, AM, RD])) +
        "</div>" +
        panel("全部业务系统健康度", "点击 <span class='ou-drill'>业务系统名称</span> 即可下钻，查看逐层、逐指标的原始值、归一得分、权重贡献与证据",
          table([["name", "业务系统", function (r, i) {
            return '<span class="ou-drill" data-act="drill" data-i="' + i +
              '" title="点击下钻 ' + esc(r.name || "") + '">' + esc(short(r.name, 40)) + "</span>";
          }], ["dept", "所属部门"],
            ["score", "健康度", function (r) { return bar(r.score, color(r.score)) + " <b>" + r.score + "</b>"; }],
            ["grade", "等级", function (r) { return badge(r.grade); }],
            ["worst_layer", "主要失分层"],
            ["worst_score", "该层得分", function (r) { return r.worst_score == null ? "-" : r.worst_score; }],
            ["mode", "聚合方式"],
            ["status", "运行状态", function (r) { return esc(r.status || "-"); }]],
            rows, [{ label: "告警", act: "go-alert" }]));
      var binds = {
        filter: function () { return overview(focus, { days: num(document.getElementById("hpDays").value, 14),
          q: document.getElementById("hpQ").value, dept: document.getElementById("hpDept").value,
          grade: document.getElementById("hpGrade").value }); },
        refresh: function () { return overview(focus, opts); },
        drill: function (ds) { return drill(rows[num(ds.i)].name, days); },
        "go-alert": function (ds) { CTX.go("alert", "list", { system: rows[num(ds.i)].name }); }
      };
      paint(html, function () {});
      bindNav();
      HOST.querySelectorAll("[data-act]").forEach(function (b) {
        b.onclick = function () {
          var h = binds[b.dataset.act]; if (!h) return;
          b.disabled = true;
          Promise.resolve(h(b.dataset, b)).catch(function (e) { alertModal("操作失败", e.message || e); })
            .then(function () { b.disabled = false; });
        };
      });
    });
  }

  /* ---------------- 逐系统下钻 ---------------- */
  function drill(system, days) {
    HOST.innerHTML = '<div class="hp-wrap"><div class="hp-loading">正在下钻 ' + esc(system) + " …</div></div>";
    return get("detail?system=" + encodeURIComponent(system) + "&days=" + encodeURIComponent(days || 14))
      .then(function (d) {
        var s = d.system;
        var layerHtml = (s.layers || []).map(function (L) {
          return '<div class="hp-layer"><div class="hp-lh"><span class="hp-ln">' + esc(L.name) +
            '</span><span class="hp-lw">层权重 ' + L.weight + "% · " + esc(L.mode) + "</span>" +
            '<span class="hp-ls" style="color:' + color(L.score == null ? 60 : L.score) + '">' +
            (L.score == null ? "无数据" : L.score + " 分") + "</span></div>" +
            (L.formula ? "" : "") +
            table([["name", "指标"], ["source", "数据源"],
              ["raw", "原始值", function (r) { return r.raw == null ? '<span class="hp-muted">无数据</span>' : esc(r.raw); }],
              ["good", "好阈值"], ["bad", "坏阈值"],
              ["direction", "方向", function (r) { return r.direction === "positive" ? "越大越好" : "越小越好"; }],
              ["weight", "层内权重", function (r) { return r.weight + "%"; }],
              ["score", "归一得分", function (r) { return r.score == null ? "-" : bar(r.score, color(r.score)) + " " + r.score; }],
              ["contribution", "贡献度", function (r) { return r.missing ? "-" : esc(r.contribution); }],
              ["evidence", "证据 / 口径", function (r) { return esc(short(r.evidence, 46)); }]],
              L.indicators || [], null) + "</div>";
        }).join("");
        var html = head("健康度下钻 · " + system,
          "从全局分 → 层分 → 指标分逐层展开，每项均给出原始值、阈值、权重、贡献度与数据来源",
          '<button type="button" class="ou-back" data-act="back"><span class="ou-arrow">←</span><span>返回总览</span></button>') +
          seg("overview") +
          kpis([["综合健康度", s.score, s.mode, s.score < 70 ? "bad" : s.score < 85 ? "warn" : ""],
                ["等级", s.grade, "良好线可在配置中调整"],
                ["主要失分层", s.worst_layer, s.worst_score == null ? "-" : s.worst_score + " 分", "warn"],
                ["台账基线", s.base_health + "%", "CMDB 健康分"]]) +
          panel("近 " + (d.trend || []).length + " 日健康走势",
            "按各日告警与错误日志相对基线的扣分还原走势；虚线为 85 / 70 分参考线",
            svgLine((d.trend || []).map(function (x) { return x.date; }),
                    (d.trend || []).map(function (x) { return x.score; }))) +
          panel("多层聚合明细", "层分 = 层公式(指标分 × 层内权重)；全局分 = 全局公式(层分 × 层权重)",
            layerHtml) +
          '<div class="hp-row">' +
            panel("相关告警事件", "近 14 日真实告警事件",
              table([["time", "时间", function (r) { return fmt(r.ts); }],
                ["level", "级别"], ["title", "标题", function (r) { return esc(short(r.title, 40)); }],
                ["state", "状态"]], d.alerts || [], null)) +
            panel("相关错误日志", "近 14 日 ERROR / FATAL 日志",
              table([["time", "时间", function (r) { return fmt(r.ts); }],
                ["level", "级别"], ["message", "内容", function (r) { return esc(short(r.message, 46)); }]],
                d.logs || [], null)) +
          "</div>" +
          panel("关联指标采样", "指标时序窗口均值与采样点数",
            table([["metric_key", "指标项"], ["v", "窗口均值"], ["n", "采样点数"]],
              d.metrics || [], null)) +
          panel("算法与口径字典", "所有计算逻辑均可解释，配置在「权重配置」中实时生效",
            (d.formulas || []).map(function (f) {
              return '<div class="hp-formula"><b>' + esc(f.term) + " " + qm(f.desc) + "</b><p>" + esc(f.desc) + "</p></div>";
            }).join(""));
        paint(html, function () {});
        bindNav();
        HOST.querySelectorAll("[data-act]").forEach(function (b) {
          b.onclick = function () { CTX.go("health", "overview"); };
        });
      });
  }

  /* ---------------- 权重配置 ---------------- */
  function model() {
    HOST.innerHTML = '<div class="hp-wrap"><div class="hp-loading">加载健康度模型…</div></div>';
    return get("config").then(function (d) {
      CACHE.config = d;
      var layers = d.layers || [], inds = d.indicators || [], g = d.global || {};
      var layerCards = layers.map(function (L) {
        var group = inds.filter(function (x) { return x.layer === L.code; });
        return '<div class="hp-card"><div class="hp-ch"><span>' + esc(L.name) +
          '</span><span class="hp-tag ' + (L.enabled ? "" : "gray") + '">' + (L.enabled ? "启用" : "停用") + "</span></div>" +
          '<div class="hp-kv"><span>层权重</span><b>' + L.weight + "%</b></div>" +
          '<div class="hp-kv"><span>层内公式</span><b>' + esc(L.mode || L.formula || "weighted") + "</b></div>" +
          '<div class="hp-kv"><span>参与指标</span><b>' + group.length + " 项</b></div>" +
          '<div class="hp-note">' + esc(L.desc || "") + "</div>" +
          '<div class="hp-ca"><button class="hp-mini" data-act="layer-edit" data-id="' + esc(L.id) + '">编辑</button>' +
          '<button class="hp-mini" data-act="layer-toggle" data-id="' + esc(L.id) + '" data-en="' +
          (L.enabled ? 0 : 1) + '">' + (L.enabled ? "停用" : "启用") + "</button>" +
          (L.builtin ? "" : '<button class="hp-mini red" data-act="layer-del" data-id="' + esc(L.id) + '">删除</button>') +
          "</div></div>";
      }).join("");
      var srcOpts = (d.sources || []).map(function (s) { return [s.key, s.name]; });
      var indRows = inds.map(function (x) {
        return { id: x.id, name: x.name, layer: (layers.filter(function (l) { return l.code === x.layer; })[0] || {}).name || x.layer,
                 source: x.source, source_key: x.source_key, weight: x.weight,
                 direction: x.direction, good: x.good, bad: x.bad, enabled: x.enabled, builtin: x.builtin };
      });
      var html = head("健康度权重配置",
        "层、指标、权重、方向、好坏阈值与全局聚合公式全部可配置；保存后健康度实时重算",
        '<span class="hp-badge">' + layers.length + " 层 · " + inds.length + " 项指标</span>") + seg("model") +
        kpis([["参与层级", layers.filter(function (x) { return x.enabled; }).length, "共 " + layers.length + " 层"],
              ["参与指标", inds.filter(function (x) { return x.enabled; }).length, "共 " + inds.length + " 项"],
              ["层权重合计", layers.filter(function (x) { return x.enabled; }).reduce(function (a, b) { return a + num(b.weight); }, 0) + "%", "自动归一"],
              ["全局公式", g.formula === "conservative" ? "保守" : g.formula === "min" ? "短板" : "层加权", "可切换"]]) +
        panel("全局聚合规则", "影响所有系统的最终健康度；等级阈值与统计窗口同样可配置 " +
          qm("保守模式 = 0.7 × 层加权 + 0.3 × 最低层分；短板模式 = 最低层分。"),
          '<div class="hp-toolbar"><select id="hpGFormula">' + (d.global_formulas || []).map(function (f) {
            return '<option value="' + f.key + '"' + (f.key === g.formula ? " selected" : "") + ">" + esc(f.name) + "</option>";
          }).join("") + "</select>" +
          '<label>良好线 <input id="hpGood" type="number" value="' + esc(g.grade_good || 85) + '" style="width:70px"></label>' +
          '<label>关注线 <input id="hpWarn" type="number" value="' + esc(g.grade_warn || 70) + '" style="width:70px"></label>' +
          '<label>窗口(天) <input id="hpWin" type="number" value="' + esc(g.window_days || 14) + '" style="width:70px"></label>' +
          '<button class="hp-btn" data-act="global-save">保存全局规则</button></div>' +
          '<div class="hp-note">' + esc(d.formula_note || "") + "</div>") +
        panel("层级配置", "每层可设置顶层权重、层内聚合公式与启停；删除层级前需先移除其下指标",
          '<div class="hp-toolbar"><button class="hp-btn" data-act="layer-create">＋ 新增层级</button></div>' +
          '<div class="hp-cards">' + layerCards + "</div>") +
        panel("指标配置", "指标绑定真实数据源；数据源与数据项决定原始值，方向与阈值决定归一得分",
          '<div class="hp-toolbar"><button class="hp-btn" data-act="ind-create">＋ 新增指标</button>' +
          '<span class="spacer"></span><span class="hp-muted">数据源 ' + (d.sources || []).length + " 类</span></div>" +
          table([["name", "指标名称"], ["layer", "所属层级"],
            ["source", "数据源"], ["source_key", "数据项"],
            ["weight", "层内权重", function (r) { return r.weight + "%"; }],
            ["direction", "方向", function (r) { return r.direction === "positive" ? "越大越好" : "越小越好"; }],
            ["good", "好阈值"], ["bad", "坏阈值"],
            ["enabled", "状态", function (r) { return '<span class="hp-tag ' + (r.enabled ? "" : "gray") + '">' + (r.enabled ? "启用" : "停用") + "</span>"; }]],
            indRows, [{ label: "编辑", act: "ind-edit" }, { label: "启停", act: "ind-toggle" },
                      { label: "删除", act: "ind-del", cls: "red" }])) +
        panel("算法口径字典", "层公式与全局公式的计算含义",
          (d.layer_formulas || []).concat(d.global_formulas || []).map(function (f) {
            return '<div class="hp-formula"><b>' + esc(f.name) + "</b><p>" + esc(f.desc) + "</p></div>";
          }).join(""));
      paint(html, function () {});
      bindNav();

      function layerForm(row) {
        var f = [{ k: "name", title: "层级名称", full: true }, { k: "code", title: "层级编码" },
          { k: "weight", title: "顶层权重(%)", type: "number" },
          { k: "order", title: "排序", type: "number" },
          { k: "formula", title: "层内公式", type: "select",
            options: (d.layer_formulas || []).map(function (x) { return [x.key, x.name]; }) },
          { k: "enabled", title: "状态", type: "checkbox" },
          { k: "desc", title: "说明", type: "textarea", full: true }];
        var v = row ? Object.assign({}, row) : { weight: 10, order: layers.length + 1,
          formula: "weighted", enabled: 1, code: "L" + (layers.length + 1) };
        CACHE.form = f; CACHE.values = v;
        showForm((row ? "编辑" : "新增") + "层级", f, v, function (x) {
          x.id = row ? row.id : "";
          return post("layer/save", x).then(function () { model(); });
        });
      }
      function indForm(row) {
        var src = (d.sources || [])[0] || { key: "metric", keys: [] };
        var f = [{ k: "name", title: "指标名称", full: true },
          { k: "layer", title: "所属层级", type: "select", full: true,
            options: layers.map(function (l) { return [l.code, l.name]; }) },
          { k: "source", title: "数据源", type: "select", options: srcOpts },
          { k: "source_key", title: "数据项", type: "select", full: true,
            options: (src.keys || []).map(function (x) { return [x.key, x.name]; }) },
          { k: "weight", title: "层内权重(%)", type: "number" },
          { k: "direction", title: "方向", type: "select", options: [["positive", "越大越好"], ["negative", "越小越好"]] },
          { k: "good", title: "好阈值", type: "number" },
          { k: "bad", title: "坏阈值", type: "number" },
          { k: "order", title: "排序", type: "number" },
          { k: "enabled", title: "状态", type: "checkbox" },
          { k: "desc", title: "说明", type: "textarea", full: true }];
        var v = row ? Object.assign({}, row) : { layer: (layers[0] || {}).code,
          source: src.key, source_key: (src.keys[0] || {}).key, weight: 10,
          direction: "positive", good: 100, bad: 0, order: inds.length + 1, enabled: 1 };
        showForm((row ? "编辑" : "新增") + "指标", f, v, function (x) {
          x.id = row ? row.id : "";
          return post("indicator/save", x).then(function () { model(); });
        }, function (body) {
          var sel = document.getElementById("hf_source");
          if (!sel) return;
          sel.onchange = function () {
            var s = (d.sources || []).filter(function (x) { return x.key === sel.value; })[0] || { keys: [] };
            var ks = document.getElementById("hf_source_key");
            if (ks) ks.innerHTML = (s.keys || []).map(function (k) {
              return '<option value="' + esc(k.key) + '">' + esc(k.name) + "</option>"; }).join("");
          };
        });
      }
      function showForm(title, fields, values, submit, after) {
        var root = document.getElementById("modalRoot") || document.body;
        var html = '<div class="hp-mask"><div class="hp-modal"><h3>' + esc(title) + '</h3><div class="hp-fields">' +
          fields.map(function (f) {
            var v = values[f.k] == null ? "" : values[f.k];
            var inner;
            if (f.type === "select") {
              inner = '<select id="hf_' + f.k + '">' + (f.options || []).map(function (o) {
                var val = typeof o === "object" ? o[0] : o, lab = typeof o === "object" ? o[1] : o;
                return '<option value="' + esc(val) + '"' + (String(val) === String(v) ? " selected" : "") +
                  ">" + esc(lab) + "</option>";
              }).join("") + "</select>";
            } else if (f.type === "checkbox") {
              inner = '<select id="hf_' + f.k + '"><option value="1"' + (num(v) ? " selected" : "") +
                '>启用</option><option value="0"' + (!num(v) ? " selected" : "") + ">停用</option></select>";
            } else if (f.type === "textarea") {
              inner = '<textarea id="hf_' + f.k + '">' + esc(v) + "</textarea>";
            } else {
              inner = '<input id="hf_' + f.k + '" type="' + (f.type === "number" ? "number" : "text") +
                '" value="' + esc(v) + '">';
            }
            return '<label class="' + (f.full ? "full" : "") + '"><span>' + esc(f.title) + "</span>" + inner + "</label>";
          }).join("") + '</div><div class="hp-mf">' +
          '<button class="hp-btn ghost" id="hpCancel">取消</button>' +
          '<button class="hp-btn" id="hpSave">保存</button></div></div></div>';
        root.insertAdjacentHTML("beforeend", html);
        var mask = root.lastElementChild;
        mask.querySelector("#hpCancel").onclick = function () { mask.remove(); };
        mask.querySelector("#hpSave").onclick = function () {
          var v = {};
          fields.forEach(function (f) {
            var el = document.getElementById("hf_" + f.k);
            if (el) v[f.k] = (f.type === "number" || f.type === "checkbox") ? Number(el.value) : el.value;
          });
          var btn = mask.querySelector("#hpSave"); btn.disabled = true;
          Promise.resolve(submit(v)).then(function () { mask.remove(); })
            .catch(function (e) { alertModal("操作失败", e.message || e); btn.disabled = false; });
        };
        if (after) after(mask);
      }
      HOST.querySelectorAll("[data-act]").forEach(function (b) {
        b.onclick = async function () {
          var act = b.dataset.act, id = b.dataset.id, i = num(b.dataset.i, -1);
          var row = act.indexOf("ind-") === 0 ? indRows[i] : null;
          var L = layers.filter(function (x) { return x.id === id; })[0];
          var p;
          if (act === "global-save") {
            p = post("global/save", { formula: document.getElementById("hpGFormula").value,
              grade_good: Number(document.getElementById("hpGood").value),
              grade_warn: Number(document.getElementById("hpWarn").value),
              window_days: Number(document.getElementById("hpWin").value) }).then(model);
          } else if (act === "layer-create") { layerForm(null); return; }
          else if (act === "layer-edit") { layerForm(L); return; }
          else if (act === "layer-toggle") { p = post("toggle", { kind: "health_layer", id: id, enabled: Number(b.dataset.en) }).then(model); }
          else if (act === "layer-del") {
            p = (async function () {
              if (!(await confirmModal("删除层级", "确认删除该层级？", true))) return;
              var r = await post("delete", { kind: "health_layer", id: id });
              alertModal("已删除", r.message || "已删除"); model();
            })();
          } else if (act === "ind-create") { indForm(null); return; }
          else if (act === "ind-edit") { indForm(row); return; }
          else if (act === "ind-toggle") { p = post("toggle", { kind: "health_metric", id: row.id, enabled: row.enabled ? 0 : 1 }).then(model); }
          else if (act === "ind-del") {
            p = (async function () {
              if (!(await confirmModal("删除指标", "确认删除指标「" + (row ? row.name : "") + "」？", true))) return;
              var r = await post("delete", { kind: "health_metric", id: row.id });
              alertModal("已删除", r.message || "已删除"); model();
            })();
          }
          if (p) p.catch(function (e) { alertModal("操作失败", e.message || e); });
        };
      });
    });
  }

  /* ---------------- 健康分析 ---------------- */
  function analysis() {
    return Promise.all([get("systems?days=14"), get("config")]).then(function (all) {
      var d = all[0], cfg = all[1];
      CACHE.config = cfg;
      var rows = d.systems || [];
      var byDept = {};
      rows.forEach(function (r) {
        var b = byDept[r.dept || "未分组"] || { sum: 0, n: 0, risk: 0 };
        b.sum += r.score; b.n++; if (r.grade === "风险") b.risk++;
        byDept[r.dept || "未分组"] = b;
      });
      var deptRows = Object.keys(byDept).map(function (k) {
        return { name: k, avg: Math.round(byDept[k].sum / byDept[k].n * 100) / 100,
                 systems: byDept[k].n, risk: byDept[k].risk };
      }).sort(function (a, b) { return a.avg - b.avg; });
      var worst = rows.slice(0, 12);
      var layerAvg = d.layers || [];
      var html = head("健康度分析",
        "从部门、层级、系统三个视角定位主要失分来源；所有结论均可下钻到指标原始值",
        '<span class="hp-badge">' + esc(d.scope || "全部数据") + "</span>") + seg("analysis") +
        kpis([["平均健康度", d.avg, "全部可见系统"],
              ["风险系统", (d.distribution || []).filter(function (x) { return x.name === "风险"; })[0].value || 0,
               "低于关注线", "bad"],
              ["最弱部门", deptRows[0] ? deptRows[0].name : "-", deptRows[0] ? deptRows[0].avg + " 分" : ""],
              ["参与层级", layerAvg.length, "加权聚合"]]) +
        iconGrid(layerAvg.map(function (L) {
          return { icon: "🧮", name: L.name, value: L.avg, sub: "层权重 " + L.weight + "%" };
        })) +
        '<div class="hp-row">' +
          panel("部门平均健康度", "按部门汇总系统健康度，升序排列便于定位薄弱部门",
            svgBars(deptRows.map(function (x) { return x.name; }),
                    deptRows.map(function (x) { return x.avg; }),
                    deptRows.map(function (x) { return color(x.avg); }))) +
          panel("各层平均得分", "层分越低说明该维度整体压力越大",
            svgBars(layerAvg.map(function (x) { return x.name; }),
                    layerAvg.map(function (x) { return x.avg; }),
                    layerAvg.map(function (x) { return color(x.avg); }))) +
        "</div>" +
        panel("部门明细", "风险数 = 该部门健康度低于关注线的系统数量",
          table([["name", "部门"], ["systems", "系统数"], ["avg", "平均健康度",
            function (r) { return bar(r.avg, color(r.avg)) + " " + r.avg; }],
            ["risk", "风险系统", function (r) { return r.risk ? '<span class="hp-tag red">' + r.risk + "</span>" : "0"; }]],
            deptRows, null)) +
        panel("优先处置系统 TOP12", "按健康度升序，点击 <span class='ou-drill'>系统名称</span> 下钻定位失分指标与证据",
          table([["name", "业务系统", function (r, i) {
            return '<span class="ou-drill" data-act="drill" data-i="' + i + '">' +
              esc(short(r.name, 40)) + "</span>";
          }], ["dept", "部门"],
            ["score", "健康度", function (r) { return bar(r.score, color(r.score)) + " " + r.score; }],
            ["grade", "等级", function (r) { return badge(r.grade); }],
            ["worst_layer", "主要失分层"], ["worst_score", "该层分"]],
            worst, null)) +
        panel("模型口径", "当前生效的多层配置",
          '<div class="hp-note">' + esc(cfg.formula_note || "") + "</div>" +
          table([["name", "层级"], ["weight", "层权重", function (r) { return r.weight + "%"; }],
            ["formula", "层内公式"], ["desc", "说明"]], cfg.layers || [], null));
      paint(html, function () {});
      bindNav();
      HOST.querySelectorAll("[data-act]").forEach(function (b) {
        b.onclick = function () {
          if (b.dataset.act === "drill") drill(worst[num(b.dataset.i)].name, 14)
            .catch(function (e) { alertModal("操作失败", e.message || e); });
        };
      });
    });
  }

  window.HEALTH = {
    render: function (host, view, ctx) {
      HOST = host; VIEW = view; CTX = ctx;
      var focus = view.focus || "overview";
      if (view.system) return drill(view.system, num(view.days, 14)).catch(function (e) {
        host.innerHTML = '<div class="hp-wrap"><div class="hp-empty">下钻失败：' + esc(e.message || e) + "</div></div>";
      });
      var fn = focus === "model" ? model : focus === "analysis" ? analysis :
        function () { return overview("overview", { days: num(view.days, 14) }); };
      return fn().catch(function (e) {
        host.innerHTML = '<div class="hp-wrap"><div class="hp-empty">加载失败：' + esc(e.message || e) + "</div></div>";
      });
    }
  };
})();
