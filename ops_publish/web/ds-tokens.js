/* ==========================================================================
 * ds-tokens.js —— CSS 设计令牌 → JS 桥（全站图表 / SVG / 行内样式统一取色入口）
 * --------------------------------------------------------------------------
 * 运行时读取 design-system.css 的 --ds-* 令牌，使 JS 侧绘制（canvas / SVG /
 * ECharts 色板）与 CSS 共享同一套语义色；未加载 CSS 或取值为空（JSDOM 等）
 * 时回退到内置兜底值，保证任何环境都能渲染。
 * 暴露全局：
 *   DS.get(name)    —— 读 --ds-<name>（如 DS.get("brand") → "#008844"）
 *   DS.palette(n)   —— 图表序列色板（前两位跟随 brand / brand-2，其余固定序列色）
 *   DS.onChange(fn) —— 注册令牌变化回调（主题 / 品牌色切换后重绘图表用）
 * 品牌色引擎（T1.2：多主题色 + RGB 自由调节）：
 *   DS.setBrand(hex, opts) —— 从主色 HSL 派生全档色阶并运行时注入 CSS 变量
 *   DS.brand()             —— 当前品牌色（#RRGGBB）
 *   DS.PRESETS             —— 预设主题注册表 [{key,name,hex}...]
 *   DS.colorKit            —— 颜色转换 / 对比度工具（hex/rgb/hsl 互转）
 *   DS.bindThemeBridge()   —— 能力页通用主题桥：接收 ops:theme 应用明暗 + 品牌色
 * ========================================================================== */
(function (global) {
  "use strict";

  /* 内置兜底（与 design-system.css :root 保持一致） */
  var FB = {
    "brand": "#008844", "brand-2": "#2AB381", "brand-600": "#006E38",
    "brand-700": "#005A2D", "brand-50": "#EEF6F2",
    "brand-100": "#DEF2E8", "brand-200": "#C0EDD6", "brand-300": "#7BEAB2",
    "brand-400": "#0AC466", "brand-500": "#008844", "brand-800": "#004B25",
    "brand-900": "#002C16", "brand-950": "#00140A",
    "on-brand": "#000000", "brand-soft": "color-mix(in srgb, #008844 12%, transparent)",
    "ok": "#009B4D", "warn": "#E9871A",
    "danger": "#D94B3D", "info": "#3B7FD4",
    "ink": "#16241C", "muted": "#6B7A72", "bg": "#F4F7F5", "surface": "#FFFFFF"
  };

  /* 图表序列色：前两位为品牌主/次色，其余为固定序列色（保证 10 系列内区分度） */
  var SEQ = ["#008844", "#2AB381", "#7FD1A6", "#4A90D9", "#FF9F40",
             "#E84C3D", "#F2C94C", "#9B59B6", "#1ABC9C", "#34495E"];

  var listeners = [];

  function get(name) {
    var v = "";
    try {
      v = (global.getComputedStyle(document.documentElement, null)
        .getPropertyValue("--ds-" + name) || "").trim();
    } catch (e) { /* JSDOM / 无 CSS 环境 */ }
    return v || FB[name] || "";
  }

  function palette(n) {
    var out = SEQ.slice();
    var b1 = get("brand"), b2 = get("brand-2");
    if (b1) out[0] = b1;
    if (b2) out[1] = b2;
    return typeof n === "number" ? out.slice(0, n) : out;
  }

  /* 令牌变化通知（主题 / 品牌色切换时由控制器调用） */
  function onChange(fn) {
    if (typeof fn === "function" && listeners.indexOf(fn) < 0) listeners.push(fn);
  }
  function emit() {
    for (var i = 0; i < listeners.length; i++) {
      try { listeners[i](); } catch (e) { /* 单个回调失败不阻断 */ }
    }
  }

  /* ------------------------------------------------------------------
   * 颜色工具箱：hex / rgb / hsl 互转 + WCAG 相对亮度对比度
   * ------------------------------------------------------------------ */
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function hexToRgb(hex) {
    var h = String(hex || "").replace("#", "").trim();
    if (/^[0-9a-f]{3}$/i.test(h)) h = h[0]+h[0]+h[1]+h[1]+h[2]+h[2];
    if (!/^[0-9a-f]{6}$/i.test(h)) return null;
    return { r: parseInt(h.slice(0,2),16), g: parseInt(h.slice(2,4),16), b: parseInt(h.slice(4,6),16) };
  }
  function rgbToHex(r, g, b) {
    var c = function (v) { var s = clamp(Math.round(v),0,255).toString(16); return s.length<2 ? "0"+s : s; };
    return ("#" + c(r) + c(g) + c(b)).toUpperCase();
  }
  function rgbToHsl(r, g, b) {
    r/=255; g/=255; b/=255;
    var max = Math.max(r,g,b), min = Math.min(r,g,b), d = max-min;
    var h = 0, s = 0, l = (max+min)/2;
    if (d > 0) {
      s = l > .5 ? d/(2-max-min) : d/(max+min);
      if (max === r) h = ((g-b)/d + (g<b ? 6 : 0));
      else if (max === g) h = ((b-r)/d + 2);
      else h = ((r-g)/d + 4);
      h *= 60;
    }
    return { h: h, s: s*100, l: l*100 };
  }
  function hslToRgb(h, s, l) {
    h = ((h % 360) + 360) % 360; s = clamp(s,0,100)/100; l = clamp(l,0,100)/100;
    var c = (1-Math.abs(2*l-1))*s, x = c*(1-Math.abs((h/60)%2-1)), m = l-c/2;
    var r=0,g=0,b=0;
    if (h < 60)       { r=c; g=x; }
    else if (h < 120) { r=x; g=c; }
    else if (h < 180) { g=c; b=x; }
    else if (h < 240) { g=x; b=c; }
    else if (h < 300) { r=x; b=c; }
    else              { r=c; b=x; }
    return { r: (r+m)*255, g: (g+m)*255, b: (b+m)*255 };
  }
  /* WCAG 相对亮度 / 对比度：用于自动选择品牌色之上的黑/白前景 */
  var INK = "#000000", WHITE = "#FFFFFF";
  var BRAND_LEVELS = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950];
  function relLum(rgb) {
    var f = function (v) { v/=255; return v <= .03928 ? v/12.92 : Math.pow((v+.055)/1.055, 2.4); };
    return .2126*f(rgb.r) + .7152*f(rgb.g) + .0722*f(rgb.b);
  }
  function contrast(a, b) {
    var ra = hexToRgb(a), rb = hexToRgb(b);
    if (!ra || !rb) return 1;
    var l1 = relLum(ra), l2 = relLum(rb);
    var hi = Math.max(l1, l2), lo = Math.min(l1, l2);
    return (hi + .05) / (lo + .05);
  }
  function contrastText(hex) {
    var rgb = hexToRgb(hex);
    if (!rgb) return WHITE;
    return relLum(rgb) > 0.42 ? "#16241C" : WHITE;
  }
  function shade(hex, dh, ds, dl) {
    var rgb = hexToRgb(hex); if (!rgb) return hex;
    var h = rgbToHsl(rgb.r, rgb.g, rgb.b);
    var o = hslToRgb(h.h + dh, clamp(h.s + ds, 6, 100), clamp(h.l + dl, 3, 97));
    return rgbToHex(o.r, o.g, o.b);
  }
  function brandInk(hex) { return contrast(WHITE, hex) >= contrast(INK, hex) ? WHITE : INK; }

  /* 11 级品牌阶：以主色 HSL 亮度为锚，600 档同时满足「白底正文」与
   * 「on-brand 前景」两重对比度；不足时微调明度 / 饱和度后重新求解。 */
  function findLight600(h, s, l500, onBrand) {
    if (onBrand === WHITE) {
      var lw = l500 - 6;
      for (var i = 0; i < 44 && contrast(mk(h, Math.min(100, s*1.04), lw), WHITE) < 4.52; i++) lw -= 0.5;
      return { l: lw, s: Math.min(100, s*1.04) };
    }
    for (var sf = 1.04; sf >= 0.45; sf -= 0.02) {
      var ss = Math.min(100, s*sf);
      for (var d = 1; d <= 26; d += 0.05) {
        var c = mk(h, ss, l500 - d);
        if (contrast(INK, c) >= 4.52 && contrast(c, WHITE) >= 4.52) return { l: l500 - d, s: ss };
      }
    }
    return { l: Math.max(l500 - 26, 5), s: Math.min(100, s*1.04) };
  }
  function mk(h, s, l) {
    var o = hslToRgb(h, clamp(s, 4, 100), clamp(l, 2, 98));
    return rgbToHex(o.r, o.g, o.b);
  }
  function buildScale(hex, dark) {
    var rgb = hexToRgb(hex); if (!rgb) return null;
    var hsl = rgbToHsl(rgb.r, rgb.g, rgb.b), h = hsl.h, s = hsl.s;
    var L = {}, out = {}, brand2, soft;
    if (!dark) {
      var l500 = hsl.l;
      /* 黑白两种前景分别求解：500 与 600 都需达到 AA；取双承载对比更高的方案。
       * 深色主色若只按 500 选黑，600 加深后会跌破 4.5，故必须按两档联合择优。 */
      var solve = function (on) {
        var l5 = l500;
        for (var g5 = 0; g5 < 40 && contrast(on, mk(h, s, l5)) < 4.52; g5++)
          l5 += on === INK ? 0.5 : -0.5;
        var b6 = findLight600(h, s, l5, on);
        var c5 = contrast(on, mk(h, s, l5));
        var c6 = contrast(on, mk(h, b6.s, b6.l));
        return { on: on, l5: l5, l6: b6.l, s6: b6.s, min: Math.min(c5, c6), max: Math.max(c5, c6) };
      };
      var sw = solve(WHITE), sb = solve(INK);
      var pick = sw.min >= sb.min ? sw : sb;
      l500 = pick.l5;
      var b6 = { l: pick.l6, s: pick.s6 };
      var onBrand = pick.on;
      L[500] = l500; L[600] = b6.l;
      L[700] = b6.l - 6; L[800] = L[700] - 6; L[900] = L[800] - 6; L[950] = L[900] - 5;
      L[400] = l500 + 10; L[300] = Math.max(l500 + 20, 70);
      L[200] = Math.max(l500 + 32, 84); L[100] = Math.max(l500 + 40, 91);
      L[50] = Math.max(l500 + 46, 95);
      L[50] = Math.min(97, L[50]); L[100] = Math.min(95, L[100]);
      L[200] = Math.min(91, L[200]); L[300] = Math.min(84, L[300]); L[400] = Math.min(78, L[400]);
      L[700] = Math.max(19, L[700]); L[800] = Math.max(13, L[800]);
      L[900] = Math.max(8, L[900]); L[950] = Math.max(4, L[950]);
      var sat = { 50:.30, 100:.42, 200:.55, 300:.72, 400:.9, 500:1, 600:1.04, 700:1.06, 800:1.06, 900:1.06, 950:1.06 };
      BRAND_LEVELS.forEach(function (lv) {
        out[lv] = lv === 600 ? mk(h, b6.s, b6.l) : mk(h, Math.min(100, s * (sat[lv] || 1)), L[lv]);
      });
      out.onBrand = onBrand;
      brand2 = mk(h + 8, Math.min(100, s * .62), clamp(l500 + 13, 10, 90));
      soft = "color-mix(in srgb, " + out[500] + " 12%, transparent)";
    } else {
      var s500 = Math.min(100, s * .587), s600 = Math.min(100, s * .593);
      var l5 = clamp(hsl.l + 18.6, 48, 62);
      for (var gd = 0; gd < 24 && contrast(mk(h, s500, l5), "#121A15") < 4.6; gd++) l5 += 1.2;
      var onB = brandInk(mk(h, s500, l5));
      var l6 = Math.max(30, l5 - 7.6);
      for (var gb = 0; gb < 24 &&
        Math.min(contrast(onB, mk(h, s500, l5)), contrast(onB, mk(h, s600, l6))) < 4.55; gb++) {
        if (onB === INK) { l5 += 0.5; l6 += 0.5; } else { l5 -= 0.5; l6 -= 0.5; }
      }
      var L2 = { 50:15.3, 100:18.6, 200:23.5, 300:29.5, 400:37, 500:l5, 600:l6,
                 700:l5 - 14.9, 800:l5 - 22.4, 900:l5 - 29.4, 950:l5 - 35.9 };
      var sat2 = { 50:.529, 100:.56, 200:.62, 300:.68, 400:.74, 500:.587, 600:.593, 700:.605, 800:.616, 900:.616, 950:.616 };
      BRAND_LEVELS.forEach(function (lv) {
        out[lv] = mk(h, Math.min(100, s * (sat2[lv] || 1)), L2[lv]);
      });
      out.onBrand = onB;
      brand2 = mk(h + 8, Math.min(100, s * .75), clamp(l5 + 4, 10, 90));
      soft = "color-mix(in srgb, " + out[500] + " 26%, transparent)";
    }
    out.brand2 = brand2; out.soft = soft; out.dark = !!dark;
    return out;
  }

  var colorKit = {
    hexToRgb: hexToRgb, rgbToHex: rgbToHex, rgbToHsl: rgbToHsl,
    hslToRgb: hslToRgb, relLum: relLum, contrast: contrast, contrastText: contrastText,
    brandInk: brandInk, shade: shade,
    scale: function (hex, dark) {
      var sc = buildScale(hex, dark);
      return sc ? BRAND_LEVELS.map(function (lv) { return sc[lv]; }) : null;
    },
    isValidHex: function (hex) { return !!hexToRgb(hex); }
  };

  /* ------------------------------------------------------------------
   * 预设主题注册表（可扩展；租户级下发预留：key 唯一）
   * ------------------------------------------------------------------ */
  var PRESETS = [
    { key: "green",  name: "企业绿", hex: "#008844" },
    { key: "blue",   name: "科技蓝", hex: "#2563EB" },
    { key: "indigo", name: "靛青蓝", hex: "#4F6BED" },
    { key: "violet", name: "紫罗兰", hex: "#7C3AED" },
    { key: "teal",   name: "青碧",   hex: "#0D9488" },
    { key: "red",    name: "朱砂红", hex: "#DC2626" },
    { key: "amber",  name: "琥珀橙", hex: "#D97706" },
    { key: "slate",  name: "石墨灰", hex: "#475569" }
  ];

  var BRAND_KEY = "ops.brand.v1";
  var _brand = null;

  function readStoredBrand() {
    try { return global.localStorage.getItem(BRAND_KEY) || null; } catch (e) { return null; }
  }
  function storeBrand(hex) {
    try { global.localStorage.setItem(BRAND_KEY, hex); } catch (e) {}
  }
  function clearStoredBrand() {
    try { global.localStorage.removeItem(BRAND_KEY); } catch (e) {}
  }

  /* ------------------------------------------------------------------
   * 品牌色注入：从主色 HSL 派生全档色阶，写入 <html> 内联 style。
   * 内联变量优先级高于任何样式表（含暗色选择器），因此明暗切换时必须
   * 以对应模式重新注入；CSS 内字面量仅作首屏兜底。
   * ------------------------------------------------------------------ */
  function inject(hex, dark) {
    var sc = buildScale(hex, dark);
    if (!sc) return;
    var root = document.documentElement;
    var set = function (k, v) { try { root.style.setProperty(k, v); } catch (e) {} };
    set("--ds-brand", sc[500]);
    set("--ds-brand-2", sc.brand2);
    BRAND_LEVELS.forEach(function (lv) { set("--ds-brand-" + lv, sc[lv]); });
    set("--ds-on-brand", sc.onBrand);
    set("--ds-brand-fg", sc.onBrand);
    set("--ds-brand-soft", sc.soft);
  }
  function clearInjected() {
    var root = document.documentElement;
    var keys = ["--ds-brand", "--ds-brand-2", "--ds-on-brand",
      "--ds-brand-fg", "--ds-brand-soft", "--ds-ok"];
    BRAND_LEVELS.forEach(function (lv) { keys.push("--ds-brand-" + lv); });
    keys.forEach(function (k) {
      try { root.style.removeProperty(k); } catch (e) {}
    });
  }

  /* setBrand(hex, opts)
   *  hex  —— #RRGGBB 主色；null 表示恢复 CSS 默认（企业绿）
   *  opts.dark    —— 按暗色模式派生（默认读取 html[data-theme]）
   *  opts.persist —— 写入 localStorage（默认 true）
   *  opts.silent  —— 不触发 onChange（跨页广播接收方避免回声）
   */
  function setBrand(hex, opts) {
    opts = opts || {};
    var rgb;
    if (hex) { rgb = hexToRgb(hex); if (!rgb) return false; hex = rgbToHex(rgb.r, rgb.g, rgb.b); }
    _brand = hex || null;
    var dark = typeof opts.dark === "boolean"
      ? opts.dark
      : ((document.documentElement.dataset || {}).theme === "dark");
    if (_brand) inject(_brand, dark); else clearInjected();
    if (opts.persist !== false) { _brand ? storeBrand(_brand) : clearStoredBrand(); }
    if (!opts.silent) emit();
    return true;
  }
  function brand() { return _brand || readStoredBrand() || null; }

  /* 主题初始化：应用本地存储的品牌色（首屏即注入，避免闪色） */
  function initBrand() {
    var stored = readStoredBrand();
    if (stored && hexToRgb(stored)) { _brand = stored; inject(stored, (document.documentElement.dataset||{}).theme === "dark"); }
  }

  /* ------------------------------------------------------------------
   * 能力页通用主题桥：替代各页手写的 ops:theme 接收逻辑。
   * payload: {type:"ops:theme", theme:"light|dark", brand:"#RRGGBB"|null}
   * ------------------------------------------------------------------ */
  function bindThemeBridge() {
    /* 先按本地存储的品牌/暗色初始化，再监听后续广播：
     * 否则 iframe / 独立页在切主题后首次打开时收不到历史广播，
     * 会停留在默认品牌绿（R4 修复：主题色与外观色不一致）。 */
    initBrand();
    global.addEventListener("message", function (e) {
      var d = e.data;
      if (!d || d.type !== "ops:theme") return;
      var dark = d.theme === "dark";
      try { document.documentElement.dataset.theme = dark ? "dark" : "light"; } catch (err) {}
      if (typeof d.brand === "string") setBrand(d.brand, { dark: dark, persist: false, silent: true });
      else if (d.brand === null && _brand) { _brand = null; clearInjected(); }
      emit();
    });
  }

  /* ------------------------------------------------------------------
   * R3.5 通用三态工厂：空态 / 错误态 / 骨架屏（返回 HTML 字符串）。
   * 图标经 icons.js 的 DS.icon 渲染（惰性读取，与本文件加载顺序无关；
   * icons.js 缺失时回退原字符占位）。
   * ------------------------------------------------------------------ */
  function escState(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function stateIcon(name, size, fb) {
    var ico = global.DS && global.DS.icon;
    return ico ? ico(name, size) : (fb || "");
  }
  /* DS.empty(opts)：空态；opts = {icon, title, desc, cls} */
  function emptyState(opts) {
    opts = opts || {};
    return '<div class="ds-state ds-empty' + (opts.cls ? " " + opts.cls : "") + '" role="status">' +
      '<div class="ds-state-ico">' + stateIcon(opts.icon || "archive", 30, "🗂️") + "</div>" +
      '<div class="ds-state-title">' + escState(opts.title || "暂无数据") + "</div>" +
      '<div class="ds-state-desc">' + escState(opts.desc || "当前筛选条件下没有可展示的记录") + "</div>" +
      "</div>";
  }
  /* DS.error(opts)：错误态；重试按钮由调用方委托 [data-ds-retry] 绑定。
   * opts = {icon, title, desc, actLabel, ghost, cls} */
  function errorState(opts) {
    opts = opts || {};
    var act = opts.actLabel
      ? '<button type="button" class="ds-state-act' + (opts.ghost ? " ghost" : "") +
        '" data-ds-retry="1">' + escState(opts.actLabel) + "</button>"
      : "";
    return '<div class="ds-state error' + (opts.cls ? " " + opts.cls : "") + '" role="alert">' +
      '<div class="ds-state-ico">' + stateIcon(opts.icon || "warn", 30, "⚠️") + "</div>" +
      '<div class="ds-state-title">' + escState(opts.title || "加载失败") + "</div>" +
      '<div class="ds-state-desc">' + escState(opts.desc || "请稍后重试") + "</div>" + act + "</div>";
  }
  /* DS.skeleton(lines, opts)：骨架屏；lines 默认 4，opts.height 单条高度 */
  function skeletonState(lines, opts) {
    opts = opts || {};
    var n = Math.max(1, parseInt(lines, 10) || 4);
    var h = "";
    for (var i = 0; i < n; i++) {
      h += '<div class="ds-skeleton-line"' +
        (opts.height ? ' style="height:' + parseInt(opts.height, 10) + 'px"' : "") +
        "></div>";
    }
    return '<div class="ds-skeleton" aria-busy="true" aria-label="加载中">' + h + "</div>";
  }

  global.DS = {
    get: get, palette: palette, onChange: onChange, emit: emit,
    FB: FB, SEQ: SEQ,
    setBrand: setBrand, brand: brand, initBrand: initBrand,
    PRESETS: PRESETS, colorKit: colorKit, bindThemeBridge: bindThemeBridge,
    empty: emptyState, error: errorState, skeleton: skeletonState
  };
})(typeof window !== "undefined" ? window : this);
