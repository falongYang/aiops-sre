/* ITSM 服务台：工单 / 看板 / 队列与 SLA / 统计
   全部数据来自 /api/ext/itsm/* 真实接口，不使用示意数据。 */
(function () {
  "use strict";

  var API = "/api/ext/itsm/";
  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  var qs = new URLSearchParams(location.search);

  var TYPE_LABEL = { incident: "事件", request: "服务请求", change: "变更", problem: "问题" };
  var STATUS_LABEL = {
    new: "待受理", assigned: "已分派", in_progress: "处理中",
    pending: "待验证", resolved: "已解决", closed: "已关闭"
  };
  var STATUS_ORDER = ["new", "assigned", "in_progress", "pending", "resolved", "closed"];
  var PRIORITY_LABEL = { P1: "P1 紧急", P2: "P2 高", P3: "P3 中", P4: "P4 低" };
  var IMPACT_LABEL = { low: "低", medium: "中", high: "高", critical: "紧急" };
  var STRATEGY_LABEL = { round_robin: "轮询分配", least_open: "最少未结", manual: "手动分派" };
  var SOURCE_LABEL = { manual: "手工创建", alert: "告警转单", legacy: "历史迁移", api: "接口创建" };
  var SLA_STATE_LABEL = {
    pending: "计时中", at_risk: "即将超时", breached: "已超时",
    paused: "已暂停", met: "已达成", none: "未设置"
  };
  var EVENT_LABEL = {
    created: "创建工单", transition: "状态流转", assigned: "分派",
    comment: "评论", note: "内部备注", reply: "公开回复", attachment: "附件",
    sla_breach: "SLA 违约", csat: "满意度评价", legacy: "历史记录", auto_close: "自动关闭"
  };
  var TYPE_FIELDS = {
    incident: ["system", "impact_scope"],
    request: ["catalog_item"],
    change: ["change_window", "rollback_plan", "risk_level"],
    problem: ["affected_services"]
  };
  var FIELD_LABEL = {
    system: "影响系统", impact_scope: "影响范围", catalog_item: "服务目录项",
    change_window: "变更窗口", rollback_plan: "回滚方案",
    risk_level: "风险等级", affected_services: "受影响服务", alert_level: "告警级别"
  };

  var state = {
    tab: "tickets", meta: null, me: "", canAdmin: false,
    filters: { status: "", type: "", priority: "", queue: "", assignee: "", keyword: "", overdue: false },
    page: 1, size: 20, seq: 0, rows: [], total: 0, summary: {},
    detail: null, detailSeq: 0, queues: [], slas: [],
    statsRange: "30", selectedScore: 0, booted: false
  };
  var MODAL = { submit: null, ctrl: null, busy: false };
  var tickTimer = null;

  function toast(msg, err) {
    var t = $("toast");
    if (!t) return;
    t.textContent = String(msg == null ? "" : msg);
    t.className = err ? "err" : "";
    t.style.display = "block";
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { t.style.display = "none"; }, 2800);
  }

  function api(path, opts) {
    opts = opts || {};
    var init = { credentials: "same-origin", headers: {} };
    if (opts.body !== undefined) {
      init.method = "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    return fetch(API + path, init).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || j.message || ("HTTP " + r.status));
        return j;
      });
    });
  }

  function fmtMin(v) {
    var m = Number(v);
    if (v == null || v === "" || !isFinite(m)) return "—";
    if (m <= 0) return "0 分钟";
    if (m < 60) return Math.ceil(m) + " 分钟";
    if (m < 1440) {
      var h = Math.floor(m / 60), mm = Math.round(m % 60);
      return h + " 小时" + (mm ? " " + mm + " 分" : "");
    }
    var d = Math.floor(m / 1440), hh = Math.round((m % 1440) / 60);
    return d + " 天" + (hh ? " " + hh + " 小时" : "");
  }

  function fmtTime(v, short) {
    if (!v) return "—";
    var s = String(v);
    if (short && /^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(5, 16);
    return s;
  }

  function priorityFor(impact, urgency) {
    var w = { low: 1, medium: 2, high: 3, critical: 4 };
    var score = (w[impact] || 2) * (w[urgency] || 2);
    if (score >= 12) return "P1";
    if (score >= 8) return "P2";
    if (score >= 4) return "P3";
    return "P4";
  }

  function riskOf(block) {
    var s = String((block && block.state) || "");
    return s === "breached" ? 3 : s === "at_risk" ? 2 : s === "paused" ? 1 : s === "met" ? 0 : 1;
  }
  function pickSla(ticket) {
    var sla = ticket.sla || {};
    if (riskOf(sla.resolve) >= riskOf(sla.response) && sla.resolve && sla.resolve.due) return sla.resolve;
    return sla.response || sla.resolve || {};
  }

  function slaAnchor(block, at) {
    return {
      base: block && block.remaining_min != null ? Number(block.remaining_min) : null,
      total: block && block.total_min != null ? Number(block.total_min) : 0,
      state: (block && block.state) || "pending",
      due: (block && block.due) || "",
      met_at: (block && block.met_at) || "",
      at: at || Date.now()
    };
  }

  function slaValue(anchor, now) {
    now = now == null ? Date.now() : now;
    var a = anchor || {};
    if (a.base == null || a.base === "" || !isFinite(Number(a.base))) {
      return { state: "none", remain: null, text: "未设置", pct: 0 };
    }
    var base = Number(a.base), total = Number(a.total) || 0;
    if (a.state === "met") return { state: "met", remain: 0, text: "已达成", pct: 100 };
    if (a.state === "paused") {
      var pausedPct = total > 0 ? Math.max(0, Math.min(100, (1 - base / total) * 100)) : 0;
      return { state: "paused", remain: base, text: "暂停 · 剩余 " + fmtMin(base), pct: pausedPct };
    }
    if (a.state === "breached" || base <= 0) {
      return { state: "breached", remain: 0, text: "已超时", pct: 100 };
    }
    var elapsed = Math.max(0, (now - Number(a.at || now)) / 60000);
    var remain = base - elapsed;
    if (remain <= 0) return { state: "breached", remain: 0, text: "已超时", pct: 100 };
    var risk = (remain < 30 || (total > 0 && remain < total * 0.2)) ? "at_risk" : "pending";
    var pct = total > 0 ? Math.max(0, Math.min(100, (1 - remain / total) * 100)) : 0;
    return { state: risk, remain: remain, text: "剩余 " + fmtMin(remain), pct: pct };
  }

  function slaBadge(block, at) {
    var a = slaAnchor(block, at), v = slaValue(a, at);
    return '<span class="itsm-sla ' + v.state + '" data-sla-badge data-sla-base="' +
      esc(a.base == null ? "" : a.base) + '" data-sla-total="' + esc(a.total) +
      '" data-sla-state="' + esc(a.state) + '" data-sla-at="' + a.at + '"' +
      (a.due ? ' title="截止 ' + esc(a.due) + '"' : "") + ">" + esc(v.text) + "</span>";
  }

  function slaLine(kind, label, block, at) {
    var a = slaAnchor(block, at), v = slaValue(a, at);
    var note = a.due ? ("截止 " + a.due + (a.met_at ? " · 达成于 " + a.met_at : "")) : "未设置截止时间";
    var text = v.state === "met" ? "已达成" : v.state === "paused"
      ? ("暂停 · 剩余 " + fmtMin(v.remain)) : v.state === "none" ? "未设置"
        : v.state === "breached" ? "已超时" : ("剩余 " + fmtMin(v.remain));
    return '<div class="itsm-sla-line ' + v.state + '" data-sla-line data-sla-label="' +
      esc(label) + '" data-sla-base="' +
      esc(a.base == null ? "" : a.base) + '" data-sla-total="' + esc(a.total) +
      '" data-sla-state="' + esc(a.state) + '" data-sla-at="' + a.at + '">' +
      '<div class="top"><b class="sla-text">' + esc(label) + " · " + esc(text) +
      "</b><span>" + esc(SLA_STATE_LABEL[v.state] || v.state) + "</span></div>" +
      '<div class="itsm-progress"><i style="width:' + v.pct.toFixed(1) + '%"></i></div>' +
      '<div class="itsm-sla-meta">' + esc(note) + " · " + esc(kind) + "</div></div>";
  }

  function tickSla() {
    var now = Date.now();
    document.querySelectorAll("[data-sla-base]").forEach(function (el) {
      var a = {
        base: el.getAttribute("data-sla-base"),
        total: el.getAttribute("data-sla-total"),
        state: el.getAttribute("data-sla-state"),
        at: Number(el.getAttribute("data-sla-at") || now)
      };
      var v = slaValue(a, now);
      if (el.hasAttribute("data-sla-line")) {
        el.className = "itsm-sla-line " + v.state;
        var text = el.querySelector(".sla-text");
        var label = el.getAttribute("data-sla-label") || "";
        var shown = v.state === "met" ? "已达成" : v.state === "paused"
          ? ("暂停 · 剩余 " + fmtMin(v.remain)) : v.state === "none" ? "未设置"
            : v.state === "breached" ? "已超时" : ("剩余 " + fmtMin(v.remain));
        if (text) text.textContent = (label ? label + " · " : "") + shown;
        var bar = el.querySelector(".itsm-progress i");
        if (bar) bar.style.width = v.pct.toFixed(1) + "%";
      } else {
        el.className = "itsm-sla " + v.state;
        el.textContent = v.text;
      }
    });
  }

  function startTicker() {
    if (tickTimer) return;
    tickTimer = setInterval(tickSla, 1000);
  }

  function confirmDanger(title, message, okLabel) {
    if (window.confirmModal) return window.confirmModal(title, message, true, okLabel || "确认");
    return Promise.resolve(window.confirm(title + "\n" + message));
  }

  function statusBadge(s) {
    return '<span class="itsm-status ' + esc(s) + '">' +
      esc(STATUS_LABEL[s] || s || "-") + "</span>";
  }
  function priorityBadge(p) {
    var cls = String(p || "").toLowerCase();
    return '<span class="itsm-pri ' + esc(cls) + '">' + esc(p || "-") + "</span>";
  }
  function typeBadge(t) {
    return '<span class="itsm-type">' + esc(TYPE_LABEL[t] || t || "-") + "</span>";
  }
  function optionList(options) {
    return (options || []).map(function (o) {
      return '<option value="' + esc(o.value) + '">' + esc(o.label) + "</option>";
    }).join("");
  }
  function queueName(id) {
    var q = ((state.meta && state.meta.queues) || []).filter(function (x) { return x.id === id; })[0];
    return q ? q.name : (id || "未入队");
  }
  function statusOptions() {
    var base = (state.meta && state.meta.statuses) || STATUS_ORDER;
    return [{ value: "", label: "全部状态" }].concat(base.map(function (s) {
      return { value: s, label: STATUS_LABEL[s] || s };
    }));
  }
  function typeOptions() {
    var types = (state.meta && state.meta.types) || [];
    return [{ value: "", label: "全部类型" }].concat(types.map(function (t) {
      return { value: t.key, label: t.name };
    }));
  }
  function priorityOptions() {
    var ps = (state.meta && state.meta.priorities) || [];
    return [{ value: "", label: "全部优先级" }].concat(ps.map(function (p) {
      return { value: p.key, label: PRIORITY_LABEL[p.key] || p.key };
    }));
  }
  function queueOptions(emptyLabel) {
    var opts = [{ value: "", label: emptyLabel || "全部队列" }];
    ((state.meta && state.meta.queues) || []).forEach(function (q) {
      opts.push({ value: q.id, label: q.name });
    });
    return opts;
  }
  function assigneeOptions() {
    var names = [];
    function add(v) {
      v = String(v == null ? "" : v).trim();
      if (v && names.indexOf(v) < 0) names.push(v);
    }
    ((state.meta && state.meta.queues) || []).forEach(function (q) {
      (q.members || []).forEach(add);
    });
    var on = (state.meta && state.meta.oncall) || {};
    ["primary", "backup"].forEach(function (k) {
      var v = on[k];
      if (v && typeof v === "object") add(v.current || v.user || v.name);
      else add(v);
    });
    if (state.me) add(state.me);
    (state.rows || []).forEach(function (r) { add(r.assignee); });
    return [{ value: "", label: "全部负责人" }].concat(names.map(function (n) {
      return { value: n, label: n };
    }));
  }
  function typeFieldList(type) {
    if (TYPE_FIELDS[type]) return TYPE_FIELDS[type];
    var t = ((state.meta && state.meta.types) || []).filter(function (x) { return x.key === type; })[0];
    return (t && t.fields) || [];
  }

  function ensureMeta(force) {
    if (state.meta && !force) return Promise.resolve(state.meta);
    return api("meta").then(function (m) {
      state.meta = m || {};
      state.meta.queues = state.meta.queues || [];
      state.meta.slas = state.meta.slas || [];
      state.meta.types = state.meta.types || [];
      state.queues = state.meta.queues;
      state.slas = state.meta.slas;
      return state.meta;
    });
  }

  function loadMe() {
    return fetch("/api/me", { credentials: "same-origin" }).then(function (r) {
      return r.json();
    }).then(function (j) {
      state.me = j.username || j.user || "";
      var perms = j.perms || [];
      state.canAdmin = perms.indexOf("*") >= 0 || perms.indexOf("ext:admin") >= 0 ||
        perms.indexOf("itsm:manage") >= 0;
      return state.me;
    }).catch(function () { state.me = ""; });
  }

  function setHead(total, open, overdue) {
    if (!total || typeof total !== "object") {
      if ($("headTotal")) $("headTotal").textContent = "工单 " + total;
      if ($("headOpen")) $("headOpen").textContent = "未结 " + open;
      if ($("headOverdue")) $("headOverdue").textContent = "超时 " + overdue;
      return;
    }
    var s = total;
    $("headTotal").textContent = "工单 " + Number(s.total || 0);
    $("headOpen").textContent = "未结 " + Number(s.open || 0);
    $("headOverdue").textContent = "超时 " + Number(s.overdue || 0);
  }

  function currentTab() {
    var t = qs.get("tab") || "tickets";
    return ["tickets", "board", "queues", "stats"].indexOf(t) >= 0 ? t : "tickets";
  }

  function setTabUI() {
    document.querySelectorAll("#itsmTabs [data-tab]").forEach(function (b) {
      var on = b.getAttribute("data-tab") === state.tab;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    if ($("crumbTab")) $("crumbTab").textContent = {
      tickets: "工单", board: "看板", queues: "队列与 SLA", stats: "统计"
    }[state.tab] || "工单";
  }

  function viewLoading(host, text) {
    host.innerHTML = '<div class="itsm-loading">' + esc(text || "加载中…") + "</div>";
  }
  function viewError(host, ex) {
    host.innerHTML = '<div class="itsm-error">加载失败：' + esc(ex.message || ex) +
      ' <button type="button" class="v2-btn sm" data-act="retry">重试</button></div>';
  }

  function filterBarHtml() {
    var f = state.filters;
    return '<div class="v2-panel" style="margin-bottom:12px"><div class="itsm-bar">' +
      '<div class="v2-field"><label>状态</label><select class="v2-sel" id="fStatus">' +
      optionList(statusOptions()) + "</select></div>" +
      '<div class="v2-field"><label>类型</label><select class="v2-sel" id="fType">' +
      optionList(typeOptions()) + "</select></div>" +
      '<div class="v2-field"><label>优先级</label><select class="v2-sel" id="fPriority">' +
      optionList(priorityOptions()) + "</select></div>" +
      '<div class="v2-field"><label>队列</label><select class="v2-sel" id="fQueue">' +
      optionList(queueOptions()) + "</select></div>" +
      '<div class="v2-field"><label>负责人</label><select class="v2-sel" id="fAssignee">' +
      optionList(assigneeOptions()) + "</select></div>" +
      '<div class="v2-field itsm-grow"><label>关键字</label>' +
      '<input class="v2-in" id="fKeyword" placeholder="工单号 / 标题 / 描述 / 上报人" value="' +
      esc(f.keyword) + '"></div>' +
      '<label class="itsm-check"><input type="checkbox" id="fOverdue"' +
      (f.overdue ? " checked" : "") + "> 仅看超时</label>" +
      '<button type="button" class="v2-btn pri" data-act="search">查询</button>' +
      '<button type="button" class="v2-btn" data-act="reset">重置</button>' +
      '<button type="button" class="v2-btn" data-act="newAlert">告警转单</button>' +
      '<button type="button" class="v2-btn pri" data-act="new">＋ 新建工单</button>' +
      "</div></div>";
  }

  function paintFilterValues() {
    var f = state.filters;
    if ($("fStatus")) $("fStatus").value = f.status;
    if ($("fType")) $("fType").value = f.type;
    if ($("fPriority")) $("fPriority").value = f.priority;
    if ($("fQueue")) $("fQueue").value = f.queue;
    if ($("fAssignee")) $("fAssignee").value = f.assignee;
    if ($("fKeyword")) $("fKeyword").value = f.keyword;
    if ($("fOverdue")) $("fOverdue").checked = !!f.overdue;
  }

  function readFilters() {
    state.filters = {
      status: $("fStatus") ? $("fStatus").value : "",
      type: $("fType") ? $("fType").value : "",
      priority: $("fPriority") ? $("fPriority").value : "",
      queue: $("fQueue") ? $("fQueue").value : "",
      assignee: $("fAssignee") ? $("fAssignee").value : "",
      keyword: $("fKeyword") ? $("fKeyword").value.trim() : "",
      overdue: $("fOverdue") ? $("fOverdue").checked : false
    };
  }

  function filterQuery(extra) {
    var f = state.filters, q = [];
    ["status", "type", "priority", "assignee", "keyword"].forEach(function (k) {
      if (f[k]) q.push(k + "=" + encodeURIComponent(f[k]));
    });
    if (f.queue) q.push("queue=" + encodeURIComponent(f.queue));
    if (f.overdue) q.push("overdue=1");
    Object.keys(extra || {}).forEach(function (k) {
      q.push(k + "=" + encodeURIComponent(extra[k]));
    });
    return q.join("&");
  }

  function summaryHtml(summary) {
    var s = summary || {};
    return '<div class="itsm-sum">' +
      "<span>筛选结果 <b>" + Number(s.total || 0) + "</b></span>" +
      "<span>未结 <b>" + Number(s.open || 0) + "</b></span>" +
      '<span class="' + (Number(s.overdue || 0) ? "danger" : "") + '">超时 <b>' +
      Number(s.overdue || 0) + "</b></span></div>";
  }

  function pagerHtml(total, page, size) {
    var pages = Math.max(1, Math.ceil(Number(total || 0) / Number(size || 20)));
    return '<div class="itsm-pager"><span class="meta">共 ' + Number(total || 0) +
      " 条 · 第 " + page + " / " + pages + ' 页</span><div class="pbtns">' +
      '<button type="button" class="v2-btn sm" data-act="prev"' + (page <= 1 ? " disabled" : "") +
      ">上一页</button>" +
      '<button type="button" class="v2-btn sm" data-act="next"' + (page >= pages ? " disabled" : "") +
      ">下一页</button>" +
      '<select class="v2-sel" id="fSize" aria-label="每页条数">' +
      [20, 50, 100].map(function (n) {
        return '<option value="' + n + '"' + (n === Number(size) ? " selected" : "") + ">" +
          n + " 条/页</option>";
      }).join("") + "</select></div></div>";
  }

  function ticketTableHtml(rows) {
    if (!rows || !rows.length) return '<div class="itsm-empty">当前筛选条件下没有工单</div>';
    var now = Date.now();
    return '<div class="itsm-table-wrap"><table class="itsm-tb"><thead><tr>' +
      '<th scope="col">工单号</th><th scope="col">标题</th><th scope="col">类型</th>' +
      '<th scope="col">优先级</th><th scope="col">状态</th><th scope="col">负责人</th>' +
      '<th scope="col">SLA 倒计时</th><th scope="col">更新时间</th></tr></thead><tbody>' +
      rows.map(function (r) {
        var sl = pickSla(r), a = slaAnchor(sl, now), v = slaValue(a, now);
        return '<tr data-id="' + esc(r.id) + '" tabindex="0">' +
          '<td class="code">' + esc(r.code || r.id) + "</td>" +
          '<td><div class="title">' + esc(r.title || "-") + '</div><div class="sub">' +
          esc(TYPE_LABEL[r.type] || r.type) + " · " + esc(queueName(r.queue_id)) + "</div></td>" +
          "<td>" + typeBadge(r.type) + "</td><td>" + priorityBadge(r.priority) + "</td>" +
          "<td>" + statusBadge(r.status) + "</td>" +
          "<td>" + esc(r.assignee || "未分派") + "</td>" +
          '<td><span class="itsm-sla ' + v.state + '" data-sla-badge data-sla-base="' +
          esc(a.base == null ? "" : a.base) + '" data-sla-total="' + esc(a.total) +
          '" data-sla-state="' + esc(a.state) + '" data-sla-at="' + a.at + '">' +
          esc(v.text) + "</span></td>" +
          '<td class="sub">' + esc(fmtTime(r.updated, true)) + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }

  function bindTicketRows(root) {
    if (!root) return;
    root.querySelectorAll("tr[data-id]").forEach(function (tr) {
      tr.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          openDrawer(tr.getAttribute("data-id"));
        }
      });
    });
  }

  function renderTickets(host) {
    var seq = ++state.seq;
    host.innerHTML = filterBarHtml() + '<div id="ticketResult"><div class="itsm-loading">加载中…</div></div>';
    paintFilterValues();
    var q = filterQuery({ page: state.page, size: state.size });
    return api("tickets?" + q).then(function (d) {
      if (seq !== state.seq || state.tab !== "tickets") return;
      state.rows = d.rows || [];
      state.total = Number(d.total || 0);
      state.summary = d.summary || {};
      state.page = Number(d.page || state.page);
      state.size = Number(d.size || state.size);
      if ($("fAssignee")) {
        $("fAssignee").innerHTML = optionList(assigneeOptions());
        $("fAssignee").value = state.filters.assignee;
        state.filters.assignee = $("fAssignee").value;
      }
      $("ticketResult").innerHTML = summaryHtml(state.summary) +
        ticketTableHtml(state.rows) + pagerHtml(state.total, state.page, state.size);
      bindTicketRows($("ticketResult"));
      setHead(state.summary);
    }).catch(function (ex) {
      if (seq !== state.seq) return;
      if ($("ticketResult")) $("ticketResult").innerHTML =
        '<div class="itsm-error">加载失败：' + esc(ex.message || ex) +
        ' <button type="button" class="v2-btn sm" data-act="retry">重试</button></div>';
    });
  }

  function boardCardHtml(r, now) {
    var sl = pickSla(r), a = slaAnchor(sl, now), v = slaValue(a, now);
    var cls = v.state === "breached" ? "bad" : v.state === "at_risk" ? "risk" : v.state === "met" ? "met" : "";
    var acts = [];
    if (r.status !== "closed" && r.status !== "resolved" && !r.assignee) {
      acts.push('<button type="button" data-act="claim" data-id="' + esc(r.id) + '">认领</button>');
    }
    (r.next || []).forEach(function (to) {
      if (to === "assigned") return;
      var label = transitionLabel(r.status, to);
      acts.push('<button type="button" data-act="btrans" data-id="' + esc(r.id) +
        '" data-to="' + esc(to) + '">' + esc(label) + "</button>");
    });
    return '<div class="itsm-card ' + cls + '" data-id="' + esc(r.id) + '" tabindex="0">' +
      '<div class="itsm-card-top"><span class="code">' + esc(r.code || r.id) + "</span>" +
      priorityBadge(r.priority) + "</div>" +
      '<div class="ct">' + esc(r.title || "-") + "</div>" +
      '<div class="cm"><span>' + esc(r.assignee || "未分派") + "</span>" +
      '<span class="itsm-sla ' + v.state + '" data-sla-badge data-sla-base="' +
      esc(a.base == null ? "" : a.base) + '" data-sla-total="' + esc(a.total) +
      '" data-sla-state="' + esc(a.state) + '" data-sla-at="' + a.at + '">' +
      esc(v.text) + "</span></div>" +
      (acts.length ? '<div class="acts">' + acts.join("") + "</div>" : "") + "</div>";
  }

  function renderBoard(host) {
    var seq = ++state.seq;
    viewLoading(host, "加载看板…");
    return api("tickets?page=1&size=200").then(function (d) {
      if (seq !== state.seq || state.tab !== "board") return;
      state.rows = d.rows || [];
      setHead(d.summary || { total: d.total, open: 0, overdue: 0 });
      var groups = {};
      STATUS_ORDER.forEach(function (s) { groups[s] = []; });
      state.rows.forEach(function (r) {
        (groups[r.status] || (groups[r.status] = [])).push(r);
      });
      var now = Date.now();
      host.innerHTML = '<div class="itsm-inline-note">按状态列展示，使用卡片内按钮流转（不启用拖拽），点击卡片打开详情抽屉。' +
        (Number(d.total || 0) > state.rows.length ? " 当前展示前 " + state.rows.length + " 条，共 " + d.total + " 条。" : "") +
        "</div>" + '<div class="itsm-board">' + STATUS_ORDER.map(function (s) {
        var list = groups[s] || [];
        return '<div class="itsm-col"><div class="itsm-col-head"><b>' + esc(STATUS_LABEL[s]) +
          "</b><span>" + list.length + "</span></div><div class=\"itsm-col-body\">" +
          (list.length ? list.slice(0, 50).map(function (r) { return boardCardHtml(r, now); }).join("")
            : '<div class="itsm-card-empty">暂无工单</div>') + "</div></div>";
      }).join("") + "</div>";
      host.querySelectorAll(".itsm-card[data-id]").forEach(function (card) {
        card.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openDrawer(card.getAttribute("data-id"));
          }
        });
      });
    }).catch(function (ex) {
      if (seq !== state.seq) return;
      viewError(host, ex);
    });
  }

  function calendarText(cal) {
    if (!cal) return "默认工作日历";
    var days = (cal.days || []).join(",");
    var wins = (cal.windows || []).map(function (w) { return (w || []).join("-"); }).join(" ");
    return (cal.tz || "Asia/Shanghai") + " · 周" + days + " · " + wins +
      ((cal.holidays || []).length ? " · 节假日" + cal.holidays.length : "");
  }

  function renderQueues(host) {
    var seq = ++state.seq;
    viewLoading(host, "加载队列与 SLA…");
    return Promise.all([api("queue"), api("sla")]).then(function (res) {
      if (seq !== state.seq || state.tab !== "queues") return;
      state.queues = (res[0] && res[0].queues) || [];
      state.slas = (res[1] && res[1].slas) || [];
      if (state.meta) {
        state.meta.queues = state.queues;
        state.meta.slas = state.slas;
      }
      host.innerHTML =
        '<div class="v2-panel"><div class="v2-bar"><h2 style="margin:0;flex:1;font-size:14px">服务队列</h2>' +
        '<button type="button" class="v2-btn" data-act="tick">运行 SLA 巡检</button>' +
        '<button type="button" class="v2-btn pri" data-act="queueNew">＋ 新建队列</button></div>' +
        '<p class="hint">队列成员决定工单可见范围；分派策略支持轮询、最少未结与手动。</p>' +
        (state.queues.length ? '<div class="itsm-table-wrap"><table class="itsm-tb"><thead><tr>' +
          '<th scope="col">队列</th><th scope="col">成员</th><th scope="col">服务</th>' +
          '<th scope="col">分配策略</th><th scope="col">未结</th><th scope="col">状态</th>' +
          '<th scope="col">操作</th></tr></thead><tbody>' +
          state.queues.map(function (q, i) {
            return '<tr data-qi="' + i + '"><td><div class="title">' + esc(q.name) +
              '</div><div class="sub">' + esc(q.id) + "</div></td>" +
              "<td>" + esc((q.members || []).join("、") || "—") + "</td>" +
              "<td>" + esc((q.services || []).join("、") || "—") + "</td>" +
              "<td>" + esc(STRATEGY_LABEL[q.assign_strategy] || q.assign_strategy || "—") + "</td>" +
              "<td>" + Number(q.open_count || 0) + "</td>" +
              "<td>" + (Number(q.enabled) ? '<span class="itsm-status new">启用</span>' :
                '<span class="itsm-status closed">停用</span>') + "</td>" +
              '<td><button type="button" class="v2-btn sm" data-act="queueEdit" data-id="' +
              esc(q.id) + '">编辑</button></td></tr>';
          }).join("") + "</tbody></table></div>" : '<div class="itsm-empty">暂无队列</div>') +
        "</div>" +
        '<div class="v2-panel"><div class="v2-bar"><h2 style="margin:0;flex:1;font-size:14px">SLA 策略</h2>' +
        '<button type="button" class="v2-btn pri" data-act="slaNew">＋ 新建 SLA</button></div>' +
        '<p class="hint">响应 SLA 不暂停；解决 SLA 在待验证状态暂停，恢复时顺延截止时间（按工作日历计算工作分钟）。</p>' +
        (state.slas.length ? '<div class="itsm-table-wrap"><table class="itsm-tb"><thead><tr>' +
          '<th scope="col">策略</th><th scope="col">响应时限</th><th scope="col">解决时限</th>' +
          '<th scope="col">待验证暂停</th><th scope="col">工作日历</th><th scope="col">状态</th>' +
          '<th scope="col">操作</th></tr></thead><tbody>' +
          state.slas.map(function (s, i) {
            return '<tr data-si="' + i + '"><td><div class="title">' + esc(s.name) +
              '</div><div class="sub">' + esc(s.id) + "</div></td>" +
              "<td>" + esc(fmtMin(s.response_min)) + "</td>" +
              "<td>" + esc(fmtMin(s.resolve_min)) + "</td>" +
              "<td>" + (Number(s.pause_on_pending) ? "是" : "否") + "</td>" +
              '<td><div class="sub">' + esc(calendarText(s.calendar)) + "</div></td>" +
              "<td>" + (Number(s.enabled) ? '<span class="itsm-status new">启用</span>' :
                '<span class="itsm-status closed">停用</span>') + "</td>" +
              '<td><button type="button" class="v2-btn sm" data-act="slaEdit" data-id="' +
              esc(s.id) + '">编辑</button></td></tr>';
          }).join("") + "</tbody></table></div>" : '<div class="itsm-empty">暂无 SLA 策略，将按优先级使用默认时限</div>') +
        '<p class="itsm-note">默认 SLA：P1 15/240、P2 30/480、P3 240/4320、P4 480/7200（响应/解决工作分钟）。</p>' +
        "</div>";
    }).catch(function (ex) {
      if (seq !== state.seq) return;
      viewError(host, ex);
    });
  }

  function distHtml(map, total, names, tone) {
    if (!map || !Object.keys(map).length) return '<div class="itsm-empty">暂无数据</div>';
    var max = Math.max.apply(null, Object.keys(map).map(function (k) { return Number(map[k] || 0); }).concat([1]));
    return '<div class="itsm-dist">' + Object.keys(map).map(function (k) {
      var v = Number(map[k] || 0), pct = max ? (v / max * 100).toFixed(0) : 0;
      var label = (names && names[k]) || STATUS_LABEL[k] || TYPE_LABEL[k] || k || "未指定";
      var cls = tone ? tone(k, v) : "";
      return '<div class="item"><span class="name" title="' + esc(label) + '">' + esc(label) +
        '</span><span class="track"><i class="' + cls + '" style="width:' + pct + '%"></i></span>' +
        '<span class="val">' + v + "</span></div>";
    }).join("") + "</div>";
  }

  function trendSvg(trend) {
    var map = {};
    (trend || []).forEach(function (x) { if (x && x.date) map[x.date] = x; });
    var days = [];
    for (var i = 6; i >= 0; i--) {
      var dt = new Date(Date.now() - i * 86400000);
      var key = dt.getFullYear() + "-" + String(dt.getMonth() + 1).padStart(2, "0") + "-" +
        String(dt.getDate()).padStart(2, "0");
      days.push(map[key] || { date: key, created: 0, closed: 0 });
    }
    var W = 760, H = 200, pl = 36, pr = 16, pt = 16, pb = 30;
    var max = Math.max(1, Math.max.apply(null, days.map(function (d) {
      return Math.max(Number(d.created || 0), Number(d.closed || 0));
    })));
    function x(i) { return pl + (days.length <= 1 ? 0 : i * (W - pl - pr) / (days.length - 1)); }
    function y(v) { return pt + (H - pt - pb) * (1 - Number(v || 0) / max); }
    var grid = "";
    for (var g = 0; g <= 3; g++) {
      var gy = pt + (H - pt - pb) * g / 3;
      grid += '<line class="grid" x1="' + pl + '" y1="' + gy + '" x2="' + (W - pr) +
        '" y2="' + gy + '"/><text class="axis" x="4" y="' + (gy + 3) + '">' +
        Math.round(max * (3 - g) / 3) + "</text>";
    }
    var labels = days.map(function (d, i) {
      return '<text class="axis" x="' + x(i) + '" y="' + (H - 8) + '" text-anchor="middle">' +
        esc(String(d.date || "").slice(5)) + "</text>";
    }).join("");
    function line(key, cls) {
      return '<polyline class="' + cls + '" points="' +
        days.map(function (d, i) { return x(i).toFixed(1) + "," + y(d[key]).toFixed(1); }).join(" ") +
        '"/>' + days.map(function (d, i) {
          return '<circle class="dot-' + cls + '" cx="' + x(i).toFixed(1) + '" cy="' +
            y(d[key]).toFixed(1) + '" r="3"/>';
        }).join("");
    }
    return '<svg class="itsm-trend" viewBox="0 0 ' + W + " " + H +
      '" role="img" aria-label="近 7 天新建与关闭工单趋势">' + grid +
      line("created", "created") + line("closed", "closed") + labels + "</svg>" +
      '<div class="itsm-legend"><span><i></i>新建</span><span><i class="closed"></i>关闭</span></div>';
  }

  function daysAgo(n) {
    var d = new Date(Date.now() - n * 86400000);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" +
      String(d.getDate()).padStart(2, "0");
  }

  function myPanelHtml(my) {
    var m = my || {}, c = m.counts || {};
    var todo = m.todo || [];
    return '<div class="v2-panel"><div class="v2-bar"><h2 style="margin:0;flex:1;font-size:14px">我的 ITSM 待办</h2>' +
      '<span class="v2-muted" style="font-size:11px">待办 ' + Number(c.todo || 0) +
      " · 处理中 " + Number(c.handling || 0) + " · 上报 " + Number(c.reported || 0) +
      " · 待评价 " + Number(c.pending_csat || 0) + "</span></div>" +
      (todo.length ? '<div class="itsm-table-wrap"><table class="itsm-tb"><thead><tr>' +
        '<th scope="col">工单号</th><th scope="col">标题</th><th scope="col">状态</th>' +
        '<th scope="col">优先级</th><th scope="col">SLA</th><th scope="col">操作</th></tr></thead><tbody>' +
        todo.slice(0, 8).map(function (r) {
          var sl = pickSla(r), a = slaAnchor(sl, Date.now()), v = slaValue(a, Date.now());
          return '<tr><td class="code">' + esc(r.code || r.id) + "</td><td>" +
            esc(r.title || "-") + "</td><td>" + statusBadge(r.status) + "</td><td>" +
            priorityBadge(r.priority) + '</td><td><span class="itsm-sla ' + v.state + '">' +
            esc(v.text) + '</span></td><td><button type="button" class="v2-btn sm" data-act="open" data-id="' +
            esc(r.id) + '">查看</button></td></tr>';
        }).join("") + "</tbody></table></div>" : '<div class="itsm-empty">当前没有待办工单</div>') +
      "</div>";
  }

  function renderStats(host) {
    var seq = ++state.seq;
    var body = '<div class="v2-bar"><div class="v2-field"><label>统计范围</label>' +
      '<select class="v2-sel" id="statsRange">' +
      [["7", "近 7 天"], ["30", "近 30 天"], ["90", "近 90 天"], ["", "全部"]].map(function (o) {
        return '<option value="' + o[0] + '"' + (o[0] === state.statsRange ? " selected" : "") +
          ">" + o[1] + "</option>";
      }).join("") + "</select></div>" +
      '<button type="button" class="v2-btn" data-act="refresh">刷新</button></div>';
    host.innerHTML = body + '<div id="statsBody"><div class="itsm-loading">加载统计…</div></div>';
    var extra = state.statsRange ? ("from=" + encodeURIComponent(daysAgo(Number(state.statsRange)))) : "";
    return Promise.all([api("stats" + (extra ? "?" + extra : "")), api("my")]).then(function (res) {
      if (seq !== state.seq || state.tab !== "stats") return;
      var d = res[0] || {}, my = res[1] || {};
      setHead({ total: d.total, open: d.open, overdue: d.overdue });
      var kpis = [
        ["工单总量", Number(d.total || 0), state.statsRange ? "近 " + state.statsRange + " 天" : "全部", ""],
        ["未结", Number(d.open || 0), "不含已关闭", "info"],
        ["超时", Number(d.overdue || 0), "SLA 已违约", "danger"],
        ["平均响应", fmtMin(d.avg_response_min), "工作分钟", ""],
        ["平均解决", fmtMin(d.avg_resolve_min), "工作分钟", ""],
        ["SLA 达成率", Number(d.total || 0) ? Number(d.sla_achievement || 0).toFixed(1) + "%" : "—",
          "按解决 SLA", "ok"],
        ["CSAT", Number(d.csat_count || 0) ? Number(d.csat_avg || 0).toFixed(2) + " / 5" : "—",
          Number(d.csat_count || 0) + " 份评价", "warn"]
      ];
      var queueNames = {};
      ((state.meta && state.meta.queues) || []).forEach(function (q) { queueNames[q.id] = q.name; });
      if (!$("statsBody")) return;
      $("statsBody").innerHTML =
        '<div class="v2-kpis">' + kpis.map(function (k) {
          return '<div class="v2-kpi itsm-kpi ' + k[3] + '"><div class="l">' + esc(k[0]) +
            '</div><div class="v">' + esc(k[1]) + '</div><div class="s">' + esc(k[2]) + "</div></div>";
        }).join("") + "</div>" +
        '<div class="v2-grid g2">' +
        '<div class="v2-panel"><h2>状态分布</h2><p class="hint">按工单当前状态统计。</p>' +
        distHtml(d.by_status, d.total, STATUS_LABEL, function (k) {
          return k === "closed" ? "muted" : k === "in_progress" ? "warn" : "info";
        }) + "</div>" +
        '<div class="v2-panel"><h2>类型分布</h2><p class="hint">事件 / 服务请求 / 变更 / 问题。</p>' +
        distHtml(d.by_type, d.total, TYPE_LABEL, function () { return "info"; }) + "</div>" +
        '<div class="v2-panel"><h2>队列分布</h2><p class="hint">按工单归属队列统计，未入队单独展示。</p>' +
        distHtml(d.by_queue, d.total, queueNames, function (k) { return k ? "" : "muted"; }) + "</div>" +
        '<div class="v2-panel"><h2>优先级分布</h2><p class="hint">由影响 × 紧急程度矩阵计算。</p>' +
        distHtml(d.by_priority, d.total, PRIORITY_LABEL, function (k) {
          return k === "P1" ? "danger" : k === "P2" ? "warn" : "";
        }) + "</div></div>" +
        '<div class="v2-panel"><h2>近 7 天趋势</h2><p class="hint">按创建日期统计新建与关闭数量（纯 SVG 绘制）。</p>' +
        trendSvg(d.trend) + "</div>" +
        '<div class="v2-panel"><h2>坐席处理量</h2><p class="hint">按负责人统计工单总量、未结与已关闭。</p>' +
        ((d.agents || []).length ? '<div class="itsm-table-wrap"><table class="itsm-tb"><thead><tr>' +
          '<th scope="col">负责人</th><th scope="col">总量</th><th scope="col">未结</th>' +
          '<th scope="col">已关闭</th></tr></thead><tbody>' +
          d.agents.map(function (a) {
            return "<tr><td>" + esc(a.assignee || "未分派") + "</td><td>" + Number(a.total || 0) +
              "</td><td>" + Number(a.open || 0) + "</td><td>" + Number(a.closed || 0) + "</td></tr>";
          }).join("") + "</tbody></table></div>" : '<div class="itsm-empty">暂无坐席数据</div>') +
        "</div>" + myPanelHtml(my);
    }).catch(function (ex) {
      if (seq !== state.seq) return;
      var box = $("statsBody");
      if (box) box.innerHTML = '<div class="itsm-error">加载失败：' + esc(ex.message || ex) +
        ' <button type="button" class="v2-btn sm" data-act="retry">重试</button></div>';
    });
  }

  async function render() {
    var host = $("itsmView");
    if (!host) return;
    try {
      if (state.tab === "tickets") await renderTickets(host);
      else if (state.tab === "board") await renderBoard(host);
      else if (state.tab === "queues") await renderQueues(host);
      else await renderStats(host);
    } catch (ex) {
      viewError(host, ex);
    }
  }

  async function switchTab(tab, push) {
    if (["tickets", "board", "queues", "stats"].indexOf(tab) < 0) tab = "tickets";
    if (state.tab !== tab) state.selectedScore = 0;
    state.tab = tab;
    closeDrawer();
    setTabUI();
    if (push !== false) {
      var u = new URL(location.href);
      u.searchParams.set("tab", tab);
      history.replaceState(null, "", u.pathname + u.search);
    }
    await render();
  }

  function transitionLabel(from, to) {
    if (to === "in_progress") {
      if (from === "pending") return "恢复处理";
      if (from === "resolved" || from === "closed") return "重开";
      return "开始处理";
    }
    if (to === "pending") return "待验证";
    if (to === "resolved") return "解决";
    if (to === "closed") return "关闭";
    if (to === "assigned") return "分派";
    return STATUS_LABEL[to] || to;
  }

  function isDangerTransition(from, to) {
    return to === "resolved" || to === "closed" ||
      (to === "in_progress" && (from === "resolved" || from === "closed"));
  }

  async function doTransition(id, from, to, code) {
    if (isDangerTransition(from, to)) {
      var ok = await confirmDanger("工单流转确认",
        "确认将 " + (code || id) + " 从「" + (STATUS_LABEL[from] || from) + "」变更为「" +
        (STATUS_LABEL[to] || to) + "」？该操作会写入时间线并通知相关人。",
        "确认" + (transitionLabel(from, to)));
      if (!ok) return;
    }
    await api("ticket/transition", { body: { id: id, to: to, body: "" } });
    toast("已流转为「" + (STATUS_LABEL[to] || to) + "」");
    if (state.detail && state.detail.id === id) await loadDrawer(id);
    await refreshActive();
  }

  async function claimTicket(id) {
    if (!state.me) await loadMe();
    if (!state.me) { toast("未获取到当前用户，无法认领", true); return; }
    await api("ticket/assign", { body: { id: id, mode: "user", assignee: state.me } });
    toast("已认领工单");
    if (state.detail && state.detail.id === id) await loadDrawer(id);
    await refreshActive();
  }

  async function refreshActive() {
    if (state.detail) {
      if (state.tab === "tickets" && $("ticketResult")) {
        var seq = ++state.seq;
        try {
          var d = await api("tickets?" + filterQuery({ page: state.page, size: state.size }));
          if (seq !== state.seq) return;
          state.rows = d.rows || [];
          state.summary = d.summary || {};
          state.total = Number(d.total || 0);
          state.page = Number(d.page || state.page);
          state.size = Number(d.size || state.size);
          $("ticketResult").innerHTML = summaryHtml(state.summary) +
            ticketTableHtml(state.rows) + pagerHtml(state.total, state.page, state.size);
          bindTicketRows($("ticketResult"));
          setHead(state.summary);
        } catch (ex) { /* 保留抽屉，不打断 */ }
      } else if (state.tab === "board") {
        await renderBoard($("itsmView"));
      }
      return;
    }
    await render();
  }

  function openModal(title, build, submit) {
    MODAL.submit = submit;
    MODAL.ctrl = null;
    MODAL.busy = false;
    $("mTitle").textContent = title;
    $("mBody").innerHTML = "";
    var ok = $("mOk");
    ok.disabled = false;
    ok.textContent = "保存";
    if (build) MODAL.ctrl = build($("mBody"));
    $("modalMask").classList.add("on");
  }

  function closeModal() {
    $("modalMask").classList.remove("on");
    MODAL.submit = null;
    MODAL.ctrl = null;
    MODAL.busy = false;
  }

  async function submitModal() {
    if (!MODAL.submit || MODAL.busy) return;
    var values;
    if (MODAL.ctrl) {
      if (!MODAL.ctrl.validate()) return;
      values = MODAL.ctrl.getValues();
    } else {
      values = {};
    }
    MODAL.busy = true;
    var ok = $("mOk");
    ok.disabled = true;
    ok.textContent = "提交中…";
    try {
      await MODAL.submit(values);
      closeModal();
    } catch (ex) {
      toast(ex.message || String(ex), true);
    } finally {
      MODAL.busy = false;
      if (ok) { ok.disabled = false; ok.textContent = "保存"; }
    }
  }

  function buildTypeFields() {
    var riskOptions = [["high", "高"], ["medium", "中"], ["low", "低"]];
    return [
      { key: "system", label: "影响系统", required: true, when: { field: "type", eq: "incident" } },
      { key: "impact_scope", label: "影响范围", type: "textarea", full: true, required: true, when: { field: "type", eq: "incident" } },
      { key: "catalog_item", label: "服务目录项", required: true, when: { field: "type", eq: "request" } },
      { key: "change_window", label: "变更窗口", required: true, when: { field: "type", eq: "change" } },
      { key: "risk_level", label: "风险等级", type: "select", options: riskOptions, required: true, when: { field: "type", eq: "change" } },
      { key: "rollback_plan", label: "回滚方案", type: "textarea", full: true, required: true, when: { field: "type", eq: "change" } },
      { key: "affected_services", label: "受影响服务", required: true, when: { field: "type", eq: "problem" } }
    ];
  }

  async function openCreate() {
    if (!state.meta) await ensureMeta();
    var types = ((state.meta && state.meta.types) || []).map(function (t) {
      return [t.key, t.name];
    });
    if (!types.length) types = [["incident", "事件"], ["request", "服务请求"], ["change", "变更"], ["problem", "问题"]];
    var impacts = [["low", "低"], ["medium", "中"], ["high", "高"], ["critical", "紧急"]];
    var fields = [
      { key: "type", label: "工单类型", type: "select", options: types, default: "incident", required: true },
      { key: "title", label: "标题", required: true, full: true },
      { key: "description", label: "描述", type: "textarea", full: true },
      { key: "impact", label: "影响范围", type: "select", options: impacts, default: "medium", required: true },
      { key: "urgency", label: "紧急程度", type: "select", options: impacts, default: "medium", required: true },
      { key: "queue_id", label: "归属队列", type: "select", options: queueOptions("不指定") },
      { key: "assignee", label: "指定负责人", placeholder: "可留空" },
      { key: "sla_id", label: "SLA 策略", type: "select", options: [{ value: "", label: "按优先级默认" }].concat(
        ((state.meta && state.meta.slas) || []).map(function (s) { return [s.id, s.name]; })) },
      { key: "ci_id", label: "关联 CI", type: "select", options: [{ value: "", label: "不关联" }].concat(
        ((state.meta && state.meta.ci) || []).map(function (c) {
          return [c.id, c.name + (c.model_name ? " · " + c.model_name : "")];
        })) }
    ].concat(buildTypeFields());
    openModal("新建工单", function (host) {
      var ctrl = FormEngine.render(host, { fields: fields, mode: "create" }, {
        values: { type: "incident", impact: "medium", urgency: "medium" }
      });
      var grid = host.querySelector(".fe-grid");
      var preview = document.createElement("div");
      preview.className = "itsm-prio-preview";
      preview.id = "prioPreview";
      if (grid) grid.appendChild(preview);
      function refreshPreview(values) {
        var p = priorityFor(values.impact, values.urgency);
        preview.innerHTML = "前端预估优先级 " + priorityBadge(p) +
          " <span>（由影响范围 × 紧急程度计算，最终以服务端判定为准）</span>";
      }
      ctrl.onChange(refreshPreview);
      refreshPreview(ctrl.getValues());
      return ctrl;
    }, async function (v) {
      var form = {};
      typeFieldList(v.type).forEach(function (k) {
        if (v[k] !== undefined && v[k] !== "") form[k] = v[k];
      });
      var payload = {
        type: v.type, title: v.title, description: v.description,
        impact: v.impact, urgency: v.urgency,
        queue_id: v.queue_id || "", assignee: v.assignee || "", sla_id: v.sla_id || "",
        ci_id: v.ci_id || "", form_data: form
      };
      var created = await api("ticket", { body: payload });
      toast("工单 " + (created.code || created.id) + " 已创建");
      state.filters.status = "";
      state.page = 1;
      await switchTab("tickets");
    });
  }

  async function openAlertTicket() {
    openModal("告警转工单", function (host) {
      return FormEngine.render(host, [
        { key: "alert_id", label: "告警 ID", required: true, full: true, help: "按 alert_id 幂等，重复提交返回已有工单" },
        { key: "title", label: "工单标题", full: true },
        { key: "level", label: "告警级别", type: "select", options: [["紧急", "紧急（P1）"], ["严重", "严重（P2）"], ["一般", "一般（P3）"], ["提示", "提示（P4）"]], default: "一般" },
        { key: "system", label: "影响系统" }
      ], { values: { level: "一般" } });
    }, async function (v) {
      var r = await api("ticket/from_alert", { body: {
        alert_id: v.alert_id, title: v.title, level: v.level, system: v.system
      } });
      toast(r.created ? ("已创建 " + (r.code || r.ticket_id)) : ("该告警已有工单 " + (r.code || r.ticket_id)));
      await switchTab("tickets");
      if (r.ticket_id) openDrawer(r.ticket_id);
    });
  }

  function openAssign(ticket) {
    openModal("分派工单 " + (ticket.code || ticket.id), function (host) {
      return FormEngine.render(host, [
        { key: "mode", label: "分派模式", type: "select", options: [["oncall", "当值值班人"], ["auto", "队列自动（最少未结）"], ["user", "指定用户"]], default: "oncall", required: true, full: true },
        { key: "assignee", label: "指定用户", when: { field: "mode", eq: "user" }, required: true },
        { key: "queue_id", label: "归属队列", type: "select", options: queueOptions("保持当前队列") }
      ], { values: { mode: "oncall", assignee: ticket.assignee || "", queue_id: ticket.queue_id || "" } });
    }, async function (v) {
      await api("ticket/assign", { body: {
        id: ticket.id, mode: v.mode,
        assignee: v.mode === "user" ? v.assignee : "",
        queue_id: v.queue_id || ""
      } });
      toast("工单已分派");
      await loadDrawer(ticket.id);
      await refreshActive();
    });
  }

  function openQueueModal(queue) {
    queue = queue || {};
    openModal(queue.id ? "编辑队列" : "新建队列", function (host) {
      return FormEngine.render(host, [
        { key: "name", label: "队列名称", required: true, full: true },
        { key: "description", label: "描述", type: "textarea", full: true },
        { key: "members", label: "成员", type: "tags", full: true, help: "逗号分隔用户名；成员可见本队列工单" },
        { key: "services", label: "服务", type: "tags", full: true, help: "逗号分隔服务名或 CI" },
        { key: "assign_strategy", label: "分配策略", type: "select", options: [["round_robin", "轮询分配"], ["least_open", "最少未结"], ["manual", "手动分派"]], required: true },
        { key: "enabled", label: "启用", type: "switch", default: true }
      ], { values: {
        name: queue.name || "", description: queue.description || "",
        members: (queue.members || []).join(","), services: (queue.services || []).join(","),
        assign_strategy: queue.assign_strategy || "round_robin",
        enabled: queue.enabled == null ? true : !!Number(queue.enabled)
      } });
    }, async function (v) {
      await api("queue", { body: {
        id: queue.id, name: v.name, description: v.description,
        members: v.members, services: v.services,
        assign_strategy: v.assign_strategy, enabled: v.enabled ? 1 : 0
      } });
      toast(queue.id ? "队列已更新" : "队列已创建");
      state.meta = null;
      await ensureMeta(true);
      await renderQueues($("itsmView"));
    });
  }

  function openSlaModal(sla) {
    sla = sla || {};
    var cal = sla.calendar || {
      tz: "Asia/Shanghai", days: [1, 2, 3, 4, 5],
      windows: [["09:00", "18:00"]], holidays: []
    };
    openModal(sla.id ? "编辑 SLA 策略" : "新建 SLA 策略", function (host) {
      return FormEngine.render(host, [
        { key: "name", label: "策略名称", required: true, full: true },
        { key: "response_min", label: "响应时限（工作分钟）", type: "number", min: 0, required: true },
        { key: "resolve_min", label: "解决时限（工作分钟）", type: "number", min: 0, required: true },
        { key: "pause_on_pending", label: "待验证暂停解决计时", type: "switch", default: true },
        { key: "enabled", label: "启用", type: "switch", default: true },
        { key: "calendar", label: "工作日历（JSON）", type: "textarea", full: true, rows: 6, required: true, help: "tz / days / windows / holidays，按工作分钟累计" }
      ], { values: {
        name: sla.name || "", response_min: sla.response_min == null ? 30 : sla.response_min,
        resolve_min: sla.resolve_min == null ? 480 : sla.resolve_min,
        pause_on_pending: sla.pause_on_pending == null ? true : !!Number(sla.pause_on_pending),
        enabled: sla.enabled == null ? true : !!Number(sla.enabled),
        calendar: JSON.stringify(cal, null, 2)
      } });
    }, async function (v) {
      var parsed;
      try { parsed = JSON.parse(v.calendar); }
      catch (ex) { throw new Error("工作日历 JSON 格式无效，请检查后重试"); }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("工作日历必须是 JSON 对象");
      }
      await api("sla", { body: {
        id: sla.id, name: v.name, response_min: v.response_min,
        resolve_min: v.resolve_min, pause_on_pending: v.pause_on_pending ? 1 : 0,
        enabled: v.enabled ? 1 : 0, calendar: parsed
      } });
      toast(sla.id ? "SLA 已更新" : "SLA 已创建");
      state.meta = null;
      await ensureMeta(true);
      await renderQueues($("itsmView"));
    });
  }

  function actionButtons(d) {
    var h = [];
    if (d.status !== "closed" && d.status !== "resolved" && d.status !== "in_progress") {
      h.push('<button type="button" class="v2-btn sm pri" data-act="claim">认领</button>');
    }
    if (d.status !== "closed") {
      h.push('<button type="button" class="v2-btn sm" data-act="assign">分派</button>');
    }
    (d.next || []).forEach(function (to) {
      if (to === "assigned") return;
      var label = transitionLabel(d.status, to);
      var cls = (to === "closed" || (to === "in_progress" && (d.status === "resolved" || d.status === "closed")))
        ? " danger" : to === "resolved" ? " pri" : "";
      h.push('<button type="button" class="v2-btn sm' + cls + '" data-act="trans" data-to="' +
        esc(to) + '">' + esc(label) + "</button>");
    });
    h.push('<span class="spacer"></span>');
    h.push('<button type="button" class="v2-btn sm" data-act="refreshDrawer">刷新</button>');
    return h.join("");
  }

  function eventsHtml(events) {
    var list = (events || []).slice().reverse();
    if (!list.length) return '<div class="itsm-empty">暂无时间线记录</div>';
    return '<ul class="itsm-events">' + list.map(function (e) {
      var vis = e.visibility === "public" ? '<span class="vis public">公开</span>' :
        (e.kind === "comment" || e.kind === "note" ? '<span class="vis">内部</span>' : "");
      var body = e.body ? '<div class="itsm-ev-body">' + esc(e.body) + "</div>" : "";
      var meta = e.meta && typeof e.meta === "object" && Object.keys(e.meta).length
        ? '<div class="itsm-ev-meta">' + esc(JSON.stringify(e.meta)) + "</div>" : "";
      return '<li class="itsm-ev"><span class="itsm-ev-ico" aria-hidden="true">' +
        esc(iconFor(e.kind)) + '</span><div class="itsm-ev-main"><div class="itsm-ev-head">' +
        "<b>" + esc(e.actor || "system") + "</b><span>" +
        esc(EVENT_LABEL[e.kind] || e.kind) + "</span>" + vis + "<span>" +
        esc(fmtTime(e.at)) + "</span></div>" + body + meta + "</div></li>";
    }).join("") + "</ul>";
  }

  function iconFor(kind) {
    var map = {
      created: "+", transition: "→", assigned: "◎", comment: "“",
      note: "✎", reply: "↩", attachment: "📎", sla_breach: "!",
      csat: "★", legacy: "≡", auto_close: "⏱"
    };
    return map[kind] || "·";
  }

  function relationsHtml(d) {
    var out = [];
    if (d.alert_id) {
      out.push('<div class="itsm-rel-item"><span class="ico">' +
        (window.DS && DS.icon ? DS.icon("bell", 15) : "🔔") + '</span><div class="txt"><b>来源告警</b>' +
        "<span>" + esc(d.alert_id) + '</span><a href="#" data-act="gotoAlert">打开告警处置台 →</a></div></div>');
    }
    if (d.ci && d.ci.ci) {
      var ci = d.ci.ci || {};
      out.push('<div class="itsm-rel-item"><span class="ico">' +
        (window.DS && DS.icon ? DS.icon("server", 15) : "▣") + '</span><div class="txt"><b>' +
        esc(ci.name || ci.id || d.ci_id) + "</b><span>" + esc(ci.model_name || ci.model_key || "") +
        " · " + esc(ci.status || "") + '</span><a href="/cmdb-console?ci=' +
        encodeURIComponent(d.ci_id || ci.id || "") + '" target="_blank" rel="noopener">查看 CI 与影响面 →</a>' +
        ((d.ci.rels || []).length ? '<div class="sub" style="margin-top:4px">关联 ' +
          d.ci.rels.length + " 个配置项</div>" : "") + "</div></div>");
    } else if (d.ci_id) {
      out.push('<div class="itsm-rel-item"><span class="ico">▣</span><div class="txt"><b>关联 CI</b>' +
        "<span>" + esc(d.ci_id) + '</span><a href="/cmdb-console?ci=' +
        encodeURIComponent(d.ci_id) + '" target="_blank" rel="noopener">查看 CI →</a></div></div>');
    }
    (d.links || []).forEach(function (l) {
      if (l.ref_type === "ci") return;
      out.push('<div class="itsm-rel-item"><span class="ico">🔗</span><div class="txt"><b>' +
        esc(l.label || l.ref_type + " " + l.ref_id) + "</b><span>" +
        esc(l.link_type || l.ref_type) + " · " + esc(l.ref_id) + "</span></div></div>");
    });
    return out.length ? out.join("") : '<div class="itsm-empty">暂无关联对象</div>';
  }

  function knowledgeHtml(kb) {
    if (!kb) return '<div class="itsm-empty">暂无知识推荐</div>';
    if (kb.status === "missing") return '<div class="itsm-empty">知识源未接入，未产生推荐</div>';
    if (kb.status === "error") return '<div class="itsm-empty">知识源不可用：' + esc(kb.error || "读取失败") + "</div>";
    var recs = kb.recommendations || [];
    if (!recs.length) return '<div class="itsm-empty">无匹配推荐（仅引用真实来源，不臆造）</div>';
    return '<ul class="itsm-kb-list">' + recs.map(function (r) {
      var ev = r.evidence || {};
      var ref = ev.reference || [ev.kind, ev.id, ev.version].filter(Boolean).join(":");
      var sim = r.similarity && typeof r.similarity.total === "number"
        ? " · 相似度 " + r.similarity.total.toFixed(3) : "";
      return "<li><b>" + esc(r.title || "推荐") + "</b>" +
        (r.detail ? "<p>" + esc(r.detail) + "</p>" : "") +
        '<div class="ev">依据：' + esc(ref || "未知") + sim + " · 仅引用，未执行</div></li>";
    }).join("") + "</ul>";
  }

  function csatHtml(d) {
    if (d.status !== "closed") {
      return '<div class="itsm-note">工单关闭后由上报人进行满意度评价（一单一评）。</div>';
    }
    if (Number(d.csat_score || 0) > 0) {
      var n = Math.max(1, Math.min(5, Number(d.csat_score)));
      var stars = "";
      for (var i = 1; i <= 5; i++) stars += '<span style="color:' +
        (i <= n ? "var(--ds-warn)" : "var(--ds-line)") + '">★</span>';
      return '<div class="itsm-csat"><div>满意度 ' + stars + ' <b>' + n +
        ".0</b></div>" + (d.csat_comment ? '<p class="itsm-note">' + esc(d.csat_comment) + "</p>" : "") + "</div>";
    }
    if (!d.csat_allowed) {
      return '<div class="itsm-note">仅上报人或管理员可评价该工单。</div>';
    }
    return '<div class="itsm-csat"><div class="itsm-stars" id="csatStars" role="group" aria-label="满意度评分">' +
      [1, 2, 3, 4, 5].map(function (n) {
        return '<button type="button" data-act="star" data-score="' + n + '" aria-label="' + n +
          ' 分" class="' + (n <= state.selectedScore ? "lit" : "") + '">★</button>';
      }).join("") + '</div><span class="score" id="csatScoreText">' +
      (state.selectedScore ? state.selectedScore + " / 5" : "请选择 1-5 分") + "</span>" +
      '<textarea id="csatComment" placeholder="补充评价（可选）"></textarea>' +
      '<div class="row"><span></span><button type="button" class="v2-btn pri" data-act="csatSubmit">提交评价</button></div></div>';
  }

  function drawerHtml(d) {
    var now = Date.now();
    var form = d.form_data || {};
    var chips = Object.keys(form).filter(function (k) {
      return form[k] !== "" && form[k] != null;
    }).map(function (k) {
      return "<span><b>" + esc(FIELD_LABEL[k] || k) + "</b> " + esc(form[k]) + "</span>";
    }).join("");
    return '<div class="itsm-actions">' + actionButtons(d) + "</div>" +
      '<div class="itsm-sec"><h3>基本信息</h3><div class="itsm-info-grid">' +
      kv("上报人", d.reporter || "—") + kv("负责人", d.assignee || "未分派") +
      kv("队列", d.queue ? d.queue.name : (d.queue_id || "未入队")) +
      kv("来源", SOURCE_LABEL[d.source] || d.source || "—") +
      kv("创建时间", fmtTime(d.created)) + kv("更新时间", fmtTime(d.updated)) +
      kv("首次响应", d.first_response_at || "—") +
      kv("解决时间", d.resolved_at || "—") + kv("关闭时间", d.closed_at || "—") +
      kv("暂停累计", fmtMin(d.pause_total)) + kv("版本", d.version || 1) +
      kv("当前值班", oncallText()) + "</div>" +
      (chips ? '<div class="itsm-formdata">' + chips + "</div>" : "") +
      (d.description ? '<p class="itsm-note" style="white-space:pre-wrap">' + esc(d.description) + "</p>" : "") +
      "</div>" +
      '<div class="itsm-sec"><h3>SLA 计时</h3>' +
      slaLine("response", "响应 SLA", d.sla && d.sla.response, now) +
      slaLine("resolve", "解决 SLA", d.sla && d.sla.resolve, now) +
      '<div class="itsm-sla-meta">策略：' + esc((d.sla && d.sla.policy && d.sla.policy.name) || "默认 SLA") +
      " · 响应 " + esc(fmtMin(d.sla && d.sla.policy && d.sla.policy.response_min)) +
      " / 解决 " + esc(fmtMin(d.sla && d.sla.policy && d.sla.policy.resolve_min)) +
      ((d.sla && d.sla.policy && d.sla.policy.pause_on_pending) ? " · 待验证暂停" : "") + "</div></div>" +
      '<div class="itsm-sec"><h3>评论与回复</h3><div class="itsm-comment">' +
      '<textarea id="cmtBody" placeholder="输入评论；公开回复会触发首次响应计时并通知上报人"></textarea>' +
      '<div class="row"><select id="cmtVisibility"><option value="internal">内部备注</option>' +
      '<option value="public">公开回复</option></select>' +
      '<button type="button" class="v2-btn pri" data-act="comment">提交</button></div></div></div>' +
      '<div class="itsm-sec"><h3>时间线</h3>' + eventsHtml(d.events) + "</div>" +
      '<div class="itsm-sec"><h3>关联对象</h3><div class="itsm-rel">' + relationsHtml(d) + "</div></div>" +
      '<div class="itsm-sec"><h3>知识推荐</h3>' + knowledgeHtml(d.knowledge) + "</div>" +
      '<div class="itsm-sec"><h3>满意度</h3>' + csatHtml(d) + "</div>";
  }

  function kv(label, value) {
    return '<div class="itsm-kv"><label>' + esc(label) + "</label><b>" + esc(value) + "</b></div>";
  }

  function oncallText() {
    var on = (state.meta && state.meta.oncall) || {};
    var p = on.primary, b = on.backup;
    function name(v) {
      if (!v) return "";
      return typeof v === "object" ? (v.current || v.user || v.name || "") : String(v);
    }
    var parts = [];
    if (name(p)) parts.push("主 " + name(p));
    if (name(b)) parts.push("备 " + name(b));
    return parts.join(" · ") || "未排班";
  }

  async function loadDrawer(id) {
    var seq = ++state.detailSeq;
    var body = $("drawerBody");
    body.innerHTML = '<div class="itsm-loading">加载工单详情…</div>';
    try {
      var d = await api("ticket?id=" + encodeURIComponent(id));
      if (seq !== state.detailSeq) return;
      state.detail = d;
      state.selectedScore = 0;
      $("drawerCode").textContent = d.code || d.id || "—";
      $("drawerTitle").textContent = d.title || "工单详情";
      $("drawerBadges").innerHTML = typeBadge(d.type) + priorityBadge(d.priority) +
        statusBadge(d.status) +
        (d.queue ? '<span class="itsm-type">' + esc(d.queue.name) + "</span>" : "");
      body.innerHTML = drawerHtml(d);
      tickSla();
    } catch (ex) {
      if (seq !== state.detailSeq) return;
      body.innerHTML = '<div class="itsm-error">加载失败：' + esc(ex.message || ex) +
        ' <button type="button" class="v2-btn sm" data-act="refreshDrawer">重试</button></div>';
    }
  }

  async function openDrawer(id) {
    if (!id) return;
    state.detail = null;
    $("drawerMask").classList.add("on");
    $("drawer").classList.add("on");
    $("drawer").setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
    await loadDrawer(id);
  }

  function closeDrawer() {
    state.detailSeq++;
    $("drawerMask").classList.remove("on");
    $("drawer").classList.remove("on");
    $("drawer").setAttribute("aria-hidden", "true");
    document.body.style.overflow = "";
    state.detail = null;
    state.selectedScore = 0;
  }

  async function postComment() {
    var ta = $("cmtBody");
    if (!ta) return;
    var text = ta.value.trim();
    if (!text) { toast("请输入评论内容", true); return; }
    var vis = $("cmtVisibility") ? $("cmtVisibility").value : "internal";
    var btn = $("drawerBody").querySelector('[data-act="comment"]');
    if (btn) { btn.disabled = true; btn.textContent = "提交中…"; }
    try {
      await api("ticket/event", { body: {
        id: state.detail.id, kind: vis === "public" ? "reply" : "note",
        body: text, visibility: vis
      } });
      toast(vis === "public" ? "公开回复已发送" : "内部备注已保存");
      await loadDrawer(state.detail.id);
      await refreshActive();
    } catch (ex) {
      toast(ex.message || String(ex), true);
    } finally {
      if (btn && document.body.contains(btn)) { btn.disabled = false; btn.textContent = "提交"; }
    }
  }

  async function submitCsat() {
    if (!state.selectedScore) { toast("请先选择 1-5 分", true); return; }
    var comment = $("csatComment") ? $("csatComment").value.trim() : "";
    var btn = $("drawerBody").querySelector('[data-act="csatSubmit"]');
    if (btn) { btn.disabled = true; btn.textContent = "提交中…"; }
    try {
      await api("ticket/csat", { body: { id: state.detail.id, score: state.selectedScore, comment: comment } });
      toast("感谢评价");
      await loadDrawer(state.detail.id);
    } catch (ex) {
      toast(ex.message || String(ex), true);
      if (btn && document.body.contains(btn)) { btn.disabled = false; btn.textContent = "提交评价"; }
    }
  }

  function gotoAlert(alertId) {
    var payload = {
      type: "ops:navigate", src: location.pathname, module: "alert", sub: "console",
      params: { id: alertId }
    };
    try {
      if (window.parent && window.parent !== window) window.parent.postMessage(payload, "*");
      else { toast("独立窗口模式：请从门户告警处置台查看 " + alertId, true); return; }
    } catch (ex) { toast("回链失败：" + ex.message, true); return; }
    toast("已请求打开来源告警");
  }

  async function runTick() {
    var r = await api("tick", { body: {} });
    toast("巡检完成：检查 " + Number(r.checked || 0) + "，自动关闭 " +
      Number(r.closed || 0) + "，SLA 违约 " + Number(r.breaches || 0));
    state.meta = null;
    await ensureMeta(true);
    await renderQueues($("itsmView"));
  }

  async function viewClick(e) {
    var tabBtn = e.target.closest("#itsmTabs [data-tab]");
    if (tabBtn) { await switchTab(tabBtn.getAttribute("data-tab")); return; }
    var act = e.target.closest("[data-act]");
    if (act) {
      var name = act.getAttribute("data-act");
      var id = act.getAttribute("data-id");
      if (act.disabled) return;
      try {
        if (name === "search") {
          readFilters(); state.page = 1;
          await renderTickets($("itsmView"));
        } else if (name === "reset") {
          state.filters = { status: "", type: "", priority: "", queue: "", assignee: "", keyword: "", overdue: false };
          state.page = 1;
          await renderTickets($("itsmView"));
        } else if (name === "new") {
          await openCreate();
        } else if (name === "newAlert") {
          await openAlertTicket();
        } else if (name === "refresh") {
          await render();
        } else if (name === "retry") {
          await render();
        } else if (name === "prev") {
          if (state.page > 1) { state.page--; await renderTickets($("itsmView")); }
        } else if (name === "next") {
          var pages = Math.max(1, Math.ceil(state.total / state.size));
          if (state.page < pages) { state.page++; await renderTickets($("itsmView")); }
        } else if (name === "btrans") {
          var from = (state.rows.filter(function (r) { return r.id === id; })[0] || {}).status || "";
          await doTransition(id, from, act.getAttribute("data-to"), "");
        } else if (name === "claim") {
          await claimTicket(id);
        } else if (name === "queueNew") {
          openQueueModal(null);
        } else if (name === "queueEdit") {
          var q = (state.queues || []).filter(function (x) { return x.id === id; })[0];
          openQueueModal(q || { id: id });
        } else if (name === "slaNew") {
          openSlaModal(null);
        } else if (name === "slaEdit") {
          var s = (state.slas || []).filter(function (x) { return x.id === id; })[0];
          openSlaModal(s || { id: id });
        } else if (name === "tick") {
          await runTick();
        } else if (name === "open") {
          openDrawer(id);
        }
      } catch (ex) {
        toast(ex.message || String(ex), true);
      }
      return;
    }
    var card = e.target.closest(".itsm-card[data-id]");
    if (card) { openDrawer(card.getAttribute("data-id")); return; }
    var row = e.target.closest("tr[data-id]");
    if (row && $("itsmView").contains(row)) {
      openDrawer(row.getAttribute("data-id"));
    }
  }

  async function viewKeydown(e) {
    var tabBtn = e.target.closest("#itsmTabs [data-tab]");
    if (tabBtn && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      await switchTab(tabBtn.getAttribute("data-tab"));
    }
  }

  async function drawerClick(e) {
    var act = e.target.closest("[data-act]");
    if (!act) return;
    var name = act.getAttribute("data-act");
    if (act.disabled) return;
    var d = state.detail;
    if (!d) return;
    try {
      if (name === "claim") await claimTicket(d.id);
      else if (name === "assign") openAssign(d);
      else if (name === "trans") await doTransition(d.id, d.status, act.getAttribute("data-to"), d.code);
      else if (name === "comment") await postComment();
      else if (name === "star") {
        state.selectedScore = Number(act.getAttribute("data-score")) || 0;
        $("drawerBody").querySelectorAll("#csatStars button").forEach(function (b) {
          b.classList.toggle("lit", Number(b.getAttribute("data-score")) <= state.selectedScore);
        });
        if ($("csatScoreText")) $("csatScoreText").textContent = state.selectedScore + " / 5";
      } else if (name === "csatSubmit") await submitCsat();
      else if (name === "refreshDrawer") await loadDrawer(d.id);
      else if (name === "gotoAlert") {
        e.preventDefault();
        gotoAlert(d.alert_id);
      }
    } catch (ex) {
      toast(ex.message || String(ex), true);
    }
  }

  function bindShell() {
    var tabs = $("itsmTabs");
    if (tabs) {
      tabs.addEventListener("click", viewClick);
      tabs.addEventListener("keydown", viewKeydown);
    }
    var view = $("itsmView");
    if (view) {
      view.addEventListener("click", viewClick);
      view.addEventListener("change", function (e) {
        if (e.target && e.target.id === "fSize") {
          state.size = Number(e.target.value) || 20;
          state.page = 1;
          renderTickets($("itsmView"));
        } else if (e.target && e.target.id === "statsRange") {
          state.statsRange = e.target.value;
          renderStats($("itsmView"));
        }
      });
    }
    var drawerBody = $("drawerBody");
    if (drawerBody) drawerBody.addEventListener("click", drawerClick);
    if ($("drawerClose")) $("drawerClose").addEventListener("click", closeDrawer);
    if ($("drawerMask")) $("drawerMask").addEventListener("click", closeDrawer);
    if ($("mOk")) $("mOk").addEventListener("click", submitModal);
    if ($("mCancel")) $("mCancel").addEventListener("click", closeModal);
    if ($("mClose")) $("mClose").addEventListener("click", closeModal);
    if ($("modalMask")) {
      $("modalMask").addEventListener("click", function (e) {
        if (e.target === $("modalMask")) closeModal();
      });
    }
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if ($("modalMask").classList.contains("on")) closeModal();
      else if ($("drawer").classList.contains("on")) closeDrawer();
    });
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) tickSla();
    });
  }

  function bootTheme() {
    if (window.DS) {
      if (DS.initBrand) { try { DS.initBrand(); } catch (ex) { /* 忽略 */ } }
      if (DS.bindThemeBridge) DS.bindThemeBridge();
    } else {
      window.addEventListener("message", function (e) {
        if (!e.data || e.data.type !== "ops:theme") return;
        document.documentElement.setAttribute("data-theme",
          e.data.theme === "dark" ? "dark" : "light");
      });
    }
  }

  async function boot() {
    bootTheme();
    if (qs.get("solo")) document.body.classList.add("itsm-solo");
    state.tab = currentTab();
    setTabUI();
    bindShell();
    startTicker();
    try {
      await Promise.all([loadMe(), ensureMeta()]);
    } catch (ex) {
      viewError($("itsmView"), ex);
      return;
    }
    state.booted = true;
    await render();
    var deep = qs.get("ticket");
    if (deep) openDrawer(deep);
  }

  window.ITSM = {
    state: state, api: api, esc: esc, priorityFor: priorityFor,
    slaAnchor: slaAnchor, slaValue: slaValue, tickSla: tickSla,
    render: render, switchTab: switchTab, currentTab: currentTab,
    openDrawer: openDrawer, closeDrawer: closeDrawer,
    openCreate: openCreate, openAlertTicket: openAlertTicket,
    openQueueModal: openQueueModal, openSlaModal: openSlaModal,
    openModal: openModal, closeModal: closeModal,
    toast: toast, fmtMin: fmtMin
  };

  boot();
})();
