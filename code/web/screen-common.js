/* 大屏共享模块：设计器(screen-builder.html) 与独立查看页(dashboard-view.html) 共用。
   统一维护面板目录 SOURCES、definition 归一化、数据拉取、面板渲染、图表绘制与
   「点击表格行 → 动态切换钻取系统」的联动机制，避免两处定义漂移。 */
(function (global) {
  "use strict";

  /* R4.1：品牌色经 ds-tokens.js 统一消费（缺脚本时回退安全企业绿） */
  var BRAND = (global.DS && global.DS.get("brand")) || "#0A7F4B";
  var BRAND2 = (global.DS && global.DS.get("brand-2")) || "#2AB381";
  function _rgba(hex, a) {
    var h = String(hex || "").replace("#", "");
    if (!/^[0-9a-f]{6}$/i.test(h)) return hex;
    var n = parseInt(h, 16);
    return "rgba(" + (n >> 16 & 255) + "," + (n >> 8 & 255) + "," + (n & 255) + "," + a + ")";
  }

  /* T2.4 面板下钻按钮样式：设计器与查看页共用，避免两份 <style> 漂移 */
  if (!document.getElementById("sc-drill-style")) {
    var st = document.createElement("style");
    st.id = "sc-drill-style";
    st.textContent = ".panel-drill{cursor:pointer;border:1px solid color-mix(in srgb, var(--ds-brand-2,#2AB381) 45%, transparent);" +
      "background:color-mix(in srgb, var(--ds-brand,#0A7F4B) 14%, transparent);color:var(--ds-brand-2,#2AB381);border-radius:6px;" +
      "font-size:12px;line-height:1;padding:3px 6px;margin-left:6px;vertical-align:middle}" +
      ".panel-drill:hover{background:color-mix(in srgb, var(--ds-brand,#0A7F4B) 30%, transparent);" +
      "color:color-mix(in srgb, var(--ds-brand-2,#2AB381) 70%, #fff)}";
    document.head.appendChild(st);
  }

  var PALETTE = [BRAND, BRAND2, "#7FD1A6", "#4A90D9", "#FF9F40",
    "#E84C3D", "#F2C94C", "#9B59B6", "#1ABC9C", "#34495E"];
  var GREEN = BRAND;
  /* 表格中可作为「系统名」的列，按优先级匹配（name 兜底，避免把任务名当系统名） */
  var SYS_KEYS = ["system", "sys_name", "name"];

  /* 面板目录。
     kind: summary | chart | table
     chartIndex / tableIndex: 取视图中的第几个图表/表格；tableIndex 为 null 时用 columns/rows
     needsSys: 需要 sys 参数（指标钻取类组件）
     group: 设计器下拉分组 */
  var SOURCES = {
    // 告警分析
    "alert_analysis_top10": { module: "alert", sub: "analysis", kind: "chart", chartIndex: 0, title: "告警TOP10业务系统", group: "告警" },
    "alert_analysis_status": { module: "alert", sub: "analysis", kind: "chart", chartIndex: 1, title: "系统状态分布", group: "告警" },
    "alert_analysis_level": { module: "alert", sub: "analysis", kind: "chart", chartIndex: 2, title: "告警级别分布", group: "告警" },
    "alert_analysis_trend": { module: "alert", sub: "analysis", kind: "chart", chartIndex: 3, title: "今日告警趋势", group: "告警" },
    "alert_analysis_top10_table": { module: "alert", sub: "analysis", kind: "table", tableIndex: 0, title: "告警TOP10明细", group: "告警" },
    "alert_analysis_dept": { module: "alert", sub: "analysis", kind: "table", tableIndex: 1, title: "各部门告警与处置", group: "告警" },
    // 指标趋势
    "metric_trend_collect": { module: "metric", sub: "trend", kind: "chart", chartIndex: 0, title: "指标采集量趋势", group: "指标" },
    "metric_trend_health": { module: "metric", sub: "trend", kind: "chart", chartIndex: 1, title: "平均健康度趋势", group: "指标" },
    "metric_trend_alarm": { module: "metric", sub: "trend", kind: "chart", chartIndex: 2, title: "告警量趋势", group: "指标" },
    "metric_trend_table": { module: "metric", sub: "trend", kind: "table", tableIndex: null, title: "今日逐小时指标", group: "指标" },
    // 工作台
    "workbench_kpi": { module: "workbench", sub: "overview", kind: "summary", title: "核心KPI", group: "总览" },
    "workbench_dept_alerts": { module: "workbench", sub: "overview", kind: "chart", chartIndex: 0, title: "各部门告警分布", group: "总览" },
    "workbench_status_pie": { module: "workbench", sub: "overview", kind: "chart", chartIndex: 1, title: "总览·系统状态分布", group: "总览" },
    // 明细表
    "metric_manage_table": { module: "metric", sub: "manage", kind: "table", tableIndex: null, title: "指标目录", group: "明细" },
    "metric_board_table": { module: "metric", sub: "board", kind: "table", tableIndex: null, title: "指标看板", group: "明细" },
    "metric_collect_table": { module: "metric", sub: "collect", kind: "table", tableIndex: null, title: "采集任务", group: "明细" },
    "alert_list_table": { module: "alert", sub: "list", kind: "table", tableIndex: null, title: "告警列表", group: "明细" },
    // 告警列表已移除「TOP10 系统原始告警数」柱状图；旧看板引用平滑改指告警分析分布图
    "alert_list_chart": { module: "alert", sub: "analysis", kind: "chart", chartIndex: 0, title: "告警 TOP10 分布", group: "明细" },
    // 指标钻取详情（需 sys 参数）
    "metric_detail_kpi": { module: "metric", sub: "detail", kind: "summary", needsSys: true, title: "单系统指标KPI", group: "钻取" },
    "metric_detail_trend": { module: "metric", sub: "detail", kind: "chart", chartIndex: 0, needsSys: true, title: "单系统采集趋势", group: "钻取" },
    "metric_detail_metrics": { module: "metric", sub: "detail", kind: "table", tableIndex: 0, needsSys: true, title: "单系统指标清单", group: "钻取" },
    "metric_detail_hourly": { module: "metric", sub: "detail", kind: "table", tableIndex: 1, needsSys: true, title: "单系统逐小时明细", group: "钻取" },
    "metric_detail_alerts": { module: "metric", sub: "detail", kind: "table", tableIndex: 2, needsSys: true, title: "单系统近期告警", group: "钻取" },
    // CMDB 拓扑（可拖入大屏设计器；数据来自 /api/ext/topology）
    "cmdb_topo_global": { module: "cmdb", sub: "topology", kind: "topo", mode: "global", title: "全局分层拓扑", group: "拓扑" },
    "cmdb_topo_focus": { module: "cmdb", sub: "topology", kind: "topo", mode: "focus", needsSys: true, title: "单系统依赖拓扑", group: "拓扑" },
    "cmdb_topo_impact": { module: "cmdb", sub: "topology", kind: "topo", mode: "impact", needsSys: true, title: "变更影响面拓扑", group: "拓扑" },
    // 驾驶舱炫酷组件：全部复用现有 /api/view 数据，无新增后端接口
    "cockpit_kpi": { module: "workbench", sub: "overview", kind: "bigkpi", title: "核心指标·霓虹数字", group: "驾驶舱" },
    "cockpit_gauge": { module: "workbench", sub: "overview", kind: "gauge", title: "健康度环形仪表", group: "驾驶舱" },
    "cockpit_rank": { module: "alert", sub: "analysis", kind: "rank", chartIndex: 0, title: "告警 TOP 榜·光带", group: "驾驶舱" },
    "cockpit_spark": { module: "metric", sub: "trend", kind: "spark", chartIndex: 0, title: "采集量迷你趋势", group: "驾驶舱" },
    "cockpit_lights": { module: "workbench", sub: "overview", kind: "lights", title: "系统状态灯矩阵", group: "驾驶舱" },
    // 整屏式大屏：以 iframe 承载一个完整的独立大屏页（/static/ 下），保留其全部 2D/3D 效果
    "bizops_ops": { kind: "frame", url: "/static/bizops-ops-bigscreen.html", title: "企业智能运维监控大屏", group: "驾驶舱" },
    // 2D 增强（ECharts 高质量渲染，复用 /api/view 数据，与设计器内 canvas 2D 并存可选）
    "echart_alert_top10": { module: "alert", sub: "analysis", kind: "echart2d", chartIndex: 0, title: "告警TOP10·ECharts", group: "2D·ECharts" },
    "echart_alert_level": { module: "alert", sub: "analysis", kind: "echart2d", chartIndex: 2, title: "告警级别分布·ECharts", group: "2D·ECharts" },
    "echart_alert_trend": { module: "alert", sub: "analysis", kind: "echart2d", chartIndex: 3, title: "今日告警趋势·ECharts", group: "2D·ECharts" },
    "echart_metric_trend": { module: "metric", sub: "trend", kind: "echart2d", chartIndex: 0, title: "指标采集趋势·ECharts", group: "2D·ECharts" },
    // 3D 大屏组件（ECharts-GL，真实数据，需支持 WebGL 的浏览器）
    "s3d_alert_heat": { kind: "echart3d", sub: "alert_heat", title: "三维告警热力", group: "3D 大屏" },
    "s3d_alert_level_cube": { kind: "echart3d", sub: "alert_level_cube", title: "告警级别立方体", group: "3D 大屏" },
    "s3d_metric_scatter": { kind: "echart3d", sub: "metric_scatter", title: "指标三维散点", group: "3D 大屏" },
    "s3d_flyline": { kind: "echart3d", sub: "flyline", title: "全国飞线地图(3D)", group: "3D 大屏" }
  };

  var _cache = {};
  var _systemsCache = null;
  /* 联动状态：sys=当前系统，userPicked=是否由用户点击选定（定时刷新时保留） */
  var _link = { enabled: false, defaultSys: "", sys: "", userPicked: false, listeners: [] };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  async function http(path, opts) {
    var r = await fetch(path, Object.assign({ credentials: "same-origin" }, opts || {}));
    if (!r.ok) {
      var j = await r.json().catch(function () { return {}; });
      throw new Error(j.error || ("HTTP " + r.status));
    }
    return r.json();
  }

  /* 拉取视图；params（如 {sys:"容器平台"}）参与缓存键，保证不同参数互不串数据 */
  async function fetchView(module, sub, params) {
    var qs = "module=" + encodeURIComponent(module) + "&sub=" + encodeURIComponent(sub);
    if (params) {
      Object.keys(params).forEach(function (k) {
        if (params[k] != null && params[k] !== "") {
          qs += "&" + encodeURIComponent(k) + "=" + encodeURIComponent(params[k]);
        }
      });
    }
    if (_cache[qs]) return _cache[qs];
    var v = await http("/api/view?" + qs);
    _cache[qs] = v;
    return v;
  }

  function clearCache() { _cache = {}; _systemsCache = null; }

  /* 钻取类组件的系统下拉：复用 metric/detail 无参时的系统索引，无需新增后端接口 */
  async function loadSystems() {
    if (_systemsCache) return _systemsCache;
    var v = await fetchView("metric", "detail", null);
    _systemsCache = (v.rows || []).map(function (r) { return r.name || r.system; }).filter(Boolean);
    return _systemsCache;
  }

  // ---------------- definition 归一化 ----------------
  /* T2.4 面板下钻：drill = {module, sub, params}；module/sub 缺失视为未配置。
     大屏运行在门户 iframe 内，经 ops:navigate postMessage 回门户导航；
     独立全屏打开时降级为跳转门户 hash。默认不配置（不可点）。 */
  function normDrill(d) {
    if (!d || typeof d !== "object" || !d.module || !d.sub) return null;
    return { module: String(d.module), sub: String(d.sub), params: d.params || {} };
  }
  function drillToHash(d) {
    var q = Object.keys(d.params || {}).map(function (k) {
      return encodeURIComponent(k) + "=" + encodeURIComponent(d.params[k]);
    }).join("&");
    return d.module + "/" + d.sub + (q ? "?" + q : "");
  }
  /* 嵌在门户 iframe 里时经 ops:navigate 通知门户导航；
     独立全屏打开时降级为门户 hash 跳转（带下钻参数）。 */
  function navigateDrill(dr) {
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ type: "ops:navigate",
          module: dr.module, sub: dr.sub, params: dr.params || {} }, "*");
        return;
      }
    } catch (e) { /* 跨域受限，走降级 */ }
    location.href = "/#" + drillToHash(dr);
  }

  function normPanel(p) {
    p = p || {};
    var out = {
      source: p.source,
      title: p.title || (SOURCES[p.source] || {}).title || p.source,
      span: parseInt(p.span, 10) || 1,
      params: p.params || {},
      link: !!p.link,
      drill: normDrill(p.drill)
    };
    if (p.pos && typeof p.pos === "object") {
      out.pos = {
        x: Number(p.pos.x) || 0, y: Number(p.pos.y) || 0,
        w: Number(p.pos.w) || 340, h: Number(p.pos.h) || 220
      };
    }
    return out;
  }

  function defCanvas(c) {
    c = c || {};
    return { w: Number(c.w) || 1600, h: Number(c.h) || 900 };
  }

  /* 兼容旧格式（数组）、自动网格对象与自由排版对象（{panels, linkage, layout, canvas}） */
  function normalizeDefinition(d) {
    if (Array.isArray(d)) {
      return { panels: d.map(normPanel), linkage: { enabled: false, defaultSys: "" },
        layout: "auto", canvas: defCanvas(null) };
    }
    if (d && typeof d === "object") {
      var lk = d.linkage || {};
      return {
        panels: (d.panels || []).map(normPanel),
        linkage: { enabled: !!lk.enabled, defaultSys: lk.defaultSys || "" },
        layout: d.layout === "free" ? "free" : "auto",
        canvas: defCanvas(d.canvas)
      };
    }
    return { panels: [], linkage: { enabled: false, defaultSys: "" },
      layout: "auto", canvas: defCanvas(null) };
  }

  function buildDefinition(panels, linkage, extra) {
    extra = extra || {};
    return {
      panels: (panels || []).map(function (p) {
        var o = { source: p.source, title: p.title, span: p.span,
          params: p.params || {}, link: !!p.link, drill: normDrill(p.drill) };
        if (p.pos) o.pos = { x: p.pos.x, y: p.pos.y, w: p.pos.w, h: p.pos.h };
        return o;
      }),
      linkage: { enabled: !!(linkage && linkage.enabled),
        defaultSys: (linkage && linkage.defaultSys) || "" },
      layout: extra.layout === "free" ? "free" : "auto",
      canvas: defCanvas(extra.canvas)
    };
  }

  // ---------------- 联动状态 ----------------
  function currentLinkedSys() { return _link.sys || _link.defaultSys || ""; }

  /* 每次整屏重渲染前调用：清掉旧 listener（避免定时刷新累积），保留用户已选系统 */
  function resetLinkage(linkage) {
    linkage = linkage || {};
    _link.enabled = !!linkage.enabled;
    _link.defaultSys = linkage.defaultSys || "";
    _link.listeners = [];
    if (!_link.userPicked) _link.sys = _link.defaultSys || "";
  }

  function onLinkChange(fn) { if (typeof fn === "function") _link.listeners.push(fn); }

  function setLinkedSys(sys, userPicked) {
    _link.sys = sys || "";
    if (userPicked !== undefined) _link.userPicked = !!userPicked;
    _link.listeners.slice().forEach(function (fn) {
      try { fn(currentLinkedSys()); } catch (e) { /* 单个面板失败不影响其他 */ }
    });
    updateLinkBar();
  }

  function updateLinkBar() {
    var bar = document.getElementById("linkbar");
    var sys = currentLinkedSys();
    if (bar) {
      bar.innerHTML = '<span class="lb-t">🔗 表格行联动</span>'
        + '<span class="lb-sys">' + (sys ? "当前系统：" + esc(sys) : "点击表格中的系统行开始联动") + '</span>'
        + (sys ? '<button class="lb-clear" type="button">✕ 清除</button>' : '')
        + '<span class="lb-hint">钻取面板会同步切换</span>';
      var clr = bar.querySelector(".lb-clear");
      if (clr) clr.onclick = function () { setLinkedSys("", false); };
    }
    highlightRows();
  }

  function highlightRows() {
    var sys = currentLinkedSys();
    var rows = document.querySelectorAll("tr[data-sys]");
    for (var i = 0; i < rows.length; i++) {
      rows[i].classList.toggle("linked-active", !!sys && rows[i].getAttribute("data-sys") === sys);
    }
  }

  function findSysKey(columns) {
    for (var i = 0; i < SYS_KEYS.length; i++) {
      for (var j = 0; j < (columns || []).length; j++) {
        if (columns[j].key === SYS_KEYS[i]) return SYS_KEYS[i];
      }
    }
    return null;
  }

  function buildTable(tb, maxRows, opts) {
    opts = opts || {};
    var cols = tb.columns || [];
    var sysKey = opts.enabled ? findSysKey(cols) : null;
    var t = document.createElement("table");
    t.className = "ptbl";
    var h = "<thead><tr>";
    cols.forEach(function (c) { h += "<th>" + esc(c.title) + "</th>"; });
    h += "</tr></thead>";
    var b = "<tbody>";
    (tb.rows || []).slice(0, maxRows || 20).forEach(function (r) {
      var sysVal = sysKey ? String(r[sysKey] == null ? "" : r[sysKey]) : "";
      b += "<tr" + (sysKey && sysVal
        ? ' class="linkable" data-sys="' + esc(sysVal) + '" title="点击联动钻取面板：' + esc(sysVal) + '"'
        : "") + ">";
      cols.forEach(function (c) { b += "<td>" + esc(r[c.key]) + "</td>"; });
      b += "</tr>";
    });
    b += "</tbody>";
    t.innerHTML = h + b;
    if (sysKey) {
      t.addEventListener("click", function (e) {
        var tr = e.target.closest("tr[data-sys]");
        if (!tr) return;
        setLinkedSys(tr.getAttribute("data-sys"), true);
      });
    }
    return t;
  }

  /* ---------------- ECharts / ECharts-GL 懒加载与渲染 ----------------
     设计器默认保持轻量：仅在面板用到 2D/3D 时才动态载入图表库与地图，
     避免每次打开大屏都下载 1.6MB 脚本。WebGL 不可用或脚本失败时优雅降级。 */
  var _echartsReady = null, _glReady = null, _chinaReady = null;
  var _echartInst = [];

  function _loadScript(src) {
    return new Promise(function (res, rej) {
      var exist = document.querySelector('script[src="' + src + '"]');
      if (exist && exist.dataset.loaded) return res();
      var s = document.createElement("script");
      s.src = src; s.dataset.loaded = "1";
      s.onload = function () { res(); };
      s.onerror = function () { rej(new Error("脚本加载失败: " + src)); };
      document.head.appendChild(s);
    });
  }
  function ensureEcharts() {
    if (window.echarts) return Promise.resolve();
    if (_echartsReady) return _echartsReady;
    _echartsReady = _loadScript("/static/libs/echarts.min.js");
    return _echartsReady;
  }
  function ensureEchartsGL() {
    if (window.echarts && window.echartsGL) return Promise.resolve();
    if (_glReady) return _glReady;
    _glReady = ensureEcharts().then(function () {
      return _loadScript("/static/libs/echarts-gl.min.js");
    }).then(function () { window.echartsGL = true; });
    return _glReady;
  }
  function ensureChinaMap() {
    if (window.echarts && echarts.getMap && echarts.getMap("china")) return Promise.resolve(true);
    if (_chinaReady) return _chinaReady;
    var urls = [
      "/static/data/china.json",
      "https://geo.datav.aliyun.com/areas_v3/bound/100000_full.json",
      "https://cdn.jsdelivr.net/npm/echarts@4.9.0/map/json/china.json"
    ];
    _chinaReady = (function next(i) {
      if (i >= urls.length) return Promise.reject(new Error("地图数据获取失败"));
      return fetch(urls[i]).then(function (r) { return r.json(); }).then(function (geo) {
        echarts.registerMap("china", geo); return true;
      }).catch(function () { return next(i + 1); });
    })(0);
    return _chinaReady;
  }
  function _removeInst(inst) {
    var i = _echartInst.indexOf(inst);
    if (i >= 0) _echartInst.splice(i, 1);
  }
  function _disposeBox(box) {
    if (box && box._chart) {
      try { box._chart.dispose(); } catch (e) {}
      _removeInst(box._chart); box._chart = null;
    }
  }
  function _disposeEcharts() {
    _echartInst.slice().forEach(function (c) { try { c.dispose(); } catch (e) {} });
    _echartInst = [];
  }
  function _newEchart(box, H) {
    _disposeBox(box);
    box.innerHTML = "";
    var el = document.createElement("div");
    el.style.width = "100%";
    el.style.height = (H || 220) + "px";
    box.appendChild(el);
    var inst = echarts.init(el);
    box._chart = inst;
    _echartInst.push(inst);
    return inst;
  }

  window.addEventListener("resize", function () {
    _echartInst.forEach(function (c) { try { c.resize(); } catch (e) {} });
  });

  /* WebGL 能力检测：3D 组件前置判断，避免在无硬件加速时抛出难以理解的错误。 */
  function webglOK() {
    try {
      var c = document.createElement("canvas");
      return !!(window.WebGLRenderingContext &&
        (c.getContext("webgl") || c.getContext("experimental-webgl")));
    } catch (e) { return false; }
  }

  /* 3D 数据集批量缓存：每次整屏渲染（含 15s 自动刷新）只向后端请求一次，
     把 4 类 3D 数据集合并返回；renderBoard/renderEdit 在重建前调用 clear3DBatch 失效。 */
  var _3dBatch = null, _3dBatchKey = "";
  function clear3DBatch() { _3dBatch = null; _3dBatchKey = ""; }
  function ensure3DBatch(hours) {
    hours = hours || 24;
    if (_3dBatch && _3dBatchKey === String(hours)) return _3dBatch;
    _3dBatchKey = String(hours);
    _3dBatch = http("/api/ext/screen/3d/multi?hours=" + hours)
      .then(function (r) { return (r && r.ok !== false) ? r : {}; })
      .catch(function () { return {}; });
    return _3dBatch;
  }

  /* 2D：复用 /api/view 的图表数据，用 ECharts 高质量渲染（替代纯 Canvas 自绘）。 */
  function renderEchart2D(box, ch, cat, H) {
    var inst = _newEchart(box, H);
    var labels = ch.labels || [], vals = ch.values || [];
    var colors = ch.colors || PALETTE;
    var axisColor = "#2f5048", textColor = "#cfe9e2", dimColor = "#7fa6a0";
    var ctype = ch.type || "bar";
    var opt = {
      backgroundColor: "transparent",
      textStyle: { color: textColor },
      tooltip: { trigger: "axis" },
      grid: { left: 46, right: 18, top: 18, bottom: 28 }
    };
    if (ctype === "pie") {
      opt.tooltip.trigger = "item";
      opt.legend = { show: true, type: "scroll", top: 0, textStyle: { color: dimColor, fontSize: 10 },
        icon: "circle" };
      opt.series = [{
        type: "pie", radius: ["38%", "66%"], center: ["50%", "54%"], avoidLabelOverlap: true,
        itemStyle: { borderColor: "#062033", borderWidth: 2 },
        label: { color: "#eafff5", fontSize: 11, formatter: "{b}\n{c}" },
        labelLine: { length: 8, length2: 8, lineStyle: { color: dimColor } },
        data: labels.map(function (l, i) {
          return { name: l, value: vals[i] || 0, itemStyle: { color: colors[i % colors.length] } };
        })
      }];
    } else if (ctype === "line") {
      opt.xAxis = { type: "category", data: labels, boundaryGap: false,
        axisLine: { lineStyle: { color: axisColor } },
        axisLabel: { color: dimColor, fontSize: 10, interval: "auto" }, axisTick: { show: false } };
      opt.yAxis = { type: "value", splitLine: { lineStyle: { color: "rgba(25,224,224,.08)" } },
        axisLabel: { color: dimColor, fontSize: 10 } };
      if (labels.length > 14) opt.dataZoom = [{ type: "inside" }, { type: "slider", height: 14, bottom: 2,
        borderColor: axisColor, textStyle: { color: dimColor, fontSize: 9 } }];
      opt.series = [{
        type: "line", smooth: true, symbol: "circle", symbolSize: 5, data: vals,
        lineStyle: { width: 2.4, color: GREEN }, itemStyle: { color: GREEN },
        areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1,
          [{ offset: 0, color: _rgba(BRAND2, .35) }, { offset: 1, color: _rgba(BRAND2, 0) }]) }
      }];
    } else {
      opt.xAxis = { type: "category", data: labels,
        axisLine: { lineStyle: { color: axisColor } },
        axisLabel: { color: dimColor, fontSize: 10, interval: 0, rotate: labels.length > 6 ? 32 : 0 },
        axisTick: { show: false } };
      opt.yAxis = { type: "value", splitLine: { lineStyle: { color: "rgba(25,224,224,.08)" } },
        axisLabel: { color: dimColor, fontSize: 10 } };
      opt.series = [{
        type: "bar", data: vals, barMaxWidth: 26,
        itemStyle: { borderRadius: [4, 4, 0, 0],
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1,
            [{ offset: 0, color: BRAND2 }, { offset: 1, color: BRAND }]) },
        label: { show: true, position: "top", color: "#eafff5", fontSize: 11 }
      }];
    }
    inst.setOption(opt);
    return inst;
  }

  /* 3D：驱动 ECharts-GL；data 已由调用方从批量接口取回（/api/ext/screen/3d/multi）。 */
  async function renderEchart3D(box, data, sub, H) {
    if (!data || data.ok === false) {
      box.innerHTML = '<div class="err">3D 数据暂不可用</div>';
      return;
    }
    var inst = _newEchart(box, H);
    var textColor = "#cfe9e2", dimColor = "#7fa6a0", axisColor = "#0f4a52";
    try {
      var opt;
      var axisCommon = function (extra) {
        return Object.assign({
          type: "category",
          axisLabel: { color: dimColor, fontSize: 9, interval: "auto", hideOverlap: true },
          nameTextStyle: { color: dimColor, fontSize: 10 },
          axisLine: { lineStyle: { color: axisColor } }
        }, extra || {});
      };
      if (sub === "alert_heat") {
        opt = {
          backgroundColor: "transparent", tooltip: {},
          visualMap: { show: false, max: data.max, inRange: { color: ["#0a3a4d", BRAND2, "#ffb23e", "#ff5d6c"] } },
          xAxis3D: axisCommon({ data: data.systems, name: "系统" }),
          yAxis3D: axisCommon({ data: data.hours, name: "时段" }),
          zAxis3D: { type: "value", name: "告警数", axisLabel: { color: dimColor, fontSize: 9 }, nameTextStyle: { color: dimColor, fontSize: 10 } },
          grid3D: { boxWidth: 100, boxDepth: 60, boxHeight: 50,
            light: { main: { intensity: 1.2, shadow: false }, ambient: { intensity: .4 } },
            axisLine: { lineStyle: { color: axisColor } }, splitLine: { lineStyle: { color: axisColor } },
            viewControl: { autoRotate: true, autoRotateSpeed: 6, distance: 200 } },
          series: [{ type: "bar3D", data: data.data.map(function (d) { return { value: d }; }),
            shading: "lambert", bevelSize: .2, label: { show: false },
            emphasis: { label: { show: true, color: "#fff", fontSize: 12,
              formatter: function (p) { return data.systems[p.data.value[0]] + " " + data.hours[p.data.value[1]] + ": " + p.data.value[2]; } } } }]
        };
      } else if (sub === "alert_level_cube") {
        opt = {
          backgroundColor: "transparent", tooltip: {},
          visualMap: { show: false, max: data.max, inRange: { color: ["#0a3a4d", BRAND2, "#F2C94C", "#E84C3D"] } },
          xAxis3D: axisCommon({ data: data.depts, name: "部门" }),
          yAxis3D: axisCommon({ data: data.levels, name: "级别" }),
          zAxis3D: { type: "value", name: "告警数", axisLabel: { color: dimColor, fontSize: 9 }, nameTextStyle: { color: dimColor, fontSize: 10 } },
          grid3D: { boxWidth: 100, boxDepth: 50, boxHeight: 50,
            light: { main: { intensity: 1.2 }, ambient: { intensity: .4 } },
            axisLine: { lineStyle: { color: axisColor } }, splitLine: { lineStyle: { color: axisColor } },
            viewControl: { autoRotate: true, autoRotateSpeed: 6, distance: 200 } },
          series: [{ type: "bar3D", data: data.data.map(function (d) { return { value: d }; }), shading: "lambert",
            emphasis: { label: { show: true, color: "#fff", fontSize: 12,
              formatter: function (p) { return data.depts[p.data.value[0]] + " · " + data.levels[p.data.value[1]] + ": " + p.data.value[2]; } } } }]
        };
      } else if (sub === "metric_scatter") {
        opt = {
          backgroundColor: "transparent",
          tooltip: { formatter: function (p) { var v = p.data.value; return (p.data.name || "") + "<br/>均值 " + v[0] + "<br/>峰值 " + v[1] + "<br/>样本 " + v[2]; } },
          xAxis3D: { type: "value", name: "均值", axisLabel: { color: dimColor, fontSize: 9 }, nameTextStyle: { color: dimColor, fontSize: 10 } },
          yAxis3D: { type: "value", name: "峰值", axisLabel: { color: dimColor, fontSize: 9 }, nameTextStyle: { color: dimColor, fontSize: 10 } },
          zAxis3D: { type: "value", name: "样本数", axisLabel: { color: dimColor, fontSize: 9 }, nameTextStyle: { color: dimColor, fontSize: 10 } },
          grid3D: { boxWidth: 100, boxDepth: 100, boxHeight: 100,
            light: { main: { intensity: 1.2 }, ambient: { intensity: .4 } },
            axisLine: { lineStyle: { color: axisColor } }, splitLine: { lineStyle: { color: axisColor } },
            viewControl: { autoRotate: true, autoRotateSpeed: 6, distance: 220 } },
          series: [{ type: "scatter3D", data: (data.points || []),
            symbolSize: function (val) { return Math.max(6, Math.sqrt(val[2]) * 3); },
            itemStyle: { color: BRAND2, opacity: .9 },
            emphasis: { label: { show: true, color: "#fff", fontSize: 12 } } }]
        };
      } else if (sub === "flyline") {
        await ensureChinaMap();
        opt = {
          backgroundColor: "transparent",
          geo3D: {
            map: "china", roam: true, boxWidth: 100, boxDepth: 100, regionHeight: 3, shading: "realistic",
            itemStyle: { color: "#0a3a4d", borderWidth: 1, borderColor: BRAND2, opacity: .92 },
            emphasis: { itemStyle: { color: "#15936b" }, label: { show: false } },
            light: { main: { intensity: 1.2, shadow: false, alpha: 40, beta: 30 }, ambient: { intensity: .35 } },
            viewControl: { autoRotate: true, autoRotateSpeed: 4, distance: 135, alpha: 48, beta: 8, minDistance: 80, maxDistance: 220 },
            postEffect: { enable: true, bloom: { enable: true, bloomIntensity: .7 } },
            label: { show: false }
          },
          tooltip: { trigger: "item" },
          series: [
            { type: "lines3D", coordinateSystem: "geo3D",
              effect: { show: true, period: 4, trailWidth: 2, trailLength: .25, trailColor: "#ffb23e", trailOpacity: .9 },
              lineStyle: { width: 1.2, color: "#19e0e0", opacity: .45 }, data: data.lines },
            { type: "scatter3D", coordinateSystem: "geo3D", symbolSize: 6, itemStyle: { color: "#ffb23e", opacity: .95 },
              data: (data.nodes || []).map(function (n) { return { name: n.name, value: n.value }; }) }
          ]
        };
      } else {
        throw new Error("未知 3D 类型: " + sub);
      }
      inst.setOption(opt);
    } catch (e) {
      _disposeBox(box);
      box.innerHTML = '<div class="err">3D 渲染失败（需支持 WebGL 的浏览器且 echarts-gl 已加载）：' + esc(e.message) + "</div>";
    }
  }

  /* 渲染一个面板的内容。
     panel = {source,title,span,params,link}；opts = {linkage,maxRows,_subscribed} */
  async function renderPanel(box, panel, opts) {
    opts = opts || {};
    var linkage = opts.linkage || { enabled: false, defaultSys: "" };
    var cat = SOURCES[panel.source];
    if (!cat) { box.innerHTML = '<div class="err">未知组件：' + esc(panel.source) + "</div>"; return; }
    try {
      var params = Object.assign({}, cat.params || {}, panel.params || {});
      // 联动面板：系统名来自全局联动状态；$link 为模板占位符（兼容旧数据）
      if (panel.link || params.sys === "$link") {
        params.sys = currentLinkedSys() || params.sys;
        if (params.sys === "$link") params.sys = "";
      }
      if (cat.needsSys && !params.sys) {
        box.innerHTML = '<div class="hint">请在面板设置中选择系统，或点击表格中的系统行</div>';
      } else if (cat.kind === "topo") {
        var tq = "mode=" + encodeURIComponent(cat.mode || "global") +
          "&depth=" + encodeURIComponent(params.depth || "1");
        if (params.sys) tq += "&ci=" + encodeURIComponent(params.sys);
        var td = await http("/api/ext/topology?" + tq);
        box.innerHTML = topologySvg(td.topology || {}, box.clientWidth || 420,
          panel.span >= 3 ? 300 : 230);
      } else if (cat.kind === "frame") {
        // 整屏式大屏：iframe 铺满面板，隐藏标题栏，保留被嵌入大屏的全部效果
        var fcard = box.parentElement;
        if (fcard) {
          fcard.style.padding = "0";
          var fhead = fcard.querySelector("h4");
          if (fhead) fhead.style.display = "none";
        }
        box.style.position = "absolute";
        box.style.left = "0"; box.style.top = "0"; box.style.right = "0"; box.style.bottom = "0";
        box.style.padding = "0"; box.style.overflow = "hidden";
        var ifr = document.createElement("iframe");
        ifr.src = cat.url || "";
        ifr.setAttribute("frameborder", "0");
        ifr.style.width = "100%"; ifr.style.height = "100%";
        ifr.style.border = "0"; ifr.style.display = "block";
        ifr.style.background = "#03101c";
        box.appendChild(ifr);
      } else if (cat.kind === "echart2d") {
        await ensureEcharts();
        var v2 = await fetchView(cat.module, cat.sub, params);
        var ch2 = (v2.charts || [])[cat.chartIndex || 0];
        if (!ch2) { box.innerHTML = '<div class="err">该图表暂不可用</div>'; return; }
        var eh2 = panel.pos && panel.pos.h ? Math.max(160, panel.pos.h - 46) : (panel.span >= 3 ? 260 : 220);
        renderEchart2D(box, ch2, cat, eh2);
      } else if (cat.kind === "echart3d") {
        try {
          var sub3 = cat.sub || "alert_heat";
          if (!webglOK()) {
            box.innerHTML = '<div class="err">当前浏览器未启用 WebGL，无法渲染 3D 组件。<br>请使用 Chrome/Edge 并在设置中开启硬件加速。</div>';
          } else {
            await ensureEchartsGL();
            var h3 = (panel.params && panel.params.hours) ? (parseInt(panel.params.hours, 10) || 24) : 24;
            var fp3 = panel.params || {};
            // 带过滤条件（系统/部门/级别/指标）的面板单独请求对应端点；
            // 无过滤时走批量接口，把多次请求合并为 1 次，降低刷新压力。
            var hasFilter = fp3.system || fp3.dept || fp3.level || fp3.metric_key;
            var dd;
            if (hasFilter) {
              var q3 = "?hours=" + h3;
              if (fp3.system) q3 += "&system=" + encodeURIComponent(fp3.system);
              if (fp3.dept) q3 += "&dept=" + encodeURIComponent(fp3.dept);
              if (fp3.level) q3 += "&level=" + encodeURIComponent(fp3.level);
              if (fp3.metric_key) q3 += "&metric_key=" + encodeURIComponent(fp3.metric_key);
              dd = await http("/api/ext/screen/3d/" + sub3 + q3);
            } else {
              var batch = await ensure3DBatch(h3);
              dd = batch[sub3];
            }
            if (!dd || dd.ok === false) {
              box.innerHTML = '<div class="err">3D 数据暂不可用</div>';
            } else {
              var eh3 = (panel.pos && panel.pos.h)
                ? Math.max(180, panel.pos.h - 46)
                : (sub3 === "flyline" ? 360 : (panel.span >= 2 ? 300 : 240));
              await renderEchart3D(box, dd, sub3, eh3);
            }
          }
        } catch (e3) {
          box.innerHTML = '<div class="err">3D 加载失败：' + esc(e3.message) + "</div>";
        }
      } else {
        var v = await fetchView(cat.module, cat.sub, params);
        if (cat.kind === "summary") {
          var k = document.createElement("div");
          k.className = "kpi-grid";
          (v.summary || []).forEach(function (s) {
            k.insertAdjacentHTML("beforeend",
              '<div class="kpi"><div class="v">' + esc(s.value) + '</div><div class="l">' + esc(s.label) + "</div></div>");
          });
          box.appendChild(k);
        } else if (cat.kind === "table") {
          var tb = cat.tableIndex != null
            ? ((v.tables || [])[cat.tableIndex] || null)
            : ((v.tables || [])[0] || { title: "", columns: v.columns, rows: v.rows });
          if (!tb) { box.innerHTML = '<div class="err">该表格暂不可用</div>'; return; }
          box.appendChild(buildTable(tb, opts.maxRows || panel.maxRows || 20,
            { enabled: !!linkage.enabled }));
        } else if (cat.kind === "chart") {
          var ch = (v.charts || [])[cat.chartIndex || 0];
          if (!ch) { box.innerHTML = '<div class="err">该图表暂不可用</div>'; return; }
          var cv = document.createElement("canvas");
          box.appendChild(cv);
          var W = Math.min(Math.max(box.clientWidth || 340, 260), 900);
          var H = (panel.span >= 3 ? 260 : 220);
          drawChart(cv, ch, W, H);
        } else if (cat.kind === "bigkpi") {
          box.innerHTML = cockpitBigKpi(v);
        } else if (cat.kind === "gauge") {
          box.innerHTML = cockpitGauge(v);
        } else if (cat.kind === "rank") {
          box.innerHTML = cockpitRank(v, (v.charts || [])[cat.chartIndex || 0]);
        } else if (cat.kind === "spark") {
          box.innerHTML = cockpitSpark(v, (v.charts || [])[cat.chartIndex || 0],
            box.clientWidth || 420);
        } else if (cat.kind === "lights") {
          box.innerHTML = cockpitLights(v);
        }
      }
      // 每个联动面板只订阅一次；重渲染时传 _subscribed 防止 listener 累积
      if (panel.link && linkage.enabled && !opts._subscribed) {
        onLinkChange(function () {
          box.innerHTML = "";
          renderPanel(box, panel, Object.assign({}, opts, { _subscribed: true }));
        });
      }
      highlightRows();
    } catch (ex) {
      box.innerHTML = '<div class="err">加载失败：' + esc(ex.message) + "</div>";
    }
  }

  /* 整屏渲染（查看页 / 设计器预览共用），返回归一化后的 definition */
  async function renderBoard(container, definition, opts) {
    opts = opts || {};
    _disposeEcharts();
    clear3DBatch();
    var d = normalizeDefinition(definition);
    resetLinkage(d.linkage);
    container.innerHTML = "";
    if (d.linkage.enabled) {
      var bar = document.createElement("div");
      bar.className = "linkbar"; bar.id = "linkbar";
      container.appendChild(bar);
      updateLinkBar();
    }
    if (!d.panels.length) {
      container.insertAdjacentHTML("beforeend",
        '<div class="empty">该看板暂无面板<br><small>请在大屏设计器中添加组件</small></div>');
      return d;
    }
    var free = d.layout === "free";
    var grid = document.createElement("div");
    grid.className = free ? "grid free-grid" : "grid";
    container.appendChild(grid);
    if (free) {
      var maxBottom = d.canvas.h;
      for (var k = 0; k < d.panels.length; k++) {
        var fp = d.panels[k].pos || defaultPos(k, d.panels[k], d.canvas);
        maxBottom = Math.max(maxBottom, fp.y + fp.h);
      }
      grid.style.minHeight = (maxBottom + 20) + "px";
    }
    for (var i = 0; i < d.panels.length; i++) {
      var p = d.panels[i];
      var card = document.createElement("div"); card.className = "panel";
      if (free) {
        var pos = p.pos || defaultPos(i, p, d.canvas);
        card.style.position = "absolute";
        card.style.left = pos.x + "px"; card.style.top = pos.y + "px";
        card.style.width = pos.w + "px"; card.style.height = pos.h + "px";
        card.style.overflow = "auto";
        if (!p.pos) p.pos = pos;   // 让预览与设计态保持同一坐标
      } else {
        card.style.gridColumn = "span " + spanColumns(p.span);
      }
      var badge3d = (SOURCES[p.source] && SOURCES[p.source].kind === "echart3d")
        ? ' <span style="font-size:10px;color:#0e1b16;background:' + BRAND2 + ';border-radius:6px;padding:1px 6px;vertical-align:middle;font-weight:700">🧊3D</span>' : '';
      // T2.4：配置了下钻的面板标题栏出现 ↗ 按钮，点击回门户导航（默认关，需设计器显式开启）
      var drillBtn = p.drill
        ? ' <button type="button" class="panel-drill" title="下钻到 ' +
          esc(p.drill.module + "/" + p.drill.sub) + '" aria-label="下钻查看明细">↗</button>'
        : '';
      card.innerHTML = "<h4>" + esc(p.title) + badge3d + drillBtn + "</h4><div class=\"pc\"></div>";
      grid.appendChild(card);
      if (p.drill) {
        var dbtn = card.querySelector(".panel-drill");
        if (dbtn) dbtn.onclick = (function (dr) { return function () { navigateDrill(dr); }; })(p.drill);
      }
      await renderPanel(card.querySelector(".pc"), p,
        { linkage: d.linkage, maxRows: opts.maxRows || 20 });
    }
    highlightRows();
    return d;
  }

  /* CMDB 拓扑 SVG：按 layer 分列布局，边按关系类型着色，异常节点描红。
     供 kind:"topo" 面板使用；大屏查看页与设计器预览共用同一实现。 */
  function topologySvg(topo, W, H) {
    W = Math.max(300, W || 460); H = Math.max(180, H || 230);
    var nodes = (topo.nodes || []).slice(0, 42);
    var edges = (topo.edges || []).slice(0, 140);
    if (!nodes.length) return '<div class="hint">暂无拓扑数据</div>';
    var layers = {}, byId = {};
    nodes.forEach(function (n) { byId[n.id] = n; (layers[n.layer || 0] = layers[n.layer || 0] || []).push(n); });
    var keys = Object.keys(layers).sort(function (a, b) { return a - b; });
    var pos = {};
    keys.forEach(function (k, li) {
      var arr = layers[k], x = 42 + (W - 84) * (keys.length === 1 ? 0.5 : li / (keys.length - 1));
      arr.forEach(function (n, i) {
        pos[n.id] = { x: x, y: 26 + (H - 52) * (i + 0.5) / arr.length, n: n };
      });
    });
    var s = '<svg viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H +
      '" style="display:block;background:#0d1a15;border-radius:8px">';
    s += '<defs><marker id="topoArrow" markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto">' +
      '<path d="M0,0 L0,6 L6,3 z" fill="#3c6b59"/></marker></defs>';
    edges.forEach(function (e) {
      var a = pos[e.src], b = pos[e.dst];
      if (!a || !b) return;
      s += '<line x1="' + a.x.toFixed(1) + '" y1="' + a.y.toFixed(1) + '" x2="' + b.x.toFixed(1) +
        '" y2="' + b.y.toFixed(1) + '" stroke="' + (e.color || "#3c6b59") +
        '" stroke-width="' + (e.count > 1 ? 1.8 : 1) + '" stroke-opacity="0.62" marker-end="url(#topoArrow)"/>';
    });
    nodes.forEach(function (n) {
      var p = pos[n.id], bad = (n.status === "告警" || n.status === "离线" || n.status === "预警");
      var col = bad ? "#E84C3D" : (n.color || GREEN);
      var r = Math.min(11, 6 + (n.count || 1) / 12);
      s += '<circle cx="' + p.x.toFixed(1) + '" cy="' + p.y.toFixed(1) + '" r="' + r.toFixed(1) +
        '" fill="#10251d" stroke="' + col + '" stroke-width="2"/>';
      var label = String(n.name || "").slice(0, 10);
      s += '<text x="' + (p.x + 13).toFixed(1) + '" y="' + (p.y + 4).toFixed(1) +
        '" fill="#dfeee8" font-size="10">' + esc(label) + '</text>';
    });
    var st = topo.stats || {};
    s += '<text x="10" y="16" fill="#8fb3a6" font-size="10">' +
      esc((topo.title || "CMDB 拓扑") + " · " + (st.nodes || nodes.length) + " 节点 / " +
        (st.edges || edges.length) + " 关系") + '</text>';
    s += '</svg>';
    return s;
  }

  /* ---------------- 驾驶舱炫酷组件（纯 SVG / CSS，零依赖） ---------------- */
  function _numOf(s) {
    var n = parseFloat(String(s == null ? "" : s).replace(/[^0-9.\-]/g, ""));
    return isNaN(n) ? 0 : n;
  }

  function cockpitBigKpi(v) {
    var items = ((v && v.summary) || []).slice(0, 10);
    if (!items.length) return '<div class="hint">暂无 KPI 数据</div>';
    return '<div class="cp-bigkpi">' + items.map(function (s) {
      return '<div class="cp-bk"><div class="l">' + esc(s.label || "") + '</div>' +
        '<div class="v">' + esc(s.value == null ? "-" : s.value) + '</div>' +
        '<div class="s">' + esc(s.trend || s.sub || "实时") + "</div></div>";
    }).join("") + "</div>";
  }

  function cockpitGauge(v) {
    var items = ((v && v.summary) || []).slice(0, 4);
    if (!items.length) return '<div class="hint">暂无指标数据</div>';
    var cards = items.map(function (s, i) {
      var raw = _numOf(s.value);
      var pct = Math.max(0, Math.min(100, raw > 0 && raw <= 1 ? raw * 100 : raw));
      var col = pct >= 85 ? BRAND2 : pct >= 70 ? "#F2C94C" : "#E84C3D";
      var R = 32, C = 2 * Math.PI * R, off = C * (1 - pct / 100);
      return '<div style="width:104px;text-align:center">' +
        '<svg viewBox="0 0 84 84" width="84" height="84">' +
        '<defs><linearGradient id="cpg' + i + '" x1="0" y1="0" x2="1" y2="1">' +
        '<stop offset="0" stop-color="' + col + '"/><stop offset="1" stop-color="' + BRAND2 + '"/>' +
        '</linearGradient></defs>' +
        '<circle cx="42" cy="42" r="' + R + '" fill="none" stroke="#0d1a15" stroke-width="9"/>' +
        '<circle cx="42" cy="42" r="' + R + '" fill="none" stroke="url(#cpg' + i + ')" ' +
        'stroke-width="9" stroke-linecap="round" stroke-dasharray="' + C.toFixed(1) +
        '" stroke-dashoffset="' + off.toFixed(1) + '" transform="rotate(-90 42 42)"/>' +
        '<text x="42" y="47" text-anchor="middle" fill="#e8f3ee" font-size="15" ' +
        'font-weight="700">' + Math.round(pct) + "</text></svg>" +
        '<div style="font-size:11px;color:' + col + ';font-weight:700;margin-top:-2px">' +
        esc(s.value == null ? "-" : s.value) + "</div>" +
        '<div style="font-size:10px;color:#8fb3a6;margin-top:3px;white-space:nowrap;' +
        'overflow:hidden;text-overflow:ellipsis">' + esc(String(s.label || "").slice(0, 9)) +
        "</div></div>";
    }).join("");
    return '<div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:center;' +
      'align-items:center;min-height:150px">' + cards + "</div>";
  }

  function cockpitRank(v, ch) {
    ch = ch || ((v && v.charts) || [])[0] || {};
    var labels = ch.labels || [], vals = ch.values || [];
    if (!labels.length) return '<div class="hint">暂无排行数据</div>';
    var max = Math.max.apply(null, vals.concat([1]));
    return '<div class="cp-rank">' + labels.slice(0, 8).map(function (l, i) {
      var val = vals[i] || 0, pct = Math.round(val / max * 100);
      var color = i < 3 ? "#E84C3D" : (i < 6 ? "#F2C94C" : BRAND2);
      return '<div class="cp-rk"><span class="n">' + (i + 1) + '</span>' +
        '<span class="t" title="' + esc(l) + '">' + esc(l) + '</span>' +
        '<span class="b"><i style="width:' + pct + '%;background:linear-gradient(90deg,' +
        color + ',' + BRAND2 + ')"></i></span><span class="v">' + esc(val) + "</span></div>";
    }).join("") + "</div>";
  }

  function cockpitSpark(v, ch, W) {
    ch = ch || ((v && v.charts) || [])[0] || {};
    var vals = ch.values || [], labels = ch.labels || [];
    if (!vals.length) return '<div class="hint">暂无趋势数据</div>';
    W = Math.max(240, Math.min(W || 420, 900));
    var H = 130, max = Math.max.apply(null, vals.concat([1])),
      min = Math.min.apply(null, vals.concat([0]));
    var X = function (i) { return 6 + (W - 12) * (vals.length <= 1 ? 0.5 : i / (vals.length - 1)); };
    var Y = function (x) { return H - 18 - ((x - min) / (max - min || 1)) * (H - 32); };
    var pts = vals.map(function (x, i) { return X(i).toFixed(1) + "," + Y(x).toFixed(1); }).join(" ");
    var area = "6," + (H - 18) + " " + pts + " " + X(vals.length - 1).toFixed(1) + "," + (H - 18);
    var s = '<svg viewBox="0 0 ' + W + " " + H + '" width="100%" height="' + H +
      '" preserveAspectRatio="none">';
    s += '<defs><linearGradient id="cpspark" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0" stop-color="' + BRAND2 + '" stop-opacity=".45"/>' +
      '<stop offset="1" stop-color="' + BRAND2 + '" stop-opacity="0"/></linearGradient></defs>';
    for (var g = 0; g <= 3; g++) {
      var y = 10 + (H - 30) * g / 3;
      s += '<line x1="0" y1="' + y + '" x2="' + W + '" y2="' + y +
        '" stroke="#23463c" stroke-dasharray="3 4"/>';
    }
    s += '<polygon points="' + area + '" fill="url(#cpspark)"/>';
    s += '<polyline points="' + pts + '" fill="none" stroke="' + BRAND2 + '" stroke-width="2.2" ' +
      'stroke-linejoin="round"/>';
    vals.forEach(function (x, i) {
      s += '<circle cx="' + X(i).toFixed(1) + '" cy="' + Y(x).toFixed(1) +
        '" r="2.4" fill="#0d1a15" stroke="' + BRAND2 + '" stroke-width="1.5"/>';
    });
    s += '<text x="6" y="' + (H - 4) + '" fill="#8fb3a6" font-size="9">' +
      esc(labels[0] || "") + '</text><text x="' + (W - 6) + '" y="' + (H - 4) +
      '" text-anchor="end" fill="#8fb3a6" font-size="9">' +
      esc(labels[labels.length - 1] || "") + "</text></svg>";
    return '<div style="position:relative"><div style="position:absolute;right:8px;top:4px;' +
      'font-size:20px;font-weight:800;color:' + BRAND2 + ';text-shadow:0 0 14px ' + _rgba(BRAND2, .5) + '">' +
      esc(vals[vals.length - 1]) + "</div>" + s + "</div>";
  }

  function cockpitLights(v) {
    var rows = (v && v.rows) || (((v && v.tables) || [])[0] || {}).rows || [];
    var sm = ((v && v.summary) || []).slice(0, 12);
    if (!rows.length && sm.length) {
      return '<div class="cp-lights">' + sm.map(function (s) {
        return '<div class="cp-lt"><span class="dot"></span><span class="nm" title="' +
          esc(s.label || "") + '">' + esc(s.label || "") + "</span></div>";
      }).join("") + "</div>";
    }
    if (!rows.length) return '<div class="hint">暂无系统状态数据</div>';
    return '<div class="cp-lights">' + rows.slice(0, 24).map(function (r) {
      var name = r.name || r.system || r.sys_name || r.title || "-";
      var st = String(r.status || r.grade || "正常");
      var bad = /告警|异常|失败|离线|风险|停用/.test(st);
      var warn = /预警|关注|降级|处理中/.test(st);
      var col = bad ? "#E84C3D" : warn ? "#F2C94C" : BRAND2;
      return '<div class="cp-lt"><span class="dot" style="background:' + col +
        ';color:' + col + '"></span><span class="nm" title="' + esc(name) + " · " +
        esc(st) + '">' + esc(name) + "</span></div>";
    }).join("") + "</div>";
  }

  function drawChart(canvas, ch, W, H) {
    var dpr = window.devicePixelRatio || 1;
    canvas.width = W * dpr; canvas.height = H * dpr;
    canvas.style.width = W + "px"; canvas.style.height = H + "px";
    var ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr); ctx.clearRect(0, 0, W, H);
    if (ch.type === "bar") drawBar(ctx, W, H, ch);
    else if (ch.type === "pie") drawPie(ctx, W, H, ch);
    else if (ch.type === "line") drawLine(ctx, W, H, ch);
  }
  function drawBar(ctx, W, H, ch) {
    var vals = ch.values || [], labels = ch.labels || [], max = Math.max(1, ...vals);
    var padL = 10, padB = 54, padT = 12, padR = 10, cw = W - padL - padR, chh = H - padB - padT, n = vals.length || 1;
    var bw = Math.min(52, cw / n - 6); ctx.textAlign = "center";
    vals.forEach(function (v, i) {
      var x = padL + i * (cw / n) + (cw / n - bw) / 2, h = chh * (v / max), y = padT + chh - h;
      ctx.fillStyle = (ch.colors && ch.colors[i]) ? ch.colors[i] : GREEN;
      ctx.fillRect(x, y, bw, h);
      ctx.fillStyle = "#dfeee8"; ctx.font = "11px sans-serif";
      ctx.fillText(v, x + bw / 2, y - 5);
      var lab = String(labels[i] || ""); lab = lab.length > 7 ? lab.slice(0, 7) : lab;
      ctx.fillText(lab, x + bw / 2, H - 36);
    });
  }
  function drawPie(ctx, W, H, ch) {
    var vals = ch.values || [], labels = ch.labels || [];
    var total = vals.reduce(function (a, b) { return a + b; }, 0) || 1;
    var cx = W / 2, cy = H / 2, r = Math.min(W, H) / 2 - 26, ang = -Math.PI / 2;
    vals.forEach(function (v, i) {
      var a2 = ang + v / total * Math.PI * 2;
      ctx.beginPath(); ctx.moveTo(cx, cy); ctx.arc(cx, cy, r, ang, a2); ctx.closePath();
      ctx.fillStyle = (ch.colors && ch.colors[i]) ? ch.colors[i] : PALETTE[i % PALETTE.length];
      ctx.fill(); ang = a2;
    });
    ctx.font = "11px sans-serif"; ctx.textAlign = "left";
    var ly = 14;
    labels.forEach(function (l, i) {
      ctx.fillStyle = (ch.colors && ch.colors[i]) ? ch.colors[i] : PALETTE[i % PALETTE.length];
      ctx.fillRect(W - 104, ly - 9, 11, 11);
      ctx.fillStyle = "#dfeee8";
      ctx.fillText(l + " " + (vals[i] || 0), W - 90, ly);
      ly += 16;
    });
  }
  function drawLine(ctx, W, H, ch) {
    var vals = ch.values || [], labels = ch.labels || [];
    var max = Math.max(1, ...vals), min = Math.min(0, ...vals);
    var padL = 10, padB = 34, padT = 12, padR = 10, cw = W - padL - padR, chh = H - padB - padT;
    ctx.strokeStyle = GREEN; ctx.lineWidth = 2; ctx.beginPath();
    vals.forEach(function (v, i) {
      var x = padL + (vals.length <= 1 ? cw / 2 : i * cw / (vals.length - 1));
      var y = padT + chh - ((v - min) / (max - min || 1)) * chh;
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      ctx.fillStyle = GREEN; ctx.arc(x, y, 2.5, 0, Math.PI * 2); ctx.fill();
    });
    ctx.stroke(); ctx.fillStyle = "#dfeee8"; ctx.font = "11px sans-serif"; ctx.textAlign = "center";
    labels.forEach(function (l, i) {
      var x = padL + (vals.length <= 1 ? cw / 2 : i * cw / (vals.length - 1));
      if (i % 2 === 0 || vals.length <= 10) ctx.fillText(l, x, H - 14);
    });
  }

  /* span -> 12 列网格占用列数：1=1/3宽, 2=2/3宽, 3=全宽 */
  function spanColumns(span) {
    var s = parseInt(span, 10) || 1;
    return Math.min(3, Math.max(1, s)) * 4;
  }

  /* 自由排版：老看板切换到自由模式且面板尚无坐标时的兜底位置（按画布宽度分列）。 */
  function defaultPos(i, p, canvas) {
    var cw = 330, ch = 246, gap = 14;
    var perRow = Math.max(1, Math.floor(((canvas && canvas.w) || 1600) / (cw + gap)));
    var col = i % perRow, row = Math.floor(i / perRow);
    var span = Math.min(perRow - col, Math.max(1, p.span || 1));
    return {
      x: gap + col * (cw + gap), y: gap + row * (ch + gap),
      w: cw * span + gap * (span - 1), h: ch
    };
  }

  global.ScreenCommon = {
    SOURCES: SOURCES,
    PALETTE: PALETTE,
    esc: esc,
    http: http,
    fetchView: fetchView,
    clearCache: clearCache,
    loadSystems: loadSystems,
    normPanel: normPanel,
    normalizeDefinition: normalizeDefinition,
    buildDefinition: buildDefinition,
    resetLinkage: resetLinkage,
    setLinkedSys: setLinkedSys,
    currentLinkedSys: currentLinkedSys,
    updateLinkBar: updateLinkBar,
    renderPanel: renderPanel,
    renderBoard: renderBoard,
    disposeEcharts: _disposeEcharts,
    ensureEcharts: ensureEcharts,
    ensureEchartsGL: ensureEchartsGL,
    webglOK: webglOK,
    clear3DBatch: clear3DBatch,
    ensure3DBatch: ensure3DBatch,
    topologySvg: topologySvg,
    spanColumns: spanColumns,
    defaultPos: defaultPos
  };
})(window);
