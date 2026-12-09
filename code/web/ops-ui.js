/* ==========================================================================
 * OpsUI · 智能运维监控平台「轻量前端能力层」（零第三方依赖 / 无构建步骤）
 * --------------------------------------------------------------------------
 * 设计目标：不改后端、不引 CDN，用一份脚本为所有页面统一提供：
 *   1. 自动排版 / 自由排版 切换（组内卡片、图表、仪表盘、表格可拖动定位 + 缩放）
 *   2. 统一返回按钮（全站唯一实现）
 *   3. 文字点击下钻 / 卡片点击下钻（无需独立「下钻」按钮）
 *   4. 表格字段升降级（上移 / 下移）排序
 *   5. 表格操作按钮按全局权限点控制 增 / 删 / 改 / 查
 * 布局与列顺序持久化到 localStorage，按页面 key 隔离；后端 IAM 仍是最终防线。
 * ========================================================================== */
(function (global) {
  "use strict";

  var LS = global.localStorage;
  var PREFIX = "opsui.v1.";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function read(key) {
    try { return JSON.parse(LS.getItem(PREFIX + key) || "null"); } catch (e) { return null; }
  }
  function write(key, val) {
    try { LS.setItem(PREFIX + key, JSON.stringify(val)); } catch (e) { /* 隐私模式忽略 */ }
  }
  function drop(key) {
    try { LS.removeItem(PREFIX + key); } catch (e) { }
  }

  /* ---------------- 轻提示（全站唯一 Toast 实现，P1 收敛） ----------------
   * 所有页面/脚本的 toast 反馈统一委托到此处，保证视觉与时长一致：
   *   时长 2600ms；isError=true 时红底提示错误态。 */
  var _toastEl = null, _toastTimer = null;
  function toast(msg, isError) {
    if (!_toastEl) {
      _toastEl = document.createElement("div");
      _toastEl.className = "ou-toast";
      _toastEl.setAttribute("role", "status");
      _toastEl.setAttribute("aria-live", "polite");
      document.body.appendChild(_toastEl);
    }
    _toastEl.textContent = msg;
    _toastEl.classList.toggle("err", !!isError);
    _toastEl.classList.add("show");
    clearTimeout(_toastTimer);
    _toastTimer = setTimeout(function () { _toastEl.classList.remove("show"); }, 2600);
  }

  /* ---------------- 权限 ---------------- */
  // 平台权限点是「模块:菜单」语义，显式列出写类权限点（与后端 _WRITE_HINT_SUFFIX 一致）。
  // ext:admin 是区分「可写角色」与「只读访客」的统一标志。
  var WRITE_RE = /:(admin|write|manage|config|create|add|update|edit|delete|remove|save|publish|ingest|collect|parse|rules|rule|model|designer|defs|silence|channel|subscribe|compress|smart|ticket|discovery|changes|archive)$/i;

  function can(perms, perm) {
    perms = perms || [];
    if (!perm) return true;
    for (var i = 0; i < perms.length; i++) {
      var p = String(perms[i]);
      if (p === "*" || p === perm) return true;
      if (p.slice(-2) === ":*" && perm.indexOf(p.slice(0, -1)) === 0) return true;
    }
    return false;
  }

  /** 由 /api/me 载荷计算增删改查能力位；后端下发 caps 时优先采用。 */
  function capsOf(me) {
    me = me || {};
    if (me.caps) return Object.assign({ read: true, create: false, update: false,
      delete: false, export: true }, me.caps);
    var perms = me.perms || [];
    if (perms.indexOf("*") >= 0) {
      return { read: true, create: true, update: true, delete: true, export: true, admin: true };
    }
    var writer = perms.some(function (p) {
      return p === "ext:admin" || WRITE_RE.test(p);
    });
    return {
      read: perms.length > 0,
      create: writer,
      update: writer,
      delete: writer,
      export: perms.length > 0,
      admin: false
    };
  }

  /** 按权限显隐元素：data-cap="create|update|delete|read|export" 或 data-perm="xxx:yyy" */
  function applyPerm(root, me) {
    if (!root) return;
    var caps = capsOf(me), perms = (me && me.perms) || [];
    var a = root.querySelectorAll("[data-cap]");
    for (var i = 0; i < a.length; i++) {
      a[i].hidden = !caps[a[i].getAttribute("data-cap")];
    }
    var b = root.querySelectorAll("[data-perm]");
    for (var j = 0; j < b.length; j++) {
      b[j].hidden = !can(perms, b[j].getAttribute("data-perm"));
    }
  }

  /** 由操作文案推断能力位（后端未显式声明 perm 时的兜底，配合 label 使用）。 */
  function capOfAction(label, api) {
    var s = String(label || "") + " " + String(api || "");
    if (/删除|移除|注销|踢出|撤销|清空/.test(s) || /\/delete|\/remove/.test(s)) return "delete";
    if (/新建|新增|创建|添加|建单|导入|克隆|接入/.test(s) || /\/create|\/add|\/import/.test(s)) return "create";
    if (/编辑|修改|更新|保存|配置|调整|启停|发布|执行|确认|处理|重试/.test(s) ||
      /\/update|\/edit|\/save|\/publish/.test(s)) return "update";
    if (/导出|下载|打印/.test(s)) return "export";
    return "read";
  }

  /* ---------------- 统一返回按钮 ---------------- */
  function back(opts) {
    opts = opts || {};
    var el = document.createElement(opts.href ? "a" : "button");
    el.className = "ou-back" + (opts.className ? " " + opts.className : "");
    el.innerHTML = '<span class="ou-arrow">←</span><span>' + esc(opts.text || "返回") + "</span>";
    if (opts.href) { el.href = opts.href; }
    else { el.type = "button"; }
    if (opts.onClick) el.addEventListener("click", opts.onClick);
    if (opts.title) el.title = opts.title;
    return el;
  }

  /** 把页面上任意一个旧返回控件替换成统一实现（保持原生 DOM 位置不变）。 */
  function mountBack(oldEl, opts) {
    if (typeof oldEl === "string") oldEl = document.querySelector(oldEl);
    if (!oldEl || !oldEl.parentNode) return null;
    var el = back(opts);
    oldEl.parentNode.replaceChild(el, oldEl);
    return el;
  }

  /* ---------------- 文字 / 卡片点击下钻 ---------------- */
  /** 仅标注可下钻元素样式（供 SPA 复用容器时配合 document 级事件委托使用）。 */
  function markDrillable(root) {
    if (!root) return;
    var list = root.querySelectorAll("[data-drill]");
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      var isCard = el.hasAttribute("data-ou-card") ||
        /\b(card|kpi|hp-kpi|hp-ico|cx-ico|panel)\b/.test(el.className || "");
      el.classList.add(isCard ? "ou-clickable" : "ou-drill");
    }
    // 已有应用内跳转契约（data-mod，如工作台 KPI/模块卡）的元素补可点击视觉提示
    var linked = root.querySelectorAll("[data-mod],[data-drill]");
    for (var k = 0; k < linked.length; k++) {
      if (/\b(card|kpi|wb-kpi|an-kpi|hp-kpi|hp-ico|cx-ico|wb-mod|wb-ins|panel)\b/
        .test(linked[k].className || "")) linked[k].classList.add("ou-clickable");
    }
  }

  function drillify(root, handler) {
    if (!root || typeof handler !== "function") return;
    markDrillable(root);
    root.addEventListener("click", function (e) {
      var el = e.target.closest("[data-drill]");
      if (!el || !root.contains(el)) return;
      // 自由排版拖拽中不触发下钻
      if (root.querySelector(".ou-dragging")) return;
      e.preventDefault();
      e.stopPropagation();
      var raw = el.getAttribute("data-drill"), payload;
      try { payload = JSON.parse(raw); } catch (ex) { payload = raw; }
      handler(payload, el);
    });
  }

  /* ---------------- 表格字段升降级排序 ---------------- */
  function columnOrder(root, opts) {
    opts = opts || {};
    var tables = root.querySelectorAll("table");
    var baseKey = opts.key || "cols";

    function tagCells(table) {
      var head = table.querySelector("thead tr");
      if (!head) return [];
      var n = head.children.length;
      var names = [];
      for (var i = 0; i < n; i++) {
        names.push((head.children[i].textContent || "").trim() || ("字段 " + (i + 1)));
        var rows = table.querySelectorAll("tr");
        for (var r = 0; r < rows.length; r++) {
          if (rows[r].children.length >= n && rows[r].children[i]) {
            rows[r].children[i].setAttribute("data-ou-ci", String(i));
          }
        }
      }
      return names;
    }

    function applyOrder(table, order) {
      var rows = table.querySelectorAll("tr");
      for (var r = 0; r < rows.length; r++) {
        var tr = rows[r];
        var cells = [];
        for (var c = 0; c < tr.children.length; c++) {
          if (tr.children[c].hasAttribute("data-ou-ci")) cells.push(tr.children[c]);
        }
        if (cells.length < order.length) continue;
        var byIdx = {};
        cells.forEach(function (cell) { byIdx[cell.getAttribute("data-ou-ci")] = cell; });
        order.forEach(function (idx) { if (byIdx[idx]) tr.appendChild(byIdx[idx]); });
      }
    }

    for (var t = 0; t < tables.length; t++) {
      (function (table, idx) {
        var key = baseKey + ".t" + idx;
        var names = tagCells(table);
        if (!names.length) return;
        var order = names.map(function (_, i) { return i; });
        var saved = read(key);
        if (saved && saved.order && saved.order.length === order.length) order = saved.order;
        applyOrder(table, order);

        var bar = document.createElement("div");
        bar.className = "ou-colbar";
        var btn = document.createElement("button");
        btn.className = "ou-colbtn";
        btn.type = "button";
        btn.textContent = "⚙ 字段排序 / 升降级";
        var tip = document.createElement("span");
        tip.className = "ou-noperm-tip";
        tip.textContent = "调整列顺序后自动保存";
        bar.appendChild(btn); bar.appendChild(tip);
        var panel = document.createElement("div");
        panel.className = "ou-colpanel";
        panel.style.display = "none";
        // 注意：bar 是新建节点，必须挂到 table 的父节点上
        table.parentNode.insertBefore(bar, table);
        table.parentNode.insertBefore(panel, table);

        function renderPanel() {
          var h = '<div class="ou-cp-h">字段顺序（↑ 上移 / ↓ 下移）</div>';
          order.forEach(function (orig, pos) {
            h += '<div class="ou-colrow"><span class="ou-cn">' + esc(names[orig]) + "</span>" +
              '<button type="button" data-mv="-1" data-pos="' + pos + '"' + (pos === 0 ? " disabled" : "") +
              ' title="上移">↑</button>' +
              '<button type="button" data-mv="1" data-pos="' + pos + '"' +
              (pos === order.length - 1 ? " disabled" : "") + ' title="下移">↓</button></div>';
          });
          h += '<div class="ou-cp-foot"><button class="ou-btn" type="button" data-reset="1">恢复默认</button>' +
            '<button class="ou-btn" type="button" data-close="1">完成</button></div>';
          panel.innerHTML = h;
        }
        btn.addEventListener("click", function () {
          var open = panel.style.display === "none";
          panel.style.display = open ? "block" : "none";
          if (open) renderPanel();
        });
        panel.addEventListener("click", function (e) {
          var b = e.target.closest("button");
          if (!b) return;
          if (b.hasAttribute("data-reset")) {
            order = names.map(function (_, i) { return i; });
            drop(key);
          } else if (b.hasAttribute("data-close")) {
            panel.style.display = "none"; return;
          } else if (b.hasAttribute("data-mv")) {
            var pos = parseInt(b.getAttribute("data-pos"), 10);
            var to = pos + parseInt(b.getAttribute("data-mv"), 10);
            if (to < 0 || to >= order.length) return;
            var tmp = order[pos]; order[pos] = order[to]; order[to] = tmp;
          } else return;
          applyOrder(table, order);
          write(key, { order: order });
          renderPanel();
        });
      })(tables[t], t);
    }
  }

  /* ---------------- 自由排版引擎（单个布局组） ---------------- */
  function createGroup(group, key, opts) {
    var saved = read(key);
    var rects = [];
    var mode = "auto";
    var minW = opts.minW || 160, minH = opts.minH || 120;

    function directItems() {
      var out = [];
      for (var i = 0; i < group.children.length; i++) {
        var el = group.children[i];
        if (el.classList.contains("ou-bar") || el.classList.contains("ou-colbar") ||
          el.classList.contains("ou-colpanel") || el.classList.contains("ou-grip") ||
          el.classList.contains("ou-rz")) continue;
        if (el.nodeType !== 1) continue;
        if (el.offsetParent === null && getComputedStyle(el).position !== "absolute") continue;
        out.push(el);
      }
      return out;
    }

    function measure() {
      var base = group.getBoundingClientRect();
      var items = directItems();
      rects = items.map(function (el, i) {
        if (!el.__ouOrigStyle) el.__ouOrigStyle = el.getAttribute("style") || "";
        var r = el.getBoundingClientRect();
        return {
          el: el, id: el.getAttribute("data-ou-id") || ("i" + i),
          x: Math.max(0, Math.round(r.left - base.left)),
          y: Math.max(0, Math.round(r.top - base.top)),
          w: Math.max(minW, Math.round(r.width || minW)),
          h: Math.max(minH, Math.round(r.height || minH))
        };
      });
      return rects;
    }

    function findRec(el) {
      for (var i = 0; i < rects.length; i++) if (rects[i].el === el) return rects[i];
      return null;
    }

    function apply(rec) {
      var s = rec.el.style;
      s.position = "absolute";
      s.left = rec.x + "px"; s.top = rec.y + "px";
      s.width = rec.w + "px"; s.height = rec.h + "px";
      s.margin = "0"; s.gridColumn = ""; s.gridRow = ""; s.flex = "none";
      rec.el.classList.add("ou-item", "ou-freez");
    }

    function fitHeight() {
      var max = 0;
      rects.forEach(function (r) { max = Math.max(max, r.y + r.h); });
      group.style.minHeight = (max + 12) + "px";
    }

    function persist() {
      write(key, {
        items: rects.map(function (r) {
          return { id: r.id, x: r.x, y: r.y, w: r.w, h: r.h };
        })
      });
    }

    function addHandles(rec) {
      if (rec.el.querySelector(":scope > .ou-grip")) return;
      var g = document.createElement("span");
      g.className = "ou-grip"; g.title = "按住拖动调整位置";
      g.textContent = "✥";
      var z = document.createElement("span");
      z.className = "ou-rz"; z.title = "拖动缩放大小";
      rec.el.appendChild(g); rec.el.appendChild(z);
    }

    function setMode(m) {
      m = m === "free" ? "free" : "auto";
      if (m === mode) return;
      if (m === "free") {
        measure();                       // 仍在自动布局中测量，保证切换后位置不跳变
        var byId = {};
        if (saved && saved.items) saved.items.forEach(function (x) { byId[x.id] = x; });
        group.classList.add("ou-group", "ou-free");
        rects.forEach(function (r) {
          var s = byId[r.id];
          if (s) { r.x = s.x; r.y = s.y; r.w = Math.max(minW, s.w); r.h = Math.max(minH, s.h); }
          addHandles(r);
          apply(r);
        });
        fitHeight();
      } else {
        rects.forEach(function (r) {
          var el = r.el;
          if (el.__ouOrigStyle != null) el.setAttribute("style", el.__ouOrigStyle);
          else el.removeAttribute("style");
          el.classList.remove("ou-item", "ou-freez", "ou-dragging");
          var g = el.querySelector(":scope > .ou-grip"), z = el.querySelector(":scope > .ou-rz");
          if (g) g.remove(); if (z) z.remove();
        });
        group.classList.remove("ou-free");
        group.style.minHeight = "";
        rects = [];
      }
      mode = m;
    }

    function reset() {
      drop(key); saved = null;
      if (mode === "free") {
        rects = [];
        group.classList.remove("ou-free");
        mode = "auto";
        setMode("free");
      }
    }

    /* 拖动与缩放：pointer 事件 + 指针捕获，兼容鼠标与触屏 */
    group.addEventListener("pointerdown", function (e) {
      if (mode !== "free") return;
      var item = e.target.closest(".ou-item");
      if (!item || !group.contains(item)) return;
      var isResize = !!e.target.closest(".ou-rz");
      if (!isResize && e.target.closest(
        "button,input,select,textarea,a,canvas,table,.ou-drill,[data-drill],[data-act],.ou-colbtn,.ou-colpanel")) return;
      var rec = findRec(item);
      if (!rec) return;
      e.preventDefault();
      item.classList.add("ou-dragging");
      try { item.setPointerCapture(e.pointerId); } catch (ex) { }
      var sx = e.clientX, sy = e.clientY;
      var ox = rec.x, oy = rec.y, ow = rec.w, oh = rec.h;

      function move(ev) {
        var dx = ev.clientX - sx, dy = ev.clientY - sy;
        if (isResize) {
          rec.w = Math.max(minW, Math.round(ow + dx));
          rec.h = Math.max(minH, Math.round(oh + dy));
        } else {
          rec.x = Math.max(0, Math.round(ox + dx));
          rec.y = Math.max(0, Math.round(oy + dy));
        }
        apply(rec); fitHeight();
      }
      function up() {
        item.classList.remove("ou-dragging");
        item.removeEventListener("pointermove", move);
        item.removeEventListener("pointerup", up);
        item.removeEventListener("pointercancel", up);
        persist();
        if (opts.onChange) opts.onChange(rects.map(function (r) {
          return { id: r.id, x: r.x, y: r.y, w: r.w, h: r.h };
        }));
      }
      item.addEventListener("pointermove", move);
      item.addEventListener("pointerup", up);
      item.addEventListener("pointercancel", up);
    });

    return {
      setMode: setMode, reset: reset,
      getMode: function () { return mode; },
      snapshot: function () {
        return rects.map(function (r) {
          return { id: r.id, x: r.x, y: r.y, w: r.w, h: r.h };
        });
      }
    };
  }

  /* ---------------- 页面级一键挂载 ---------------- */
  // 覆盖门户通用视图、健康度、分析、工作台、控制台与大屏驾驶舱的实际栅格容器
  var DEFAULT_GROUPS = ".cards,.charts,.hp-kpis,.hp-icons,.hp-row,.hp-cards," +
    ".cx-cards,.cx-ico-grid,.an-kpis,.an-charts,.an-insights,.an-sec," +
    ".wb-kpis,.wb-modules,.wb-row,.wb-todos,.kpi-grid,.cp-bigkpi,.cp-lights";

  function mount(container, opts) {
    opts = opts || {};
    if (!container) return null;
    var key = opts.key || (container.id || "page") + ":" + (opts.sub || location.hash || "");
    var sel = opts.groupSelector || DEFAULT_GROUPS;
    var candidates = Array.prototype.slice.call(container.querySelectorAll(sel));
    // 只保留顶层组：避免 .cards 与其内部 .card 重复挂载
    var groups = candidates.filter(function (g) {
      return !candidates.some(function (o) { return o !== g && o.contains(g); });
    });
    // 顶层独立的 panel / chart-box / hp-panel 作为单元素组补齐
    if (opts.includePanels !== false) {
      var extras = container.querySelectorAll(".panel,.chart-box,.hp-panel");
      for (var i = 0; i < extras.length; i++) {
        var p = extras[i];
        if (groups.some(function (g) { return g === p || g.contains(p); })) continue;
        if (p.children.length > 1 || p.querySelectorAll("table,canvas").length) groups.push(p);
      }
    }
    if (!groups.length) return null;

    var engines = groups.map(function (g, i) {
      return createGroup(g, key + ".g" + i, opts);
    });

    var bar = document.createElement("div");
    bar.className = "ou-bar";
    bar.innerHTML = '<span class="ou-title">页面排版</span>' +
      '<span class="ou-seg">' +
      '<button type="button" data-mode="auto">⊞ 自动排版</button>' +
      '<button type="button" data-mode="free">⬚ 自由排版</button></span>' +
      '<button type="button" class="ou-btn" data-reset="1" style="display:none">↺ 重置布局</button>' +
      '<span class="ou-hint">切换为自由排版后，可<b>拖动卡片调整位置</b>、拖右下角<b>缩放大小</b>，自动保存</span>';
    container.insertBefore(bar, container.firstChild);

    var modeKey = key + ".mode";
    var mode = read(modeKey) || "auto";
    if (typeof mode === "object" && mode.mode) mode = mode.mode;

    function setMode(m) {
      mode = m === "free" ? "free" : "auto";
      write(modeKey, { mode: mode });
      engines.forEach(function (e) { e.setMode(mode); });
      var bs = bar.querySelectorAll(".ou-seg button");
      for (var i = 0; i < bs.length; i++) bs[i].classList.toggle("on", bs[i].dataset.mode === mode);
      bar.querySelector("[data-reset]").style.display = mode === "free" ? "inline-block" : "none";
    }
    bar.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      if (b.hasAttribute("data-reset")) {
        engines.forEach(function (x) { x.reset(); });
        toast("已恢复默认布局");
      } else if (b.dataset.mode) {
        setMode(b.dataset.mode);
        toast(b.dataset.mode === "free" ? "自由排版已开启：拖动卡片定位，右下角缩放" : "已切换为自动排版");
      }
    });
    setMode(mode);
    markDrillable(container);
    return {
      setMode: setMode,
      getMode: function () { return mode; },
      reset: function () { engines.forEach(function (x) { x.reset(); }); },
      /** SPA 路由切换前调用：恢复原始样式并移除工具条，避免实例累积。 */
      destroy: function () {
        try { setMode("auto"); } catch (e) { }
        if (bar.parentNode) bar.parentNode.removeChild(bar);
      }
    };
  }

  /** 异步渲染页面（health / analysis / workbench）专用：等首个布局块出现后再挂载。 */
  function mountLater(container, opts) {
    opts = opts || {};
    var done = false, ctrl = null, timer = null;
    var sel = opts.groupSelector || DEFAULT_GROUPS;
    function tryMount() {
      if (done || !container || !container.isConnected) return;
      if (!container.querySelector(sel) && !container.querySelector(".panel,.chart-box,.hp-panel")) return;
      done = true;
      if (obs) obs.disconnect();
      clearTimeout(timer);
      ctrl = mount(container, opts);
      if (opts.columnOrder !== false) {
        columnOrder(container, { key: (opts.key || "later") + ".col" });
      }
      if (opts.applyPerm) applyPerm(container, opts.applyPerm);
      markDrillable(container);
      if (typeof opts.onMounted === "function") opts.onMounted(ctrl);
    }
    var obs = new MutationObserver(tryMount);
    obs.observe(container, { childList: true, subtree: true });
    tryMount();
    // 兜底：3 秒后即使没有监听到变化也尝试一次，之后停止观察避免常驻开销
    timer = setTimeout(tryMount, 3000);
    return {
      destroy: function () {
        obs.disconnect(); clearTimeout(timer);
        if (ctrl && ctrl.destroy) ctrl.destroy();
      }
    };
  }

  /* ---------------- 可搜索下拉框（combobox） ----------------
   * 原生 <select> 不能输入，这里保留原 select（值/事件/表单语义完全不变），
   * 在其外层包裹一个可输入文本框 + 过滤列表，实现中文/英文模糊匹配。
   * 全站自动增强：DOMContentLoaded 首扫 + MutationObserver 捕获动态表单。
   */
  function _comboMark(text, kw) {
    var t = esc(text);
    if (!kw) return t;
    var i = String(text).toLowerCase().indexOf(kw);
    if (i < 0) return t;
    return esc(String(text).slice(0, i)) + "<b>" +
      esc(String(text).slice(i, i + kw.length)) + "</b>" +
      esc(String(text).slice(i + kw.length));
  }

  function enhanceSelect(sel) {
    if (!sel || sel.dataset.ouCombo || sel.multiple || sel.tagName !== "SELECT") return;
    var opts = Array.prototype.slice.call(sel.options || []).map(function (o) {
      return { value: o.value, text: o.text, disabled: !!o.disabled };
    });
    if (!opts.length) return;
    sel.dataset.ouCombo = "1";
    var parent = sel.parentNode;
    if (!parent) return;
    var wrap = document.createElement("div");
    wrap.className = "ou-combo";
    /* 继承原 select 的显式宽度：原生下拉被包装后不能撑满整行，
       否则 PC 宽屏下会出现「一个下拉独占一行」的失衡布局。 */
    var iw = String((sel.style && sel.style.width) || "").trim();
    var imin = String((sel.style && sel.style.minWidth) || "").trim();
    if (/^\d+(\.\d+)?(px|em|rem|%)$/.test(iw)) {
      wrap.style.width = iw;
      wrap.style.flex = "0 0 auto";
      wrap.style.maxWidth = "100%";
    } else if (/^\d+(\.\d+)?(px|em|rem)$/.test(imin)) {
      wrap.style.minWidth = imin;
    }
    var input = document.createElement("input");
    input.type = "text";
    input.className = "ou-combo-input";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = sel.getAttribute("data-placeholder") || "选择或输入关键字…";
    input.setAttribute("aria-label", input.placeholder);
    var arrow = document.createElement("span");
    arrow.className = "ou-combo-arrow";
    arrow.textContent = "▾";
    var list = document.createElement("div");
    list.className = "ou-combo-list";
    wrap.appendChild(input); wrap.appendChild(arrow); wrap.appendChild(list);
    parent.insertBefore(wrap, sel);
    wrap.appendChild(sel);
    sel.style.display = "none";

    function current() {
      var o = sel.options[sel.selectedIndex];
      return o ? o.text : (sel.value || "");
    }
    function sync() { input.value = current(); }
    var shown = [], idx = -1;
    function paint(kw) {
      kw = String(kw || "").trim().toLowerCase();
      shown = opts.filter(function (o) {
        return !kw || o.text.toLowerCase().indexOf(kw) >= 0 ||
          String(o.value).toLowerCase().indexOf(kw) >= 0;
      });
      idx = -1;
      list.innerHTML = shown.length ? shown.map(function (o) {
        return '<div class="ou-combo-opt' + (o.value === sel.value ? " on" : "") +
          (o.disabled ? " dis" : "") + '" data-v="' + esc(o.value) + '">' +
          _comboMark(o.text, kw) + "</div>";
      }).join("") : '<div class="ou-combo-none">无匹配选项</div>';
    }
    function open() { paint(""); list.classList.add("show"); arrow.classList.add("up"); }
    function close() {
      list.classList.remove("show"); arrow.classList.remove("up");
      sync();
    }
    function choose(o) {
      if (!o || o.disabled) return;
      sel.value = o.value;
      try {
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      } catch (e) {
        var ev = document.createEvent("HTMLEvents");
        ev.initEvent("change", true, true); sel.dispatchEvent(ev);
      }
      input.value = o.text;
      list.classList.remove("show"); arrow.classList.remove("up");
    }
    input.addEventListener("focus", open);
    input.addEventListener("input", function () {
      paint(input.value); list.classList.add("show"); arrow.classList.add("up");
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        list.classList.add("show");
        if (!shown.length) return;
        idx = e.key === "ArrowDown" ? Math.min(shown.length - 1, idx + 1)
          : Math.max(0, idx - 1);
        Array.prototype.forEach.call(list.children, function (c, i) {
          c.classList.toggle("cur", i === idx);
        });
        if (list.children[idx] && list.children[idx].scrollIntoView) {
          list.children[idx].scrollIntoView({ block: "nearest" });
        }
      } else if (e.key === "Enter") {
        e.preventDefault();
        choose(shown[idx >= 0 ? idx : 0]);
      } else if (e.key === "Escape") {
        close(); input.blur();
      }
    });
    list.addEventListener("mousedown", function (e) {
      var it = e.target.closest(".ou-combo-opt");
      if (!it) return;
      e.preventDefault();
      choose(shown[Array.prototype.indexOf.call(list.children, it)]);
    });
    arrow.addEventListener("mousedown", function (e) {
      e.preventDefault();
      if (list.classList.contains("show")) close(); else { input.focus(); open(); }
    });
    document.addEventListener("click", function (e) {
      if (!wrap.contains(e.target)) close();
    });
    sel.addEventListener("change", sync);
    sync();
  }

  function enhanceSelects(root) {
    var scope = root || document;
    if (!scope.querySelectorAll) return 0;
    var sels = scope.querySelectorAll("select:not([data-ou-combo])");
    Array.prototype.forEach.call(sels, enhanceSelect);
    return sels.length;
  }

  function syncCombos(root) {
    var scope = root || document;
    Array.prototype.forEach.call(
      scope.querySelectorAll(".ou-combo select[data-ou-combo]"), function (s) {
        var i = s.parentNode.querySelector(".ou-combo-input");
        if (i) i.value = (s.options[s.selectedIndex] || {}).text || s.value || "";
      });
  }

  global.OpsUI = {
    version: "1.1.0",
    esc: esc, toast: toast, read: read, write: write, drop: drop,
    can: can, capsOf: capsOf, capOfAction: capOfAction, applyPerm: applyPerm,
    back: back, mountBack: mountBack,
    drillify: drillify, markDrillable: markDrillable, columnOrder: columnOrder,
    createGroup: createGroup, mount: mount, mountLater: mountLater,
    enhanceSelects: enhanceSelects, syncCombos: syncCombos
  };

  /* 全站自动增强：首屏 + 动态插入的表单/弹窗 */
  function _autoCombo() {
    enhanceSelects(document);
    if (typeof MutationObserver === "undefined") return;
    var pending = false;
    var mo = new MutationObserver(function () {
      if (pending) return;
      pending = true;
      (global.requestAnimationFrame || setTimeout)(function () {
        pending = false;
        enhanceSelects(document);
      });
    });
    mo.observe(document.documentElement || document.body,
      { childList: true, subtree: true });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", _autoCombo);
  } else {
    _autoCombo();
  }
})(window);
