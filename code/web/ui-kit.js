/* ==========================================================================
 * ui-kit.js —— 全站显示偏好与细节体验（门户 + 独立能力页共用，零依赖）
 *  1. 显示偏好中心：密度 / 字号 / 斑马纹 / 圆角 / 动效 / 截断提示，本机持久化
 *     并通过 localStorage + postMessage 在门户与 iframe 能力页之间同步
 *  2. 文本截断全文提示：被省略的文字 hover 显示全文，点击复制
 *  3. 表格工具：表头排序、列显隐、导出当前表格 CSV
 *  4. 快捷键帮助（?）与回到顶部（Alt+↑）
 * ========================================================================== */
(function (global) {
  "use strict";

  var KEY = "ops.ui.prefs.v1";
  var DEFAULTS = {
    density: "comfortable", font: "normal", zebra: "off",
    radius: "round", motion: "on", tip: "on"
  };
  var prefs = read();

  function read() {
    try {
      var o = JSON.parse(global.localStorage.getItem(KEY) || "{}") || {};
      var out = {};
      Object.keys(DEFAULTS).forEach(function (k) { out[k] = o[k] || DEFAULTS[k]; });
      return out;
    } catch (e) {
      var d = {}; Object.keys(DEFAULTS).forEach(function (k) { d[k] = DEFAULTS[k]; });
      return d;
    }
  }
  function save() {
    try { global.localStorage.setItem(KEY, JSON.stringify(prefs)); } catch (e) {}
    broadcast();
  }
  function broadcast() {
    var msg = { __uiKit: "prefs", prefs: prefs };
    try {
      if (global.parent && global.parent !== global) global.parent.postMessage(msg, "*");
      Array.prototype.forEach.call(document.querySelectorAll("iframe"), function (f) {
        try { f.contentWindow.postMessage(msg, "*"); } catch (e) {}
      });
    } catch (e) {}
  }
  function apply() {
    var r = document.documentElement;
    ["density", "font", "zebra", "radius", "motion"].forEach(function (k) {
      r.setAttribute("data-ui-" + k, prefs[k]);
    });
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* ---------------------------------------------------------------- 弹窗 */
  var mask = null, dialogBody = null, dialogTitle = null, mode = "prefs";

  var GROUPS = [
    { key: "density", title: "界面密度", desc: "紧凑模式收紧卡片、表格与侧栏留白，一屏展示更多数据。",
      opts: [["comfortable", "舒适"], ["compact", "紧凑"]] },
    { key: "font", title: "界面字号", desc: "标准沿用各页面默认字号；偏大适合投屏，偏小适合密集排查。",
      opts: [["normal", "标准"], ["small", "偏小"], ["large", "偏大"]] },
    { key: "zebra", title: "表格斑马纹", desc: "隔行浅色底，便于横向阅读宽表。",
      opts: [["off", "关闭"], ["on", "开启"]] },
    { key: "radius", title: "圆角风格", desc: "平直模式将卡片、按钮改为小圆角，视觉更硬朗。",
      opts: [["round", "圆润"], ["flat", "平直"]] },
    { key: "motion", title: "界面动效", desc: "关闭后停用过渡与动画，低配终端或远程桌面更流畅。",
      opts: [["on", "开启"], ["off", "关闭"]] },
    { key: "tip", title: "截断全文提示", desc: "被省略的文字 hover 显示完整内容，点击可复制。",
      opts: [["on", "开启"], ["off", "关闭"]] }
  ];

  function helpHtml() {
    var rows = [
      ["⌘ / Ctrl + K", "打开全局命令面板，检索菜单、系统、指标、术语"],
      ["⌘ / Ctrl + B", "收起 / 展开左侧菜单（收起后点击图标弹出子菜单）"],
      ["?", "打开本快捷键说明"],
      ["Esc", "关闭弹窗 / 命令面板 / 子菜单浮层"],
      ["Alt + ↑", "回到页面顶部"],
      ["输入关键字", "所有下拉框支持模糊匹配，↑ ↓ 选择、Enter 确认"],
      ["点击表头", "对当前表格按该列升序 / 降序 / 还原排序"],
      ["双击单元格", "复制该单元格文本，可直接粘贴"],
      ["批量选择", "勾选多行后批量复制、导出 CSV 或执行同一操作"],
      ["☆ 收藏本页", "把当前视图加入侧栏「我的收藏」，访问记录自动沉淀"],
      ["表格工具", "列显隐、导出 CSV、复制整表（可粘贴到 Excel）"]
    ];
    return '<div class="bd">' + rows.map(function (r) {
      return '<div class="ui-help-row"><span>' + esc(r[1]) +
        '</span><span><span class="ui-kbd">' + esc(r[0]) + "</span></span></div>";
    }).join("") + "</div>";
  }

  function prefsHtml() {
    return '<div class="bd">' + GROUPS.map(function (g) {
      return '<div class="grp"><div class="gl">' + esc(g.title) + "</div>" +
        '<div class="gd">' + esc(g.desc) + "</div>" +
        '<div class="ui-opts">' + g.opts.map(function (o) {
          return '<button type="button" class="ui-opt' + (prefs[g.key] === o[0] ? " on" : "") +
            '" data-k="' + g.key + '" data-v="' + o[0] + '">' + esc(o[1]) + "</button>";
        }).join("") + "</div></div>";
    }).join("") + "</div>";
  }

  function buildDialog() {
    mask = document.createElement("div");
    mask.className = "ui-mask";
    mask.innerHTML = '<div class="ui-dialog"><div class="hd"><b id="uiDlgTitle"></b>' +
      '<span id="uiDlgClose" title="关闭">×</span></div>' +
      '<div id="uiDlgBody"></div>' +
      '<div class="ft"><span>设置自动保存在本机，并在门户与所有能力页同步生效</span>' +
      '<button type="button" id="uiReset">恢复默认</button></div></div>';
    document.body.appendChild(mask);
    dialogTitle = mask.querySelector("#uiDlgTitle");
    dialogBody = mask.querySelector("#uiDlgBody");
    mask.querySelector("#uiDlgClose").onclick = closeDialog;
    mask.onclick = function (e) { if (e.target === mask) closeDialog(); };
    mask.querySelector("#uiReset").onclick = function () {
      prefs = {}; Object.keys(DEFAULTS).forEach(function (k) { prefs[k] = DEFAULTS[k]; });
      apply(); save(); renderDialog(); scanAll();
      toast("已恢复默认显示设置");
    };
    dialogBody.addEventListener("click", function (e) {
      var b = e.target.closest(".ui-opt");
      if (!b) return;
      prefs[b.dataset.k] = b.dataset.v;
      apply(); save(); renderDialog(); scanAll();
    });
  }
  function renderDialog() {
    if (!mask) return;
    dialogTitle.textContent = mode === "help" ? "快捷键与操作提示" : "显示偏好设置";
    dialogBody.innerHTML = mode === "help" ? helpHtml() : prefsHtml();
    mask.querySelector("#uiReset").style.display = mode === "help" ? "none" : "";
  }
  function openDialog(m) {
    if (!mask) buildDialog();
    mode = m || "prefs";
    renderDialog();
    mask.classList.add("show");
  }
  function closeDialog() { if (mask) mask.classList.remove("show"); }

  function toast(msg) {
    /* P1 交互件收敛：统一委托 OpsUI.toast（单一 DOM / 2600ms / 错误态支持） */
    if (global.OpsUI && global.OpsUI.toast) { global.OpsUI.toast(msg, false); return; }
    var d = document.getElementById("uiToast");
    if (!d) {
      d = document.createElement("div");
      d.id = "uiToast";
      document.body.appendChild(d);
    }
    d.textContent = msg;
    d.classList.add("show");
    clearTimeout(d._t);
    d._t = setTimeout(function () { d.classList.remove("show"); }, 2600);
  }

  /* -------------------------------------------------- 截断文本全文提示 */
  var TIP_SEL = [
    "td", "th", ".v2-term .d", ".v2-kpi .v", ".v2-kpi .s", ".card .cl", ".card .cs",
    ".sub-item .st", ".mod-head .mt", ".view-title", ".cmdk-item .tx b",
    ".cmdk-item .tx small", ".v2-sc .nm", ".v2-dl dd", ".v2-facet .fi",
    ".v2-method .nm", ".v2-method .ds", ".ui-help-row span"
  ].join(",");
  var tipBox = null;

  function scanTips(root) {
    if (prefs.tip !== "on") return;
    var els = (root || document).querySelectorAll(TIP_SEL);
    var n = Math.min(els.length, 600);
    for (var i = 0; i < n; i++) {
      var el = els[i];
      if (el.hasAttribute("ui-full")) continue;
      var txt = String(el.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt) continue;
      if (el.scrollWidth > el.clientWidth + 1 || txt.length > 30) {
        el.setAttribute("ui-full", txt);
      }
    }
  }
  function ensureTip() {
    if (tipBox) return tipBox;
    tipBox = document.createElement("div");
    tipBox.className = "ui-tip";
    document.body.appendChild(tipBox);
    tipBox.onclick = function () {
      var txt = tipBox._full || "";
      if (global.navigator.clipboard) {
        global.navigator.clipboard.writeText(txt).then(function () { toast("已复制全文"); },
          function () { toast("复制失败，请手动选中"); });
      } else { toast("请手动选中复制"); }
    };
    return tipBox;
  }
  function showTip(el, x, y) {
    if (prefs.tip !== "on") return;
    var t = ensureTip();
    t._full = el.getAttribute("ui-full");
    t.innerHTML = esc(t._full) + "<small>点击复制全文</small>";
    t.classList.add("show");
    var W = global.innerWidth, H = global.innerHeight;
    var w = t.offsetWidth, h = t.offsetHeight;
    t.style.left = Math.max(8, Math.min(x + 12, W - w - 10)) + "px";
    t.style.top = Math.max(8, Math.min(y + 14, H - h - 10)) + "px";
  }
  function hideTip() { if (tipBox) tipBox.classList.remove("show"); }

  /* -------------------------------------------------------- 表格工具 */
  function cellText(c) { return String((c && c.textContent) || "").replace(/\s+/g, " ").trim(); }
  function cmpText(a, b) {
    var na = parseFloat(a.replace(/[,%\s¥]/g, "")), nb = parseFloat(b.replace(/[,%\s¥]/g, ""));
    if (!isNaN(na) && !isNaN(nb) && a.replace(/[^\d.\-]/g, "").length > 0) return na - nb;
    return a.localeCompare(b, "zh-CN");
  }
  function tableText(t, sep) {
    var lines = [];
    Array.prototype.forEach.call(t.rows, function (r) {
      var cells = Array.prototype.map.call(r.cells, function (c) {
        if (c.classList.contains("ui-col-hidden")) return null;
        return cellText(c).replace(/\t/g, " ");
      }).filter(function (x) { return x !== null; });
      lines.push(cells.join(sep));
    });
    return lines.join("\n");
  }
  function copyText(txt, okMsg) {
    if (global.navigator.clipboard) {
      global.navigator.clipboard.writeText(txt).then(
        function () { toast(okMsg); },
        function () { toast("复制失败，请手动选中"); });
    } else { toast("当前环境不支持剪贴板，请手动选中"); }
  }
  function exportCSV(t) {
    var lines = [];
    Array.prototype.forEach.call(t.rows, function (r) {
      var cells = Array.prototype.map.call(r.cells, function (c) {
        if (c.classList.contains("ui-col-hidden")) return null;
        return '"' + cellText(c).replace(/"/g, '""') + '"';
      }).filter(function (x) { return x !== null; });
      lines.push(cells.join(","));
    });
    var blob = new Blob(["\ufeff" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = "表格导出_" + new Date().toISOString().slice(0, 10) + ".csv";
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1500);
    toast("已导出当前表格 CSV");
  }
  function toggleCol(t, idx, on) {
    var head = t.tHead && t.tHead.rows[0];
    /* 固定列宽表格用 colgroup 定义宽度，隐藏列时 col 也要同步隐藏，避免错位 */
    var cg = t.querySelector("colgroup");
    if (cg && cg.children[idx]) cg.children[idx].classList.toggle("ui-col-hidden", !on);
    if (head && head.cells[idx]) head.cells[idx].classList.toggle("ui-col-hidden", !on);
    Array.prototype.forEach.call(t.tBodies, function (b) {
      Array.prototype.forEach.call(b.rows, function (r) {
        if (r.cells[idx]) r.cells[idx].classList.toggle("ui-col-hidden", !on);
      });
    });
  }
  function bindTable(t) {
    if (t.dataset.uiTable) return;
    var head = t.tHead && t.tHead.rows[0];
    var body = t.tBodies && t.tBodies[0];
    if (!head || !head.cells.length || !body || body.rows.length < 1) return;
    var wrap = t.closest(".v2-table-wrap") || t.parentElement;
    if (!wrap || !wrap.parentNode) return;
    if (wrap.previousElementSibling &&
        wrap.previousElementSibling.classList.contains("ui-tbar")) return;
    t.dataset.uiTable = "1";

    var bar = document.createElement("div");
    bar.className = "ui-tbar";
    bar.innerHTML = '<span class="lb">表格工具</span>' +
      '<span class="pos"><button type="button" class="ui-tbtn" data-a="cols">▦ 列显隐</button>' +
      '<div class="ui-cols"></div></span>' +
      '<button type="button" class="ui-tbtn" data-a="csv">⬇ 导出当前表格</button>' +
      '<button type="button" class="ui-tbtn" data-a="copy">⧉ 复制表格</button>' +
      '<span class="v2-muted">共 ' + body.rows.length +
        " 行 · 点击表头排序 · 双击单元格复制</span>";
    wrap.parentNode.insertBefore(bar, wrap);

    var cols = bar.querySelector(".ui-cols");
    cols.innerHTML = Array.prototype.map.call(head.cells, function (c, i) {
      return '<label><input type="checkbox" checked data-i="' + i + '">' +
        esc(cellText(c) || ("第 " + (i + 1) + " 列")) + "</label>";
    }).join("");
    cols.addEventListener("change", function (e) {
      if (!e.target.dataset || e.target.dataset.i === undefined) return;
      toggleCol(t, Number(e.target.dataset.i), e.target.checked);
    });
    bar.addEventListener("click", function (e) {
      var b = e.target.closest(".ui-tbtn");
      if (!b) return;
      if (b.dataset.a === "cols") { cols.classList.toggle("show"); return; }
      if (b.dataset.a === "csv") exportCSV(t);
      if (b.dataset.a === "copy") copyText(tableText(t, "\t"), "已复制整表，可直接粘贴到 Excel");
    });
    document.addEventListener("click", function (e) {
      if (!bar.contains(e.target)) cols.classList.remove("show");
    });

    /* 用行上的初始序号做「还原」，避免 Ajax 重绘后旧行引用失效 */
    function ensureIdx() {
      Array.prototype.forEach.call(body.rows, function (r, i) {
        if (r.dataset.uiIdx === undefined) r.dataset.uiIdx = String(i);
      });
    }
    ensureIdx();
    Array.prototype.forEach.call(head.cells, function (th, idx) {
      if (th.classList.contains("ui-sortable")) return;
      th.classList.add("ui-sortable");
      th.addEventListener("click", function () {
        var dir = th.dataset.uiDir === "asc" ? "desc" : (th.dataset.uiDir === "desc" ? "" : "asc");
        Array.prototype.forEach.call(head.cells, function (h) {
          h.dataset.uiDir = ""; h.classList.remove("asc", "desc");
        });
        ensureIdx();
        var rows = Array.prototype.slice.call(body.rows);
        if (!dir) {
          rows.sort(function (a, b) {
            return Number(a.dataset.uiIdx) - Number(b.dataset.uiIdx);
          });
        } else {
          th.dataset.uiDir = dir;
          th.classList.add(dir);
          rows.sort(function (a, b) {
            var v = cmpText(cellText(a.cells[idx]), cellText(b.cells[idx]));
            return dir === "asc" ? v : -v;
          });
        }
        rows.forEach(function (r) { body.appendChild(r); });
      });
    });
  }
  function scanTables() {
    var list = document.querySelectorAll("table.v2-tb, .panel table, .content table");
    var n = Math.min(list.length, 30);
    for (var i = 0; i < n; i++) {
      try { bindTable(list[i]); } catch (e) {}
    }
  }

  /* ------------------------------------------------------------ 悬浮工具 */
  function buildDock() {
    if (document.querySelector(".ui-dock")) return;
    var d = document.createElement("div");
    d.className = "ui-dock";
    d.innerHTML = '<button type="button" id="uiPrefsBtn" title="显示偏好设置" aria-label="显示偏好设置"><span aria-hidden="true">⚙</span> 显示</button>' +
      '<button type="button" id="uiHelpBtn" title="快捷键说明（?）">? 快捷键</button>' +
      '<button type="button" id="uiTop" title="回到顶部（Alt+↑）">↑ 回顶</button>';
    document.body.appendChild(d);
    d.querySelector("#uiPrefsBtn").onclick = function () { openDialog("prefs"); };
    d.querySelector("#uiHelpBtn").onclick = function () { openDialog("help"); };
    d.querySelector("#uiTop").onclick = function () {
      global.scrollTo({ top: 0, behavior: prefs.motion === "on" ? "smooth" : "auto" });
      try { document.querySelector(".content").scrollTop = 0; } catch (e) {}
    };
    var top = d.querySelector("#uiTop");
    global.addEventListener("scroll", function () {
      top.classList.toggle("show", global.scrollY > 380 ||
        (document.querySelector(".content") || {}).scrollTop > 380);
    }, { passive: true });
  }

  /* -------------------------------------------------------------- 调度 */
  var scheduled = false;
  function scanAll() {
    scanTips();
    scanTables();
  }
  function schedule() {
    if (scheduled) return;
    scheduled = true;
    var later = function () { scheduled = false; scanAll(); };
    if (global.requestAnimationFrame) global.requestAnimationFrame(later);
    else global.setTimeout(later, 60);
  }
  function bindGlobal() {
    document.addEventListener("mouseover", function (e) {
      var el = e.target && e.target.closest ? e.target.closest("[ui-full]") : null;
      if (el) showTip(el, e.clientX, e.clientY); else hideTip();
    });
    document.addEventListener("dblclick", function (e) {
      var c = e.target && e.target.closest ? e.target.closest("td") : null;
      if (!c) return;
      var txt = cellText(c);
      if (txt) copyText(txt, "已复制单元格内容");
    });
    document.addEventListener("keydown", function (e) {
      var tag = (e.target && e.target.tagName || "").toUpperCase();
      var typing = tag === "INPUT" || tag === "TEXTAREA" || e.target.isContentEditable;
      if (e.key === "Escape") { closeDialog(); hideTip(); return; }
      if (typing) return;
      if (e.key === "?" || e.key === "F1") {
        e.preventDefault(); openDialog("help");
      } else if (e.altKey && (e.key === "ArrowUp" || e.key.toLowerCase() === "t")) {
        e.preventDefault();
        global.scrollTo({ top: 0, behavior: prefs.motion === "on" ? "smooth" : "auto" });
      }
    });
    global.addEventListener("storage", function (e) {
      if (e.key !== KEY) return;
      prefs = read(); apply(); renderDialog();
    });
    global.addEventListener("message", function (e) {
      var d = e.data;
      if (!d || d.__uiKit !== "prefs" || !d.prefs) return;
      var next = {};
      Object.keys(DEFAULTS).forEach(function (k) { next[k] = d.prefs[k] || DEFAULTS[k]; });
      prefs = next; apply(); renderDialog();
    });
    if (typeof MutationObserver !== "undefined") {
      var mo = new MutationObserver(function (muts) {
        for (var i = 0; i < muts.length; i++) {
          if (muts[i].addedNodes && muts[i].addedNodes.length) { schedule(); break; }
        }
      });
      mo.observe(document.documentElement, { childList: true, subtree: true });
    }
  }

  function boot() {
    apply();
    buildDock();
    bindGlobal();
    schedule();
    /* 动态渲染的表格/文本在首屏数据回来后再扫一次 */
    setTimeout(scanAll, 1200);
    setTimeout(scanAll, 3000);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else { boot(); }

  global.UIKit = {
    version: "1.0.0",
    get prefs() { return prefs; },
    apply: apply, save: save, open: openDialog, close: closeDialog,
    scan: scanAll, toast: toast
  };
})(window);
