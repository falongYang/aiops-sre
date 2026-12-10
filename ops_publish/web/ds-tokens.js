/* ==========================================================================
 * ds-tokens.js —— CSS 设计令牌 → JS 桥（全站图表 / SVG / 行内样式统一取色入口）
 * --------------------------------------------------------------------------
 * 运行时读取 design-system.css 的 --ds-* 令牌，使 JS 侧绘制（canvas / SVG /
 * ECharts 色板）与 CSS 共享同一套语义色；未加载 CSS 或取值为空（JSDOM 等）
 * 时回退到内置兜底值，保证任何环境都能渲染。
 * 暴露全局：
 *   DS.get(name)    —— 读 --ds-<name>（如 DS.get("brand") → "#009B4D"）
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
    "brand": "#009B4D", "brand-2": "#2EB872", "brand-600": "#007A3C",
    "brand-700": "#05632F", "brand-50": "#E6F6EE",
    "ok": "#009B4D", "warn": "#E9871A",
    "danger": "#D94B3D", "info": "#3B7FD4",
    "ink": "#16241C", "muted": "#6B7A72", "bg": "#F4F7F5", "surface": "#FFFFFF"
  };

  /* 图表序列色：前两位为品牌主/次色，其余为固定序列色（保证 10 系列内区分度） */
  var SEQ = ["#009B4D", "#2EB872", "#7FD1A6", "#4A90D9", "#FF9F40",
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
  /* WCAG 相对亮度：用于自动选择品牌色之上的黑/白前景 */
  function relLum(rgb) {
    var f = function (v) { v/=255; return v <= .03928 ? v/12.92 : Math.pow((v+.055)/1.055, 2.4); };
    return .2126*f(rgb.r) + .7152*f(rgb.g) + .0722*f(rgb.b);
  }
  function contrastText(hex) {
    var rgb = hexToRgb(hex);
    if (!rgb) return "#FFFFFF";
    return relLum(rgb) > 0.42 ? "#16241C" : "#FFFFFF";
  }
  function shade(hex, dh, ds, dl) {
    var rgb = hexToRgb(hex); if (!rgb) return hex;
    var h = rgbToHsl(rgb.r, rgb.g, rgb.b);
    var o = hslToRgb(h.h + dh, clamp(h.s + ds, 6, 100), clamp(h.l + dl, 3, 97));
    return rgbToHex(o.r, o.g, o.b);
  }

  var colorKit = {
    hexToRgb: hexToRgb, rgbToHex: rgbToHex, rgbToHsl: rgbToHsl,
    hslToRgb: hslToRgb, relLum: relLum, contrastText: contrastText, shade: shade,
    isValidHex: function (hex) { return !!hexToRgb(hex); }
  };

  /* ------------------------------------------------------------------
   * 预设主题注册表（可扩展；租户级下发预留：key 唯一）
   * ------------------------------------------------------------------ */
  var PRESETS = [
    { key: "green",  name: "企业绿", hex: "#009B4D" },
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
    var rgb = hexToRgb(hex);
    if (!rgb) return;
    var h = rgbToHsl(rgb.r, rgb.g, rgb.b);
    var root = document.documentElement;
    var set = function (k, v) { try { root.style.setProperty(k, v); } catch (e) {} };
    var brand, brand2, b600, b700, b50, fg;
    if (dark) {
      /* 暗色：主色提亮保证可读，浅背景档反转为低亮度深底 */
      brand = shade(hex, 0, Math.max(0, 8 - (100 - h.s) * 0), Math.max(0, 60 - h.l));
      brand2 = shade(brand, 8, 0, 6);
      b600 = shade(brand, 0, 0, -9);
      b700 = shade(brand, 0, 0, -17);
      b50 = shade(hex, 0, Math.max(0, 24 - h.s * .4), Math.max(0, 13 - h.l));
      fg = contrastText(brand);
    } else {
      brand = hex;
      brand2 = shade(hex, 8, -4, 10);
      b600 = shade(hex, 0, 2, -8);
      b700 = shade(hex, 0, 3, -16);
      b50 = shade(hex, 0, -30, Math.min(41, 94 - h.l));
      fg = contrastText(hex);
    }
    set("--ds-brand", brand);
    set("--ds-brand-2", brand2);
    set("--ds-brand-600", b600);
    set("--ds-brand-700", b700);
    set("--ds-brand-50", b50);
    set("--ds-brand-fg", fg);
    set("--ds-ok", brand);
  }
  function clearInjected() {
    var root = document.documentElement;
    ["--ds-brand","--ds-brand-2","--ds-brand-600","--ds-brand-700",
     "--ds-brand-50","--ds-brand-fg","--ds-ok"].forEach(function (k) {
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
