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
 * 图标全集（48 个 = 既有 27 + R3.2 新增 21）：
 *   UI 基础：bell moon sun share search close check x clock refresh
 *            download copy plus minus chevron-right chevron-down
 *   运维域：  alert warn check-circle server db chart settings user
 *            users filter list
 *   菜单域（R3.2）：home heart scroll trending-up archive shield monitor
 *            satellite wrench book help-circle
 *   顶栏域（R3.2）：palette link menu
 *   概览卡域（R3.2）：building key ticket mail rocket puzzle trending-down
 *   注：设计文档口径 26→47 少计了与 close 重复的 x（既有 27），实际 48。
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
    list: '<path d="M8 6h12M8 12h12M8 18h12"/><path d="M4 6h.01M4 12h.01M4 18h.01"/>',
    home: '<path d="m4 11 8-7 8 7"/><path d="M6 9.5V20h12V9.5"/><path d="M10 20v-6h4v6"/>',
    heart: '<path d="M12 20s-7.5-4.6-9.3-9.2A4.9 4.9 0 0 1 12 7a4.9 4.9 0 0 1 9.3 3.8C19.5 15.4 12 20 12 20z"/>',
    scroll: '<path d="M6 4h10a2 2 0 0 1 2 2v12a2 2 0 0 0 2 2H8a2 2 0 0 1-2-2z"/><path d="M10 8h5m-5 4h5"/><path d="M6 18a2 2 0 0 0-2 2 2 2 0 0 0 2 2h2"/>',
    "trending-up": '<path d="m3 17 6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8"/><path d="M10 12h4"/>',
    shield: '<path d="M12 3 5 6v5c0 4.5 3 8.5 7 10 4-1.5 7-5.5 7-10V6z"/><path d="m9 12 2 2 4-4.5"/>',
    monitor: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M9 20h6m-3-4v4"/>',
    satellite: '<path d="M7.8 13.2 3 8.4 8.4 3l4.8 4.8z"/><path d="m13.5 10.5 3-3 3 3-3 3z"/><path d="m9.5 14.5 3 3"/><path d="M12.5 21a8 8 0 0 0-7.5-7.5"/>',
    wrench: '<path d="M14.5 6.5a4 4 0 0 0-5.6 4.9L4 16.3V20h3.7l4.9-4.9a4 4 0 0 0 4.9-5.6l-2.6 2.6-2.5-2.5z"/>',
    book: '<path d="M4 19V5a2 2 0 0 1 2-2h14v18H6a2 2 0 0 0-2 2z"/><path d="M8 7h7"/>',
    "help-circle": '<circle cx="12" cy="12" r="8.5"/><path d="M9.5 9.5a2.5 2.5 0 0 1 4.3 1.7c0 1.7-2.5 2-2.5 3.3m0 3v.01"/>',
    palette: '<path d="M12 3a9 9 0 1 0 0 18c1.3 0 2-.9 2-2 0-1.6-1-1.9-1-3 0-1.2 1-2 2.3-2H18a3 3 0 0 0 3-3 9 9 0 0 0-9-8z"/><path d="M7.5 10.5v.01M11 7.5v.01M15.5 8.5v.01"/>',
    link: '<path d="M9.5 14.5 14.5 9.5"/><path d="m11 6.5 2-2a4 4 0 0 1 5.7 5.7l-2 2"/><path d="m13 17.5-2 2A4 4 0 0 1 5.3 13.8l2-2"/>',
    menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    building: '<rect x="4" y="3" width="16" height="18" rx="1"/><path d="M9 7h.01M15 7h.01M9 11h.01M15 11h.01M9 15h.01M15 15h.01"/><path d="M10 21v-3h4v3"/>',
    key: '<circle cx="8" cy="15" r="4.5"/><path d="m11 12 8-8"/><path d="m16 5 3 3"/>',
    ticket: '<path d="M3 9V7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v2a2 2 0 0 0 0 6v2a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-2a2 2 0 0 0 0-6z"/><path d="M13 5v2m0 10v2"/>',
    mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
    rocket: '<path d="M12 15c-2.2-.9-3.4-2.1-4.3-4.3C9 6.4 11.4 3.7 16 3c-.3 4.6-1.9 7.8-4 12z"/><path d="M7.7 10.7 5 12l2 2-1 2 2.3-.6"/><path d="M13.3 16.3 12 19l2-1 2 2 .6-2.3"/><circle cx="13.5" cy="9.5" r="1.2"/>',
    puzzle: '<path d="M10 4a2 2 0 1 1 4 0v1h4v4h1a2 2 0 1 1 0 4h-1v4h-4v1a2 2 0 1 1-4 0v-1H6v-4H5a2 2 0 1 1 0-4h1V5h4z"/><path d="M12 9.5v.01"/>',
    "trending-down": '<path d="m3 7 6 6 4-4 8 8"/><path d="M15 17h6v-6"/>'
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
