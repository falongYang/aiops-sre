/* ==========================================================================
 * icons.js —— 全站 SVG 图标资产层（sprite 基础设施，P5）
 * --------------------------------------------------------------------------
 * 设计目标：为逐步替换 emoji 图标提供统一基础设施：
 *   1. 按需注入隐藏 <svg> sprite（symbol 定义，一次注入全页复用）
 *   2. DS.icon(name, size) 返回 <svg><use> 内联 HTML（缺图标时回退安全空串）
 * 使用：
 *   el.innerHTML = DS.icon("bell") + ' 站内信';
 *   // 装饰性图标应包裹 <span aria-hidden="true">…</span>，按钮加 aria-label
 * 现阶段为基础设施 + 首批核心图标（bell/moon/sun/share/search/close），
 * 存量 emoji 不做全量替换，仅在新增/改动处逐步迁移。
 * ========================================================================== */
(function (global) {
  "use strict";

  /* 首批核心图标（24×24 viewBox，currentColor 描边，1.6 线宽） */
  var ICONS = {
    bell: '<path d="M12 3a5.5 5.5 0 0 0-5.5 5.5c0 4-1.5 5.5-2 6.5h15c-.5-1-2-2.5-2-6.5A5.5 5.5 0 0 0 12 3z"/><path d="M10 18a2 2 0 0 0 4 0"/>',
    moon: '<path d="M20 13.5A8 8 0 1 1 10.5 4 6.5 6.5 0 0 0 20 13.5z"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/>',
    share: '<circle cx="6" cy="12" r="2.5"/><circle cx="17" cy="6" r="2.5"/><circle cx="17" cy="18" r="2.5"/><path d="m8.3 10.8 6.4-3.6m-6.4 5.6 6.4 3.6"/>',
    search: '<circle cx="11" cy="11" r="6"/><path d="m16.5 16.5 4 4"/>',
    close: '<path d="M6 6l12 12M18 6 6 18"/>'
  };

  var SPRITE_ID = "ds-icon-sprite";

  /* 注入（幂等）：隐藏 sprite 容器，所有 symbol 集中定义 */
  function ensureSprite() {
    if (typeof document === "undefined") return;
    if (document.getElementById(SPRITE_ID)) return;
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.id = SPRITE_ID;
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    svg.style.cssText = "position:absolute;width:0;height:0;overflow:hidden;";
    var inner = "";
    for (var name in ICONS) {
      inner += '<symbol id="ds-i-' + name + '" viewBox="0 0 24 24" fill="none" ' +
        'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
        ICONS[name] + "</symbol>";
    }
    svg.innerHTML = inner;
    document.body.appendChild(svg);
  }

  /* 取图标内联 HTML；未知名返回空串（调用方模板安全拼接） */
  function icon(name, size) {
    if (!ICONS[name]) return "";
    ensureSprite();
    var s = size || 16;
    return '<svg class="ds-icon" width="' + s + '" height="' + s + '" viewBox="0 0 24 24" ' +
      'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" ' +
      'stroke-linejoin="round" aria-hidden="true" focusable="false">' +
      '<use href="#ds-i-' + name + '"/></svg>';
  }

  var DS = global.DS || (global.DS = {});
  DS.icon = icon;
  DS.ICONS = Object.keys(ICONS);
})(typeof window !== "undefined" ? window : this);
