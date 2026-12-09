/* ==========================================================================
   平台细节增强 —— 零依赖，门户与独立能力页通用
   1) 表格工具：行内筛选 / 表头排序 / CSV 导出 / 复制 Markdown·TSV /
                列显隐 / 密度 / 单表放大 / 双击单元格复制
   2) 视图辅助：自动刷新 / 专注模式 / 回到顶部 / 快捷键帮助 /
                加载骨架屏 / 错误重试 / 打印导出 PDF
   ========================================================================== */
(function () {
  "use strict";

  var PORTAL = !!document.getElementById("view");
  var K = "ops.polish.";
  var enhanced = new WeakSet();
  var viewEl = document.getElementById("view");

  /* ---------------- 通用工具 ---------------- */
  function ls(k, d) { try { var v = localStorage.getItem(K + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } }
  function lsSet(k, v) { try { localStorage.setItem(K + k, JSON.stringify(v)); } catch (e) {} }
  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  function notify(msg, bad) { if (typeof window.toast === "function") window.toast(msg, !!bad); }
  function cur() { try { return (typeof CUR !== "undefined" && CUR && CUR.module) ? CUR : null; } catch (e) { return null; } }
  function pad(n) { return String(n).padStart(2, "0"); }
  function fileName(ext) {
    var el = document.querySelector(".view-title");
    var t = ((el && el.textContent) || "数据表").trim().replace(/[\\/:*?"<>|]/g, "_").slice(0, 40) || "数据表";
    var d = new Date();
    return t + "_" + d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + "_" + pad(d.getHours()) + pad(d.getMinutes()) + "." + ext;
  }
  function download(text, name, mime, bom) {
    var blob = new Blob([(bom ? "\ufeff" : "") + text], { type: mime || "text/plain;charset=utf-8" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); if (a.parentNode) a.remove(); }, 1200);
  }
  function copyText(t) {
    if (navigator.clipboard && navigator.clipboard.writeText) return navigator.clipboard.writeText(t);
    return new Promise(function (res, rej) {
      var ta = document.createElement("textarea");
      ta.value = t; ta.style.cssText = "position:fixed;opacity:0;top:0;left:0";
      document.body.appendChild(ta); ta.select();
      var ok = false; try { ok = document.execCommand("copy"); } catch (e) {}
      ta.remove(); ok ? res() : rej(new Error("当前浏览器不支持自动复制"));
    });
  }
  function refreshView() {
    if (!PORTAL) { location.reload(); return; }
    var c = cur(); if (!c || typeof window.openSub !== "function") return;
    var sc = document.getElementById("content"), top = sc ? sc.scrollTop : 0;
    try { window.openSub(c.module, c.sub, true); } catch (e) { return; }
    setTimeout(function () { if (sc) sc.scrollTop = top; }, 320);
  }

  /* ---------------- 表格增强 ---------------- */
  function colKey(th) {
    return th.getAttribute("data-ou-ci") || (th.textContent || "").trim();
  }
  function numOf(s) {
    s = String(s == null ? "" : s).trim();
    if (!s) return null;
    var t = s.replace(/[,，\s]/g, "").replace(/(%|％|个|条|次|项|台|套|人|天|小时|分钟|分|秒|ms|MB|GB|TB|PB|KB)$/i, "");
    if (/^-?\d+(\.\d+)?$/.test(t)) return parseFloat(t);
    if (/^\d{4}[-\/]\d{1,2}[-\/]\d{1,2}/.test(s)) {
      var d = Date.parse(s.replace(/-/g, "/"));
      if (!isNaN(d)) return d;
    }
    return null;
  }
  function cmpVal(a, b) {
    var ea = !String(a).trim(), eb = !String(b).trim();
    if (ea && eb) return 0;
    if (ea) return 1;                       // 空值恒排末尾
    if (eb) return -1;
    var na = numOf(a), nb = numOf(b);
    if (na !== null && nb !== null) return na - nb;
    if (na !== null) return -1;
    if (nb !== null) return 1;
    return String(a).localeCompare(String(b), "zh-CN", { numeric: true });
  }
  function cellText(cell) {
    if (!cell) return "";
    var c = cell.cloneNode(true);
    var bs = c.querySelectorAll("button");
    for (var i = 0; i < bs.length; i++) bs[i].remove();
    return (c.textContent || "").replace(/\s+/g, " ").trim();
  }
  function state(t) { return t.__ptState; }

  function tableData(t) {
    var st = state(t), head = t.querySelector("thead tr");
    if (!head) return { head: [], rows: [] };
    var cols = [];
    for (var i = 0; i < head.children.length; i++) {
      var th = head.children[i];
      var name = (th.textContent || "").replace(/[▲▼]/g, "").trim();
      var hidden = th.style.display === "none" || !!st.hidden[colKey(th)];
      var action = /操作|动作/.test(name);
      if (!hidden && !action) cols.push({ i: i, name: name || ("字段" + (i + 1)) });
    }
    var rows = [];
    var body = t.tBodies[0];
    if (body) {
      for (var r = 0; r < body.rows.length; r++) {
        var tr = body.rows[r];
        if (tr.style.display === "none") continue;
        rows.push(cols.map(function (c) { return cellText(tr.children[c.i]); }));
      }
    }
    return { head: cols.map(function (c) { return c.name; }), rows: rows };
  }
  function toCsv(d) {
    function q(s) { return '"' + String(s).replace(/"/g, '""').replace(/[\r\n]+/g, " ") + '"'; }
    return [d.head.map(q).join(",")].concat(d.rows.map(function (r) { return r.map(q).join(","); })).join("\r\n");
  }
  function toTsv(d) {
    function q(s) { return String(s).replace(/[\t\r\n]+/g, " "); }
    return [d.head.map(q).join("\t")].concat(d.rows.map(function (r) { return r.map(q).join("\t"); })).join("\n");
  }
  function toMd(d) {
    function q(s) { return String(s).replace(/\|/g, "\\|").replace(/[\r\n]+/g, " "); }
    var out = ["| " + d.head.map(q).join(" | ") + " |",
               "| " + d.head.map(function () { return "---"; }).join(" | ") + " |"];
    d.rows.forEach(function (r) { out.push("| " + r.map(q).join(" | ") + " |"); });
    return out.join("\n");
  }

  function applyFilter(t) {
    var st = state(t), q = (st.q || "").trim().toLowerCase();
    var body = t.tBodies[0], shown = 0, total = 0;
    if (body) {
      for (var i = 0; i < body.rows.length; i++) {
        var tr = body.rows[i]; total++;
        var ok = !q || (tr.textContent || "").toLowerCase().indexOf(q) >= 0;
        tr.style.display = ok ? "" : "none";
        if (ok) shown++;
      }
    }
    var cnt = t.__ptTools.querySelector(".pt-count");
    if (cnt) cnt.textContent = q ? ("显示 " + shown + " / " + total + " 行") : (total + " 行");
  }
  function sortBy(t, idx) {
    var st = state(t), body = t.tBodies[0];
    if (!body) return;
    if (st.col !== idx) { st.col = idx; st.dir = 1; }
    else st.dir = st.dir === 1 ? 2 : (st.dir === 2 ? 0 : 1);

    var rows = t.__ptOriginal.slice();
    if (st.dir) {
      rows.sort(function (a, b) {
        var c = cmpVal(cellText(a.children[idx]), cellText(b.children[idx]));
        return st.dir === 1 ? c : -c;
      });
    }
    for (var i = 0; i < rows.length; i++) body.appendChild(rows[i]);

    var ths = t.querySelectorAll("thead tr th");
    for (var j = 0; j < ths.length; j++) {
      var old = ths[j].querySelector(".pt-arrow"); if (old) old.remove();
      // P6 a11y 纵深：表头排序状态同步 aria-sort（无序时移除属性）
      if (j === idx && st.dir) {
        var ar = document.createElement("span");
        ar.className = "pt-arrow"; ar.textContent = st.dir === 1 ? "▲" : "▼";
        ar.setAttribute("aria-hidden", "true");
        ths[j].appendChild(ar);
        ths[j].setAttribute("aria-sort", st.dir === 1 ? "ascending" : "descending");
      } else {
        ths[j].removeAttribute("aria-sort");
      }
    }
    applyFilter(t);
  }
  function toggleCol(t, key, on) {
    var st = state(t), head = t.querySelector("thead tr");
    if (!head) return;
    for (var i = 0; i < head.children.length; i++) {
      if (colKey(head.children[i]) !== key) continue;
      head.children[i].style.display = on ? "" : "none";
      var body = t.tBodies[0];
      if (body) for (var r = 0; r < body.rows.length; r++) {
        if (body.rows[r].children[i]) body.rows[r].children[i].style.display = on ? "" : "none";
      }
      break;
    }
    st.hidden[key] = !on;
  }
  function openColPop(t, pop) {
    var st = state(t), head = t.querySelector("thead tr");
    if (!head) return;
    var h = '<div class="pt-h">显示列</div>';
    for (var i = 0; i < head.children.length; i++) {
      var th = head.children[i], key = colKey(th);
      var name = (th.textContent || "").replace(/[▲▼]/g, "").trim() || ("字段" + (i + 1));
      h += '<label><input type="checkbox" data-col="' + esc(key) + '"' +
           (st.hidden[key] ? "" : " checked") + '><span>' + esc(name) + '</span></label>';
    }
    pop.innerHTML = h;
    pop.hidden = false;
    pop.onchange = function (e) {
      var cb = e.target.closest("input[data-col]"); if (!cb) return;
      var checked = pop.querySelectorAll("input[data-col]:checked").length;
      if (!checked) { cb.checked = true; notify("至少保留一列", true); return; }
      toggleCol(t, cb.getAttribute("data-col"), cb.checked);
    };
    closeOtherPops(pop);
  }
  function closeOtherPops(except) {
    var ps = document.querySelectorAll(".pt-pop:not([hidden])");
    for (var i = 0; i < ps.length; i++) if (ps[i] !== except) ps[i].hidden = true;
  }

  function enhanceTable(t) {
    if (enhanced.has(t)) return;
    var head = t.querySelector("thead tr"), body = t.tBodies && t.tBodies[0];
    if (!head || !body || head.children.length < 2) return;
    // 独立能力页（非门户）里可能用 table 做布局，收紧条件避免误注入
    if (!PORTAL) {
      if (body.rows.length < 2) return;
      for (var z = 0; z < head.children.length; z++) {
        if (head.children[z].hasAttribute("colspan")) return;
      }
    }
    var parent = t.parentNode; if (!parent) return;
    enhanced.add(t);

    t.__ptOriginal = Array.prototype.slice.call(body.rows);
    t.__ptState = { dir: 0, col: -1, q: "", hidden: {}, compact: ls("compact", false), max: false };

    var tools = document.createElement("span");
    tools.className = "pt-tools";
    tools.innerHTML =
      '<input class="pt-search" type="text" placeholder="筛选本表…" autocomplete="off" spellcheck="false">' +
      '<span class="pt-count"></span>' +
      '<button type="button" class="pt-btn" data-a="csv" title="导出当前筛选 / 排序 / 可见列为 CSV（Excel 可直接打开）">⬇ CSV</button>' +
      '<button type="button" class="pt-btn" data-a="copy" title="复制为 Excel 制表符 / Markdown 表格">⧉ 复制</button>' +
      '<button type="button" class="pt-btn" data-a="cols" title="显示 / 隐藏列">◫ 列</button>' +
      '<button type="button" class="pt-btn" data-a="density" title="切换紧凑 / 舒适行距">▤ 紧凑</button>' +
      '<button type="button" class="pt-btn" data-a="max" title="放大此表（Esc 退出）">⛶ 放大</button>' +
      '<span class="pt-hint">点击表头排序 · 双击单元格复制</span>' +
      '<div class="pt-pop" hidden></div>';
    t.__ptTools = tools;

    // 独立页的表格常包在 overflow:auto 容器里，工具条浮层会被裁切，故挂到容器外
    var host = parent, anchor = t;
    if (!PORTAL && parent.classList && parent.classList.contains("scroll") && parent.parentNode) {
      host = parent.parentNode; anchor = parent;
    }
    // 与已有的「字段排序」工具条合并为一行，避免上下叠两条
    var colbar = null;
    for (var c = 0; c < host.children.length; c++) {
      if (host.children[c].classList && host.children[c].classList.contains("ou-colbar")) { colbar = host.children[c]; break; }
    }
    if (colbar) colbar.appendChild(tools);
    else host.insertBefore(tools, anchor);

    var panel = t.closest ? (t.closest(".panel") || parent) : parent;
    t.__ptPanel = panel;
    if (state(t).compact) { panel.classList.add("pt-compact"); tools.querySelector('[data-a="density"]').classList.add("on"); }

    // 表头点击排序（用 cellIndex 动态取值，兼容字段重排）
    for (var i = 0; i < head.children.length; i++) {
      (function (th) {
        th.classList.add("pt-sortable");
        th.title = "点击排序：升序 → 降序 → 原序";
        th.addEventListener("click", function (e) {
          if (e.target.closest("button,input,a,label")) return;
          sortBy(t, th.cellIndex);
        });
      })(head.children[i]);
    }

    var pop = tools.querySelector(".pt-pop");
    tools.addEventListener("click", function (e) {
      var b = e.target.closest("button[data-a]"); if (!b) return;
      var a = b.getAttribute("data-a"), st = state(t), d;
      if (a === "csv") {
        d = tableData(t);
        if (!d.rows.length) { notify("当前没有可导出的行", true); return; }
        download(toCsv(d), fileName("csv"), "text/csv;charset=utf-8", true);
        notify("已导出 " + d.rows.length + " 行 CSV（含中文 BOM，Excel 可直接打开）");
      } else if (a === "copy") {
        pop.innerHTML = '<div class="pt-h">复制表格为</div>' +
          '<button type="button" class="pt-mi" data-copy="tsv">制表符（粘贴到 Excel / 表格）</button>' +
          '<button type="button" class="pt-mi" data-copy="md">Markdown 表格（贴到月报 / 文档）</button>' +
          '<button type="button" class="pt-mi" data-copy="csv">CSV 文本</button>';
        pop.hidden = false; closeOtherPops(pop);
      } else if (a === "cols") {
        openColPop(t, pop);
      } else if (a === "density") {
        st.compact = !st.compact;
        panel.classList.toggle("pt-compact", st.compact);
        b.classList.toggle("on", st.compact);
        lsSet("compact", st.compact);
      } else if (a === "max") {
        st.max = !st.max;
        panel.classList.toggle("pt-max", st.max);
        document.body.classList.toggle("pt-locked", st.max);
        b.classList.toggle("on", st.max);
        b.textContent = st.max ? "⛶ 还原" : "⛶ 放大";
      }
      if (a !== "copy" && a !== "cols") pop.hidden = true;
    });
    pop.addEventListener("click", function (e) {
      var b = e.target.closest("[data-copy]"); if (!b) return;
      var d = tableData(t), kind = b.getAttribute("data-copy");
      if (!d.rows.length) { notify("当前没有可复制的行", true); return; }
      var text = kind === "md" ? toMd(d) : (kind === "csv" ? toCsv(d) : toTsv(d));
      copyText(text).then(function () { notify("已复制 " + d.rows.length + " 行到剪贴板"); })
                    .catch(function (err) { notify(err.message, true); });
      pop.hidden = true;
    });
    tools.querySelector(".pt-search").addEventListener("input", function (e) {
      state(t).q = e.target.value; applyFilter(t);
    });
    tools.addEventListener("click", function (e) { e.stopPropagation(); });

    applyFilter(t);
  }

  /* ---------------- 视图辅助 ---------------- */
  var auto = { sec: 0, left: 0 };
  var afLabel = null;
  function renderAutoLabel() {
    if (afLabel) {
      afLabel.innerHTML = auto.sec
        ? '⏱ 自动刷新 <span class="pt-k">' + auto.left + "s 后</span>"
        : '⏱ 自动刷新 <span class="pt-k">已关闭</span>';
    }
    var dot = document.getElementById("ptToolsDot");
    if (dot) dot.style.display = auto.sec ? "inline-block" : "none";
  }
  function setAuto(sec) {
    auto.sec = sec; auto.left = sec; lsSet("autorefresh", sec);
    renderAutoLabel(); refreshMenu();
    notify(sec ? ("已开启自动刷新：每 " + (sec >= 60 ? sec / 60 + " 分钟" : sec + " 秒")) : "已关闭自动刷新");
  }
  function busy() {
    if (document.hidden) return true;
    var ae = document.activeElement;
    if (ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA" || ae.tagName === "SELECT" || ae.isContentEditable)) return true;
    if (document.querySelector(".modal.on, .modal-overlay, .pt-overlay, .pt-max")) return true;
    var ci = document.getElementById("cmdkInput");
    if (ci && ci.offsetParent) return true;
    return false;
  }
  function tick() {
    if (!auto.sec) return;
    if (busy()) { auto.left = auto.sec; renderAutoLabel(); return; }
    auto.left--;
    if (auto.left <= 0) { auto.left = auto.sec; refreshView(); }
    renderAutoLabel();
  }

  var toolsMenu = null, toolsBtn = null;
  function closeMenu() { if (toolsMenu) toolsMenu.classList.remove("on"); if (toolsBtn) { toolsBtn.classList.remove("pt-active"); } }
  function refreshMenu() {
    if (!toolsMenu) return;
    var q = toolsMenu.querySelectorAll("[data-af]");
    for (var i = 0; i < q.length; i++) {
      q[i].classList.toggle("sel", Number(q[i].getAttribute("data-af")) === auto.sec);
    }
    var f = toolsMenu.querySelector('[data-mi="focus"]');
    if (f) f.classList.toggle("sel", document.body.classList.contains("pt-focus-on"));
  }
  function buildToolsMenu() {
    var bar = document.querySelector(".topbar-right");
    if (!bar || document.getElementById("ptToolsBtn")) return;
    toolsBtn = document.createElement("button");
    toolsBtn.id = "ptToolsBtn"; toolsBtn.className = "btn-ghost";
    toolsBtn.title = "视图工具（自动刷新 / 专注 / 打印 / 快捷键）";
    toolsBtn.innerHTML = '◈ 工具<span id="ptToolsDot" class="pt-refresh-dot" style="display:none"></span>';
    toolsBtn.onclick = function (e) {
      e.stopPropagation();
      var on = !toolsMenu.classList.contains("on");
      closeOtherPops(null); closeMenu();
      if (on) {
        var r = toolsBtn.getBoundingClientRect();
        toolsMenu.style.top = (r.bottom + 6) + "px";
        toolsMenu.style.left = Math.max(8, r.right - 252) + "px";
        toolsMenu.classList.add("on"); toolsBtn.classList.add("pt-active"); refreshMenu();
      }
    };
    bar.insertBefore(toolsBtn, bar.firstChild);

    toolsMenu = document.createElement("div");
    toolsMenu.id = "ptToolsMenu";
    toolsMenu.innerHTML =
      '<div class="pt-mh">自动刷新</div>' +
      '<button class="pt-mi" data-af="0">关闭 <span class="pt-k">默认</span></button>' +
      '<button class="pt-mi" data-af="30">每 30 秒 <span class="pt-k">值班监控</span></button>' +
      '<button class="pt-mi" data-af="60">每 1 分钟 <span class="pt-k">常规巡检</span></button>' +
      '<button class="pt-mi" data-af="300">每 5 分钟 <span class="pt-k">低频</span></button>' +
      '<div class="pt-mh" id="ptAfState"></div>' +
      '<div class="pt-sep"></div>' +
      '<button class="pt-mi" data-mi="refresh">↻ 立即刷新 <span class="pt-k">R</span></button>' +
      '<button class="pt-mi" data-mi="focus">⛶ 专注模式 <span class="pt-k">F</span></button>' +
      '<button class="pt-mi" data-mi="print">🖨 打印 / 导出 PDF <span class="pt-k">⌘P</span></button>' +
      '<button class="pt-mi" data-mi="top">⬆ 回到顶部</button>' +
      '<button class="pt-mi" data-mi="help">⌨ 快捷键帮助 <span class="pt-k">?</span></button>';
    document.body.appendChild(toolsMenu);
    afLabel = toolsMenu.querySelector("#ptAfState");
    renderAutoLabel();

    toolsMenu.addEventListener("click", function (e) {
      var af = e.target.closest("[data-af]");
      if (af) { setAuto(Number(af.getAttribute("data-af"))); closeMenu(); return; }
      var mi = e.target.closest("[data-mi]"); if (!mi) return;
      var a = mi.getAttribute("data-mi");
      if (a === "refresh") { refreshView(); notify("已刷新当前视图"); }
      else if (a === "focus") toggleFocus();
      else if (a === "print") window.print();
      else if (a === "top") scrollTop();
      else if (a === "help") showHelp();
      closeMenu();
    });
  }
  function toggleFocus(force) {
    var app = document.getElementById("app"); if (!app) return;
    var on = typeof force === "boolean" ? force : !document.body.classList.contains("pt-focus-on");
    document.body.classList.toggle("pt-focus-on", on);
    app.classList.toggle("pt-focus", on);
    notify(on ? "已进入专注模式（F 或 Esc 退出）" : "已退出专注模式");
    refreshMenu();
  }
  var topBtn = null;
  function scroller() { return document.getElementById("content") || document.scrollingElement || document.documentElement; }
  function scrollTop() { var s = scroller(); try { s.scrollTo({ top: 0, behavior: "smooth" }); } catch (e) { s.scrollTop = 0; } }
  function buildFabs() {
    var wrap = document.createElement("div"); wrap.id = "ptFabWrap";
    wrap.innerHTML = '<button type="button" class="pt-fab" id="ptTopBtn" title="回到顶部">↑</button>' +
                     '<button type="button" class="pt-fab" id="ptHelpBtn" title="快捷键帮助（?）">⌨</button>';
    document.body.appendChild(wrap);
    topBtn = wrap.querySelector("#ptTopBtn");
    topBtn.onclick = scrollTop;
    wrap.querySelector("#ptHelpBtn").onclick = showHelp;
    var exit = document.createElement("button");
    exit.id = "ptExitFocus"; exit.textContent = "✕ 退出专注 (Esc)";
    exit.onclick = function () { toggleFocus(false); };
    document.body.appendChild(exit);
    var s = scroller();
    s.addEventListener("scroll", function () {
      var y = s.scrollTop || window.pageYOffset || 0;
      topBtn.classList.toggle("show", y > 220);
    });
  }
  function showHelp() {
    if (document.querySelector(".pt-overlay")) return;
    var ov = document.createElement("div");
    ov.className = "pt-overlay";
    ov.innerHTML = '<div class="pt-dialog" role="dialog" aria-label="快捷键帮助"><header>' +
      '<b>⌨ 快捷键与交互速查</b><button type="button" aria-label="关闭">×</button></header>' +
      '<div class="pt-dbody">' +
      '<div class="pt-dsec">全局</div>' +
      row("Ctrl / ⌘ + K", "打开全局检索（菜单 / 系统 / 指标 / 术语 / 日志）") +
      row("Ctrl + B", "收起 / 展开左侧菜单") +
      row("?", "打开本快捷键帮助") +
      row("Esc", "关闭弹窗 / 退出专注模式 / 关闭放大的表格") +
      '<div class="pt-dsec">当前视图</div>' +
      row("R", "立即刷新当前视图") +
      row("F", "切换专注模式（隐藏顶栏与侧栏，适合投屏）") +
      row("Ctrl / ⌘ + P", "打印当前视图 / 另存为 PDF") +
      '<div class="pt-dsec">数据表格</div>' +
      row("点击表头", "升序 → 降序 → 恢复原序（数字 / 日期 / 中文智能比较）") +
      row("双击单元格", "复制该单元格内容") +
      row("工具条", "行内筛选、CSV 导出、复制 Markdown / TSV、列显隐、紧凑行距、放大表格") +
      '</div></div>';
    function row(k, d) { return '<div class="pt-krow"><kbd>' + esc(k) + '</kbd><span>' + esc(d) + '</span></div>'; }
    document.body.appendChild(ov);
    function close() { ov.remove(); document.removeEventListener("keydown", onKey, true); }
    function onKey(e) { if (e.key === "Escape") { e.stopPropagation(); close(); } }
    ov.addEventListener("click", function (e) { if (e.target === ov || e.target.closest("header button")) close(); });
    document.addEventListener("keydown", onKey, true);
  }

  /* ---------------- DOM 观察：新表格 / 错误重试 ---------------- */
  function injectRetry(box) {
    if (box.querySelector(".pt-retry")) return;
    var b = document.createElement("button");
    b.type = "button"; b.className = "pt-btn pt-retry"; b.textContent = "↻ 重试";
    b.onclick = function () { refreshView(); notify("正在重新加载…"); };
    box.appendChild(document.createTextNode(" ")); box.appendChild(b);
  }
  function scan(root) {
    var tables = root.querySelectorAll ? root.querySelectorAll("table") : [];
    for (var i = 0; i < tables.length; i++) {
      var t = tables[i];
      if (t.closest && t.closest(".pt-pop, .pt-dialog")) continue;
      if (t.querySelector("table")) continue;           // 跳过布局嵌套表
      enhanceTable(t);
    }
    var errs = root.querySelectorAll ? root.querySelectorAll(".err-box") : [];
    for (var j = 0; j < errs.length; j++) injectRetry(errs[j]);
  }
  var timer = null;
  function schedule(root) {
    clearTimeout(timer);
    timer = setTimeout(function () { scan(root); }, 60);
  }

  /* ---------------- 启动 ---------------- */
  function start() {
    buildFabs();
    if (PORTAL) {
      buildToolsMenu();
      auto.sec = Number(ls("autorefresh", 0)) || 0;
      auto.left = auto.sec;
      renderAutoLabel();
      setInterval(tick, 1000);
    }
    scan(PORTAL ? viewEl : document.body);

    var mo = new MutationObserver(function () { schedule(PORTAL ? viewEl : document.body); });
    mo.observe(PORTAL ? viewEl : document.body, { childList: true, subtree: true });

    // 双击单元格复制
    document.addEventListener("dblclick", function (e) {
      var td = e.target.closest && e.target.closest("td,th");
      if (!td || !td.closest("table") || e.target.closest("button,a,input,label")) return;
      var txt = cellText(td);
      if (!txt) return;
      copyText(txt).then(function () { notify("已复制：" + (txt.length > 24 ? txt.slice(0, 24) + "…" : txt)); })
                   .catch(function () {});
    });
    // 点击空白关闭浮层
    document.addEventListener("click", function (e) {
      if (!e.target.closest(".pt-tools")) {
        var ps = document.querySelectorAll(".pt-pop:not([hidden])");
        for (var i = 0; i < ps.length; i++) ps[i].hidden = true;
      }
      if (toolsMenu && !e.target.closest("#ptToolsMenu") && !e.target.closest("#ptToolsBtn")) closeMenu();
    });
    // 全局快捷键
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        var mx = document.querySelector(".pt-max");
        if (mx) {
          mx.classList.remove("pt-max"); document.body.classList.remove("pt-locked");
          var b = mx.querySelector('[data-a="max"]');
          if (b) { b.classList.remove("on"); b.textContent = "⛶ 放大"; }
          var t = mx.querySelector("table"); if (t && state(t)) state(t).max = false;
          return;
        }
        if (document.body.classList.contains("pt-focus-on")) { toggleFocus(false); return; }
      }
      var tag = (e.target && e.target.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || (e.target && e.target.isContentEditable)) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      var ci = document.getElementById("cmdkInput");
      if (ci && ci.offsetParent) return;
      if (e.key === "?") { e.preventDefault(); showHelp(); }
      else if ((e.key || "").toLowerCase() === "f" && PORTAL) { e.preventDefault(); toggleFocus(); }
      else if ((e.key || "").toLowerCase() === "r" && PORTAL) { e.preventDefault(); refreshView(); notify("已刷新当前视图"); }
    });

    // 暴露给其它页面 / 控制台调试
    window.OpsPolish = { refresh: refreshView, help: showHelp, focus: toggleFocus, scan: function () { scan(PORTAL ? viewEl : document.body); } };
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
