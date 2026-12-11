/* 控制台扩展页面（由 ops-console.js 注入路由）
   任务中心 / 报表中心四件套 / 日志接入与采集解析 / 生命周期归档
   全部数据来自 /api/ext/* 真实接口，不使用示意数据。 */
(function () {
  "use strict";
  /* P2：色彩经 ds-tokens.js 统一消费 --ds-* 令牌（缺脚本时回退原固定值） */
  var G = (window.DS ? DS.get("brand") : "#0A7F4B"), G2 = (window.DS ? DS.get("brand-2") : "#2AB381"),
      AM = (window.DS ? DS.get("warn") : "#e9871a"), RD = (window.DS ? DS.get("danger") : "#d94b3d"),
      BL = (window.DS ? DS.get("info") : "#3b7fd4");
  var esc0 = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  var num = function (v, d) { var x = Number(v); return isNaN(x) ? (d || 0) : x; };
  var fmt = function (t) {
    if (!t) return "-";
    var d = new Date(Number(t) * 1000);
    return isNaN(d.getTime()) ? String(t) : d.toLocaleString("zh-CN", { hour12: false });
  };
  var short = function (s, n) { s = String(s == null ? "" : s); n = n || 40; return s.length > n ? s.slice(0, n) + "…" : s; };

  function qs(name, def) { return new URLSearchParams(location.search).get(name) || def || ""; }
  function setQs(name, val) {
    var u = new URL(location.href); u.searchParams.set(name, val);
    history.replaceState(null, "", u.pathname + u.search);
  }
  function badge(v) {
    var s = String(v == null ? "-" : v), cls = "";
    if (/失败|异常|超时|停用|风险|ERROR|FATAL|已取消/.test(s)) cls = "red";
    else if (/关注|预警|运行中|排队中|处理中|命中|未测试/.test(s)) cls = "amber";
    else if (/成功|正常|启用|已发布|健康|通过|在线|已刷新/.test(s)) cls = "";
    else cls = "gray";
    return '<span class="cx-tag ' + cls + '">' + esc0(s) + "</span>";
  }
  function bar(pct, color) {
    pct = Math.max(0, Math.min(100, num(pct)));
    var c = color || (pct >= 85 ? G : pct >= 70 ? AM : RD);
    return '<span class="cx-bar"><i style="width:' + pct + '%;background:' + c + '"></i></span> ' +
      '<span class="cx-muted">' + pct.toFixed(0) + "%</span>";
  }
  function kpis(items) {
    return '<div class="cx-kpis">' + (items || []).map(function (x) {
      return '<div class="cx-kpi ' + (x[3] || "") + '"><div class="l">' + esc0(x[0]) +
        '</div><div class="v">' + esc0(x[1]) + '</div><div class="s">' + esc0(x[2] || "") + "</div></div>";
    }).join("") + "</div>";
  }
  function iconGrid(items) {
    return '<div class="cx-ico-grid">' + (items || []).map(function (x) {
      return '<div class="cx-ico"><div class="cx-ico-b">' + (x.icon || "▦") +
        '</div><div class="cx-ico-t"><div class="cx-ico-n">' + esc0(x.name) +
        '</div><div class="cx-ico-v">' + esc0(x.value) +
        '</div><div class="cx-ico-s">' + esc0(x.sub || "") + "</div></div></div>";
    }).join("") + "</div>";
  }
  function head(title, desc, badgeText) {
    return '<div class="cx-head"><div><div class="cx-title">' + esc0(title) +
      '</div><div class="cx-desc">' + desc + '</div></div>' +
      (badgeText ? '<span class="cx-badge">' + esc0(badgeText) + "</span>" : "") + "</div>";
  }
  function panel(title, hint, body) {
    return '<div class="cx-panel"><h3>' + esc0(title) + "</h3>" +
      (hint ? '<p class="cx-hint">' + hint + "</p>" : "") + (body || "") + "</div>";
  }
  function svgBars(labels, values, color, height) {
    var H = height || 150, W = 660, pad = 30, n = Math.max(1, labels.length);
    var max = Math.max.apply(null, values.concat([1]));
    var bw = Math.min(38, (W - pad * 2) / n * 0.62), gap = (W - pad * 2) / n;
    var s = '<svg viewBox="0 0 ' + W + ' ' + (H + 34) + '" preserveAspectRatio="none">';
    for (var g = 0; g <= 3; g++) {
      var y = 12 + (H - 20) * g / 3;
      s += '<line x1="' + pad + '" y1="' + y + '" x2="' + (W - pad) + '" y2="' + y +
        '" stroke="#e8eeea" stroke-width="1"/>';
      s += '<text x="4" y="' + (y + 3) + '" font-size="9" fill="#8a9991">' +
        Math.round(max * (3 - g) / 3) + "</text>";
    }
    labels.forEach(function (l, i) {
      var v = num(values[i]), h = (H - 20) * v / max;
      var x = pad + gap * i + (gap - bw) / 2, y = 12 + (H - 20) - h;
      s += '<rect x="' + x + '" y="' + y + '" width="' + bw + '" height="' + Math.max(1, h) +
        '" rx="3" fill="' + (color || G) + '"/>';
      if (n <= 16 || i % 2 === 0) {
        s += '<text x="' + (x + bw / 2) + '" y="' + (H + 20) +
          '" text-anchor="middle" font-size="9" fill="#6b7a72">' + esc0(short(l, 6)) + "</text>";
      }
      if (v) s += '<text x="' + (x + bw / 2) + '" y="' + (y - 3) +
        '" text-anchor="middle" font-size="9" fill="#17211c">' + v + "</text>";
    });
    return s + "</svg>";
  }
  function showResult(C, title, html) {
    C.openForm(title, [{ k: "_info", title: "执行结果", type: "textarea", full: true }],
      { _info: String(html).replace(/<[^>]+>/g, " ").slice(0, 3000) }, function () { return Promise.resolve(); });
    var box = document.getElementById("mBody");
    if (box) {
      box.innerHTML = '<div class="cx-kvbox" style="grid-column:1/-1;max-height:52vh;overflow:auto">' +
        html + "</div>";
      var f = document.querySelector('.mbox footer .btn:not(.gray)');
      if (f) f.textContent = "关闭";
    }
  }
  function jsonBlock(o) {
    return '<div class="cx-kvbox">' + esc0(JSON.stringify(o, null, 2)).replace(/\n/g, "<br>") + "</div>";
  }
  function tblHtml(cols, rows, C, actions) {
    if (!rows || !rows.length) return '<div class="cx-empty">暂无数据</div>';
    var h = '<div class="cx-scroll"><table class="cx-table"><thead><tr>' +
      cols.map(function (c) { return '<th scope="col">' + esc0(c[1]) + "</th>"; }).join("") +
      (actions && actions.length ? '<th scope="col">操作</th>' : "") + "</tr></thead><tbody>";
    rows.forEach(function (r, i) {
      h += "<tr>" + cols.map(function (c) {
        return "<td>" + (typeof c[2] === "function" ? c[2](r, i) : esc0(r[c[0]])) + "</td>";
      }).join("");
      if (actions && actions.length) {
        h += '<td style="white-space:nowrap">' + actions.map(function (a) {
          return '<button class="cx-mini' + (a.red ? " red" : "") + '" data-act="' + esc0(a.act) +
            '" data-i="' + i + '">' + esc0(a.label) + "</button>";
        }).join("") + "</td>";
      }
      h += "</tr>";
    });
    return h + "</tbody></table></div>";
  }

  window.CX = {
    tabs: [
      { k: "task-center", m: "任务", t: "任务中心" },
      { k: "log-ingest", m: "日志", t: "日志接入" },
      { k: "log-tasks", m: "日志", t: "采集任务" },
      { k: "log-parse", m: "日志", t: "解析任务" },
      { k: "archive-policy", m: "数据", t: "生命周期" },
      { k: "report-datasource", m: "报表", t: "数据源管理" },
      { k: "report-dataview", m: "报表", t: "数据视图" },
      { k: "report-viz", m: "报表", t: "可视化设计" },
      { k: "report-service", m: "报表", t: "数据服务" }
    ],
    install: function (C) {
      var P = C.P || "/api/ext/";
      var refresh = function () { var f = C.getRender(); if (f) f(); };
      var get = function (path) { return C.api(P + path); };
      var post = function (path, body) { return C.api(P + path, { body: body || {} }); };
      var pages = {};

      /* ---------------- 通用管理页 ---------------- */
      function manage(el, cfg) {
        return get(cfg.api).then(function (d) {
          var rows = d[cfg.key] || d.items || [];
          C.STATE.rows = rows;
          var acts = (cfg.actions || []).concat([
            { label: "编辑", act: "cx-edit" }, { label: "删除", act: "cx-del", red: true }
          ]);
          var html = head(cfg.title, cfg.desc, cfg.badge) +
            (cfg.stats ? kpis(cfg.stats(d, rows)) : "") +
            (cfg.icons ? iconGrid(typeof cfg.icons === "function" ? cfg.icons(d, rows) : cfg.icons) : "") +
            (cfg.seg || "") +
            '<div class="cx-panel"><h3>' + esc0(cfg.tableTitle || cfg.title) + "</h3>" +
            (cfg.hint ? '<p class="cx-hint">' + cfg.hint + "</p>" : "") +
            '<div class="cx-toolbar">' + (cfg.toolbar ? cfg.toolbar(d, rows) : "") +
            '<span class="spacer"></span>' +
            '<button class="cx-btn" data-act="cx-create">＋ 新建</button>' +
            '<button class="cx-btn ghost" data-act="cx-reload">刷新</button></div>' +
            tblHtml(cfg.columns, rows, C, acts) + "</div>" +
            (cfg.extra ? cfg.extra(d, rows) : "");
          el.innerHTML = '<div class="cx-wrap">' + html + "</div>";
          var hs = {
            "cx-create": function () {
              C.openForm("新建 · " + cfg.title, cfg.form(d, null), cfg.values ? cfg.values({}, d) : {},
                function (v) { return cfg.save(v, null, d).then(function (r) { C.toast(r && r.message || "已保存"); refresh(); }); });
            },
            "cx-edit": function (ds) {
              var row = rows[num(ds.i)];
              C.openForm("编辑 · " + cfg.title, cfg.form(d, row), cfg.values ? cfg.values(row, d) : row,
                function (v) { return cfg.save(v, row, d).then(function (r) { C.toast(r && r.message || "已保存"); refresh(); }); });
            },
            "cx-del": async function (ds) {
              var row = rows[num(ds.i)];
              if (!(await C.confirmModal("删除", "确认删除「" + (row.name || row.id) + "」？", true))) return;
              return cfg.remove(row, d).then(function (r) { C.toast(r && r.message || "已删除"); refresh(); });
            },
            "cx-reload": function () { refresh(); }
          };
          (cfg.actions || []).forEach(function (a) {
            hs[a.act] = function (ds) { return a.run(rows[num(ds.i)], d, ds); };
          });
          (cfg.toolbarActs || []).forEach(function (a) {
            hs[a.act] = function (ds) { return a.run(d, rows, ds); };
          });
          C.bindActs(el, hs);
          if (cfg.after) cfg.after(el, d, rows);
        });
      }
      function baseForm(d, row) {
        return [
          { k: "name", title: "名称", full: true },
          { k: "enabled", title: "状态", type: "checkbox" },
          { k: "desc", title: "说明", full: true }
        ];
      }
      function baseValues(row) {
        return { name: row.name || "", enabled: row.enabled == null ? 1 : row.enabled,
                 desc: row.desc || "" };
      }

      /* ================= 1. 任务中心 ================= */
      pages["task-center"] = function (el) {
        var sec = qs("cat", "overview");
        if (["overview", "defs", "runs"].indexOf(sec) < 0) sec = "overview";
        var seg = '<div class="cx-seg">' + [["overview", "任务总览"], ["defs", "任务配置"], ["runs", "运行记录"]]
          .map(function (x) { return '<button data-sec="' + x[0] + '" class="' + (sec === x[0] ? "on" : "") + '">' + x[1] + "</button>"; }).join("") + "</div>";
        el.innerHTML = '<div class="cx-wrap">' + head("统一任务中心",
          "采集 / 解析 / 算法 / 告警 / 指标 / 日志 / 归档 / 报表 / 健康任务统一登记、调度、追踪与重试",
          "运行可视可追溯") + seg + '<div class="cx-loading">加载中…</div></div>';
        el.querySelectorAll("[data-sec]").forEach(function (b) {
          b.onclick = function () { setQs("cat", b.dataset.sec); refresh(); };
        });
        if (sec === "defs") return renderDefs(el, seg);
        if (sec === "runs") return renderRuns(el, seg);
        return get("task/stats").then(function (d) {
          var icons = (d.categories || []).map(function (c) {
            return { icon: c.icon, name: c.name, value: c.tasks,
                     sub: "启用 " + c.enabled + " · 运行 " + c.runs + " 次" };
          });
          var trend = d.trend || [];
          var html = head("统一任务中心",
            "采集 / 解析 / 算法 / 告警 / 指标 / 日志 / 归档 / 报表 / 健康任务统一登记、调度、追踪与重试",
            "运行可视可追溯") + seg +
            kpis([["任务总数", d.total_tasks, "启用 " + d.enabled_tasks],
                  ["运行实例", d.total_runs, "近 24h " + d.runs_24h],
                  ["成功率", d.success_rate + "%", "失败 " + d.failed_runs, d.failed_runs ? "warn" : ""],
                  ["平均耗时", d.avg_duration + "s", "待调度 " + d.due]]) +
            iconGrid(icons) +
            '<div class="cx-chart"><h4>近 14 日任务运行明细（成功 / 失败 / 总数）</h4>' +
            '<div class="dt-scroll"><table class="dt-tbl"><thead><tr>' +
            '<th>日期</th><th>总数</th><th>成功</th><th>失败</th></tr></thead><tbody>' +
            trend.map(function (x) {
              return "<tr><td>" + esc0(x.date) + "</td><td>" + esc0(x.total) + "</td><td>" +
                esc0(x.success) + "</td><td>" + esc0(x.failed) + "</td></tr>";
            }).join("") + "</tbody></table></div>" +
            '<div class="dt-note">汇总类趋势图已统一收拢到「报表中心 · 汇总图表中心」。</div></div>' +
            panel("最近运行", "点击「详情」查看完整时间线与执行产物",
              tblHtml([["task_name", "任务"], ["category", "分类"],
                       ["status", "状态", function (r) { return badge(r.status); }],
                       ["trigger", "触发方式"],
                       ["duration", "耗时(s)"],
                       ["started", "开始时间", function (r) { return fmt(r.started); }],
                       ["message", "结果", function (r) { return esc0(short(r.message, 28)); }]],
                      d.recent || [], C, [{ label: "详情", act: "t-detail" }]));
          el.innerHTML = '<div class="cx-wrap">' + html + "</div>";
          el.querySelectorAll("[data-sec]").forEach(function (b) {
            b.onclick = function () { setQs("cat", b.dataset.sec); refresh(); };
          });
          C.bindActs(el, {
            "t-detail": function (ds) {
              var r = (d.recent || [])[num(ds.i)];
              return get("task/run/detail?id=" + encodeURIComponent(r.id)).then(function (x) {
                var tl = (x.timeline || []).map(function (t) {
                  return '<div class="cx-tl ' + (t.level === "error" ? "error" : t.level === "debug" ? "debug" : "") +
                    '"><span class="t">' + esc0(t.at || "") + '</span><span class="m">' + esc0(t.msg) + "</span></div>";
                }).join("") || '<div class="cx-empty">无时间线</div>';
                showResult(C, "运行实例详情",
                  "<b>" + esc0(r.task_name) + "</b> · " + badge(r.status) + " · " +
                  num(r.duration) + "s<br><br><b>时间线</b><div class='cx-timeline'>" + tl +
                  "</div><br><b>执行产物</b>" + jsonBlock(x.result || {}));
              });
            }
          });
        });
      };
      function renderDefs(el, seg) {
        return get("task/catalog").then(function (cat) {
          return manage(el, {
            title: "任务配置", desc: "统一登记任务定义；执行器绑定平台真实能力，保存后按调度间隔自动运行",
            badge: "可增删改查", seg: seg, api: "task/list", key: "tasks",
            tableTitle: "任务定义",
            hint: "分类、执行器、间隔、参数、超时与重试均可配置；停用后不再调度。",
            stats: function (d) { return [["任务定义", (d.tasks || []).length, "内置 + 自定义"],
              ["执行器", (cat.executors || []).length, "覆盖 9 类任务"],
              ["任务分类", (cat.categories || []).length, "统一入口管理"]]; },
            icons: function (d) {
              return (cat.categories || []).map(function (c) {
                return { icon: c.icon, name: c.name,
                         value: (d.tasks || []).filter(function (t) { return t.category === c.key; }).length,
                         sub: c.desc };
              });
            },
            columns: [["name", "任务名称"], ["category", "分类"],
              ["executor_name", "执行器"], ["interval", "间隔(s)"],
              ["enabled", "启用", function (r) { return badge(r.enabled ? "启用" : "停用"); }],
              ["last_status", "最近状态", function (r) { return badge(r.last_status); }],
              ["run_count", "运行次数"],
              ["last_run", "最近运行", function (r) { return fmt(r.last_run); }]],
            actions: [
              { label: "立即运行", act: "t-run", run: function (row) {
                return post("task/run", { id: row.id }).then(function (r) {
                  C.toast(r.message || "已执行"); refresh(); }); } },
              { label: "启停", act: "t-toggle", run: function (row) {
                return post("task/toggle", { id: row.id, enabled: row.enabled ? 0 : 1 })
                  .then(function () { refresh(); }); } }
            ],
            form: function () {
              return [{ k: "name", title: "任务名称", full: true },
                { k: "executor", title: "执行器", type: "select", full: true,
                  options: (cat.executors || []).map(function (e) { return [e.key, e.name + " · " + e.category]; }) },
                { k: "interval", title: "调度间隔(秒)", type: "number" },
                { k: "timeout", title: "超时(秒)", type: "number" },
                { k: "retry", title: "失败重试次数", type: "number" },
                { k: "owner", title: "负责人" },
                { k: "enabled", title: "状态", type: "checkbox" },
                { k: "params", title: "执行参数(JSON)", type: "textarea", full: true },
                { k: "desc", title: "说明", full: true }];
            },
            values: function (r) {
              return { name: r.name || "", executor: r.executor || "log_ingest",
                       interval: r.interval || 300, timeout: r.timeout || 120,
                       retry: r.retry == null ? 1 : r.retry, owner: r.owner || "平台运维组",
                       enabled: r.enabled == null ? 1 : r.enabled,
                       params: JSON.stringify(r.params || {}), desc: r.desc || "" };
            },
            save: function (v, row) {
              v.id = row ? row.id : "";
              try { v.params = JSON.parse(v.params || "{}"); } catch (e) { v.params = {}; }
              return post("task/save", v);
            },
            remove: function (row) { return post("task/delete", { id: row.id }); }
          });
        });
      }
      function renderRuns(el, seg) {
        return get("task/runs?limit=300").then(function (d) {
          var runs = d.runs || [];
          var html = head("运行记录", "每次执行保留状态、耗时、触发来源、时间线与产物；失败实例可一键重试",
            "可追踪可重试") + seg +
            kpis([["运行实例", runs.length, "最近 300 条"],
                  ["成功", runs.filter(function (r) { return r.status === "成功"; }).length, "状态：成功"],
                  ["失败", runs.filter(function (r) { return r.status === "失败"; }).length,
                   "可重试", "warn"]]) +
            panel("运行实例", "详情中含逐步时间线，便于定位执行卡点与失败原因",
              tblHtml([["name", "运行实例"], ["category", "分类"],
                       ["status", "状态", function (r) { return badge(r.status); }],
                       ["trigger", "触发方式"],
                       ["duration", "耗时(s)"],
                       ["started", "开始时间", function (r) { return fmt(r.started); }],
                       ["message", "结果", function (r) { return esc0(short(r.message, 26)); }]],
                runs, C, [{ label: "详情", act: "r-detail" },
                          { label: "重试", act: "r-retry" }]));
          el.innerHTML = '<div class="cx-wrap">' + html + "</div>";
          el.querySelectorAll("[data-sec]").forEach(function (b) {
            b.onclick = function () { setQs("cat", b.dataset.sec); refresh(); };
          });
          C.bindActs(el, {
            "r-detail": function (ds) {
              var r = runs[num(ds.i)];
              return get("task/run/detail?id=" + encodeURIComponent(r.id)).then(function (x) {
                var tl = (x.timeline || []).map(function (t) {
                  return '<div class="cx-tl ' + (t.level === "error" ? "error" : "") +
                    '"><span class="t">' + esc0(t.at || "") + '</span><span class="m">' + esc0(t.msg) + "</span></div>";
                }).join("");
                showResult(C, "运行详情", "<b>" + esc0(r.name) + "</b> · " + badge(r.status) +
                  "<br><br><div class='cx-timeline'>" + tl + "</div><br><b>产物</b>" +
                  jsonBlock(x.result || {}));
              });
            },
            "r-retry": function (ds) {
              var r = runs[num(ds.i)];
              return post("task/retry", { id: r.id }).then(function (x) {
                C.toast("重试完成：" + (x.status || "-")); refresh(); });
            }
          });
        });
      }

      /* ================= 2. 报表中心 ================= */
      function reportPage(key, cfg) {
        pages[key] = function (el) {
          return get("report/catalog").then(function (cat) {
            cfg.catalog = cat;
            return manage(el, cfg);
          });
        };
      }
      reportPage("report-datasource", {
        title: "数据源管理", desc: "登记平台主库 / MySQL / ClickHouse / REST / 文件等数据源，支持真实连接测试",
        badge: "报表中心", api: "report/list?kind=ds_source", key: "items",
        hint: "测试连接会真实执行只读探针；外部数据源不可达时视图自动降级到平台主库。",
        stats: function (d, cat) { return [["数据源", (d.items || []).length, "已登记"],
          ["启用", (d.items || []).filter(function (x) { return x.enabled; }).length, "可查询"],
          ["可用数据集", (d.catalog.datasets || []).length, "平台真实表"]]; },
        icons: function (d) { return (d.catalog.types || []).map(function (t) {
          return { icon: t.icon, name: t.name,
                   value: (d.items || []).filter(function (x) { return x.type === t.key; }).length,
                   sub: t.desc }; }); },
        columns: [["name", "名称"], ["code", "编码"],
          ["type", "类型", function (r) { return '<span class="cx-tag blue">' + esc0(r.type) + "</span>"; }],
          ["host", "地址"],
          ["dataset", "默认数据集"],
          ["test_status", "最近测试", function (r) { return badge(r.test_status || "未测试"); }],
          ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }]],
        actions: [{ label: "测试连接", act: "ds-test", run: function (row) {
          return post("report/ds/test", { id: row.id }).then(function (r) {
            showResult(C, "连接测试 · " + row.name,
              "<b class='" + (r.ok ? "cx-ok" : "cx-err") + "'>" + esc0(r.message) + "</b><br><br>" +
              (r.checks || []).map(function (x) { return "· " + esc0(x); }).join("<br>"));
            refresh(); }); } },
          { label: "启停", act: "ds-toggle", run: function (row) {
            return post("report/toggle", { kind: "ds_source", id: row.id, enabled: row.enabled ? 0 : 1 })
              .then(function () { refresh(); }); } }],
        form: function (d) {
          return [{ k: "name", title: "名称", full: true }, { k: "code", title: "编码" },
            { k: "type", title: "类型", type: "select", options: ["platform", "mysql", "clickhouse", "sqlite", "api", "file"] },
            { k: "host", title: "主机" }, { k: "port", title: "端口", type: "number" },
            { k: "database", title: "数据库" }, { k: "username", title: "用户名" },
            { k: "password", title: "密码" }, { k: "url", title: "接口地址" },
            { k: "path", title: "文件路径" },
            { k: "dataset", title: "默认数据集", type: "select",
              options: ((d.catalog || {}).datasets || []).map(function (x) { return [x.key, x.name]; }) },
            { k: "enabled", title: "状态", type: "checkbox" },
            { k: "desc", title: "说明", type: "textarea", full: true }];
        },
        values: function (r) { return { name: r.name || "", code: r.code || "", type: r.type || "platform",
          host: r.host || "", port: r.port || 3306, database: r.database || "ops",
          username: r.username || "", password: r.password || "", url: r.url || "",
          path: r.path || "", dataset: r.dataset || "ext_logs",
          enabled: r.enabled == null ? 1 : r.enabled, desc: r.desc || "" }; },
        save: function (v, row, d) {
          v.kind = "ds_source"; v.id = row ? row.id : "";
          if (!v.dataset) v.dataset = (d.catalog.datasets[0] || {}).key;
          return post("report/save", v);
        },
        remove: function (row) { return post("report/delete", { kind: "ds_source", id: row.id }); }
      });
      reportPage("report-dataview", {
        title: "数据视图", desc: "以白名单只读 SQL 或向导式字段配置定义数据视图，在线预览真实结果",
        badge: "报表中心", api: "report/list?kind=ds_view", key: "items",
        hint: "自定义 SQL 仅允许 SELECT，且引用表须在数据集白名单内；视图可被图表与数据服务复用。",
        stats: function (d) { return [["数据视图", (d.items || []).length, "已定义"],
          ["已发布", (d.items || []).filter(function (x) { return x.enabled; }).length, "可调用"],
          ["数据集", (d.catalog.datasets || []).length, "只读白名单"]]; },
        columns: [["name", "视图名称"], ["code", "编码"], ["dataset", "主数据集"],
          ["source_id", "数据源", function (r) { return esc0(short(r.source_id, 20)); }],
          ["sql", "查询", function (r) { return esc0(short(r.sql || "(向导模式)", 34)); }],
          ["limit", "行上限"], ["status", "状态", function (r) { return badge(r.status); }]],
        actions: [{ label: "预览", act: "v-prev", run: function (row) {
          return get("report/view/preview?id=" + encodeURIComponent(row.id) + "&limit=50")
            .then(function (r) {
              showResult(C, "视图预览 · " + row.name,
                "SQL：<code>" + esc0(short(r.sql, 180)) + "</code><br>共 " + r.total + " 行<br>" +
                tblHtml((r.columns || []).map(function (c) { return [c.key, c.key]; }), r.rows, C, null));
              }); } },
          { label: "启停", act: "v-toggle", run: function (row) {
            return post("report/toggle", { kind: "ds_view", id: row.id, enabled: row.enabled ? 0 : 1 })
              .then(function () { refresh(); }); } }],
        form: function (d) {
          return [{ k: "name", title: "视图名称", full: true }, { k: "code", title: "编码" },
            { k: "source_id", title: "数据源", type: "select",
              options: (d.catalog.sources || []).map(function (x) { return [x.id, x.name]; }) },
            { k: "dataset", title: "主数据集", type: "select",
              options: (d.catalog.datasets || []).map(function (x) { return [x.key, x.name]; }) },
            { k: "sql", title: "只读 SQL（留空为向导模式）", type: "textarea", full: true },
            { k: "fields", title: "输出字段(逗号分隔)", full: true },
            { k: "limit", title: "行上限", type: "number" },
            { k: "enabled", title: "状态", type: "checkbox" },
            { k: "desc", title: "说明", type: "textarea", full: true }];
        },
        values: function (r) { return { name: r.name || "", code: r.code || "",
          source_id: r.source_id || "", dataset: r.dataset || "ext_logs", sql: r.sql || "",
          fields: (r.fields || []).join(","), limit: r.limit || 200,
          enabled: r.enabled == null ? 1 : r.enabled, desc: r.desc || "" }; },
        save: function (v, row) {
          v.kind = "ds_view"; v.id = row ? row.id : "";
          v.fields = String(v.fields || "").split(/[,，]/).map(function (x) { return x.trim(); }).filter(Boolean);
          return post("report/save", v);
        },
        remove: function (row) { return post("report/delete", { kind: "ds_view", id: row.id }); }
      });
      reportPage("report-viz", {
        title: "可视化设计", desc: "把数据视图绑定为柱状 / 折线 / 饼环 / 面积 / 数据表，配置维度、度量与聚合",
        badge: "报表中心", api: "report/list?kind=ds_chart", key: "items",
        stats: function (d) { return [["图表", (d.items || []).length, "已配置"],
          ["可绑定视图", (d.catalog.views || []).length, "来自数据视图"],
          ["图表类型", (d.catalog.chart_types || []).length, "统一绿白主题"]]; },
        columns: [["name", "图表名称"],
          ["view_id", "数据视图", function (r) { return esc0(short(r.view_id, 24)); }],
          ["chart_type", "类型", function (r) { return '<span class="cx-tag">' + esc0(r.chart_type) + "</span>"; }],
          ["x_field", "维度"], ["y_field", "度量"], ["agg", "聚合"],
          ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }]],
        actions: [{ label: "预览", act: "c-prev", run: function (row) {
          return get("report/chart/preview?id=" + encodeURIComponent(row.id)).then(function (r) {
            showResult(C, "图表预览 · " + row.name,
              "<b>" + esc0(r.source_view) + "</b> · " + esc0(row.chart_type) + " · " + r.total + " 组<br><br>" +
              svgBars(r.labels, r.values, row.color || G) +
              tblHtml([["name", "维度"], ["value", "数值"]], r.rows, C, null));
          }); } },
          { label: "启停", act: "c-toggle", run: function (row) {
            return post("report/toggle", { kind: "ds_chart", id: row.id, enabled: row.enabled ? 0 : 1 })
              .then(function () { refresh(); }); } }],
        form: function (d) {
          return [{ k: "name", title: "图表名称", full: true },
            { k: "view_id", title: "数据视图", type: "select", full: true,
              options: (d.catalog.views || []).map(function (x) { return [x.id, x.name]; }) },
            { k: "chart_type", title: "图表类型", type: "select",
              options: (d.catalog.chart_types || []).map(function (x) { return [x.key, x.name]; }) },
            { k: "agg", title: "聚合方式", type: "select",
              options: (d.catalog.aggs || []).map(function (x) { return [x.key, x.name]; }) },
            { k: "x_field", title: "维度字段" }, { k: "y_field", title: "度量字段" },
            { k: "color", title: "主题色" }, { k: "enabled", title: "状态", type: "checkbox" },
            { k: "desc", title: "说明", type: "textarea", full: true }];
        },
        values: function (r) { return { name: r.name || "", view_id: r.view_id || "",
          chart_type: r.chart_type || "bar", agg: r.agg || "sum",
          x_field: r.x_field || "name", y_field: r.y_field || "value",
          color: r.color || G, enabled: r.enabled == null ? 1 : r.enabled, desc: r.desc || "" }; },
        save: function (v, row) { v.kind = "ds_chart"; v.id = row ? row.id : ""; return post("report/save", v); },
        remove: function (row) { return post("report/delete", { kind: "ds_chart", id: row.id }); }
      });
      reportPage("report-service", {
        title: "数据服务", desc: "把数据视图发布为 JSON 数据服务，记录调用次数与最近调用方",
        badge: "报表中心", api: "report/list?kind=ds_service", key: "items",
        stats: function (d) { return [["数据服务", (d.items || []).length, "已发布"],
          ["累计调用", (d.items || []).reduce(function (a, b) { return a + num(b.calls); }, 0), "真实计数"],
          ["可绑定视图", (d.catalog.views || []).length, "复用视图"]]; },
        columns: [["name", "服务名称"], ["code", "服务编码"],
          ["path", "路径", function (r) { return esc0(short(r.path, 28)); }],
          ["method", "方法"], ["view_id", "绑定视图", function (r) { return esc0(short(r.view_id, 22)); }],
          ["calls", "调用次数"], ["auth", "鉴权"],
          ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }]],
        actions: [{ label: "调用", act: "s-call", run: function (row) {
          return get("report/service/call?code=" + encodeURIComponent(row.code) + "&limit=30")
            .then(function (r) {
              showResult(C, "服务调用 · " + row.name,
                "共 " + r.total + " 行 · " + esc0(r.generated) + "<br>" +
                tblHtml((r.columns || []).map(function (c) { return [c, c]; }), r.rows, C, null));
              refresh(); }); } },
          { label: "启停", act: "s-toggle", run: function (row) {
            return post("report/toggle", { kind: "ds_service", id: row.id, enabled: row.enabled ? 0 : 1 })
              .then(function () { refresh(); }); } }],
        form: function (d) {
          return [{ k: "name", title: "服务名称", full: true }, { k: "code", title: "服务编码" },
            { k: "method", title: "请求方法", type: "select", options: ["GET", "POST"] },
            { k: "path", title: "发布路径", full: true },
            { k: "view_id", title: "绑定视图", type: "select", full: true,
              options: (d.catalog.views || []).map(function (x) { return [x.id, x.name]; }) },
            { k: "params", title: "参数(逗号分隔)" },
            { k: "auth", title: "鉴权", type: "select", options: ["session", "token", "public"] },
            { k: "enabled", title: "状态", type: "checkbox" },
            { k: "desc", title: "说明", type: "textarea", full: true }];
        },
        values: function (r) { return { name: r.name || "", code: r.code || "",
          method: r.method || "GET", path: r.path || "/api/ext/report/service/call",
          view_id: r.view_id || "", params: (r.params || []).join(","),
          auth: r.auth || "session", enabled: r.enabled == null ? 1 : r.enabled, desc: r.desc || "" }; },
        save: function (v, row) {
          v.kind = "ds_service"; v.id = row ? row.id : "";
          v.params = String(v.params || "").split(/[,，]/).map(function (x) { return x.trim(); }).filter(Boolean);
          return post("report/save", v);
        },
        remove: function (row) { return post("report/delete", { kind: "ds_service", id: row.id }); }
      });

      /* ================= 3. 日志接入（差异化参数） ================= */
      function sourceForm(cat, row) {
        var kinds = cat.kinds || [];
        function open(kind) {
          var k = kinds.filter(function (x) { return x.key === kind; })[0] || kinds[0];
          var cfg = (row && row.config) || {};
          var vals = { name: row ? row.name : (k.name + " 接入源"),
                       kind: k.key, parser: row ? (row.parser || "json") : "json",
                       parse_id: row ? (row.parse_id || "") : "",
                       enabled: row ? row.enabled : 1 };
          (k.fields || []).forEach(function (f) {
            vals["cfg_" + f.key] = row ? (cfg[f.key] == null ? f.default : cfg[f.key]) : f.default;
          });
          var fields = [
            { k: "name", title: "接入源名称", full: true },
            { k: "kind", title: "接入方式", type: "select", full: true,
              options: kinds.map(function (x) { return [x.key, x.icon + " " + x.name + (x.real ? " · 真实拉取" : "")]; }) }
          ].concat((k.fields || []).map(function (f) {
            var o = { k: "cfg_" + f.key, title: f.title + (f.required ? " *" : ""),
                      type: f.type === "select" ? "select" : f.type === "textarea" ? "textarea" :
                            f.type === "number" ? "number" : "text",
                      options: f.options, full: f.type === "textarea",
                      help: f.help || "" };
            if (f.type === "number") o.type = "number";
            return o;
          })).concat([
            { k: "parser", title: "解析器", type: "select", options: ["json", "regex", "delimiter"] },
            { k: "enabled", title: "状态", type: "checkbox" }
          ]);
          C.openForm((row ? "编辑" : "新建") + " · 日志接入源", fields, vals, function (v) {
            var config = {};
            (k.fields || []).forEach(function (f) { config[f.key] = v["cfg_" + f.key]; });
            return post("log/hub/source/save", {
              id: row ? row.id : "", name: v.name, kind: v.kind, code: v.kind,
              parser: v.parser, enabled: v.enabled, config: config
            }).then(function (r) { C.toast(r.message || "已保存"); refresh(); });
          });
          var sel = document.getElementById("f_kind");
          if (sel) sel.onchange = function () { open(sel.value); };
          var note = document.createElement("div");
          note.className = "cx-form-note";
          note.style.gridColumn = "1/-1";
          note.innerHTML = "当前方式：<b>" + esc0(k.name) + "</b> · " + esc0(k.desc) +
            "　|　切换方式后参数表单会同步变化，各方式参数互相独立。";
          var body = document.getElementById("mBody");
          if (body) body.appendChild(note);
        }
        open(row ? row.kind : (kinds[0] || {}).key || "file");
      }
      pages["log-ingest"] = function (el) {
        return Promise.all([get("log/hub/catalog"), get("log/hub/sources"), get("log/hub/overview")])
          .then(function (all) {
            var cat = all[0], d = all[1], ov = all[2], rows = d.sources || [];
            var html = head("日志接入配置",
              "不同接入方式展示不同参数组；文件 / 数据库 / 平台内部 / 接口推送均为真实数据拉取或写入",
              "差异化参数") +
              kpis([["接入源", ov.sources, "启用 " + ov.enabled_sources],
                    ["累计接入", ov.ingested, "真实写入日志库"],
                    ["日志总量", ov.total_logs, "含历史与归档"],
                    ["采集任务", ov.tasks, "启用 " + ov.enabled_tasks]]) +
              iconGrid((cat.kinds || []).map(function (k) {
                return { icon: k.icon, name: k.name,
                         value: (ov.by_kind || []).filter(function (x) { return x.key === k.key; })[0].count,
                         sub: (k.real ? "真实拉取" : "推送/回退") + " · " + k.mode }; })) +
              panel("接入源清单", "「测试」做真实连通性验证；「立即采集」按当前参数读取真实数据并落库",
                '<div class="cx-toolbar"><button class="cx-btn" data-act="lg-create">＋ 新建接入源</button>' +
                '<button class="cx-btn ghost" data-act="lg-reload">刷新</button></div>' +
                tblHtml([["name", "接入源"],
                  ["kind_name", "方式", function (r) { return '<span class="cx-tag blue">' + esc0(r.kind_name) + "</span>"; }],
                  ["mode", "模式", function (r) { return esc0(r.mode === "push" ? "推送" : "拉取"); }],
                  ["real", "真实数据", function (r) { return r.real ? '<span class="cx-ok">是</span>' : '<span class="cx-muted">推送/回退</span>'; }],
                  ["total", "累计条数"], ["last_run", "最近采集", function (r) { return fmt(r.last_run); }],
                  ["status", "状态", function (r) { return badge(r.enabled ? r.status || "正常" : "停用"); }]],
                  rows, C, [{ label: "测试", act: "lg-test" }, { label: "立即采集", act: "lg-pull" },
                            { label: "编辑", act: "lg-edit" }, { label: "启停", act: "lg-toggle" },
                            { label: "删除", act: "lg-del", red: true }])) +
              panel("最近接入批次", "每次真实采集记录行数、来源说明与批次号",
                tblHtml([["name", "批次"], ["count", "条数"],
                  ["note", "来源说明", function (r) { return esc0(short(r.note, 52)); }],
                  ["status", "状态", function (r) { return badge(r.status); }],
                  ["created", "时间", function (r) { return fmt(r.created); }]],
                  ov.batches || [], C, null));
            el.innerHTML = '<div class="cx-wrap">' + html + "</div>";
            C.bindActs(el, {
              "lg-create": function () { sourceForm(cat, null); },
              "lg-edit": function (ds) { sourceForm(cat, rows[num(ds.i)]); },
              "lg-reload": function () { refresh(); },
              "lg-test": function (ds) {
                var r = rows[num(ds.i)];
                return post("log/hub/source/test", { id: r.id }).then(function (x) {
                  showResult(C, "连通性测试 · " + r.name,
                    "<b class='" + (x.ok ? "cx-ok" : "cx-err") + "'>" + esc0(x.message) + "</b><br><br>" +
                    (x.checks || []).map(function (c) { return "· " + esc0(c); }).join("<br>") +
                    ((x.samples || []).length ? "<br><br><b>样例数据</b><br>" +
                      x.samples.map(function (s) { return esc0(short(s, 160)); }).join("<br>") : ""));
                }); },
              "lg-pull": function (ds) {
                var r = rows[num(ds.i)];
                return post("log/hub/source/pull", { id: r.id }).then(function (x) {
                  C.toast(x.message || "采集完成"); refresh(); }); },
              "lg-toggle": function (ds) {
                var r = rows[num(ds.i)];
                return post("entity", { kind: "log_source", id: r.id,
                                        enabled: r.enabled ? 0 : 1,
                                        status: r.enabled ? "停用" : "正常" })
                  .then(function () { refresh(); }); },
              "lg-del": async function (ds) {
                var r = rows[num(ds.i)];
                if (!(await C.confirmModal("删除", "确认删除接入源「" + r.name + "」？", true))) return;
                return post("entity/delete", { kind: "log_source", id: r.id })
                  .then(function () { refresh(); }); }
            });
          });
      };

      /* ================= 4. 采集任务 / 解析任务 ================= */
      pages["log-tasks"] = function (el) {
        return get("log/hub/tasks").then(function (d) {
          return manage(el, {
            title: "日志采集任务", desc: "绑定接入源与解析规则，可配置调度间隔、批次大小、过滤条件与重试；立即执行即真实写入日志",
            badge: "可配置可追踪", api: "log/hub/tasks", key: "tasks",
            stats: function () { return [["采集任务", (d.tasks || []).length, "已配置"],
              ["启用任务", (d.tasks || []).filter(function (x) { return x.enabled; }).length, "参与调度"],
              ["累计采集", (d.tasks || []).reduce(function (a, b) { return a + num(b.total); }, 0), "条日志"]]; },
            columns: [["name", "任务名称"], ["source_name", "接入源"], ["parse_name", "解析规则"],
              ["interval", "间隔(s)"], ["batch_size", "批次"],
              ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }],
              ["last_status", "最近执行", function (r) { return badge(r.last_status || "未运行"); }],
              ["last_count", "最近条数"]],
            actions: [{ label: "立即执行", act: "lt-run", run: function (row) {
              return post("log/hub/task/run", { id: row.id }).then(function (r) {
                C.toast(r.message || "已执行"); refresh(); }); } },
              { label: "启停", act: "lt-toggle", run: function (row) {
                return post("log/hub/task/save", { id: row.id, name: row.name,
                  source_id: row.source_id, interval: row.interval,
                  enabled: row.enabled ? 0 : 1 }).then(function () { refresh(); }); } }],
            form: function () {
              return [{ k: "name", title: "任务名称", full: true },
                { k: "source_id", title: "接入源", type: "select", full: true,
                  options: (d.sources || []).map(function (x) { return [x.id, x.name]; }) },
                { k: "parse_id", title: "解析规则", type: "select", full: true,
                  options: [["", "默认解析"]].concat((d.parses || []).map(function (x) { return [x.id, x.name]; })) },
                { k: "interval", title: "调度间隔(秒)", type: "number" },
                { k: "batch_size", title: "单批条数", type: "number" },
                { k: "filter", title: "过滤条件" }, { k: "system", title: "默认系统" },
                { k: "retry", title: "失败重试", type: "number" },
                { k: "enabled", title: "状态", type: "checkbox" },
                { k: "desc", title: "说明", type: "textarea", full: true }];
            },
            values: function (r) { return { name: r.name || "", source_id: r.source_id || "",
              parse_id: r.parse_id || "", interval: r.interval || 300,
              batch_size: r.batch_size || 50, filter: r.filter || "", system: r.system || "",
              retry: r.retry == null ? 1 : r.retry, enabled: r.enabled == null ? 1 : r.enabled,
              desc: r.desc || "" }; },
            save: function (v, row) { v.id = row ? row.id : ""; return post("log/hub/task/save", v); },
            remove: function (row) { return post("log/hub/task/delete", { id: row.id }); },
            extra: function () {
              return panel("最近采集运行", "每次执行记录状态、写入条数与来源说明",
                tblHtml([["name", "任务"], ["status", "状态", function (r) { return badge(r.status); }],
                  ["count", "写入条数"], ["note", "来源", function (r) { return esc0(short(r.note, 46)); }],
                  ["started", "时间", function (r) { return fmt(r.started); }]],
                  [], C, null));
            }
          });
        });
      };
      pages["log-parse"] = function (el) {
        return get("log/hub/parses").then(function (d) {
          return manage(el, {
            title: "日志解析任务", desc: "JSON / 正则分组 / 分隔符三种解析器，字段映射可配置并支持在线试跑",
            badge: "可配置可试跑", api: "log/hub/parses", key: "parses",
            stats: function () { return [["解析规则", (d.parses || []).length, "已配置"],
              ["启用", (d.parses || []).filter(function (x) { return x.enabled; }).length, "参与解析"],
              ["累计处理", (d.parses || []).reduce(function (a, b) { return a + num(b.processed); }, 0), "条日志"]]; },
            columns: [["name", "规则名称"],
              ["kind", "类型", function (r) { return '<span class="cx-tag">' + esc0(r.kind) + "</span>"; }],
              ["pattern", "表达式", function (r) { return esc0(short(r.pattern || "(默认)", 42)); }],
              ["delimiter", "分隔符"], ["processed", "已处理"],
              ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }]],
            actions: [{ label: "试跑", act: "lp-test", run: function (row) {
              var sample = (d.parsers || []).filter(function (x) { return x.key === row.kind; })[0];
              return post("log/hub/parse/test", { kind: row.kind, pattern: row.pattern,
                delimiter: row.delimiter, fields_map: row.fields_map,
                sample: sample ? sample.sample : "" }).then(function (r) {
                  showResult(C, "解析试跑 · " + row.name,
                    "<b>样例</b><br>" + esc0(r.sample) + "<br><br><b>解析结果</b>" + jsonBlock(r.parsed));
                }); } },
              { label: "执行解析", act: "lp-run", run: function (row) {
                return post("log/hub/parse/run", { limit: 200 }).then(function (r) {
                  C.toast("已解析 " + r.parsed + " 条"); refresh(); }); } },
              { label: "启停", act: "lp-toggle", run: function (row) {
                return post("log/hub/parse/save", { id: row.id, name: row.name, kind: row.kind,
                  enabled: row.enabled ? 0 : 1 }).then(function () { refresh(); }); } }],
            form: function () {
              return [{ k: "name", title: "规则名称", full: true },
                { k: "kind", title: "解析类型", type: "select",
                  options: (d.parsers || []).map(function (x) { return [x.key, x.name]; }) },
                { k: "delimiter", title: "分隔符" },
                { k: "pattern", title: "正则表达式（regex）", type: "textarea", full: true },
                { k: "fields_map", title: "字段映射(JSON)", type: "textarea", full: true },
                { k: "enabled", title: "状态", type: "checkbox" },
                { k: "desc", title: "说明", type: "textarea", full: true }];
            },
            values: function (r) { return { name: r.name || "", kind: r.kind || "json",
              delimiter: r.delimiter || "|", pattern: r.pattern || "",
              fields_map: JSON.stringify(r.fields_map || {}),
              enabled: r.enabled == null ? 1 : r.enabled, desc: r.desc || "" }; },
            save: function (v, row) {
              v.id = row ? row.id : "";
              try { v.fields_map = JSON.parse(v.fields_map || "{}"); } catch (e) { v.fields_map = {}; }
              return post("log/hub/parse/save", v);
            },
            remove: function (row) { return post("entity/delete", { kind: "log_parse", id: row.id }); }
          });
        });
      };

      /* ================= 5. 生命周期归档 ================= */
      pages["archive-policy"] = function (el) {
        var cat = qs("cat", "log");
        if (["log", "alert", "metric"].indexOf(cat) < 0) cat = "log";
        var names = { log: "日志数据", alert: "告警数据", metric: "指标数据" };
        var seg = '<div class="cx-seg">' + [["log", "日志归档"], ["alert", "告警归档"], ["metric", "指标归档"]]
          .map(function (x) { return '<button data-acat="' + x[0] + '" class="' + (cat === x[0] ? "on" : "") + '">' + x[1] + "</button>"; }).join("") + "</div>";
        return Promise.all([get("archive/datasets"), get("archive/policies"), get("archive/stats")])
          .then(function (all) {
            var ds = all[0], pol = all[1], st = all[2];
            var rows = (ds.datasets || []).filter(function (x) { return x.category === cat; });
            var policies = (pol.policies || []).filter(function (x) { return x.category === cat; });
            var cstat = (st.categories || []).filter(function (x) { return x.key === cat; })[0] || {};
            var html = head("生命周期归档 · " + names[cat],
              "按数据集分别设置 热 / 温 / 冷 / 归档 / 清理 天数；归档行在查询层与热表合并，上层完全无感",
              "逻辑层屏蔽") + seg +
              kpis([["热表数据", cstat.hot || 0, names[cat] + "在线"],
                    ["归档数据", cstat.archived || 0, "透明回读"],
                    ["生效策略", policies.filter(function (x) { return x.enabled; }).length, "按数据集"],
                    ["归档批次", (st.batches || []).length, "最近执行"]]) +
              panel("数据集生命周期", "平台自动发现真实数据集；命中策略后按该策略独立流转，未命中则使用默认生命周期",
                '<div class="cx-toolbar"><button class="cx-btn" data-act="ar-preview">预览本类归档</button>' +
                '<button class="cx-btn ghost" data-act="ar-run">执行归档</button>' +
                '<button class="cx-btn gray" data-act="ar-reload">刷新</button>' +
                '<span class="spacer"></span><span class="cx-muted">归档动作：' +
                esc0((policies[0] || {}).action || "move") + "</span></div>" +
                tblHtml([["dim", "划分维度"], ["dataset", "数据集"], ["hot", "热表行数"],
                  ["archived", "已归档"],
                  ["policy", "命中策略", function (r) { return r.policy_id ? '<span class="cx-tag">' + esc0(r.policy) + "</span>" : '<span class="cx-tag gray">默认</span>'; }],
                  ["lifecycle", "生命周期", function (r) { var l = r.lifecycle || {}; return "热" + l.hot_days + " / 温" + l.warm_days + " / 冷" + l.cold_days + " / 归档" + l.archive_after_days + " / 清理" + l.retention_days; }],
                  ["age_days", "最老数据(天)"]], rows, C, null)) +
              panel("归档策略", "同一数据集可配多条策略，优先级高者生效；支持归档保留 / 归档并清理 / 仅清理",
                '<div class="cx-toolbar"><button class="cx-btn" data-act="ap-create">＋ 新建策略</button></div>' +
                tblHtml([["name", "策略名称"], ["dataset_dim", "维度"],
                  ["dataset_value", "数据集", function (r) { return esc0(r.dataset_value || "全部"); }],
                  ["hot_days", "热(天)"], ["warm_days", "温(天)"], ["cold_days", "冷(天)"],
                  ["archive_after_days", "归档(天)"], ["retention_days", "清理(天)"],
                  ["action", "动作"], ["archived_count", "已归档"],
                  ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }]],
                  policies, C, [{ label: "预览", act: "ap-preview" }, { label: "编辑", act: "ap-edit" },
                                { label: "启停", act: "ap-toggle" }, { label: "删除", act: "ap-del", red: true }])) +
              panel("统一查询（热表 + 归档表）", "查询时自动合并两种存储，返回结果不区分底层位置",
                '<div class="cx-toolbar"><select id="cxArcQ" class="cx-btn gray" style="padding:6px 10px">' +
                '<option value="">全部级别</option><option value="ERROR">ERROR</option><option value="FATAL">FATAL</option>' +
                '<option value="紧急">紧急</option><option value="严重">严重</option></select>' +
                '<input id="cxArcSys" placeholder="系统名(可选)" style="border:1px solid #e2e9e5;border-radius:7px;padding:6px 10px;font-size:12px">' +
                '<button class="cx-btn" data-act="aq-run">查询</button></div>' +
                '<div id="cxArcResult"><div class="cx-empty">点击「查询」查看合并结果</div></div>');
            el.innerHTML = '<div class="cx-wrap">' + html + "</div>";
            el.querySelectorAll("[data-acat]").forEach(function (b) {
              b.onclick = function () { setQs("cat", b.dataset.acat); refresh(); };
            });
            function policyForm(row) {
              var f = [
                { k: "name", title: "策略名称", full: true },
                { k: "category", title: "数据类别", type: "select", options: [["log", "日志数据"], ["alert", "告警数据"], ["metric", "指标数据"]] },
                { k: "dataset_dim", title: "划分维度", type: "select", options: ["all", "system", "source", "level", "metric_key", "object_id"] },
                { k: "dataset_value", title: "数据集值(留空为全部)" },
                { k: "match", title: "匹配方式", type: "select", options: ["exact", "contains", "prefix", "all"] },
                { k: "hot_days", title: "热数据(天)", type: "number" },
                { k: "warm_days", title: "温数据(天)", type: "number" },
                { k: "cold_days", title: "冷数据(天)", type: "number" },
                { k: "archive_after_days", title: "归档阈值(天)", type: "number" },
                { k: "retention_days", title: "清理阈值(天)", type: "number" },
                { k: "action", title: "归档动作", type: "select", options: [["copy", "归档保留"], ["move", "归档并清理热表"], ["purge", "仅清理热表"]] },
                { k: "storage", title: "归档存储", type: "select", options: ["平台归档表", "ClickHouse 冷存", "对象存储"] },
                { k: "priority", title: "优先级", type: "number" },
                { k: "enabled", title: "状态", type: "checkbox" },
                { k: "desc", title: "说明", type: "textarea", full: true }
              ];
              var v = row ? Object.assign({}, row) : { category: cat, dataset_dim: "all", match: "exact",
                hot_days: 7, warm_days: 30, cold_days: 90, archive_after_days: 180,
                retention_days: 365, action: "move", storage: "平台归档表", priority: 0, enabled: 1 };
              C.openForm((row ? "编辑" : "新建") + " · 归档策略", f, v, function (x) {
                x.id = row ? row.id : "";
                return post("archive/policy/save", x).then(function () { C.toast("已保存"); refresh(); });
              });
            }
            C.bindActs(el, {
              "ar-reload": function () { refresh(); },
              "ar-preview": function () {
                return post("archive/run", { dry_run: 1 }).then(function (r) {
                  showResult(C, "归档预览", esc0(r.message) + "<br><br>" +
                    tblHtml([["name", "策略"], ["category", "类别"], ["matched", "命中行数"]],
                            r.results || [], C, null)); }); },
              "ar-run": async function () {
                if (!(await C.confirmModal("执行归档", "确认执行归档？归档并清理策略会从热表移除数据（可在归档表回迁）。", true, "确认执行"))) return;
                return post("archive/run", {}).then(function (r) {
                  C.toast(r.message || "归档完成"); refresh(); }); },
              "ap-create": function () { policyForm(null); },
              "ap-edit": function (ds) { policyForm(policies[num(ds.i)]); },
              "ap-toggle": function (ds) {
                var r = policies[num(ds.i)];
                return post("archive/policy/toggle", { id: r.id, enabled: r.enabled ? 0 : 1 })
                  .then(function () { refresh(); }); },
              "ap-del": async function (ds) {
                var r = policies[num(ds.i)];
                if (!(await C.confirmModal("删除", "确认删除策略「" + r.name + "」？", true))) return;
                return post("archive/policy/delete", { id: r.id }).then(function () { refresh(); }); },
              "ap-preview": function (ds) {
                var r = policies[num(ds.i)];
                return get("archive/preview?id=" + encodeURIComponent(r.id)).then(function (x) {
                  showResult(C, "策略预览 · " + r.name,
                    "命中 " + x.matched + " 行<br>最老 " + esc0(x.oldest) + " · 最新 " + esc0(x.newest) +
                    "<br>动作：" + esc0(x.action)); }); },
              "aq-run": function () {
                var lvl = (document.getElementById("cxArcQ") || {}).value || "";
                var sys = (document.getElementById("cxArcSys") || {}).value || "";
                var q = "archive/query?category=" + cat + "&limit=50&shield=0&level=" +
                  encodeURIComponent(lvl) + "&system=" + encodeURIComponent(sys);
                return get(q).then(function (r) {
                  var box = document.getElementById("cxArcResult");
                  if (box) box.innerHTML = '<div class="cx-hint">热表 ' + r.hot + " 行 + 归档 " +
                    r.archived + " 行，合并后 " + r.total + " 条（_store 仅诊断展示）</div>" +
                    tblHtml([["time", "时间"], ["system", "系统"], ["level", "级别"],
                      ["message", "内容", function (x) { return esc0(short(x.message || x.title || x.metric_key, 42)); }],
                      ["_store", "存储层", function (x) { return '<span class="cx-tag ' + (x._store === "归档表" ? "blue" : "") + '">' + esc0(x._store) + "</span>"; }]],
                      r.rows || [], C, null);
                }); }
            });
          });
      };

      return pages;
    }
  };
})();
