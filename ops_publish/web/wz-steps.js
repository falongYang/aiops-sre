/* wz-steps.js — 状态机节点条 / 向导步骤条组件（T4.1/T4.2）
 *
 * 两用：
 *   1) 向导步骤条：WZ.steps(container, [{key,label},...], currentIdx)
 *      当前步高亮、已完成打勾、未到达灰显
 *   2) 状态机节点条：WZ.flow(container, ["待处理","处理中","已恢复"], "处理中")
 *      命中节点及之前全部高亮，用于工单/事故状态展示
 *
 * 样式随组件注入（幂等），任一页面引入即生效，无第三方依赖。
 */
(function (global) {
  "use strict";

  if (!document.getElementById("wz-steps-style")) {
    var st = document.createElement("style");
    st.id = "wz-steps-style";
    st.textContent =
      ".wz-steps{display:flex;align-items:flex-start;gap:0;margin:2px 0 14px}" +
      ".wz-step{flex:1;display:flex;flex-direction:column;align-items:center;position:relative;" +
      "min-width:0;padding:0 4px}" +
      ".wz-step .wz-dot{width:26px;height:26px;border-radius:50%;display:flex;align-items:center;" +
      "justify-content:center;font-size:12px;font-weight:700;background:#eef2ef;color:#8a978f;" +
      "border:2px solid #d8e2da;position:relative;z-index:1;transition:all .18s}" +
      ".wz-step .wz-lab{font-size:11px;color:#7a877f;margin-top:6px;text-align:center;" +
      "white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}" +
      ".wz-step::before{content:'';position:absolute;top:13px;left:-50%;width:100%;height:2px;" +
      "background:#e2e8e3}" +
      ".wz-step:first-child::before{display:none}" +
      ".wz-step.done .wz-dot{background:var(--ds-brand-50,#EEF6F2);border-color:var(--ds-brand-300,#7BEAB2);color:var(--ds-brand-700,#006A34)}" +
      ".wz-step.done::before{background:var(--ds-brand-300,#7BEAB2)}" +
      ".wz-step.cur .wz-dot{background:var(--ds-brand,#0A7F4B);border-color:var(--ds-brand,#0A7F4B);color:var(--ds-on-brand,#000);" +
      "box-shadow:0 0 0 4px color-mix(in srgb, var(--ds-brand,#0A7F4B) 16%, transparent)}" +
      ".wz-step.cur .wz-lab{color:#111;font-weight:600}" +
      ".wz-step.cur::before{background:var(--ds-brand-300,#7BEAB2)}" +
      ".wz-steps.sm .wz-dot{width:18px;height:18px;font-size:9px}" +
      ".wz-steps.sm .wz-lab{font-size:10px;margin-top:4px}" +
      ".wz-steps.sm .wz-step::before{top:8px}";
    document.head.appendChild(st);
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* steps: [{key,label}] 或 ["标签",...]；cur: 当前步下标（0 起） */
  function steps(container, items, cur, opts) {
    opts = opts || {};
    var list = (items || []).map(function (x, i) {
      return typeof x === "object" ? { key: x.key || i, label: x.label || x.key || "" }
                                   : { key: i, label: String(x) };
    });
    var h = '<div class="wz-steps' + (opts.small ? " sm" : "") + '" role="group" aria-label="步骤">';
    list.forEach(function (s, i) {
      var cls = i < cur ? " done" : (i === cur ? " cur" : "");
      var dot = i < cur ? "✓" : String(i + 1);
      h += '<div class="wz-step' + cls + '" data-step="' + esc(s.key) + '">' +
        '<div class="wz-dot">' + dot + '</div><div class="wz-lab">' + esc(s.label) + "</div></div>";
    });
    h += "</div>";
    if (typeof container === "string") {
      var el = document.querySelector(container);
      if (el) el.innerHTML = h;
      return el;
    }
    container.innerHTML = h;
    return container;
  }

  /* 状态机节点条：nodes 全集，active 当前状态名（命中前的全部高亮） */
  function flow(container, nodes, active, opts) {
    var idx = (nodes || []).indexOf(active);
    return steps(container, nodes, idx < 0 ? 0 : idx, opts);
  }

  global.WZ = global.WZ || {};
  global.WZ.steps = steps;
  global.WZ.flow = flow;
})(window);
