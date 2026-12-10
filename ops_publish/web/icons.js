/* ==========================================================================
 * icons.js —— 全站 SVG 图标资产层（sprite 基础设施，P5）
 * --------------------------------------------------------------------------
 * 设计目标：为逐步替换 emoji 图标提供统一基础设施：
 *   1. 按需注入隐藏 <svg> sprite（symbol 定义，一次注入全页复用）
 *   2. DS.icon(name, size) 返回 <svg><use> 内联 HTML（缺图标时回退安全空串）
 * 使用：
 *   el.innerHTML = DS.icon("bell") + ' 站内信';
 *   // 装饰性图标应包裹 <span aria-hidden="true">…</span>，按钮加 aria-label
 * T5.3 扩全集：核心 UI + 运维域常用图标，覆盖 T4 新增交互
 * （向导/批量/回链/状态件），存量 emoji 在改动处逐步迁移。
 * ==========================================================================
 * 图标全集（26 个）：
 *   UI 基础：bell moon sun share search close check x clock refresh
 *            download copy plus minus chevron-right chevron-down
 *   运维域：  alert warn check-circle server db chart settings user
 *            users filter list
 * ========================================================================== */
(function (global) {
  "use strict";

  var ICONS = {
    bell: '<path d="M12 3a5.5 5.5 0 0 0-5.5 5.5c0 4-1.5 5.5-2 6.5h15c-.5-1-2-2.5-2-6.5A5.5 5.5 0 0 0 12 3z"/><path d="M10 18a2 2 0 0 0 4 0"/>',
    moon: '<path d="M20 13.5A8 8 0 1 1 10.5 4 6.5 6.5 0 0 0 20 13.5z"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/>',
    share: '<circle cx="6" cy="12" r="2.5"/><circle cx="17" cy="6" r="2.5"/><circle cx="17" cy="18" r="2.5"/><path d="m8.3 10.8 6.4-3.6m-6.4 5.6 6.4 3.6"/>',
    search: '<circle cx="11" cy="11" r="6"/><path d="m16.5 16.5 4 4"/>',
    close: '<path d="M6 6l12 12M18 6 6 18"/>',
    check: '<path d="m4.5 12.5 5 5L19.5 7"/>',
    x: '<path d="M6 6l12 12M18 6 6 18"/>',
    clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.5 2"/>',
    refresh: '<path d="M20 12a8 8 0 1 1-2.3-5.6"/><path d="M20 3v4h-4"/>',
    download: '<path d="M12 4v11m0 0 4-4m-4 4-4-4"/><path d="M4 19h16"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    minus: '<path d="M5 12h14"/>',
    "chevron-right": '<path d="m9 5 7 7-7 7"/>',
    "chevron-down": '<path d="m5 9 7 7 7-7"/>',
    alert: '<path d="M12 4 2.5 20h19z"/><path d="M12 10v4m0 3v.01"/>',
    warn: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V13m0 3.5v.01"/>',
    "check-circle": '<circle cx="12" cy="12" r="8.5"/><path d="m8 12.5 3 3 5.5-6"/>',
    server: '<rect x="3.5" y="4" width="17" height="6.5" rx="1.5"/><rect x="3.5" y="13.5" width="17" height="6.5" rx="1.5"/><path d="M7 7.2h.01M7 16.7h.01"/>',
    db: '<ellipse cx="12" cy="6" rx="7.5" ry="3"/><path d="M4.5 6v12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3V6"/><path d="M4.5 12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3"/>',
    chart: '<path d="M4 20V4"/><path d="M4 20h16"/><path d="M8 16v-5m4 5V8m4 8v-3"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2.5v3m0 13v3M2.5 12h3m13 0h3M5.3 5.3l2.1 2.1m9.2 9.2 2.1 2.1M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4.5 21a7.5 7.5 0 0 1 15 0"/>',
    users: '<circle cx="9" cy="8.5" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><circle cx="17" cy="9.5" r="2.5"/><path d="M16 15.5a4.5 4.5 0 0 1 5.5 4.5"/>',
    filter: '<path d="M4 5h16l-6.5 7.5V19l-3 1.5v-8z"/>',
    list: '<path d="M8 6h12M8 12h12M8 18h12"/><path d="M4 6h.01M4 12h.01M4 18h.01"/>'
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
