/* 应用内确认 / 提示 / 输入弹窗 —— 替代浏览器原生 confirm/alert/prompt。
   原生对话框触发时整页会被浏览器压暗成黑底遮罩，关闭即“黑底闪一下”，
   故统一改用自带深绿半透明遮罩（rgba(12,26,19,.45)，与平台 .modal 一致）的
   应用内弹窗。本文件零依赖、自带样式，可直接 <script src="/static/confirm-modal.js"></script> 引入任意页面。
   暴露全局：confirmModal(title, message, danger, okLabel) -> Promise<boolean>
             alertModal(title, message)            -> Promise<void>
             promptModal(title, message, value)    -> Promise<string|null> */
(function () {
  "use strict";

  var CSS_ID = "cx-modal-style";
  if (typeof document !== "undefined" && !document.getElementById(CSS_ID)) {
    /* P1 弹窗收敛：全站唯一确认/提示/输入弹窗。样式消费 --ds-* 令牌（缺省时回退固定值），
       使门户与能力页的弹窗圆角/阴影/焦点环与 design-system 保持一致。 */
    var css = [
      ".cx-mask{position:fixed;inset:0;z-index:99999;display:flex;align-items:center;justify-content:center;",
      "background:rgba(12,26,19,.45);animation:cxFade .12s ease-out;}",
      "@keyframes cxFade{from{opacity:0}to{opacity:1}}",
      ".cx-box{width:min(440px,94vw);max-height:86vh;overflow:auto;background:var(--ds-surface,#fff);",
      "border-radius:var(--ds-r-pop,12px);box-shadow:var(--ds-shadow-pop,0 12px 32px rgba(20,50,35,.16));",
      "font-family:inherit;border:1px solid var(--ds-line,#E2E9E5);}",
      ".cx-box header{font-size:15px;font-weight:600;color:var(--ds-ink,#0c1a13);padding:16px 18px 0;",
      "display:flex;justify-content:space-between;align-items:center;}",
      ".cx-box .cx-x{cursor:pointer;color:#9bb3a8;font-size:20px;line-height:1;padding:0 2px;}",
      ".cx-box .cx-x:hover{color:var(--ds-danger,#d94b3d);}",
      ".cx-box .cx-body{padding:12px 18px 18px;color:var(--ds-ink-2,#17211c);font-size:13px;line-height:1.75;white-space:pre-wrap;}",
      ".cx-box .cx-input{width:100%;box-sizing:border-box;margin-top:10px;padding:8px 10px;",
      "border:1px solid var(--ds-line,#cfd9d2);border-radius:var(--ds-r-ctrl,8px);font-size:13px;",
      "color:var(--ds-ink,#17211c);font-family:inherit;}",
      ".cx-box .cx-input:focus{outline:none;border-color:var(--ds-brand,#0A7F4B);box-shadow:0 0 0 2px color-mix(in srgb, var(--ds-brand,#0A7F4B) 15%, transparent);}",
      ".cx-box footer{padding:0 18px 16px;display:flex;justify-content:flex-end;gap:10px;}",
      ".cx-box button{font-size:13px;padding:7px 16px;border-radius:var(--ds-r-ctrl,8px);cursor:pointer;",
      "border:1px solid var(--ds-brand,#0A7F4B);background:var(--ds-brand,#0A7F4B);color:var(--ds-on-brand,#000);font-family:inherit;}",
      ".cx-box button.cx-gray{background:var(--ds-surface,#fff);color:#3a4a42;border-color:#cdd6d0;}",
      ".cx-box button.cx-danger{background:var(--ds-danger,#d94b3d);border-color:var(--ds-danger,#d94b3d);}"
    ].join("");
    var style = document.createElement("style");
    style.id = CSS_ID;
    style.textContent = css;
    document.head.appendChild(style);
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  // 单例遮罩：多次调用共用同一层，避免堆叠
  function mount(boxHtml) {
    var old = document.querySelector(".cx-mask");
    if (old) old.remove();
    var ov = document.createElement("div");
    ov.className = "cx-mask";
    ov.setAttribute("role", "dialog");
    ov.setAttribute("aria-modal", "true");
    ov.innerHTML = '<div class="cx-box">' + boxHtml + "</div>";
    document.body.appendChild(ov);
    // P6 a11y 纵深：弹窗内 Tab 焦点循环（focus trap），不让焦点逃逸到底层页面
    ov.addEventListener("keydown", function (e) {
      if (e.key !== "Tab") return;
      var f = ov.querySelectorAll("button, input, select, textarea, [href], [tabindex]:not([tabindex='-1'])");
      if (!f.length) return;
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && (document.activeElement === first || document.activeElement === ov)) {
        e.preventDefault(); last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault(); first.focus();
      }
    });
    return ov;
  }

  /* P1（审计安全项）：message 统一 esc 转义；danger 增加第四参 okLabel，
     回滚 / 归档 / 踢出等非删除场景不再误显示「确认删除」。 */
  function confirmModal(title, message, danger, okLabel) {
    return new Promise(function (resolve) {
      var ov = mount(
        '<header>' + esc(title || "确认操作") + '<span class="cx-x" data-r="0" aria-label="关闭">×</span></header>' +
        '<div class="cx-body">' + esc(message || "") + "</div>" +
        '<footer>' +
          '<button class="cx-gray" data-r="0">取消</button>' +
          '<button class="' + (danger ? "cx-danger" : "") + '" data-r="1">' + esc(danger ? (okLabel || "确认删除") : "确认") + "</button>" +
        "</footer>"
      );
      var settled = false;
      function done(r) { if (settled) return; settled = true; ov.remove(); resolve(!!r); }
      ov.addEventListener("click", function (e) {
        if (e.target === ov) return done(false);                 // 点击遮罩外 = 取消
        var b = e.target.closest ? e.target.closest("[data-r]") : null;
        if (b) done(b.getAttribute("data-r") === "1");
      });
      ov.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { e.preventDefault(); done(false); }
        else if (e.key === "Enter") { e.preventDefault(); done(true); }
      });
      var box = ov.querySelector(".cx-box"); if (box) { box.tabIndex = -1; box.focus(); }
    });
  }

  function alertModal(title, message) {
    return new Promise(function (resolve) {
      var ov = mount(
        '<header>' + esc(title || "提示") + '<span class="cx-x" data-r="ok" aria-label="关闭">×</span></header>' +
        '<div class="cx-body">' + esc(message || "") + "</div>" +
        '<footer><button data-r="ok">确定</button></footer>'
      );
      var settled = false;
      function done() { if (settled) return; settled = true; ov.remove(); resolve(); }
      ov.addEventListener("click", function (e) { if (e.target === ov || (e.target.closest && e.target.closest("[data-r]"))) done(); });
      ov.addEventListener("keydown", function (e) { if (e.key === "Escape" || e.key === "Enter") { e.preventDefault(); done(); } });
      var box = ov.querySelector(".cx-box"); if (box) { box.tabIndex = -1; box.focus(); }
    });
  }

  function promptModal(title, message, def) {
    return new Promise(function (resolve) {
      var ov = mount(
        '<header>' + esc(title || "输入") + '<span class="cx-x" data-r="cancel" aria-label="关闭">×</span></header>' +
        '<div class="cx-body">' + esc(message || "") +
          '<input class="cx-input" type="text" value="' + esc(def == null ? "" : def) + '">' +
        "</div>" +
        '<footer>' +
          '<button class="cx-gray" data-r="cancel">取消</button>' +
          '<button data-r="ok">确定</button>' +
        "</footer>"
      );
      var input = ov.querySelector(".cx-input");
      if (input && input.focus) { input.focus(); if (input.select) input.select(); }
      var settled = false;
      function done(val) { if (settled) return; settled = true; ov.remove(); resolve(val); }
      ov.addEventListener("click", function (e) {
        if (e.target === ov) return done(null);
        var b = e.target.closest ? e.target.closest("[data-r]") : null;
        if (!b) return;
        done(b.getAttribute("data-r") === "ok" ? (input ? input.value : "") : null);
      });
      ov.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { e.preventDefault(); done(null); }
        else if (e.key === "Enter") { e.preventDefault(); done(input ? input.value : ""); }
      });
    });
  }

  window.confirmModal = confirmModal;
  window.alertModal = alertModal;
  window.promptModal = promptModal;
})();
