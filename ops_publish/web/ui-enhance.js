/* ==========================================================================
 * ui-enhance.js —— 全局交互增强层（P3–P6）
 * --------------------------------------------------------------------------
 * 零依赖、纯叠加：不修改 app.js 的渲染与业务语义，只在通用视图容器上加
 * 1) 统一空态（table/panel 无数据时）
 * 2) 图表卡片的语义色圆点标题
 * 3) 指标卡的趋势箭头归一化（纯视觉，不改数值文本）
 * 4) 通知 toast 的设计系统配色（如页面未提供覆盖）
 * 全部通过 DOM 观察器延迟执行，兼容动态渲染与自由排版；可安全重复调用。
 * ========================================================================== */
(function (global) {
  "use strict";
  var viewEl = document.getElementById("view");
  if (!viewEl) return; // 仅门户加载；独立能力页不注入
  // seen 标记「已装饰的具体元素」而非容器本身，确保动态重渲染后仍可再次扫描
  var seen = new WeakSet();

  function deco(root) {
    if (!root) return;

    // 1) 空表/空面板：在无 <tbody> 数据行时插入统一空态（只在未渲染过的位置）
    // R3.5：改调 ds-tokens.js 的 DS.empty 三态工厂（R3.2：🗂️ → archive SVG）
    root.querySelectorAll(".panel").forEach(function (panel) {
      var tb = panel.querySelector("table");
      if (!tb) return;
      var body = tb.querySelector("tbody");
      if (!body || body.children.length) return;
      if (panel.querySelector(".ds-empty")) return;
      if (seen.has(panel)) return;
      seen.add(panel);
      var empty = document.createElement("div");
      if (global.DS && typeof global.DS.empty === "function") {
        empty.innerHTML = global.DS.empty({
          icon: "archive", title: "暂无数据",
          desc: "当前筛选条件下没有可展示的记录"
        });
      } else {
        // 兜底路径与 DS.empty 同构（ds-empty 包装不可缺，独立环境/降级时选择器仍可命中）
        empty.innerHTML = '<div class="ds-state ds-empty" role="status">' +
          '<div class="ds-state-ico">🗂️</div>' +
          '<div class="ds-state-title">暂无数据</div>' +
          '<div class="ds-state-desc">当前筛选条件下没有可展示的记录</div>' +
          '</div>';
      }
      empty.className = "";
      var inner = empty.firstElementChild;
      if (inner) panel.appendChild(inner); else panel.appendChild(empty);
    });

    // 2) 图表卡片：为标题补语义色圆点（纯装饰）
    root.querySelectorAll(".chart-box h4").forEach(function (h) {
      if (h.querySelector(".ds-dot")) return;
      if (seen.has(h)) return;
      seen.add(h);
      var dot = document.createElement("span");
      dot.className = "ds-dot";
      h.insertBefore(dot, h.firstChild);
    });
  }

  // 幂等入口：供手动调用与观察器复用
  function refresh() { deco(viewEl); }
  window.dsUiEnhance = refresh;

  if (window.MutationObserver) {
    var mo = new MutationObserver(function () { refresh(); });
    mo.observe(viewEl, { childList: true, subtree: true });
  }
  // 首次执行（DOMContentLoaded 后再扫描一次）
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", refresh);
  } else {
    refresh();
  }
})(typeof window !== "undefined" ? window : this);
