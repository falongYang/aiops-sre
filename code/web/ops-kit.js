/* ops-kit.js —— 前端工具层收敛单源（R7 C 批）
 *
 * 背景：esc×21 / http 封装×10 / toast×8 DOM / fmtTime×6 各页重复实现。
 * 本文件提供唯一实现，ops-console / itsm-console / cmdb-console /
 * console-ext / v2 五套脚本以「别名法」消费（本地实现体删除，调用点不动）。
 *
 * 引入约束：<script src="/static/ops-kit.js"></script> 必须在上述脚本之前。
 */
(function (global) {
  "use strict";

  /* HTML 转义：& < > " ' 全量转义，null/undefined 归一为空串 */
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* fetch 封装：同源会话 cookie + JSON 请求头 + 非 2xx 统一错误
   * - opts.body 存在且未显式指定 method 时默认 POST；非字符串 body 自动 JSON 序列化
   * - 非 2xx 抛 err（带 status / body / message），默认自动 toast 错误提示
   * - opts.silent = true 时不自动 toast（调用方自行处理错误展示） */
  function http(path, opts) {
    opts = opts || {};
    var init = { credentials: "same-origin", headers: {} };
    if (opts.method) init.method = opts.method;
    if (opts.body !== undefined && opts.body !== null) {
      if (!init.method) init.method = "POST";
      if (typeof opts.body !== "string") {
        init.headers["Content-Type"] = "application/json";
      }
      init.body = typeof opts.body === "string" ? opts.body : JSON.stringify(opts.body);
    }
    return fetch(path, init).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var msg = (j && (j.error || j.message)) || ("HTTP " + r.status);
          var err = new Error(msg);
          err.status = r.status;
          err.body = j;
          if (!opts.silent) toast(msg, "err");
          throw err;
        }
        return j;
      });
    });
  }

  /* 全局单 DOM Toast：id=opskit-toast 首次调用自动创建（样式沿用 ops-ui 风格）
   * kind: ok | err | info（兼容旧布尔签名：true 视为 err）
   * 3s 自动消失；展示期内同 msg 重复调用合并计数（显示「msg ×N」） */
  var _toastTimer = null, _toastMsg = null, _toastCount = 0;
  function toast(msg, kind) {
    var bad = kind === "err" || kind === true;
    var text = String(msg == null ? "" : msg);
    var el = document.getElementById("opskit-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "opskit-toast";
      el.style.cssText = "position:fixed;right:20px;bottom:20px;z-index:2100;" +
        "max-width:420px;padding:10px 16px;border-radius:8px;font-size:12.5px;" +
        "line-height:1.6;color:#fff;box-shadow:0 8px 24px rgba(0,0,0,.22);" +
        "opacity:0;transition:opacity .18s;pointer-events:none;";
      document.body.appendChild(el);
    }
    el.style.background = bad ? "#9d2f24" : "#17211c";
    el.className = bad ? "err" : "";
    if (_toastMsg === text && _toastCount > 0) _toastCount += 1;
    else { _toastMsg = text; _toastCount = 1; }
    el.textContent = _toastCount > 1 ? text + " ×" + _toastCount : text;
    el.style.opacity = "1";
    clearTimeout(_toastTimer);
    _toastTimer = setTimeout(function () {
      el.style.opacity = "0";
      _toastMsg = null;
      _toastCount = 0;
    }, 3000);
  }

  /* 时间格式化（单源口径）：
   * - 秒级时间戳（>1e9）/ 毫秒级时间戳（>1e12）/ ISO 时间字符串
   * - 相对时间 "Ns / Nm / Nh / Nd"（N 秒/分/时/天前）
   * → 本地 "MM-DD HH:MM"（同年）或 "YYYY-MM-DD HH:MM"（跨年）；无法解析原样返回 */
  function fmtTime(v) {
    if (v == null || v === "") return "-";
    var s = String(v).trim();
    var rel = /^(\d+(?:\.\d+)?)\s*([smhd])$/i.exec(s);
    var n = Number(s);
    var t = NaN;
    if (rel) {
      var unit = { s: 1e3, m: 6e4, h: 36e5, d: 864e5 }[rel[2].toLowerCase()];
      t = Date.now() - Number(rel[1]) * unit;
    } else if (!isNaN(n)) {
      if (n > 1e12) t = n;
      else if (n > 1e9) t = n * 1000;
    } else {
      t = Date.parse(s);
    }
    if (isNaN(t)) return String(v);
    var d = new Date(t);
    if (isNaN(d.getTime())) return String(v);
    function p(x) { return (x < 10 ? "0" : "") + x; }
    var hm = p(d.getHours()) + ":" + p(d.getMinutes());
    if (d.getFullYear() === new Date().getFullYear()) {
      return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + hm;
    }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + hm;
  }

  function $(sel, root) { return (root || document).querySelector(sel); }

  /* querySelectorAll → 真 Array（可 forEach/map，免类数组转换） */
  function $$(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  function debounce(fn, ms) {
    var t = null;
    return function () {
      var self = this, args = arguments;
      clearTimeout(t);
      t = setTimeout(function () { fn.apply(self, args); }, ms || 200);
    };
  }

  global.OpsKit = {
    esc: esc, http: http, toast: toast, fmtTime: fmtTime,
    $: $, $$: $$, debounce: debounce
  };
})(window);
