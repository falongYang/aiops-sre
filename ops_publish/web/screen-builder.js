/* ==========================================================================
 * screen-builder.js —— R5 大屏设计器核心（原生 ES5，无第三方依赖）
 * --------------------------------------------------------------------------
 * 画布：1920×1080 舞台 + fit/50/100 + Ctrl 滚轮 25%-200% + 标尺 + 8px 网格
 * 编辑：拖动/8 向 resize/多选/框选/对齐/图层/撤销重做/快捷键
 * 数据：GET /api/screen/sources + TYPE_META.propsSchema
 * 存储：POST /api/dashboards（v2 definition）→ /publish → /screen-view
 * 契约：优先调用 ScreenCommon.renderPage/applyStageScale/scheduleRefresh/
 *       SOURCES/TYPE_META/normalizeDefinition；B 未就绪时由本文件垫片兜底，
 *       绝不修改 screen-common.js。
 * ========================================================================== */
(function (global) {
  "use strict";

  var doc = global.document;
  var SC = global.ScreenCommon || {};
  var SOURCES = SC.SOURCES || {};
  var MIN_W = 40;
  var MIN_H = 32;
  var SNAP = 8;
  var GRID_STEP = 8;
  var HISTORY_MAX = 50;
  var HISTORY_BYTES = 8 * 1024 * 1024;
  var MAX_PAGES = 20;
  var HANDLES = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
  var KIND_TO_TYPE = {
    summary: "metric-card", bigkpi: "metric-card", chart: "chart",
    table: "table", topo: "topo", frame: "iframe", gauge: "progress",
    rank: "rank", spark: "sparkline", lights: "lights",
    echart2d: "echart2d", echart3d: "echart3d"
  };

  /* ------------------------------------------------------------------ */
  /* 基础工具                                                           */
  /* ------------------------------------------------------------------ */
  function $(id) { return doc.getElementById(id); }
  function qsa(sel, root) { return (root || doc).querySelectorAll(sel); }
  function each(list, fn) { for (var i = 0; i < list.length; i++) fn(list[i], i); }
  function create(tag, cls) {
    var el = doc.createElement(tag);
    if (cls) el.className = cls;
    return el;
  }
  function isArray(v) { return Object.prototype.toString.call(v) === "[object Array]"; }
  function isObj(v) { return !!v && typeof v === "object" && !isArray(v); }
  function extend(target, src) {
    if (!src) return target;
    for (var k in src) if (Object.prototype.hasOwnProperty.call(src, k)) target[k] = src[k];
    return target;
  }
  function deepCopy(v) { return v == null ? v : JSON.parse(JSON.stringify(v)); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(v, d) {
    var n = parseFloat(v);
    return isFinite(n) ? n : d;
  }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function trim(v) { return String(v == null ? "" : v).replace(/^\s+|\s+$/g, ""); }
  function pad2(n) { return n < 10 ? "0" + n : "" + n; }
  function nowLabel() {
    var d = new Date();
    return d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()) + "_" +
      pad2(d.getHours()) + pad2(d.getMinutes());
  }
  function uid(prefix) {
    seq += 1;
    return (prefix || "c") + Date.now().toString(36) + seq.toString(36);
  }
  var seq = 0;
  function closest(el, sel) {
    while (el && el !== doc) {
      if (el.nodeType === 1) {
        if (el.closest) return el.closest(sel);
        var m = el.matches || el.msMatchesSelector || el.webkitMatchesSelector;
        if (m && m.call(el, sel)) return el;
      }
      el = el.parentNode;
    }
    return null;
  }
  function isTyping(t) {
    if (!t || t.nodeType !== 1) return false;
    var tag = (t.tagName || "").toLowerCase();
    return tag === "input" || tag === "textarea" || tag === "select" || t.isContentEditable;
  }
  function round8(v) { return Math.round(v / 8) * 8; }
  function isHex(v) { return /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(String(v || "")); }
  function safeHex(v, fb) { return isHex(v) ? v : (fb || "#000000"); }
  function queryParam(name) {
    var q = String(global.location.search || "").replace(/^\?/, "");
    var parts = q ? q.split("&") : [];
    for (var i = 0; i < parts.length; i++) {
      var kv = parts[i].split("=");
      if (decodeURIComponent(kv[0] || "") === name) {
        return decodeURIComponent((kv[1] || "").replace(/\+/g, " "));
      }
    }
    return "";
  }
  function brand(name) {
    try {
      if (global.DS && global.DS.get) return global.DS.get(name || "brand");
      if (global.DS && global.DS.FB) return global.DS.FB[name || "brand"];
    } catch (e) { /* ignore */ }
    return "";
  }

  /* ------------------------------------------------------------------ */
  /* 类型元数据（B 的 TYPE_META 缺失时的垫片；存在时合并）              */
  /* ------------------------------------------------------------------ */
  function fld(key, label, type, def, extra) {
    var o = { key: key, label: label || key, type: type || "text", "default": def };
    return extra ? extend(o, extra) : o;
  }
  var F_NUM = "number", F_SW = "switch", F_SEL = "select", F_TXT = "text", F_AREA = "textarea";
  var TYPE_FALLBACK = {
    "metric-card": { group: "基础", title: "指标卡", size: { w: 300, h: 140 }, icon: "chart", source: "workbench_kpi",
      fields: [fld("columns", "列数", F_NUM, 2), fld("unit", "单位", F_TXT, ""), fld("prefix", "前缀", F_TXT, ""),
        fld("suffix", "后缀", F_TXT, ""), fld("showTrend", "显示趋势", F_SW, true)] },
    "text": { group: "基础", title: "文本", size: { w: 300, h: 80 }, icon: "book", source: "",
      fields: [fld("text", "文本", F_AREA, "文本内容"), fld("align", "对齐", F_SEL, "left",
        { options: [["left", "左"], ["center", "中"], ["right", "右"]] }),
        fld("lineHeight", "行高", F_NUM, 1.6), fld("scroll", "滚动", F_SW, false)] },
    "clock": { group: "基础", title: "时钟", size: { w: 300, h: 120 }, icon: "clock", source: "",
      fields: [fld("format", "格式", F_TXT, "HH:mm:ss"), fld("showDate", "显示日期", F_SW, true),
        fld("showWeek", "显示星期", F_SW, true)] },
    "date": { group: "基础", title: "日期", size: { w: 300, h: 120 }, icon: "clock", source: "",
      fields: [fld("format", "格式", F_TXT, "YYYY-MM-DD"), fld("showWeek", "显示星期", F_SW, true)] },
    "divider": { group: "基础", title: "分隔标题", size: { w: 600, h: 40 }, icon: "minus", source: "",
      fields: [fld("variant", "样式", F_SEL, "title",
        { options: [["line", "纯线条"], ["title", "标题条"]] }),
        fld("text", "文本", F_TXT, "分组标题"), fld("color", "颜色", F_TXT, ""), fld("thickness", "线宽", F_NUM, 1)] },
    "image": { group: "基础", title: "图片", size: { w: 400, h: 260 }, icon: "monitor", source: "",
      fields: [fld("src", "图片地址", F_TXT, ""), fld("fit", "填充", F_SEL, "cover",
        { options: [["cover", "裁剪填充"], ["contain", "完整显示"], ["fill", "拉伸"]] }),
        fld("alt", "替代文本", F_TXT, "图片")] },
    "line": { group: "图表", title: "折线图", size: { w: 600, h: 320 }, icon: "trending-up", source: "alert_analysis_trend",
      fields: [fld("smooth", "平滑", F_SW, true), fld("showPoints", "显示点", F_SW, false),
        fld("unit", "单位", F_TXT, "次"), fld("yMin", "Y 最小", F_NUM, null), fld("yMax", "Y 最大", F_NUM, null)] },
    "area": { group: "图表", title: "面积图", size: { w: 600, h: 320 }, icon: "trending-up", source: "metric_trend_collect",
      fields: [fld("smooth", "平滑", F_SW, true), fld("gradient", "渐变", F_SW, true),
        fld("unit", "单位", F_TXT, "次")] },
    "bar": { group: "图表", title: "柱状图", size: { w: 600, h: 320 }, icon: "chart", source: "alert_analysis_top10",
      fields: [fld("horizontal", "横向", F_SW, false), fld("showValues", "显示数值", F_SW, true),
        fld("maxBarWidth", "最大柱宽", F_NUM, 28), fld("gap", "间距", F_NUM, 8)] },
    "hbar": { group: "图表", title: "条形图", size: { w: 600, h: 320 }, icon: "list", source: "alert_analysis_top10",
      fields: [fld("showValues", "显示数值", F_SW, true), fld("maxItems", "最多条数", F_NUM, 10),
        fld("barHeight", "条高", F_NUM, 18)] },
    "pie": { group: "图表", title: "饼图", size: { w: 400, h: 320 }, icon: "chart", source: "alert_analysis_level",
      fields: [fld("showLegend", "图例", F_SW, true), fld("showLabels", "标签", F_SW, true), fld("rose", "玫瑰图", F_SW, false)] },
    "donut": { group: "图表", title: "环形图", size: { w: 400, h: 320 }, icon: "chart", source: "alert_analysis_status",
      fields: [fld("innerRadius", "内径", F_NUM, 62), fld("centerText", "中心文本", F_TXT, ""),
        fld("showLegend", "图例", F_SW, true)] },
    "chart": { group: "图表", title: "通用图表", size: { w: 600, h: 320 }, icon: "chart", source: "alert_analysis_top10",
      fields: [fld("maxRows", "最多行", F_NUM, 20)] },
    "sparkline": { group: "图表", title: "迷你趋势", size: { w: 600, h: 200 }, icon: "trending-up", source: "cockpit_spark",
      fields: [fld("showLast", "显示末值", F_SW, true), fld("area", "面积", F_SW, true), fld("showAxis", "坐标轴", F_SW, false)] },
    "table": { group: "表格", title: "表格", size: { w: 600, h: 360 }, icon: "list", source: "alert_list_table",
      fields: [fld("columns", "列数", F_NUM, 0), fld("maxRows", "最多行", F_NUM, 20),
        fld("stripe", "斑马纹", F_SW, true), fld("showHeader", "表头", F_SW, true)] },
    "scroll-list": { group: "表格", title: "轮播列表", size: { w: 600, h: 360 }, icon: "scroll", source: "alert_list_table",
      fields: [fld("rowHeight", "行高", F_NUM, 32), fld("speed", "速度", F_NUM, 30),
        fld("pauseOnHover", "悬停暂停", F_SW, true), fld("columns", "列数", F_NUM, 0)] },
    "rank": { group: "表格", title: "排行榜", size: { w: 400, h: 360 }, icon: "list", source: "cockpit_rank",
      fields: [fld("maxItems", "最多条数", F_NUM, 10), fld("showBar", "显示光带", F_SW, true),
        fld("medal", "前三奖牌", F_SW, true), fld("valueSuffix", "数值后缀", F_TXT, "")] },
    "progress": { group: "指标", title: "环形进度", size: { w: 300, h: 300 }, icon: "trending-up", source: "cockpit_gauge",
      fields: [fld("value", "当前值", F_NUM, 76), fld("max", "最大值", F_NUM, 100),
        fld("label", "标签", F_TXT, "健康度"), fld("ringWidth", "环宽", F_NUM, 10), fld("showValue", "显示数值", F_SW, true)] },
    "liquid": { group: "指标", title: "水球/弧形", size: { w: 300, h: 300 }, icon: "trending-up", source: "",
      fields: [fld("variant", "形态", F_SEL, "wave", { options: [["wave", "水球"], ["arc", "弧形"]] }),
        fld("value", "当前值", F_NUM, 60), fld("min", "最小", F_NUM, 0), fld("max", "最大", F_NUM, 100),
        fld("thresholds", "阈值", F_TXT, "")] },
    "heatmap": { group: "指标", title: "热力图", size: { w: 600, h: 360 }, icon: "chart", source: "",
      fields: [fld("rows", "行", F_NUM, 7), fld("cols", "列", F_NUM, 24), fld("palette", "色板", F_TXT, ""),
        fld("showAxis", "坐标轴", F_SW, true), fld("cellGap", "格间距", F_NUM, 2)] },
    "lights": { group: "指标", title: "状态灯矩阵", size: { w: 600, h: 260 }, icon: "check-circle", source: "cockpit_lights",
      fields: [fld("columns", "列数", F_NUM, 4), fld("maxItems", "最多项", F_NUM, 12),
        fld("labelKey", "标签字段", F_TXT, "system"), fld("statusKey", "状态字段", F_TXT, "status")] },
    "topo": { group: "拓扑/嵌入", title: "拓扑图", size: { w: 600, h: 360 }, icon: "satellite", source: "cmdb_topo_global",
      fields: [fld("mode", "模式", F_SEL, "global",
        { options: [["global", "全局"], ["focus", "单系统"], ["impact", "影响面"]] }),
        fld("depth", "深度", F_NUM, 1), fld("maxNodes", "最大节点", F_NUM, 40)] },
    "iframe": { group: "拓扑/嵌入", title: "内嵌页面", size: { w: 800, h: 450 }, icon: "monitor", source: "bizops_ops",
      fields: [fld("url", "地址", F_TXT, ""), fld("sandbox", "sandbox", F_TXT, "")] },
    "echart2d": { group: "兼容", title: "ECharts 2D", size: { w: 600, h: 320 }, icon: "chart", source: "echart_alert_top10", fields: [] },
    "echart3d": { group: "兼容", title: "ECharts 3D", size: { w: 600, h: 360 }, icon: "satellite", source: "s3d_flyline", fields: [] }
  };
  var PALETTE_TYPES = [
    "metric-card", "text", "clock", "date", "divider", "image",
    "line", "area", "bar", "hbar", "pie", "donut", "chart", "sparkline",
    "table", "scroll-list", "rank",
    "progress", "liquid", "heatmap", "lights",
    "topo", "iframe",
    "echart2d", "echart3d"
  ];

  function normalizePropFields(schema) {
    if (!schema) return null;
    var out = [];
    var push = function (key, spec) {
      if (!key) return;
      if (typeof spec === "string") spec = { type: spec };
      spec = spec || {};
      var type = spec.type || "text";
      if (type === "integer" || type === "float") type = "number";
      if (type === "boolean") type = "switch";
      var opts = spec.options || spec["enum"] || null;
      if (opts) type = "select";
      var options = [];
      if (opts) {
        for (var i = 0; i < opts.length; i++) {
          var o = opts[i];
          if (isArray(o)) options.push([o[0], o[1] == null ? o[0] : o[1]]);
          else if (isObj(o)) options.push([o.value, o.label || o.value]);
          else options.push([o, o]);
        }
      }
      out.push({
        key: key, label: spec.label || spec.title || key, type: type,
        "default": spec["default"], options: options,
        min: spec.minimum != null ? spec.minimum : spec.min,
        max: spec.maximum != null ? spec.maximum : spec.max,
        step: spec.step, placeholder: spec.placeholder || spec.help || ""
      });
    };
    if (isArray(schema)) {
      for (var i = 0; i < schema.length; i++) {
        var s = schema[i] || {};
        push(s.key || s.name || s.prop, s);
      }
    } else if (isObj(schema)) {
      for (var k in schema) if (Object.prototype.hasOwnProperty.call(schema, k)) push(k, schema[k]);
    }
    return out.length ? out : null;
  }

  function typeMeta(type) {
    var local = TYPE_FALLBACK[type] || {
      group: "其他", title: type, size: { w: 300, h: 160 }, icon: "chart", source: "", fields: []
    };
    var ext = (SC.TYPE_META && SC.TYPE_META[type]) || {};
    var group = ext.group || local.group;
    var title = ext.title || local.title;
    var ds = ext.defaultSize || ext.size || local.size || {};
    var extFields = normalizePropFields(ext.propsSchema);
    var fields = [];
    var seen = {};
    var base = local.fields || [];
    var add = function (list) {
      for (var i = 0; i < list.length; i++) {
        var f = list[i];
        if (!f || !f.key) continue;
        if (seen[f.key]) {
          for (var j = 0; j < fields.length; j++) if (fields[j].key === f.key) fields[j] = f;
        } else { seen[f.key] = 1; fields.push(f); }
      }
    };
    add(base);
    if (extFields) add(extFields);
    return {
      type: type, group: group, title: title,
      defaultSize: { w: Math.max(MIN_W, num(ds.w, local.size.w)), h: Math.max(MIN_H, num(ds.h, local.size.h)) },
      icon: ext.icon || local.icon || "chart",
      source: ext.defaultSource || ext.source || local.source || "",
      fields: fields, propsSchema: ext.propsSchema || base
    };
  }

  /* ------------------------------------------------------------------ */
  /* 状态                                                               */
  /* ------------------------------------------------------------------ */
  var state = {
    def: null,
    pageIndex: 0,
    selected: {},
    edit: false,
    saving: false,
    publishing: false,
    savePromise: null,
    current: null,
    savedSnapshot: "",
    history: [],
    redo: [],
    historyBytes: 0,
    zoomMode: "fit",
    scale: 1,
    snap: true,
    grid: true,
    catalog: [],
    catalogByKey: {},
    systems: [],
    boards: [],
    templates: [],
    copied: null,
    drag: null,
    spaceDown: false,
    renderSeq: 0,
    renderCycle: null,
    scheduler: null,
    nodeMap: {},
    previewPage: 0,
    lastFocus: null
  };

  function editTarget() { return state.edit && state.def && !state.saving; }
  function pageOf() {
    if (!state.def || !state.def.pages || !state.def.pages.length) return null;
    if (state.pageIndex < 0) state.pageIndex = 0;
    if (state.pageIndex >= state.def.pages.length) state.pageIndex = state.def.pages.length - 1;
    return state.def.pages[state.pageIndex];
  }
  function componentsOfPage() { var p = pageOf(); return p ? p.components || [] : []; }
  function selectedComps() {
    var out = [];
    var comps = componentsOfPage();
    for (var i = 0; i < comps.length; i++) if (state.selected[comps[i].id]) out.push(comps[i]);
    return out;
  }
  function buildIndex(list) {
    var m = {};
    for (var i = 0; i < list.length; i++) m[list[i].id] = list[i];
    return m;
  }
  function nextZ() {
    var z = 0, comps = componentsOfPage();
    for (var i = 0; i < comps.length; i++) z = Math.max(z, num(comps[i].z, 0));
    return z + 1;
  }
  function defaultTheme() {
    return {
      bg: "#0e1b16", panel: "#16302a", text: "#e8f3ee",
      muted: "#8fb3a6", accent: brand("brand") || "#888888", border: "#23463c"
    };
  }

  /* ------------------------------------------------------------------ */
  /* API                                                                */
  /* ------------------------------------------------------------------ */
  function request(path, opts) {
    var init = { credentials: "same-origin" };
    if (opts) for (var k in opts) if (Object.prototype.hasOwnProperty.call(opts, k)) init[k] = opts[k];
    return fetch(path, init).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var e = new Error(j.error || ("HTTP " + r.status));
          e.details = j.details || [];
          throw e;
        }
        return j;
      });
    });
  }
  function postJSON(path, payload) {
    return request(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {})
    });
  }
  function apiErrText(err) {
    var msg = err && err.message ? err.message : String(err);
    if (err && err.details && err.details.length) {
      var d = err.details[0];
      msg += "（" + (d.path || "") + " " + (d.msg || "") + "）";
    }
    return msg;
  }

  /* ------------------------------------------------------------------ */
  /* definition v2 规范化 & 旧数据兜底                                  */
  /* ------------------------------------------------------------------ */
  function flowPositions(spans, size) {
    var margin = 24, gutter = 16, cols = 12, rowH = 260;
    var contentW = Math.max(320, size.w - margin * 2);
    var colW = (contentW - (cols - 1) * gutter) / cols;
    var out = [], row = 0, col = 0;
    for (var i = 0; i < spans.length; i++) {
      var span = clamp(parseInt(spans[i], 10) || 1, 1, 3);
      var use = span * 4;
      if (col + use > cols) { row += 1; col = 0; }
      var x = margin + col * (colW + gutter);
      var y = margin + row * (rowH + gutter);
      out.push({ x: Math.round(x), y: Math.round(y), w: Math.round(use * colW + (use - 1) * gutter), h: rowH });
      col += use;
      if (col >= cols) { row += 1; col = 0; }
    }
    return out;
  }

  function legacyToV2(raw) {
    var panels = isArray(raw) ? raw : (raw && isArray(raw.panels) ? raw.panels : []);
    var size = { w: 1920, h: 1080 };
    var legacyLayout = raw && raw.layout === "free" ? "free" : "auto";
    var canvas = (raw && raw.canvas) || { w: 1600, h: 900 };
    var spans = panels.map(function (p) { return p && p.span != null ? p.span : 1; });
    var flow = flowPositions(spans, size);
    var comps = [];
    for (var i = 0; i < panels.length; i++) {
      var p = panels[i] || {};
      var cat = SOURCES[p.source] || {};
      var type = KIND_TO_TYPE[cat.kind] || "chart";
      var pos = flow[i] || { x: 24, y: 24, w: 600, h: 260 };
      if (legacyLayout === "free" && p.pos) {
        pos = {
          x: Math.round(num(p.pos.x, 0) * size.w / Math.max(1, num(canvas.w, 1600))),
          y: Math.round(num(p.pos.y, 0) * size.h / Math.max(1, num(canvas.h, 900))),
          w: Math.max(MIN_W, Math.round(num(p.pos.w, 340) * size.w / Math.max(1, num(canvas.w, 1600)))),
          h: Math.max(MIN_H, Math.round(num(p.pos.h, 220) * size.h / Math.max(1, num(canvas.h, 900))))
        };
      }
      comps.push({
        id: p.id || uid("c"),
        type: type,
        x: clamp(pos.x, 0, size.w - Math.max(MIN_W, pos.w)),
        y: clamp(pos.y, 0, size.h - Math.max(MIN_H, pos.h)),
        w: Math.max(MIN_W, pos.w), h: Math.max(MIN_H, pos.h), z: i + 1,
        locked: false, hidden: false,
        style: { title: p.title || cat.title || "", showTitle: true, bg: "", color: "", accent: "", radius: 8, opacity: 1, fontSize: 14, padding: 12 },
        props: p.maxRows ? { maxRows: p.maxRows } : {},
        data: { source: p.source || "", params: deepCopy(p.params || {}), transform: { sort: "none", limit: 0 }, "static": null },
        link: !!p.link, drill: p.drill || null
      });
    }
    return {
      version: 2, name: "", size: size, theme: defaultTheme(),
      linkage: (raw && raw.linkage) || { enabled: false, defaultSys: "" },
      pages: [{ id: "p1", name: "主页", refreshSec: 15, components: comps }]
    };
  }

  function ensureDef(raw) {
    var d = deepCopy(raw || {});
    if (!isObj(d)) d = {};
    d.version = 2;
    d.name = trim(d.name);
    var size = isObj(d.size) ? d.size : {};
    d.size = {
      w: clamp(Math.round(num(size.w, 1920)), 320, 7680),
      h: clamp(Math.round(num(size.h, 1080)), 240, 4320)
    };
    var theme = defaultTheme();
    if (isObj(d.theme)) extend(theme, d.theme);
    d.theme = theme;
    var lk = isObj(d.linkage) ? d.linkage : {};
    d.linkage = { enabled: !!lk.enabled, defaultSys: typeof lk.defaultSys === "string" ? lk.defaultSys : "" };
    var pages = isArray(d.pages) ? d.pages : [];
    var usedPage = {}, usedComp = {};
    var outPages = [];
    for (var pi = 0; pi < pages.length; pi++) {
      var p = isObj(pages[pi]) ? pages[pi] : {};
      var pid = trim(p.id) || ("p" + (pi + 1));
      while (usedPage[pid]) pid = pid + "-2";
      usedPage[pid] = 1;
      var comps = isArray(p.components) ? p.components : [];
      var outComps = [];
      for (var ci = 0; ci < comps.length; ci++) {
        var c = isObj(comps[ci]) ? comps[ci] : {};
        var cid = trim(c.id) || ("c" + (ci + 1));
        while (usedComp[cid]) cid = cid + "-2";
        usedComp[cid] = 1;
        var type = trim(c.type) || "chart";
        var meta = typeMeta(type);
        var w = clamp(Math.round(num(c.w, meta.defaultSize.w)), MIN_W, d.size.w);
        var h = clamp(Math.round(num(c.h, meta.defaultSize.h)), MIN_H, d.size.h);
        var style = { title: "", showTitle: true, bg: "", color: "", accent: "", radius: 8, opacity: 1, fontSize: 14, padding: 12 };
        if (isObj(c.style)) extend(style, c.style);
        style.showTitle = style.showTitle !== false;
        style.opacity = clamp(num(style.opacity, 1), 0.1, 1);
        var data = isObj(c.data) ? deepCopy(c.data) : {};
        data.source = typeof data.source === "string" ? data.source : "";
        data.params = isObj(data.params) ? data.params : {};
        data.transform = isObj(data.transform) ? data.transform : { sort: "none", limit: 0 };
        if (["none", "asc", "desc"].indexOf(data.transform.sort) < 0) data.transform.sort = "none";
        data.transform.limit = clamp(Math.round(num(data.transform.limit, 0)), 0, 10000);
        if (data["static"] === undefined) data["static"] = null;
        if (data.refreshSec != null) data.refreshSec = clamp(Math.round(num(data.refreshSec, 0)), 0, 3600);
        outComps.push({
          id: cid, type: type,
          x: clamp(Math.round(num(c.x, 0)), 0, Math.max(0, d.size.w - w)),
          y: clamp(Math.round(num(c.y, 0)), 0, Math.max(0, d.size.h - h)),
          w: w, h: h, z: Math.max(0, Math.round(num(c.z, ci + 1))),
          locked: !!c.locked, hidden: !!c.hidden,
          style: style,
          props: isObj(c.props) ? deepCopy(c.props) : {},
          data: data,
          link: !!c.link,
          drill: isObj(c.drill) && c.drill.module && c.drill.sub ? {
            module: String(c.drill.module), sub: String(c.drill.sub),
            params: isObj(c.drill.params) ? c.drill.params : {}
          } : null
        });
      }
      outPages.push({
        id: pid,
        name: trim(p.name) || (pi === 0 ? "主页" : "页面" + (pi + 1)),
        refreshSec: clamp(Math.round(num(p.refreshSec, 15)), 0, 3600),
        components: outComps
      });
    }
    if (!outPages.length) outPages.push({ id: "p1", name: "主页", refreshSec: 15, components: [] });
    d.pages = outPages;
    return d;
  }

  function normalize(raw) {
    if (raw && isObj(raw) && isArray(raw.pages) && raw.version === 2) return ensureDef(raw);
    var norm = null;
    if (typeof SC.normalizeDefinition === "function") {
      try { norm = SC.normalizeDefinition(raw); } catch (e) { norm = null; }
    }
    if (norm && isArray(norm.pages)) return ensureDef(norm);
    return ensureDef(legacyToV2(norm || raw || {}));
  }
  function defaultDefinition(name) {
    return ensureDef({
      version: 2, name: name || "未命名大屏",
      size: { w: 1920, h: 1080 }, theme: defaultTheme(),
      linkage: { enabled: false, defaultSys: "" },
      pages: [{ id: "p1", name: "主页", refreshSec: 15, components: [] }]
    });
  }

  /* ------------------------------------------------------------------ */
  /* 数据源 / 系统                                                      */
  /* ------------------------------------------------------------------ */
  function fallbackCatalog() {
    var out = [];
    for (var k in SOURCES) {
      if (!Object.prototype.hasOwnProperty.call(SOURCES, k)) continue;
      var c = SOURCES[k] || {};
      var ps = {};
      if (c.needsSys) ps.sys = { type: "string", title: "系统", dynamicEnum: "systems" };
      if (c.kind === "echart3d") {
        ps.hours = { type: "integer", title: "时间范围(小时)", "enum": [6, 12, 24, 48], "default": 24 };
        ps.depth = { type: "integer", title: "拓扑深度", minimum: 1, maximum: 5, "default": 1 };
      }
      out.push({
        key: k, title: c.title || k, group: c.group || "其他", kind: c.kind || "",
        needsSys: !!c.needsSys, paramSchema: ps,
        refreshSec: (c.kind === "summary" || c.kind === "bigkpi" || c.kind === "gauge") ? 30 : 60
      });
    }
    return out;
  }
  function setCatalog(list) {
    state.catalog = isArray(list) ? list : fallbackCatalog();
    state.catalogByKey = {};
    for (var i = 0; i < state.catalog.length; i++) state.catalogByKey[state.catalog[i].key] = state.catalog[i];
  }
  function sourceMeta(key) {
    if (!key) return { key: "", title: "（无数据源）", group: "", kind: "", needsSys: false, paramSchema: {}, refreshSec: 0 };
    return state.catalogByKey[key] || {
      key: key, title: (SOURCES[key] && SOURCES[key].title) || key,
      group: (SOURCES[key] && SOURCES[key].group) || "其他",
      kind: (SOURCES[key] && SOURCES[key].kind) || "",
      needsSys: !!(SOURCES[key] && SOURCES[key].needsSys),
      paramSchema: {}, refreshSec: 30
    };
  }
  function sourceDefaults(key) {
    var cat = sourceMeta(key);
    var out = {};
    var ps = cat.paramSchema || {};
    for (var k in ps) {
      if (!Object.prototype.hasOwnProperty.call(ps, k)) continue;
      var spec = ps[k] || {};
      if (spec["default"] !== undefined && spec["default"] !== null) out[k] = spec["default"];
    }
    if (cat.needsSys && !out.sys) {
      var sys = (state.def && state.def.linkage && state.def.linkage.defaultSys) || state.systems[0] || "";
      if (sys) out.sys = sys;
    }
    return out;
  }
  function loadSources() {
    return request("/api/screen/sources").then(function (j) {
      setCatalog(j.sources || []);
    }).catch(function () {
      setCatalog(fallbackCatalog());
    });
  }
  function loadSystems() {
    var promise;
    if (typeof SC.loadSystems === "function") {
      promise = SC.loadSystems();
    } else {
      promise = request("/api/view?module=metric&sub=detail").then(function (v) {
        var rows = v.rows || [];
        var out = [];
        for (var i = 0; i < rows.length; i++) {
          var n = rows[i].name || rows[i].system;
          if (n && out.indexOf(n) < 0) out.push(n);
        }
        return out;
      });
    }
    return promise.then(function (list) {
      state.systems = isArray(list) ? list : [];
      fillLinkDefault();
      return state.systems;
    }).catch(function () { state.systems = []; fillLinkDefault(); return []; });
  }

  /* ------------------------------------------------------------------ */
  /* 轻提示 / 弹窗                                                      */
  /* ------------------------------------------------------------------ */
  var toastTimer = null;
  function toast(msg, isErr) {
    var el = $("sbToast");
    if (!el) return;
    el.textContent = msg;
    el.className = "sb-toast show" + (isErr ? " err" : "");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.className = "sb-toast"; }, 2800);
  }
  var modalResolve = null;
  function openModal(cfg) {
    cfg = cfg || {};
    $("mTitle").textContent = cfg.title || "提示";
    $("mDesc").textContent = cfg.desc || "";
    $("mDesc").hidden = !cfg.desc;
    $("mInputRow").hidden = !cfg.input;
    $("mInputLabel").textContent = cfg.inputLabel || "名称";
    $("mInput").value = cfg.value || "";
    $("mInput").placeholder = cfg.placeholder || "";
    $("mSelectRow").hidden = !(cfg.select && cfg.select.length);
    $("mSelectLabel").textContent = cfg.selectLabel || "选项";
    var sel = $("mSelect");
    sel.innerHTML = "";
    if (cfg.select) {
      for (var i = 0; i < cfg.select.length; i++) {
        var o = cfg.select[i];
        var op = doc.createElement("option");
        if (isObj(o)) { op.value = o.value; op.textContent = o.label; }
        else { op.value = o; op.textContent = o; }
        sel.appendChild(op);
      }
      if (cfg.selectValue != null) sel.value = cfg.selectValue;
    }
    var ok = $("modalOk");
    ok.textContent = cfg.okLabel || "确定";
    ok.className = "sb-btn " + (cfg.danger ? "danger" : "primary");
    $("sbModal").hidden = false;
    if (cfg.input) setTimeout(function () { $("mInput").focus(); if ($("mInput").select) $("mInput").select(); }, 20);
    return new Promise(function (resolve) { modalResolve = resolve; });
  }
  function closeModal(val) {
    $("sbModal").hidden = true;
    var r = modalResolve;
    modalResolve = null;
    if (r) r(val);
  }
  function confirmDialog(title, desc, danger) {
    return openModal({ title: title, desc: desc, danger: !!danger, okLabel: danger ? "删除" : "确定" })
      .then(function (r) { return !!r; });
  }
  function promptDialog(title, desc, value, label) {
    return openModal({ title: title, desc: desc, input: true, value: value || "", inputLabel: label || "名称" })
      .then(function (r) {
        if (!r) return null;
        var v = trim(r.value);
        return v || null;
      });
  }

  /* ------------------------------------------------------------------ */
  /* 图标 / 标签页切换                                                  */
  /* ------------------------------------------------------------------ */
  function hydrateIcons(root) {
    var els = qsa("[data-icon]", root || doc);
    each(els, function (el) {
      if (el.getAttribute("data-hydrated")) return;
      var name = el.getAttribute("data-icon");
      if (global.DS && global.DS.icon) el.innerHTML = global.DS.icon(name, 16);
      el.setAttribute("data-hydrated", "1");
    });
  }
  function switchLeftTab(pane) {
    each(qsa("#leftTabs button"), function (b) { b.classList.toggle("on", b.getAttribute("data-pane") === pane); });
    each(qsa(".sb-left .sb-pane"), function (p) { p.classList.toggle("on", p.getAttribute("data-pane") === pane); });
    if (pane === "boards") {
      if (!state.boards.length) loadBoards();
      if (!state.templates.length) loadTemplates();
    }
  }
  function switchPropsTab(view) {
    each(qsa("#propsTabs button"), function (b) { b.classList.toggle("on", b.getAttribute("data-view") === view); });
    each(qsa(".sb-props-pane"), function (p) { p.classList.toggle("on", p.getAttribute("data-view") === view); });
  }

  /* ------------------------------------------------------------------ */
  /* 看板 / 模板列表                                                    */
  /* ------------------------------------------------------------------ */
  function loadBoards() {
    return request("/api/dashboards").then(function (j) {
      state.boards = j.dashboards || [];
      renderBoards();
    }).catch(function (err) {
      var box = $("dashList");
      if (box) box.innerHTML = '<div class="sb-hint">看板加载失败：' + esc(apiErrText(err)) + "</div>";
    });
  }
  function defStats(raw) {
    try {
      var d = normalize(raw);
      var c = 0;
      for (var i = 0; i < d.pages.length; i++) c += d.pages[i].components.length;
      return d.pages.length + " 页 · " + c + " 个组件";
    } catch (e) { return "definition 异常"; }
  }
  function renderBoards() {
    var box = $("dashList");
    if (!box) return;
    box.innerHTML = "";
    if (!state.boards.length) {
      box.innerHTML = '<div class="sb-hint">暂无看板，输入名称新建，或从模板克隆。</div>';
      return;
    }
    for (var i = 0; i < state.boards.length; i++) {
      var d = state.boards[i];
      var active = state.current && state.current.id === d.id;
      var item = create("div", "sb-board" + (active ? " active" : ""));
      var status = d.status === "published"
        ? '<span class="sb-tag brand">已发布</span>' : '<span class="sb-tag">草稿</span>';
      item.innerHTML = '<div class="sb-board-row"><span class="sb-board-name">' + esc(d.name) +
        '</span><span>' + status + "</span></div>" +
        '<div class="sb-board-meta">' + esc(defStats(d.definition)) + "</div>" +
        '<div class="sb-board-ops">' +
        '<button type="button" data-act="open" data-id="' + esc(d.id) + '">设计</button>' +
        '<button type="button" data-act="view" data-id="' + esc(d.id) + '">查看</button>' +
        (d.status === "published"
          ? '<button type="button" data-act="unpub" data-id="' + esc(d.id) + '">取消发布</button>'
          : '<button type="button" data-act="pub" data-id="' + esc(d.id) + '">发布</button>') +
        '<button type="button" class="danger" data-act="del" data-id="' + esc(d.id) + '">删除</button>' +
        "</div>";
      box.appendChild(item);
    }
  }
  function loadTemplates() {
    return request("/api/screen_templates").then(function (j) {
      state.templates = j.templates || [];
      renderTemplates();
    }).catch(function (err) {
      var box = $("tplList");
      if (box) box.innerHTML = '<div class="sb-hint">模板加载失败：' + esc(apiErrText(err)) + "</div>";
    });
  }
  function renderTemplates() {
    var box = $("tplList");
    if (!box) return;
    box.innerHTML = "";
    if (!state.templates.length) {
      box.innerHTML = '<div class="sb-hint">暂无模板</div>';
      return;
    }
    for (var i = 0; i < state.templates.length; i++) {
      var t = state.templates[i];
      var tags = '<span class="sb-tag">' + esc(t.panel_count) + " 个面板</span>";
      if (t.layout === "free") tags += '<span class="sb-tag brand">自由排版</span>';
      if (t.linked) tags += '<span class="sb-tag">表格行联动</span>';
      if (t.needs_sys) tags += '<span class="sb-tag">需选系统</span>';
      var item = create("div", "sb-board");
      item.innerHTML = '<div class="sb-board-name">' + esc(t.name) + "</div>" +
        '<div class="sb-tpl-desc">' + esc(t.desc) + "</div>" +
        '<div class="sb-tags">' + tags + "</div>" +
        '<button type="button" class="sb-btn primary sm" data-clone="' + esc(t.key) + '">一键克隆</button>';
      box.appendChild(item);
    }
  }
  function cloneTemplate(key) {
    var tpl = null;
    for (var i = 0; i < state.templates.length; i++) if (state.templates[i].key === key) tpl = state.templates[i];
    if (!tpl) return;
    var opts = state.systems.map(function (s) { return { value: s, label: s }; });
    openModal({
      title: "从模板克隆",
      desc: tpl.name + " · " + tpl.desc + "\n共 " + tpl.panel_count + " 个面板",
      input: true, inputLabel: "看板名称", placeholder: "留空使用模板名称",
      select: tpl.needs_sys ? opts : null, selectLabel: "初始钻取系统",
      okLabel: "一键克隆"
    }).then(function (r) {
      if (!r) return;
      var name = trim(r.value);
      var payload = { name: name, sys: tpl.needs_sys ? (r.select || "") : "" };
      postJSON("/api/screen_templates/" + encodeURIComponent(key) + "/clone", payload).then(function (j) {
        toast(j.message || "克隆成功，已进入设计态");
        return loadBoards().then(function () { return openDashboard(j.id); });
      }).catch(function (err) { toast("克隆失败：" + apiErrText(err), true); });
    });
  }
  function openDashboard(id) {
    return request("/api/dashboards/" + encodeURIComponent(id)).then(function (j) {
      enterEdit(j.dashboard);
    }).catch(function (err) { toast("打开失败：" + apiErrText(err), true); });
  }
  function createDashboard(name) {
    if (state.saving) { toast("正在保存，请稍候"); return; }
    name = trim(name) || ("看板_" + nowLabel());
    var def = defaultDefinition(name);
    state.saving = true;
    updateTopbar();
    postJSON("/api/dashboards", { name: name, definition: def }).then(function (j) {
      return loadBoards().then(function () { return openDashboard(j.id); });
    }).then(function () {
      toast("已创建：" + name);
    }).catch(function (err) {
      toast("新建失败：" + apiErrText(err), true);
    }).then(function () {
      state.saving = false;
      updateTopbar();
    });
  }
  function onBoardAction(ev) {
    var btn = closest(ev.target, "button[data-act]");
    if (!btn) return;
    var id = btn.getAttribute("data-id");
    var act = btn.getAttribute("data-act");
    if (act === "open") { openDashboard(id); return; }
    if (act === "view") { global.open("/screen-view?id=" + encodeURIComponent(id) + "&page=1", "_blank"); return; }
    if (act === "pub") {
      postJSON("/api/dashboards/" + encodeURIComponent(id) + "/publish", {}).then(function () {
        toast("已发布");
        if (state.current && state.current.id === id) { state.current.status = "published"; updateTopbar(); }
        loadBoards();
      }).catch(function (err) { toast("发布失败：" + apiErrText(err), true); });
      return;
    }
    if (act === "unpub") {
      postJSON("/api/dashboards/" + encodeURIComponent(id) + "/unpublish", {}).then(function () {
        toast("已取消发布");
        if (state.current && state.current.id === id) { state.current.status = "draft"; updateTopbar(); }
        loadBoards();
      }).catch(function (err) { toast("操作失败：" + apiErrText(err), true); });
      return;
    }
    if (act === "del") {
      confirmDialog("删除看板", "确认删除「" + (findBoardName(id) || id) + "」？此操作不可恢复。", true)
        .then(function (ok) {
          if (!ok) return;
          postJSON("/api/dashboards/" + encodeURIComponent(id) + "/delete", {}).then(function () {
            if (state.current && state.current.id === id) doExitEdit();
            toast("已删除");
            loadBoards();
          }).catch(function (err) { toast("删除失败：" + apiErrText(err), true); });
        });
    }
  }
  function findBoardName(id) {
    for (var i = 0; i < state.boards.length; i++) if (state.boards[i].id === id) return state.boards[i].name;
    return "";
  }

  /* ------------------------------------------------------------------ */
  /* 进入 / 退出编辑                                                    */
  /* ------------------------------------------------------------------ */
  function enterEdit(d) {
    if (!d) return;
    state.def = normalize(d.definition);
    state.def.name = state.def.name || d.name || "未命名大屏";
    state.current = { id: d.id, name: d.name || state.def.name, status: d.status || "draft" };
    state.pageIndex = 0;
    state.selected = {};
    state.edit = true;
    state.savedSnapshot = JSON.stringify(state.def);
    resetHistory();
    $("dsName").disabled = false;
    $("dsName").value = state.def.name;
    if (typeof SC.clearCache === "function") SC.clearCache();
    state.zoomMode = "fit";
    renderAll();
    switchLeftTab("palette");
    updateTopbar();
    loadSystems();
  }
  function isDirty() {
    if (!state.edit || !state.def) return false;
    return state.savedSnapshot !== JSON.stringify(state.def);
  }
  function exitEdit() {
    if (!state.edit) return;
    if (isDirty()) {
      confirmDialog("离开设计器", "当前看板有未保存修改，离开将丢失这些改动。", true)
        .then(function (ok) { if (ok) doExitEdit(); });
      return;
    }
    doExitEdit();
  }
  function doExitEdit() {
    stopEditScheduler();
    if (!$("previewOverlay").hidden) closePreview();
    stopStageScale();
    cleanupRendered($("stage"));
    state.edit = false;
    state.def = null;
    state.current = null;
    state.selected = {};
    state.history = [];
    state.redo = [];
    state.historyBytes = 0;
    state.renderCycle = null;
    $("dsName").value = "";
    $("dsName").disabled = true;
    $("stage").innerHTML = "";
    $("stageWrap").hidden = true;
    $("emptyHint").hidden = false;
    renderLayers();
    renderPageTabs();
    renderProps();
    updateTopbar();
    switchLeftTab("boards");
    loadBoards();
  }

  /* ------------------------------------------------------------------ */
  /* 历史（快照式 50 步 / 8MB 上限）                                    */
  /* ------------------------------------------------------------------ */
  function currentSnapshot() {
    return JSON.stringify({ def: state.def, page: state.pageIndex });
  }
  function resetHistory() {
    state.history = [{ json: currentSnapshot(), size: JSON.stringify(state.def).length }];
    state.historyBytes = state.history[0].size;
    state.redo = [];
    updateTopbar();
  }
  function pushHistory() {
    if (!state.def) return;
    var snap = currentSnapshot();
    var last = state.history[state.history.length - 1];
    if (last && last.json === snap) return;
    state.history.push({ json: snap, size: snap.length });
    state.historyBytes += snap.length;
    state.redo = [];
    while (state.history.length > HISTORY_MAX || (state.historyBytes > HISTORY_BYTES && state.history.length > 1)) {
      var drop = state.history.shift();
      state.historyBytes -= drop.size;
    }
    updateTopbar();
  }
  function restoreSnapshot(entry) {
    var o = JSON.parse(entry.json);
    state.def = o.def;
    state.pageIndex = clamp(num(o.page, 0), 0, state.def.pages.length - 1);
    var keep = {};
    var comps = componentsOfPage();
    for (var i = 0; i < comps.length; i++) if (state.selected[comps[i].id]) keep[comps[i].id] = 1;
    state.selected = keep;
    renderAll();
  }
  function undo() {
    if (state.history.length < 2 || !state.def) return;
    var cur = state.history.pop();
    state.historyBytes -= cur.size;
    state.redo.push(cur);
    restoreSnapshot(state.history[state.history.length - 1]);
    toast("已撤销");
    updateTopbar();
  }
  function redo() {
    if (!state.redo.length || !state.def) return;
    var entry = state.redo.pop();
    state.history.push(entry);
    state.historyBytes += entry.size;
    restoreSnapshot(entry);
    toast("已重做");
    updateTopbar();
  }

  /* ------------------------------------------------------------------ */
  /* 舞台缩放 / 标尺                                                    */
  /* ------------------------------------------------------------------ */
  function disposeRenderedBody(body) {
    if (!body) return;
    if (typeof body._bsCleanup === "function") {
      try { body._bsCleanup(); } catch (e) { /* 单个组件清理失败不阻塞重绘 */ }
      body._bsCleanup = null;
    }
  }
  function cleanupRendered(root) {
    if (!root) return;
    if (typeof root._bsCleanup === "function") {
      try { root._bsCleanup(); } catch (e) { /* ignore */ }
      root._bsCleanup = null;
      return;
    }
    var bodies = qsa(".sb-comp-body", root);
    for (var i = 0; i < bodies.length; i++) disposeRenderedBody(bodies[i]);
  }
  function stopEditScheduler() {
    if (state.scheduler && typeof state.scheduler.stop === "function") {
      try { state.scheduler.stop(); } catch (e) { /* ignore */ }
    }
    state.scheduler = null;
  }
  function redrawRendered(root, scale) {
    if (!root) return;
    if (typeof root._bsRedrawAll === "function") {
      try { root._bsRedrawAll(scale); } catch (e) { /* ignore */ }
      return;
    }
    var bodies = qsa(".sb-comp-body", root);
    for (var i = 0; i < bodies.length; i++) {
      if (typeof bodies[i]._bsRedrawAll === "function") {
        try { bodies[i]._bsRedrawAll(scale); } catch (e) { /* ignore */ }
      }
    }
  }
  function stopStageScale() {
    var wrap = $("stageWrap");
    var stage = $("stage");
    if (wrap && wrap._bsScaleCtl && typeof wrap._bsScaleCtl.destroy === "function") {
      try { wrap._bsScaleCtl.destroy(); } catch (e) { /* ignore */ }
    }
    if (wrap) {
      wrap._bsScaleCtl = null;
      wrap.classList.remove("bs-host");
      wrap.style.position = "";
      wrap.style.overflow = "";
      wrap.style.background = "";
      try { wrap.style.removeProperty("--bs-bg"); } catch (e) { /* ignore */ }
    }
    if (stage) stage.removeAttribute("data-scale");
  }
  function startEditScheduler(page, size) {
    stopEditScheduler();
    if (!page || typeof SC.scheduleRefresh !== "function") return;
    var ctx = {
      edit: true, designer: true, page: page, stage: $("stage"), size: size,
      theme: state.def.theme, definition: state.def, pageId: page.id, api: request,
      setState: function () {}, onLink: function () {}
    };
    if (state.renderCycle != null) ctx.cycle = state.renderCycle;
    ctx.refreshComponent = function (comp) {
      var node = state.nodeMap[comp.id];
      if (!node || !node.querySelector) return;
      var body = node.querySelector(".sb-comp-body");
      if (body) renderCompBody(body, comp, false, ctx.cycle);
    };
    try { state.scheduler = SC.scheduleRefresh([page], ctx); }
    catch (e) { state.scheduler = null; }
  }
  function refreshScaleMetrics() {
    if (!state.def) return;
    var stage = $("stage");
    var size = state.def.size;
    var rect = stage.getBoundingClientRect();
    var s = rect.width > 0 ? rect.width / size.w : state.scale;
    if (!isFinite(s) || s <= 0) s = 1;
    state.scale = s;
    stage.setAttribute("data-scale", String(s));
    stage.style.setProperty("--sb-scale", String(s));
    stage.style.setProperty("--sb-handle-size", (10 / s) + "px");
    stage.style.setProperty("--sb-hairline", (1 / s) + "px");
    stage.style.setProperty("--sb-grid-size", GRID_STEP + "px");
    redrawRendered(stage, s);
    drawRulers();
  }
  function ownFit(host, stage, size) {
    var availW = Math.max(80, host.clientWidth);
    var availH = Math.max(80, host.clientHeight);
    var s = Math.min(availW / size.w, availH / size.h);
    s = clamp(s, 0.1, 2);
    stage.style.left = "50%";
    stage.style.top = "50%";
    stage.style.transformOrigin = "center center";
    stage.style.transform = "translate(-50%,-50%) scale(" + s + ")";
  }
  function applyZoom(mode) {
    state.zoomMode = mode;
    each(qsa("#zoomGroup button"), function (b) {
      b.classList.toggle("on", b.getAttribute("data-zoom") === mode);
    });
    if (!state.def || !state.edit) return;
    var stage = $("stage");
    var wrap = $("stageWrap");
    var size = state.def.size;
    stage.style.width = size.w + "px";
    stage.style.height = size.h + "px";
    stopStageScale();
    if (mode === "fit") {
      wrap.style.width = "100%";
      wrap.style.height = "100%";
      wrap.style.margin = "0";
      if (typeof SC.applyStageScale === "function") {
        try { SC.applyStageScale(wrap, stage, size); }
        catch (e) {
          stopStageScale();
          ownFit(wrap, stage, size);
        }
      } else {
        ownFit(wrap, stage, size);
      }
    } else {
      var pct = mode === "100" ? 100 : num(mode, 50);
      var s = clamp(pct / 100, 0.25, 2);
      var pad = 18;
      wrap.style.width = (size.w * s + pad * 2) + "px";
      wrap.style.height = (size.h * s + pad * 2) + "px";
      wrap.style.margin = "0 auto";
      stage.style.left = pad + "px";
      stage.style.top = pad + "px";
      stage.style.transformOrigin = "top left";
      stage.style.transform = "scale(" + s + ")";
      stage.setAttribute("data-scale", String(s));
    }
    if (global.requestAnimationFrame) global.requestAnimationFrame(refreshScaleMetrics);
    refreshScaleMetrics();
  }
  function drawRulers() {
    if (!state.def || !state.edit) return;
    var stage = $("stage");
    var vp = $("viewport");
    var cx = $("rulerX");
    var cy = $("rulerY");
    if (!cx || !cy) return;
    var dpr = global.devicePixelRatio || 1;
    var body = cx.parentNode;
    var width = Math.max(1, body.clientWidth - 20);
    var height = Math.max(1, body.clientHeight - 20);
    cx.width = Math.round(width * dpr); cx.height = Math.round(20 * dpr);
    cx.style.width = width + "px"; cx.style.height = "20px";
    cy.width = Math.round(20 * dpr); cy.height = Math.round(height * dpr);
    cy.style.width = "20px"; cy.style.height = height + "px";
    var sr = stage.getBoundingClientRect();
    var rx = cx.getBoundingClientRect();
    var ry = cy.getBoundingClientRect();
    var scale = state.scale || 1;
    var size = state.def.size;
    var muted = brand("muted"); if (!muted) muted = brand("ink-2") || "#888888";
    var line = brand("line") || "#444444";
    var accent = brand("brand") || "#888888";

    var ctx = cx.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, 20);
    ctx.strokeStyle = line; ctx.fillStyle = muted;
    ctx.font = "9px -apple-system,Segoe UI,sans-serif";
    var originX = sr.left - rx.left;
    var step = scale < 0.34 ? 100 : (scale < 0.7 ? 50 : 20);
    ctx.beginPath();
    for (var x = 0; x <= size.w; x += step) {
      var px = originX + x * scale;
      if (px < -2 || px > width + 2) continue;
      var major = x % 100 === 0;
      ctx.moveTo(Math.round(px) + 0.5, 20);
      ctx.lineTo(Math.round(px) + 0.5, major ? 8 : 14);
      if (major) ctx.fillText(String(x), Math.round(px) + 2, 9);
    }
    ctx.stroke();
    if (originX >= 0 && originX <= width) {
      ctx.strokeStyle = accent;
      ctx.beginPath(); ctx.moveTo(originX + 0.5, 20); ctx.lineTo(originX + 0.5, 4); ctx.stroke();
    }

    var cty = cy.getContext("2d");
    cty.setTransform(dpr, 0, 0, dpr, 0, 0);
    cty.clearRect(0, 0, 20, height);
    cty.strokeStyle = line; cty.fillStyle = muted;
    cty.font = "9px -apple-system,Segoe UI,sans-serif";
    var originY = sr.top - ry.top;
    cty.beginPath();
    for (var y = 0; y <= size.h; y += step) {
      var py = originY + y * scale;
      if (py < -2 || py > height + 2) continue;
      var majorY = y % 100 === 0;
      cty.moveTo(20, Math.round(py) + 0.5);
      cty.lineTo(majorY ? 8 : 14, Math.round(py) + 0.5);
      if (majorY) {
        cty.save();
        cty.translate(8, Math.round(py) + 2);
        cty.rotate(Math.PI / 2);
        cty.fillText(String(y), 0, 0);
        cty.restore();
      }
    }
    cty.stroke();
    if (originY >= 0 && originY <= height) {
      cty.strokeStyle = accent;
      cty.beginPath(); cty.moveTo(20, originY + 0.5); cty.lineTo(4, originY + 0.5); cty.stroke();
    }
  }

  /* ------------------------------------------------------------------ */
  /* 舞台渲染                                                           */
  /* ------------------------------------------------------------------ */
  function paintTheme(el) {
    if (!state.def) return;
    var t = state.def.theme || defaultTheme();
    var size = state.def.size;
    el.style.width = size.w + "px";
    el.style.height = size.h + "px";
    el.style.backgroundColor = t.bg || "#0e1b16";
    el.style.color = t.text || "#e8f3ee";
    el.style.setProperty("--bs-bg", t.bg || "");
    el.style.setProperty("--bs-panel", t.panel || "");
    el.style.setProperty("--bs-text", t.text || "");
    el.style.setProperty("--bs-muted", t.muted || "");
    el.style.setProperty("--bs-accent", t.accent || "");
    el.style.setProperty("--bs-border", t.border || "");
    el.style.setProperty("--sb-grid-line", "color-mix(in srgb, " + (t.muted || t.text || "#888888") + " 20%, transparent)");
    el.style.setProperty("--sb-grid-size", GRID_STEP + "px");
  }
  function componentNode(comp) {
    var node = create("div", "sb-comp" + (comp.locked ? " locked" : ""));
    node.setAttribute("data-id", comp.id);
    node.style.position = "absolute";
    node.style.left = comp.x + "px";
    node.style.top = comp.y + "px";
    node.style.width = comp.w + "px";
    node.style.height = comp.h + "px";
    node.style.zIndex = String(comp.z || 1);
    if (comp.style && comp.style.opacity != null) node.style.opacity = String(comp.style.opacity);
    var body = create("div", "sb-comp-body");
    body.style.borderRadius = Math.max(0, num(comp.style && comp.style.radius, 8)) + "px";
    if (comp.style && comp.style.bg) body.style.background = comp.style.bg;
    if (comp.style && comp.style.color) body.style.color = comp.style.color;
    if (comp.style && comp.style.fontSize) body.style.fontSize = comp.style.fontSize + "px";
    var shield = create("div", "sb-comp-shield");
    var selbox = create("div", "sb-selbox");
    for (var i = 0; i < HANDLES.length; i++) {
      var h = create("span", "sb-handle " + HANDLES[i]);
      h.setAttribute("data-handle", HANDLES[i]);
      h.setAttribute("title", "拖动缩放");
      selbox.appendChild(h);
    }
    node.appendChild(body);
    node.appendChild(shield);
    node.appendChild(selbox);
    return { node: node, body: body, shield: shield, selbox: selbox };
  }
  function addCompTitle(body, comp) {
    if (!comp.style || comp.style.showTitle === false || !comp.style.title) return;
    var title = create("div", "sb-comp-title");
    title.textContent = comp.style.title;
    body.appendChild(title);
  }
  function applyFallbackStyle(body, comp) {
    if (comp.style) {
      if (comp.style.color) body.style.color = comp.style.color;
      if (comp.style.fontSize) body.style.fontSize = comp.style.fontSize + "px";
      if (comp.style.padding != null) body.style.padding = comp.style.padding + "px";
    }
  }
  function renderCompBody(body, comp, preview, cycle) {
    disposeRenderedBody(body);
    body.innerHTML = "";
    body.setAttribute("data-type", comp.type);
    var seqNo = state.renderSeq;
    if (typeof SC.renderPage === "function") {
      var size = { w: comp.w, h: comp.h };
      var mini = deepCopy(comp);
      mini.x = 0; mini.y = 0; mini.z = 1; mini.hidden = false;
      var miniPage = { id: "edit-" + comp.id, name: "", refreshSec: 0, components: [mini] };
      var miniDef = {
        version: 2, name: "", size: size, theme: state.def.theme,
        linkage: state.def.linkage, pages: [miniPage]
      };
      var ctx = {
        edit: !!preview ? false : true, designer: !preview, preview: !!preview,
        page: miniPage, definition: miniDef, theme: state.def.theme,
        size: size, scale: state.scale, api: request,
        setState: function () {}, onLink: function () {}
      };
      if (cycle != null) ctx.cycle = cycle;
      else if (!preview && state.renderCycle != null) ctx.cycle = state.renderCycle;
      try {
        var ret = SC.renderPage(body, miniPage, ctx);
        if (ret && typeof ret.then === "function") {
          ret.catch(function () {
            if (seqNo === state.renderSeq) legacyRender(body, comp, preview);
          });
        }
        return;
      } catch (e) {
        /* 落到兼容渲染 */
      }
    }
    legacyRender(body, comp, preview);
  }
  function legacyRender(body, comp, preview) {
    var src = comp.data && comp.data.source;
    body.innerHTML = "";
    applyFallbackStyle(body, comp);
    if (src && (SOURCES[src] || state.catalogByKey[src]) && typeof SC.renderPanel === "function") {
      if (!preview) addCompTitle(body, comp);
      var box = create("div", "sb-legacy-box");
      box.style.position = "absolute";
      box.style.left = "0"; box.style.right = "0"; box.style.bottom = "0";
      box.style.top = (comp.style && comp.style.showTitle !== false) ? "24px" : "0";
      box.style.overflow = "auto";
      body.appendChild(box);
      var panel = {
        source: src, title: (comp.style && comp.style.title) || "",
        span: comp.w >= 1000 ? 3 : (comp.w >= 600 ? 2 : 1),
        params: deepCopy(comp.data.params || {}), link: !!comp.link,
        drill: comp.drill, pos: { x: 0, y: 0, w: comp.w, h: Math.max(40, comp.h - 24) }
      };
      var opts = {
        linkage: state.def.linkage || { enabled: false, defaultSys: "" },
        maxRows: (comp.props && comp.props.maxRows) || 20
      };
      var p;
      try { p = SC.renderPanel(box, panel, opts); } catch (e) { p = null; }
      if (p && typeof p.then === "function") {
        p.catch(function (err) { showRenderError(body, err); });
      }
      return;
    }
    localPlaceholder(body, comp);
  }
  function showRenderError(body, err) {
    body.innerHTML = '<div class="sb-ph"><div class="sb-ph-title">渲染失败</div>' +
      '<div class="sb-ph-type">' + esc(err && err.message ? err.message : "未知错误") + "</div></div>";
  }
  function localPlaceholder(body, comp) {
    var meta = typeMeta(comp.type);
    var title = (comp.style && comp.style.title) || meta.title;
    var t = comp.type;
    body.innerHTML = "";
    if (t === "text") {
      var text = create("div", "sb-text-render");
      var props = comp.props || {};
      text.textContent = props.text != null ? props.text : "文本内容";
      text.style.textAlign = props.align || "left";
      text.style.lineHeight = String(num(props.lineHeight, 1.6));
      body.appendChild(text);
      if (!comp.data.source) return;
      return;
    }
    if (t === "divider") {
      var dv = create("div", "sb-divider-render");
      dv.textContent = (comp.props && comp.props.text) || "";
      body.appendChild(dv);
      return;
    }
    if (t === "clock" || t === "date") {
      var clock = create("div", "sb-clock-render");
      var d = new Date();
      var strong = create("strong");
      strong.textContent = (t === "clock")
        ? pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds())
        : d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate());
      var sub = create("span");
      sub.textContent = title;
      clock.appendChild(strong); clock.appendChild(sub);
      body.appendChild(clock);
      return;
    }
    if (t === "image") {
      var src = comp.props && comp.props.src;
      if (src && /^(https?:\/\/|\/|\.\/)/i.test(src)) {
        var img = create("img", "sb-img-render");
        img.setAttribute("src", src);
        img.setAttribute("alt", (comp.props && comp.props.alt) || title);
        if (comp.props && comp.props.fit) img.style.objectFit = comp.props.fit;
        img.onerror = function () { body.innerHTML = placeholderHtml(meta, title, "图片加载失败"); };
        body.appendChild(img);
        return;
      }
      body.innerHTML = placeholderHtml(meta, title, "图片地址为空");
      return;
    }
    var extra = "";
    if (comp.data && comp.data["static"]) {
      try { extra = JSON.stringify(comp.data["static"]).slice(0, 120); } catch (e) { extra = "静态数据"; }
    } else if (comp.data && comp.data.source) {
      extra = "数据源：" + comp.data.source;
    }
    body.innerHTML = placeholderHtml(meta, title, extra || "设计态占位，渲染器就绪后展示真实内容");
  }
  function placeholderHtml(meta, title, extra) {
    var icon = global.DS && global.DS.icon ? global.DS.icon(meta.icon || "chart", 26) : "";
    return '<div class="sb-ph"><div class="sb-ph-ico">' + icon + "</div>" +
      '<div class="sb-ph-title">' + esc(title) + "</div>" +
      '<div class="sb-ph-type">' + esc(meta.title) + " · " + esc(meta.type || "") + "</div>" +
      (extra ? '<div class="sb-ph-static">' + esc(extra) + "</div>" : "") + "</div>";
  }
  function renderCanvas() {
    var has = state.edit && !!state.def;
    $("emptyHint").hidden = has;
    $("stageWrap").hidden = !has;
    if (!has) {
      stopEditScheduler();
      cleanupRendered($("stage"));
      $("stage").innerHTML = "";
      state.nodeMap = {};
      state.renderCycle = null;
      return;
    }
    var stage = $("stage");
    var size = state.def.size;
    stopEditScheduler();
    cleanupRendered(stage);
    paintTheme(stage);
    state.renderSeq += 1;
    stage.innerHTML = "";
    state.nodeMap = {};
    state.renderCycle = typeof SC.beginCycle === "function" ? SC.beginCycle() : null;
    if (typeof SC.resetLinkage === "function") {
      try { SC.resetLinkage(state.def.linkage || {}); } catch (e) { /* ignore */ }
    }
    var page = pageOf();
    var comps = page ? page.components : [];
    for (var i = 0; i < comps.length; i++) {
      var comp = comps[i];
      if (comp.hidden) continue;
      var built = componentNode(comp);
      stage.appendChild(built.node);
      state.nodeMap[comp.id] = built.node;
      renderCompBody(built.body, comp, false);
    }
    var guideLayer = create("div", "sb-guide-layer");
    guideLayer.id = "stageGuides";
    guideLayer.style.cssText = "position:absolute;inset:0;pointer-events:none;z-index:9000";
    stage.appendChild(guideLayer);
    var marquee = create("div", "sb-marquee");
    marquee.id = "stageMarquee";
    marquee.hidden = true;
    marquee.style.zIndex = "9001";
    stage.appendChild(marquee);
    stage.classList.toggle("sb-grid-on", !!state.grid);
    refreshScaleMetrics();
    refreshSelection();
    startEditScheduler(page, size);
  }
  function renderAll() {
    renderCanvas();
    renderLayers();
    renderPageTabs();
    renderProps();
    updateTopbar();
    if (state.edit) {
      applyZoom(state.zoomMode === "fit" ? "fit" : state.zoomMode);
    }
  }
  function refreshSelection() {
    var stage = $("stage");
    var nodes = qsa(".sb-comp", stage);
    each(nodes, function (n) {
      n.classList.toggle("is-selected", !!state.selected[n.getAttribute("data-id")]);
    });
    renderLayers();
    renderProps();
    updateTopbar();
  }
  function updateNodeRect(comp) {
    var node = state.nodeMap[comp.id];
    if (!node) return;
    node.style.left = comp.x + "px";
    node.style.top = comp.y + "px";
    node.style.width = comp.w + "px";
    node.style.height = comp.h + "px";
    node.style.zIndex = String(comp.z || 1);
  }
  function updateSelCount() {
    var n = selectedComps().length;
    var el = $("selCount");
    if (el) el.textContent = n ? ("已选 " + n + " 个组件") : "未选择";
  }

  /* ------------------------------------------------------------------ */
  /* 图层                                                               */
  /* ------------------------------------------------------------------ */
  function renderLayers() {
    var box = $("layerPanel");
    if (!box) return;
    box.innerHTML = "";
    if (!state.edit || !state.def) {
      box.innerHTML = '<div class="sb-hint">打开看板后显示图层。</div>';
      return;
    }
    var comps = componentsOfPage().slice().sort(function (a, b) { return num(b.z, 0) - num(a.z, 0); });
    if (!comps.length) {
      box.innerHTML = '<div class="sb-hint">暂无组件，从左侧组件库拖入或双击添加。</div>';
      return;
    }
    for (var i = 0; i < comps.length; i++) {
      var c = comps[i];
      var meta = typeMeta(c.type);
      var item = create("div", "sb-layer" + (state.selected[c.id] ? " sel" : "") + (c.hidden ? " hidden" : ""));
      item.setAttribute("data-id", c.id);
      item.setAttribute("draggable", "true");
      var icon = global.DS && global.DS.icon ? global.DS.icon(meta.icon || "chart", 14) : "";
      item.innerHTML = '<span class="sb-layer-ico">' + icon + "</span>" +
        '<span class="sb-layer-main"><strong>' + esc((c.style && c.style.title) || meta.title) +
        "</strong><span>" + esc(c.type) + " · z" + esc(c.z) + "</span></span>" +
        '<span class="sb-layer-flags">' +
        '<button type="button" data-flag="hide" class="' + (c.hidden ? "on" : "") + '" title="隐藏/显示">' + (c.hidden ? "隐" : "显") + "</button>" +
        '<button type="button" data-flag="lock" class="' + (c.locked ? "on" : "") + '" title="锁定/解锁">' + (c.locked ? "锁" : "开") + "</button>" +
        "</span>";
      box.appendChild(item);
    }
    updateSelCount();
  }
  var layerDragId = null;
  function onLayerClick(ev) {
    var flag = closest(ev.target, "button[data-flag]");
    var item = closest(ev.target, ".sb-layer");
    if (!item || !state.edit) return;
    var id = item.getAttribute("data-id");
    if (flag) {
      var c = compById(id);
      if (!c) return;
      if (flag.getAttribute("data-flag") === "hide") c.hidden = !c.hidden;
      else c.locked = !c.locked;
      pushHistory();
      renderCanvas();
      renderLayers();
      renderProps();
      return;
    }
    if (ev.shiftKey) toggleSelect(id);
    else selectOnly(id);
  }
  function onLayerDragStart(ev) {
    var item = closest(ev.target, ".sb-layer");
    if (!item) return;
    layerDragId = item.getAttribute("data-id");
    try {
      ev.dataTransfer.effectAllowed = "move";
      ev.dataTransfer.setData("text/plain", layerDragId);
    } catch (e) { /* ignore */ }
  }
  function onLayerDragOver(ev) {
    var item = closest(ev.target, ".sb-layer");
    if (!item || !layerDragId) return;
    ev.preventDefault();
    each(qsa(".sb-layer.dragover", $("layerPanel")), function (n) { n.classList.remove("dragover"); });
    item.classList.add("dragover");
  }
  function onLayerDrop(ev) {
    var item = closest(ev.target, ".sb-layer");
    if (!item || !layerDragId) return;
    ev.preventDefault();
    var targetId = item.getAttribute("data-id");
    each(qsa(".sb-layer.dragover", $("layerPanel")), function (n) { n.classList.remove("dragover"); });
    if (targetId !== layerDragId) reorderLayer(layerDragId, targetId, ev);
    layerDragId = null;
  }
  function reorderLayer(dragId, targetId, ev) {
    var comps = componentsOfPage().slice().sort(function (a, b) { return num(b.z, 0) - num(a.z, 0); });
    var dragIndex = -1, targetIndex = -1;
    for (var i = 0; i < comps.length; i++) {
      if (comps[i].id === dragId) dragIndex = i;
      if (comps[i].id === targetId) targetIndex = i;
    }
    if (dragIndex < 0 || targetIndex < 0) return;
    var targetRect = null;
    if (ev && ev.target) {
      var tNode = closest(ev.target, ".sb-layer");
      if (tNode) targetRect = tNode.getBoundingClientRect();
    }
    var after = targetRect ? (ev.clientY > targetRect.top + targetRect.height / 2) : false;
    var moved = comps.splice(dragIndex, 1)[0];
    if (dragIndex < targetIndex) targetIndex -= 1;
    if (after) targetIndex += 1;
    comps.splice(targetIndex, 0, moved);
    for (var j = 0; j < comps.length; j++) comps[j].z = comps.length - j;
    pushHistory();
    renderCanvas();
    renderLayers();
  }
  function compById(id) {
    var comps = componentsOfPage();
    for (var i = 0; i < comps.length; i++) if (comps[i].id === id) return comps[i];
    return null;
  }

  /* ------------------------------------------------------------------ */
  /* 页签                                                               */
  /* ------------------------------------------------------------------ */
  function renderPageTabs() {
    var box = $("pageTabs");
    if (!box) return;
    box.innerHTML = "";
    if (!state.edit || !state.def) {
      $("addPageBtn").disabled = true;
      return;
    }
    for (var i = 0; i < state.def.pages.length; i++) {
      var p = state.def.pages[i];
      var tab = create("div", "sb-page-tab" + (i === state.pageIndex ? " on" : ""));
      tab.setAttribute("data-index", i);
      tab.setAttribute("draggable", "true");
      tab.setAttribute("role", "tab");
      tab.innerHTML = '<span class="sb-page-name">' + esc(p.name) + "</span>" +
        '<button type="button" class="sb-page-x" title="删除页">×</button>';
      box.appendChild(tab);
    }
    $("addPageBtn").disabled = state.def.pages.length >= MAX_PAGES;
  }
  function switchPage(idx) {
    if (!state.def || idx < 0 || idx >= state.def.pages.length || idx === state.pageIndex) return;
    state.pageIndex = idx;
    state.selected = {};
    renderAll();
  }
  function addPage() {
    if (!state.edit || !state.def) return;
    if (state.def.pages.length >= MAX_PAGES) { toast("最多 " + MAX_PAGES + " 页", true); return; }
    var idx = state.def.pages.length + 1;
    state.def.pages.push({
      id: uid("p"), name: "页面" + idx, refreshSec: 15, components: []
    });
    state.pageIndex = state.def.pages.length - 1;
    state.selected = {};
    pushHistory();
    renderAll();
    toast("已新增页面");
  }
  function deletePage(idx) {
    if (!state.def) return;
    if (state.def.pages.length <= 1) { toast("至少保留 1 页", true); return; }
    var p = state.def.pages[idx];
    confirmDialog("删除页面", "确认删除页面「" + (p ? p.name : "") + "」及其全部组件？", true)
      .then(function (ok) {
        if (!ok) return;
        state.def.pages.splice(idx, 1);
        if (state.pageIndex >= state.def.pages.length) state.pageIndex = state.def.pages.length - 1;
        if (state.pageIndex > idx) state.pageIndex -= 1;
        state.selected = {};
        pushHistory();
        renderAll();
      });
  }
  var pageDragIndex = -1;
  function onPageTabsClick(ev) {
    var x = closest(ev.target, ".sb-page-x");
    var tab = closest(ev.target, ".sb-page-tab");
    if (!tab) return;
    var idx = parseInt(tab.getAttribute("data-index"), 10);
    if (x) { ev.stopPropagation(); deletePage(idx); return; }
    switchPage(idx);
  }
  function onPageTabsDblClick(ev) {
    var name = closest(ev.target, ".sb-page-name");
    var tab = closest(ev.target, ".sb-page-tab");
    if (!name || !tab) return;
    var idx = parseInt(tab.getAttribute("data-index"), 10);
    var p = state.def.pages[idx];
    if (!p) return;
    var input = doc.createElement("input");
    input.value = p.name;
    name.parentNode.replaceChild(input, name);
    input.focus(); input.select();
    var done = false;
    var commit = function (ok) {
      if (done) return;
      done = true;
      var nv = trim(input.value) || p.name;
      if (ok && nv !== p.name) { p.name = nv; pushHistory(); }
      renderPageTabs();
      renderProps();
    };
    input.addEventListener("blur", function () { commit(true); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); commit(true); }
      else if (e.key === "Escape") { e.preventDefault(); commit(false); }
    });
  }
  function onPageTabsDragStart(ev) {
    var tab = closest(ev.target, ".sb-page-tab");
    if (!tab) return;
    pageDragIndex = parseInt(tab.getAttribute("data-index"), 10);
    try { ev.dataTransfer.effectAllowed = "move"; ev.dataTransfer.setData("text/plain", String(pageDragIndex)); } catch (e) { /* ignore */ }
  }
  function onPageTabsDragOver(ev) {
    var tab = closest(ev.target, ".sb-page-tab");
    if (!tab || pageDragIndex < 0) return;
    ev.preventDefault();
    each(qsa(".sb-page-tab.dragover", $("pageTabs")), function (n) { n.classList.remove("dragover"); });
    tab.classList.add("dragover");
  }
  function onPageTabsDrop(ev) {
    var tab = closest(ev.target, ".sb-page-tab");
    if (!tab || pageDragIndex < 0) return;
    ev.preventDefault();
    var to = parseInt(tab.getAttribute("data-index"), 10);
    var rect = tab.getBoundingClientRect();
    var after = ev.clientX > rect.left + rect.width / 2;
    if (to !== pageDragIndex) {
      var moved = state.def.pages.splice(pageDragIndex, 1)[0];
      if (pageDragIndex < to) to -= 1;
      if (after) to += 1;
      state.def.pages.splice(to, 0, moved);
      state.pageIndex = to;
      pushHistory();
      renderAll();
    }
    pageDragIndex = -1;
    each(qsa(".sb-page-tab.dragover", $("pageTabs")), function (n) { n.classList.remove("dragover"); });
  }

  /* ------------------------------------------------------------------ */
  /* 选择                                                               */
  /* ------------------------------------------------------------------ */
  function selectOnly(id) {
    state.selected = {};
    if (id) state.selected[id] = 1;
    refreshSelection();
  }
  function toggleSelect(id) {
    if (state.selected[id]) delete state.selected[id];
    else state.selected[id] = 1;
    refreshSelection();
  }
  function clearSelection() {
    state.selected = {};
    refreshSelection();
  }
  function selectAll() {
    var comps = componentsOfPage();
    state.selected = {};
    for (var i = 0; i < comps.length; i++) if (!comps[i].hidden) state.selected[comps[i].id] = 1;
    refreshSelection();
  }

  /* ------------------------------------------------------------------ */
  /* 组件默认创建                                                       */
  /* ------------------------------------------------------------------ */
  function defaultProps(type) {
    var meta = typeMeta(type);
    var out = {};
    for (var i = 0; i < meta.fields.length; i++) {
      var f = meta.fields[i];
      if (f["default"] !== undefined && f["default"] !== null && f["default"] !== "") out[f.key] = deepCopy(f["default"]);
    }
    return out;
  }
  function nextFreePosition(w, h) {
    var size = state.def.size;
    var comps = componentsOfPage();
    var startX = 24, startY = 72;
    for (var y = startY; y <= size.h - h; y += 24) {
      for (var x = startX; x <= size.w - w; x += 24) {
        var hit = false;
        for (var i = 0; i < comps.length; i++) {
          var c = comps[i];
          if (x < c.x + c.w && x + w > c.x && y < c.y + c.h && y + h > c.y) { hit = true; break; }
        }
        if (!hit) return { x: x, y: y };
      }
    }
    var n = comps.length;
    return {
      x: clamp(24 + (n % 6) * 24, 0, size.w - w),
      y: clamp(72 + (n % 8) * 24, 0, size.h - h)
    };
  }
  function addComponent(type, x, y) {
    if (!state.edit || !state.def) { toast("请先打开或新建看板", true); return; }
    var page = pageOf();
    if (!page) return;
    if (page.components.length >= 200) { toast("单页组件不能超过 200 个", true); return; }
    var meta = typeMeta(type);
    var w = meta.defaultSize.w, h = meta.defaultSize.h;
    var pos;
    if (x == null || y == null) {
      pos = nextFreePosition(w, h);
    } else {
      pos = { x: x - w / 2, y: y - h / 2 };
      if (state.snap) { pos.x = round8(pos.x); pos.y = round8(pos.y); }
    }
    pos.x = clamp(Math.round(pos.x), 0, Math.max(0, state.def.size.w - w));
    pos.y = clamp(Math.round(pos.y), 0, Math.max(0, state.def.size.h - h));
    var cat = sourceMeta(meta.source);
    var params = sourceDefaults(meta.source);
    var comp = {
      id: uid("c"), type: type, x: pos.x, y: pos.y, w: w, h: h, z: nextZ(),
      locked: false, hidden: false,
      style: {
        title: meta.title, showTitle: true, bg: "", color: "", accent: "",
        radius: 8, opacity: 1, fontSize: 14, padding: 12
      },
      props: defaultProps(type),
      data: {
        source: meta.source || "", params: params,
        transform: { sort: "none", limit: 0 }, "static": null
      },
      link: false, drill: null
    };
    if (comp.data.source) {
      var refresh = num(cat.refreshSec, 30);
      if (refresh) comp.data.refreshSec = refresh;
    }
    if (cat.needsSys && state.def.linkage && state.def.linkage.enabled) {
      comp.link = true;
      comp.data.params.sys = state.def.linkage.defaultSys || "";
    }
    page.components.push(comp);
    state.selected = {};
    state.selected[comp.id] = 1;
    pushHistory();
    renderAll();
    switchPropsTab("data");
    toast("已添加：" + meta.title);
  }
  function deleteSelected() {
    var comps = selectedComps();
    if (!comps.length) return;
    var page = pageOf();
    var ids = {};
    for (var i = 0; i < comps.length; i++) ids[comps[i].id] = 1;
    page.components = page.components.filter(function (c) { return !ids[c.id]; });
    state.selected = {};
    pushHistory();
    renderAll();
    toast("已删除 " + comps.length + " 个组件");
  }
  function copySelected() {
    var comps = selectedComps();
    if (!comps.length) return;
    state.copied = deepCopy(comps);
    toast("已复制 " + comps.length + " 个组件");
  }
  function pasteCopied() {
    if (!state.copied || !state.copied.length || !state.edit) return;
    var page = pageOf();
    if (!page) return;
    var newIds = {};
    var list = [];
    for (var i = 0; i < state.copied.length; i++) {
      var c = deepCopy(state.copied[i]);
      c.id = uid("c");
      c.x = clamp(c.x + 16, 0, Math.max(0, state.def.size.w - c.w));
      c.y = clamp(c.y + 16, 0, Math.max(0, state.def.size.h - c.h));
      c.z = nextZ() + i;
      list.push(c);
      newIds[c.id] = 1;
    }
    page.components = page.components.concat(list);
    state.selected = newIds;
    pushHistory();
    renderAll();
    toast("已粘贴 " + list.length + " 个组件");
  }
  function duplicateSelected() {
    var comps = selectedComps();
    if (!comps.length) return;
    var copied = deepCopy(comps);
    state.copied = copied;
    pasteCopied();
  }

  /* ------------------------------------------------------------------ */
  /* 对齐                                                               */
  /* ------------------------------------------------------------------ */
  function alignSelected(mode) {
    var comps = selectedComps();
    if (comps.length < 2) { toast("请至少选择 2 个组件", true); return; }
    var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (var i = 0; i < comps.length; i++) {
      minX = Math.min(minX, comps[i].x);
      minY = Math.min(minY, comps[i].y);
      maxX = Math.max(maxX, comps[i].x + comps[i].w);
      maxY = Math.max(maxY, comps[i].y + comps[i].h);
    }
    if (mode === "left") each(comps, function (c) { c.x = minX; });
    else if (mode === "right") each(comps, function (c) { c.x = maxX - c.w; });
    else if (mode === "hcenter") each(comps, function (c) { c.x = Math.round(minX + (maxX - minX - c.w) / 2); });
    else if (mode === "top") each(comps, function (c) { c.y = minY; });
    else if (mode === "bottom") each(comps, function (c) { c.y = maxY - c.h; });
    else if (mode === "vcenter") each(comps, function (c) { c.y = Math.round(minY + (maxY - minY - c.h) / 2); });
    else if (mode === "disth" || mode === "distv") {
      if (comps.length < 3) { toast("等距分布至少需要 3 个组件", true); return; }
      var horizontal = mode === "disth";
      comps.sort(function (a, b) { return horizontal ? a.x - b.x : a.y - b.y; });
      var total = 0;
      for (var j = 0; j < comps.length; j++) total += horizontal ? comps[j].w : comps[j].h;
      var from = horizontal ? minX : minY;
      var to = horizontal ? maxX : maxY;
      var gap = (to - from - total) / (comps.length - 1);
      var cursor = from;
      for (var k = 0; k < comps.length; k++) {
        if (horizontal) { comps[k].x = Math.round(cursor); cursor += comps[k].w + gap; }
        else { comps[k].y = Math.round(cursor); cursor += comps[k].h + gap; }
      }
    } else return;
    each(comps, clampComp);
    pushHistory();
    renderAll();
    toast("已对齐");
  }
  function clampComp(c) {
    var size = state.def.size;
    c.w = clamp(Math.round(c.w), MIN_W, size.w);
    c.h = clamp(Math.round(c.h), MIN_H, size.h);
    c.x = clamp(Math.round(c.x), 0, Math.max(0, size.w - c.w));
    c.y = clamp(Math.round(c.y), 0, Math.max(0, size.h - c.h));
    c.z = Math.max(0, Math.round(num(c.z, 1)));
  }

  /* ------------------------------------------------------------------ */
  /* 图层操作                                                           */
  /* ------------------------------------------------------------------ */
  function layerOp(op) {
    if (!state.edit) return;
    var comps = selectedComps();
    if (!comps.length) { toast("请先选择组件", true); return; }
    if (op === "delete") { deleteSelected(); return; }
    if (op === "lock") { each(comps, function (c) { c.locked = !c.locked; }); }
    else if (op === "hide") { each(comps, function (c) { c.hidden = !c.hidden; }); }
    else {
      var list = componentsOfPage().slice().sort(function (a, b) { return num(a.z, 0) - num(b.z, 0); });
      var sel = {};
      each(comps, function (c) { sel[c.id] = 1; });
      if (op === "top") {
        var picked = list.filter(function (c) { return sel[c.id]; });
        list = list.filter(function (c) { return !sel[c.id]; }).concat(picked);
      } else if (op === "bottom") {
        var picked2 = list.filter(function (c) { return sel[c.id]; });
        list = picked2.concat(list.filter(function (c) { return !sel[c.id]; }));
      } else if (op === "up") {
        for (var i = list.length - 2; i >= 0; i--) {
          if (sel[list[i].id] && !sel[list[i + 1].id]) {
            var tmp = list[i]; list[i] = list[i + 1]; list[i + 1] = tmp;
          }
        }
      } else if (op === "down") {
        for (var j = 1; j < list.length; j++) {
          if (sel[list[j].id] && !sel[list[j - 1].id]) {
            var tmp2 = list[j]; list[j] = list[j - 1]; list[j - 1] = tmp2;
          }
        }
      } else return;
      for (var k = 0; k < list.length; k++) list[k].z = k + 1;
    }
    pushHistory();
    renderCanvas();
    renderLayers();
    renderProps();
  }

  /* ------------------------------------------------------------------ */
  /* 拖动 / Resize / 框选 / 吸附                                        */
  /* ------------------------------------------------------------------ */
  function stagePoint(ev) {
    var stage = $("stage");
    var rect = stage.getBoundingClientRect();
    var size = state.def.size;
    var sx = rect.width / size.w || 1;
    var sy = rect.height / size.h || 1;
    return { x: (ev.clientX - rect.left) / sx, y: (ev.clientY - rect.top) / sy };
  }
  function visibleOthers(exclude) {
    var comps = componentsOfPage();
    var out = [];
    for (var i = 0; i < comps.length; i++) {
      if (comps[i].hidden || exclude[comps[i].id]) continue;
      out.push(comps[i]);
    }
    return out;
  }
  function snapAxis(primaryPos, primarySize, targets, doSnap) {
    var edges = [primaryPos, primaryPos + primarySize / 2, primaryPos + primarySize];
    var best = null;
    if (doSnap) {
      var th = 6;
      for (var i = 0; i < targets.length; i++) {
        for (var j = 0; j < edges.length; j++) {
          var d = targets[i] - edges[j];
          if (Math.abs(d) <= th && (!best || Math.abs(d) < Math.abs(best.delta))) {
            best = { delta: d, line: targets[i] };
          }
        }
      }
      var gridDelta = round8(primaryPos) - primaryPos;
      if (!best || Math.abs(gridDelta) < Math.abs(best.delta)) {
        best = { delta: gridDelta, line: null };
      }
    }
    return best || { delta: 0, line: null };
  }
  function snapMove(rect, others, doSnap) {
    var vTargets = [], hTargets = [];
    for (var i = 0; i < others.length; i++) {
      var c = others[i];
      vTargets.push(c.x, c.x + c.w / 2, c.x + c.w);
      hTargets.push(c.y, c.y + c.h / 2, c.y + c.h);
    }
    var sx = snapAxis(rect.x, rect.w, vTargets, doSnap);
    var sy = snapAxis(rect.y, rect.h, hTargets, doSnap);
    var guides = [];
    if (sx.line != null) guides.push({ axis: "v", pos: sx.line });
    if (sy.line != null) guides.push({ axis: "h", pos: sy.line });
    return { dx: sx.delta, dy: sy.delta, guides: guides };
  }
  function showGuides(guides) {
    var layer = $("stageGuides");
    if (!layer) return;
    layer.innerHTML = "";
    for (var i = 0; i < guides.length; i++) {
      var g = guides[i];
      var line = create("div", "sb-guide " + (g.axis === "v" ? "sb-guide-v" : "sb-guide-h"));
      if (g.axis === "v") line.style.left = g.pos + "px";
      else line.style.top = g.pos + "px";
      layer.appendChild(line);
    }
  }
  function hideGuides() {
    var layer = $("stageGuides");
    if (layer) layer.innerHTML = "";
  }
  function beginDocumentDrag() {
    doc.addEventListener("pointermove", onPointerMove, true);
    doc.addEventListener("pointerup", onPointerUp, true);
    doc.addEventListener("pointercancel", onPointerUp, true);
  }
  function endDocumentDrag() {
    doc.removeEventListener("pointermove", onPointerMove, true);
    doc.removeEventListener("pointerup", onPointerUp, true);
    doc.removeEventListener("pointercancel", onPointerUp, true);
  }
  function onStagePointerDown(ev) {
    if (!state.edit || !state.def) return;
    if (ev.button != null && ev.button !== 0) return;
    if (state.spaceDown) {
      ev.preventDefault();
      state.drag = {
        mode: "pan", clientX: ev.clientX, clientY: ev.clientY,
        left: $("viewport").scrollLeft, top: $("viewport").scrollTop
      };
      beginDocumentDrag();
      return;
    }
    var handle = closest(ev.target, ".sb-handle");
    var compNode = closest(ev.target, ".sb-comp");
    if (handle && compNode) {
      var rid = compNode.getAttribute("data-id");
      var rc = compById(rid);
      if (!rc || rc.locked) return;
      if (!state.selected[rid]) selectOnly(rid);
      ev.preventDefault();
      var hp = stagePoint(ev);
      state.drag = {
        mode: "resize", dir: handle.getAttribute("data-handle"), start: hp,
        item: { id: rc.id, x: rc.x, y: rc.y, w: rc.w, h: rc.h },
        moved: false
      };
      beginDocumentDrag();
      return;
    }
    if (compNode) {
      var id = compNode.getAttribute("data-id");
      var comp = compById(id);
      if (!comp) return;
      if (ev.shiftKey) toggleSelect(id);
      else if (!state.selected[id]) selectOnly(id);
      if (comp.locked) { refreshSelection(); return; }
      ev.preventDefault();
      var p = stagePoint(ev);
      var comps = selectedComps();
      if (!comps.length) selectOnly(id);
      comps = selectedComps();
      var items = [];
      for (var i = 0; i < comps.length; i++) {
        if (comps[i].locked) continue;
        items.push({ id: comps[i].id, x: comps[i].x, y: comps[i].y, w: comps[i].w, h: comps[i].h });
      }
      if (!items.length) return;
      state.drag = { mode: "move", start: p, items: items, moved: false, primary: id };
      beginDocumentDrag();
      return;
    }
    if (!ev.shiftKey) clearSelection();
    ev.preventDefault();
    var pt = stagePoint(ev);
    state.drag = { mode: "marquee", start: pt, current: pt, additive: !!ev.shiftKey, moved: false };
    var mq = $("stageMarquee");
    if (mq) {
      mq.hidden = false;
      mq.style.left = pt.x + "px"; mq.style.top = pt.y + "px";
      mq.style.width = "0px"; mq.style.height = "0px";
    }
    beginDocumentDrag();
  }
  function onPointerMove(ev) {
    var drag = state.drag;
    if (!drag || !state.def) return;
    if (drag.mode === "pan") {
      var vp = $("viewport");
      vp.scrollLeft = drag.left - (ev.clientX - drag.clientX);
      vp.scrollTop = drag.top - (ev.clientY - drag.clientY);
      drawRulers();
      return;
    }
    var pt = stagePoint(ev);
    if (drag.mode === "move") {
      var dx = pt.x - drag.start.x;
      var dy = pt.y - drag.start.y;
      if (Math.abs(dx) > 0.3 || Math.abs(dy) > 0.3) drag.moved = true;
      var primary = null;
      for (var i = 0; i < drag.items.length; i++) if (drag.items[i].id === drag.primary) primary = drag.items[i];
      if (!primary) primary = drag.items[0];
      var exclude = {};
      for (var m = 0; m < drag.items.length; m++) exclude[drag.items[m].id] = 1;
      var snapRes = snapMove(
        { x: primary.x + dx, y: primary.y + dy, w: primary.w, h: primary.h },
        visibleOthers(exclude), state.snap
      );
      var fdx = dx + snapRes.dx;
      var fdy = dy + snapRes.dy;
      // 保证所有选中组件仍在画布内
      for (var n = 0; n < drag.items.length; n++) {
        var it = drag.items[n];
        fdx = Math.min(fdx, state.def.size.w - (it.x + it.w));
        fdx = Math.max(fdx, -it.x);
        fdy = Math.min(fdy, state.def.size.h - (it.y + it.h));
        fdy = Math.max(fdy, -it.y);
      }
      for (var k = 0; k < drag.items.length; k++) {
        var item = drag.items[k];
        var comp = compById(item.id);
        if (!comp) continue;
        comp.x = Math.round(item.x + fdx);
        comp.y = Math.round(item.y + fdy);
        updateNodeRect(comp);
      }
      showGuides(snapRes.guides);
      return;
    }
    if (drag.mode === "resize") {
      var item2 = drag.item;
      var comp2 = compById(item2.id);
      if (!comp2) return;
      var dir = drag.dir;
      var left = item2.x, top = item2.y, right = item2.x + item2.w, bottom = item2.y + item2.h;
      var rdx = pt.x - drag.start.x;
      var rdy = pt.y - drag.start.y;
      if (Math.abs(rdx) > 0.3 || Math.abs(rdy) > 0.3) drag.moved = true;
      if (dir.indexOf("w") >= 0) left = clamp(item2.x + rdx, 0, right - MIN_W);
      if (dir.indexOf("e") >= 0) right = clamp(item2.x + item2.w + rdx, left + MIN_W, state.def.size.w);
      if (dir.indexOf("n") >= 0) top = clamp(item2.y + rdy, 0, bottom - MIN_H);
      if (dir.indexOf("s") >= 0) bottom = clamp(item2.y + item2.h + rdy, top + MIN_H, state.def.size.h);
      if (ev.shiftKey && dir.length === 2 && item2.w > 0 && item2.h > 0) {
        var ratio = item2.w / item2.h;
        var nw = right - left, nh = bottom - top;
        if (Math.abs(nw - item2.w) >= Math.abs(nh - item2.h)) nh = nw / ratio;
        else nw = nh * ratio;
        if (dir.indexOf("w") >= 0) left = right - nw;
        else right = left + nw;
        if (dir.indexOf("n") >= 0) top = bottom - nh;
        else bottom = top + nh;
        left = clamp(left, 0, state.def.size.w - MIN_W);
        top = clamp(top, 0, state.def.size.h - MIN_H);
        right = clamp(right, left + MIN_W, state.def.size.w);
        bottom = clamp(bottom, top + MIN_H, state.def.size.h);
      }
      var rect = {
        x: left, y: top, w: right - left, h: bottom - top
      };
      var others = visibleOthers((function () { var o = {}; o[item2.id] = 1; return o; })());
      var guides = resizeSnap(rect, dir, others);
      var size = state.def.size;
      comp2.x = clamp(Math.round(rect.x), 0, size.w - MIN_W);
      comp2.y = clamp(Math.round(rect.y), 0, size.h - MIN_H);
      comp2.w = clamp(Math.round(rect.w), MIN_W, size.w - comp2.x);
      comp2.h = clamp(Math.round(rect.h), MIN_H, size.h - comp2.y);
      updateNodeRect(comp2);
      showGuides(guides);
      return;
    }
    if (drag.mode === "marquee") {
      drag.current = pt;
      var x1 = Math.min(drag.start.x, pt.x), y1 = Math.min(drag.start.y, pt.y);
      var x2 = Math.max(drag.start.x, pt.x), y2 = Math.max(drag.start.y, pt.y);
      if (Math.abs(pt.x - drag.start.x) > 1 || Math.abs(pt.y - drag.start.y) > 1) drag.moved = true;
      var mq = $("stageMarquee");
      if (mq) {
        mq.hidden = false;
        mq.style.left = x1 + "px"; mq.style.top = y1 + "px";
        mq.style.width = (x2 - x1) + "px"; mq.style.height = (y2 - y1) + "px";
      }
    }
  }
  function resizeSnap(rect, dir, others) {
    if (!state.snap) return [];
    var th = 6;
    var vTargets = [], hTargets = [];
    for (var i = 0; i < others.length; i++) {
      vTargets.push(others[i].x, others[i].x + others[i].w / 2, others[i].x + others[i].w);
      hTargets.push(others[i].y, others[i].y + others[i].h / 2, others[i].y + others[i].h);
    }
    var guides = [];
    var snapEdge = function (value, targets, grid) {
      var best = { d: grid ? round8(value) - value : 0, t: null };
      for (var j = 0; j < targets.length; j++) {
        var d = targets[j] - value;
        if (Math.abs(d) <= th && Math.abs(d) < Math.abs(best.d)) best = { d: d, t: targets[j] };
      }
      return best;
    };
    if (dir.indexOf("w") >= 0) {
      var sL = snapEdge(rect.x, vTargets, true);
      rect.x += sL.d; rect.w -= sL.d;
      if (sL.t != null) guides.push({ axis: "v", pos: sL.t });
    }
    if (dir.indexOf("e") >= 0) {
      var sR = snapEdge(rect.x + rect.w, vTargets, true);
      rect.w += sR.d;
      if (sR.t != null) guides.push({ axis: "v", pos: sR.t });
    }
    if (dir.indexOf("n") >= 0) {
      var sT = snapEdge(rect.y, hTargets, true);
      rect.y += sT.d; rect.h -= sT.d;
      if (sT.t != null) guides.push({ axis: "h", pos: sT.t });
    }
    if (dir.indexOf("s") >= 0) {
      var sB = snapEdge(rect.y + rect.h, hTargets, true);
      rect.h += sB.d;
      if (sB.t != null) guides.push({ axis: "h", pos: sB.t });
    }
    rect.w = Math.max(MIN_W, rect.w);
    rect.h = Math.max(MIN_H, rect.h);
    return guides;
  }
  function onPointerUp() {
    var drag = state.drag;
    state.drag = null;
    endDocumentDrag();
    hideGuides();
    if (!drag) return;
    var mq = $("stageMarquee");
    if (mq) { mq.hidden = true; mq.style.width = "0px"; mq.style.height = "0px"; }
    if (drag.mode === "marquee") {
      if (drag.moved) {
        var x1 = Math.min(drag.start.x, drag.current.x), y1 = Math.min(drag.start.y, drag.current.y);
        var x2 = Math.max(drag.start.x, drag.current.x), y2 = Math.max(drag.start.y, drag.current.y);
        var comps = componentsOfPage();
        if (!drag.additive) state.selected = {};
        for (var i = 0; i < comps.length; i++) {
          var c = comps[i];
          if (c.hidden) continue;
          if (c.x < x2 && c.x + c.w > x1 && c.y < y2 && c.y + c.h > y1) state.selected[c.id] = 1;
        }
        refreshSelection();
      }
      return;
    }
    if (drag.mode === "pan") { drawRulers(); return; }
    if (!drag.moved) { if (drag.mode === "move") refreshSelection(); return; }
    if (drag.mode === "move" || drag.mode === "resize") {
      var compsSel = selectedComps();
      each(compsSel, clampComp);
      pushHistory();
      renderCanvas();
      renderLayers();
      renderProps();
      updateTopbar();
    }
  }

  /* ------------------------------------------------------------------ */
  /* 属性面板                                                           */
  /* ------------------------------------------------------------------ */
  function setVal(id, v) {
    var el = $(id);
    if (!el) return;
    if (el.type === "checkbox") el.checked = !!v;
    else el.value = (v == null ? "" : v);
  }
  function fillLinkDefault() {
    var sel = $("fLinkDefault");
    if (!sel) return;
    var cur = state.def && state.def.linkage ? state.def.linkage.defaultSys : "";
    sel.innerHTML = '<option value="">（点击表格选择）</option>';
    for (var i = 0; i < state.systems.length; i++) {
      var o = doc.createElement("option");
      o.value = state.systems[i];
      o.textContent = state.systems[i];
      sel.appendChild(o);
    }
    sel.value = cur || "";
  }
  function buildSourceOptions(select, value) {
    select.innerHTML = '<option value="">（无数据源 / 静态数据）</option>';
    var groups = {};
    var order = [];
    for (var i = 0; i < state.catalog.length; i++) {
      var s = state.catalog[i];
      var g = s.group || "其他";
      if (!groups[g]) { groups[g] = []; order.push(g); }
      groups[g].push(s);
    }
    for (var j = 0; j < order.length; j++) {
      var og = doc.createElement("optgroup");
      og.label = order[j];
      for (var k = 0; k < groups[order[j]].length; k++) {
        var src = groups[order[j]][k];
        var op = doc.createElement("option");
        op.value = src.key;
        op.textContent = src.title + (src.needsSys ? "（需系统）" : "");
        og.appendChild(op);
      }
      select.appendChild(og);
    }
    if (value && !state.catalogByKey[value]) {
      var extra = doc.createElement("option");
      extra.value = value;
      extra.textContent = value;
      select.appendChild(extra);
    }
    select.value = value || "";
  }
  function renderParamFields(comp) {
    var box = $("paramFields");
    if (!box) return;
    box.innerHTML = "";
    var cat = sourceMeta(comp.data.source);
    var schema = cat.paramSchema || {};
    var params = comp.data.params || {};
    var schemaKeys = {};
    var count = 0;
    for (var key in schema) {
      if (!Object.prototype.hasOwnProperty.call(schema, key)) continue;
      schemaKeys[key] = 1;
      box.appendChild(paramField(key, schema[key], params[key]));
      count += 1;
    }
    renderExtraParams(comp, schemaKeys);
    if (!count && !hasExtraParams(comp, schemaKeys)) {
      var hint = create("p", "sb-hint");
      hint.textContent = "该数据源无固定参数，可在下方添加附加参数。";
      box.appendChild(hint);
    }
  }
  function hasExtraParams(comp, schemaKeys) {
    var ps = comp.data.params || {};
    for (var k in ps) if (!schemaKeys[k]) return true;
    return false;
  }
  function paramField(key, spec, value) {
    spec = isObj(spec) ? spec : { type: spec };
    var wrap = create("div", "sb-field");
    var label = create("label");
    label.textContent = spec.title || key;
    wrap.appendChild(label);
    var type = spec.type || "string";
    var opts = spec["enum"] || spec.options;
    var el;
    if (type === "integer" || type === "number") {
      el = doc.createElement("input");
      el.type = "number";
      if (spec.minimum != null) el.min = spec.minimum;
      if (spec.maximum != null) el.max = spec.maximum;
    } else if (opts && isArray(opts)) {
      el = doc.createElement("select");
      var empty = doc.createElement("option");
      empty.value = ""; empty.textContent = "（默认）";
      el.appendChild(empty);
      for (var i = 0; i < opts.length; i++) {
        var o = doc.createElement("option");
        if (isObj(opts[i])) { o.value = opts[i].value; o.textContent = opts[i].label || opts[i].value; }
        else { o.value = opts[i]; o.textContent = opts[i]; }
        el.appendChild(o);
      }
    } else if (spec.dynamicEnum === "systems") {
      el = doc.createElement("select");
      var e2 = doc.createElement("option");
      e2.value = ""; e2.textContent = "（选择系统）";
      el.appendChild(e2);
      for (var j = 0; j < state.systems.length; j++) {
        var so = doc.createElement("option");
        so.value = state.systems[j]; so.textContent = state.systems[j];
        el.appendChild(so);
      }
      if (value && state.systems.indexOf(value) < 0) {
        var extraOpt = doc.createElement("option");
        extraOpt.value = value; extraOpt.textContent = value;
        el.appendChild(extraOpt);
      }
    } else {
      el = doc.createElement("input");
      el.type = "text";
    }
    el.setAttribute("data-param", key);
    if (el.type === "number") el.value = value == null ? "" : value;
    else el.value = value == null ? "" : String(value);
    wrap.appendChild(el);
    return wrap;
  }
  function renderExtraParams(comp, schemaKeys) {
    var box = $("extraParams");
    if (!box) return;
    box.innerHTML = "";
    var ps = comp.data.params || {};
    for (var k in ps) {
      if (!Object.prototype.hasOwnProperty.call(ps, k) || schemaKeys[k]) continue;
      box.appendChild(extraParamRow(k, ps[k]));
    }
  }
  function extraParamRow(key, value) {
    var row = create("div", "sb-extra-row");
    var ki = doc.createElement("input");
    ki.type = "text"; ki.value = key || ""; ki.placeholder = "参数名";
    ki.className = "sb-param-key";
    ki.setAttribute("data-old-key", key || "");
    var vi = doc.createElement("input");
    vi.type = "text"; vi.value = value == null ? "" : String(value); vi.placeholder = "值";
    vi.className = "sb-param-val";
    vi.setAttribute("data-key", key || "");
    var rm = doc.createElement("button");
    rm.type = "button"; rm.innerHTML = "×"; rm.setAttribute("data-remove-param", key || "");
    rm.title = "删除参数";
    row.appendChild(ki); row.appendChild(vi); row.appendChild(rm);
    return row;
  }
  function parseParamValue(v) {
    var s = trim(v);
    if (s === "") return "";
    if (/^-?\d+(\.\d+)?$/.test(s)) return Number(s);
    if (s === "true") return true;
    if (s === "false") return false;
    return s;
  }
  function syncThemePickers() {
    if (!state.def) return;
    var t = state.def.theme || {};
    var pairs = [["fThemeBg", "fThemeBgPick", "bg"], ["fThemePanel", "fThemePanelPick", "panel"],
      ["fThemeText", "fThemeTextPick", "text"], ["fThemeAccent", "fThemeAccentPick", "accent"]];
    for (var i = 0; i < pairs.length; i++) {
      var txt = $(pairs[i][0]), pick = $(pairs[i][1]);
      if (txt) txt.value = t[pairs[i][2]] || "";
      if (pick) pick.value = safeHex(t[pairs[i][2]], brand("brand") || "#888888");
    }
  }
  function renderProps() {
    var panel = $("propsPanel");
    if (!panel) return;
    var comps = selectedComps();
    var n = comps.length;
    panel.classList.toggle("no-sel", n === 0);
    panel.classList.toggle("multi", n > 1);
    var page = pageOf();
    var title = $("propsTitle"), sub = $("propsSub");
    if (!state.edit || !state.def) {
      title.textContent = "页面设置";
      sub.textContent = "未打开看板";
      updateSelCount();
      return;
    }
    if (n === 0) {
      title.textContent = "页面设置";
      sub.textContent = page ? (page.name + " · 第 " + (state.pageIndex + 1) + " 页") : "";
      setVal("fPageName", page ? page.name : "");
      setVal("fPageRefresh", page ? page.refreshSec : 15);
      setVal("fLinkEnabled", state.def.linkage.enabled);
      fillLinkDefault();
      syncThemePickers();
    } else if (n === 1) {
      var c = comps[0];
      var meta = typeMeta(c.type);
      title.textContent = (c.style && c.style.title) || meta.title;
      sub.textContent = c.type + " · " + Math.round(c.w) + "×" + Math.round(c.h);
      fillCompFields(c);
    } else {
      title.textContent = "已选 " + n + " 个组件";
      sub.textContent = "使用对齐 / 图层批量操作";
      var first = comps[0];
      if (first) fillCompFields(first);
    }
    updateSelCount();
  }
  function fillCompFields(c) {
    var src = $("fSource");
    if (src) buildSourceOptions(src, c.data.source || "");
    renderParamFields(c);
    setVal("fRefreshSec", c.data.refreshSec == null ? "" : c.data.refreshSec);
    setVal("fSort", (c.data.transform && c.data.transform.sort) || "none");
    setVal("fLimit", c.data.transform ? c.data.transform.limit : 0);
    setVal("fStatic", c.data["static"] == null ? "" : JSON.stringify(c.data["static"], null, 2));
    var cat = sourceMeta(c.data.source);
    var linkRow = $("fLink").parentNode;
    linkRow.style.display = cat.needsSys ? "" : "none";
    setVal("fLink", c.link);
    setVal("fDrillModule", c.drill ? c.drill.module : "");
    setVal("fDrillSub", c.drill ? c.drill.sub : "");
    setVal("fDrillParams", c.drill && c.drill.params ? JSON.stringify(c.drill.params) : "");
    setVal("fTitle", c.style.title || "");
    setVal("fShowTitle", c.style.showTitle !== false);
    setVal("fBg", c.style.bg || "");
    setVal("fColor", c.style.color || "");
    setVal("fAccent", c.style.accent || "");
    var bgPick = $("fBgPick"); if (bgPick) bgPick.value = safeHex(c.style.bg, "#000000");
    var cPick = $("fColorPick"); if (cPick) cPick.value = safeHex(c.style.color, "#000000");
    var aPick = $("fAccentPick"); if (aPick) aPick.value = safeHex(c.style.accent, brand("brand") || "#888888");
    setVal("fRadius", num(c.style.radius, 8));
    setVal("fFontSize", num(c.style.fontSize, 14));
    setVal("fPadding", num(c.style.padding, 12));
    var op = clamp(num(c.style.opacity, 1), 0.1, 1);
    setVal("fOpacity", op);
    var opv = $("opacityVal"); if (opv) opv.textContent = String(op);
    setVal("fX", c.x); setVal("fY", c.y); setVal("fW", c.w); setVal("fH", c.h); setVal("fZ", c.z);
    setVal("fLocked", c.locked);
    setVal("fHidden", c.hidden);
    each(qsa(".sb-field", $("propsData")), function (el) { el.classList.remove("sb-error"); });
  }
  function setPath(root, path, value) {
    var parts = path.split(".");
    var cur = root;
    for (var i = 0; i < parts.length - 1; i++) {
      if (!isObj(cur[parts[i]])) cur[parts[i]] = {};
      cur = cur[parts[i]];
    }
    cur[parts[parts.length - 1]] = value;
  }
  function markError(el, isErr) {
    if (!el) return;
    el.classList.toggle("sb-error", !!isErr);
  }
  function afterMutation(render) {
    pushHistory();
    if (render !== false) renderCanvas();
    renderLayers();
    renderPageTabs();
    renderProps();
    updateTopbar();
  }
  function onPropChange(ev) {
    var t = ev.target;
    if (!state.edit || !state.def) return;
    if (t.hasAttribute("data-page-prop")) {
      var page = pageOf();
      if (!page) return;
      var pp = t.getAttribute("data-page-prop");
      if (pp === "refreshSec") page.refreshSec = clamp(Math.round(num(t.value, 15)), 0, 3600);
      else page.name = trim(t.value) || page.name;
      pushHistory();
      renderPageTabs();
      renderProps();
      updateTopbar();
      return;
    }
    if (t.hasAttribute("data-theme-key") || t.hasAttribute("data-theme-pick")) {
      var tk = t.getAttribute("data-theme-key") || t.getAttribute("data-theme-pick");
      state.def.theme[tk] = trim(t.value);
      pushHistory();
      renderCanvas();
      renderProps();
      return;
    }
    if (t.hasAttribute("data-linkage")) {
      var lk = t.getAttribute("data-linkage");
      if (lk === "enabled") state.def.linkage.enabled = !!t.checked;
      else state.def.linkage.defaultSys = t.value;
      pushHistory();
      renderCanvas();
      renderProps();
      return;
    }
    var comps = selectedComps();
    if (!comps.length) return;
    if (t.hasAttribute("data-prop-json")) {
      var pathJson = t.getAttribute("data-prop-json");
      var val = null;
      if (trim(t.value)) {
        try { val = JSON.parse(t.value); markError(t, false); }
        catch (e) { markError(t, true); toast("JSON 格式不合法", true); return; }
      }
      each(comps, function (c) { setPath(c, pathJson, val); });
      afterMutation();
      return;
    }
    if (t.hasAttribute("data-drill")) {
      var field = t.getAttribute("data-drill");
      each(comps, function (c) {
        if (!c.drill) c.drill = { module: "", sub: "", params: {} };
        c.drill[field] = trim(t.value);
        if (!c.drill.module && !c.drill.sub) c.drill = null;
      });
      afterMutation();
      return;
    }
    if (t.hasAttribute("data-drill-json")) {
      var params = {};
      if (trim(t.value)) {
        try { params = JSON.parse(t.value); markError(t, false); }
        catch (e2) { markError(t, true); toast("下钻参数必须是 JSON 对象", true); return; }
        if (!isObj(params)) { markError(t, true); toast("下钻参数必须是 JSON 对象", true); return; }
      }
      each(comps, function (c) {
        if (!c.drill) c.drill = { module: "", sub: "", params: {} };
        c.drill.params = params;
      });
      afterMutation();
      return;
    }
    if (t.hasAttribute("data-param")) {
      var pkey = t.getAttribute("data-param");
      var pval = t.type === "number" ? (trim(t.value) === "" ? "" : num(t.value, 0)) : t.value;
      each(comps, function (c) {
        if (!isObj(c.data.params)) c.data.params = {};
        if (pval === "") delete c.data.params[pkey];
        else c.data.params[pkey] = pval;
      });
      afterMutation();
      return;
    }
    if (t.hasAttribute("data-pick")) {
      each(comps, function (c) { setPath(c, t.getAttribute("data-pick"), t.value); });
      afterMutation();
      return;
    }
    if (t.hasAttribute("data-prop")) {
      var path = t.getAttribute("data-prop");
      var raw;
      if (t.type === "checkbox") raw = !!t.checked;
      else if (t.type === "number" || t.type === "range") {
        if (path === "data.refreshSec" && trim(t.value) === "") raw = null;
        else raw = num(t.value, 0);
      } else raw = t.value;
      if (path === "data.source") {
        each(comps, function (c) {
          c.data.source = raw;
          c.data.params = sourceDefaults(raw);
          if (!sourceMeta(raw).needsSys) c.link = false;
        });
      } else if (path === "data.refreshSec") {
        each(comps, function (c) {
          if (raw == null) delete c.data.refreshSec;
          else c.data.refreshSec = clamp(Math.round(raw), 0, 3600);
        });
      } else if (path === "x" || path === "y" || path === "w" || path === "h" || path === "z") {
        each(comps, function (c) { c[path] = raw; clampComp(c); });
      } else {
        each(comps, function (c) { setPath(c, path, raw); });
      }
      afterMutation();
      return;
    }
  }
  function onPropsClick(ev) {
    var add = ev.target;
    if (add.id === "addParamBtn") {
      var comps = selectedComps();
      if (!comps.length) return;
      var box = $("extraParams");
      var row = extraParamRow("", "");
      box.appendChild(row);
      var first = row.querySelector(".sb-param-key");
      if (first) first.focus();
      return;
    }
    var rm = closest(ev.target, "[data-remove-param]");
    if (rm) {
      var key = rm.getAttribute("data-remove-param");
      var comps2 = selectedComps();
      each(comps2, function (c) { if (c.data.params) delete c.data.params[key]; });
      afterMutation();
      return;
    }
  }
  function onExtraParamChange(ev) {
    var t = ev.target;
    if (!t.classList || !state.edit) return;
    var comps = selectedComps();
    if (!comps.length) return;
    if (t.classList.contains("sb-param-key")) {
      var oldKey = t.getAttribute("data-old-key") || "";
      var newKey = trim(t.value);
      if (!newKey) return;
      each(comps, function (c) {
        var ps = c.data.params || {};
        var v = ps[oldKey];
        if (oldKey && Object.prototype.hasOwnProperty.call(ps, oldKey)) delete ps[oldKey];
        else v = "";
        ps[newKey] = v;
      });
      afterMutation();
      return;
    }
    if (t.classList.contains("sb-param-val")) {
      var key2 = t.getAttribute("data-key");
      if (!key2) {
        var row = closest(t, ".sb-extra-row");
        var ki = row ? row.querySelector(".sb-param-key") : null;
        key2 = ki ? trim(ki.value) : "";
        if (key2) t.setAttribute("data-key", key2);
      }
      if (!key2) return;
      var v2 = parseParamValue(t.value);
      each(comps, function (c) {
        if (!isObj(c.data.params)) c.data.params = {};
        c.data.params[key2] = v2;
      });
      afterMutation();
    }
  }
  function onPropsInput(ev) {
    if (ev.target.id === "fOpacity") {
      $("opacityVal").textContent = ev.target.value;
    }
  }

  /* ------------------------------------------------------------------ */
  /* 保存 / 发布 / 预览                                                 */
  /* ------------------------------------------------------------------ */
  function saveDraft(silent) {
    if (!state.edit || !state.def) return Promise.resolve(false);
    if (state.saving && state.savePromise) return state.savePromise;
    var name = trim($("dsName").value) || state.def.name || "未命名大屏";
    state.def.name = name;
    if (state.current) state.current.name = name;
    state.saving = true;
    updateTopbar();
    var p = postJSON("/api/dashboards/" + encodeURIComponent(state.current.id), {
      name: name, definition: state.def
    }).then(function () {
      state.savedSnapshot = JSON.stringify(state.def);
      state.saving = false;
      state.savePromise = null;
      loadBoards();
      updateTopbar();
      if (!silent) toast("已保存");
      return true;
    }, function (err) {
      state.saving = false;
      state.savePromise = null;
      updateTopbar();
      toast("保存失败：" + apiErrText(err), true);
      throw err;
    });
    state.savePromise = p;
    return p;
  }
  function publish() {
    if (!state.edit || !state.def || state.publishing) return;
    state.publishing = true;
    updateTopbar();
    saveDraft(true).then(function (ok) {
      if (!ok) return null;
      return postJSON("/api/dashboards/" + encodeURIComponent(state.current.id) + "/publish", {});
    }).then(function (r) {
      if (r === null) return;
      state.current.status = "published";
      state.publishing = false;
      updateTopbar();
      loadBoards();
      toast("已发布，可在预览或 screen-view 查看");
    }).catch(function (err) {
      state.publishing = false;
      updateTopbar();
      toast("发布失败：" + apiErrText(err), true);
    });
  }
  function unpublishCurrent() {
    if (!state.edit || !state.current) return;
    postJSON("/api/dashboards/" + encodeURIComponent(state.current.id) + "/unpublish", {})
      .then(function () {
        state.current.status = "draft";
        updateTopbar();
        loadBoards();
        toast("已取消发布");
      }).catch(function (err) { toast("操作失败：" + apiErrText(err), true); });
  }
  function openPreview() {
    if (!state.edit || !state.def) return;
    state.previewPage = state.pageIndex;
    $("previewOverlay").hidden = false;
    renderPreview();
  }
  function closePreview() {
    $("previewOverlay").hidden = true;
    cleanupRendered($("previewStage"));
    $("previewStage").innerHTML = "";
  }
  function renderPreview() {
    if (!state.def) return;
    var page = state.def.pages[state.previewPage] || state.def.pages[0];
    if (!page) return;
    state.previewPage = state.def.pages.indexOf(page);
    var stage = $("previewStage");
    $("previewTitle").textContent = (state.def.name || "未命名大屏") +
      " · " + page.name + (state.current && state.current.status === "published" ? "（已发布）" : "（草稿）");
    var tabs = $("previewTabs");
    tabs.innerHTML = "";
    for (var i = 0; i < state.def.pages.length; i++) {
      var b = doc.createElement("button");
      b.type = "button";
      b.textContent = state.def.pages[i].name;
      b.setAttribute("data-page", i);
      b.className = i === state.previewPage ? "on" : "";
      tabs.appendChild(b);
    }
    cleanupRendered(stage);
    paintTheme(stage);
    stage.innerHTML = "";
    stage.style.position = "absolute";
    if (typeof SC.renderPage === "function") {
      var ctx = {
        edit: false, designer: false, preview: true,
        page: page, definition: state.def, theme: state.def.theme,
        size: state.def.size, scale: 1, api: request,
        setState: function () {}, onLink: function () {}
      };
      try {
        var rendered = SC.renderPage(stage, page, ctx);
        if (rendered && typeof rendered.then === "function") {
          rendered.catch(function () {
            stage.innerHTML = "";
            renderPreviewFallback(stage, page);
            fitPreview();
          });
        }
      } catch (e) {
        stage.innerHTML = "";
        renderPreviewFallback(stage, page);
      }
    } else {
      renderPreviewFallback(stage, page);
    }
    fitPreview();
    setTimeout(fitPreview, 80);
  }
  function renderPreviewFallback(stage, page) {
    var seqNo = state.renderSeq;
    for (var i = 0; i < page.components.length; i++) {
      var comp = page.components[i];
      if (comp.hidden) continue;
      var built = componentNode(comp);
      built.node.removeChild(built.selbox);
      built.node.removeChild(built.shield);
      stage.appendChild(built.node);
      renderCompBody(built.body, comp, true);
    }
    state.renderSeq = seqNo;
  }
  function fitPreview() {
    if ($("previewOverlay").hidden || !state.def) return;
    var host = $("previewHost");
    var stage = $("previewStage");
    var size = state.def.size;
    var availW = Math.max(120, host.clientWidth - 48);
    var availH = Math.max(120, host.clientHeight - 48);
    var s = Math.min(availW / size.w, availH / size.h, 1);
    s = clamp(s, 0.1, 1);
    stage.style.left = "50%";
    stage.style.top = "50%";
    stage.style.transformOrigin = "center center";
    stage.style.transform = "translate(-50%,-50%) scale(" + s + ")";
    stage.setAttribute("data-scale", String(s));
    redrawRendered(stage, s);
  }
  function previewOpenExternal() {
    if (!state.edit || !state.current) return;
    var pageIndex = state.previewPage;
    saveDraft(true).then(function () {
      global.open("/screen-view?id=" + encodeURIComponent(state.current.id) +
        "&page=" + (pageIndex + 1), "_blank");
    }).catch(function () { /* 保存失败已 toast */ });
  }

  /* ------------------------------------------------------------------ */
  /* 顶栏状态                                                           */
  /* ------------------------------------------------------------------ */
  function updateTopbar() {
    var can = state.edit && !!state.def && !state.saving;
    $("saveBtn").disabled = !can;
    $("publishBtn").disabled = !can || state.publishing;
    $("previewBtn").disabled = !state.edit || !state.def;
    $("undoBtn").disabled = !state.edit || state.history.length < 2;
    $("redoBtn").disabled = !state.edit || !state.redo.length;
    $("addPageBtn").disabled = !state.edit || !state.def || state.def.pages.length >= MAX_PAGES;
    $("dsName").disabled = !state.edit;
    var status = $("dashStatus");
    if (!state.edit) status.textContent = "未选择";
    else status.textContent = state.current && state.current.status === "published" ? "已发布" : "草稿";
    status.className = "sb-badge" + (state.edit ? (state.current && state.current.status === "published" ? " pub" : " draft") : "");
    if (state.edit && state.def) {
      if (doc.activeElement !== $("dsName")) $("dsName").value = state.def.name || "";
      var dirty = isDirty();
      doc.title = (dirty ? "● " : "") + (state.def.name || "未命名大屏") + " · 大屏设计器";
    } else {
      doc.title = "大屏设计器 · 智能运维监控平台";
    }
    updateSelCount();
  }

  /* ------------------------------------------------------------------ */
  /* 快捷键                                                             */
  /* ------------------------------------------------------------------ */
  function onKeyDown(ev) {
    if (ev.key === "Escape") {
      if (!$("sbModal").hidden) { closeModal(null); ev.preventDefault(); return; }
      if (!$("previewOverlay").hidden) { closePreview(); ev.preventDefault(); return; }
    }
    if (ev.key === " " && !isTyping(ev.target)) {
      state.spaceDown = true;
      if (state.edit) ev.preventDefault();
      return;
    }
    if (!state.edit) return;
    var mod = ev.ctrlKey || ev.metaKey;
    var key = (ev.key || "").toLowerCase();
    if (mod) {
      if (key === "s") { ev.preventDefault(); saveDraft(false); return; }
      if (key === "z") { ev.preventDefault(); if (ev.shiftKey) redo(); else undo(); return; }
      if (key === "y") { ev.preventDefault(); redo(); return; }
      if (isTyping(ev.target)) return;
      if (key === "c") { ev.preventDefault(); copySelected(); return; }
      if (key === "v") { ev.preventDefault(); pasteCopied(); return; }
      if (key === "d") { ev.preventDefault(); duplicateSelected(); return; }
      if (key === "a") { ev.preventDefault(); selectAll(); return; }
      return;
    }
    if (isTyping(ev.target)) return;
    if (ev.key === "Delete" || ev.key === "Backspace") {
      ev.preventDefault();
      deleteSelected();
      return;
    }
    if (ev.key === "Escape") { clearSelection(); return; }
    var step = ev.shiftKey ? 10 : 1;
    var dx = 0, dy = 0;
    if (ev.key === "ArrowLeft") dx = -step;
    else if (ev.key === "ArrowRight") dx = step;
    else if (ev.key === "ArrowUp") dy = -step;
    else if (ev.key === "ArrowDown") dy = step;
    else return;
    var comps = selectedComps();
    if (!comps.length) return;
    ev.preventDefault();
    each(comps, function (c) { c.x += dx; c.y += dy; clampComp(c); });
    pushHistory();
    renderCanvas();
    renderProps();
    updateTopbar();
  }
  function onKeyUp(ev) {
    if (ev.key === " ") state.spaceDown = false;
  }

  /* ------------------------------------------------------------------ */
  /* 事件绑定 / 初始化                                                  */
  /* ------------------------------------------------------------------ */
  function bindEvents() {
    $("backBtn").addEventListener("click", exitEdit);
    $("saveBtn").addEventListener("click", function () {
      saveDraft(false).catch(function () { /* toast 已提示 */ });
    });
    $("publishBtn").addEventListener("click", publish);
    $("previewBtn").addEventListener("click", openPreview);
    $("undoBtn").addEventListener("click", undo);
    $("redoBtn").addEventListener("click", redo);
    $("addPageBtn").addEventListener("click", addPage);
    $("createBtn").addEventListener("click", function () {
      createDashboard($("newName").value);
      $("newName").value = "";
    });
    $("emptyCreateBtn").addEventListener("click", function () {
      promptDialog("新建空白看板", "输入看板名称，稍后也可在设计器顶栏修改。", "看板_" + nowLabel(), "看板名称")
        .then(function (name) { if (name) createDashboard(name); });
    });
    $("emptyTplBtn").addEventListener("click", function () {
      switchLeftTab("boards");
      loadTemplates();
      var box = $("tplList");
      if (box) box.scrollIntoView({ block: "start" });
    });
    $("refreshTplBtn").addEventListener("click", loadTemplates);
    $("dsName").addEventListener("change", function () {
      if (!state.edit || !state.def) return;
      state.def.name = trim($("dsName").value) || state.def.name;
      pushHistory();
      updateTopbar();
    });

    each(qsa("#zoomGroup button"), function (b) {
      b.addEventListener("click", function () { applyZoom(b.getAttribute("data-zoom")); });
    });
    each(qsa("#leftTabs button"), function (b) {
      b.addEventListener("click", function () { switchLeftTab(b.getAttribute("data-pane")); });
    });
    each(qsa("#propsTabs button"), function (b) {
      b.addEventListener("click", function () { switchPropsTab(b.getAttribute("data-view")); });
    });
    $("snapToggle").addEventListener("change", function () {
      state.snap = !!this.checked;
    });
    $("gridToggle").addEventListener("change", function () {
      state.grid = !!this.checked;
      $("stage").classList.toggle("sb-grid-on", state.grid);
    });

    $("paletteSearch").addEventListener("input", renderPalette);
    $("palette").addEventListener("dblclick", function (ev) {
      var card = closest(ev.target, ".sb-card");
      if (card) addComponent(card.getAttribute("data-type"));
    });
    $("palette").addEventListener("dragstart", function (ev) {
      var card = closest(ev.target, ".sb-card");
      if (!card) return;
      try {
        ev.dataTransfer.effectAllowed = "copy";
        ev.dataTransfer.setData("text/plain", card.getAttribute("data-type"));
        ev.dataTransfer.setData("application/x-screen-type", card.getAttribute("data-type"));
      } catch (e) { /* ignore */ }
    });
    var stageEl = $("stage");
    stageEl.addEventListener("dragover", function (ev) {
      ev.preventDefault();
      try { ev.dataTransfer.dropEffect = "copy"; } catch (e) { /* ignore */ }
    });
    stageEl.addEventListener("drop", function (ev) {
      ev.preventDefault();
      var type = "";
      try {
        type = ev.dataTransfer.getData("application/x-screen-type") || ev.dataTransfer.getData("text/plain");
      } catch (e) { type = ""; }
      if (!type) return;
      var pt = stagePoint(ev);
      addComponent(type, pt.x, pt.y);
    });
    stageEl.addEventListener("pointerdown", onStagePointerDown);
    $("viewport").addEventListener("scroll", function () {
      if (global.requestAnimationFrame) global.requestAnimationFrame(drawRulers);
      else drawRulers();
    });
    $("viewport").addEventListener("wheel", function (ev) {
      if (!(ev.ctrlKey || ev.metaKey) || !state.edit) return;
      ev.preventDefault();
      var pct = Math.round(state.scale * 100);
      pct += ev.deltaY < 0 ? 10 : -10;
      pct = clamp(pct, 25, 200);
      applyZoom(String(pct));
    }, { passive: false });

    $("dashList").addEventListener("click", onBoardAction);
    $("tplList").addEventListener("click", function (ev) {
      var b = closest(ev.target, "button[data-clone]");
      if (b) cloneTemplate(b.getAttribute("data-clone"));
    });
    $("layerPanel").addEventListener("click", onLayerClick);
    $("layerPanel").addEventListener("dragstart", onLayerDragStart);
    $("layerPanel").addEventListener("dragover", onLayerDragOver);
    $("layerPanel").addEventListener("drop", onLayerDrop);
    each(qsa("[data-layer-op]"), function (b) {
      b.addEventListener("click", function () { layerOp(b.getAttribute("data-layer-op")); });
    });
    each(qsa("[data-align]"), function (b) {
      b.addEventListener("click", function () { alignSelected(b.getAttribute("data-align")); });
    });

    $("pageTabs").addEventListener("click", onPageTabsClick);
    $("pageTabs").addEventListener("dblclick", onPageTabsDblClick);
    $("pageTabs").addEventListener("dragstart", onPageTabsDragStart);
    $("pageTabs").addEventListener("dragover", onPageTabsDragOver);
    $("pageTabs").addEventListener("drop", onPageTabsDrop);

    var props = $("propsPanel");
    props.addEventListener("change", onPropChange);
    props.addEventListener("input", onPropsInput);
    props.addEventListener("click", onPropsClick);
    $("extraParams").addEventListener("change", onExtraParamChange);
    $("paramFields").addEventListener("change", onExtraParamChange);
    $("fOpacity").addEventListener("input", onPropsInput);

    $("modalOk").addEventListener("click", function () {
      var cfgInput = !$("mInputRow").hidden;
      var cfgSelect = !$("mSelectRow").hidden;
      if (!cfgInput && !cfgSelect) { closeModal(true); return; }
      closeModal({
        value: $("mInput").value,
        select: $("mSelect").value
      });
    });
    $("modalCancel").addEventListener("click", function () { closeModal(null); });
    $("sbModal").addEventListener("click", function (ev) {
      if (ev.target === $("sbModal")) closeModal(null);
    });
    $("mInput").addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); $("modalOk").click(); }
    });

    $("previewCloseBtn").addEventListener("click", closePreview);
    $("previewOpenBtn").addEventListener("click", previewOpenExternal);
    $("previewTabs").addEventListener("click", function (ev) {
      var b = closest(ev.target, "button[data-page]");
      if (!b) return;
      state.previewPage = parseInt(b.getAttribute("data-page"), 10) || 0;
      renderPreview();
    });
    $("previewOverlay").addEventListener("click", function (ev) {
      if (ev.target === $("previewOverlay")) closePreview();
    });

    doc.addEventListener("keydown", onKeyDown);
    doc.addEventListener("keyup", onKeyUp);
    var resizeTimer = null;
    global.addEventListener("resize", function () {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () {
        if (!state.edit) return;
        if (state.zoomMode === "fit") applyZoom("fit");
        else refreshScaleMetrics();
        if (!$("previewOverlay").hidden) fitPreview();
      }, 120);
    });
    global.addEventListener("beforeunload", function (ev) {
      if (state.edit && isDirty()) {
        ev.preventDefault();
        ev.returnValue = "";
        return "";
      }
    });
  }

  function renderPalette() {
    var box = $("palette");
    if (!box) return;
    var q = trim($("paletteSearch").value).toLowerCase();
    var groups = {};
    var order = [];
    for (var i = 0; i < PALETTE_TYPES.length; i++) {
      var type = PALETTE_TYPES[i];
      if (!TYPE_FALLBACK[type]) continue;
      var meta = typeMeta(type);
      if (q && type.toLowerCase().indexOf(q) < 0 && meta.title.toLowerCase().indexOf(q) < 0) continue;
      if (!groups[meta.group]) { groups[meta.group] = []; order.push(meta.group); }
      groups[meta.group].push({ type: type, meta: meta });
    }
    box.innerHTML = "";
    if (!order.length) {
      box.innerHTML = '<div class="sb-hint">没有匹配的组件</div>';
      return;
    }
    for (var j = 0; j < order.length; j++) {
      var sec = create("div", "sb-pal-group");
      var h = doc.createElement("h4");
      h.textContent = order[j];
      sec.appendChild(h);
      var grid = create("div", "sb-pal-grid");
      for (var k = 0; k < groups[order[j]].length; k++) {
        var item = groups[order[j]][k];
        var card = create("div", "sb-card");
        card.setAttribute("draggable", "true");
        card.setAttribute("data-type", item.type);
        card.title = item.meta.title + "（拖入画布或双击添加）";
        var icon = global.DS && global.DS.icon ? global.DS.icon(item.meta.icon || "chart", 15) : "";
        card.innerHTML = '<span class="sb-card-ico">' + icon + "</span>" +
          '<span class="sb-card-txt"><strong>' + esc(item.meta.title) +
          "</strong><span>" + esc(item.type) + "</span></span>";
        grid.appendChild(card);
      }
      sec.appendChild(grid);
      box.appendChild(sec);
    }
  }

  function init() {
    hydrateIcons();
    setCatalog(fallbackCatalog());
    renderPalette();
    bindEvents();
    loadSources().then(function () {
      setCatalog(state.catalog);
      if (state.edit) renderProps();
    });
    loadSystems();
    loadBoards();
    loadTemplates();
    renderPageTabs();
    renderLayers();
    updateTopbar();
    var tab = queryParam("tab");
    if (tab === "templates" || tab === "boards") switchLeftTab("boards");
    var id = queryParam("id");
    if (id) openDashboard(id);
  }

  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
  else init();
})(window);
