/* 大屏共享模块（R5）：设计器(screen-builder) 与展示端(screen-view / dashboard-view) 共用。
   - v1 兼容：SOURCES / normPanel / normalizeDefinition / buildDefinition / renderPanel / renderBoard；
   - v2 引擎：RENDERERS[type](ctx) 注册表、TYPE_META、renderPage、applyStageScale、
     loadComponentData 数据适配、scheduleRefresh 中央调度、DS 三态与表格行联动。
   纯原生 JS，无构建、无第三方图表依赖；品牌色一律经 ds-tokens.js（--ds-*）或页面主题变量（--bs-*）消费。 */
(function (global) {
  "use strict";

  var doc = global.document;

  /* R4.1：品牌色经 ds-tokens.js 统一消费；缺脚本时使用中性兜底色板，不写死品牌绿 */
  var SEQ_FALLBACK = ["#5B8C9E", "#7FA88F", "#8FA9C4", "#C9A46B", "#B58AA5",
    "#7FB3A8", "#A6A58A", "#8C8FB3", "#B38C8C", "#7E8C99"];
  var BRAND = (global.DS && global.DS.get("brand")) || "";
  var BRAND2 = (global.DS && global.DS.get("brand-2")) || "";
  var PALETTE = (global.DS && global.DS.palette) ? global.DS.palette() : SEQ_FALLBACK.slice();
  if (!BRAND) BRAND = PALETTE[0] || SEQ_FALLBACK[0];
  if (!BRAND2) BRAND2 = PALETTE[1] || BRAND;
  var GREEN = BRAND;

  /* 主题色可能在页面运行中由 DS.setBrand 变更：每次渲染前刷新一次 */
  function refreshBrand() {
    if (!global.DS) return;
    var b = global.DS.get("brand"), b2 = global.DS.get("brand-2");
    if (b) { BRAND = b; GREEN = b; }
    if (b2) BRAND2 = b2;
    if (global.DS.palette) {
      var p = global.DS.palette();
      if (p && p.length) PALETTE = p;
    }
  }

  function _rgba(color, a) {
    var h = String(color || "").trim();
    var m = h.match(/^rgba?\(([^)]+)\)$/i);
    if (m) {
      var p = m[1].split(",");
      return "rgba(" + (p[0] || 0) + "," + (p[1] || 0) + "," + (p[2] || 0) + "," + a + ")";
    }
    h = h.replace("#", "");
    if (!/^[0-9a-f]{6}$/i.test(h)) return color;
    var n = parseInt(h, 16);
    return "rgba(" + (n >> 16 & 255) + "," + (n >> 8 & 255) + "," + (n & 255) + "," + a + ")";
  }

  /* ---------------- 内联样式：设计器下钻按钮 + v2 组件外壳 ---------------- */
  function _injectStyles() {
    if (!doc.getElementById("sc-drill-style")) {
      var st = doc.createElement("style");
      st.id = "sc-drill-style";
      st.textContent = ".panel-drill{cursor:pointer;border:1px solid color-mix(in srgb, var(--ds-brand-2) 45%, transparent);" +
        "background:color-mix(in srgb, var(--ds-brand) 14%, transparent);color:var(--ds-brand-2);border-radius:6px;" +
        "font-size:12px;line-height:1;padding:3px 6px;margin-left:6px;vertical-align:middle}" +
        ".panel-drill:hover{background:color-mix(in srgb, var(--ds-brand) 30%, transparent);" +
        "color:color-mix(in srgb, var(--ds-brand-2) 70%, #fff)}";
      doc.head.appendChild(st);
    }
    if (doc.getElementById("sc-bs-style")) return;
    var css = [
      ".bs-host{position:relative;overflow:hidden;width:100%;height:100%;}",
      ".bs-stage{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);transform-origin:50% 50%;" +
        "background:var(--bs-bg,#0b1411);color:var(--bs-text,#e8f3ee);overflow:hidden;" +
        "font-family:-apple-system,BlinkMacSystemFont,\"PingFang SC\",\"Microsoft YaHei\",sans-serif;}",
      ".bs-comp{position:absolute;box-sizing:border-box;display:flex;flex-direction:column;min-width:0;min-height:0;" +
        "background:var(--bs-panel,#13211c);border:1px solid var(--bs-border,#243a33);border-radius:8px;" +
        "overflow:hidden;color:var(--bs-text,#e8f3ee);}",
      ".bs-comp.bs-locked{outline:1px dashed color-mix(in srgb,var(--bs-muted,#93a9a1) 45%,transparent);outline-offset:-3px;}",
      ".bs-comp-head{display:flex;align-items:center;gap:6px;flex:0 0 auto;padding:0 0 6px;min-width:0;" +
        "font-size:1em;font-weight:600;color:var(--bs-accent,var(--ds-brand-2));white-space:nowrap;overflow:hidden;}",
      ".bs-comp-head:before{content:\"\";flex:0 0 3px;width:3px;height:12px;border-radius:2px;" +
        "background:var(--bs-accent,var(--ds-brand-2));}",
      ".bs-comp-head .bs-title{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;}",
      ".bs-drill{cursor:pointer;border:1px solid color-mix(in srgb,var(--bs-accent,var(--ds-brand-2)) 45%,transparent);" +
        "background:transparent;color:var(--bs-accent,var(--ds-brand-2));border-radius:4px;font-size:11px;" +
        "line-height:1;padding:2px 5px;font-family:inherit;}",
      ".bs-drill:hover{background:color-mix(in srgb,var(--bs-accent,var(--ds-brand-2)) 18%,transparent);}",
      ".bs-comp-body{position:relative;flex:1 1 auto;min-height:0;min-width:0;overflow:hidden;display:flex;flex-direction:column;}",
      ".bs-canvas{display:block;max-width:100%;}",
      ".bs-hint,.bs-text-empty{color:var(--bs-muted,#93a9a1);font-size:.9em;padding:6px 2px;}",
      /* 指标卡 */
      ".bs-metrics{flex:1 1 auto;display:grid;grid-template-columns:repeat(var(--bs-cols,4),minmax(0,1fr));" +
        "gap:8px;align-content:center;min-height:0;overflow:auto;}",
      ".bs-metric{background:color-mix(in srgb,var(--bs-text,#e8f3ee) 5%,transparent);" +
        "border:1px solid var(--bs-border,#243a33);border-radius:6px;padding:7px 6px;text-align:center;min-width:0;}",
      ".bs-metric .v{font-size:1.9em;font-weight:700;line-height:1.15;color:var(--bs-accent,var(--ds-brand-2));" +
        "font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}",
      ".bs-metric .l{font-size:.82em;color:var(--bs-muted,#93a9a1);margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}",
      ".bs-metric .s{font-size:.72em;color:color-mix(in srgb,var(--bs-accent,var(--ds-brand-2)) 70%,var(--bs-muted,#93a9a1));margin-top:2px;}",
      /* 表格 */
      ".bs-table-wrap{flex:1 1 auto;min-height:0;overflow:auto;}",
      "table.bs-table{width:100%;border-collapse:collapse;font-size:.92em;table-layout:fixed;}",
      "table.bs-table th,table.bs-table td{padding:4px 6px;text-align:left;white-space:nowrap;" +
        "overflow:hidden;text-overflow:ellipsis;max-width:280px;}",
      "table.bs-table th{position:sticky;top:0;z-index:1;color:var(--bs-accent,var(--ds-brand-2));" +
        "border-bottom:1px solid var(--bs-border,#243a33);background:var(--bs-panel,#13211c);font-weight:600;}",
      "table.bs-table td{border-bottom:1px solid color-mix(in srgb,var(--bs-border,#243a33) 65%,transparent);}",
      "table.bs-table.stripe tbody tr:nth-child(even) td{background:color-mix(in srgb,var(--bs-text,#e8f3ee) 3.5%,transparent);}",
      "table.bs-table tr.bs-linkable{cursor:pointer;}",
      "table.bs-table tr.bs-linkable:hover td{background:color-mix(in srgb,var(--bs-accent,var(--ds-brand-2)) 18%,transparent);}",
      "table.bs-table tr.linked-active td{background:color-mix(in srgb,var(--bs-accent,var(--ds-brand-2)) 30%,transparent)!important;color:#fff;}",
      /* 轮播列表 */
      ".bs-scroll{flex:1 1 auto;overflow:hidden;position:relative;min-height:0;}",
      ".bs-scroll-track{animation:bs-scroll-up var(--bs-scroll-dur,18s) linear infinite;}",
      ".bs-scroll:hover .bs-scroll-track{animation-play-state:paused;}",
      "@keyframes bs-scroll-up{from{transform:translateY(0)}to{transform:translateY(-50%)}}",
      ".bs-srow{display:grid;grid-template-columns:var(--bs-scols,1fr 1fr);gap:6px;padding:5px 6px;" +
        "border-bottom:1px dashed color-mix(in srgb,var(--bs-border,#243a33) 70%,transparent);" +
        "font-size:.9em;white-space:nowrap;overflow:hidden;}",
      ".bs-srow span{overflow:hidden;text-overflow:ellipsis;}",
      /* 文本 / 时钟 */
      ".bs-text{flex:1 1 auto;min-height:0;white-space:pre-wrap;word-break:break-word;overflow:auto;line-height:1.6;}",
      ".bs-text.bs-marquee{white-space:nowrap;overflow:hidden;animation:bs-marquee 14s linear infinite;}",
      "@keyframes bs-marquee{from{transform:translateX(100%)}to{transform:translateX(-100%)}}",
      ".bs-clock{flex:1 1 auto;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;min-height:0;}",
      ".bs-clock .t{font-size:2.6em;font-weight:700;line-height:1.1;letter-spacing:.06em;" +
        "color:var(--bs-accent,var(--ds-brand-2));font-variant-numeric:tabular-nums;white-space:nowrap;}",
      ".bs-clock .d,.bs-date .d{font-size:.9em;color:var(--bs-muted,#93a9a1);white-space:nowrap;}",
      ".bs-date{flex:1 1 auto;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;}",
      ".bs-date .t{font-size:2em;font-weight:700;color:var(--bs-accent,var(--ds-brand-2));font-variant-numeric:tabular-nums;}",
      /* 仪表 / 水位 */
      ".bs-gauge{flex:1 1 auto;display:flex;align-items:center;justify-content:center;min-height:0;min-width:0;}",
      ".bs-gauge svg{width:100%;height:100%;max-width:100%;max-height:100%;display:block;}",
      ".bs-gauge .cap{font-size:.9em;font-weight:600;fill:var(--bs-text,#e8f3ee);}",
      ".bs-gauge .cap2{font-size:.62em;fill:var(--bs-muted,#93a9a1);}",
      ".bs-liquid{flex:1 1 auto;position:relative;min-height:0;display:flex;align-items:center;justify-content:center;}",
      ".bs-liquid svg{width:100%;height:100%;display:block;}",
      /* 横向条 / 排行 */
      ".bs-hbars{flex:1 1 auto;display:flex;flex-direction:column;justify-content:center;gap:6px;min-height:0;overflow:hidden;}",
      ".bs-hbar{display:grid;grid-template-columns:minmax(56px,28%) 1fr auto;gap:6px;align-items:center;font-size:.88em;min-width:0;}",
      ".bs-hbar .t{color:var(--bs-muted,#93a9a1);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}",
      ".bs-hbar .track{height:var(--bs-barh,8px);border-radius:4px;overflow:hidden;" +
        "background:color-mix(in srgb,var(--bs-text,#e8f3ee) 8%,transparent);}",
      ".bs-hbar .fill{display:block;height:100%;border-radius:4px;" +
        "background:linear-gradient(90deg,color-mix(in srgb,var(--bs-accent,var(--ds-brand-2)) 45%,transparent)," +
        "var(--bs-accent,var(--ds-brand-2)));}",
      ".bs-hbar .v{color:var(--bs-accent,var(--ds-brand-2));font-weight:600;min-width:38px;text-align:right;" +
        "white-space:nowrap;font-variant-numeric:tabular-nums;}",
      ".bs-rank{flex:1 1 auto;display:flex;flex-direction:column;justify-content:center;gap:6px;min-height:0;overflow:hidden;}",
      ".bs-rank .bs-hbar{grid-template-columns:22px minmax(56px,26%) 1fr auto;}",
      ".bs-rank .m{width:18px;height:18px;border-radius:50%;font-size:.7em;font-weight:700;line-height:18px;" +
        "text-align:center;background:color-mix(in srgb,var(--bs-text,#e8f3ee) 10%,transparent);" +
        "color:var(--bs-muted,#93a9a1);}",
      ".bs-rank .m1{background:#F2C94C;color:#3a2d00;}.bs-rank .m2{background:#C9D1D6;color:#26333a;}" +
      ".bs-rank .m3{background:#C98B5E;color:#3a1e08;}",
      /* 状态灯 */
      ".bs-lights{flex:1 1 auto;display:grid;grid-template-columns:repeat(var(--bs-lcols,4),minmax(0,1fr));" +
        "gap:6px;align-content:start;min-height:0;overflow:auto;}",
      ".bs-light{display:flex;align-items:center;gap:5px;min-width:0;padding:4px 6px;border-radius:5px;" +
        "border:1px solid color-mix(in srgb,var(--bs-border,#243a33) 75%,transparent);" +
        "background:color-mix(in srgb,var(--bs-text,#e8f3ee) 3.5%,transparent);font-size:.8em;}",
      ".bs-light .dot{flex:0 0 7px;width:7px;height:7px;border-radius:50%;background:var(--ds-ok,#5E9C7C);}",
      ".bs-light.warn .dot{background:var(--ds-warn,#E9871A);}.bs-light.bad .dot{background:var(--ds-danger,#D94B3D);}",
      ".bs-light .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}",
      /* 热力 */
      ".bs-heat{flex:1 1 auto;display:grid;gap:var(--bs-heatgap,3px);min-height:0;}",
      ".bs-heat i{display:block;border-radius:2px;min-width:0;min-height:0;background:var(--bs-accent,var(--ds-brand-2));}",
      ".bs-heat i:hover{outline:1px solid var(--bs-text,#e8f3ee);}",
      /* 媒体 */
      ".bs-img{width:100%;height:100%;display:block;border:0;object-fit:contain;}",
      ".bs-frame{width:100%;height:100%;display:block;border:0;background:#0b1411;}",
      /* 装饰 */
      ".bs-divider{flex:1 1 auto;display:flex;align-items:center;gap:10px;color:var(--bs-muted,#93a9a1);}",
      ".bs-divider .ln{flex:1 1 auto;height:var(--bs-thick,1px);" +
        "background:linear-gradient(90deg,transparent,var(--bs-accent,var(--ds-brand-2)),transparent);}",
      ".bs-divider .tx{font-size:1.05em;font-weight:700;color:var(--bs-accent,var(--ds-brand-2));" +
        "white-space:nowrap;max-width:80%;overflow:hidden;text-overflow:ellipsis;}",
      ".bs-divider.title{justify-content:flex-start;}",
      ".bs-divider.title .tx{font-size:1.2em;}",
      /* 迷你趋势 */
      ".bs-spark{flex:1 1 auto;position:relative;min-height:0;}",
      ".bs-spark svg{width:100%;height:100%;display:block;}",
      ".bs-spark .last{position:absolute;right:4px;top:2px;font-size:1.3em;font-weight:700;" +
        "color:var(--bs-accent,var(--ds-brand-2));text-shadow:0 0 10px color-mix(in srgb,var(--bs-accent,var(--ds-brand-2)) 45%,transparent);}",
      /* 三态：沿用 ds-tokens 工厂，仅做深色适配 */
      ".bs-comp-body .ds-state{padding:6px 8px;gap:4px;color:var(--bs-muted,#93a9a1);text-align:center;}",
      ".bs-comp-body .ds-state .ds-state-ico{font-size:22px;opacity:.7;}",
      ".bs-comp-body .ds-state .ds-state-title{font-size:13px;color:var(--bs-text,#e8f3ee);}",
      ".bs-comp-body .ds-state .ds-state-desc{font-size:11px;color:var(--bs-muted,#93a9a1);}",
      ".bs-comp-body .ds-state .ds-state-act{background:var(--bs-accent,var(--ds-brand-2));color:#06130e;" +
        "border:0;border-radius:6px;padding:4px 12px;font-size:11px;cursor:pointer;font-family:inherit;}",
      ".bs-comp-body .ds-skeleton{padding:6px 2px;}",
      ".bs-comp-body .ds-skeleton-line{height:9px;margin-bottom:6px;border-radius:4px;" +
        "background:color-mix(in srgb,var(--bs-text,#e8f3ee) 8%,transparent);animation:bs-pulse 1.3s ease-in-out infinite;}",
      "@keyframes bs-pulse{50%{opacity:.4}}",
      ".bs-empty-board{padding:60px 20px;text-align:center;color:var(--bs-muted,#93a9a1);font-size:13px;}",
      ".bs-empty-board small{color:color-mix(in srgb,var(--bs-muted,#93a9a1) 75%,transparent);}"
    ].join("");
    var bs = doc.createElement("style");
    bs.id = "sc-bs-style";
    bs.textContent = css;
    doc.head.appendChild(bs);
  }

  _injectStyles();

  /* 面板目录（40 个 key，与 service/screen_schema.py 的 SOURCE_CATALOG 对齐）。
     kind: summary | bigkpi | gauge | chart | table | topo | frame | rank | spark | lights | echart2d | echart3d
     needsSys: 需要 sys 参数；group: 设计器分组 */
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
    // CMDB 拓扑
    "cmdb_topo_global": { module: "cmdb", sub: "topology", kind: "topo", mode: "global", title: "全局分层拓扑", group: "拓扑" },
    "cmdb_topo_focus": { module: "cmdb", sub: "topology", kind: "topo", mode: "focus", needsSys: true, title: "单系统依赖拓扑", group: "拓扑" },
    "cmdb_topo_impact": { module: "cmdb", sub: "topology", kind: "topo", mode: "impact", needsSys: true, title: "变更影响面拓扑", group: "拓扑" },
    // 驾驶舱炫酷组件（复用 /api/view）
    "cockpit_kpi": { module: "workbench", sub: "overview", kind: "bigkpi", title: "核心指标·霓虹数字", group: "驾驶舱" },
    "cockpit_gauge": { module: "workbench", sub: "overview", kind: "gauge", title: "健康度环形仪表", group: "驾驶舱" },
    "cockpit_rank": { module: "alert", sub: "analysis", kind: "rank", chartIndex: 0, title: "告警 TOP 榜·光带", group: "驾驶舱" },
    "cockpit_spark": { module: "metric", sub: "trend", kind: "spark", chartIndex: 0, title: "采集量迷你趋势", group: "驾驶舱" },
    "cockpit_lights": { module: "workbench", sub: "overview", kind: "lights", title: "系统状态灯矩阵", group: "驾驶舱" },
    // 整屏式大屏（iframe）
    "bizops_ops": { kind: "frame", url: "/static/bizops-ops-bigscreen.html", title: "企业智能运维监控大屏", group: "驾驶舱" },
    // 2D ECharts（兼容历史数据，按需懒加载本地 libs）
    "echart_alert_top10": { module: "alert", sub: "analysis", kind: "echart2d", chartIndex: 0, title: "告警TOP10·ECharts", group: "2D·ECharts" },
    "echart_alert_level": { module: "alert", sub: "analysis", kind: "echart2d", chartIndex: 2, title: "告警级别分布·ECharts", group: "2D·ECharts" },
    "echart_alert_trend": { module: "alert", sub: "analysis", kind: "echart2d", chartIndex: 3, title: "今日告警趋势·ECharts", group: "2D·ECharts" },
    "echart_metric_trend": { module: "metric", sub: "trend", kind: "echart2d", chartIndex: 0, title: "指标采集趋势·ECharts", group: "2D·ECharts" },
    // 3D（ECharts-GL，历史数据兼容）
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

  /* 拉取视图；params 参与缓存键。opts.fresh=true 时跳过缓存（自动刷新用） */
  async function fetchView(module, sub, params, opts) {
    var qs = "module=" + encodeURIComponent(module) + "&sub=" + encodeURIComponent(sub);
    if (params) {
      Object.keys(params).forEach(function (k) {
        if (params[k] != null && params[k] !== "") {
          qs += "&" + encodeURIComponent(k) + "=" + encodeURIComponent(params[k]);
        }
      });
    }
    if (!opts || !opts.fresh) {
      if (_cache[qs]) return _cache[qs];
    }
    var v = await http("/api/view?" + qs);
    _cache[qs] = v;
    return v;
  }

  function clearCache() {
    _cache = {};
    _systemsCache = null;
    _dataCycle.id = 0;
    _dataCycle.cache = {};
    _inflight = {};
    clear3DBatch();
  }

  async function loadSystems() {
    if (_systemsCache) return _systemsCache;
    var v = await fetchView("metric", "detail", null);
    _systemsCache = (v.rows || []).map(function (r) { return r.name || r.system; }).filter(Boolean);
    return _systemsCache;
  }

  // ---------------- v1 definition 归一化（旧导出，兼容 dashboard-view / screen-builder） ----------------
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

  /* v2 组件的旧面板视图：老设计器/查看页仍按 panels 消费第一页 */
  function _compToPanel(c) {
    var data = c.data || {};
    var style = c.style || {};
    var cat = SOURCES[data.source] || {};
    var w = Number(c.w) || 0;
    return {
      source: data.source || "",
      title: style.title || cat.title || "",
      span: w >= 1450 ? 3 : (w >= 900 ? 2 : 1),
      params: Object.assign({}, data.params || {}),
      link: !!c.link,
      drill: c.drill || null,
      pos: { x: Number(c.x) || 0, y: Number(c.y) || 0, w: w || 340, h: Number(c.h) || 220 },
      maxRows: (c.props && c.props.maxRows) || 12
    };
  }

  /* 兼容旧格式（数组）、自动网格对象、自由排版对象；v2 输入时投影为第一页面板 */
  function normalizeDefinition(d) {
    if (_isV2(d)) {
      var v2 = normalizeV2(d);
      var page = v2.pages[0] || { components: [] };
      return {
        panels: (page.components || []).map(function (c) { return _compToPanel(c); }),
        linkage: v2.linkage,
        layout: "free",
        canvas: { w: v2.size.w, h: v2.size.h }
      };
    }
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

  function resetLinkage(linkage) {
    linkage = linkage || {};
    _link.enabled = !!linkage.enabled;
    _link.defaultSys = linkage.defaultSys || "";
    _link.listeners = [];
    if (!_link.userPicked) _link.sys = _link.defaultSys || "";
  }

  /* 返回退订函数：v2 组件卸载时调用，避免翻页/刷新累积 listener */
  function onLinkChange(fn) {
    if (typeof fn !== "function") return function () {};
    _link.listeners.push(fn);
    return function () {
      var i = _link.listeners.indexOf(fn);
      if (i >= 0) _link.listeners.splice(i, 1);
    };
  }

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
    var rows = doc.querySelectorAll("tr[data-sys]");
    for (var i = 0; i < rows.length; i++) {
      rows[i].classList.toggle("linked-active", !!sys && rows[i].getAttribute("data-sys") === sys);
    }
  }

  var SYS_KEYS = ["system", "sys_name", "name"];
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
    var t = doc.createElement("table");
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

  /* ---------------- ECharts / ECharts-GL 懒加载（仅兼容 echart2d/echart3d） ---------------- */
  var _echartsReady = null, _glReady = null, _chinaReady = null;
  var _echartInst = [];

  function _loadScript(src) {
    return new Promise(function (res, rej) {
      var exist = doc.querySelector('script[src="' + src + '"]');
      if (exist && exist.dataset.loaded) return res();
      var s = doc.createElement("script");
      s.src = src; s.dataset.loaded = "1";
      s.onload = function () { res(); };
      s.onerror = function () { rej(new Error("脚本加载失败: " + src)); };
      doc.head.appendChild(s);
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
    var el = doc.createElement("div");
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

  function webglOK() {
    try {
      var c = doc.createElement("canvas");
      return !!(window.WebGLRenderingContext &&
        (c.getContext("webgl") || c.getContext("experimental-webgl")));
    } catch (e) { return false; }
  }

  /* 3D 数据集批量缓存：legacy 无参调用保持“整屏渲染一次”；v2 传 fresh+cycle 按刷新周期失效 */
  var _3dBatch = null, _3dBatchKey = "", _3dBatchCycle = null;
  function clear3DBatch() { _3dBatch = null; _3dBatchKey = ""; _3dBatchCycle = null; }
  function ensure3DBatch(hours, fresh, cycle) {
    hours = hours || 24;
    if (fresh) {
      if (cycle == null || _3dBatchCycle !== cycle) {
        _3dBatch = null; _3dBatchKey = ""; _3dBatchCycle = cycle;
      }
    }
    if (_3dBatch && _3dBatchKey === String(hours)) return _3dBatch;
    _3dBatchKey = String(hours);
    _3dBatch = http("/api/ext/screen/3d/multi?hours=" + hours)
      .then(function (r) { return (r && r.ok !== false) ? r : {}; })
      .catch(function () { return {}; });
    return _3dBatch;
  }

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

  /* ---------------- legacy 面板渲染（screen-builder 当前版本仍按面板调用） ---------------- */
  async function renderPanel(box, panel, opts) {
    opts = opts || {};
    var linkage = opts.linkage || { enabled: false, defaultSys: "" };
    var cat = SOURCES[panel.source];
    if (!cat) { box.innerHTML = '<div class="err">未知组件：' + esc(panel.source) + "</div>"; return; }
    try {
      var params = Object.assign({}, cat.params || {}, panel.params || {});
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
        var fcard = box.parentElement;
        if (fcard) {
          fcard.style.padding = "0";
          var fhead = fcard.querySelector("h4");
          if (fhead) fhead.style.display = "none";
        }
        box.style.position = "absolute";
        box.style.left = "0"; box.style.top = "0"; box.style.right = "0"; box.style.bottom = "0";
        box.style.padding = "0"; box.style.overflow = "hidden";
        var ifr = doc.createElement("iframe");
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
          var k = doc.createElement("div");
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
          var cv = doc.createElement("canvas");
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

  /* CMDB 拓扑 SVG：按 layer 分列布局，边按关系类型着色，异常节点描红。 */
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
      '" style="display:block;background:var(--bs-panel,#0d1a15);border-radius:8px">';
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
        '" fill="var(--bs-text,#dfeee8)" font-size="10">' + esc(label) + '</text>';
    });
    var st = topo.stats || {};
    s += '<text x="10" y="16" fill="var(--bs-muted,#8fb3a6)" font-size="10">' +
      esc((topo.title || "CMDB 拓扑") + " · " + (st.nodes || nodes.length) + " 节点 / " +
        (st.edges || edges.length) + " 关系") + '</text>';
    s += '</svg>';
    return s;
  }

  /* ---------------- 驾驶舱炫酷组件（legacy，纯 SVG / CSS） ---------------- */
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
        '<text x="42" y="47" text-anchor="middle" fill="var(--bs-text,#e8f3ee)" font-size="15" ' +
        'font-weight="700">' + Math.round(pct) + "</text></svg>" +
        '<div style="font-size:11px;color:' + col + ';font-weight:700;margin-top:-2px">' +
        esc(s.value == null ? "-" : s.value) + "</div>" +
        '<div style="font-size:10px;color:var(--bs-muted,#8fb3a6);margin-top:3px;white-space:nowrap;' +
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
        '" stroke="var(--bs-border,#23463c)" stroke-dasharray="3 4"/>';
    }
    s += '<polygon points="' + area + '" fill="url(#cpspark)"/>';
    s += '<polyline points="' + pts + '" fill="none" stroke="' + BRAND2 + '" stroke-width="2.2" ' +
      'stroke-linejoin="round"/>';
    vals.forEach(function (x, i) {
      s += '<circle cx="' + X(i).toFixed(1) + '" cy="' + Y(x).toFixed(1) +
        '" r="2.4" fill="#0d1a15" stroke="' + BRAND2 + '" stroke-width="1.5"/>';
    });
    s += '<text x="6" y="' + (H - 4) + '" fill="var(--bs-muted,#8fb3a6)" font-size="9">' +
      esc(labels[0] || "") + '</text><text x="' + (W - 6) + '" y="' + (H - 4) +
      '" text-anchor="end" fill="var(--bs-muted,#8fb3a6)" font-size="9">' +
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

  function drawChart(canvas, ch, W, H, scale) {
    var dpr = (window.devicePixelRatio || 1) * Math.min(Math.max(Number(scale) || 1, 0.4), 2);
    canvas.width = Math.max(1, Math.round(W * dpr));
    canvas.height = Math.max(1, Math.round(H * dpr));
    canvas.style.width = W + "px"; canvas.style.height = H + "px";
    var ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    if (ch.type === "bar") drawBar(ctx, W, H, ch);
    else if (ch.type === "pie") drawPie(ctx, W, H, ch);
    else if (ch.type === "line") drawLine(ctx, W, H, ch);
  }
  function drawBar(ctx, W, H, ch) {
    var vals = ch.values || [], labels = ch.labels || [], max = Math.max.apply(null, vals.concat([1]));
    var padL = 10, padB = 54, padT = 12, padR = 10, cw = W - padL - padR, chh = H - padB - padT, n = vals.length || 1;
    var bw = Math.min(52, cw / n - 6); ctx.textAlign = "center";
    vals.forEach(function (v, i) {
      var x = padL + i * (cw / n) + (cw / n - bw) / 2, h = chh * (v / max), y = padT + chh - h;
      ctx.fillStyle = (ch.colors && ch.colors[i]) ? ch.colors[i] : GREEN;
      ctx.fillRect(x, y, bw, h);
      ctx.fillStyle = "var(--bs-text,#dfeee8)"; ctx.font = "11px sans-serif";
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
    var max = Math.max.apply(null, vals.concat([1])), min = Math.min.apply(null, vals.concat([0]));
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

  function spanColumns(span) {
    var s = parseInt(span, 10) || 1;
    return Math.min(3, Math.max(1, s)) * 4;
  }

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

  // =====================================================================
  //  Schema v2：客户端归一化（与 service/screen_schema.py 同一契约）
  // =====================================================================
  var DEFAULT_SIZE = { w: 1920, h: 1080 };
  var DEFAULT_PAGE_REFRESH = 15;
  var MAX_REFRESH_SEC = 3600;
  var MIN_W = 40, MIN_H = 32;
  var GRID_COLS = 12, GRID_MARGIN = 24, GRID_GUTTER = 16, GRID_ROW_H = 260;
  var FREE_CANVAS = { w: 1600, h: 900 };
  var LINK_TOKEN = "$link";

  function _finite(v) {
    var n = Number(v);
    return isFinite(n) ? n : null;
  }
  function _clampNum(v, lo, hi, fb) {
    var n = _finite(v);
    if (n === null) return Number(fb);
    return Math.max(lo, Math.min(hi, n));
  }
  function _asDict(v) { return v && typeof v === "object" && !Array.isArray(v) ? v : {}; }
  function _asList(v) { return Array.isArray(v) ? v : []; }
  function _asBool(v) {
    if (typeof v === "string") return /^(1|true|yes|on)$/i.test(v.trim());
    return !!v;
  }
  function _round8(v) { return Math.round(v / 8) * 8; }
  function _uniqueId(v, fb, used) {
    var base = typeof v === "string" ? v.trim() : "";
    if (!base) base = fb;
    var cand = base, n = 2;
    while (used[cand]) { cand = base + "-" + n; n += 1; }
    used[cand] = 1;
    return cand;
  }
  function _isV2(raw) {
    return !!(raw && typeof raw === "object" && !Array.isArray(raw) &&
      (raw.version === 2 || Array.isArray(raw.pages)));
  }
  function _defaultTheme() {
    return {
      bg: "#0e1b16", panel: "#16302a", text: "#e8f3ee",
      muted: "#8fb3a6", accent: (global.DS && global.DS.get("brand-2")) || "",
      border: "#23463c"
    };
  }
  function _normDrillV2(d) {
    if (!d || typeof d !== "object") return null;
    var module = typeof d.module === "string" ? d.module.trim() : "";
    var sub = typeof d.sub === "string" ? d.sub.trim() : "";
    if (!module || !sub) return null;
    if (!/^[A-Za-z0-9_.\-/]+$/.test(module) || !/^[A-Za-z0-9_.\-/]+$/.test(sub)) return null;
    return { module: module, sub: sub, params: _asDict(d.params) };
  }
  function _normSizeV2(raw) {
    var d = _asDict(raw);
    return {
      w: Math.round(_clampNum(d.w, 320, 7680, DEFAULT_SIZE.w)),
      h: Math.round(_clampNum(d.h, 240, 4320, DEFAULT_SIZE.h))
    };
  }
  function _normStyleV2(raw) {
    var style = {
      title: "", showTitle: true, bg: "", color: "", accent: "",
      radius: 8, opacity: 1, fontSize: 14, padding: 12
    };
    var d = _asDict(raw);
    Object.keys(d).forEach(function (k) { style[k] = d[k]; });
    style.showTitle = _asBool(style.showTitle);
    return style;
  }
  function _normComponentV2(c, index, size, usedIds) {
    c = _asDict(c);
    var ctype = typeof c.type === "string" ? c.type.trim() : "";
    var cid = _uniqueId(c.id, "c" + (index + 1), usedIds);
    var w = Math.round(_clampNum(c.w, MIN_W, size.w, 300));
    var h = Math.round(_clampNum(c.h, MIN_H, size.h, 160));
    var x = Math.round(_clampNum(c.x, 0, Math.max(0, size.w - w), 0));
    var y = Math.round(_clampNum(c.y, 0, Math.max(0, size.h - h), 0));
    var z = Math.round(_clampNum(c.z, 0, 99999, index + 1));
    var style = _normStyleV2(c.style);
    if (!style.title && typeof c.title === "string") style.title = c.title;
    var props = _asDict(c.props) ? Object.assign({}, c.props) : {};
    var data = _asDict(c.data) ? Object.assign({}, c.data) : {};
    if (data.source == null) data.source = "";
    data.params = _asDict(data.params) ? Object.assign({}, data.params) : {};
    var tr = { sort: "none", limit: 0 };
    if (data.transform && typeof data.transform === "object") {
      Object.keys(data.transform).forEach(function (k) { tr[k] = data.transform[k]; });
    }
    if (tr.sort !== "asc" && tr.sort !== "desc") tr.sort = "none";
    tr.limit = Math.round(_clampNum(tr.limit, 0, 10000, 0));
    if (tr.filter && typeof tr.filter !== "object") delete tr.filter;
    data.transform = tr;
    if (data.static === undefined) data.static = null;
    if (data.refreshSec !== undefined) {
      data.refreshSec = Math.round(_clampNum(data.refreshSec, 0, MAX_REFRESH_SEC, 0));
    }
    return {
      id: cid, type: ctype, x: x, y: y, w: w, h: h, z: z,
      locked: _asBool(c.locked), hidden: _asBool(c.hidden),
      style: style, props: props, data: data,
      link: _asBool(c.link), drill: _normDrillV2(c.drill)
    };
  }
  function _flowPositions(spans, size) {
    var margin = GRID_MARGIN, contentW = Math.max(320, size.w - 2 * margin);
    var colW = (contentW - (GRID_COLS - 1) * GRID_GUTTER) / GRID_COLS;
    if (colW <= 0) colW = Math.max(1, contentW / GRID_COLS);
    var out = [], row = 0, col = 0;
    spans.forEach(function (span) {
      var cols = Math.max(1, Math.min(3, parseInt(span, 10) || 1)) * 4;
      if (col + cols > GRID_COLS) { row += 1; col = 0; }
      out.push({
        x: Math.round(margin + col * (colW + GRID_GUTTER)),
        y: Math.round(margin + row * (GRID_ROW_H + GRID_GUTTER)),
        w: Math.round(cols * colW + (cols - 1) * GRID_GUTTER),
        h: GRID_ROW_H
      });
      col += cols;
      if (col >= GRID_COLS) { row += 1; col = 0; }
    });
    return out;
  }
  function _normCanvasV2(c) {
    var d = _asDict(c);
    var w = _clampNum(d.w, 320, 8000, FREE_CANVAS.w);
    var h = _clampNum(d.h, 240, 8000, FREE_CANVAS.h);
    if (w < h) { var t = w; w = h; h = t; }
    return { w: w, h: h };
  }
  function _freePositionV2(pos, canvas, size, fallback) {
    if (!pos || typeof pos !== "object") return { x: fallback.x, y: fallback.y, w: fallback.w, h: fallback.h };
    var sx = size.w / canvas.w, sy = size.h / canvas.h;
    function pick(key, fb, positive) {
      var n = _finite(pos[key]);
      if (n === null || (positive && n <= 0)) return Math.round(fb);
      return _round8(n * ((key === "x" || key === "w") ? sx : sy));
    }
    return {
      x: pick("x", fallback.x), y: pick("y", fallback.y),
      w: pick("w", fallback.w, true), h: pick("h", fallback.h, true)
    };
  }
  var KIND_TO_TYPE = {
    summary: "metric-card", bigkpi: "metric-card", chart: "chart",
    table: "table", topo: "topo", frame: "iframe", gauge: "progress",
    rank: "rank", spark: "sparkline", lights: "lights",
    echart2d: "echart2d", echart3d: "echart3d"
  };
  function _v1PanelToComp(p, index, layout, canvas, size, fallback) {
    if (!p || typeof p !== "object") return null;
    var source = typeof p.source === "string" ? p.source.trim() : "";
    var cat = SOURCES[source];
    if (!cat) return null;
    var ctype = KIND_TO_TYPE[cat.kind];
    if (!ctype) return null;
    var params = _asDict(p.params) ? Object.assign({}, p.params) : {};
    var link = _asBool(p.link);
    if (params.sys === LINK_TOKEN) { params.sys = ""; link = true; }
    var title = typeof p.title === "string" && p.title ? p.title : (cat.title || "");
    var props = {}, tr = { sort: "none", limit: 0 };
    var maxRows = _finite(p.maxRows);
    if (maxRows !== null && maxRows > 0) { props.maxRows = Math.round(maxRows); tr.limit = Math.round(maxRows); }
    var pos = layout === "free"
      ? _freePositionV2(p.pos, canvas, size, fallback)
      : { x: fallback.x, y: fallback.y, w: fallback.w, h: fallback.h };
    return {
      id: p.id, type: ctype,
      x: pos.x, y: pos.y, w: pos.w, h: pos.h, z: index + 1,
      locked: false, hidden: false,
      style: { title: title, showTitle: true },
      props: props,
      data: { source: source, params: params, transform: tr, static: null },
      link: link, drill: p.drill
    };
  }
  function _v1ToV2(raw) {
    var panels, linkage, layout, canvas;
    if (Array.isArray(raw)) { panels = raw; linkage = {}; layout = "auto"; canvas = null; }
    else if (raw && typeof raw === "object") {
      panels = _asList(raw.panels); linkage = raw.linkage;
      layout = raw.layout === "free" ? "free" : "auto";
      canvas = raw.canvas;
    } else { panels = []; linkage = {}; layout = "auto"; canvas = null; }
    var size = { w: DEFAULT_SIZE.w, h: DEFAULT_SIZE.h };
    var canvasSize = _normCanvasV2(canvas);
    var spans = panels.map(function (p) {
      if (!p || typeof p !== "object") return 1;
      return Math.max(1, Math.min(3, parseInt(p.span, 10) || 1));
    });
    var flow = _flowPositions(spans, size);
    var components = [];
    panels.forEach(function (p, i) {
      var comp = _v1PanelToComp(p, i, layout, canvasSize, size, flow[i]);
      if (comp) components.push(comp);
    });
    return {
      version: 2, name: "",
      size: size, theme: _defaultTheme(),
      linkage: _asDict(linkage) ? Object.assign({}, linkage) : {},
      pages: [{ id: "p1", name: "主页", refreshSec: DEFAULT_PAGE_REFRESH, components: components }]
    };
  }
  function _normalizeV2Obj(raw) {
    var d = _asDict(raw);
    var size = _normSizeV2(d.size);
    var theme = _defaultTheme();
    if (d.theme && typeof d.theme === "object") {
      Object.keys(d.theme).forEach(function (k) {
        if (d.theme[k] != null && d.theme[k] !== "") theme[k] = d.theme[k];
      });
    }
    var pages = [], usedPageIds = {}, usedCompIds = {};
    var pageList = _asList(d.pages);
    pageList.forEach(function (rawPage, pi) {
      var page = _asDict(rawPage);
      var pid = _uniqueId(page.id, "p" + (pi + 1), usedPageIds);
      var name = typeof page.name === "string" && page.name.trim()
        ? page.name.trim() : (pi === 0 ? "主页" : "页面" + (pi + 1));
      var refresh = Math.round(_clampNum(page.refreshSec, 0, MAX_REFRESH_SEC, DEFAULT_PAGE_REFRESH));
      var comps = _asList(page.components).map(function (c, ci) {
        return _normComponentV2(c, ci, size, usedCompIds);
      });
      pages.push({ id: pid, name: name, refreshSec: refresh, components: comps });
    });
    return {
      version: 2,
      name: typeof d.name === "string" ? d.name.trim() : "",
      size: size, theme: theme,
      linkage: Object.assign({ enabled: false, defaultSys: "" }, _asDict(d.linkage)),
      pages: pages
    };
  }
  function normalizeV2(raw) {
    if (_isV2(raw)) return _normalizeV2Obj(raw);
    return _normalizeV2Obj(_v1ToV2(raw));
  }

  // =====================================================================
  //  主题 / 舞台缩放
  // =====================================================================
  var THEME_VARS = {
    bg: "--bs-bg", panel: "--bs-panel", text: "--bs-text",
    muted: "--bs-muted", accent: "--bs-accent", border: "--bs-border"
  };
  function applyTheme(stage, theme) {
    theme = theme || {};
    Object.keys(THEME_VARS).forEach(function (k) {
      if (theme[k]) stage.style.setProperty(THEME_VARS[k], String(theme[k]));
    });
    stage.style.background = theme.bg || "var(--bs-bg,#0b1411)";
    stage.style.color = theme.text || "var(--bs-text,#e8f3ee)";
    if (theme.accent) stage.style.setProperty("--bs-accent", theme.accent);
  }

  /* 自适应舞台：scale=min(hostW/w,hostH/h)，translate(-50%,-50%) scale(s) + letterbox；
     ResizeObserver + resize + fullscreenchange 防抖重算，缩放后回调 canvas 重设 backing store。 */
  function applyStageScale(host, stage, size) {
    if (!host || !stage) return null;
    if (host._bsScaleCtl && host._bsScaleCtl.destroy) host._bsScaleCtl.destroy();
    size = size || {};
    var w = Number(size.w) || DEFAULT_SIZE.w;
    var h = Number(size.h) || DEFAULT_SIZE.h;
    host.classList.add("bs-host");
    stage.classList.add("bs-stage");
    stage.style.width = w + "px";
    stage.style.height = h + "px";
    stage.style.position = "absolute";
    stage.style.left = "50%";
    stage.style.top = "50%";
    stage.style.transformOrigin = "50% 50%";
    host.style.position = "relative";
    host.style.overflow = "hidden";
    var bg = stage.style.getPropertyValue("--bs-bg");
    if (bg) { host.style.setProperty("--bs-bg", bg); host.style.background = "var(--bs-bg)"; }
    else if (!host.style.background) {
      host.style.background = "radial-gradient(circle at 50% 40%, rgba(255,255,255,.035), transparent 62%), #0b1210";
    }
    var timer = null, lastScale = 1, destroyed = false;
    function compute() {
      if (destroyed) return;
      var rect = host.getBoundingClientRect();
      var hw = rect.width || host.clientWidth || 0;
      var hh = rect.height || host.clientHeight || 0;
      if (!hw || !hh) return;
      var s = Math.min(hw / w, hh / h);
      s = Math.max(0.05, s);
      lastScale = s;
      stage.style.transform = "translate(-50%,-50%) scale(" + (Math.round(s * 10000) / 10000) + ")";
      stage.setAttribute("data-scale", String(s));
      if (typeof stage._bsRedrawAll === "function") {
        try { stage._bsRedrawAll(s); } catch (e) { /* 单个 canvas 失败不影响舞台 */ }
      }
    }
    function schedule() {
      if (destroyed) return;
      if (timer) clearTimeout(timer);
      timer = setTimeout(compute, 120);
    }
    var ro = null;
    if (global.ResizeObserver) {
      ro = new ResizeObserver(schedule);
      try { ro.observe(host); } catch (e) {}
    }
    global.addEventListener("resize", schedule);
    doc.addEventListener("fullscreenchange", schedule);
    compute();
    var ctl = {
      update: compute,
      scale: function () { return lastScale; },
      destroy: function () {
        destroyed = true;
        if (timer) clearTimeout(timer);
        if (ro) { try { ro.disconnect(); } catch (e) {} }
        global.removeEventListener("resize", schedule);
        doc.removeEventListener("fullscreenchange", schedule);
        if (host._bsScaleCtl === ctl) host._bsScaleCtl = null;
      }
    };
    host._bsScaleCtl = ctl;
    return ctl;
  }

  // =====================================================================
  //  数据层：SOURCES/fetchView/3D 批量 + 单周期去重 + in-flight 合并
  // =====================================================================
  var _dataCycle = { id: 0, cache: {} };
  var _inflight = {};
  var _cycleSeq = 0;
  var _activeSched = null;                       // 中央调度：新实例覆盖旧实例，避免重绘累积定时器
  function beginCycle() { _cycleSeq += 1; return _cycleSeq; }

  function _stableParams(params) {
    var keys = Object.keys(params || {}).sort();
    var out = [];
    keys.forEach(function (k) {
      var v = params[k];
      if (v != null && v !== "") out.push(k + "=" + String(v));
    });
    return out.join("&");
  }
  function _reqKey(source, params) { return source + "?" + _stableParams(params); }

  function _resolveParams(comp, ctx) {
    var data = comp.data || {};
    var params = Object.assign({}, data.params || {});
    if (comp.link || params.sys === LINK_TOKEN) {
      if (params.sys === LINK_TOKEN) params.sys = "";
      var sys = (ctx && ctx.getLinkedSys) ? ctx.getLinkedSys() : currentLinkedSys();
      if (sys) params.sys = sys;
    }
    return params;
  }

  function _adaptChart(ch) {
    ch = ch || {};
    var labels = _asList(ch.labels).map(function (x) { return String(x == null ? "" : x); });
    var values = _asList(ch.values).map(function (x) { var n = Number(x); return isFinite(n) ? n : 0; });
    return {
      kind: "series", chartType: ch.type || "bar",
      title: ch.title || "", labels: labels, values: values,
      series: [{ name: ch.title || "", labels: labels, values: values }],
      colors: _asList(ch.colors), rawChart: ch
    };
  }
  function _adaptTable(tb) {
    tb = tb || {};
    var columns = _asList(tb.columns || tb.cols).map(function (c) {
      return typeof c === "string" ? { key: c, title: c } : { key: c.key, title: c.title || c.key };
    });
    var rows = _asList(tb.rows || tb.items).map(function (r) {
      return (r && typeof r === "object") ? Object.assign({}, r) : { value: r };
    });
    return { kind: "table", title: tb.title || "", columns: columns, rows: rows, rawTable: tb };
  }
  function _adaptSummary(v) {
    var summary = _asList(v && v.summary).map(function (s) {
      return { label: s.label || "", value: s.value, trend: s.trend, sub: s.sub };
    });
    return { kind: "kpi", summary: summary, rawView: v };
  }
  function _adaptView(cat, v) {
    v = v || {};
    var kind = cat.kind;
    if (kind === "summary" || kind === "bigkpi" || kind === "gauge") return _adaptSummary(v);
    if (kind === "table") {
      var tb = cat.tableIndex != null
        ? _asList(v.tables)[cat.tableIndex]
        : (_asList(v.tables)[0] || { columns: v.columns, rows: v.rows });
      return _adaptTable(tb);
    }
    if (kind === "lights") {
      var lt = _asList(v.tables)[0] || {};
      var rows = _asList(v.rows).length ? v.rows : _asList(lt.rows);
      if (!rows.length && _asList(v.summary).length) {
        rows = v.summary.slice(0, 24).map(function (s) { return { name: s.label, status: "正常" }; });
      }
      return { kind: "table", columns: _asList(lt.columns), rows: _asList(rows), rawView: v };
    }
    if (kind === "rank" || kind === "spark") {
      var ch = _asList(v.charts)[cat.chartIndex || 0] || _asList(v.charts)[0];
      var out = _adaptChart(ch);
      out.rawView = v;
      return out;
    }
    if (kind === "echart2d") {
      var ch2 = _asList(v.charts)[cat.chartIndex || 0] || _asList(v.charts)[0];
      if (!ch2) return { kind: "empty", desc: "该图表暂不可用", rawView: v };
      var s = _adaptChart(ch2);
      s.rawView = v;
      return s;
    }
    var chart = _asList(v.charts)[cat.chartIndex || 0] || _asList(v.charts)[0];
    if (chart) {
      var cs = _adaptChart(chart);
      cs.rawView = v;
      return cs;
    }
    if (_asList(v.rows).length) {
      var ct = _adaptTable({ columns: v.columns, rows: v.rows });
      ct.rawView = v;
      return ct;
    }
    return { kind: "empty", desc: "暂无可展示数据", rawView: v };
  }
  function _adaptStatic(staticData) {
    if (staticData == null) return { kind: "empty", desc: "未配置静态数据" };
    if (Array.isArray(staticData)) {
      if (!staticData.length) return { kind: "empty", desc: "静态数据为空" };
      if (typeof staticData[0] === "number") {
        return _adaptChart({ type: "bar", labels: staticData.map(function (_, i) { return String(i + 1); }), values: staticData });
      }
      if (staticData[0] && typeof staticData[0] === "object") return _adaptTable({ rows: staticData });
      return { kind: "series", values: [], labels: [], staticValue: staticData };
    }
    if (typeof staticData === "object") {
      if (staticData.kind) return Object.assign({}, staticData);
      if (Array.isArray(staticData.summary)) return _adaptSummary(staticData);
      if (Array.isArray(staticData.rows)) return _adaptTable(staticData);
      if (Array.isArray(staticData.values)) return _adaptChart(staticData);
      if (Array.isArray(staticData.labels) && Array.isArray(staticData.series)) {
        var first = staticData.series[0] || {};
        return _adaptChart({
          type: staticData.type || first.type || "line",
          labels: staticData.labels, values: first.values || [], title: staticData.title
        });
      }
      return { kind: "static", value: staticData };
    }
    return { kind: "static", value: staticData };
  }

  function _clonePayload(payload) {
    var out = Object.assign({}, payload || {});
    if (Array.isArray(payload && payload.labels)) out.labels = payload.labels.slice();
    if (Array.isArray(payload && payload.values)) out.values = payload.values.slice();
    if (Array.isArray(payload && payload.series)) {
      out.series = payload.series.map(function (s) {
        return {
          name: s.name, labels: (s.labels || []).slice(), values: (s.values || []).slice()
        };
      });
    }
    if (Array.isArray(payload && payload.rows)) {
      out.rows = payload.rows.map(function (r) { return Object.assign({}, r); });
    }
    if (Array.isArray(payload && payload.columns)) {
      out.columns = payload.columns.map(function (c) { return Object.assign({}, c); });
    }
    if (Array.isArray(payload && payload.summary)) {
      out.summary = payload.summary.map(function (s) { return Object.assign({}, s); });
    }
    return out;
  }
  function _matchOp(v, op, target) {
    if (op === "contains") return String(v == null ? "" : v).indexOf(String(target)) >= 0;
    if (op === "ne") return String(v) !== String(target);
    if (op === "gt") return Number(v) > Number(target);
    if (op === "gte") return Number(v) >= Number(target);
    if (op === "lt") return Number(v) < Number(target);
    if (op === "lte") return Number(v) <= Number(target);
    return String(v) === String(target);
  }
  function _applyTransform(payload, tr) {
    if (!payload || !tr || typeof tr !== "object") return payload;
    var out = _clonePayload(payload);
    var filter = tr.filter && typeof tr.filter === "object" ? tr.filter : null;
    if (out.kind === "series") {
      var labels = (out.labels || []).slice(), values = (out.values || []).slice();
      if (filter) {
        var nl = [], nv = [];
        for (var i = 0; i < labels.length; i++) {
          if (_matchOp(labels[i], filter.op, filter.value)) { nl.push(labels[i]); nv.push(values[i]); }
        }
        labels = nl; values = nv;
      }
      if (tr.sort === "asc" || tr.sort === "desc") {
        var pairs = labels.map(function (l, k) { return { l: l, v: values[k] }; });
        pairs.sort(function (a, b) { return tr.sort === "asc" ? a.v - b.v : b.v - a.v; });
        labels = pairs.map(function (x) { return x.l; });
        values = pairs.map(function (x) { return x.v; });
      }
      if (tr.limit > 0) { labels = labels.slice(0, tr.limit); values = values.slice(0, tr.limit); }
      out.labels = labels; out.values = values;
      out.series = [{ name: (out.series && out.series[0] && out.series[0].name) || out.title || "",
        labels: labels, values: values }];
    } else if (out.kind === "table") {
      var rows = (out.rows || []).slice();
      if (filter && filter.field) {
        rows = rows.filter(function (r) { return _matchOp(r[filter.field], filter.op, filter.value); });
      }
      if ((tr.sort === "asc" || tr.sort === "desc") && rows.length) {
        var field = tr.field;
        if (!field) {
          var keys = Object.keys(rows[0]);
          for (var j = 0; j < keys.length; j++) {
            if (_finite(rows[0][keys[j]]) !== null) { field = keys[j]; break; }
          }
        }
        if (field) {
          rows.sort(function (a, b) {
            var av = Number(a[field]), bv = Number(b[field]);
            if (!isFinite(av) || !isFinite(bv)) {
              av = String(a[field] == null ? "" : a[field]);
              bv = String(b[field] == null ? "" : b[field]);
              return tr.sort === "asc" ? (av < bv ? -1 : av > bv ? 1 : 0) : (av > bv ? -1 : av < bv ? 1 : 0);
            }
            return tr.sort === "asc" ? av - bv : bv - av;
          });
        }
      }
      if (tr.limit > 0) rows = rows.slice(0, tr.limit);
      out.rows = rows;
    } else if (out.kind === "kpi") {
      var summary = (out.summary || []).slice();
      if (filter && filter.field) {
        summary = summary.filter(function (s) { return _matchOp(s[filter.field], filter.op, filter.value); });
      }
      if ((tr.sort === "asc" || tr.sort === "desc") && summary.length) {
        summary.sort(function (a, b) {
          return tr.sort === "asc" ? _numOf(a.value) - _numOf(b.value) : _numOf(b.value) - _numOf(a.value);
        });
      }
      if (tr.limit > 0) summary = summary.slice(0, tr.limit);
      out.summary = summary;
    }
    return out;
  }

  function _fetchServer(cat, params, ctx) {
    var kind = cat.kind;
    if (kind === "topo") {
      var q = "mode=" + encodeURIComponent(cat.mode || "global") +
        "&depth=" + encodeURIComponent(params.depth || "1");
      if (params.sys) q += "&ci=" + encodeURIComponent(params.sys);
      return http("/api/ext/topology?" + q).then(function (td) {
        return { kind: "topo", topology: (td && td.topology) || {}, rawView: td };
      });
    }
    if (kind === "frame") {
      return Promise.resolve({ kind: "frame", url: cat.url || "" });
    }
    if (kind === "echart3d") {
      var sub3 = cat.sub || "alert_heat";
      var h3 = parseInt(params.hours, 10) || 24;
      var hasFilter = params.system || params.dept || params.level || params.metric_key;
      if (hasFilter) {
        var q3 = "?hours=" + h3;
        if (params.system) q3 += "&system=" + encodeURIComponent(params.system);
        if (params.dept) q3 += "&dept=" + encodeURIComponent(params.dept);
        if (params.level) q3 += "&level=" + encodeURIComponent(params.level);
        if (params.metric_key) q3 += "&metric_key=" + encodeURIComponent(params.metric_key);
        return http("/api/ext/screen/3d/" + sub3 + q3).then(function (dd) {
          return { kind: "echart3d", sub: sub3, echart3d: dd || null };
        });
      }
      return ensure3DBatch(h3, true, ctx && ctx.cycle).then(function (batch) {
        return { kind: "echart3d", sub: sub3, echart3d: (batch && batch[sub3]) || null };
      });
    }
    return fetchView(cat.module, cat.sub, params, { fresh: true }).then(function (v) {
      return _adaptView(cat, v);
    });
  }

  function loadComponentData(comp, ctx) {
    ctx = ctx || {};
    var data = comp.data || {};
    if (data.static != null) {
      return Promise.resolve(_applyTransform(_adaptStatic(data.static), data.transform));
    }
    var source = data.source;
    var cat = SOURCES[source];
    if (!cat) {
      return Promise.reject(new Error("未知数据源：" + (source || "(空)")));
    }
    var params = _resolveParams(comp, ctx);
    if (cat.needsSys && !params.sys) {
      return Promise.resolve({
        kind: "empty",
        desc: "请在组件设置中选择系统，或点击带系统列的表格行进行联动"
      });
    }
    var cycleId = (ctx.cycle != null) ? ctx.cycle : beginCycle();
    if (cycleId !== _dataCycle.id) { _dataCycle.id = cycleId; _dataCycle.cache = {}; }
    var ikey = _reqKey(source, params);
    var ckey = cycleId + "|" + ikey;
    if (_dataCycle.cache[ckey]) return _dataCycle.cache[ckey];
    if (_inflight[ikey]) {
      _dataCycle.cache[ckey] = _inflight[ikey];
      return _inflight[ikey];
    }
    var job = _fetchServer(cat, params, ctx).then(function (payload) {
      delete _inflight[ikey];
      return _applyTransform(payload, data.transform);
    }).catch(function (err) {
      delete _inflight[ikey];
      delete _dataCycle.cache[ckey];
      throw err;
    });
    _inflight[ikey] = job;
    _dataCycle.cache[ckey] = job;
    return job;
  }

  // =====================================================================
  //  刷新调度：单 1s 时钟，组件 refreshSec 优先、页面 refreshSec 兜底
  // =====================================================================
  function componentRefreshSec(comp, page) {
    var data = (comp && comp.data) || {};
    if (Object.prototype.hasOwnProperty.call(data, "refreshSec") && data.refreshSec != null) {
      return Math.max(0, parseInt(data.refreshSec, 10) || 0);
    }
    return Math.max(0, parseInt((page && page.refreshSec), 10) || 0);
  }

  function scheduleRefresh(pages, ctx) {
    ctx = ctx || {};
    pages = _asList(pages);
    if (ctx._bsScheduler && ctx._bsScheduler.stop) ctx._bsScheduler.stop();
    if (_activeSched && _activeSched.stop) _activeSched.stop();
    var lastRun = {}, timer = null, stopped = false;
    function scan(force) {
      if (stopped) return;
      if (doc.hidden && !force) return;           // 隐藏标签页暂停请求
      var now = Date.now();
      var due = [];
      pages.forEach(function (page) {
        if (ctx.pageId && page.id !== ctx.pageId) return;
        _asList(page.components).forEach(function (comp) {
          if (!comp || comp.hidden || !comp.id) return;
          var sec = componentRefreshSec(comp, page);
          if (!sec) return;
          var key = page.id + ":" + comp.id;
          if (!lastRun[key]) { lastRun[key] = now; return; }
          if (now - lastRun[key] >= sec * 1000) {
            lastRun[key] = now;
            due.push(comp);
          }
        });
      });
      if (!due.length) return;
      ctx.cycle = (ctx.cycle || 0) + 1;            // 一次扫描一个周期：同 source+params 去重
      if (typeof ctx.onCycle === "function") { try { ctx.onCycle(ctx.cycle); } catch (e) {} }
      due.forEach(function (comp) {
        try {
          if (typeof ctx.refreshComponent === "function") ctx.refreshComponent(comp);
        } catch (e) { /* 单组件失败不拖垮整页 */ }
      });
    }
    function onVisible() { if (!doc.hidden) scan(true); }
    timer = setInterval(function () { scan(false); }, 1000);
    doc.addEventListener("visibilitychange", onVisible);
    var api = {
      stop: function () {
        stopped = true;
        if (timer) clearInterval(timer);
        timer = null;
        doc.removeEventListener("visibilitychange", onVisible);
        if (ctx._bsScheduler === api) ctx._bsScheduler = null;
        if (_activeSched === api) _activeSched = null;
      },
      tick: function () { scan(true); }
    };
    ctx._bsScheduler = api;
    _activeSched = api;
    return api;
  }

  // =====================================================================
  //  渲染器注册表：18 核心 + 4 扩展 + 3 兼容
  // =====================================================================
  function _props(ctx) { return (ctx.comp && ctx.comp.props) || {}; }
  function _style(ctx) { return (ctx.comp && ctx.comp.style) || {}; }
  function _num(v, fb) { var n = Number(v); return isFinite(n) ? n : fb; }
  function _pad(n) { return (n < 10 ? "0" : "") + n; }
  function _pct(v, max, min) {
    var n = _num(v, 0), mx = _num(max, 100), mn = _num(min, 0);
    if (mx === mn) return 0;
    return Math.max(0, Math.min(100, (n - mn) / (mx - mn) * 100));
  }
  function _uid(ctx, suffix) {
    return "bs-" + String((ctx.comp && ctx.comp.id) || "x").replace(/[^A-Za-z0-9_-]/g, "_") + "-" + suffix;
  }
  function _stageScale(el, ctx) {
    var st = el && el.closest ? el.closest(".bs-stage") : null;
    var s = st ? parseFloat(st.getAttribute("data-scale")) : NaN;
    if (isFinite(s) && s > 0) return s;
    return _num(ctx && ctx.scale, 1);
  }
  function _themeColors(ctx) {
    var theme = (ctx && ctx.theme) || {};
    var cs = global.getComputedStyle ? global.getComputedStyle(ctx.el) : null;
    function read(name, fb) {
      try {
        var v = cs ? String(cs.getPropertyValue(name) || "").trim() : "";
        return v || fb;
      } catch (e) { return fb; }
    }
    return {
      accent: read("--bs-accent", theme.accent || BRAND2),
      text: read("--bs-text", theme.text || "#e7efec"),
      muted: read("--bs-muted", theme.muted || "#94a9a1"),
      border: read("--bs-border", theme.border || "#2a3a35"),
      panel: read("--bs-panel", theme.panel || "#13201b"),
      danger: read("--ds-danger", "#D94B3D"),
      warn: read("--ds-warn", "#E9871A"),
      ok: read("--ds-ok", "#5E9C7C"),
      palette: PALETTE.slice()
    };
  }
  function _chartCanvas(ctx, draw) {
    var el = ctx.el;
    var w = Math.max(40, el.clientWidth || 320);
    var h = Math.max(30, el.clientHeight || 180);
    el.innerHTML = "";
    var cv = doc.createElement("canvas");
    cv.className = "bs-canvas";
    el.appendChild(cv);
    function paint(scale) {
      var dpr = (global.devicePixelRatio || 1) * Math.min(Math.max(Number(scale) || 1, 0.4), 2);
      cv.width = Math.max(1, Math.round(w * dpr));
      cv.height = Math.max(1, Math.round(h * dpr));
      cv.style.width = w + "px";
      cv.style.height = h + "px";
      var g = cv.getContext("2d");
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      draw(g, w, h);
    }
    cv._bsDraw = paint;
    paint(_stageScale(el, ctx));
    return cv;
  }
  function _gridLines(g, w, h, padL, padT, padB, padR, min, max, colors) {
    g.strokeStyle = _rgba(colors.border, 0.55);
    g.lineWidth = 1;
    g.font = "10px sans-serif";
    g.textAlign = "right";
    g.textBaseline = "middle";
    for (var i = 0; i <= 3; i++) {
      var y = padT + (h - padT - padB) * i / 3;
      g.beginPath();
      g.moveTo(padL, y + .5);
      g.lineTo(w - padR, y + .5);
      g.stroke();
      var val = max - (max - min) * i / 3;
      g.fillStyle = colors.muted;
      g.fillText(_shortNum(val), padL - 4, y);
    }
    g.textBaseline = "alphabetic";
  }
  function _shortNum(v) {
    var n = Number(v);
    if (!isFinite(n)) return "-";
    var a = Math.abs(n);
    if (a >= 1e8) return (n / 1e8).toFixed(1) + "亿";
    if (a >= 1e4) return (n / 1e4).toFixed(1) + "万";
    if (a >= 1000) return n.toFixed(0);
    return (Math.round(n * 10) / 10) + "";
  }
  function _tracePath(g, pts, smooth) {
    g.beginPath();
    if (!pts.length) return;
    g.moveTo(pts[0].x, pts[0].y);
    if (smooth && pts.length > 2) {
      for (var i = 1; i < pts.length - 1; i++) {
        var xc = (pts[i].x + pts[i + 1].x) / 2;
        var yc = (pts[i].y + pts[i + 1].y) / 2;
        g.quadraticCurveTo(pts[i].x, pts[i].y, xc, yc);
      }
      g.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
    } else {
      for (var j = 1; j < pts.length; j++) g.lineTo(pts[j].x, pts[j].y);
    }
  }
  function _drawLineChart(g, w, h, series, opt) {
    var colors = opt.colors;
    var labels = (series[0] && series[0].labels) || [];
    var padL = 38, padR = 12, padT = 12, padB = 22;
    var max = -Infinity, min = Infinity;
    series.forEach(function (s) {
      (s.values || []).forEach(function (v) {
        var n = _num(v, 0);
        if (n > max) max = n;
        if (n < min) min = n;
      });
    });
    if (!isFinite(max)) { max = 1; min = 0; }
    if (opt.yMax != null && isFinite(opt.yMax)) max = Math.max(max, Number(opt.yMax));
    if (opt.yMin != null && isFinite(opt.yMin)) min = Math.min(min, Number(opt.yMin));
    max = Math.max(max, 0);
    min = Math.min(min, 0);
    if (max === min) max = min + 1;
    _gridLines(g, w, h, padL, padT, padB, padR, min, max, colors);
    function X(i) {
      return padL + (labels.length <= 1 ? (w - padL - padR) / 2 : i * (w - padL - padR) / (labels.length - 1));
    }
    function Y(v) {
      return padT + (h - padT - padB) * (1 - (_num(v, 0) - min) / (max - min));
    }
    var step = Math.max(1, Math.ceil(labels.length / 6));
    g.fillStyle = colors.muted;
    g.font = "10px sans-serif";
    g.textAlign = "center";
    for (var li = 0; li < labels.length; li += step) {
      var lx = X(li);
      var lab = String(labels[li] == null ? "" : labels[li]);
      if (lab.length > 9) lab = lab.slice(0, 9) + "…";
      g.fillText(lab, lx, h - 6);
    }
    series.forEach(function (s, si) {
      var color = (opt.colors.palette && opt.colors.palette[si]) || colors.accent;
      var pts = (s.values || []).map(function (v, i) { return { x: X(i), y: Y(v) }; });
      if (!pts.length) return;
      if (opt.area) {
        _tracePath(g, pts, opt.smooth);
        g.lineTo(pts[pts.length - 1].x, h - padB);
        g.lineTo(pts[0].x, h - padB);
        g.closePath();
        var grad = g.createLinearGradient(0, padT, 0, h - padB);
        grad.addColorStop(0, _rgba(color, 0.42));
        grad.addColorStop(1, _rgba(color, 0.02));
        g.fillStyle = grad;
        g.fill();
      }
      _tracePath(g, pts, opt.smooth);
      g.strokeStyle = color;
      g.lineWidth = 2;
      g.lineJoin = "round";
      g.stroke();
      if (opt.points) {
        g.fillStyle = color;
        pts.forEach(function (pt) {
          g.beginPath();
          g.arc(pt.x, pt.y, 2.4, 0, Math.PI * 2);
          g.fill();
        });
      }
    });
    if (opt.unit) {
      g.fillStyle = colors.muted;
      g.textAlign = "left";
      g.fillText(opt.unit, 4, 10);
    }
  }
  function _drawBarChart(g, w, h, labels, values, opt) {
    var colors = opt.colors;
    var padL = 38, padR = 12, padT = 12;
    var padB = labels.length > 6 ? 38 : 22;
    var max = Math.max.apply(null, values.concat([0]));
    if (max <= 0) max = 1;
    _gridLines(g, w, h, padL, padT, padB, padR, 0, max, colors);
    var n = values.length || 1;
    var cw = w - padL - padR;
    var gap = _num(opt.gap, 6);
    var bw = Math.min(_num(opt.maxBarWidth, 42), Math.max(4, cw / n - gap));
    g.textAlign = "center";
    g.font = "10px sans-serif";
    values.forEach(function (v, i) {
      var x = padL + i * (cw / n) + (cw / n - bw) / 2;
      var bh = Math.max(1, (h - padT - padB) * (_num(v, 0) / max));
      var y = h - padB - bh;
      var color = (opt.colors.palette && opt.colors.palette[i % opt.colors.palette.length]) || colors.accent;
      var grad = g.createLinearGradient(0, y, 0, h - padB);
      grad.addColorStop(0, color);
      grad.addColorStop(1, _rgba(color, 0.35));
      g.fillStyle = grad;
      g.fillRect(x, y, bw, bh);
      if (opt.showValues) {
        g.fillStyle = colors.text;
        g.fillText(_shortNum(v), x + bw / 2, y - 4);
      }
      var lab = String(labels[i] == null ? "" : labels[i]);
      if (lab.length > 7) lab = lab.slice(0, 7) + "…";
      g.fillStyle = colors.muted;
      if (labels.length > 6) {
        g.save();
        g.translate(x + bw / 2, h - padB + 10);
        g.rotate(-Math.PI / 5);
        g.textAlign = "right";
        g.fillText(lab, 0, 0);
        g.restore();
      } else {
        g.fillText(lab, x + bw / 2, h - 6);
      }
    });
    if (opt.unit) {
      g.fillStyle = colors.muted;
      g.textAlign = "left";
      g.fillText(opt.unit, 4, 10);
    }
  }
  function _drawPieChart(g, w, h, labels, values, opt) {
    var colors = opt.colors;
    var total = 0;
    values.forEach(function (v) { total += Math.max(0, _num(v, 0)); });
    if (total <= 0) total = 1;
    var legendW = opt.showLegend && labels.length ? Math.min(150, w * 0.36) : 0;
    var cx = (w - legendW) / 2, cy = h / 2;
    var r = Math.max(12, Math.min(w - legendW, h) / 2 - 8);
    var inner = opt.donut ? r * Math.max(0.15, Math.min(0.9, _num(opt.innerRadius, 0.58))) : 0;
    var maxV = Math.max.apply(null, values.concat([1]));
    var ang = -Math.PI / 2;
    var palette = colors.palette && colors.palette.length ? colors.palette : [colors.accent];
    values.forEach(function (v, i) {
      var val = Math.max(0, _num(v, 0));
      var a2 = ang + val / total * Math.PI * 2;
      var rr = opt.rose ? r * (0.55 + 0.45 * val / maxV) : r;
      g.beginPath();
      g.moveTo(cx, cy);
      g.arc(cx, cy, rr, ang, a2);
      g.closePath();
      g.fillStyle = (opt.rawColors && opt.rawColors[i]) || palette[i % palette.length] || colors.accent;
      g.fill();
      if (opt.showLabels && val / total > 0.05) {
        var mid = (ang + a2) / 2;
        g.fillStyle = "#fff";
        g.font = "10px sans-serif";
        g.textAlign = "center";
        g.fillText(_shortNum(val), cx + Math.cos(mid) * r * 0.68, cy + Math.sin(mid) * r * 0.68 + 3);
      }
      ang = a2;
    });
    if (opt.donut) {
      g.beginPath();
      g.arc(cx, cy, inner, 0, Math.PI * 2);
      g.fillStyle = colors.panel;
      g.fill();
      if (opt.centerText) {
        g.fillStyle = colors.text;
        g.font = "600 " + Math.max(12, Math.round(inner * 0.34)) + "px sans-serif";
        g.textAlign = "center";
        g.textBaseline = "middle";
        g.fillText(String(opt.centerText), cx, cy);
        g.textBaseline = "alphabetic";
      }
    }
    if (legendW) {
      var lx = w - legendW + 8;
      var ly = Math.max(16, cy - labels.length * 8);
      g.font = "10px sans-serif";
      g.textAlign = "left";
      labels.slice(0, 10).forEach(function (l, i) {
        var col = (opt.rawColors && opt.rawColors[i]) || palette[i % palette.length] || colors.accent;
        g.fillStyle = col;
        g.fillRect(lx, ly - 8, 8, 8);
        g.fillStyle = colors.muted;
        var text = String(l == null ? "" : l);
        if (text.length > 10) text = text.slice(0, 10) + "…";
        g.fillText(text + " " + _shortNum(values[i]), lx + 12, ly);
        ly += 16;
      });
    }
  }

  var RENDERERS = {};

  RENDERERS["metric-card"] = function (ctx) {
    var p = _props(ctx);
    var items = (ctx.data && ctx.data.summary) || [];
    if (!items.length) { ctx.setState("empty", "暂无 KPI 数据"); return; }
    var cols = Math.max(1, parseInt(p.columns, 10) || Math.min(4, items.length));
    var wrap = doc.createElement("div");
    wrap.className = "bs-metrics";
    wrap.style.setProperty("--bs-cols", String(cols));
    var suffix = p.suffix != null ? String(p.suffix) : (p.unit != null ? String(p.unit) : "");
    items.forEach(function (it) {
      var cell = doc.createElement("div");
      cell.className = "bs-metric";
      var v = doc.createElement("div"); v.className = "v";
      v.textContent = (p.prefix || "") + (it.value == null ? "-" : it.value) + suffix;
      var l = doc.createElement("div"); l.className = "l"; l.textContent = it.label || "";
      cell.appendChild(v); cell.appendChild(l);
      if (p.showTrend !== false && (it.trend || it.sub)) {
        var s = doc.createElement("div"); s.className = "s";
        s.textContent = it.trend || it.sub;
        cell.appendChild(s);
      }
      wrap.appendChild(cell);
    });
    ctx.el.appendChild(wrap);
  };

  function _lineRenderer(areaMode) {
    return function (ctx) {
      var d = ctx.data || {};
      var p = _props(ctx);
      var values = d.values || [];
      if (!values.length) { ctx.setState("empty", "暂无趋势数据"); return; }
      var colors = _themeColors(ctx);
      var series = (d.series && d.series.length) ? d.series
        : [{ name: d.title || "", labels: d.labels || [], values: values }];
      _chartCanvas(ctx, function (g, w, h) {
        _drawLineChart(g, w, h, series, {
          smooth: p.smooth !== false,
          points: !!p.showPoints,
          area: areaMode,
          colors: colors,
          unit: p.unit || "",
          yMin: p.yMin,
          yMax: p.yMax
        });
      });
    };
  }
  RENDERERS["line"] = _lineRenderer(false);
  RENDERERS["area"] = _lineRenderer(true);

  RENDERERS["bar"] = function (ctx) {
    var p = _props(ctx);
    if (p.horizontal) { RENDERERS["hbar"](ctx); return; }
    var d = ctx.data || {};
    var values = d.values || [];
    if (!values.length) { ctx.setState("empty", "暂无图表数据"); return; }
    var colors = _themeColors(ctx);
    _chartCanvas(ctx, function (g, w, h) {
      _drawBarChart(g, w, h, d.labels || [], values, {
        showValues: !!p.showValues,
        maxBarWidth: p.maxBarWidth,
        gap: p.gap,
        colors: colors,
        unit: p.unit || ""
      });
    });
  };

  RENDERERS["hbar"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    var labels = (d.labels || []).slice();
    var values = (d.values || []).slice();
    if (!values.length) { ctx.setState("empty", "暂无排行数据"); return; }
    var maxItems = Math.max(1, parseInt(p.maxItems, 10) || labels.length || values.length);
    var max = Math.max.apply(null, values.concat([1]));
    var wrap = doc.createElement("div");
    wrap.className = "bs-hbars";
    wrap.style.setProperty("--bs-barh", Math.max(4, _num(p.barHeight, 8)) + "px");
    labels.slice(0, maxItems).forEach(function (l, i) {
      var val = _num(values[i], 0);
      var row = doc.createElement("div"); row.className = "bs-hbar";
      var t = doc.createElement("span"); t.className = "t"; t.title = String(l); t.textContent = l;
      var track = doc.createElement("span"); track.className = "track";
      var fill = doc.createElement("i"); fill.className = "fill";
      fill.style.width = Math.max(1, Math.min(100, val / max * 100)) + "%";
      track.appendChild(fill);
      var v = doc.createElement("span"); v.className = "v"; v.textContent = _shortNum(val);
      row.appendChild(t); row.appendChild(track); row.appendChild(v);
      wrap.appendChild(row);
    });
    ctx.el.appendChild(wrap);
  };

  RENDERERS["pie"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    if (!(d.values || []).length) { ctx.setState("empty", "暂无分布数据"); return; }
    var colors = _themeColors(ctx);
    _chartCanvas(ctx, function (g, w, h) {
      _drawPieChart(g, w, h, d.labels || [], d.values || [], {
        colors: colors, rawColors: d.colors,
        showLegend: p.showLegend !== false,
        showLabels: !!p.showLabels,
        rose: !!p.rose
      });
    });
  };

  RENDERERS["donut"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    if (!(d.values || []).length) { ctx.setState("empty", "暂无分布数据"); return; }
    var colors = _themeColors(ctx);
    var total = 0;
    (d.values || []).forEach(function (v) { total += _num(v, 0); });
    var center = p.centerText;
    if (center === true) center = _shortNum(total);
    _chartCanvas(ctx, function (g, w, h) {
      _drawPieChart(g, w, h, d.labels || [], d.values || [], {
        colors: colors, rawColors: d.colors,
        donut: true, innerRadius: p.innerRadius,
        centerText: center || "",
        showLegend: p.showLegend !== false
      });
    });
  };

  RENDERERS["table"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    var columns = (d.columns || []).slice();
    var rows = (d.rows || []).slice();
    if (!columns.length && rows.length && rows[0] && typeof rows[0] === "object") {
      columns = Object.keys(rows[0]).map(function (k) { return { key: k, title: k }; });
    }
    if (!columns.length) { ctx.setState("empty", "暂无表格数据"); return; }
    var maxRows = Math.max(1, parseInt(p.maxRows, 10) || rows.length || 20);
    var sysKey = (ctx.linkage && ctx.linkage.enabled) ? findSysKey(columns) : null;
    var wrap = doc.createElement("div");
    wrap.className = "bs-table-wrap";
    var table = doc.createElement("table");
    table.className = "bs-table" + (p.stripe ? " stripe" : "");
    if (p.showHeader !== false) {
      var thead = doc.createElement("thead");
      var htr = doc.createElement("tr");
      columns.forEach(function (c) {
        var th = doc.createElement("th");
        th.textContent = c.title || c.key;
        htr.appendChild(th);
      });
      thead.appendChild(htr);
      table.appendChild(thead);
    }
    var tbody = doc.createElement("tbody");
    rows.slice(0, maxRows).forEach(function (r) {
      var tr = doc.createElement("tr");
      var sysVal = sysKey ? String(r[sysKey] == null ? "" : r[sysKey]) : "";
      if (sysKey && sysVal) {
        tr.className = "bs-linkable";
        tr.setAttribute("data-sys", sysVal);
        tr.title = "点击联动钻取组件：" + sysVal;
      }
      columns.forEach(function (c) {
        var td = doc.createElement("td");
        var val = r[c.key];
        td.textContent = val == null ? "" : String(val);
        td.title = td.textContent;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    if (sysKey) {
      table.addEventListener("click", function (e) {
        var tr = e.target && e.target.closest ? e.target.closest("tr[data-sys]") : null;
        if (!tr) return;
        setLinkedSys(tr.getAttribute("data-sys"), true);
      });
    }
    wrap.appendChild(table);
    ctx.el.appendChild(wrap);
    highlightRows();
  };

  RENDERERS["scroll-list"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    var columns = (d.columns || []).slice();
    var rows = (d.rows || []).slice();
    if (!columns.length && rows.length && rows[0] && typeof rows[0] === "object") {
      columns = Object.keys(rows[0]).map(function (k) { return { key: k, title: k }; });
    }
    if (!rows.length || !columns.length) { ctx.setState("empty", "暂无轮播数据"); return; }
    var rowH = Math.max(16, _num(p.rowHeight, 28));
    var speed = Math.max(4, _num(p.speed, 30));
    var outer = doc.createElement("div");
    outer.className = "bs-scroll";
    var track = doc.createElement("div");
    track.className = "bs-scroll-track";
    function addRows(list) {
      list.forEach(function (r) {
        var row = doc.createElement("div");
        row.className = "bs-srow";
        row.style.gridTemplateColumns = "repeat(" + columns.length + ",minmax(0,1fr))";
        row.style.minHeight = rowH + "px";
        columns.forEach(function (c) {
          var span = doc.createElement("span");
          var val = r[c.key];
          span.textContent = val == null ? "" : String(val);
          span.title = span.textContent;
          row.appendChild(span);
        });
        track.appendChild(row);
      });
    }
    addRows(rows);
    addRows(rows);
    var totalH = rows.length * rowH;
    track.style.setProperty("--bs-scroll-dur", Math.max(6, Math.round(totalH / speed)) + "s");
    if (p.pauseOnHover !== false) outer.classList.add("bs-scroll-hover");
    outer.appendChild(track);
    ctx.el.appendChild(outer);
  };

  RENDERERS["text"] = function (ctx) {
    var p = _props(ctx);
    var text = p.text != null ? p.text : ((ctx.data && ctx.data.value) != null ? ctx.data.value : "");
    if (text === "" || text == null) { ctx.setState("empty", "文本内容为空"); return; }
    var el = doc.createElement("div");
    el.className = "bs-text" + (p.scroll ? " bs-marquee" : "");
    el.style.textAlign = p.align || "left";
    if (p.lineHeight) el.style.lineHeight = p.lineHeight;
    el.textContent = String(text);
    ctx.el.appendChild(el);
  };

  function _weekText(d) {
    return "星期" + "日一二三四五六".charAt(d.getDay());
  }
  function _dateText(d, fmt) {
    fmt = fmt || "YYYY-MM-DD";
    return fmt.replace(/YYYY/g, String(d.getFullYear()))
      .replace(/MM/g, _pad(d.getMonth() + 1))
      .replace(/DD/g, _pad(d.getDate()));
  }
  function _clockText(d, fmt) {
    fmt = fmt || "HH:mm:ss";
    var H = d.getHours(), h12 = H % 12 || 12, ap = H >= 12 ? "PM" : "AM";
    return fmt.replace(/HH/g, _pad(H)).replace(/hh/g, _pad(h12))
      .replace(/mm/g, _pad(d.getMinutes()))
      .replace(/ss/g, _pad(d.getSeconds()))
      .replace(/A/g, ap);
  }

  RENDERERS["clock"] = function (ctx) {
    var p = _props(ctx);
    var wrap = doc.createElement("div");
    wrap.className = "bs-clock";
    var t = doc.createElement("div"); t.className = "t";
    var dline = doc.createElement("div"); dline.className = "d";
    wrap.appendChild(t);
    if (p.showDate !== false) wrap.appendChild(dline);
    function tick() {
      var now = new Date();
      t.textContent = _clockText(now, p.format || "HH:mm:ss");
      if (p.showDate !== false) {
        dline.textContent = _dateText(now, "YYYY-MM-DD") + (p.showWeek !== false ? " " + _weekText(now) : "");
      }
    }
    tick();
    var iv = setInterval(tick, 1000);
    ctx.el.appendChild(wrap);
    return function () { clearInterval(iv); };
  };

  RENDERERS["date"] = function (ctx) {
    var p = _props(ctx);
    var wrap = doc.createElement("div");
    wrap.className = "bs-date";
    var t = doc.createElement("div"); t.className = "t";
    var dline = doc.createElement("div"); dline.className = "d";
    wrap.appendChild(t); wrap.appendChild(dline);
    function tick() {
      var now = new Date();
      t.textContent = _dateText(now, p.format || "YYYY-MM-DD");
      dline.textContent = _weekText(now);
    }
    tick();
    var iv = setInterval(tick, 30000);
    ctx.el.appendChild(wrap);
    return function () { clearInterval(iv); };
  };

  function _ringSvg(ctx, pct, title, valueText, opts) {
    var colors = _themeColors(ctx);
    opts = opts || {};
    var color = opts.color || colors.accent;
    var R = 42, C = 2 * Math.PI * R, off = C * (1 - Math.max(0, Math.min(100, pct)) / 100);
    var stroke = Math.max(3, _num(opts.ringWidth, 9));
    return '<svg viewBox="0 0 120 120" preserveAspectRatio="xMidYMid meet">' +
      '<circle cx="60" cy="60" r="' + R + '" fill="none" stroke="' + colors.border + '" stroke-width="' + stroke + '"/>' +
      '<circle cx="60" cy="60" r="' + R + '" fill="none" stroke="' + color + '" stroke-width="' + stroke + '" ' +
      'stroke-linecap="round" stroke-dasharray="' + C.toFixed(1) + '" stroke-dashoffset="' + off.toFixed(1) + '" ' +
      'transform="rotate(-90 60 60)"/>' +
      '<text x="60" y="57" text-anchor="middle" class="cap" fill="' + colors.text + '">' + esc(valueText) + "</text>" +
      '<text x="60" y="74" text-anchor="middle" class="cap2" fill="' + colors.muted + '">' + esc(title) + "</text>" +
      "</svg>";
  }

  RENDERERS["progress"] = function (ctx) {
    var p = _props(ctx);
    var d = ctx.data || {};
    var value = p.value != null ? p.value : d.value;
    if (value == null && d.summary && d.summary.length) value = d.summary[0].value;
    if (value == null) { ctx.setState("empty", "未配置进度值"); return; }
    var max = _num(p.max, 100), min = _num(p.min, 0);
    var pct = _pct(value, max, min);
    var wrap = doc.createElement("div");
    wrap.className = "bs-gauge";
    wrap.innerHTML = _ringSvg(ctx, pct, p.label || "", p.showValue === false ? "" : _shortNum(value), {
      ringWidth: p.ringWidth
    });
    ctx.el.appendChild(wrap);
  };

  function _liquidColor(p, pct, colors) {
    var th = _asList(p.thresholds);
    var out = colors.accent;
    th.forEach(function (t) {
      if (!t) return;
      if (typeof t === "number" && pct >= t) out = colors.warn;
      else if (t.value != null && pct >= _num(t.value, 1e9)) out = t.color || colors.warn;
    });
    return out;
  }
  function _wavePath(y, amp, len, phase) {
    var d = "M0," + y.toFixed(1);
    for (var x = 0; x <= 200; x += 4) {
      var yy = y + Math.sin((x / len + phase) * Math.PI * 2) * amp;
      d += " L" + x + "," + yy.toFixed(1);
    }
    return d + " L200,100 L0,100 Z";
  }
  RENDERERS["liquid"] = function (ctx) {
    var p = _props(ctx);
    var d = ctx.data || {};
    var value = p.value != null ? p.value : d.value;
    if (value == null && d.summary && d.summary.length) value = d.summary[0].value;
    if (value == null) { ctx.setState("empty", "未配置水位值"); return; }
    var pct = _pct(value, p.max, p.min);
    var colors = _themeColors(ctx);
    var color = _liquidColor(p, pct, colors);
    var wrap = doc.createElement("div");
    wrap.className = "bs-liquid";
    if (p.variant === "arc") {
      wrap.innerHTML = _ringSvg(ctx, pct, p.label || "", _shortNum(value), { color: color, ringWidth: p.ringWidth || 12 });
    } else {
      var y = 100 - pct;
      var amp = Math.max(1.5, 5 * (pct / 100 + 0.25));
      wrap.innerHTML = '<svg viewBox="0 0 100 100" preserveAspectRatio="none">' +
        '<path d="' + _wavePath(y, amp, 50, 0) + '" fill="' + color + '" opacity=".22">' +
        '<animateTransform attributeName="transform" type="translate" from="0 0" to="-50 0" dur="6s" repeatCount="indefinite"/></path>' +
        '<path d="' + _wavePath(y, amp * 0.7, 50, 0.5) + '" fill="' + color + '" opacity=".48">' +
        '<animateTransform attributeName="transform" type="translate" from="-25 0" to="-75 0" dur="5s" repeatCount="indefinite"/></path>' +
        '<text x="50" y="52" text-anchor="middle" fill="' + colors.text + '" font-size="16" font-weight="700">' +
        esc(_shortNum(value)) + (p.unit ? esc(String(p.unit)) : "") + "</text></svg>";
    }
    ctx.el.appendChild(wrap);
  };

  RENDERERS["heatmap"] = function (ctx) {
    var p = _props(ctx);
    var d = ctx.data || {};
    var values = (d.values || []).slice();
    if (!values.length && d.series && d.series.length) values = (d.series[0].values || []).slice();
    if (!values.length) { ctx.setState("empty", "暂无热力数据"); return; }
    var cols = Math.max(1, parseInt(p.cols, 10) || Math.ceil(Math.sqrt(values.length)));
    var rows = Math.max(1, parseInt(p.rows, 10) || Math.ceil(values.length / cols));
    var max = Math.max.apply(null, values.concat([1]));
    var colors = _themeColors(ctx);
    var palette = _asList(p.palette);
    var wrap = doc.createElement("div");
    wrap.className = "bs-heat";
    wrap.style.gridTemplateColumns = "repeat(" + cols + ",minmax(0,1fr))";
    wrap.style.gridTemplateRows = "repeat(" + rows + ",minmax(0,1fr))";
    wrap.style.setProperty("--bs-heatgap", Math.max(0, _num(p.cellGap, 3)) + "px");
    for (var i = 0; i < rows * cols; i++) {
      var val = _num(values[i % values.length], 0);
      var ratio = Math.max(0, Math.min(1, val / max));
      var cell = doc.createElement("i");
      cell.title = "(" + (Math.floor(i / cols) + 1) + "," + (i % cols + 1) + ") " + val;
      if (palette.length) cell.style.background = palette[Math.min(palette.length - 1, Math.floor(ratio * palette.length))];
      else {
        cell.style.background = colors.accent;
        cell.style.opacity = String(0.08 + ratio * 0.92);
      }
      wrap.appendChild(cell);
    }
    ctx.el.appendChild(wrap);
  };

  function _safeUrl(u) {
    u = String(u == null ? "" : u).trim();
    if (!u) return "";
    if (/^javascript:/i.test(u)) return "";
    if (/^https?:\/\//i.test(u)) return u;
    if (/^data:image\//i.test(u)) return u;
    if (/^\/(?!\/)/.test(u)) return u;
    if (/^\.\.?\//.test(u)) return u;
    return "";
  }

  RENDERERS["image"] = function (ctx) {
    var p = _props(ctx);
    var src = _safeUrl(p.src);
    if (!src) { ctx.setState("empty", "请配置 http(s) 或相对路径图片"); return; }
    var img = doc.createElement("img");
    img.className = "bs-img";
    img.alt = p.alt || "";
    img.loading = "lazy";
    img.style.objectFit = p.fit || "contain";
    img.onerror = function () { ctx.setState("error", "图片加载失败：" + src); };
    img.src = src;
    ctx.el.appendChild(img);
  };

  RENDERERS["iframe"] = function (ctx) {
    var p = _props(ctx);
    var url = _safeUrl(p.url || (ctx.data && ctx.data.url));
    if (!url) { ctx.setState("empty", "请配置 http(s) 或相对路径页面"); return; }
    var ifr = doc.createElement("iframe");
    ifr.className = "bs-frame";
    ifr.src = url;
    ifr.setAttribute("frameborder", "0");
    ifr.setAttribute("loading", "lazy");
    ifr.setAttribute("referrerpolicy", "no-referrer");
    ifr.setAttribute("sandbox", p.sandbox || "allow-scripts allow-same-origin allow-forms allow-popups");
    ctx.el.appendChild(ifr);
  };

  RENDERERS["divider"] = function (ctx) {
    var p = _props(ctx);
    var wrap = doc.createElement("div");
    wrap.className = "bs-divider" + (p.variant === "title" ? " title" : "");
    wrap.style.setProperty("--bs-thick", Math.max(1, _num(p.thickness, 1)) + "px");
    if (p.color) wrap.style.setProperty("--bs-accent", String(p.color));
    if (p.variant === "title") {
      var tx0 = doc.createElement("span"); tx0.className = "tx";
      tx0.textContent = p.text || "";
      var ln0 = doc.createElement("span"); ln0.className = "ln";
      wrap.appendChild(tx0); wrap.appendChild(ln0);
    } else {
      var ln1 = doc.createElement("span"); ln1.className = "ln";
      wrap.appendChild(ln1);
      if (p.text) {
        var tx = doc.createElement("span"); tx.className = "tx"; tx.textContent = p.text;
        wrap.appendChild(tx);
      }
      var ln2 = doc.createElement("span"); ln2.className = "ln";
      wrap.appendChild(ln2);
    }
    ctx.el.appendChild(wrap);
  };

  RENDERERS["rank"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    var labels = (d.labels || []).slice();
    var values = (d.values || []).slice();
    if (!values.length) { ctx.setState("empty", "暂无排行数据"); return; }
    var pairs = labels.map(function (l, i) { return { l: l, v: _num(values[i], 0) }; });
    pairs.sort(function (a, b) { return b.v - a.v; });
    var maxItems = Math.max(1, parseInt(p.maxItems, 10) || pairs.length);
    var max = Math.max.apply(null, pairs.map(function (x) { return x.v; }).concat([1]));
    var suffix = p.valueSuffix != null ? String(p.valueSuffix) : "";
    var wrap = doc.createElement("div");
    wrap.className = "bs-rank";
    wrap.style.setProperty("--bs-barh", Math.max(4, _num(p.barHeight, 8)) + "px");
    pairs.slice(0, maxItems).forEach(function (pair, i) {
      var row = doc.createElement("div"); row.className = "bs-hbar";
      var m = doc.createElement("span");
      m.className = "m" + (p.medal !== false && i < 3 ? " m" + (i + 1) : "");
      m.textContent = String(i + 1);
      var t = doc.createElement("span"); t.className = "t"; t.title = String(pair.l); t.textContent = pair.l;
      var track = doc.createElement("span"); track.className = "track";
      if (p.showBar !== false) {
        var fill = doc.createElement("i"); fill.className = "fill";
        fill.style.width = Math.max(1, Math.min(100, pair.v / max * 100)) + "%";
        track.appendChild(fill);
      }
      var v = doc.createElement("span"); v.className = "v"; v.textContent = _shortNum(pair.v) + suffix;
      row.appendChild(m); row.appendChild(t); row.appendChild(track); row.appendChild(v);
      wrap.appendChild(row);
    });
    ctx.el.appendChild(wrap);
  };

  RENDERERS["sparkline"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    var values = (d.values || []).slice();
    if (!values.length) { ctx.setState("empty", "暂无趋势数据"); return; }
    var colors = _themeColors(ctx);
    var W = 300, H = 100;
    var max = Math.max.apply(null, values), min = Math.min.apply(null, values);
    if (max === min) { max = min + 1; }
    function X(i) { return 4 + (W - 8) * (values.length <= 1 ? 0.5 : i / (values.length - 1)); }
    function Y(v) { return H - 6 - (_num(v, 0) - min) / (max - min) * (H - 12); }
    var pts = values.map(function (v, i) { return X(i).toFixed(1) + "," + Y(v).toFixed(1); }).join(" ");
    var gid = _uid(ctx, "spark");
    var svg = '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="none">';
    if (p.area !== false) {
      svg += '<defs><linearGradient id="' + gid + '" x1="0" y1="0" x2="0" y2="1">' +
        '<stop offset="0" stop-color="' + colors.accent + '" stop-opacity=".42"/>' +
        '<stop offset="1" stop-color="' + colors.accent + '" stop-opacity="0"/></linearGradient></defs>';
      svg += '<polygon points="4,' + (H - 6) + " " + pts + " " + X(values.length - 1).toFixed(1) + "," + (H - 6) +
        '" fill="url(#' + gid + ')"/>';
    }
    if (p.showAxis) {
      for (var g = 0; g <= 2; g++) {
        var gy = 6 + (H - 12) * g / 2;
        svg += '<line x1="4" y1="' + gy + '" x2="' + (W - 4) + '" y2="' + gy +
          '" stroke="' + colors.border + '" stroke-dasharray="3 4"/>';
      }
    }
    svg += '<polyline points="' + pts + '" fill="none" stroke="' + colors.accent +
      '" stroke-width="2" stroke-linejoin="round"/>' +
      '<circle cx="' + X(values.length - 1).toFixed(1) + '" cy="' + Y(values[values.length - 1]).toFixed(1) +
      '" r="2.6" fill="' + colors.accent + '"/></svg>';
    var wrap = doc.createElement("div");
    wrap.className = "bs-spark";
    wrap.innerHTML = svg;
    if (p.showLast !== false) {
      var last = doc.createElement("span");
      last.className = "last";
      last.textContent = _shortNum(values[values.length - 1]);
      wrap.appendChild(last);
    }
    ctx.el.appendChild(wrap);
  };

  function _statusClass(s) {
    var st = String(s == null ? "" : s);
    if (/告警|异常|失败|离线|风险|停用|严重|紧急/.test(st)) return "bad";
    if (/预警|关注|降级|处理中|一般/.test(st)) return "warn";
    return "ok";
  }
  RENDERERS["lights"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    var rows = (d.rows || []).slice();
    if (!rows.length) { ctx.setState("empty", "暂无系统状态数据"); return; }
    var nameKey = p.labelKey || null;
    var statusKey = p.statusKey || null;
    var cols = Math.max(1, parseInt(p.columns, 10) || 4);
    var maxItems = Math.max(1, parseInt(p.maxItems, 10) || rows.length);
    var wrap = doc.createElement("div");
    wrap.className = "bs-lights";
    wrap.style.setProperty("--bs-lcols", String(cols));
    rows.slice(0, maxItems).forEach(function (r) {
      var name = nameKey ? r[nameKey] : (r.name || r.system || r.sys_name || r.title || "-");
      var status = statusKey ? r[statusKey] : (r.status || r.grade || r.state || "正常");
      var cell = doc.createElement("div");
      cell.className = "bs-light " + _statusClass(status);
      var dot = doc.createElement("span"); dot.className = "dot";
      var nm = doc.createElement("span"); nm.className = "nm";
      nm.textContent = name == null ? "-" : String(name);
      nm.title = nm.textContent + " · " + status;
      cell.appendChild(dot); cell.appendChild(nm);
      wrap.appendChild(cell);
    });
    ctx.el.appendChild(wrap);
  };

  RENDERERS["topo"] = function (ctx) {
    var d = ctx.data || {};
    var p = _props(ctx);
    var topo = d.topology || {};
    var nodes = (topo.nodes || []).slice();
    var maxNodes = Math.max(1, parseInt(p.maxNodes, 10) || 42);
    if (nodes.length > maxNodes) topo = Object.assign({}, topo, { nodes: nodes.slice(0, maxNodes) });
    var w = Math.max(240, ctx.el.clientWidth || (ctx.comp && ctx.comp.w) || 420);
    var h = Math.max(160, ctx.el.clientHeight || (ctx.comp && ctx.comp.h) || 260);
    ctx.el.innerHTML = topologySvg(topo, w, h);
  };

  RENDERERS["chart"] = function (ctx) {
    var d = ctx.data || {};
    var ch = d.rawChart || { type: d.chartType, labels: d.labels, values: d.values, colors: d.colors };
    if (!ch || !(ch.values || []).length) { ctx.setState("empty", "该图表暂不可用"); return; }
    var el = ctx.el;
    var w = Math.max(40, el.clientWidth || 320);
    var h = Math.max(30, el.clientHeight || 200);
    el.innerHTML = "";
    var cv = doc.createElement("canvas");
    el.appendChild(cv);
    function paint(scale) {
      drawChart(cv, ch, w, h, scale);
    }
    cv._bsDraw = paint;
    paint(_stageScale(el, ctx));
  };

  RENDERERS["echart2d"] = function (ctx) {
    var d = ctx.data || {};
    var el = ctx.el;
    var disposed = false, inst = null;
    var box = doc.createElement("div");
    box.style.width = "100%";
    box.style.height = "100%";
    el.appendChild(box);
    ensureEcharts().then(function () {
      if (disposed) return;
      if (!d.rawChart) { ctx.setState("error", "该图表暂不可用"); return; }
      inst = renderEchart2D(box, d.rawChart, null, Math.max(120, el.clientHeight || (ctx.comp && ctx.comp.h) || 220));
      el._bsResize = function () { if (inst) { try { inst.resize(); } catch (e) {} } };
    }).catch(function (e) {
      if (!disposed) ctx.setState("error", "ECharts 加载失败：" + (e && e.message ? e.message : e));
    });
    return function () {
      disposed = true;
      el._bsResize = null;
      if (inst) { try { inst.dispose(); } catch (e) {} inst = null; }
      _disposeBox(el);
    };
  };

  RENDERERS["echart3d"] = function (ctx) {
    var d = ctx.data || {};
    var el = ctx.el;
    var dd = d.echart3d;
    if (!dd) { ctx.setState("empty", "3D 数据暂不可用"); return; }
    if (!webglOK()) {
      ctx.setState("error", "当前浏览器未启用 WebGL，无法渲染 3D 组件");
      return;
    }
    var disposed = false;
    ensureEchartsGL().then(function () {
      if (disposed) return;
      return renderEchart3D(el, dd, d.sub || "alert_heat",
        Math.max(160, el.clientHeight || (ctx.comp && ctx.comp.h) || 240));
    }).then(function () {
      if (disposed) return;
      el._bsResize = function () { if (el._chart) { try { el._chart.resize(); } catch (e) {} } };
    }).catch(function (e) {
      if (!disposed) ctx.setState("error", "3D 渲染失败：" + (e && e.message ? e.message : e));
    });
    return function () {
      disposed = true;
      el._bsResize = null;
      _disposeBox(el);
    };
  };

  RENDERERS["__placeholder"] = function (ctx) {
    var t = (ctx.comp && ctx.comp.type) || "(空)";
    var el = doc.createElement("div");
    el.className = "bs-hint";
    el.textContent = "未知组件类型：" + t + "（已降级为占位）";
    ctx.el.appendChild(el);
  };

  /* 类型元数据：18 核心 + 4 扩展 + 3 兼容；group 使用中文分组 */
  var TYPE_META = {
    "metric-card": {
      group: "数据", title: "指标卡",
      defaultSize: { w: 300, h: 140 },
      propsSchema: { columns: { type: "integer", title: "列数", default: 4 }, unit: { type: "string", title: "单位" }, prefix: { type: "string", title: "前缀" }, suffix: { type: "string", title: "后缀" }, showTrend: { type: "boolean", title: "显示趋势", default: true } }
    },
    "line": {
      group: "图表", title: "折线图",
      defaultSize: { w: 600, h: 320 },
      propsSchema: { smooth: { type: "boolean", title: "平滑曲线", default: true }, showPoints: { type: "boolean", title: "显示数据点" }, unit: { type: "string", title: "单位" }, yMin: { type: "number", title: "Y 轴最小" }, yMax: { type: "number", title: "Y 轴最大" } }
    },
    "area": {
      group: "图表", title: "面积图",
      defaultSize: { w: 600, h: 320 },
      propsSchema: { smooth: { type: "boolean", title: "平滑曲线", default: true }, gradient: { type: "boolean", title: "渐变填充", default: true }, unit: { type: "string", title: "单位" } }
    },
    "bar": {
      group: "图表", title: "柱状图",
      defaultSize: { w: 600, h: 320 },
      propsSchema: { horizontal: { type: "boolean", title: "横向" }, showValues: { type: "boolean", title: "显示数值" }, maxBarWidth: { type: "number", title: "最大柱宽" }, gap: { type: "number", title: "柱间距" } }
    },
    "hbar": {
      group: "图表", title: "条形图",
      defaultSize: { w: 600, h: 320 },
      propsSchema: { showValues: { type: "boolean", title: "显示数值", default: true }, maxItems: { type: "integer", title: "最大条数" }, barHeight: { type: "number", title: "条高", default: 8 } }
    },
    "pie": {
      group: "图表", title: "饼图",
      defaultSize: { w: 480, h: 320 },
      propsSchema: { showLegend: { type: "boolean", title: "显示图例", default: true }, showLabels: { type: "boolean", title: "显示标签" }, rose: { type: "boolean", title: "南丁格尔玫瑰" } }
    },
    "donut": {
      group: "图表", title: "环形图",
      defaultSize: { w: 480, h: 320 },
      propsSchema: { innerRadius: { type: "number", title: "内半径比例", default: 0.58 }, centerText: { type: "string", title: "圆心文本" }, showLegend: { type: "boolean", title: "显示图例", default: true } }
    },
    "table": {
      group: "数据", title: "表格",
      defaultSize: { w: 600, h: 360 },
      propsSchema: { columns: { type: "integer", title: "列数" }, maxRows: { type: "integer", title: "最大行数", default: 20 }, stripe: { type: "boolean", title: "斑马纹" }, showHeader: { type: "boolean", title: "显示表头", default: true } }
    },
    "scroll-list": {
      group: "数据", title: "轮播列表",
      defaultSize: { w: 600, h: 300 },
      propsSchema: { rowHeight: { type: "integer", title: "行高", default: 28 }, speed: { type: "number", title: "滚动速度(px/s)", default: 30 }, pauseOnHover: { type: "boolean", title: "悬停暂停", default: true }, columns: { type: "integer", title: "列数" } }
    },
    "text": {
      group: "文本", title: "文本",
      defaultSize: { w: 300, h: 80 },
      propsSchema: { text: { type: "string", title: "正文" }, align: { type: "string", title: "对齐", enum: ["left", "center", "right"] }, lineHeight: { type: "number", title: "行高" }, scroll: { type: "boolean", title: "跑马灯" } }
    },
    "clock": {
      group: "文本", title: "时钟",
      defaultSize: { w: 300, h: 120 },
      propsSchema: { format: { type: "string", title: "时间格式", default: "HH:mm:ss" }, showDate: { type: "boolean", title: "显示日期", default: true }, showWeek: { type: "boolean", title: "显示星期", default: true } }
    },
    "date": {
      group: "文本", title: "日期",
      defaultSize: { w: 300, h: 100 },
      propsSchema: { format: { type: "string", title: "日期格式", default: "YYYY-MM-DD" }, showWeek: { type: "boolean", title: "显示星期", default: true } }
    },
    "progress": {
      group: "数据", title: "进度环",
      defaultSize: { w: 280, h: 200 },
      propsSchema: { value: { type: "number", title: "当前值" }, max: { type: "number", title: "最大值", default: 100 }, label: { type: "string", title: "说明" }, ringWidth: { type: "number", title: "环宽", default: 9 }, showValue: { type: "boolean", title: "显示数值", default: true } }
    },
    "liquid": {
      group: "数据", title: "水位球",
      defaultSize: { w: 280, h: 200 },
      propsSchema: { variant: { type: "string", title: "样式", enum: ["wave", "arc"], default: "wave" }, value: { type: "number", title: "当前值" }, min: { type: "number", title: "最小值", default: 0 }, max: { type: "number", title: "最大值", default: 100 }, thresholds: { type: "array", title: "阈值配色" } }
    },
    "heatmap": {
      group: "图表", title: "热力图",
      defaultSize: { w: 600, h: 320 },
      propsSchema: { rows: { type: "integer", title: "行数" }, cols: { type: "integer", title: "列数" }, palette: { type: "array", title: "色板" }, showAxis: { type: "boolean", title: "显示坐标" }, cellGap: { type: "number", title: "格间距", default: 3 } }
    },
    "image": {
      group: "媒体", title: "图片",
      defaultSize: { w: 400, h: 240 },
      propsSchema: { src: { type: "string", title: "图片地址（http(s)/相对路径）" }, fit: { type: "string", title: "填充方式", enum: ["contain", "cover", "fill"], default: "contain" }, alt: { type: "string", title: "替代文本" } }
    },
    "iframe": {
      group: "媒体", title: "内嵌页面",
      defaultSize: { w: 640, h: 360 },
      propsSchema: { url: { type: "string", title: "页面地址（http(s)/相对路径）" }, sandbox: { type: "string", title: "sandbox 策略" } }
    },
    "divider": {
      group: "装饰", title: "分隔线",
      defaultSize: { w: 600, h: 40 },
      propsSchema: { variant: { type: "string", title: "样式", enum: ["line", "title"], default: "line" }, text: { type: "string", title: "文本" }, color: { type: "string", title: "颜色" }, thickness: { type: "number", title: "线宽", default: 1 } }
    },
    "rank": {
      group: "数据", title: "排行榜",
      defaultSize: { w: 360, h: 280 },
      propsSchema: { maxItems: { type: "integer", title: "最大条数" }, showBar: { type: "boolean", title: "显示光带", default: true }, medal: { type: "boolean", title: "前三名奖牌", default: true }, valueSuffix: { type: "string", title: "数值后缀" } }
    },
    "sparkline": {
      group: "图表", title: "迷你趋势",
      defaultSize: { w: 360, h: 140 },
      propsSchema: { showLast: { type: "boolean", title: "显示末值", default: true }, area: { type: "boolean", title: "面积填充", default: true }, showAxis: { type: "boolean", title: "辅助网格" } }
    },
    "lights": {
      group: "数据", title: "状态灯",
      defaultSize: { w: 420, h: 220 },
      propsSchema: { columns: { type: "integer", title: "列数", default: 4 }, maxItems: { type: "integer", title: "最大项" }, labelKey: { type: "string", title: "名称字段" }, statusKey: { type: "string", title: "状态字段" } }
    },
    "topo": {
      group: "拓扑", title: "拓扑图",
      defaultSize: { w: 640, h: 360 },
      propsSchema: { mode: { type: "string", title: "模式", enum: ["global", "focus", "impact"], default: "global" }, depth: { type: "integer", title: "深度", default: 1 }, maxNodes: { type: "integer", title: "最大节点", default: 42 } }
    },
    "chart": {
      group: "兼容", title: "通用图表（v1）",
      defaultSize: { w: 600, h: 320 },
      propsSchema: { chartType: { type: "string", title: "图表类型", enum: ["line", "bar", "pie"] } }
    },
    "echart2d": {
      group: "兼容", title: "ECharts 2D（历史）",
      defaultSize: { w: 600, h: 320 },
      propsSchema: { chartIndex: { type: "integer", title: "图表序号", default: 0 } }
    },
    "echart3d": {
      group: "兼容", title: "ECharts 3D（历史）",
      defaultSize: { w: 640, h: 380 },
      propsSchema: { hours: { type: "integer", title: "时间窗口", enum: [6, 12, 24, 48], default: 24 }, metric_key: { type: "string", title: "指标" } }
    }
  };

  // =====================================================================
  //  组件节点 / 渲染 / 页面
  // =====================================================================
  function _stateHtml(kind, desc) {
    if (kind === "loading") {
      return (global.DS && global.DS.skeleton)
        ? global.DS.skeleton(5) : '<div class="ds-skeleton"><div class="ds-skeleton-line"></div><div class="ds-skeleton-line"></div><div class="ds-skeleton-line"></div></div>';
    }
    if (kind === "empty") {
      return (global.DS && global.DS.empty)
        ? global.DS.empty({ icon: "archive", title: "暂无数据", desc: desc || "当前筛选条件下没有可展示的数据" })
        : '<div class="ds-state ds-empty"><div class="ds-state-title">暂无数据</div><div class="ds-state-desc">' + esc(desc || "") + "</div></div>";
    }
    return (global.DS && global.DS.error)
      ? global.DS.error({ title: "加载失败", desc: desc || "请稍后重试", actLabel: "重试" })
      : '<div class="ds-state error"><div class="ds-state-title">加载失败</div><div class="ds-state-desc">' +
        esc(desc || "") + '</div><button type="button" class="ds-state-act" data-ds-retry="1">重试</button></div>';
  }
  function _setState(body, kind, desc) {
    body._bsState = kind;
    body.innerHTML = _stateHtml(kind, desc);
  }
  function _dataEmpty(comp, data) {
    if (!data) return true;
    var kind = data.kind;
    if (kind === "kpi") return !(data.summary && data.summary.length);
    if (kind === "series") {
      return !(data.values && data.values.length) &&
        !(data.series && data.series.length && data.series[0] && data.series[0].values && data.series[0].values.length);
    }
    if (kind === "table") return !(data.rows && data.rows.length);
    if (kind === "topo") return !(data.topology && (data.topology.nodes || []).length);
    if (kind === "echart3d") return !(data.echart3d && data.echart3d.ok !== false &&
      (data.echart3d.data || data.echart3d.points || data.echart3d.lines || data.echart3d.systems));
    if (kind === "empty") return true;
    return false;
  }
  function _bindRetry(body, node, comp, ctx) {
    if (body._bsRetryBound) return;
    body._bsRetryBound = 1;
    body.addEventListener("click", function (e) {
      var btn = e.target && e.target.closest ? e.target.closest("[data-ds-retry]") : null;
      if (!btn) return;
      e.stopPropagation();
      _renderInto(node, comp, ctx, false);
    });
  }
  function _bindLink(node, body, comp, ctx) {
    if (!comp.link || body._bsLinkOff) return;
    if (!(ctx.linkage && ctx.linkage.enabled)) return;
    body._bsLinkOff = onLinkChange(function () {
      _renderInto(node, comp, ctx, true);
    });
  }
  function _componentCleanup(node) {
    if (!node) return;
    if (typeof node._bsCleanup === "function") {
      try { node._bsCleanup(); } catch (e) {}
      node._bsCleanup = null;
    }
    var body = node._bsBody;
    if (body && typeof body._bsLinkOff === "function") {
      try { body._bsLinkOff(); } catch (e) {}
      body._bsLinkOff = null;
    }
  }
  function _rendererCtx(node, body, comp, ctx, data) {
    return {
      el: body,
      comp: comp,
      style: comp.style || {},
      data: data,
      theme: ctx.theme || {},
      scale: _stageScale(body, ctx),
      api: ctx.api || http,
      linkage: ctx.linkage || { enabled: false },
      setState: function (kind, desc) { _setState(body, kind, desc); },
      onLink: function (sys) { setLinkedSys(sys, true); },
      refresh: function () { return _renderInto(node, comp, ctx, true); }
    };
  }
  function _renderInto(node, comp, ctx, silent) {
    var body = node._bsBody || (node.querySelector ? node.querySelector(".bs-comp-body") : null);
    if (!body) return Promise.resolve();
    _bindRetry(body, node, comp, ctx);
    if (typeof node._bsCleanup === "function") {
      try { node._bsCleanup(); } catch (e) {}
      node._bsCleanup = null;
    }
    body._bsResize = null;
    var seq = (node._bsSeq = (node._bsSeq || 0) + 1);
    if (!silent) _setState(body, "loading");
    var job;
    try {
      job = loadComponentData(comp, ctx);
    } catch (e) {
      job = Promise.reject(e);
    }
    return job.then(function (data) {
      if (node._bsSeq !== seq) return;
      if (_dataEmpty(comp, data)) {
        _setState(body, "empty", data && data.desc);
        return;
      }
      body.innerHTML = "";
      body._bsState = "ready";
      var rc = _rendererCtx(node, body, comp, ctx, data);
      var fn = RENDERERS[comp.type] || RENDERERS["__placeholder"];
      var cleanup = fn(rc);
      if (typeof cleanup === "function") node._bsCleanup = cleanup;
      _bindLink(node, body, comp, ctx);
    }).catch(function (err) {
      if (node._bsSeq !== seq) return;
      _setState(body, "error", err && err.message ? err.message : String(err));
    });
  }
  function _buildCompNode(comp, ctx) {
    var st = comp.style || {};
    var node = doc.createElement("div");
    node.className = "bs-comp" + (comp.locked ? " bs-locked" : "");
    node.setAttribute("data-id", comp.id || "");
    node.setAttribute("data-type", comp.type || "");
    node.style.left = (Number(comp.x) || 0) + "px";
    node.style.top = (Number(comp.y) || 0) + "px";
    node.style.width = Math.max(1, Number(comp.w) || 300) + "px";
    node.style.height = Math.max(1, Number(comp.h) || 160) + "px";
    node.style.zIndex = String(Number(comp.z) || 1);
    if (st.opacity != null && isFinite(Number(st.opacity))) node.style.opacity = String(st.opacity);
    if (st.bg) node.style.background = st.bg;
    if (st.color) node.style.color = st.color;
    if (st.radius != null && isFinite(Number(st.radius))) node.style.borderRadius = Number(st.radius) + "px";
    if (st.fontSize) node.style.fontSize = Number(st.fontSize) + "px";
    var pad = st.padding != null ? Number(st.padding) : 12;
    node.style.padding = Math.max(0, isFinite(pad) ? pad : 12) + "px";
    if (st.accent) node.style.setProperty("--bs-accent", String(st.accent));
    if (st.showTitle !== false && st.title) {
      var head = doc.createElement("div");
      head.className = "bs-comp-head";
      var span = doc.createElement("span");
      span.className = "bs-title";
      span.textContent = st.title;
      span.title = st.title;
      head.appendChild(span);
      if (comp.drill) {
        var btn = doc.createElement("button");
        btn.type = "button";
        btn.className = "bs-drill";
        btn.title = "下钻到 " + comp.drill.module + "/" + comp.drill.sub;
        btn.setAttribute("aria-label", "下钻查看明细");
        btn.textContent = "↗";
        btn.onclick = function (e) {
          e.stopPropagation();
          navigateDrill(comp.drill);
        };
        head.appendChild(btn);
      }
      node.appendChild(head);
    }
    var body = doc.createElement("div");
    body.className = "bs-comp-body";
    node.appendChild(body);
    node._bsBody = body;
    return node;
  }

  function renderPage(stage, page, ctx) {
    if (!stage || !page) return null;
    ctx = ctx || {};
    if (typeof stage._bsCleanup === "function") {
      try { stage._bsCleanup(); } catch (e) {}
      stage._bsCleanup = null;
    }
    refreshBrand();
    var definition = ctx.definition || {};
    var theme = ctx.theme || definition.theme || {};
    var size = ctx.size || definition.size || DEFAULT_SIZE;
    ctx.theme = theme;
    ctx.size = size;
    ctx.linkage = ctx.linkage || definition.linkage || { enabled: false };
    if (ctx.cycle == null) ctx.cycle = beginCycle();
    if (!ctx.api) ctx.api = http;
    applyTheme(stage, theme);
    stage.style.width = (Number(size.w) || DEFAULT_SIZE.w) + "px";
    stage.style.height = (Number(size.h) || DEFAULT_SIZE.h) + "px";
    stage.innerHTML = "";
    var nodes = {};
    var items = [];
    _asList(page.components).forEach(function (comp) {
      if (!comp || comp.hidden) return;
      var node = _buildCompNode(comp, ctx);
      stage.appendChild(node);
      nodes[comp.id] = node;
      items.push({ node: node, comp: comp });
    });
    stage._bsRedrawAll = function (scale) {
      var cvs = stage.querySelectorAll("canvas");
      for (var i = 0; i < cvs.length; i++) {
        if (typeof cvs[i]._bsDraw === "function") {
          try { cvs[i]._bsDraw(scale); } catch (e) {}
        }
      }
      var bodies = stage.querySelectorAll(".bs-comp-body");
      for (var j = 0; j < bodies.length; j++) {
        if (typeof bodies[j]._bsResize === "function") {
          try { bodies[j]._bsResize(scale); } catch (e) {}
        }
      }
    };
    items.forEach(function (it) {
      _renderInto(it.node, it.comp, ctx, false);
    });
    var ctl = {
      stage: stage,
      page: page,
      nodes: nodes,
      ctx: ctx,
      refreshComponent: function (comp) {
        var n = nodes[comp.id];
        if (n) return _renderInto(n, comp, ctx, true);
        return Promise.resolve();
      },
      rerenderAll: function () {
        items.forEach(function (it) { _renderInto(it.node, it.comp, ctx, false); });
      },
      cleanup: function () {
        items.forEach(function (it) { _componentCleanup(it.node); });
        stage.innerHTML = "";
        stage._bsRedrawAll = null;
        stage._bsCleanup = null;
      }
    };
    stage._bsCleanup = ctl.cleanup;
    var currentScale = stage.getAttribute("data-scale");
    if (currentScale && parseFloat(currentScale) !== 1) {
      setTimeout(function () {
        try { stage._bsRedrawAll(parseFloat(currentScale)); } catch (e) {}
      }, 0);
    }
    return ctl;
  }

  /* legacy 入口：任意 v1/v2 definition → 单页 v2 舞台渲染；返回旧 v1 归一化对象 */
  async function renderBoard(container, definition, opts) {
    opts = opts || {};
    _disposeEcharts();
    clear3DBatch();
    if (container._bsCtl && container._bsCtl.destroy) {
      try { container._bsCtl.destroy(); } catch (e) {}
      container._bsCtl = null;
    }
    var legacy = normalizeDefinition(definition);
    var v2 = normalizeV2(definition);
    resetLinkage(v2.linkage);
    container.innerHTML = "";
    if (!v2.pages.length || !v2.pages[0].components.length) {
      container.insertAdjacentHTML("beforeend",
        '<div class="bs-empty-board">该看板暂无组件<br><small>请在大屏设计器中添加组件</small></div>');
      return legacy;
    }
    if (v2.linkage && v2.linkage.enabled) {
      var bar = doc.createElement("div");
      bar.className = "linkbar";
      bar.id = "linkbar";
      container.appendChild(bar);
      updateLinkBar();
    }
    var host = doc.createElement("div");
    host.className = "bs-host";
    host.style.height = opts.height || "100%";
    host.style.minHeight = opts.minHeight || "320px";
    var stage = doc.createElement("div");
    stage.className = "bs-stage";
    host.appendChild(stage);
    container.appendChild(host);
    applyTheme(stage, v2.theme);
    var pageIndex = Math.max(0, Math.min(v2.pages.length - 1,
      parseInt(opts.page, 10) || 0));
    var page = v2.pages[pageIndex];
    var pageCtx = {
      definition: v2, theme: v2.theme, size: v2.size,
      linkage: v2.linkage, cycle: beginCycle(), api: http
    };
    var ctl = renderPage(stage, page, pageCtx);
    var scaleCtl = applyStageScale(host, stage, v2.size);
    var sched = null;
    if (opts.autoRefresh && ctl) {
      pageCtx.pageId = page.id;
      pageCtx.refreshComponent = function (comp) { return ctl.refreshComponent(comp); };
      sched = scheduleRefresh([page], pageCtx);
    }
    container._bsCtl = {
      destroy: function () {
        if (sched) sched.stop();
        if (ctl) ctl.cleanup();
        if (scaleCtl && scaleCtl.destroy) scaleCtl.destroy();
      }
    };
    return legacy;
  }

  function renderComponent(el, comp, ctx) {
    if (!el || !comp) return Promise.resolve();
    if (!el._bsBody) {
      el.classList.add("bs-comp");
      var body = doc.createElement("div");
      body.className = "bs-comp-body";
      el.innerHTML = "";
      el.appendChild(body);
      el._bsBody = body;
    }
    return _renderInto(el, comp, ctx || {}, false);
  }

  // ---------------- 导出（新增 v2 接口，旧导出签名全部保留） ----------------
  global.ScreenCommon = {
    SOURCES: SOURCES,
    PALETTE: PALETTE,
    RENDERERS: RENDERERS,
    TYPE_META: TYPE_META,
    esc: esc,
    http: http,
    fetchView: fetchView,
    clearCache: clearCache,
    loadSystems: loadSystems,
    normPanel: normPanel,
    normalizeDefinition: normalizeDefinition,
    normalizeV2: normalizeV2,
    migrateDefinition: normalizeV2,
    buildDefinition: buildDefinition,
    resetLinkage: resetLinkage,
    setLinkedSys: setLinkedSys,
    currentLinkedSys: currentLinkedSys,
    onLinkChange: onLinkChange,
    updateLinkBar: updateLinkBar,
    renderPanel: renderPanel,
    renderBoard: renderBoard,
    renderPage: renderPage,
    renderComponent: renderComponent,
    applyTheme: applyTheme,
    applyStageScale: applyStageScale,
    loadComponentData: loadComponentData,
    scheduleRefresh: scheduleRefresh,
    componentRefreshSec: componentRefreshSec,
    beginCycle: beginCycle,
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
