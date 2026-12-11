/* ==========================================================================
 * V2 独立能力页共用工具（零第三方依赖）
 * fetch 封装 / 转义 / 时间 / 下载 / 纯 SVG 折线图 / 放大弹窗 / 下拉填充
 * ========================================================================== */
(function (global) {
  "use strict";
  /* P2：色彩经 ds-tokens.js 统一消费 --ds-* 令牌（缺脚本时回退原固定值） */
  var COLORS = (global.DS ? DS.palette(8) :
    ["#0A7F4B", "#3b7fd4", "#e9871a", "#9b59b6", "#d94b3d",
     "#00a8a8", "#c9740b", "#6c7bd4"]);

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(v, d) {
    var x = Number(v);
    return isNaN(x) ? (d || 0) : x;
  }
  function fmtNum(v) {
    var x = Number(v) || 0;
    if (Math.abs(x) >= 10000) return (x / 10000).toFixed(1) + "万";
    if (Math.abs(x) >= 100) return x.toFixed(0);
    if (Math.abs(x) >= 10) return x.toFixed(1);
    return x.toFixed(2);
  }
  function fmtTime(v) {
    if (!v) return "-";
    var t = Number(v);
    if (!isNaN(t) && t > 1e9) {
      var d = new Date(t * 1000);
      if (!isNaN(d.getTime())) {
        return d.toLocaleString("zh-CN", { hour12: false, month: "2-digit",
          day: "2-digit", hour: "2-digit", minute: "2-digit" });
      }
    }
    return String(v);
  }
  function q(name, def) {
    return new URLSearchParams(location.search).get(name) || def || "";
  }
  function toast(msg) {
    if (global.OpsUI && global.OpsUI.toast) { global.OpsUI.toast(msg); return; }
    var el = document.getElementById("v2toast");
    if (!el) {
      el = document.createElement("div"); el.id = "v2toast";
      el.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:2000;" +
        "background:#11271c;color:#eaf6ee;padding:10px 16px;border-radius:9px;" +
        "font-size:12.5px;box-shadow:0 10px 30px rgba(0,0,0,.25);opacity:0;transition:.2s";
      document.body.appendChild(el);
    }
    el.textContent = msg; el.style.opacity = "1";
    clearTimeout(el._t);
    /* P1 交互件收敛：时长统一 2600ms（与 OpsUI.toast 一致） */
    el._t = setTimeout(function () { el.style.opacity = "0"; }, 2600);
  }
  async function api(path, opts) {
    var o = Object.assign({ credentials: "same-origin" }, opts || {});
    if (o.body && typeof o.body !== "string") {
      o.headers = Object.assign({ "Content-Type": "application/json" }, o.headers || {});
      o.body = JSON.stringify(o.body);
    }
    var r = await fetch(path, o);
    if (!r.ok) {
      var msg = "HTTP " + r.status;
      try { var j = await r.json(); msg = j.error || msg; } catch (e) { }
      throw new Error(msg);
    }
    return r.json();
  }
  async function download(url, filename) {
    var r = await fetch(url, { credentials: "same-origin" });
    if (!r.ok) throw new Error("导出失败：HTTP " + r.status);
    var b = await r.blob();
    var u = URL.createObjectURL(b);
    var a = document.createElement("a");
    a.href = u; a.download = filename || "export.csv";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(u); }, 3000);
  }
  function highlight(text, words) {
    var t = esc(text);
    (words || []).forEach(function (w) {
      if (!w || w.length < 2) return;
      var re = new RegExp("(" + String(w).replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "gi");
      t = t.replace(re, "<mark>$1</mark>");
    });
    return t;
  }
  function fillSelect(sel, items, placeholder, current) {
    if (!sel) return;
    var html = placeholder ? '<option value="">' + esc(placeholder) + "</option>" : "";
    (items || []).forEach(function (it) {
      var v = typeof it === "string" ? it : (it.value != null ? it.value : it.key);
      var t = typeof it === "string" ? it : (it.title || it.name || it.label || v);
      html += '<option value="' + esc(v) + '"' +
        (String(current || "") === String(v) ? " selected" : "") + ">" + esc(t) + "</option>";
    });
    sel.innerHTML = html;
    if (current != null && current !== "") sel.value = String(current);
    if (global.OpsUI && global.OpsUI.syncCombos) {
      var p = sel.parentNode;
      if (p && p.classList && p.classList.contains("ou-combo")) global.OpsUI.syncCombos(p);
    }
  }
  function enhance(root) {
    if (global.OpsUI && global.OpsUI.enhanceSelects) global.OpsUI.enhanceSelects(root || document);
  }

  /* 纯 SVG 多序列折线图：坐标轴 + 网格 + 折线 + 端点 */
  function chart(svg, series, opts) {
    if (!svg) return;
    opts = opts || {};
    var rect = svg.getBoundingClientRect();
    var W = Math.max(320, Math.round(rect.width || svg.clientWidth || 900));
    var H = Math.max(160, Math.round(rect.height || svg.clientHeight || 270));
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("preserveAspectRatio", "none");
    var pad = { l: 58, r: 14, t: 14, b: 26 };
    var all = [];
    (series || []).forEach(function (s) {
      (s.points || []).forEach(function (p) { all.push({ t: num(p.ts), v: num(p.value) }); });
    });
    if (!all.length) {
      svg.innerHTML = '<text x="' + (W / 2) + '" y="' + (H / 2) +
        '" text-anchor="middle" font-size="12" fill="#8a9a91">暂无时序数据</text>';
      return;
    }
    var vals = all.map(function (x) { return x.v; });
    var ts = all.map(function (x) { return x.t; });
    var mn = Math.min.apply(null, vals), mx = Math.max.apply(null, vals);
    if (mn === mx) { mn -= 1; mx += 1; }
    var t0 = Math.min.apply(null, ts), t1 = Math.max.apply(null, ts);
    if (t0 === t1) t1 = t0 + 1;
    var X = function (t) { return pad.l + (t - t0) / (t1 - t0) * (W - pad.l - pad.r); };
    var Y = function (v) { return H - pad.b - (v - mn) / (mx - mn) * (H - pad.t - pad.b); };
    var h = "";
    for (var i = 0; i <= 4; i++) {
      var v = mn + (mx - mn) * i / 4, yy = Y(v);
      h += '<line x1="' + pad.l + '" y1="' + yy.toFixed(1) + '" x2="' + (W - pad.r) +
        '" y2="' + yy.toFixed(1) + '" stroke="#eef2ef" stroke-width="1"/>';
      h += '<text x="' + (pad.l - 6) + '" y="' + (yy + 3).toFixed(1) +
        '" text-anchor="end" font-size="10" fill="#8a9a91">' + esc(fmtNum(v)) + "</text>";
    }
    h += '<line x1="' + pad.l + '" y1="' + (H - pad.b) + '" x2="' + (W - pad.r) +
      '" y2="' + (H - pad.b) + '" stroke="#dfe7e2"/>';
    h += '<text x="' + pad.l + '" y="' + (H - 8) + '" font-size="10" fill="#8a9a91">' +
      esc(fmtTime(t0)) + "</text>";
    h += '<text x="' + (W - pad.r) + '" y="' + (H - 8) + '" text-anchor="end" ' +
      'font-size="10" fill="#8a9a91">' + esc(fmtTime(t1)) + "</text>";
    (series || []).forEach(function (s, si) {
      var color = COLORS[si % COLORS.length];
      var pts = (s.points || []).map(function (p) {
        return X(num(p.ts)).toFixed(1) + "," + Y(num(p.value)).toFixed(1);
      }).join(" ");
      if (!pts) return;
      if (opts.area !== false && (series || []).length <= 3) {
        var first = s.points[0], last = s.points[s.points.length - 1];
        h += '<polygon points="' + X(num(first.ts)).toFixed(1) + "," + (H - pad.b) +
          " " + pts + " " + X(num(last.ts)).toFixed(1) + "," + (H - pad.b) +
          '" fill="' + color + '" opacity=".07"/>';
      }
      h += '<polyline points="' + pts + '" fill="none" stroke="' + color +
        '" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>';
      if ((s.points || []).length <= 80) {
        (s.points || []).forEach(function (p) {
          h += '<circle cx="' + X(num(p.ts)).toFixed(1) + '" cy="' +
            Y(num(p.value)).toFixed(1) + '" r="2" fill="' + color + '"><title>' +
            esc(fmtTime(p.ts) + " · " + fmtNum(p.value)) + "</title></circle>";
        });
      }
    });
    svg.innerHTML = h;
  }

  function miniChart(svg, points, color) {
    if (!svg) return;
    var W = 240, H = 56;
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("preserveAspectRatio", "none");
    var vs = (points || []).map(function (p) { return num(p.value); });
    if (!vs.length) { svg.innerHTML = ""; return; }
    var mn = Math.min.apply(null, vs), mx = Math.max.apply(null, vs);
    if (mn === mx) { mn -= 1; mx += 1; }
    var pts = vs.map(function (v, i) {
      return (i / Math.max(1, vs.length - 1) * W).toFixed(1) + "," +
        (H - 4 - (v - mn) / (mx - mn) * (H - 8)).toFixed(1);
    }).join(" ");
    svg.innerHTML = '<polyline points="' + pts + '" fill="none" stroke="' +
      (color || COLORS[0]) + '" stroke-width="1.8"/>';
  }

  /* 放大弹窗 */
  var _mask = null;
  function modal(title, contentHtml, onMount) {
    closeModal();
    _mask = document.createElement("div");
    _mask.className = "v2-mask show";
    _mask.innerHTML = '<div class="v2-modal"><div class="mh"><h2>' + esc(title) +
      '</h2><button type="button" class="v2-btn sm" data-close="1">✕ 关闭</button></div>' +
      '<div class="mb">' + contentHtml + "</div></div>";
    document.body.appendChild(_mask);
    _mask.addEventListener("click", function (e) {
      if (e.target === _mask || e.target.closest("[data-close]")) closeModal();
    });
    if (typeof onMount === "function") onMount(_mask.querySelector(".mb"));
    return _mask.querySelector(".mb");
  }
  function closeModal() {
    if (_mask && _mask.parentNode) _mask.parentNode.removeChild(_mask);
    _mask = null;
  }
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && _mask) closeModal();
  });

  /* =====================================================================
   * 门户融合桥：能力页以 iframe 承载时，与门户 SPA 通过 postMessage 协作。
   * 消息方向：
   *   子 → 父  ops:ready / ops:navigate / ops:openurl / ops:fullscreen / ops:toast
   *   父 → 子  ops:theme / ops:params
   * ===================================================================== */
  function embedded() {
    try { return global.self !== global.top; } catch (e) { return true; }
  }
  function post(type, data) {
    if (!embedded()) return false;
    try {
      global.parent.postMessage(Object.assign({ type: type, src: location.pathname },
        data || {}), "*");
      return true;
    } catch (e) { return false; }
  }
  function navigate(module, sub, params) {
    if (!post("ops:navigate", { module: module, sub: sub, params: params || {} })) {
      global.location.href = "/#" + module + "/" + sub;
    }
  }
  function openUrl(url) { post("ops:openurl", { url: url }); }
  function fullscreen() { post("ops:fullscreen", {}); }
  function backPortal() { navigate("workbench", "overview"); }
  function bridgeToast(msg) { post("ops:toast", { message: msg }); }
  function mountTools() {
    if (!embedded() || q("embed") === "1") return;
    if (document.getElementById("v2FrameTools")) return;
    var box = document.createElement("div");
    box.id = "v2FrameTools";
    box.className = "v2-frame-tools";
    box.innerHTML =
      '<button type="button" data-b="back" title="返回门户工作台">⤴ 返回门户</button>' +
      '<button type="button" data-b="full" title="全屏查看当前能力页">⛶ 全屏</button>' +
      '<button type="button" data-b="new" title="在新窗口打开">↗ 新窗口</button>';
    document.body.appendChild(box);
    box.addEventListener("click", function (e) {
      var b = e.target.closest("[data-b]");
      if (!b) return;
      if (b.dataset.b === "back") backPortal();
      else if (b.dataset.b === "full") fullscreen();
      else global.open(global.location.href, "_blank");
    });
  }
  /* T1 品牌色：主题 + 品牌色统一由 DS.bindThemeBridge 接收处理；
   * v2 系能力页额外的 ou-dark class toggle 保留独立监听 */
  if (global.DS && DS.bindThemeBridge) DS.bindThemeBridge();
  global.addEventListener("message", function (e) {
    var d = e.data || {};
    if (d.type === "ops:theme") {
      document.body.classList.toggle("ou-dark", d.theme === "dark");
    }
  });
  function ready() {
    mountTools();
    post("ops:ready", { title: document.title, q: location.search });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ready);
  } else {
    ready();
  }

  global.V2 = {
    COLORS: COLORS, esc: esc, num: num, fmtNum: fmtNum, fmtTime: fmtTime,
    q: q, toast: toast, api: api, download: download, highlight: highlight,
    fillSelect: fillSelect, enhance: enhance, chart: chart, miniChart: miniChart,
    modal: modal, closeModal: closeModal,
    bridge: {
      embedded: embedded, post: post, navigate: navigate, openUrl: openUrl,
      fullscreen: fullscreen, backPortal: backPortal, toast: bridgeToast
    }
  };
})(window);
