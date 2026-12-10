/* 运维能力控制台：告警智能 / 日志中心 / 指标体系 / 拓扑影响面 / 系统管理
   全部数据经 /api/ext/* 与 /api/cmdb/* 真实接口，不使用示意数据。 */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  var fmtTime = function (t) {
    if (!t) return "-";
    var d = new Date(Number(t) * 1000);
    return isNaN(d.getTime()) ? String(t) : d.toLocaleString("zh-CN", { hour12: false });
  };
  var short = function (s, n) {
    s = String(s == null ? "" : s);
    return s.length > (n || 40) ? s.slice(0, n) + "…" : s;
  };
  var toastTimer = null;
  function toast(msg, err) {
    var t = $("toast");
    t.textContent = String(msg);
    t.className = err ? "err" : "";
    t.style.display = "block";
    clearTimeout(toastTimer);
    /* P1 交互件收敛：Toast 时长统一 2600ms（与 OpsUI.toast 一致） */
    toastTimer = setTimeout(function () { t.style.display = "none"; }, 2600);
  }
  /* P3 暗色闭环 + T1 品牌色：统一走 DS.bindThemeBridge 接收门户 ops:theme 广播
   * （payload 含 theme + brand），自动切换 data-theme 并注入品牌色令牌 */
  if (window.DS && DS.bindThemeBridge) DS.bindThemeBridge();
  else window.addEventListener("message", function (e) {
    var d = e.data || {};
    if (d.type === "ops:theme") {
      document.documentElement.setAttribute("data-theme", d.theme === "dark" ? "dark" : "light");
      if (window.DS && DS.emit) { try { DS.emit(); } catch (err) { /* 通知失败不阻断 */ } }
    }
  });
  // 算法小问号：光标悬停弹出逻辑解释框
  // P6 a11y 纵深：qm 同时支持键盘聚焦（tabindex + focusin），提示内容挂 aria-label
  function qm(text) {
    return '<span class="qm" tabindex="0" role="note" aria-label="解释：' + esc(text) + '" data-tip="' + esc(text) + '">?</span>';
  }
  function showQmTip(q) {
    var tip = $("glosstip");
    tip.textContent = q.getAttribute("data-tip");
    tip.style.display = "block";
    // 提示框为 position:fixed，坐标须用视口坐标（getBoundingClientRect），
    // 不可叠加 scrollX/scrollY，否则页面滚动后弹框会偏移。
    var r = q.getBoundingClientRect();
    var x = r.left, y = r.bottom + 6;
    var vw = document.documentElement.clientWidth;
    if (x + 360 > vw) x = Math.max(8, vw - 372);
    // 底部空间不足时上翻到图标上方（此时已 display:block，可读取实际高度）
    var th = tip.offsetHeight || 120;
    if (y + th > window.innerHeight - 8) y = Math.max(8, r.top - th - 6);
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }
  document.addEventListener("mouseover", function (e) {
    var q = e.target.closest ? e.target.closest(".qm") : null;
    if (q && q.dataset.tip !== undefined) {
      showQmTip(q);
    }
  });
  document.addEventListener("focusin", function (e) {
    var q = e.target.closest ? e.target.closest(".qm") : null;
    if (q && q.dataset.tip !== undefined) {
      showQmTip(q);
    }
  });
  document.addEventListener("mouseout", function (e) {
    var q = e.target.closest ? e.target.closest(".qm") : null;
    if (q) $("glosstip").style.display = "none";
  });
  var shareCode = new URLSearchParams(location.search).get("sharecode");
  async function api(path, opts) {
    opts = opts || {};
    var init = { credentials: "same-origin", headers: {} };
    if (opts.body !== undefined) {
      init.method = "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    var url = new URL(path, location.origin);
    if (shareCode && url.origin === location.origin) url.searchParams.set("sharecode", shareCode);
    var r = await fetch(url, init);
    var j = await r.json().catch(function () { return {}; });
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j;
  }
  /* R3.2：概览卡 emoji → icons.js SVG 图标名（渲染走 dsIco，保留 emoji 回退） */
  var CARD_ICONS = [
    [/告警|事件|异常|故障/, "bell"], [/日志|检索|采集|接入/, "scroll"],
    [/指标|采样|时序|监控点/, "trending-up"], [/系统|业务|台账|配置项|CI/, "monitor"],
    [/健康|可用|达标|评分/, "heart"], [/部门|机构|组织/, "building"],
    [/用户|账号|人员|值班/, "user"], [/角色|权限|策略/, "key"],
    [/工单|处置|闭环|恢复/, "ticket"], [/任务|作业|调度|运行/, "clock"],
    [/报表|报告|统计|分析/, "chart"], [/归档|存储|容量|数据湖/, "archive"],
    [/渠道|通知|订阅|消息/, "mail"], [/规则|配置|参数/, "settings"],
    [/组件|服务|实例|节点/, "puzzle"], [/变更|发布|部署/, "rocket"]
  ];
  var CARD_FALLBACK = { bell: "🔔", scroll: "📜", "trending-up": "📈", monitor: "🖥️",
    heart: "💚", building: "🏢", user: "👤", key: "🔐", ticket: "🎫", clock: "⏱️",
    chart: "📊", archive: "🗄️", mail: "✉️", settings: "⚙️", puzzle: "🧩", rocket: "🚀" };
  function cardIcon(label) {
    for (var i = 0; i < CARD_ICONS.length; i++) {
      if (CARD_ICONS[i][0].test(String(label))) return CARD_ICONS[i][1];
    }
    return "";
  }
  function dsIco(name, size) {
    if (window.DS && DS.icon && name) return DS.icon(name, size || 16);
    return CARD_FALLBACK[name] || "▦";
  }
  function cards(items) {
    return '<div class="cards cx-cards">' + (items || []).map(function (c) {
      return '<div class="card"><div class="ci">' + dsIco(cardIcon(c[0]), 16) +
        '</div><div class="cb"><div class="l">' + esc(c[0]) + '</div><div class="v">' +
        esc(c[1] == null ? "-" : c[1]) + '</div><div class="s">' + esc(c[2] || "") +
        "</div></div></div>";
    }).join("") + "</div>";
  }
  function panel(title, hint, body) {
    return '<div class="panel"><h2>' + esc(title) + '</h2>' +
      (hint ? '<p class="hint">' + hint + "</p>" : "") + (body || "") + "</div>";
  }
  function table(cols, rows, opts) {
    opts = opts || {};
    if (!rows || !rows.length) return '<div class="empty">暂无数据</div>';
    var h = '<div class="scroll"><table><thead><tr>' + cols.map(function (c) {
      return '<th scope="col">' + esc(c[1]) + "</th>";
    }).join("") + (opts.actions ? '<th scope="col">操作</th>' : "") + "</tr></thead><tbody>";
    rows.forEach(function (r, i) {
      h += "<tr>" + cols.map(function (c) {
        var v = typeof c[2] === "function" ? c[2](r, i) : r[c[0]];
        return "<td>" + (v == null ? "" : v) + "</td>";
      }).join("");
      if (opts.actions) {
        h += '<td style="white-space:nowrap">' + opts.actions.map(function (a, j) {
          return '<button class="mini' + (a.red ? " red" : "") + '" data-act="' +
            esc(a.act) + '" data-i="' + i + '" data-a="' + j + '">' + esc(a.label) + "</button>";
        }).join("") + "</td>";
      }
      h += "</tr>";
    });
    return h + "</tbody></table></div>";
  }
  function badge(v) {
    var cls = /紧急|ERROR|FATAL|高风险|告警|失败|停用/.test(String(v)) ? "red" :
      /严重|WARN|中风险|预警|关注/.test(String(v)) ? "amber" :
        /正常|启用|成功|健康|待处理|提示/.test(String(v)) ? "" : "gray";
    return '<span class="badge ' + cls + '">' + esc(v == null || v === "" ? "-" : v) + "</span>";
  }
  function bindActs(el, hs) {
    el.addEventListener("click", async function (e) {
      var b = e.target.closest("[data-act]");
      if (!b || !el.contains(b)) return;
      var fn = hs[b.dataset.act];
      if (!fn) return;
      b.disabled = true;
      try { await fn(b.dataset, b, e); }
      catch (ex) { toast(ex.message || String(ex), true); }
      finally { b.disabled = false; }
    });
  }
  function loading(el) { el.innerHTML = '<div class="loading">加载中…</div>'; }
  function fail(el, ex) {
    el.innerHTML = '<div class="errbox">⚠ ' + esc(ex.message || ex) + "</div>";
  }

  /* ---------------- 通用表单弹窗 ---------------- */
  /* T3.2：FormEngine 统一渲染（fe-* 两列栅格 + 校验 + when 联动）；
     引擎缺失时退回旧单列渲染（l-f 全行 / l 半行）。 */
  var MODAL = { submit: null, fields: [], ctrl: null };
  function openForm(title, fields, values, submit) {
    values = values || {};
    MODAL.fields = fields; MODAL.submit = submit;
    $("mTitle").textContent = title;
    if (window.FormEngine) {
      // mBody 是两列 grid（.mbox .body），host 加 full 占满整行，
      // 两列布局由 fe-grid 自己控制
      var host = document.createElement("div");
      host.className = "full";
      $("mBody").appendChild(host);
      MODAL.ctrl = FormEngine.render(host, fields, { values: values });
    } else {
      MODAL.ctrl = null;
      $("mBody").innerHTML = fields.map(function (f) {
        var v = values[f.k] != null ? values[f.k] : (f.def != null ? f.def : "");
        var cls = f.full ? " full" : "";
        var out = '<label class="f' + cls + '">' + esc(f.title) +
          (f.help ? '<span style="font-weight:400">(' + esc(f.help) + ")</span>" : "");
        if (f.type === "select") {
          out += '<select id="f_' + f.k + '">' + (f.options || []).map(function (o) {
            var val = typeof o === "object" ? o[0] : o, lab = typeof o === "object" ? o[1] : o;
            return '<option value="' + esc(val) + '"' + (String(val) === String(v) ? " selected" : "") +
              ">" + esc(lab) + "</option>";
          }).join("") + "</select>";
        } else if (f.type === "checkbox") {
          out += '<select id="f_' + f.k + '"><option value="1"' + (v ? " selected" : "") +
            '>启用</option><option value="0"' + (!v ? " selected" : "") + ">停用</option></select>";
        } else if (f.type === "textarea") {
          out += '<textarea id="f_' + f.k + '">' + esc(v) + "</textarea>";
        } else {
          out += '<input type="text" id="f_' + f.k + '" value="' + esc(v) + '"' +
            (f.readonly ? " readonly" : "") + ">";
        }
        return out + "</label>";
      }).join("");
    }
    $("modal").classList.add("on");
  }
  function closeModal() { $("modal").classList.remove("on"); MODAL.submit = null; MODAL.ctrl = null; }
  /* T3.3：信息类弹窗（版本历史 / 模板管理），复用同一 modal 外壳 */
  function openInfo(title, html) {
    $("mTitle").textContent = title;
    $("mBody").innerHTML = html;
    $("modal").classList.add("on");
    MODAL.submit = null; MODAL.ctrl = null;
  }
  /* 弹窗内按钮委托：mBody 是常驻元素，先克隆替换以清空旧 listener，避免重复绑定 */
  function bindModalActs(hs) {
    var old = $("mBody");
    var fresh = old.cloneNode(false);
    old.replaceWith(fresh);
    bindActs(fresh, hs || {});
  }
  /* P0-1（审计交互维度）：保存按钮防重——提交期间 disabled + 「保存中…」，失败恢复可重试 */
  async function submitModal() {
    if (!MODAL.submit) return;
    var mOk = $("mOk");
    var v;
    if (MODAL.ctrl) {
      if (!MODAL.ctrl.validate()) return;
      v = MODAL.ctrl.getValues();
    } else {
      v = {};
      MODAL.fields.forEach(function (f) {
        var el = $("f_" + f.k);
        if (!el) return;
        var x = el.value;
        if (f.type === "checkbox" || f.type === "number") x = Number(x);
        v[f.k] = x;
      });
    }
    if (mOk) { mOk.disabled = true; mOk.textContent = "保存中…"; }
    try { await MODAL.submit(v); closeModal(); }
    catch (ex) { toast(ex.message || String(ex), true); }
    finally { if (mOk) { mOk.disabled = false; mOk.textContent = "保存"; } }
  }

  /* 应用内确认弹窗（替代原生 confirm：原生对话框会把整页压暗成黑底，关闭即“闪一下”）。
     P1（审计可访问性 + 安全项）：优先委托 confirm-modal.js 全局单源实现
     （有 focus trap / aria-modal / message 转义），本页已引入该脚本；
     本地实现仅作脚本缺失时的兜底，message 统一 esc 转义，
     danger 场景支持第四参 okLabel（回滚/归档/踢出不再误显「确认删除」）。 */
  function confirmModal(title, message, danger, okLabel) {
    if (window.confirmModal) return window.confirmModal(title, message, danger, okLabel);
    return new Promise(function (resolve) {
      var ov = document.createElement("div");
      ov.className = "modal";
      ov.setAttribute("role", "dialog");
      ov.innerHTML =
        '<div class="mbox" style="width:min(440px,94vw)">' +
          '<header>' + esc(title || "确认操作") + '</header>' +
          '<div class="body" style="grid-template-columns:1fr">' +
            '<div style="color:#17211c;font-size:13px;line-height:1.75;white-space:pre-wrap">' + esc(message || "") + '</div>' +
          '</div>' +
          '<footer>' +
            '<button class="btn gray" data-r="0">取消</button>' +
            '<button class="btn" data-r="1"' + (danger ? ' style="background:#d94b3d;border-color:#d94b3d"' : '') + '>' +
              (danger ? esc(okLabel || "确认删除") : '确认') + '</button>' +
          '</footer>' +
        '</div>';
      document.body.appendChild(ov);
      ov.classList.add("on");
      function done(r) {
        ov.classList.remove("on");
        setTimeout(function () { if (ov.parentNode) ov.parentNode.removeChild(ov); }, 60);
        resolve(!!r);
      }
      ov.addEventListener("click", function (e) {
        if (e.target === ov) return done(false);            // 点击遮罩外区域 = 取消
        var b = e.target.closest("[data-r]");
        if (b) done(b.getAttribute("data-r") === "1");
      });
      ov.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { e.preventDefault(); done(false); }
        else if (e.key === "Enter") { e.preventDefault(); done(true); }
      });
      var mbox = ov.querySelector(".mbox"); if (mbox) { mbox.tabIndex = -1; mbox.focus(); }
    });
  }

  /* ---------------- 通用 CRUD 页面 ---------------- */
  function crudCfg(k) { return CRUD[k]; }
  async function renderCrud(k, el) {
    var c = CRUD[k];
    var d = await api(c.api);
    var rows = d[c.key] || [];
    STATE.rows = rows;
    var html = (c.stats ? cards(c.stats(d, rows)) : "") +
      '<div class="panel"><h2>' + esc(c.title) + "</h2><p class=\"hint\">" + c.hint + "</p>" +
      '<div class="row">' + (c.toolbar ? c.toolbar(d) : "") +
      '<span class="spacer"></span><button class="btn" data-act="create">＋ 新建</button>' +
      '<button class="btn ghost" data-act="reload">刷新</button></div>' +
      table(c.columns, rows, { actions: c.actions.concat([{ label: "编辑", act: "edit" },
        { label: "删除", act: "del", red: true }]) }) + "</div>" +
      (c.extra ? c.extra(d, rows) : "");
    el.innerHTML = html;
    var hs = {
      create: function () { openForm("新建 · " + c.title, c.form, {}, function (v) {
        return saveEntity(k, v, null); }); },
      edit: function (ds) { openForm("编辑 · " + c.title, c.form, rows[Number(ds.i)], function (v) {
        return saveEntity(k, v, rows[Number(ds.i)].id); }); },
      del: async function (ds) {
        var r = rows[Number(ds.i)];
        if (!(await confirmModal("删除", "确认删除「" + (r.name || r.id) + "」？", true))) return;
        await api(c.deleteApi || "/api/ext/entity/delete", {
          body: c.deleteBody ? c.deleteBody(r) : { kind: c.kind || k, id: r.id } });
        toast("已删除"); render();
      },
      reload: function () { render(); }
    };
    Object.keys(c.handlers || {}).forEach(function (key) { hs[key] = c.handlers[key](rows, d); });
    bindActs(el, hs);
    if (c.after) c.after(el, d, rows);
  }
  async function saveEntity(k, v, id) {
    var c = CRUD[k];
    v.kind = c.kind || k;
    if (id) v.id = id;
    if (c.saveApi) {
      await api(c.saveApi, { body: c.saveBody ? c.saveBody(v, id) : v });
    } else {
      await api("/api/ext/entity", { body: v });
    }
    toast("保存成功"); render();
  }

  /* ---------------- Tab 定义 ---------------- */
  var TABS = [
    { k: "workbench", m: "总览", t: "统一运维工作台" },
    { k: "alert-sources", m: "告警", t: "告警接入" },
    { k: "alert-compress", m: "告警", t: "告警压缩" },
    { k: "alert-smart", m: "告警", t: "智能升降级/聚类" },
    { k: "alert-rca", m: "告警", t: "根因与传播链路" },
    { k: "log-query", m: "日志", t: "结构化检索" },
    { k: "log-sources", m: "日志", t: "接入与增量" },
    { k: "log-rules", m: "日志", t: "日志告警规则" },
    { k: "metric-catalog", m: "指标", t: "指标体系" },
    { k: "metric-query", m: "指标", t: "指标查询" },
    { k: "metric-analysis", m: "指标", t: "指标分析" },
    { k: "cmdb-impact", m: "拓扑", t: "变更影响面" },
    { k: "sys-console", m: "系统", t: "系统总览" },
    { k: "sys-users", m: "系统", t: "用户管理" },
    { k: "sys-roles", m: "系统", t: "角色管理" },
    { k: "sys-funcperm", m: "系统", t: "功能权限" },
    { k: "sys-dataperm", m: "系统", t: "数据权限" },
    { k: "sys-orgs", m: "系统", t: "机构管理" },
    { k: "sys-tenants", m: "系统", t: "租户管理" },
    { k: "sys-settings", m: "系统", t: "系统参数" },
    { k: "sys-audit", m: "系统", t: "操作审计" },
    { k: "sys-sessions", m: "系统", t: "在线会话" },
    { k: "ai-config", m: "系统", t: "大模型配置" },
    { k: "notify-channels", m: "通知工单", t: "通知渠道" },
    { k: "notify-subs", m: "通知工单", t: "通知订阅与路由" },
    { k: "notify-records", m: "通知工单", t: "通知记录" },
    { k: "ticket-list", m: "通知工单", t: "处置工单" },
    { k: "sre-slo", m: "SRE", t: "SLO / 错误预算" },
    { k: "sre-reliability", m: "SRE", t: "可靠性指标" },
    { k: "sre-dora", m: "SRE", t: "DORA 交付效能" },
    { k: "sre-incidents", m: "SRE", t: "事故管理" },
    { k: "auto-playbooks", m: "SRE", t: "自动化剧本" },
    { k: "auto-records", m: "SRE", t: "执行记录" },
    { k: "sre-policies", m: "SRE", t: "燃尽告警策略" },
    { k: "sre-oncall", m: "SRE", t: "值班排班" },
    { k: "sre-postmortems", m: "SRE", t: "事故复盘" },
    { k: "sre-deployments", m: "SRE", t: "部署与变更" },
    { k: "sre-config", m: "SRE", t: "SRE 算法参数" },
    { k: "sre-glossary", m: "平台字典", t: "平台术语字典" },
    { k: "config-center", m: "配置中心", t: "配置对象管理" }
  ].concat((window.CX && window.CX.tabs) || []);
  var STATE = { tab: "", main: "", rows: [], cache: {}, ctx: {} };
  // 扩展页面（任务中心 / 报表中心 / 日志接入 / 归档）由 console-ext.js 注入
  var CX_PAGES = (window.CX && window.CX.install) ? window.CX.install({
    api: api, cards: cards, panel: panel, table: table, badge: badge,
    bindActs: bindActs, toast: toast, openForm: openForm, qm: qm,
    confirmModal: confirmModal,
    esc: esc, fmtTime: fmtTime, short: short, STATE: STATE, P: "/api/ext/",
    getRender: function () { return render; }
  }) : {};

  var P = "/api/ext/";
  var CRUD = {
    "alert-sources": {
      k: "alert_source", api: P + "alert/sources", key: "sources",
      title: "告警接入配置", hint: "支持 8 种接入方式；外部系统通过 <code>/api/ext/alert/push</code> 携带 token 推送，无需平台会话。",
      columns: [["name", "接入源"], ["code", "方式", function (r) { return '<span class="tag">' + esc(r.code || r.kind) + "</span>"; }],
        ["status", "状态", function (r) { return badge(r.status); }],
        ["enabled", "启用", function (r) { return badge(r.enabled ? "启用" : "停用"); }],
        ["total", "累计接入"], ["last_ingest", "最近接入", function (r) { return fmtTime(r.last_ingest); }],
        ["desc", "说明", function (r) { return '<span class="muted">' + esc(short(r.desc, 34)) + "</span>"; }]],
      form: [{ k: "name", title: "名称", full: true },
        { k: "code", title: "接入方式", type: "select", options: ["webhook", "prometheus", "zabbix", "email", "kafka", "snmp", "cloud", "api"] },
        { k: "token", title: "接入令牌" }, { k: "endpoint", title: "接收端点", def: "/api/ext/alert/push" },
        { k: "enabled", title: "状态", type: "checkbox", def: 1 },
        { k: "desc", title: "说明", full: true }],
      actions: [{ label: "连通测试", act: "test" }],
      handlers: {
        test: function (rows) { return async function (ds) {
          var r = await api(P + "alert/source/test", { body: { id: rows[Number(ds.i)].id } });
          toast(r.message + "｜" + r.checks.map(function (x) { return x.name + (x.ok ? "✓" : "✗"); }).join(" "));
        }; }
      },
      stats: function (d) { return [["接入方式", d.kinds.length, "种协议"], ["已配置", d.sources.length, "个接入源"],
        ["启用中", d.sources.filter(function (x) { return x.enabled; }).length, "个"]]; },
      extra: function (d) {
        return panel("接入方式目录", "按来源协议选择接入方式，新建后即可获得推送地址与令牌。",
          '<div class="tree">' + d.kinds.map(function (k) {
            return '<div class="tbox"><b>' + esc(k.icon) + " " + esc(k.name) + "</b><div class=\"muted\">" +
              esc(k.desc) + "</div></div>";
          }).join("") + "</div>") +
          panel("推送示例", "以下命令可直接用于集成联调（需替换 token）。",
            "<pre>curl -X POST http://localhost:8080/api/ext/alert/push \\\n" +
            "  -H 'Content-Type: application/json' \\\n" +
            "  -d '{\"source\":\"webhook\",\"token\":\"ops-webhook-hq\",\"events\":[{\"system\":\"渠道服务系统\",\"level\":\"严重\",\"title\":\"接口响应超时\",\"message\":\"P95>1500ms\"}]}'</pre>");
      }
    },
    "alert-compress": {
      k: "compress_policy", api: P + "alert/policies", key: "policies",
      title: "告警压缩策略", hint: "4 种智能算法：指纹去重 / 时间窗口聚合 / 语义相似（Jaccard）/ 拓扑根因收敛（沿 CMDB 依赖）。",
      columns: [["name", "策略"], ["algorithm", "算法", function (r) { return '<span class="tag">' + esc(r.algorithm) + "</span>"; }],
        ["window", "窗口(s)"], ["similarity", "相似度"], ["max_cluster", "簇上限"],
        ["last_ratio", "上次压缩率", function (r) { return (r.last_ratio || 0) + "%"; }],
        ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }],
        ["desc", "说明", function (r) { return '<span class="muted">' + esc(short(r.desc, 30)) + "</span>"; }]],
      form: [{ k: "name", title: "策略名称", full: true },
        { k: "algorithm", title: "算法", type: "select", options: ["dedup", "time_window", "similarity", "topology"] },
        { k: "window", title: "时间窗口(秒)", type: "number", def: 300 },
        { k: "similarity", title: "相似度阈值", def: 0.72 },
        { k: "max_cluster", title: "簇上限", type: "number", def: 200 },
        { k: "enabled", title: "状态", type: "checkbox", def: 1 },
        { k: "desc", title: "说明", full: true }],
      actions: [{ label: "执行压缩", act: "run" }],
      handlers: {
        run: function (rows) { return async function (ds) {
          var r = await api(P + "alert/compress", { body: { policy_id: rows[Number(ds.i)].id } });
          STATE.ctx.compress = r;
          toast(r.message); render();
        }; }
      },
      stats: function (d) { return [["内置策略", d.policies.length, "套"], ["算法", d.algorithms.length, "种"],
        ["上次压缩率", (STATE.ctx.compress ? STATE.ctx.compress.ratio : 0) + "%", "实时"]]; },
      toolbar: function (d) {
        return '<button class="btn ghost" data-act="runall">▶ 用默认策略执行压缩</button>';
      },
      extra: function (d) {
        var r = STATE.ctx.compress;
        var body = r ? cards([["原始告警", r.before, "条"], ["压缩后", r.after, "个事件簇"],
          ["压缩率", r.ratio + "%", r.policy], ["减少", r.reduced, "条"]]) +
          table([["title", "代表告警"], ["level", "级别"], ["count", "合并条数"],
            ["system", "系统"], ["suggestion", "处置建议"]], r.clusters.slice(0, 20)) :
          '<div class="empty">点击「执行压缩」查看本次压缩结果</div>';
        return panel("压缩结果", "压缩后的事件簇会回写每条原始告警的 cluster_id，可用于后续降级与派单。", body) +
          panel("算法说明", "", '<div class="tree">' + d.algorithms.map(function (a) {
            return '<div class="tbox"><b>' + esc(a.name) + "</b><div class=\"muted\">" + esc(a.desc) + "</div></div>";
          }).join("") + "</div>");
      },
      after: function (el, d, rows) {
        var b = el.querySelector('[data-act="runall"]');
        if (b) b.addEventListener("click", async function () {
          b.disabled = true;
          try {
            var r = await api(P + "alert/compress", { body: {} });
            STATE.ctx.compress = r; toast(r.message); render();
          } catch (ex) { toast(ex.message, true); }
          finally { b.disabled = false; }
        });
      }
    },
    "log-sources": {
      k: "log_source", api: P + "log/sources", key: "sources",
      title: "日志接入与增量", hint: "7 种接入方式；基于游标（cursor/checkpoint）增量拉取，每次只写入新增数据并生成批次记录。",
      columns: [["name", "接入源"], ["code", "方式"], ["status", "状态", function (r) { return badge(r.status); }],
        ["enabled", "启用", function (r) { return badge(r.enabled ? "启用" : "停用"); }],
        ["total", "累计"], ["checkpoint", "位点"],
        ["cursor", "当前游标", function (r) { return '<span class="mono">' + fmtTime(r.cursor) + "</span>"; }],
        ["last_run", "最近拉取", function (r) { return fmtTime(r.last_run); }]],
      form: [{ k: "name", title: "名称", full: true },
        { k: "code", title: "接入方式", type: "select", options: ["filebeat", "syslog", "kafka", "http", "sdk", "otel", "database"] },
        { k: "format", title: "格式", type: "select", options: ["json", "regex", "grok", "plain"] },
        { k: "enabled", title: "状态", type: "checkbox", def: 1 },
        { k: "desc", title: "说明", full: true }],
      actions: [{ label: "增量拉取", act: "ingest" }],
      handlers: {
        ingest: function (rows) { return async function (ds) {
          var r = await api(P + "log/ingest", { body: { source_id: rows[Number(ds.i)].id, count: 20 } });
          STATE.ctx.ingest = r; toast(r.message); render();
        }; }
      },
      stats: function (d) { return [["接入方式", d.kinds.length, "种"], ["已配置", d.sources.length, "个"],
        ["启用中", d.sources.filter(function (x) { return x.enabled; }).length, "个"],
        ["累计位点", d.sources.reduce(function (a, b) { return a + (b.checkpoint || 0); }, 0), "条"]]; },
      extra: function (d) {
        var r = STATE.ctx.ingest;
        return panel("增量批次", "每次拉取产生一条批次记录，记录游标区间与条数；重复拉取不会写入重复日志。",
          (r ? '<div class="chain"><span class="n">' + fmtTime(r.from_cursor) + '</span><span class="a">→</span>' +
            '<span class="n">' + fmtTime(r.cursor) + '</span><span class="muted">新增 ' + r.count + " 条</span></div>" : "") +
          '<div id="batchBox" class="empty">加载批次中…</div>') +
          panel("接入方式目录", "", '<div class="tree">' + d.kinds.map(function (k) {
            return '<div class="tbox"><b>' + esc(k.icon) + " " + esc(k.name) + "</b><div class=\"muted\">" +
              esc(k.desc) + "</div><div class=\"mono\">" + (k.fields || []).map(function (f) {
                return esc(f.key) + "=" + esc(f.default);
              }).join(" · ") + "</div></div>";
          }).join("") + "</div>");
      },
      after: function (el) {
        api(P + "log/batches?limit=12").then(function (d) {
          var box = el.querySelector("#batchBox");
          if (box) box.innerHTML = table([["name", "批次"], ["source_name", "接入源"], ["count", "条数"],
            ["from_cursor", "起始", function (r) { return fmtTime(r.from_cursor); }],
            ["to_cursor", "结束", function (r) { return fmtTime(r.to_cursor); }],
            ["status", "状态", function (r) { return badge(r.status); }]], d.batches);
        }).catch(function () {});
      }
    },
    "log-rules": {
      k: "log_rule", api: P + "log/rules", key: "rules",
      title: "日志告警规则", hint: "复用结构化查询语法对日志流求值，窗口内命中数超过阈值即生成告警事件（自动按 5 分钟去重）。",
      columns: [["name", "规则"], ["query", "查询表达式", function (r) { return '<span class="mono">' + esc(r.query) + "</span>"; }],
        ["level", "级别", function (r) { return badge(r.level); }], ["window", "窗口(s)"],
        ["threshold", "阈值"], ["hits", "累计命中"], ["last_hits", "最近命中数"],
        ["status", "状态", function (r) { return badge(r.status); }]],
      form: [{ k: "name", title: "规则名称", full: true }, { k: "query", title: "查询表达式", full: true,
        help: "如 level:ERROR duration_ms>1000" },
        { k: "level", title: "告警级别", type: "select", options: ["紧急", "严重", "一般", "提示"] },
        { k: "window", title: "窗口(秒)", type: "number", def: 300 },
        { k: "threshold", title: "触发阈值", type: "number", def: 5 },
        { k: "enabled", title: "状态", type: "checkbox", def: 1 },
        { k: "desc", title: "说明", full: true }],
      actions: [],
      toolbar: function () { return '<button class="btn ghost" data-act="runall">▶ 立即执行全部规则</button>'; },
      stats: function (d) { return [["规则总数", d.rules.length, "条"],
        ["启用", d.rules.filter(function (x) { return x.enabled; }).length, "条"],
        ["累计命中", d.rules.reduce(function (a, b) { return a + (b.hits || 0); }, 0), "次"]]; },
      extra: function () {
        var r = STATE.ctx.ruleRun;
        return panel("最近一次规则求值", "命中规则会写入 ext_alert_events，可在「告警压缩」中继续收敛。",
          r ? cards([["检查规则", r.checked, "条"], ["命中", r.fired, "条"]]) +
            table([["name", "规则"], ["hits", "窗口命中"], ["threshold", "阈值"],
              ["fired", "结果", function (x) { return badge(x.fired ? "命中" : "正常"); }]], r.rules)
            : '<div class="empty">点击「立即执行全部规则」查看结果</div>');
      },
      after: function (el) {
        var b = el.querySelector('[data-act="runall"]');
        if (b) b.addEventListener("click", async function () {
          b.disabled = true;
          try { STATE.ctx.ruleRun = await api(P + "log/rules/run", { body: {} }); render(); }
          catch (ex) { toast(ex.message, true); }
          finally { b.disabled = false; }
        });
      }
    },
    "sys-orgs": {
      k: "org", api: P + "sys/orgs", key: "orgs",
      title: "机构管理", hint: "总部 → 一级部门 → 二级班组三级机构树；存在下级或用户时禁止删除。",
      deleteApi: P + "sys/org/delete",
      columns: [["code", "编码", function (r) { return '<span class="mono">' + esc(r.code) + "</span>"; }],
        ["name", "机构"], ["parent_name", "上级"], ["level_name", "层级"],
        ["users", "用户数"], ["children", "下级数"], ["leader", "负责人"],
        ["status", "状态", function (r) { return badge(r.status); }]],
      form: [{ k: "name", title: "机构名称", full: true }, { k: "code", title: "机构编码" },
        { k: "parent", title: "上级编码", def: "ORG-001" },
        { k: "level_name", title: "层级", type: "select", options: ["总部", "一级部门", "二级班组", "三级团队"] },
        { k: "leader", title: "负责人" }, { k: "phone", title: "联系电话" },
        { k: "sort", title: "排序", type: "number", def: 99 },
        { k: "enabled", title: "状态", type: "checkbox", def: 1 },
        { k: "desc", title: "说明", full: true }],
      actions: [], stats: function (d) { return [["机构总数", d.orgs.length, "个"],
        ["一级部门", d.orgs.filter(function (x) { return x.level_name === "一级部门"; }).length, "个"],
        ["二级班组", d.orgs.filter(function (x) { return x.level_name === "二级班组"; }).length, "个"]]; },
      extra: function (d) {
        function walk(nodes, lv) {
          return nodes.map(function (n) {
            return '<div style="margin-left:' + (lv * 18) + 'px;padding:4px 0">└ <b>' + esc(n.name) +
              '</b> <span class="mono">' + esc(n.code) + '</span> <span class="muted">' +
              esc(n.level_name || "") + " · " + (n.users || 0) + " 人</span></div>" +
              walk(n.children || [], lv + 1);
          }).join("");
        }
        return panel("机构树", "", walk(d.tree || [], 0));
      }
    }
  };

  /* ---------------- 自定义 Tab ---------------- */
  var R = {};
  R["alert-smart"] = async function (el) {
    var lv = await api(P + "alert/levels");
    var ev = STATE.ctx.smartEvents || (await api(P + "alert/events?limit=12")).events;
    STATE.ctx.levels = lv;
    el.innerHTML = cards([["参与评估系统", lv.total, "个"], ["建议升级", lv.upgrades, "个"],
      ["建议降级", lv.downgrades, "个"], ["维持原级别", lv.total - lv.upgrades - lv.downgrades, "个"]]) +
      panel("智能升降级建议", "综合「同源重复次数 · CMDB 下游影响面 · 系统健康度 · 持续时长 · 黄金交易链路」计算建议级别，可一键批量应用。",
        '<div class="row end"><button class="btn" data-act="apply">应用全部建议级别</button></div>' +
        table([["system", "系统"], ["dept", "部门"], ["events", "告警数"],
          ["current", "当前", function (r) { return badge(r.current); }],
          ["suggested", "建议", function (r) { return badge(r.suggested); }],
          ["direction", "方向", function (r) { return r.changed ? '<b>' + esc(r.direction) + "</b>" : "保持"; }],
          ["impact", "下游依赖"], ["score", "评分"],
          ["reasons", "依据", function (r) { return '<span class="muted">' + esc(short((r.reasons || []).join("；"), 60)) + "</span>"; }]],
          lv.items)) +
      panel("智能聚类", "按系统 / 部门 / 时间 / 告警语义四种视角对最近 1 小时告警重新分组。",
        '<div class="row"><select id="clusterBy"><option value="system">按系统</option><option value="dept">按部门</option>' +
        '<option value="time">按时间</option><option value="similarity">按语义</option></select>' +
        '<button class="btn" data-act="cluster">运行智能聚类</button></div><div id="clusterBox">' +
        (STATE.ctx.clusters ? clusterTable(STATE.ctx.clusters) : '<div class="empty">选择视角后运行聚类</div>') + "</div>") +
      panel("近期告警事件", "来自多方式接入与日志规则的真实告警事件。",
        table([["time", "时间"], ["system", "系统"], ["level", "级别", function (r) { return badge(r.level); }],
          ["title", "标题"], ["source", "来源"],
          ["level_final", "调整后", function (r) { return r.level_final ? badge(r.level_final) : "-"; }],
          ["cluster_id", "压缩簇", function (r) { return r.cluster_id ? '<span class="tag">已收敛</span>' : "-"; }]], ev));
    bindActs(el, {
      apply: async function () {
        var r = await api(P + "alert/level/apply", { body: { items: lv.items } });
        toast(r.message); render();
      },
      cluster: async function () {
        var by = $("clusterBy").value;
        STATE.ctx.clusters = await api(P + "alert/cluster", { body: { by: by } });
        $("clusterBox").innerHTML = clusterTable(STATE.ctx.clusters);
      }
    });
  };
  function clusterTable(d) {
    return cards([["视角", d.by, ""], ["事件数", d.events, "条"], ["聚为", d.groups, "组"]]) +
      table([["name", "分组"], ["level", "最高级别", function (r) { return badge(r.level); }],
        ["count", "条数"], ["systems", "涉及系统", function (r) { return esc((r.systems || []).slice(0, 3).join("、")); }],
        ["suggestion", "建议"]], d.clusters.slice(0, 20));
  }

  R["alert-rca"] = async function (el) {
    var objs = STATE.cache.objects || (await api(P + "metric/objects?kind=biz_system&limit=200")).objects;
    STATE.cache.objects = objs;
    var hist = await api(P + "alert/rca/reports?limit=8");
    var picked = STATE.ctx.rca;
    el.innerHTML = cards([["分析引擎", picked ? picked.engine : (STATE.cache.aiEngine || "rules"),
      picked ? picked.model : "本地图推理"], ["候选根因", picked ? picked.root_causes.length : "-", "个"],
      ["传播链路", picked ? picked.chains.length : "-", "条"],
      ["置信度", picked ? (picked.confidence * 100).toFixed(0) + "%" : "-", ""]]) +
      panel("智能根因分析", "结合 CMDB 依赖关系、活跃告警、健康度与传播链路定位根因；配置大模型端点后自动升级为 LLM 推理，失败自动降级。",
        '<div class="row"><label class="f">目标系统<select id="rcaSys">' +
        objs.map(function (o) { return '<option value="' + esc(o.name) + '">' + esc(o.name) + "</option>"; }).join("") +
        "</select></label>" + '<label class="f">补充文本线索<input type="text" id="rcaText" ' +
        'placeholder="如：数据库连接池耗尽、交易超时" style="min-width:260px"></label>' +
        '<button class="btn" data-act="run">▶ 运行根因分析</button>' +
        '<button class="btn ghost" data-act="runllm">使用大模型推理</button></div>' +
        '<div id="rcaResult">' + (picked ? rcaHtml(picked) : '<div class="empty">选择目标系统后运行分析</div>') + "</div>") +
      panel("历史根因报告", "每次分析都会归档，可用于复盘与知识沉淀。",
        table([["name", "报告"], ["target", "目标系统"], ["engine", "引擎"],
          ["confidence", "置信度", function (r) { return ((r.confidence || 0) * 100).toFixed(0) + "%"; }],
          ["created", "时间", function (r) { return fmtTime(r.created); }],
          ["conclusion", "结论", function (r) { return '<span class="muted">' + esc(short(r.conclusion, 56)) + "</span>"; }]],
          hist.reports));
    if (picked && $("rcaSys")) $("rcaSys").value = picked.target;
    bindActs(el, {
      run: function () { return runRca(false); },
      runllm: function () { return runRca(true); }
    });
    async function runRca(useLlm) {
      $("rcaResult").innerHTML = '<div class="loading">分析中…</div>';
      var r = await api(P + "alert/rca", { body: {
        target: $("rcaSys").value, text: $("rcaText").value, use_llm: useLlm } });
      STATE.ctx.rca = r;
      $("rcaResult").innerHTML = rcaHtml(r);
      if (r.llm_note) toast(r.llm_note);
    }
  };
  function rcaHtml(r) {
    var h = '<div class="chain"><span class="n">结论</span><b>' + esc(r.conclusion) + "</b></div>" +
      '<p class="hint">引擎：' + esc(r.engine) + " / " + esc(r.model) + "　置信度 " +
      (r.confidence * 100).toFixed(0) + "%　目标系统 " + esc(r.target) + "</p>" +
      "<h3>候选根因</h3>" + table([["name", "组件"], ["model", "模型"],
        ["status", "状态", function (x) { return badge(x.status); }],
        ["health", "健康度"], ["downstream", "下游数"], ["score", "评分"],
        ["reason", "依据"]], r.root_causes) + "<h3>传播链路</h3>";
    (r.chains || []).forEach(function (c) {
      h += '<div class="chain"><span class="n">' + esc(c.root) + "</span>" +
        (c.path || []).slice(1).map(function (p, i) {
          return '<span class="a">→ ' + esc((c.edges || [])[i] || "依赖") + '</span><span class="n">' + esc(p) + "</span>";
        }).join("") + '<span class="muted">' + c.hops + " 跳</span></div>";
    });
    h += "<h3>处置建议</h3><ul>" + (r.suggestions || []).map(function (s) {
      return "<li>" + esc(s) + "</li>";
    }).join("") + "</ul>";
    return h;
  }

  /* ---------------- 统一运维工作台 ---------------- */
  R["workbench"] = async function (el) {
    var d = await api(P + "workbench");
    var w = d.workbench, c = w.cards;
    var sm = (c.metrics && (c.metrics.sample_count != null ? c.metrics.sample_count :
      (c.metrics.samples != null ? c.metrics.samples : 0))) || 0;
    var statCards = [
      ["日志总量", (c.logs.total || 0).toLocaleString(), "条 · ERROR " + (c.logs.errors || 0)],
      ["指标样本", sm.toLocaleString(), "采集点"],
      ["CMDB", c.cmdb.cis + " CI / " + c.cmdb.rels + " 关系", "拓扑"],
      ["告警(24h)", c.alerts.events, "簇 " + c.alerts.clusters],
      ["工单", "待办 " + c.tickets.open + " / " + c.tickets.total, "处置"],
      ["通知", c.notify.channels + " 渠道 / " + c.notify.subs + " 订阅", "路由"],
      ["SRE", (c.sre ? c.sre.slos : 0) + " SLO / " + (c.sre ? c.sre.breached : 0) + " 风险", "可靠性"],
      ["自动化", "执行 " + (c.sre ? c.sre.auto_runs : 0) + " / 事故 " + (c.sre ? c.sre.open_incidents : 0), "自愈"]
    ];
    el.innerHTML = cards(statCards) +
      panel("待办与治理项", "需要关注的事项，点击可跳转对应控制台。",
        table([["name", "事项"], ["count", "数量", function (r) {
          return badge(r.count ? (r.count > 0 ? "待处理" : "无") : "无");
        }]],
          w.todos.map(function (t) { return { name: t.name, count: t.count }; }))) +
      panel("异常 TOP 系统（按同源告警数）", "来自智能升降级评估的同源告警分布，定位最需关注的业务系统。",
        table([["system", "系统"], ["dept", "部门"], ["events", "告警数"],
          ["current", "当前级别", function (r) { return badge(r.current); }],
          ["suggested", "建议级别", function (r) { return badge(r.suggested); }],
          ["direction", "方向", function (r) {
            return r.changed ? "<b>" + esc(r.direction) + "</b>" : "保持";
          }]], w.top_systems)) +
      panel("近期操作审计", "",
        table([["time", "时间"], ["username", "操作人"], ["action", "动作"], ["module", "模块"]],
          (w.recent_activity || []).map(function (a) {
            return { time: fmtTime(a.ts || a.time || a.created), username: a.username || "",
              action: a.action || "", module: a.module || "" };
          }))) +
      panel("SRE 概览", "服务等级目标、可靠性与自动化执行概览，详见 SRE / 自动化 分组。",
        table([["name", "指标"], ["value", "数值"]],
          [["SLO 总数", c.sre ? c.sre.slos : 0], ["风险 SLO", c.sre ? c.sre.breached : 0],
           ["MTTR(分钟)", c.sre ? c.sre.mttr_min : "-"], ["处理中事故", c.sre ? c.sre.open_incidents : 0],
           ["自动化执行", c.sre ? c.sre.auto_runs : 0]].map(function (x) { return { name: x[0], value: x[1] }; }))) +
      panel("能力状态", "大模型：" + esc(w.ai_status),
        table([["name", "能力"], ["status", "状态"]], w.capabilities));
  };

  /* ---------------- 大模型配置 ---------------- */
  R["ai-config"] = async function (el) {
    var cfg = await api(P + "ai/config");
    var c = cfg.config || {};
    el.innerHTML = cards([["接入状态", cfg.available ? "已接入" : "离线降级",
      cfg.available ? "LLM 推理" : "本地推理"], ["模型", c.model || "-", c.provider || ""],
      ["端点", c.endpoint ? short(c.endpoint, 40) : "未配置", ""]]) +
      panel("大模型配置", "配置 OpenAI 兼容端点后，根因分析自动升级为 LLM 推理（失败自动降级本地推理）。密钥在列表中打码显示。",
        '<div class="row">' +
        '<label class="f">提供方<input id="aiProv" value="' + esc(c.provider || "") + '" placeholder="如 hunyuan / openai"></label>' +
        '<label class="f">端点 URL<input id="aiEp" value="' + esc(c.endpoint || "") + '" placeholder="https://.../v1/chat/completions" style="min-width:300px"></label>' +
        '<label class="f">模型名<input id="aiModel" value="' + esc(c.model || "") + '" placeholder="hunyuan / gpt-4o"></label>' +
        '<label class="f">超时(秒)<input id="aiTimeout" type="number" value="' + esc(c.timeout || "20") + '"></label></div>' +
        '<label class="f" style="flex-basis:100%">API Key<input id="aiKey" type="password" placeholder="留空表示不修改" value=""></label>' +
        '<div class="row"><button class="btn" data-act="save">保存配置</button>' +
        '<button class="btn ghost" data-act="test">连通性测试</button>' +
        '<span id="aiMsg" class="muted"></span></div>');
    bindActs(el, {
      save: async function () {
        var payload = { ai_provider: $("aiProv").value, ai_endpoint: $("aiEp").value,
          ai_model: $("aiModel").value, ai_timeout: $("aiTimeout").value };
        var k = $("aiKey").value;
        if (k) payload.ai_api_key = k;
        await api(P + "ai/config", { body: payload });
        $("aiMsg").textContent = "已保存"; toast("配置已保存");
      },
      test: async function () {
        $("aiMsg").textContent = "测试中…";
        try { var r = await api(P + "ai/test"); $("aiMsg").textContent = r.msg; }
        catch (ex) { $("aiMsg").textContent = ex.message; }
      }
    });
  };

  /* ---------------- 通知渠道 ---------------- */
  R["notify-channels"] = async function (el) {
    var d = await api(P + "notify/channels");
    var chans = d.channels || [];
    el.innerHTML = cards([["渠道数", chans.length, "种"],
      ["启用", chans.filter(function (x) { return x.enabled; }).length, "个"]]) +
      panel("通知渠道", "配置邮件 / 短信 / 钉钉 / 企业微信等渠道，供订阅策略调用。",
        table([["name", "渠道"], ["ctype", "类型", function (r) {
          return '<span class="tag">' + esc(r.ctype) + "</span>";
        }], ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }],
          ["config", "参数", function (r) {
            return '<span class="muted">' + esc(short(JSON.stringify(r.config || {}), 40)) + "</span>";
          }]], chans,
          { actions: [{ label: "测试", act: "test" }, { label: "启停", act: "toggle" },
            { label: "删除", act: "del", red: true }] })) +
      panel("新增/编辑渠道", "",
        '<div class="row">' +
        '<label class="f">名称<input id="chName" placeholder="如 邮件网关"></label>' +
        '<label class="f">类型<select id="chType">' + ["邮件", "短信", "钉钉", "企业微信"].map(function (x) {
          return "<option>" + x + "</option>";
        }).join("") + "</select></label>" +
        '<label class="f" style="flex-basis:100%">配置(JSON)<input id="chCfg" placeholder=\'{"server":"smtp.x","from":"ops@x"}\'></label>' +
        '<button class="btn" data-act="add">添加渠道</button><span id="chMsg" class="muted"></span></div>');
    bindActs(el, {
      add: async function () {
        var cfg = {};
        try { cfg = JSON.parse($("chCfg").value || "{}"); }
        catch (e) { toast("配置 JSON 解析失败", true); return; }
        await api(P + "notify/channel", { body: { name: $("chName").value,
          ctype: $("chType").value, config: cfg, enabled: true } });
        toast("渠道已添加"); render();
      },
      test: async function (ds, b) {
        var id = chans[Number(b.dataset.i)].id;
        var r = await api(P + "notify/channel/test", { body: { id: id } });
        toast(r.ok ? ("测试通过：" + r.msg) : ("失败：" + r.msg));
      },
      toggle: async function (ds, b) {
        var c = chans[Number(b.dataset.i)];
        await api(P + "notify/channel", { body: { id: c.id, enabled: !c.enabled } });
        render();
      },
      del: async function (ds, b) {
        await api(P + "notify/channel/delete", { body: { id: chans[Number(b.dataset.i)].id } });
        toast("已删除"); render();
      }
    });
  };

  /* ---------------- 通知订阅与路由 ---------------- */
  R["notify-subs"] = async function (el) {
    var d = await api(P + "notify/subs");
    var subs = d.subs || [], chans = d.channels || [];
    el.innerHTML = cards([["订阅策略", subs.length, "条"],
      ["启用", subs.filter(function (x) { return x.enabled; }).length, "条"]]) +
      panel("通知订阅与路由", "将告警按「渠道 / 级别 / 接收人 / 频率」匹配后分发。",
        table([["name", "策略"], ["channel_name", "渠道"], ["receiver", "接收人"],
          ["level_filter", "级别过滤"], ["freq", "频率"],
          ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }]], subs,
          { actions: [{ label: "启停", act: "toggle" }, { label: "删除", act: "del", red: true }] })) +
      panel("新增订阅", "",
        '<div class="row">' +
        '<label class="f">策略名<input id="sName" placeholder="如 严重告警→邮件"></label>' +
        '<label class="f">渠道<select id="sCh">' + chans.map(function (c) {
          return '<option value="' + esc(c.id) + '">' + esc(c.name) + "</option>";
        }).join("") + "</select></label>" +
        '<label class="f">级别过滤<select id="sLv"><option value="all">全部</option><option>紧急</option><option>严重</option><option>一般</option><option>提示</option></select></label>' +
        '<label class="f">接收人<input id="sRcv" placeholder="邮箱/手机号/群"></label>' +
        '<label class="f">频率<select id="sFreq"><option>实时</option><option>每5分钟</option><option>每15分钟</option><option>每日汇总</option></select></label>' +
        '<button class="btn" data-act="add">添加订阅</button><span id="sMsg" class="muted"></span></div>');
    bindActs(el, {
      add: async function () {
        if (!chans.length) { toast("请先配置通知渠道", true); return; }
        await api(P + "notify/sub", { body: { name: $("sName").value, channel_id: $("sCh").value,
          level_filter: $("sLv").value, receiver: $("sRcv").value, freq: $("sFreq").value,
          enabled: true } });
        toast("订阅已添加"); render();
      },
      toggle: async function (ds, b) {
        var s = subs[Number(b.dataset.i)];
        await api(P + "notify/sub/toggle", { body: { id: s.id, enabled: !s.enabled } });
        render();
      },
      del: async function (ds, b) {
        await api(P + "notify/sub/delete", { body: { id: subs[Number(b.dataset.i)].id } });
        toast("已删除"); render();
      }
    });
  };

  /* ---------------- 通知记录 ---------------- */
  R["notify-records"] = async function (el) {
    var d = await api(P + "notify/notifications");
    var ns = d.notifications || [];
    var ctypes = ns.length ? (function () {
      var s = {}; ns.forEach(function (x) { s[x.ctype] = 1; }); return Object.keys(s).length;
    })() : 0;
    el.innerHTML = cards([["通知记录", ns.length, "条(内存)"], ["渠道覆盖", ctypes, "种"]]) +
      panel("通知分发记录", "告警接入后按订阅策略自动生成；点击「立即分发」对当前活跃告警重新执行订阅匹配。",
        '<div class="row"><button class="btn" data-act="dispatch">立即分发当前活跃告警</button>' +
        '<span id="nMsg" class="muted"></span></div>' +
        table([["time", "时间", function (r) { return fmtTime(r.ts); }], ["channel", "渠道"],
          ["ctype", "方式"], ["receiver", "接收人"], ["system", "系统"],
          ["level", "级别", function (r) { return badge(r.level); }], ["value", "值"]], ns.slice(0, 80)));
    bindActs(el, {
      dispatch: async function () {
        $("nMsg").textContent = "分发中…";
        var r = await api(P + "notify/dispatch", {});
        $("nMsg").textContent = r.message; toast(r.message); render();
      }
    });
  };

  /* ---------------- 处置工单 ---------------- */
  R["ticket-list"] = async function (el) {
    var d = await api(P + "ticket/list");
    var ts = d.tickets || [];
    var rowsHtml = ts.map(function (t, i) {
      var nextBtns = (t.next || []).map(function (n) {
        return '<button class="mini" data-act="trans" data-id="' + esc(t.id) +
          '" data-to="' + esc(n) + '">→' + esc(n) + "</button>";
      }).join(" ");
      // T4.1：来源告警回链 —— 告警派生工单一键回到告警处置台（保留上下文）
      var bellIco = (window.DS && DS.icon) ? DS.icon("alert", 12) : "🔔 ";
      var srcBtn = t.alert_id
        ? '<button class="mini" data-act="gotoAlert" data-aid="' + esc(t.alert_id) +
          '" title="打开来源告警 360 详情">' + bellIco + " " + esc(short(t.alert_id, 16)) + "</button>"
        : '<span class="muted">—</span>';
      return "<tr><td>" + esc(t.id) + "</td><td>" + esc(t.title) + "</td><td>" + esc(t.system) +
        "</td><td>" + badge(t.level) + "</td><td>" + esc(t.owner) +
        '</td><td style="min-width:210px"><div id="tkFlow' + i + '"></div></td><td>' + srcBtn + " " + nextBtns + "</td></tr>";
    }).join("");
    var body = ts.length ?
      ('<div class="scroll"><table><thead><tr><th>工单号</th><th>标题</th><th>系统</th>' +
        '<th>级别</th><th>负责人</th><th>状态</th><th>流转</th></tr></thead><tbody>' +
        rowsHtml + "</tbody></table></div>") : '<div class="empty">暂无工单</div>';
    el.innerHTML = cards([["工单总数", ts.length, "张"],
      ["待处理/处理中", ts.filter(function (t) {
        return t.status == "待处理" || t.status == "处理中";
      }).length, "张"]]) +
      panel("处置工单", "由告警/影响面派生或手动创建的处置工单，具备受控状态机（待处理→处理中→已恢复/已关闭）。",
        body + '<div class="row" style="margin-top:10px">' +
        '<button class="btn ghost" data-act="fromAlert">从最近告警生成工单</button></div>') +
      panel("手动创建工单", "",
        '<div class="row">' +
        '<label class="f">标题<input id="tTitle" placeholder="如 核心交易系统接口超时处置"></label>' +
        '<label class="f">系统<input id="tSys" placeholder="如 核心交易系统"></label>' +
        '<label class="f">级别<select id="tLv"><option>严重</option><option>紧急</option><option>一般</option><option>提示</option></select></label>' +
        '<label class="f">负责人<input id="tOwner" placeholder="如 张工"></label>' +
        '<button class="btn" data-act="create">创建工单</button><span id="tMsg" class="muted"></span></div>');
    // T4.1：状态机节点条（当前节点及之前高亮，小尺寸嵌入行内）
    if (window.WZ) {
      ts.forEach(function (t, i) {
        var host = el.querySelector("#tkFlow" + i);
        if (host) WZ.flow(host, ["待处理", "处理中", "已恢复", "已关闭"], t.status, { small: true });
      });
    }
    bindActs(el, {
      create: async function () {
        await api(P + "ticket/create", { body: { title: $("tTitle").value, system: $("tSys").value,
          level: $("tLv").value, owner: $("tOwner").value } });
        toast("工单已创建"); render();
      },
      trans: async function (ds, b) {
        await api(P + "ticket/transition", { body: { id: b.dataset.id, to: b.dataset.to } });
        toast("状态已更新"); render();
      },
      gotoAlert: function (ds, b) {
        // 经门户 ops:navigate 桥：回到告警处置台并带上告警 id 上下文
        var payload = { type: "ops:navigate", src: location.pathname,
                        module: "alert", sub: "console",
                        params: { id: b.dataset.aid } };
        try { window.parent.postMessage(payload, "*"); }
        catch (ex) { toast("回链失败：" + ex.message, true); }
        if (window.self === window.top) toast("独立窗口模式：请从门户内打开以回链来源告警");
      },
      fromAlert: async function () {
        var evs = await api(P + "alert/events?limit=5");
        var top = (evs.events || [])[0];
        if (!top) { toast("暂无告警可生成工单", true); return; }
        var r = await api(P + "ticket/from_alert", { body: { title: "告警处置：" + top.title,
          system: top.system, level: top.level, alert_id: top.id } });
        toast("已生成工单 " + (r.ticket && r.ticket.id)); render();
      }
    });
  };

  /* ---------------- SRE：SLO / 错误预算 ---------------- */
  R["sre-slo"] = async function (el) {
    var d = await api(P + "sre/slos");
    var slos = d.slos || [];
    var atRisk = slos.filter(function (s) { return s.status && /预算耗尽|高风险|中风险/.test(s.status); }).length;
    var avgAt = slos.length ? (slos.reduce(function (a, s) { return a + (s.actual || 0); }, 0) / slos.length) : 0;
    var rows = slos.map(function (s) {
      return { id: s.id, name: s.name, service: s.service, sli: s.sli_type,
        target: s.target + "%", actual: (s.actual == null ? "-" : s.actual + "%"),
        remaining: (s.error_budget_remaining == null ? "-" : s.error_budget_remaining + "%"),
        burn: s.burn_rate, status: s.status };
    });
    var pilotParams = new URLSearchParams({embedded: "1"});
    if (shareCode) pilotParams.set("sharecode", shareCode);
    var html = '<details><summary>服务可靠性工作台</summary><iframe title="服务可靠性工作台" loading="lazy" ' +
      'style="width:100%;height:75vh;border:0" src="/static/sre-pilot.html?' + esc(pilotParams.toString()) +
      '"></iframe></details>' + cards([["SLO 总数", slos.length, "个"], ["风险 SLO", atRisk, "个"],
      ["平均达标率", avgAt.toFixed(2) + "%", "窗口内"]]) +
      panel("服务等级目标 SLO 与错误预算",
        "SLI 由平台指标实时计算；错误预算" + qm("预算总额 = 100% − 目标\n实际坏比 = 100% − 实际SLI\n已消耗 = 实际坏比 / 预算总额\n剩余 = max(0, 1 − 已消耗)\n剩余≤0 耗尽 / <0.25 高风险 / <0.5 中风险 / 否则健康") +
        " 剩余 = 1 − 已消耗比例，燃尽率" + qm("多重窗口燃尽率 = 最近1小时坏比 ÷ (预算总额 ÷ (窗口天数×24))\n≥14.4 紧急(约1h耗尽整月预算) / ≥6 高危 / 否则正常") +
        " 表示预算消耗速度。",
        table([["name", "SLO"], ["service", "服务"], ["sli", "SLI 类型"], ["target", "目标"],
          ["actual", "实际达标"], ["remaining", "错误预算剩余"], ["burn", "燃尽率"],
          ["status", "状态", function (r) { return badge(r.status); }]], rows,
          { actions: [{ label: "预算", act: "budget" }, { label: "删除", act: "del", red: true }] })) +
      '<div class="row"><button class="btn" data-act="create">＋ 新建 SLO</button>' +
      '<button class="btn ghost" data-act="burn">查看燃尽预警</button></div>';
    if (STATE.ctx.burn) {
      html += panel("多重窗口燃尽预警", "燃尽率 ≥14.4 表示 1 小时内可能耗尽整月预算。",
        table([["name", "SLO"], ["service", "服务"], ["burn", "燃尽率"],
          ["status", "状态", function (r) { return badge(r.status); }],
          ["burn_alert", "预警", function (r) { return badge(r.burn_alert); }]], STATE.ctx.burn.burns || []));
    }
    if (STATE.ctx.budget) {
      var bd = STATE.ctx.budget.status;
      html += panel("错误预算趋势（最近 24h 每小时达标率）", bd.name + " · 目标 " + bd.target + "% · 剩余 " + bd.error_budget_remaining + "%",
        table([["time", "时间"], ["good", "达标率%", function (x) { return x.good == null ? "-" : x.good; }],
          ["n", "样本"]], bd.hourly || []));
    }
    el.innerHTML = html;
    bindActs(el, {
      create: function () { openForm("新建 SLO", [
        { k: "name", title: "SLO 名称", full: true }, { k: "service", title: "关联服务", full: true },
        { k: "sli_type", title: "SLI 类型", type: "select", options: ["availability", "latency", "error_rate", "throughput"] },
        { k: "metric_key", title: "指标 key", help: "如 availability / txn_latency_p95" },
        { k: "threshold", title: "阈值(时延ms/错误率%)", type: "number", def: 0 },
        { k: "target", title: "目标(%)", type: "number", def: 99.9 },
        { k: "window_days", title: "统计窗口(天)", type: "number", def: 28 },
        { k: "desc", title: "说明", type: "textarea" }], {}, function (v) {
        return api(P + "sre/slo", { body: v }).then(function () { toast("已保存"); render(); }); }); },
      burn: async function () { STATE.ctx.burn = await api(P + "sre/burn"); toast("已刷新燃尽预警"); render(); },
      budget: async function (ds) { STATE.ctx.budget = await api(P + "sre/error_budget?id=" + encodeURIComponent(rows[Number(ds.i)].id)); toast("已加载预算趋势"); render(); },
      del: async function (ds) { if (!(await confirmModal("删除", "确认删除该 SLO？", true))) return; await api(P + "sre/slo/delete", { body: { id: rows[Number(ds.i)].id } }); toast("已删除"); render(); }
    });
  };

  /* ---------------- SRE：可靠性指标 ---------------- */
  R["sre-reliability"] = async function (el) {
    var d = await api(P + "sre/reliability?window=30");
    var r = d.reliability || {};
    el.innerHTML = cards([["MTTR 平均恢复", r.mttr_min, "分钟"], ["MTTD 平均检测", r.mttd_min, "分钟"],
      ["MTBF 平均故障间隔", r.mtbf_min, "分钟"], ["可用性", (r.availability == null ? "-" : r.availability + "%"), "窗口内"],
      ["事故总数", r.total, "起"], ["处理中", r.open, "起"]]) +
      panel("指标计算口径", "各可靠性指标的定义与算法（悬停「?」查看推导逻辑）：",
        '<div class="tree">' +
        '<div class="tbox"><b>MTTR 平均恢复' + qm("MTTR = 均值((resolved − created) ÷ 60)，仅统计已恢复事故，单位分钟") + '</b><div class="muted">故障从发生到恢复的平均时长</div></div>' +
        '<div class="tbox"><b>MTTD 平均检测' + qm("MTTD = 均值((detected − created) ÷ 60)，仅统计已恢复事故，单位分钟") + '</b><div class="muted">故障从发生到被检出的平均时长</div></div>' +
        '<div class="tbox"><b>MTBF 平均故障间隔' + qm("MTBF = 均值((下次事故created − 上次事故resolved) ÷ 60)，按服务分组取相邻事故对，单位分钟") + '</b><div class="muted">同服务相邻事故的间隔</div></div>' +
        '<div class="tbox"><b>可用性' + qm("优先取『可用率』SLI 实测值；否则 100% − 停机分钟÷窗口总分钟×100，停机分钟=Σ max(0, resolved−detected)") + '</b><div class="muted">服务可正常使用的时间占比</div></div>' +
        '</div>') +
      panel("事故按严重级别分布", "", table([["sev", "级别"], ["cnt", "数量"]],
        Object.keys(r.by_severity || {}).map(function (k) { return { sev: k, cnt: r.by_severity[k] }; }))) +
      panel("事故按状态分布", "", table([["st", "状态"], ["cnt", "数量"]],
        Object.keys(r.by_status || {}).map(function (k) { return { st: k, cnt: r.by_status[k] }; })));
  };

  /* ---------------- SRE：DORA 交付效能 ---------------- */
  R["sre-dora"] = async function (el) {
    var d = await api(P + "sre/dora?window=90");
    var r = d.dora || {};
    var rat = r.ratings || {};
    el.innerHTML = cards([["部署频率", r.deployment_frequency_per_week, "次/周"],
      ["前置时长", r.lead_time_hours, "小时"], ["变更失败率", r.change_failure_rate, "%"],
      ["MTTR", r.mttr_min, "分钟"], ["部署总数", r.total_deploys, "次"],
      ["失败部署", r.failed_deploys, "次"]]) +
      panel("DORA 效能评级", "对照业界 Elite/High/Medium 基准评估软件交付效能。" +
        qm("部署频率 = 窗口内部署数 ÷ 窗口天数 × 7（次/周）\n变更失败率 = 失败部署数 ÷ 总部署数 × 100%\n评级：部署频率 ≥5 On-demand / ≥1 Weekly / 否则 Monthly；前置时长 ≤24h Elite / ≤168h High / 否则 Medium-Low；变更失败率 <5% Low / <15% Medium / 否则 High；MTTR ≤60m Elite / ≤7d High / 否则 Medium-Low"),
        table([["metric", "指标"], ["rating", "评级", function (x) { return badge(x.rating); }]],
          [["deployment_frequency", "部署频率", rat.deployment_frequency],
           ["lead_time", "需求前置时长", rat.lead_time],
           ["change_failure_rate", "变更失败率", rat.change_failure_rate],
           ["mttr", "平均恢复时间", rat.mttr]].map(function (x) {
          return { metric: x[0], rating: x[2] }; })));
  };

  /* ---------------- SRE：事故管理 ---------------- */
  R["sre-incidents"] = async function (el) {
    var d = await api(P + "sre/incidents");
    var inc = d.incidents || [];
    var rows = inc.map(function (i) {
      return { id: i.id, code: i.code, title: i.title, service: i.service, severity: i.severity,
        status: i.status, created: fmtTime(i.created), resolved: i.resolved ? fmtTime(i.resolved) : "-",
        root_cause: i.root_cause || "-" };
    });
    var html = cards([["事故总数", d.total, "起"], ["处理中", rows.filter(function (x) { return x.status === "处理中"; }).length, "起"],
      ["已恢复/关闭", rows.filter(function (x) { return /已恢复|已关闭/.test(x.status); }).length, "起"]]) +
      panel("事故管理", "记录重大事件、定级（SEV1-4）、状态流转与根因。" +
        qm("事故状态机：待确认 → [处理中, 已关闭]；处理中 → 已恢复；已恢复 → [已关闭, 处理中]；已关闭 → 处理中。必须经『已恢复』才能关闭。"),
        table([["code", "编号"], ["title", "标题"], ["service", "服务"], ["severity", "级别", function (r) { return badge(r.severity); }],
          ["status", "状态", function (r) { return badge(r.status); }], ["created", "创建"], ["resolved", "恢复"],
          ["root_cause", "根因"]], rows,
          { actions: [{ label: "流转", act: "flow" }, { label: "删除", act: "del", red: true }] })) +
      '<div class="row"><button class="btn" data-act="create">＋ 登记事故</button></div>';
    el.innerHTML = html;
    var INC_FLOW = { "待确认": ["处理中", "已关闭"], "处理中": ["已恢复", "已关闭"],
      "已恢复": ["已关闭", "处理中"], "已关闭": ["处理中"] };
    bindActs(el, {
      create: function () { openForm("登记事故", [
        { k: "title", title: "事故标题", full: true }, { k: "service", title: "关联服务", full: true },
        { k: "severity", title: "级别", type: "select", options: ["SEV1", "SEV2", "SEV3", "SEV4"] },
        { k: "commander", title: "指挥人" }, { k: "root_cause", title: "初步根因", type: "textarea" }], {}, function (v) {
        return api(P + "sre/incident", { body: v }).then(function () { toast("已登记"); render(); }); }); },
      flow: async function (ds) {
        var i = rows[Number(ds.i)];
        openForm("事故状态流转 · " + i.code, [{ k: "to", title: "目标状态", type: "select", options: INC_FLOW[i.status] || [] }],
          {}, function (v) { return api(P + "sre/incident/transition", { body: { id: i.id, to: v.to } }).then(function () { toast("已流转"); render(); }); });
      },
      del: async function (ds) { if (!(await confirmModal("删除", "确认删除该事故？", true))) return; await api(P + "sre/incident/delete", { body: { id: rows[Number(ds.i)].id } }); toast("已删除"); render(); }
    });
  };

  /* ---------------- 自动化：剧本与自愈 ---------------- */
  R["auto-playbooks"] = async function (el) {
    var d = await api(P + "sre/playbooks");
    var pbs = d.playbooks || [];
    var rows = pbs.map(function (p) {
      return { id: p.id, name: p.name, trigger: p.trigger,
        enabled: p.enabled ? "启用" : "停用", match: JSON.stringify(p.match || {}),
        actions: (p.actions || []).map(function (a) { return a.type; }).join(",") || "-", desc: p.desc || "-" };
    });
    el.innerHTML = cards([["剧本总数", pbs.length, "个"], ["启用中", pbs.filter(function (x) { return x.enabled; }).length, "个"],
      ["告警触发型", pbs.filter(function (x) { return x.trigger === "alert"; }).length, "个"]]) +
      panel("自动化剧本（自愈 / 排障）", "触发器可为「告警」（命中自动执行）或「手动/定时」；动作含 通知/工单/HTTP/脚本，告警接入后自动匹配执行。",
        table([["name", "剧本"], ["trigger", "触发器"], ["enabled", "状态", function (r) { return badge(r.enabled); }],
          ["match", "匹配条件", function (r) { return '<span class="mono">' + esc(r.match) + "</span>"; }],
          ["actions", "动作"], ["desc", "说明", function (r) { return '<span class="muted">' + esc(short(r.desc, 24)) + "</span>"; }]],
          rows, { actions: [{ label: "执行", act: "run" }, { label: "删除", act: "del", red: true }] })) +
      '<div class="row"><button class="btn" data-act="create">＋ 新建剧本</button></div>';
    el.innerHTML += "";
    bindActs(el, {
      create: function () { openForm("新建自动化剧本", [
        { k: "name", title: "剧本名称", full: true }, { k: "trigger", title: "触发器", type: "select", options: ["alert", "manual", "schedule"] },
        { k: "match", title: "匹配条件(JSON)", help: '如 {"level_filter":"严重","title_contains":"CPU"}', type: "textarea" },
        { k: "actions", title: "动作(JSON)", help: '[{type:"notify",receiver:"组"},{type:"script",command:"..."}]', type: "textarea" },
        { k: "desc", title: "说明", type: "textarea" }], {}, function (v) {
        try { v.match = JSON.parse(v.match || "{}"); } catch (e) { v.match = {}; }
        try { v.actions = JSON.parse(v.actions || "[]"); } catch (e) { v.actions = []; }
        return api(P + "sre/playbook", { body: v }).then(function () { toast("已保存"); render(); }); }); },
      run: async function (ds) {
        var r = await api(P + "sre/auto/run", { body: { id: rows[Number(ds.i)].id } });
        STATE.ctx.lastRun = r.run; toast("执行完成：" + (r.run.summary || "")); render();
      },
      del: async function (ds) { if (!(await confirmModal("删除", "确认删除该剧本？", true))) return; await api(P + "sre/playbook/delete", { body: { id: rows[Number(ds.i)].id } }); toast("已删除"); render(); }
    });
    if (STATE.ctx.lastRun) {
      var rn = STATE.ctx.lastRun;
      el.innerHTML += panel("最近一次执行结果 · " + rn.playbook, rn.summary,
        table([["seq", "#"], ["type", "动作类型"], ["status", "结果", function (x) { return badge(x.status); }],
          ["detail", "说明"], ["output", "输出", function (x) { return '<span class="mono">' + esc(short(x.output, 40)) + "</span>"; }]], rn.steps || []));
    }
  };

  /* ---------------- 自动化：执行记录 ---------------- */
  R["auto-records"] = async function (el) {
    var d = await api(P + "sre/auto_records?limit=50");
    var recs = (d.records || []).map(function (r) {
      return { id: r.id, playbook: r.playbook, trigger: r.trigger,
        started: fmtTime(r.started), summary: r.summary || "",
        steps: (r.steps || []).length };
    });
    el.innerHTML = cards([["执行记录", (d.records || []).length, "条"]]) +
      panel("自动化执行记录", "记录每次剧本执行的触发来源、步骤与结果，可用于审计与复盘。",
        table([["playbook", "剧本"], ["trigger", "触发源"], ["started", "执行时间"],
          ["steps", "步骤数"], ["summary", "摘要", function (r) { return '<span class="muted">' + esc(short(r.summary, 30)) + "</span>"; }]], recs));
  };

  /* ---------------- SRE：术语字典 ---------------- */
  var SRE_GLOSSARY = [
    { cat: "基础概念", items: [
      { term: "SRE", def: "站点可靠性工程（Site Reliability Engineering）：用软件工程的方法做运维，在功能快速迭代与系统高稳定之间取得平衡。" },
      { term: "SLI", def: "服务等级指标（Service Level Indicator）：对服务可靠性的量化测量，如可用率、时延、错误率等。" },
      { term: "SLO", def: "服务等级目标（Service Level Objective）：为 SLI 设定的目标值，如『可用率 ≥ 99.9%』。达成即视为服务达标。" },
      { term: "事故 Incident", def: "影响服务等级、需要协同处置的重大事件，按 SEV1~SEV4 定级（SEV1 最严重）。" }
    ]},
    { cat: "错误预算与燃尽", items: [
      { term: "错误预算 Error Budget", def: "允许不可靠的额度，等于 100% 减去 SLO 目标。", algo:
        "预算总额 = 100% − 目标\n实际坏比 = 100% − 实际SLI\n已消耗 = 实际坏比 / 预算总额\n剩余 = max(0, 1 − 已消耗)\n剩余≤0 预算耗尽；<0.25 高风险；<0.5 中风险；否则健康" },
      { term: "燃尽率 Burn Rate", def: "预算消耗速度，衡量故障对错误预算的侵蚀快慢。", algo:
        "多重窗口燃尽率 = 最近1小时坏比 ÷ (预算总额 ÷ (窗口天数×24))\n≥14.4：紧急（约1小时耗尽整月预算）\n≥6：高危（快速燃尽）\n否则：正常" }
    ]},
    { cat: "可靠性指标", items: [
      { term: "MTTR", def: "平均恢复时间（Mean Time To Recovery）：故障从发生到恢复的平均时长。", algo:
        "MTTR = 均值( (resolved − created) ÷ 60 )\n仅统计已恢复事故，单位分钟" },
      { term: "MTTD", def: "平均检测时间（Mean Time To Detect）：故障从发生到被检出的平均时长。", algo:
        "MTTD = 均值( (detected − created) ÷ 60 )\n仅统计已恢复事故，单位分钟" },
      { term: "MTBF", def: "平均故障间隔（Mean Time Between Failures）：同服务相邻事故的间隔。", algo:
        "MTBF = 均值( (下次事故created − 上次事故resolved) ÷ 60 )\n按服务分组取相邻事故对，单位分钟" },
      { term: "可用性 Availability", def: "服务可正常使用的时间占比。", algo:
        "优先取『可用率』SLI 实测值；\n否则用事故推导：100% − 停机分钟 ÷ 窗口总分钟 × 100\n停机分钟 = Σ max(0, resolved − detected)" }
    ]},
    { cat: "交付效能 DORA", items: [
      { term: "DORA 四大指标", def: "DevOps 研究与评估（DORA）提出的软件交付效能基准：部署频率、前置时长、变更失败率、MTTR。" },
      { term: "部署频率", def: "单位时间内的生产部署次数。", algo:
        "部署频率(次/周) = 窗口内部署数 ÷ 窗口天数 × 7" },
      { term: "变更失败率 CFR", def: "导致故障或回滚的部署占比。", algo:
        "变更失败率 = 失败部署数 ÷ 总部署数 × 100%" },
      { term: "DORA 评级", def: "对照业界 Elite/High/Medium 基准评估交付效能。", algo:
        "部署频率：≥5 On-demand / ≥1 Weekly / 否则 Monthly\n前置时长：≤24h Elite / ≤168h High / 否则 Medium-Low\n变更失败率：<5% Low / <15% Medium / 否则 High\nMTTR：≤60m Elite / ≤7d High / 否则 Medium-Low" }
    ]},
    { cat: "事故与自动化", items: [
      { term: "严重级别 SEV", def: "事故严重程度分级：SEV1 最严重（全局核心中断），SEV4 最轻（局部轻微影响）。" },
      { term: "事故状态机", def: "受控的事故流转规则，防止跳过关键状态。", algo:
        "待确认 → [处理中, 已关闭]\n处理中 → 已恢复\n已恢复 → [已关闭, 处理中]\n已关闭 → 处理中\n（必须经『已恢复』才能关闭）" },
      { term: "自动化剧本 Playbook", def: "预定义的处置流程；触发器可为告警/手动/定时，动作含通知/工单/HTTP/脚本。" },
      { term: "自愈 Self-healing", def: "告警命中『告警触发』类剧本后自动执行，实现故障快速止血，无需人工介入。" },
      { term: "触发器 Trigger", def: "剧本的触发条件：alert（告警命中）/ manual（手动）/ schedule（定时）。" },
      { term: "动作类型", def: "剧本可执行动作：notify（通知）、ticket（生成工单）、http（HTTP 探活）、script（脚本）。" }
    ]},
    { cat: "配置与治理", items: [
      { term: "SRE 算法参数", def: "把错误预算风险线、燃尽阈值、DORA 与 MTTR 评级基准从硬编码抽成可配置单例，修改后计算立即生效。" },
      { term: "燃尽率告警策略", def: "按 SLO/服务过滤，对燃尽率或预算剩余设阈值；命中后在冷却期内去重生成告警记录。", algo:
        "命中 = 燃尽率 ≥ burn_threshold 或 (budget_remaining_below>0 且 预算剩余 ≤ 阈值)\n去重组 key = policy_id | slo_id\n若 now − 上次告警时间 < cooldown_min×60 秒则跳过" },
      { term: "值班排班 On-call", def: "主/备值班组按固定周期轮转，系统据轮转起点实时推算当前值班人。", algo:
        "elapsed = now − anchor_ts\n索引 = floor(elapsed ÷ (rotation_days×86400)) mod 成员数\n班次号 = floor(elapsed ÷ (shift_hours×3600))" },
      { term: "事故复盘 Postmortem", def: "无指责复盘记录：时间线、根因、影响面与改进项，用于沉淀经验与跟踪整改。" },
      { term: "改进项 Action Item", def: "复盘产出的整改任务，含负责人、截止日期与状态（进行中/已完成）。" },
      { term: "复盘覆盖率", def: "已复盘事故占已恢复事故的比例，衡量复盘制度落地程度。", algo:
        "覆盖率 = 有关联事故编号的复盘数 ÷ 状态∈{已恢复,已关闭} 的事故数 × 100%\n改进完成率 = status=已完成 的改进项 ÷ 全部改进项 × 100%" },
      { term: "部署前置时长 Lead Time", def: "从代码提交到生产部署的平均耗时，DORA 四大指标之一。", algo:
        "前置时长(小时) = 均值(lead_time_min) ÷ 60\n部署频率(次/周) = 窗口内部署数 ÷ 窗口天数 × 7" },
      { term: "配置中心", def: "平台全部配置类对象的统一增删改查入口，18 类配置按分组管理，字段由后端元数据驱动。" },
      { term: "静默维护窗口", def: "按系统或级别在指定时间段抑制告警，避免计划内变更引发告警风暴。" },
      { term: "采集任务", def: "指标采集的来源、目标、间隔与责任人；采集器按配置间隔真实触发。" }
    ]}
  ];
  // 平台术语字典已升级为独立能力页（覆盖全平台模块术语 + 算法释义 + 搜索），
  // 控制台内嵌同一页面，保证门户与控制台两处口径一致。
  R["sre-glossary"] = async function (el) {
    el.innerHTML = '<div class="panel" style="padding:0;overflow:hidden;border-radius:10px">' +
      '<iframe src="/glossary?embed=1" title="平台术语字典" ' +
      'style="display:block;width:100%;height:calc(100vh - 190px);border:0"></iframe></div>';
  };

  /* ---------------- 统一配置中心（元数据驱动 CRUD） ---------------- */
  var CONFIG_TAB_KIND = {
    "sre-policies": "slo_alert_policy", "sre-oncall": "oncall_schedule",
    "sre-postmortems": "postmortem", "sre-deployments": "deployment",
    "sre-config": "sre_config"
  };

  async function configCatalog() {
    if (!STATE.cache.configCatalog) {
      STATE.cache.configCatalog = await api(P + "config/catalog");
    }
    return STATE.cache.configCatalog;
  }
  function cfgFormFields(meta, isEdit) {
    return meta.fields.map(function (f) {
      var t = f.type;
      if (t === "json" || t === "textarea") t = "textarea";
      else if (t === "datetime") t = "text";
      var g = { k: f.k, title: f.title, def: f.def != null ? f.def : "",
        help: f.help, full: f.full, type: t };
      if (f.type === "select") g.options = f.options;
      if (isEdit && meta.kind === "sys_config" && f.k === "key") g.readonly = true;
      return g;
    });
  }
  function cfgFormValues(meta, row) {
    var v = {};
    meta.fields.forEach(function (f) {
      var x = row ? row[f.k] : undefined;
      if (x == null) x = (f.def != null ? f.def : "");
      if (f.type === "json" && typeof x === "object") x = JSON.stringify(x, null, 2);
      v[f.k] = x;
    });
    return v;
  }
  async function cfgSave(kind, v, id) {
    if (id) v.id = id;
    await api(P + "config/save", { body: { kind: kind, item: v } });
    toast("保存成功"); render();
  }
  async function cfgExtra(kind) {
    try {
      if (kind === "slo_alert_policy") {
        var a = await api(P + "sre/policy/alerts?limit=10");
        var ev = STATE.ctx.policyEval;
        return panel("策略评估与命中记录",
          "按燃尽率与预算剩余双条件评估全部 SLO；同一策略 + 同一 SLO 在冷却期内只告警一次 " +
            qm("命中 = 燃尽率 ≥ burn_threshold 或 (预算剩余 ≤ budget_remaining_below 且该阈值>0)\n去重组 key = policy_id | slo_id\n若 now − 上次告警时间 < cooldown_min×60 秒则跳过"),
          (ev ? cards([["检查 SLO", ev.slo_count, "个"], ["启用策略", ev.policy_count, "条"],
            ["条件命中", ev.matched, "次"], ["新告警", ev.triggered, "条"]]) : "") +
          table([["name", "告警"], ["severity", "级别"], ["reason", "命中原因"],
            ["ts", "时间", function (r) { return fmtTime(r.ts); }],
            ["status", "状态"]], a.alerts || []));
      }
      if (kind === "oncall_schedule") {
        var o = await api(P + "sre/oncall/current");
        var oc = o.oncall || {};
        return panel("当前值班（实时计算）",
          "轮转索引按起点与周期推算 " +
            qm("elapsed = now − anchor_ts\n索引 = floor(elapsed ÷ (rotation_days×86400)) mod 成员数\n班次号 = floor(elapsed ÷ (shift_hours×3600))"),
          cards([["主值班", (oc.primary || {}).current || "-", (oc.primary || {}).name || ""],
            ["备值班", (oc.backup || {}).current || "-", (oc.backup || {}).name || ""],
            ["轮值组", (oc.schedules || []).length, "组"]]) +
            table([["name", "排班组"], ["role", "角色"], ["current", "当前值班"],
              ["next", "下一位"], ["rotation_days", "周期(天)"], ["shift_no", "班次号"]],
              oc.schedules || []));
      }
      if (kind === "postmortem") {
        var st = await api(P + "sre/postmortem/stats");
        var s = st.stats || {};
        return panel("复盘治理指标",
          "覆盖率衡量复盘制度落地程度 " +
            qm("覆盖率 = 有关联事故编号的复盘数 ÷ 状态∈{已恢复,已关闭} 的事故数 × 100%\n改进完成率 = status=已完成 的改进项 ÷ 全部改进项 × 100%"),
          cards([["复盘覆盖率", s.coverage_rate + "%", "已恢复事故 " + s.closed_incidents + " 起"],
            ["复盘数", s.postmortems, "份"], ["改进项", s.action_items, "项"],
            ["改进完成率", s.action_done_rate + "%", s.action_done + " 项完成"]]));
      }
      if (kind === "sre_config") {
        return panel("参数生效范围",
          "本页为全局单例（只能编辑、不能删除），保存后以下计算立即采用新阈值 " +
            qm("影响范围：\n· SLO 状态：剩余预算 < risk_high 高风险 / < risk_mid 中风险\n· 燃尽预警：≥ burn_urgent 紧急 / ≥ burn_high 高危\n· SLO 默认统计窗口 default_window_days\n· DORA 四项评级基准\n· MTTR 评级基准"),
          '<div class="tree">' + [
            ["SLO 状态判定", "按可配置的风险线划分 预算耗尽 / 高风险 / 中风险 / 健康"],
            ["燃尽预警", "紧急与高危两档阈值均可配置"],
            ["DORA 评级", "部署频率、前置时长、变更失败率、MTTR 四项基准"],
            ["数据源", "SLO 实测来自指标样本；DORA 来自部署与变更记录"]
          ].map(function (x) {
            return '<div class="tbox"><b>' + esc(x[0]) + '</b><div class="muted">' + esc(x[1]) + "</div></div>";
          }).join("") + "</div>");
      }
      if (kind === "deployment") {
        var dr = await api(P + "sre/dora?window=90");
        var dd = dr.dora || {};
        return panel("DORA 实时联动",
          "本表每次增删改都会改变部署频率、前置时长与变更失败率 " +
            qm("部署频率(次/周) = 窗口内部署数 ÷ 窗口天数 × 7\n前置时长(小时) = 均值(lead_time_min) ÷ 60\n变更失败率 = failed 的部署数 ÷ 总部署数 × 100%"),
          cards([["部署频率", dd.deployment_frequency_per_week, "次/周"],
            ["前置时长", dd.lead_time_hours, "小时"],
            ["变更失败率", dd.change_failure_rate + "%", ""],
            ["前置时长评级", dd.ratings ? dd.ratings.lead_time : "-", "Elite/High/Medium"]]));
      }
    } catch (ex) {
      return panel("扩展信息", "", '<div class="empty">' + esc(ex.message || ex) + "</div>");
    }
    return "";
  }

  async function renderConfigPage(el, fixedKind) {
    var cat = await configCatalog();
    var kinds = cat.types || [];
    if (!kinds.length) { el.innerHTML = '<div class="empty">未获取到配置目录</div>'; return; }
    var kind = fixedKind || STATE.ctx.cfgKind || "sys_config";
    if (!kinds.some(function (t) { return t.kind === kind; })) kind = kinds[0].kind;
    STATE.ctx.cfgKind = kind;
    var meta = kinds.filter(function (t) { return t.kind === kind; })[0];
    var q = STATE.ctx.cfgQ || "";
    var d = await api(P + "config/list?kind=" + encodeURIComponent(kind) +
      "&q=" + encodeURIComponent(q));
    var rows = d.items || [];
    STATE.rows = rows;

    var selector = "";
    if (!fixedKind) {
      var groups = {};
      kinds.forEach(function (t) { (groups[t.group] = groups[t.group] || []).push(t); });
      selector = '<label class="f" style="min-width:250px">配置对象 <select id="cfgKindSel">' +
        Object.keys(groups).map(function (g) {
          return '<optgroup label="' + esc(g) + '">' + groups[g].map(function (t) {
            return '<option value="' + esc(t.kind) + '"' + (t.kind === kind ? " selected" : "") +
              '>' + esc(t.title) + "</option>";
          }).join("") + "</optgroup>";
        }).join("") + "</select></label>";
    }
    var cols = meta.columns.map(function (c) {
      var k = c[0], typ = c[2];
      if (typ === "bool") return [k, c[1], function (r) { return badge(r[k] ? "启用" : "停用"); }];
      return [k, c[1], function (r) {
        var v = r[k];
        if (v == null) return "";
        if (typeof v === "object") v = JSON.stringify(v);
        return esc(short(String(v), 36));
      }];
    });
    var acts = [{ label: "编辑", act: "edit" }, { label: "历史", act: "version" }];
    if (meta.toggle) acts.push({ label: "启停", act: "toggle" });
    if (!meta.singleton) acts.push({ label: "删除", act: "del", red: true });
    if (!meta.singleton) acts.push({ label: "存模板", act: "tpl-save" });

    var tools = '<input id="cfgQ" placeholder="搜索…" value="' + esc(q) + '" style="width:140px">' +
      '<button class="btn ghost" data-act="search">搜索</button>' +
      (meta.singleton ? "" : '<button class="btn" data-act="create">＋ 新建</button>') +
      '<button class="btn ghost" data-act="tpl">模板</button>' +
      '<button class="btn ghost" data-act="export">导出</button>' +
      '<button class="btn ghost" data-act="import">导入</button>' +
      '<button class="btn ghost" data-act="reload">刷新</button>';
    if (kind === "slo_alert_policy") {
      tools += '<button class="btn ghost" data-act="evaluate">▶ 立即评估</button>';
    }
    var html = cards([["配置对象", d.total, "条"], ["启用中", d.enabled, "条"],
      ["可配置字段", meta.fields.length, "个"]]) +
      '<div class="panel"><h2>' + esc(meta.title) +
        qm("配置中心的每条记录都支持新建、编辑、删除与启停；修改后写入平台数据库并立即生效。") +
        '</h2><p class="hint">' + esc(meta.desc) + "</p>" +
      '<div class="row">' + selector + tools + "</div>" +
      table(cols, rows, { actions: acts }) + "</div>" +
      await cfgExtra(kind);
    el.innerHTML = html;

    var kindSel = el.querySelector("#cfgKindSel");
    if (kindSel) kindSel.onchange = function () {
      STATE.ctx.cfgKind = kindSel.value; STATE.ctx.cfgQ = ""; render();
    };
    var qEl = el.querySelector("#cfgQ");
    if (qEl) qEl.onkeydown = function (e) {
      if (e.key === "Enter") { STATE.ctx.cfgQ = qEl.value; render(); }
    };
    bindActs(el, {
      search: function () { STATE.ctx.cfgQ = qEl ? qEl.value : ""; render(); },
      reload: function () { STATE.cache.configCatalog = null; render(); },
      create: function () {
        openForm("新建 · " + meta.title, cfgFormFields(meta, false),
          cfgFormValues(meta, null), function (v) { return cfgSave(kind, v, null); });
      },
      edit: function (ds) {
        var r = rows[Number(ds.i)];
        openForm("编辑 · " + meta.title, cfgFormFields(meta, true),
          cfgFormValues(meta, r), function (v) { return cfgSave(kind, v, r.id); });
      },
      toggle: async function (ds) {
        await api(P + "config/toggle", { body: { kind: kind, id: rows[Number(ds.i)].id } });
        toast("已切换状态"); render();
      },
      del: async function (ds) {
        var r = rows[Number(ds.i)];
        if (!(await confirmModal("删除", "确认删除「" + (r.name || r.key || r.id) + "」？", true))) return;
        await api(P + "config/delete", { body: { kind: kind, id: r.id } });
        toast("已删除"); render();
      },
      evaluate: async function () {
        var r = await api(P + "sre/policy/evaluate", { body: {} });
        STATE.ctx.policyEval = r;
        toast("评估完成：命中 " + r.matched + " 次 / 新告警 " + r.triggered + " 条");
        render();
      },
      /* ---------- T3.3：版本历史 / 模板 / 导入导出 ---------- */
      version: async function (ds) {
        var r = rows[Number(ds.i)];
        var eid = r.id || "";
        var vs = (await api(P + "config/versions?kind=" + encodeURIComponent(kind) +
          "&id=" + encodeURIComponent(eid))).versions || [];
        if (!vs.length) { toast("该对象暂无历史版本（编辑一次后开始记录）"); return; }
        var html = '<p class="hint">保存前自动快照，每对象保留最近 20 版；可对比相邻版本或回滚。</p>' +
          vs.map(function (v, i) {
            return '<div style="display:flex;gap:8px;align-items:center;padding:6px 0;' +
              'border-bottom:1px solid var(--line)"><b>v' + (vs.length - i) + "</b>" +
              '<span class="muted" style="flex:1">' + esc(v.ts) + " · " + esc(v.by) + "</span>" +
              (i === vs.length - 1 ? "" :
                '<button class="btn ghost" data-act="vdiff" data-a="' + esc(v.id) +
                '" data-b="' + esc(vs[i + 1].id) + '">对比下一版</button>') +
              '<button class="btn ghost" data-act="vroll" data-a="' + esc(v.id) + '">回滚到此</button></div>';
          }).join("") + '<div id="vdiffOut"></div>';
        openInfo("版本历史 · " + (r.name || r.key || eid || meta.title), html);
        bindModalActs({
          vdiff: async function (d) {
            var dd = await api(P + "config/diff?kind=" + encodeURIComponent(kind) +
              "&id=" + encodeURIComponent(eid) + "&a=" + encodeURIComponent(d.b) +
              "&b=" + encodeURIComponent(d.a));
            $("vdiffOut").innerHTML = (dd.diffs || []).length ?
              table([["field", "字段"], ["from", "旧值"], ["to", "新值"]],
                (dd.diffs || []).map(function (x) {
                  return { field: x.field, from: short(JSON.stringify(x.from), 48),
                    to: short(JSON.stringify(x.to), 48) };
                })) : '<div class="empty">两版内容一致，无差异字段。</div>';
          },
          vroll: async function (d) {
            if (!(await confirmModal("回滚", "确认回滚到所选版本？当前内容会先自动存为新版本。", true, "确认回滚"))) return;
            await api(P + "config/rollback", { body: { kind: kind, version: d.a } });
            toast("已回滚"); closeModal(); render();
          }
        });
      },
      "tpl-save": function (ds) {
        var r = rows[Number(ds.i)];
        var snap = {};
        meta.fields.forEach(function (f) { snap[f.k] = r[f.k]; });
        openForm("存为模板 · " + meta.title,
          [{ k: "name", title: "模板名称", req: 1, full: 1 },
           { k: "desc", title: "备注（可选）", full: 1 }], {}, async function (v) {
            await api(P + "config/template/save",
              { body: { kind: kind, name: v.name, item: snap } });
            toast("模板已保存");
          });
      },
      tpl: async function () {
        var tps = (await api(P + "config/templates?kind=" +
          encodeURIComponent(kind))).templates || [];
        var html = tps.length ?
          '<p class="hint">从模板快速新建：选中模板后进入预填表单，可再修改。</p>' +
          tps.map(function (t) {
            return '<div style="display:flex;gap:8px;align-items:center;padding:6px 0;' +
              'border-bottom:1px solid var(--line)"><b>' + esc(t.name) + "</b>" +
              '<span class="muted" style="flex:1">' +
              esc(short(JSON.stringify(t.tpl), 64)) + "</span>" +
              '<button class="btn ghost" data-act="tpl-apply" data-a="' + esc(t.name) +
                '">用此新建</button>' +
              '<button class="btn ghost" data-act="tpl-del" data-a="' + esc(t.name) +
                '" style="color:#d94b3d">删除</button></div>';
          }).join("") :
          '<div class="empty">暂无模板；在配置列表行「存模板」即可创建。</div>';
        openInfo("配置模板 · " + meta.title, html);
        bindModalActs({
          "tpl-apply": async function (d) {
            var t = tps.filter(function (x) { return x.name === d.a; })[0] || {};
            closeModal();
            openForm("从模板新建 · " + meta.title + "（" + d.a + "）",
              cfgFormFields(meta, false), cfgFormValues(meta, t.tpl || {}),
              function (v) { return cfgSave(kind, v, null); });
          },
          "tpl-del": async function (d) {
            if (!(await confirmModal("删除模板", "确认删除模板「" + d.a + "」？", true))) return;
            await api(P + "config/template/delete", { body: { kind: kind, name: d.a } });
            toast("模板已删除"); closeModal(); render();
          }
        });
      },
      export: async function () {
        var data = await api(P + "config/export?kind=" + encodeURIComponent(kind));
        var blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
        var a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "config-" + kind + "-" + new Date().toISOString().slice(0, 10) + ".json";
        a.click();
        URL.revokeObjectURL(a.href);
        toast("已导出 " + kind);
      },
      import: function () {
        openForm("导入配置 · " + meta.title,
          [{ k: "payload", title: "配置 JSON（粘贴「导出」生成的文件内容）",
             type: "textarea", full: 1, req: 1,
             help: "同主键对象会被覆盖；逐项校验，失败项跳过并汇总提示" }], {},
          async function (v) {
            var data;
            try { data = JSON.parse(v.payload); }
            catch (ex) { throw new Error("JSON 解析失败：" + ex.message); }
            var r = await api(P + "config/import", { body: data });
            var errs = r.errors || [];
            toast("导入完成：" + Object.keys(r.imported || {}).length + " 类成功" +
              (errs.length ? "，" + errs.length + " 项失败" : ""));
            if (errs.length) console.warn("导入失败项：", errs);
            render();
          });
      }
    });
  }
  Object.keys(CONFIG_TAB_KIND).forEach(function (tab) {
    R[tab] = function (el) { return renderConfigPage(el, CONFIG_TAB_KIND[tab]); };
  });
  R["config-center"] = function (el) { return renderConfigPage(el, null); };

  R["log-query"] = async function (el) {
    var st = STATE.ctx.logQuery || { q: "", level: "", system: "", limit: "60", since: "" };
    var d = await api(P + "log/query?q=" + encodeURIComponent(st.q) +
      "&level=" + encodeURIComponent(st.level) + "&system=" + encodeURIComponent(st.system) +
      "&limit=" + st.limit + (st.since ? "&since=" + st.since : ""));
    var stats = (await api(P + "log/stats")).stats;
    var maxBar = Math.max.apply(null, [1].concat(d.histogram.map(function (x) { return x.total; })));
    el.innerHTML = cards([["近 24h 日志", stats.total.toLocaleString(), "条真实日志"],
      ["ERROR/FATAL", stats.errors, "需关注"], ["采集源", stats.active_sources + "/" + stats.sources, "启用/总数"],
      ["增量批次", stats.batches, "累计 " + stats.ingested + " 条"], ["当前命中", d.total, "条"]]) +
      panel("结构化日志检索", "语法：<code>level:ERROR</code>　<code>http_status>=500</code>　<code>err_code:ETIMEOUT</code>　" +
        "<code>duration_ms>1000</code>　裸词全文　<code>-WARN</code> 取反　<code>OR</code> 或条件。字段包含 fields 中的结构化键。",
        '<div class="row"><input type="text" id="lq" value="' + esc(st.q) + '" placeholder="level:ERROR duration_ms>1000 超时" style="flex:1;min-width:260px">' +
        '<select id="lLevel"><option value="">全部级别</option>' + ["INFO", "WARN", "ERROR", "DEBUG", "FATAL"].map(function (x) {
          return '<option' + (st.level === x ? " selected" : "") + ">" + x + "</option>";
        }).join("") + "</select>" +
        '<input type="text" id="lSys" value="' + esc(st.system) + '" placeholder="系统名" style="width:150px">' +
        '<select id="lSince"><option value="">近 24 小时</option><option value="1">近 1 小时</option>' +
        '<option value="6">近 6 小时</option><option value="72">近 3 天</option></select>' +
        '<button class="btn" data-act="search">🔍 检索</button></div>' +
        '<div class="facet">' + ["level:ERROR", "err_code:ETIMEOUT", "http_status>=500",
          "duration_ms>2000", "level:FATAL", "err_code:DB_CONN_RESET", "level:WARN pool_usage"].map(function (q) {
            return '<span class="f" data-act="quick" data-q="' + esc(q) + '">' + esc(q) + "</span>";
          }).join("") + "</div>" +
        '<div class="dt-scroll"><table class="dt-tbl"><thead><tr>' +
        '<th>时间桶</th><th>日志数</th><th>ERROR</th></tr></thead><tbody>' +
        (d.histogram.length ? d.histogram.map(function (b) {
          return "<tr><td>" + esc(b.time) + "</td><td>" + esc(b.total) + "</td><td>" +
            esc(b.ERROR) + "</td></tr>";
        }).join("") : "<tr><td colspan='3'>无时间分布</td></tr>") +
        "</tbody></table></div>" +
        '<div class="dt-note">按小时分布明细；汇总类柱状图已统一收拢到报表中心。</div>') +
      panel("字段聚合", "点击字段值可追加到查询条件。",
        Object.keys(d.facets).map(function (f) {
          return "<h3>" + esc(f) + '</h3><div class="facet">' + (d.facets[f] || []).map(function (x) {
            return '<span class="f" data-act="facet" data-q="' + esc(f + ":" + x.value) + '">' +
              esc(x.value) + " <b>" + x.count + "</b></span>";
          }).join("") + "</div>";
        }).join("")) +
      panel("日志明细（" + d.total + " 条命中，显示前 " + d.rows.length + " 条）", "",
        table([["time", "时间", function (r) { return '<span class="mono">' + esc(r.time) + "</span>"; }],
          ["level", "级别", function (r) { return badge(r.level); }], ["system", "系统"],
          ["service", "服务"], ["host", "主机"],
          ["message", "内容", function (r) { return '<span class="mono">' + esc(short(r.message, 90)) + "</span>"; }],
          ["http_status", "状态码", function (r) { return (r.fields || {}).http_status; }],
          ["duration_ms", "耗时", function (r) { return (r.fields || {}).duration_ms; }],
          ["err_code", "错误码", function (r) { return (r.fields || {}).err_code; }],
          ["trace_id", "TraceID", function (r) { return '<span class="mono">' + esc(r.trace_id) + "</span>"; }]], d.rows));
    if (st.since) $("lSince").value = String(Math.round((Date.now() / 1000 - st.since) / 3600));
    bindActs(el, {
      search: function () { doSearch($("lq").value, $("lLevel").value, $("lSys").value, $("lSince").value); },
      quick: function (ds) { doSearch(ds.q, "", "", ""); },
      facet: function (ds) { doSearch((st.q ? st.q + " " : "") + ds.q, st.level, st.system, ""); }
    });
    function doSearch(q, level, system, hours) {
      STATE.ctx.logQuery = { q: q, level: level, system: system, limit: "60",
        since: hours ? String(Date.now() / 1000 - Number(hours) * 3600) : "" };
      render();
    }
  };

  R["metric-catalog"] = async function (el) {
    var d = await api(P + "metric/tree");
    var s = d.stats;
    el.innerHTML = cards([["指标定义", s.defs, "个"], ["指标域", s.domains, "个"],
      ["黄金指标", s.golden, "个"], ["监控对象实例", s.objects, "个"],
      ["时序样本", (d.sample_count || 0).toLocaleString(), "点"]]) +
      panel("指标体系建设（以监控对象实例为主）",
        "每套业务系统及其主机/数据库/应用模块都是独立监控对象实例，按 L1 指标域 → L2 分类 → L3 指标定义绑定到实例，逐小时落库真实时序样本。",
        Object.keys(d.tree).map(function (dom) {
          return '<div class="tbox" style="margin-bottom:9px"><b>' + esc(dom) + "</b>" +
            Object.keys(d.tree[dom]).map(function (cat) {
              return '<div style="margin:7px 0 2px;color:#43544b">' + esc(cat) + "：</div><div class=\"tags\">" +
                d.tree[dom][cat].map(function (m) {
                  return '<span class="tag"' + (m.golden ? ' style="border-color:#009B4D;font-weight:700"' : "") +
                    ' title="' + esc(m.desc) + '">' + esc(m.name) + " (" + esc(m.unit) + ")" +
                    (m.golden ? " ★" : "") + "</span>";
                }).join("") + "</div>";
            }).join("") + "</div>";
        }).join("")) +
      panel("黄金交易指标", "业务系统的核心 SLO 指标，异常检测与健康度评分优先使用。",
        table([["name", "指标"], ["domain", "指标域"], ["category", "分类"], ["unit", "单位"],
          ["mtype", "类型"], ["warn", "预警阈值"], ["desc", "定义"]], d.golden)) +
      panel("监控对象实例", "来自 65 套真实业务系统 + CMDB 中的主机 / 数据库 / 应用模块配置项。",
        '<div class="row"><span class="muted">实例类型：</span>' +
        Object.keys(d.kinds).map(function (k) { return '<span class="tag">' + esc(k) + " × " + d.kinds[k] + "</span>"; }).join("") +
        "</div><h3>业务系统实例（前 30）</h3>" +
        table([["name", "对象实例"], ["kind", "类型"], ["dept", "部门"], ["owner", "负责人"],
          ["status", "状态", function (r) { return badge(r.status); }],
          ["metrics", "绑定指标", function (r) { return (r.metrics || []).length + " 个"; }],
          ["health", "健康度", function (r) { return Number(r.health || 1).toFixed(2); }],
          ["ci_id", "CMDB 关联", function (r) { return r.ci_id ? '<span class="tag">已关联</span>' : "-"; }]],
          d.objects.filter(function (o) { return o.kind === "biz_system"; }).slice(0, 30)));
  };

  R["metric-query"] = async function (el) {
    var objs = STATE.cache.objects || (await api(P + "metric/objects?limit=500")).objects;
    var defs = STATE.cache.defs || (await api(P + "metric/tree")).defs;
    STATE.cache.objects = objs; STATE.cache.defs = defs;
    var c = STATE.ctx.mq || { object_id: (objs[0] || {}).id, metric_key: "", hours: "24" };
    var d = await api(P + "metric/query?object_id=" + encodeURIComponent(c.object_id) +
      "&metric_key=" + encodeURIComponent(c.metric_key) + "&hours=" + c.hours);
    el.innerHTML = cards([["返回序列", d.total, "条"], ["数据点", d.points, "个"],
      ["时间范围", c.hours + "h", "逐小时"], ["对象", (objs.find(function (o) { return o.id === c.object_id; }) || {}).name || "-", ""]]) +
      panel("指标查询", "以监控对象实例为查询主体，返回每个绑定指标的逐小时真实时序与统计（min/max/avg/P95/环比）。",
        '<div class="row"><label class="f">监控对象<select id="mqObj">' +
        objs.map(function (o) {
          return '<option value="' + esc(o.id) + '"' + (o.id === c.object_id ? " selected" : "") + ">" +
            esc(o.name) + " · " + esc(o.kind) + "</option>";
        }).join("") + "</select></label>" +
        '<label class="f">指标<select id="mqMetric"><option value="">全部绑定指标</option>' +
        defs.map(function (m) {
          return '<option value="' + esc(m.code) + '"' + (m.code === c.metric_key ? " selected" : "") + ">" +
            esc(m.name) + (m.golden ? " ★" : "") + "</option>";
        }).join("") + "</select></label>" +
        '<label class="f">时间范围<select id="mqHours"><option value="6">近 6 小时</option>' +
        '<option value="24">近 24 小时</option><option value="72">近 3 天</option></select></label>' +
        '<button class="btn" data-act="query">查询</button></div>') +
      panel("趋势曲线", "基于 ext_metric_samples 真实落库样本绘制。", lineCharts(d.series.slice(0, 6))) +
      panel("序列统计", "",
        table([["object", "对象"], ["metric", "指标"], ["unit", "单位"],
          ["golden", "黄金", function (r) { return r.golden ? '<span class="tag">★</span>' : "-"; }],
          ["avg", "均值", function (r) { return r.stats.avg; }],
          ["p95", "P95", function (r) { return r.stats.p95; }],
          ["max", "最大", function (r) { return r.stats.max; }],
          ["latest", "最新", function (r) { return r.stats.latest; }],
          ["change", "环比", function (r) {
            var v = r.stats.change;
            return '<span style="color:' + (v > 0 ? "#d94b3d" : "#009B4D") + '">' + (v > 0 ? "+" : "") + v + "%</span>";
          }], ["count", "点数", function (r) { return r.stats.count; }]], d.series));
    $("mqHours").value = c.hours;
    bindActs(el, { query: function () {
      STATE.ctx.mq = { object_id: $("mqObj").value, metric_key: $("mqMetric").value, hours: $("mqHours").value };
      render();
    } });
  };
  function lineCharts(series) {
    if (!series.length) return '<div class="empty">该对象暂无指标样本</div>';
    return '<div class="grid2">' + series.map(function (s) {
      var vals = s.points.map(function (p) { return Number(p.value); });
      var mx = Math.max.apply(null, vals.concat([1])), mn = Math.min.apply(null, vals.concat([0]));
      var W = 420, H = 120, pad = 8;
      var pts = vals.map(function (v, i) {
        var x = pad + (vals.length <= 1 ? 0 : i * (W - pad * 2) / (vals.length - 1));
        var y = H - pad - (v - mn) / (mx - mn || 1) * (H - pad * 2);
        return x.toFixed(1) + "," + y.toFixed(1);
      }).join(" ");
      return '<div class="tbox"><b>' + esc(s.metric) + '</b> <span class="muted">' + esc(s.object) +
        " · " + esc(s.unit) + "</span>" +
        '<svg class="linechart" viewBox="0 0 ' + W + ' ' + H + '" height="120" preserveAspectRatio="none">' +
        '<polyline fill="none" stroke="#009B4D" stroke-width="2" points="' + pts + '"/></svg>' +
        '<div class="muted">最新 ' + s.stats.latest + " " + esc(s.unit) +
        "　均值 " + s.stats.avg + "　P95 " + s.stats.p95 + "</div></div>";
    }).join("") + "</div>";
  }

  R["metric-analysis"] = async function (el) {
    var c = STATE.ctx.ma || { mode: "overview", metric_key: "txn_latency_p95" };
    var qs = "mode=" + c.mode + "&hours=24";
    if (c.metric_key) qs += "&metric_key=" + encodeURIComponent(c.metric_key);
    if (c.metric_a) qs += "&metric_a=" + encodeURIComponent(c.metric_a);
    if (c.metric_b) qs += "&metric_b=" + encodeURIComponent(c.metric_b);
    var d = await api(P + "metric/analysis?" + qs);
    var body = "";
    if (c.mode === "overview") {
      body = cards([["序列", d.stats.series, "条"], ["数据点", d.stats.points, "个"],
        ["对象", d.stats.objects, "个"], ["黄金序列", d.stats.golden_series, "条"],
        ["平均环比", d.stats.avg_change + "%", ""]]) +
        "<h3>指标域分布</h3>" + table([["name", "指标域"], ["count", "序列数"]], d.domains) +
        "<h3>黄金指标最新值</h3>" + table([["object", "对象"], ["metric", "指标"],
          ["value", "最新值"], ["unit", "单位"], ["change", "环比", function (r) { return r.change + "%"; }]],
          d.golden_latest);
    } else if (c.mode === "anomaly") {
      body = '<p class="hint">3-sigma 异常检测（|x-μ| &gt; 2.2σ），扫描 ' + d.scanned + " 条序列，发现 " +
        d.total + " 条异常。</p>" + table([["object", "对象"], ["metric", "指标"],
          ["mean", "均值"], ["sigma", "标准差"], ["count", "异常点"], ["max_sigma", "最大偏离(σ)"],
          ["spikes", "异常时刻", function (r) { return esc((r.spikes || []).map(function (x) {
            return x.time + " " + x.value; }).join("；")); }]], d.items);
    } else if (c.mode === "correlation") {
      body = '<p class="hint">' + esc(d.metric_a) + " 与 " + esc(d.metric_b) +
        " 的皮尔逊相关系数（按对象实例计算）。</p>" +
        table([["object", "对象"], ["coefficient", "相关系数"]], d.items);
    } else if (c.mode === "health") {
      body = table([["object", "对象"], ["score", "健康分", function (r) {
        return '<div style="display:flex;align-items:center;gap:7px"><div class="bar"><i class="' +
          (r.score < 75 ? "bad" : r.score < 90 ? "warn" : "") + '" style="width:' + r.score +
          '%"></i></div><span>' + r.score + "</span></div>";
      }], ["level", "等级", function (r) { return badge(r.level); }],
        ["violations", "阈值违规"], ["metrics", "指标数"]], d.items);
    } else {
      body = '<p class="hint">' + esc(d.metric_key) + " 按最新值降序 TOP " + d.items.length + "</p>" +
        table([["object", "对象"], ["metric", "指标"], ["value", "最新值"], ["avg", "均值"],
          ["max", "最大"], ["change", "环比", function (r) { return r.change + "%"; }],
          ["unit", "单位"]], d.items);
    }
    el.innerHTML = panel("指标分析", "支持总览 / TOP N / 3-sigma 异常检测 / 相关性 / 实例健康评分五种分析模式，全部基于真实时序样本。",
      '<div class="row"><label class="f">分析模式<select id="maMode">' +
      [["overview", "总览"], ["top", "TOP N 排行"], ["anomaly", "异常检测(3σ)"],
        ["correlation", "指标相关性"], ["health", "实例健康评分"]].map(function (x) {
        return '<option value="' + x[0] + '"' + (c.mode === x[0] ? " selected" : "") + ">" + x[1] + "</option>";
      }).join("") + "</select></label>" +
      '<label class="f">主指标<select id="maMetric">' +
      (STATE.cache.defs || []).map(function (m) {
        return '<option value="' + esc(m.code) + '"' + (c.metric_key === m.code ? " selected" : "") + ">" +
          esc(m.name) + "</option>";
      }).join("") + "</select></label>" +
      '<button class="btn" data-act="run">分析</button></div>') + panel("分析结果", "", body);
    if (!STATE.cache.defs) {
      api(P + "metric/tree").then(function (x) { STATE.cache.defs = x.defs; render(); }).catch(function () {});
    }
    bindActs(el, { run: function () {
      STATE.ctx.ma = { mode: $("maMode").value, metric_key: $("maMetric").value,
        metric_a: "txn_latency_p95", metric_b: "txn_error_rate" };
      render();
    } });
  };

  R["cmdb-impact"] = async function (el) {
    var objs = STATE.cache.objects || (await api(P + "metric/objects?limit=200")).objects;
    STATE.cache.objects = objs;
    var d = STATE.ctx.impact;
    var hist = await api(P + "impact/reports?limit=8");
    el.innerHTML = cards([["分析对象", d ? d.ci_name : "-", d ? d.change_type : "待分析"],
      ["风险评分", d ? d.risk : "-", d ? d.level : ""],
      ["受影响 CI", d ? d.stats.total : "-", "个"], ["业务系统", d ? d.stats.systems : "-", "套"],
      ["异常 CI", d ? d.stats.abnormal : "-", "个"]]) +
      panel("基于 CMDB 拓扑的变更影响面分析",
        "从变更配置项沿依赖/调用/运行关系反向 BFS，逐层计算受影响 CI、业务系统、部门与风险评分，并输出变更建议与关键传播链路。",
        '<div class="row"><label class="f">变更对象<select id="impObj">' +
        objs.map(function (o) { return '<option value="' + esc(o.name) + '">' + esc(o.name) + "</option>"; }).join("") +
        "</select></label><label class=\"f\">变更类型<select id=\"impType\">" +
        ["版本升级", "配置变更", "服务重启", "下线迁移", "扩容", "数据库变更"].map(function (x) {
          return "<option>" + x + "</option>";
        }).join("") + '</select></label><label class="f">分析深度<select id="impDepth">' +
        '<option value="1">1 跳</option><option value="2" selected>2 跳</option>' +
        '<option value="3">3 跳</option></select></label>' +
        '<button class="btn" data-act="run">▶ 分析影响面</button></div>' +
        '<div id="impResult">' + (d ? impactHtml(d) : '<div class="empty">选择变更对象后运行分析</div>') + "</div>") +
      panel("历史影响面报告", "变更评审可复用历史报告。",
        table([["name", "报告"], ["ci_name", "变更对象"], ["change_type", "类型"],
          ["risk", "风险", function (r) { return badge(r.level); }],
          ["created", "时间", function (r) { return fmtTime(r.created); }],
          ["summary", "结论", function (r) { return '<span class="muted">' + esc(short(r.summary, 56)) + "</span>"; }]],
          hist.reports));
    if (d) { $("impObj").value = d.ci_name; $("impType").value = d.change_type; $("impDepth").value = String(d.depth); }
    bindActs(el, { run: async function () {
      $("impResult").innerHTML = '<div class="loading">分析拓扑中…</div>';
      var r = await api(P + "impact", { body: { ci: $("impObj").value,
        change_type: $("impType").value, depth: Number($("impDepth").value) } });
      STATE.ctx.impact = r.report;
      $("impResult").innerHTML = impactHtml(r.report);
    } });
  };
  function impactHtml(d) {
    var h = '<div class="chain"><span class="n">' + esc(d.ci_name) + '</span><span class="a">→</span>' +
      '<span class="n">' + esc(d.change_type) + '</span><span class="a">→</span><span class="n">' +
      esc(d.level) + " " + d.risk + " 分</span></div>" +
      '<p class="hint">' + esc(d.summary || "") + "</p>" +
      "<h3>分层影响清单（" + d.stats.total + " 个 CI）</h3>" +
      table([["layer", "跳数"], ["name", "配置项"], ["model_key", "模型"], ["dept", "部门"],
        ["status", "状态", function (r) { return badge(r.status); }],
        ["health", "健康度"], ["via", "经由"], ["path", "链路", function (r) {
          return '<span class="muted">' + esc(short(r.path, 54)) + "</span>";
        }]], d.affected.slice(0, 60)) + "<h3>关键业务系统传播链路</h3>";
    (d.chains || []).forEach(function (c) {
      h += '<div class="chain">' + esc(c.path).split(" → ").map(function (n, i) {
        return (i ? '<span class="a">→</span>' : "") + '<span class="n">' + esc(n) + "</span>";
      }).join("") + '<span class="muted">' + c.layer + " 跳</span></div>";
    });
    h += "<h3>变更建议</h3><ul>" + (d.suggestions || []).map(function (s) {
      return "<li>" + esc(s) + "</li>";
    }).join("") + "</ul>";
    return h;
  }

  R["sys-console"] = async function (el) {
    var ov = await api(P + "sys/overview");
    var users = await api(P + "sys/users");
    var roles = await api(P + "sys/roles");
    var tenants = await api(P + "sys/tenants");
    var audits = await api(P + "sys/audits?limit=15");
    el.innerHTML = cards([["用户", ov.overview.users, "个"], ["角色", ov.overview.roles, "个"],
      ["租户", ov.overview.tenants, "个"], ["机构", ov.overview.orgs, "个"],
      ["系统参数", ov.overview.settings, "项"], ["审计记录", ov.overview.audits, "条"]]) +
      '<div class="panel"><h2>用户管理</h2><p class="hint">创建/编辑用户并即时同步 IAM；支持角色分配、机构归属、密码重置与删除保护。</p>' +
      '<div class="row"><button class="btn" data-act="newUser">＋ 新建用户</button></div>' +
      table([["username", "用户名"], ["tenant_name", "租户"], ["role_names", "角色"],
        ["org_name", "机构"], ["status", "状态", function (r) { return badge(r.status); }],
        ["email", "邮箱"]], users.users, { actions: [
          { label: "编辑", act: "editUser" }, { label: "重置密码", act: "resetUser" },
          { label: "删除", act: "delUser", red: true }] }) + "</div>" +
      '<div class="panel"><h2>角色与权限</h2><p class="hint">角色权限点可自由组合，保存后立即影响菜单可见性与接口鉴权；内置角色受删除保护。</p>' +
      '<div class="row"><button class="btn" data-act="newRole">＋ 新建角色</button>' +
      '<button class="btn ghost" data-act="permCatalog">查看权限点目录</button></div>' +
      table([["name", "角色"], ["perm_count", "权限点数"], ["users", "用户数"],
        ["desc", "类型"], ["perms", "权限", function (r) { return '<span class="muted">' +
          esc(short((r.perms || []).join(" "), 62)) + "</span>"; }]], roles.roles, { actions: [
            { label: "编辑", act: "editRole" }, { label: "删除", act: "delRole", red: true }] }) + "</div>" +
      '<div class="panel"><h2>租户管理</h2><p class="hint">租户隔离系统、告警、日志、指标与 CMDB 数据；总部租户不可删除。</p>' +
      '<div class="row"><button class="btn" data-act="newTenant">＋ 新建租户</button></div>' +
      table([["id", "编码"], ["name", "名称"], ["systems", "接入系统"], ["users", "用户数"],
        ["status", "状态", function (r) { return badge(r.status); }]], tenants.tenants, { actions: [
          { label: "删除", act: "delTenant", red: true }] }) + "</div>" +
      panel("最近操作审计", "写操作统一记录到审计表。",
        table([["time", "时间"], ["username", "操作人"], ["action", "动作"],
          ["module", "模块"], ["detail", "详情", function (r) { return esc(short(r.detail, 50)); }]], audits.audits));
    bindActs(el, {
      newUser: function () { openForm("新建用户", userForm(roles, tenants), {}, function (v) {
        return api(P + "sys/user", { body: v }).then(function (r) { toast(r.message); render(); });
      }); },
      editUser: function (ds) { var r = users.users[Number(ds.i)];
        openForm("编辑用户", userForm(roles, tenants), Object.assign({}, r, { id: r.username, password: "" }),
          function (v) { if (!v.password) delete v.password;
            return api(P + "sys/user", { body: v }).then(function (x) { toast(x.message); render(); }); }); },
      resetUser: async function (ds) {
        var r = await api(P + "sys/user/reset", { body: { username: users.users[Number(ds.i)].username } });
        toast(r.message);
      },
      delUser: async function (ds) {
        var u = users.users[Number(ds.i)].username;
        if (!(await confirmModal("删除", "确认删除用户 " + u + "？", true))) return;
        await api(P + "sys/user/delete", { body: { username: u } }); toast("已删除"); render();
      },
      newRole: function () { openForm("新建角色", roleForm(), {}, function (v) {
        return api(P + "sys/role", { body: v }).then(function () { toast("角色已创建"); render(); });
      }); },
      editRole: function (ds) { var r = roles.roles[Number(ds.i)];
        openForm("编辑角色", roleForm(r), { name: r.name, perms: (r.perms || []).join(", ") },
          function (v) { return api(P + "sys/role", { body: v }).then(function () { toast("已保存"); render(); }); }); },
      delRole: async function (ds) {
        var n = roles.roles[Number(ds.i)].name;
        if (!(await confirmModal("删除", "确认删除角色 " + n + "？", true))) return;
        try { await api(P + "sys/role/delete", { body: { name: n } }); toast("已删除"); render(); }
        catch (ex) { toast(ex.message, true); }
      },
      newTenant: function () { openForm("新建租户", [
        { k: "id", title: "租户编码" }, { k: "name", title: "租户名称" }], {}, function (v) {
        return api(P + "sys/tenant", { body: v }).then(function () { toast("已创建"); render(); });
      }); },
      delTenant: async function (ds) {
        var id = tenants.tenants[Number(ds.i)].id;
        if (!(await confirmModal("删除", "确认删除租户 " + id + "？", true))) return;
        try { await api(P + "sys/tenant/delete", { body: { id: id } }); toast("已删除"); render(); }
        catch (ex) { toast(ex.message, true); }
      },
      permCatalog: function () {
        openForm("权限点目录（只读）", [{ k: "catalog", title: "模块 → 权限点", type: "textarea", full: true,
          def: roles.catalog.map(function (m) {
            return m.module_title + "：" + m.perms.map(function (p) { return p.perm; }).join(", ");
          }).join("\n") }], {}, function () {});
      }
    });
    function userForm(rolesD, tenantsD) {
      return [{ k: "username", title: "用户名" }, { k: "password", title: "密码（留空不改）" },
        { k: "tenant", title: "租户", type: "select", options: tenantsD.tenants.map(function (t) {
          return [t.id, t.name]; }) },
        { k: "roles", title: "角色（逗号分隔）", full: true, def: "只读访客" },
        { k: "org", title: "机构编码", def: "ORG-001" }, { k: "email", title: "邮箱" },
        { k: "phone", title: "电话" }, { k: "status", title: "状态", type: "select",
          options: ["启用", "停用"] }];
    }
    function roleForm() {
      return [{ k: "name", title: "角色名称", full: true },
        { k: "perms", title: "权限点（逗号分隔，支持 alert:* 通配）", type: "textarea", full: true,
          help: "留空则保留原权限", def: "" }];
    }
  };

  R["sys-settings"] = async function (el) {
    var d = await api(P + "sys/settings");
    el.innerHTML = cards([["系统参数", d.settings.length, "项"], ["全部配置", d.all.length, "项"],
      ["配置分组", new Set(d.all.map(function (x) { return x.grp; })).size, "组"]]) +
      panel("系统参数配置", "登录安全、会话、审计保留、脱敏与自动派单等平台级参数；保存后立即写入配置中心。",
        '<div class="row end"><button class="btn" data-act="save">保存全部修改</button></div>' +
        '<div class="scroll"><table><thead><tr><th>参数键</th><th>值</th><th>类型</th><th>说明</th></tr></thead><tbody>' +
        d.settings.map(function (s, i) {
          return "<tr><td class=\"mono\">" + esc(s.key) + '</td><td><input type="text" data-set="' + i +
            '" value="' + esc(s.value) + '" style="width:180px"></td><td>' + esc(s.val_type) +
            "</td><td class=\"muted\">" + esc(s.desc) + "</td></tr>";
        }).join("") + "</tbody></table></div>") +
      panel("配置中心全量分组", "包含基础配置、数据流、功能开关、AI、CMDB、告警、日志与指标体系分组。",
        table([["grp", "分组"], ["key", "键"], ["value", "值", function (r) {
          return '<span class="mono">' + esc(r.secret ? "******" : short(r.value, 26)) + "</span>";
        }], ["desc", "说明"]], d.all));
    bindActs(el, { save: async function () {
      var items = d.settings.map(function (s, i) {
        var inp = el.querySelector('[data-set="' + i + '"]');
        return { key: s.key, value: inp ? inp.value : s.value, val_type: s.val_type, desc: s.desc };
      });
      var r = await api(P + "sys/settings", { body: { items: items } });
      toast("已保存 " + r.updated + " 项参数"); render();
    } });
  };

  /* ---------------- 系统治理：每个子菜单独立细化页面 ---------------- */
  function permChanged() {
    try {
      if (window.parent !== window) {
        window.parent.postMessage("perm-changed", "*");
        window.parent.sessionStorage.setItem("ops_perm_dirty", "1");
      }
    } catch (e) { /* 跨域时忽略，门户仍可点「同步权限」 */ }
  }
  // 汇总类条形排行已统一收拢到「报表中心 · 汇总图表中心」，此处输出等值明细表。
  function miniBars(rows, total) {
    if (!rows || !rows.length) return '<div class="empty">暂无数据</div>';
    return '<div class="dt-scroll"><table class="dt-tbl"><thead><tr><th>分类</th><th>数量</th>' +
      (total ? "<th>占比</th>" : "") + "</tr></thead><tbody>" +
      rows.map(function (x) {
        var v = Number(x.value) || 0;
        return "<tr><td>" + esc(x.name) + "</td><td>" + v + "</td>" +
          (total ? "<td>" + (v / total * 100).toFixed(1) + "%</td>" : "") + "</tr>";
      }).join("") + "</tbody></table></div>";
  }
  function barRow(name, value) {
    return "<tr><td>" + esc(name) + "</td><td>" + esc(value) + "</td></tr>";
  }

  /* 系统总览：门户联动画像 + 原有台账 */
  async function renderSysOverview(el) {
    var d = await api(P + "sys/admin/overview");
    var s = d.stat || {}, p = d.portal || {}, sc = (p.scope || {});
    el.innerHTML = cards([
      ["用户", s.users, "个账号"], ["角色", s.roles, "套权限"],
      ["数据权限", s.scopes, d.scope_enabled + " 条启用"], ["在线会话", s.sessions, "个有效"],
      ["功能权限", s.perms, "个权限点"], ["审计留痕", s.audits, "条记录"]]) +
      panel("门户联动状态", "功能权限控制侧边栏与接口鉴权，数据权限控制可见部门/系统范围；修改后门户即时生效。" +
        qm("系统管理 → 门户联动链路：① 保存角色/用户/权限写入 IAM；② /api/me 重新计算 visible_menu 与 data_scope_for；③ 门户重绘侧边栏、顶栏数据范围、快捷入口与工作台统计口径；④ 分析报表页显示当前数据范围。"),
        '<div class="link-grid">' + (d.checked || []).map(function (x) {
          var warn = x.status === "默认全量";
          return '<div class="link-card' + (warn ? " warn" : "") + '"><b>' + esc(x.name) +
            '</b><p>' + esc(x.detail) + '</p><div class="st">' + esc(x.status) + "</div></div>";
        }).join("") + "</div>" +
        '<div class="row"><button class="btn ghost" data-act="syncPortal">刷新门户权限</button>' +
        '<span class="spacer"></span><span class="muted">' + esc(d.note || "") + "</span></div>") +
      panel("当前账号生效画像", "来自 IAM 门户上下文，与顶栏、工作台、报表页完全同源。",
        table([["k", "项目"], ["v", "当前值"]], [
          { k: "登录用户", v: esc(p.username || "-") },
          { k: "所属租户", v: esc(p.tenant_name || "-") },
          { k: "角色", v: esc((p.roles || []).join("、") || "-") },
          { k: "数据范围", v: esc(sc.label || "全部数据") + "（" + esc(sc.source || "默认规则") + "）" },
          { k: "可见菜单", v: (p.menu_modules || 0) + " 个主菜单 / " + (p.menu_subs || 0) + " 个子菜单" },
          { k: "权限点", v: (p.perm_total || 0) + " 项" + (p.is_admin ? "（超级管理员）" : "") },
          { k: "快捷入口", v: esc((p.quick || []).map(function (x) { return x.title; }).join("、") || "-") }
        ]));
    bindActs(el, { syncPortal: function () { permChanged(); toast("已通知门户刷新权限"); } });
  }
  var _sysConsoleLegacy = R["sys-console"];
  R["sys-console"] = async function (el) {
    el.innerHTML = "";
    var top = document.createElement("div"), body = document.createElement("div");
    el.appendChild(top); el.appendChild(body);
    await renderSysOverview(top);
    await _sysConsoleLegacy(body);
  };

  /* 用户管理 */
  R["sys-users"] = async function (el) {
    var d = await api(P + "sys/users"), rd = await api(P + "sys/roles"),
      td = await api(P + "sys/tenants");
    var rows = d.users || [];
    var uform = function () {
      return [
        { k: "username", title: "用户名" }, { k: "password", title: "密码（留空不改）" },
        { k: "tenant", title: "租户", type: "select", options: td.tenants.map(function (t) {
          return [t.id, t.name]; }) },
        { k: "roles", title: "角色（逗号分隔）", full: true, def: "只读访客",
          help: "可选：" + rd.roles.map(function (r) { return r.name; }).join(" / ") },
        { k: "org", title: "机构编码" }, { k: "email", title: "邮箱" },
        { k: "phone", title: "电话" },
        { k: "status", title: "状态", type: "select", options: ["启用", "停用"] }];
    };
    el.innerHTML = cards([
      ["用户总数", rows.length, "个账号"],
      ["启用中", rows.filter(function (x) { return x.status === "启用"; }).length, "个"],
      ["角色数", rd.roles.length, "套"],
      ["租户数", td.tenants.length, "个"]]) +
      panel("用户台账", "用户创建后立即写入 IAM 并驱动门户菜单；支持角色分配、机构归属、密码重置与删除保护。" +
        qm("功能权限 = 用户所属角色的权限点集合，决定可见菜单与接口鉴权；数据权限 = 用户级/角色级策略，决定可见部门与系统范围。二者独立配置，用户级数据策略优先于角色级。"),
        '<div class="row"><button class="btn" data-act="create">＋ 新建用户</button>' +
        '<button class="btn ghost" data-act="reload">刷新</button></div>' +
        table([["username", "用户名"], ["tenant_name", "租户"], ["role_names", "角色"],
          ["org_name", "机构"], ["status", "状态", function (r) { return badge(r.status); }],
          ["email", "邮箱"], ["last_login", "最近登录"]], rows,
          { actions: [{ label: "编辑", act: "edit" }, { label: "重置密码", act: "reset" },
            { label: "删除", act: "del", red: true }] }));
    bindActs(el, {
      create: function () { openForm("新建用户", uform(), {}, function (v) {
        return api(P + "sys/user", { body: v }).then(function (r) {
          permChanged(); toast(r.message); render(); }); }); },
      edit: function (ds) { var r = rows[Number(ds.i)];
        openForm("编辑用户 · " + r.username, uform(),
          Object.assign({}, r, { id: r.username, password: "", roles: r.role_names }),
          function (v) { v.id = r.username;
            return api(P + "sys/user", { body: v }).then(function (x) {
              permChanged(); toast(x.message); render(); }); }); },
      reset: async function (ds) { var r = await api(P + "sys/user/reset",
        { body: { username: rows[Number(ds.i)].username } }); toast(r.message); render(); },
      del: async function (ds) {         var u = rows[Number(ds.i)].username;
        if (!(await confirmModal("删除", "确认删除用户 " + u + "？", true))) return;
        try { await api(P + "sys/user/delete", { body: { username: u } });
          permChanged(); toast("已删除"); render(); } catch (ex) { toast(ex.message, true); } },
      reload: function () { render(); }
    });
  };

  /* 角色管理 */
  R["sys-roles"] = async function (el) {
    var d = await api(P + "sys/roles"), rows = d.roles || [];
    el.innerHTML = cards([
      ["角色总数", rows.length, "套"],
      ["内置角色", rows.filter(function (x) { return x.builtin; }).length, "套受保护"],
      ["权限点", (d.catalog || []).reduce(function (a, g) {
        return a + (g.perms || []).length; }, 0), "个"],
      ["关联用户", rows.reduce(function (a, r) { return a + (r.users || 0); }, 0), "人次"]]) +
      panel("角色台账", "角色是功能权限的载体；勾选式矩阵配置请前往「功能权限」页。" +
        qm("内置角色随版本升级自动补齐新增权限点，但不会覆盖手工额外授予的权限；超级管理员固定为 * 全权限且不可修改。"),
        '<div class="row"><button class="btn" data-act="create">＋ 新建角色</button>' +
        '<button class="btn ghost" data-act="matrix">配置功能权限矩阵</button>' +
        '<button class="btn ghost" data-act="scope">配置数据权限</button></div>' +
        table([["name", "角色"], ["desc", "类型"], ["perm_count", "权限点数"],
          ["users", "关联用户"], ["perms", "权限点", function (r) {
            return '<span class="muted">' + esc(short((r.perms || []).join(" "), 56)) + "</span>"; }]], rows,
          { actions: [{ label: "编辑", act: "edit" }, { label: "权限矩阵", act: "perm" },
            { label: "删除", act: "del", red: true }] }));
    function goto(tab) { STATE.tab = tab; history.replaceState(null, "", tabUrl(tab));
      renderNav(); render(); }
    bindActs(el, {
      create: function () { openForm("新建角色", [
        { k: "name", title: "角色名称", full: true },
        { k: "perms", title: "权限点（逗号分隔，支持 alert:* 通配）", type: "textarea",
          full: true, def: "" }], {}, function (v) {
          return api(P + "sys/role", { body: v }).then(function () {
            permChanged(); toast("角色已创建"); render(); }); }); },
      edit: function (ds) { var r = rows[Number(ds.i)];
        openForm("编辑角色 · " + r.name, [
          { k: "name", title: "角色名称", full: true },
          { k: "perms", title: "权限点（留空保留原权限）", type: "textarea", full: true }],
          { name: r.name, perms: (r.perms || []).join(", ") }, function (v) {
            return api(P + "sys/role", { body: v }).then(function () {
              permChanged(); toast("已保存"); render(); }); }); },
      perm: function () { goto("sys-funcperm"); },
      matrix: function () { goto("sys-funcperm"); },
      scope: function () { goto("sys-dataperm"); },
      del: async function (ds) {         var n = rows[Number(ds.i)].name;
        if (!(await confirmModal("删除", "确认删除角色 " + n + "？", true))) return;
        try { await api(P + "sys/role/delete", { body: { name: n } });
          permChanged(); toast("已删除"); render(); } catch (ex) { toast(ex.message, true); } }
    });
  };

  /* 功能权限矩阵 */
  var FP = { role: "", q: "" };
  R["sys-funcperm"] = async function (el) {
    var d = await api(P + "sys/func_permissions");
    var roles = d.roles || [];
    if (!FP.role || !roles.some(function (r) { return r.name === FP.role; })) {
      FP.role = (roles[0] || {}).name || "";
    }
    var role = roles.filter(function (r) { return r.name === FP.role; })[0] ||
      { name: FP.role, perms: [], checked: {}, builtin: false };
    var catalogPerms = {};
    (d.catalog || []).forEach(function (g) {
      (g.perms || []).forEach(function (p) { catalogPerms[p.perm] = 1; }); });
    var locked = role.name === "超级管理员";
    function paint() {
      var q = FP.q.toLowerCase();
      var groups = (d.catalog || []).map(function (g) {
        var items = (g.perms || []).filter(function (p) {
          return !q || (p.perm + p.title + p.desc).toLowerCase().indexOf(q) >= 0; });
        if (!items.length) return "";
        return '<div class="panel" data-grp="' + esc(g.module) + '"><h2>' +
          esc(g.icon || "") + " " + esc(g.module_title) + qm("该模块的每个子菜单对应一个权限点；勾选后该角色可见此菜单并可调用对应接口。") +
          '<span class="hint" style="font-weight:400"> · ' + items.length + " 项</span>" +
          '<span style="float:right;font-weight:400;font-size:11px">' +
          '<button class="mini" data-grp-all="' + esc(g.module) + '">全选</button> ' +
          '<button class="mini" data-grp-none="' + esc(g.module) + '">清空</button></span></h2>' +
          '<div class="fp-grid">' + items.map(function (p) {
            return '<label class="fp-item"><input type="checkbox" data-perm="' + esc(p.perm) + '"' +
              (role.checked[p.perm] ? " checked" : "") + (locked ? " disabled" : "") +
              '><span>' + esc(p.title) + '</span><code>' + esc(p.perm) +
              '</code><em class="' + (p.kind === "写" ? "w" : "") + '">' + esc(p.kind) + "</em></label>";
          }).join("") + "</div></div>";
      }).join("") || '<div class="empty">没有匹配的权限点</div>';
      el.innerHTML = cards([
        ["角色数", roles.length, "套"], ["权限点", d.total_perms, "个"],
        ["权限分组", d.groups, "组"],
        ["当前已选", Object.keys(role.checked || {}).filter(function (k) {
          return role.checked[k]; }).length, "项"]]) +
        '<div class="panel"><h2>功能权限矩阵' + qm("功能权限决定门户侧边栏可见菜单与 /api/* 接口鉴权。保存后立即写入角色表并刷新门户，无需重启服务。超级管理员固定全权限，只读展示。") +
        '</h2><p class="hint">' + esc(d.note || "") + '</p><div class="fp-tools">' +
        '<select id="fpRole">' + roles.map(function (r) {
          return '<option value="' + esc(r.name) + '"' +
            (r.name === FP.role ? " selected" : "") + ">" + esc(r.name) +
            (r.builtin ? "（内置）" : "") + "</option>"; }).join("") + "</select>" +
        '<input id="fpQ" placeholder="搜索权限点 / 菜单名" value="' + esc(FP.q) + '">' +
        '<button class="btn ghost" data-act="all">全选可见</button>' +
        '<button class="btn ghost" data-act="none">清空可见</button>' +
        '<span class="spacer"></span>' +
        '<button class="btn" data-act="save"' + (locked ? " disabled" : "") + ">保存并同步门户</button></div>" +
        '<div class="row"><span class="muted">读 = 查看类权限，写 = 管理/配置类权限；当前角色 ' +
        esc(role.name) + " 原有 " + (role.perms || []).length + " 个权限点（含通配符将自动保留）</span></div></div>" +
        groups;
      var sel = el.querySelector("#fpRole");
      if (sel) sel.onchange = function () { FP.role = sel.value; paint(); };
      var qi = el.querySelector("#fpQ");
      if (qi) qi.oninput = function () { FP.q = qi.value; var p = qi.selectionStart;
        paint(); var n = el.querySelector("#fpQ"); if (n) { n.focus(); n.setSelectionRange(p, p); } };
      el.querySelectorAll("[data-grp-all]").forEach(function (b) {
        b.onclick = function () { el.querySelectorAll('[data-grp="' + b.dataset.grpAll + '"] input')
          .forEach(function (x) { x.checked = true; }); };
      });
      el.querySelectorAll("[data-grp-none]").forEach(function (b) {
        b.onclick = function () { el.querySelectorAll('[data-grp="' + b.dataset.grpNone + '"] input')
          .forEach(function (x) { x.checked = false; }); };
      });
      bindActs(el, {
        all: function () { el.querySelectorAll("input[data-perm]").forEach(function (x) { x.checked = true; }); },
        none: function () { el.querySelectorAll("input[data-perm]").forEach(function (x) { x.checked = false; }); },
        save: async function () {
          var perms = [];
          el.querySelectorAll("input[data-perm]").forEach(function (x) {
            if (x.checked) perms.push(x.dataset.perm); });
          (role.perms || []).forEach(function (p) {
            if (!catalogPerms[p] && perms.indexOf(p) < 0) perms.push(p); });
          var r = await api(P + "sys/func_permissions/save",
            { body: { name: FP.role, perms: perms } });
          permChanged(); toast(r.message + "｜" + perms.length + " 个权限点");
          render();
        }
      });
    }
    paint();
  };

  /* 数据权限 */
  R["sys-dataperm"] = async function (el) {
    var d = await api(P + "sys/data_scopes"), rows = d.scopes || [], o = d.options || {};
    var modes = o.modes || [];
    function form(v) {
      v = v || {};
      return [
        { k: "id", title: "策略ID（留空自动生成）", def: v.id || "" },
        { k: "name", title: "策略名称", def: v.name || "" },
        { k: "subject_type", title: "授权对象类型", type: "select",
          options: [["role", "角色"], ["user", "用户"]], def: v.subject_type || "role" },
        { k: "subject", title: "授权对象（角色名/用户名）", def: v.subject || "" },
        { k: "mode", title: "数据范围", type: "select",
          options: modes.map(function (m) { return [m.value, m.label]; }), def: v.mode || "dept" },
        { k: "depts", title: "可见部门（逗号分隔）", full: true,
          def: (v.depts || []).join(", "), help: "可选：" + (o.depts || []).slice(0, 5).join(" / ") },
        { k: "systems", title: "可见系统（逗号分隔）", full: true,
          def: (v.systems || []).join(", ") },
        { k: "tenants", title: "可见租户（逗号分隔）", full: true,
          def: (v.tenants || []).join(", ") },
        { k: "row_limit", title: "单次返回行数上限（0 不限）", def: v.row_limit || 0 },
        { k: "enabled", title: "启用状态", type: "checkbox", def: v.enabled == null ? 1 : v.enabled },
        { k: "note", title: "备注", full: true, def: v.note || "" }];
    }
    el.innerHTML = cards([
      ["策略总数", rows.length, "条"],
      ["启用中", rows.filter(function (x) { return x.enabled; }).length, "条"],
      ["可选部门", (o.depts || []).length, "个"],
      ["可选系统", (o.systems || []).length, "套"]]) +
      panel("数据权限策略", "按「用户级 > 角色级 > 默认全部」生效；保存后工作台 KPI、部门分布与分析报表按范围过滤。" +
        qm("解析顺序：先查 subject_type=user 且 subject=当前用户的启用策略；未命中则按用户角色顺序查 role 级策略；都未命中则为全部数据。超级管理员始终不受限。预览列显示该策略可见的系统数、部门数与告警占比。"),
        '<div class="row"><button class="btn" data-act="create">＋ 新建策略</button>' +
        '<button class="btn ghost" data-act="reload">刷新</button><span class="spacer"></span>' +
        '<span class="muted">当前账号生效：' + esc((d.effective || {}).label || "全部数据") + "</span></div>" +
        table([["name", "策略名称"], ["subject_type", "类型", function (r) {
          return r.subject_type === "user" ? "用户级" : "角色级"; }],
          ["subject", "授权对象"], ["mode_label", "范围模式"], ["targets", "可见范围"],
          ["preview", "生效预览", function (r) {
            var p = r.preview || {};
            return "系统 " + (p.systems || 0) + "/" + (p.systems_total || 0) +
              " · 告警占比 " + (p.alert_pct || 0) + "%"; }],
          ["enabled", "状态", function (r) { return badge(r.enabled ? "启用" : "停用"); }]], rows,
          { actions: [{ label: "编辑", act: "edit" }, { label: "启停", act: "toggle" },
            { label: "删除", act: "del", red: true }] })) +
      panel("可配置维度", "部门与系统清单来自 CMDB 与告警台账，随业务数据自动更新。",
        '<table class="dt-tbl"><thead><tr><th>维度</th><th>可选数量</th></tr></thead><tbody>' +
        barRow("部门", (o.depts || []).length) +
        barRow("系统", (o.systems || []).length) +
        barRow("角色", (o.roles || []).length) +
        barRow("用户", (o.users || []).length) +
        "</tbody></table>" + panel("范围模式说明", "", modes.map(function (m) {
          return "<p class=\"hint\">· <b>" + esc(m.label) + "</b>：" + esc(m.desc) + "</p>";
        }).join("")));
    bindActs(el, {
      create: function () { openForm("新建数据权限策略", form(), {}, function (v) {
        return api(P + "sys/data_scope/save", { body: v }).then(function (r) {
          permChanged(); toast(r.message); render(); }); }); },
      edit: function (ds) { var r = rows[Number(ds.i)];
        openForm("编辑策略 · " + (r.name || r.id), form(r), {}, function (v) {
          v.id = r.id;
          return api(P + "sys/data_scope/save", { body: v }).then(function (x) {
            permChanged(); toast(x.message); render(); }); }); },
      toggle: async function (ds) { var r = await api(P + "sys/data_scope/toggle",
        { body: { id: rows[Number(ds.i)].id } }); permChanged(); toast(r.message); render(); },
      del: async function (ds) { var r = rows[Number(ds.i)];
        if (!(await confirmModal("删除", "确认删除策略「" + (r.name || r.id) + "」？", true))) return;
        await api(P + "sys/data_scope/delete", { body: { id: r.id } });
        permChanged(); toast("已删除"); render(); },
      reload: function () { render(); }
    });
  };

  /* 租户管理 */
  R["sys-tenants"] = async function (el) {
    var d = await api(P + "sys/tenants"), rows = d.tenants || [];
    el.innerHTML = cards([["租户总数", rows.length, "个"],
      ["接入系统", rows.reduce(function (a, r) { return a + (r.systems || 0); }, 0), "套"],
      ["账号数", rows.reduce(function (a, r) { return a + (r.users || 0); }, 0), "个"],
      ["内置租户", rows.filter(function (r) { return r.builtin; }).length, "个受保护"]]) +
      panel("租户台账", "租户隔离系统、告警、日志、指标与 CMDB 数据；顶栏切换租户后工作台与报表按新租户重算。" +
        qm("切换租户会更新会话 tenant 并刷新 /api/me，随后门户重新渲染可见菜单与数据范围。超级管理员可访问全部租户，普通用户仅可访问自身租户。"),
        '<div class="row"><button class="btn" data-act="create">＋ 新建租户</button></div>' +
        table([["id", "编码"], ["name", "名称"], ["systems", "接入系统"],
          ["users", "用户数"], ["status", "状态", function (r) { return badge(r.status); }]], rows,
          { actions: [{ label: "删除", act: "del", red: true }] }));
    bindActs(el, {
      create: function () { openForm("新建租户", [
        { k: "id", title: "租户编码" }, { k: "name", title: "租户名称" }], {}, function (v) {
        return api(P + "sys/tenant", { body: v }).then(function () {
          permChanged(); toast("已创建"); render(); }); }); },
      del: async function (ds) {         var r = rows[Number(ds.i)];
        if (!(await confirmModal("删除", "确认删除租户 " + r.id + "？", true))) return;
        try { await api(P + "sys/tenant/delete", { body: { id: r.id } });
          permChanged(); toast("已删除"); render(); } catch (ex) { toast(ex.message, true); } }
    });
  };

  /* 操作审计 */
  R["sys-audit"] = async function (el) {
    var d = await api(P + "sys/audit_stats");
    el.innerHTML = cards([["审计总量", d.total, "条"],
      ["涉及模块", (d.by_module || []).length, "个"],
      ["操作用户", (d.by_user || []).length, "人"],
      ["统计天数", (d.by_day || []).length, "天"]]) +
      panel("按模块分布", "写操作统一留痕，可追溯配置变更来源。", miniBars(d.by_module, d.total)) +
      panel("按操作人分布", "识别高频配置变更账号。", miniBars(d.by_user, d.total)) +
      panel("近 14 日趋势", "审计条目按自然日聚合。", miniBars(d.by_day, d.total)) +
      panel("最近操作明细", "展示最新 300 条审计记录。",
        table([["time", "时间"], ["username", "操作人"], ["action", "动作"],
          ["module", "模块"], ["target", "对象"], ["detail", "详情"]], d.recent || []));
    bindActs(el, {});
  };

  /* 在线会话 */
  R["sys-sessions"] = async function (el) {
    var d = await api(P + "sys/sessions"), rows = d.sessions || [];
    el.innerHTML = cards([["会话总数", d.total, "个"],
      ["有效会话", d.active, "个"],
      ["已过期", d.total - d.active, "个"],
      ["会话有效期", "8", "小时"]]) +
      panel("在线会话", "踢出后该会话立即失效，对应用户需重新登录；当前登录会话受保护。" +
        qm("会话存储于 sessions 表，包含 username/tenant/exp。IAM 每次鉴权读取会话并校验过期时间；数据权限与功能权限在每次请求时按会话用户实时解析，因此权限变更无需用户重新登录。"),
        '<div class="row"><button class="btn ghost" data-act="reload">刷新</button></div>' +
        table([["sid", "会话标识"], ["username", "用户"], ["tenant_name", "租户"],
          ["exp", "到期时间"], ["left_min", "剩余(分)"],
          ["status", "状态", function (r) { return badge(r.status); }],
          ["current", "当前", function (r) { return r.current ? "是" : "-"; }]], rows,
          { actions: [{ label: "踢出", act: "kick", red: true }] }));
    bindActs(el, {
      reload: function () { render(); },
      kick: async function (ds) { var r = rows[Number(ds.i)];
        if (!(await confirmModal("踢出", "确认踢出 " + r.username + " 的会话？", false))) return;
        try { var x = await api(P + "sys/session/kick", { body: { sid: r.full_sid } });
          toast(x.message); render(); } catch (ex) { toast(ex.message, true); } }
    });
  };

  /* ---------------- 路由与启动 ---------------- */
  // solo：从系统级主菜单（SRE）进入时，控制台只展示该主菜单，呈现独立视图
  function soloMain() {
    return new URLSearchParams(location.search).get("solo") || "";
  }
  function tabUrl(k) {
    var q = "?tab=" + encodeURIComponent(k);
    var s = soloMain();
    if (s) q += "&solo=" + encodeURIComponent(s);
    return q;
  }
  function currentTab() {
    var q = new URLSearchParams(location.search).get("tab") || "workbench";
    if (!TABS.some(function (t) { return t.k === q; })) q = "workbench";
    var s = soloMain(), group = TABS.filter(function (t) { return t.m === s; });
    // solo 模式下若 tab 不属于该主菜单，自动落到该主菜单的第一页
    if (s && group.length && !group.some(function (t) { return t.k === q; })) q = group[0].k;
    return q;
  }
  function renderNav() {
    var cur = STATE.tab, mains = [], solo = soloMain();
    TABS.forEach(function (t) { if (mains.indexOf(t.m) < 0) mains.push(t.m); });
    if (solo && mains.indexOf(solo) >= 0) mains = [solo];
    var curMain = "";
    TABS.forEach(function (t) { if (t.k === cur) curMain = t.m; });
    if (!curMain) curMain = STATE.main || mains[0];
    STATE.main = curMain;
    var sub = TABS.filter(function (t) { return t.m === curMain; });
    $("nav").innerHTML =
      '<div class="mains">' + mains.map(function (m) {
        return '<button data-main="' + esc(m) + '" class="main' + (m === curMain ? " on" : "") + '">' + esc(m) + "</button>";
      }).join("") + "</div>" +
      '<div class="subs">' + sub.map(function (t) {
        return '<button data-tab="' + esc(t.k) + '" class="' + (t.k === cur ? "on" : "") + '">' + esc(t.t) + "</button>";
      }).join("") + "</div>";
    $("nav").querySelectorAll("button[data-main]").forEach(function (b) {
      b.onclick = function () {
        STATE.main = b.dataset.main;
        var first = TABS.filter(function (t) { return t.m === STATE.main; })[0];
        STATE.tab = first.k;
        history.replaceState(null, "", tabUrl(STATE.tab));
        renderNav(); render();
      };
    });
    $("nav").querySelectorAll("button[data-tab]").forEach(function (b) {
      b.onclick = function () {
        STATE.tab = b.dataset.tab;
        history.replaceState(null, "", tabUrl(STATE.tab));
        renderNav(); render();
      };
    });
  }
  async function render() {
    var el = $("main");
    loading(el);
    try {
      if (CRUD[STATE.tab]) await renderCrud(STATE.tab, el);
      else if (R[STATE.tab]) await R[STATE.tab](el);
      else if (CX_PAGES[STATE.tab]) await CX_PAGES[STATE.tab](el);
      else el.innerHTML = '<div class="empty">未知的控制台页面</div>';
    } catch (ex) { fail(el, ex); }
  }
  async function boot() {
    if (soloMain() === "SRE") {
      var h1 = document.querySelector("header h1");
      if (h1) h1.textContent = "SRE 可靠性工程";
      var hsub = document.querySelector("header .sub");
      if (hsub) hsub.textContent = "SLO / 错误预算 · 可靠性指标 · DORA 交付效能 · 事故管理 · 自动化剧本 · 术语字典　|　数据均来自平台真实底座";
      document.title = "SRE 可靠性工程 · 智能运维监控平台";
    }
    if (soloMain() === "系统") {
      var sh1 = document.querySelector("header h1");
      if (sh1) sh1.textContent = "系统管理";
      var shsub = document.querySelector("header .sub");
      if (shsub) shsub.textContent = "用户 · 角色 · 功能权限 · 数据权限 · 机构 · 租户 · 参数 · 审计 · 会话　|　所有配置与门户实时联动";
      document.title = "系统管理 · 智能运维监控平台";
    }
    if (soloMain() === "任务") {
      var th1 = document.querySelector("header h1");
      if (th1) th1.textContent = "统一任务中心";
      var thsub = document.querySelector("header .sub");
      if (thsub) thsub.textContent = "采集 · 解析 · 算法 · 告警 · 指标 · 日志 · 归档 · 报表 · 健康　|　运行全程可视、可追踪、可管理";
      document.title = "统一任务中心 · 智能运维监控平台";
    }
    STATE.tab = currentTab();
    renderNav();
    try {
      var ov = await api(P + "overview");
      var o = ov.overview || {}, lg = o.logs || {}, mt = o.metrics || {},
        al = o.alerts || {}, cm = o.cmdb || {}, caps = o.capabilities || [];
      var llmCap = caps.filter(function (c) { return /大模型|LLM|智能/.test(c.name || ""); })[0] ||
        caps[7] || { name: "大模型", status: "未接入" };
      var samples = mt.sample_count != null ? mt.sample_count : (mt.golden || mt.objects || 0);
      $("hstat").innerHTML = '<span class="badge">日志 ' + Number(lg.total || 0).toLocaleString() + " 条</span>" +
        '<span class="badge blue">指标样本 ' + Number(samples).toLocaleString() + " 点</span>" +
        '<span class="badge amber">告警事件 ' + Number(al.events || 0) + " 条</span>" +
        '<span class="badge gray">CMDB ' + Number(cm.cis || 0) + " CI</span>" +
        '<span class="badge ' + (llmCap.status === "已接入" || llmCap.status === "可用" ? "" : "gray") +
        '">' + esc(llmCap.name || "大模型") + " " + esc(llmCap.status) + "</span>";
      STATE.cache.aiEngine = /已接入|可用/.test(llmCap.status) ? "llm" : "rules";
    } catch (ex) { $("hstat").innerHTML = '<span class="badge red">概览加载失败</span>'; }
    render();
  }
  window.OC = { closeModal: closeModal, submitModal: submitModal };
  boot();
})();
