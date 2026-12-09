/* ==========================================================================
 * ds-tokens.js —— CSS 设计令牌 → JS 桥（全站图表 / SVG / 行内样式统一取色入口）
 * --------------------------------------------------------------------------
 * 运行时读取 design-system.css 的 --ds-* 令牌，使 JS 侧绘制（canvas / SVG /
 * ECharts 色板）与 CSS 共享同一套语义色；未加载 CSS 或取值为空（JSDOM 等）
 * 时回退到内置兜底值，保证任何环境都能渲染。
 * 暴露全局：
 *   DS.get(name)   —— 读 --ds-<name>（如 DS.get("brand") → "#009B4D"）
 *   DS.palette(n)  —— 图表序列色板（前两位跟随 brand / brand-2，其余固定序列色）
 *   DS.onChange(fn) —— 注册令牌变化回调（P3 暗色切换后重绘图表用）
 * ========================================================================== */
(function (global) {
  "use strict";

  /* 内置兜底（与 design-system.css :root 保持一致） */
  var FB = {
    "brand": "#009B4D", "brand-2": "#2EB872", "brand-600": "#007A3C",
    "brand-50": "#E6F6EE", "ok": "#009B4D", "warn": "#E9871A",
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

  /* 令牌变化通知（P3 暗色切换时由主题控制器调用） */
  function onChange(fn) {
    if (typeof fn === "function" && listeners.indexOf(fn) < 0) listeners.push(fn);
  }
  function emit() {
    for (var i = 0; i < listeners.length; i++) {
      try { listeners[i](); } catch (e) { /* 单个回调失败不阻断 */ }
    }
  }

  global.DS = { get: get, palette: palette, onChange: onChange, emit: emit,
                FB: FB, SEQ: SEQ };
})(typeof window !== "undefined" ? window : this);
