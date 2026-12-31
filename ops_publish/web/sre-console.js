/* ==========================================================================
 * sre-console.js —— R4.3 SRE 服务与策略控制台（原生 JS，无第三方依赖）
 * 五个分区：?sec=matrix|escalation|catalog|slo|postmortem
 * 依赖：ds-tokens.js（主题桥 / 三态工厂）、confirm-modal.js（应用内确认）、
 *       icons.js（可选图标）。所有动态文本经 esc() 转义。
 * 写操作统一：busy 防重 + confirmModal 确认 + 失败保留输入。
 * ========================================================================== */
(function (global) {
  "use strict";

  var IMPACTS = ["low", "medium", "high", "critical"];
  var URGENCIES = IMPACTS;
  var SEVS = ["SEV1", "SEV2", "SEV3", "SEV4"];
  var SECS = ["matrix", "escalation", "catalog", "slo", "postmortem"];
  var LEVEL_CN = { low: "低", medium: "中", high: "高", critical: "紧急" };
  var SEC_CN = {
    matrix: "严重度矩阵", escalation: "升级策略", catalog: "服务目录",
    slo: "SLO 卡片", postmortem: "复盘模板"
  };
  var STATE_CN = {
    healthy: "健康", at_risk: "有风险", breached: "预算耗尽", unknown: "未知"
  };
  var QUALITY_CN = { fresh: "新鲜", degraded: "降级", unknown: "未知" };
  var CHANNELS = ["站内信", "电话", "短信", "邮件", "Webhook"];
  var ROLE_FALLBACK = ["租户管理员", "运维值班员"];
  var DEFAULT_MATRIX = {
    "low|low": "SEV4", "low|medium": "SEV4", "low|high": "SEV3", "low|critical": "SEV3",
    "medium|low": "SEV4", "medium|medium": "SEV3", "medium|high": "SEV3", "medium|critical": "SEV2",
    "high|low": "SEV3", "high|medium": "SEV3", "high|high": "SEV2", "high|critical": "SEV1",
    "critical|low": "SEV3", "critical|medium": "SEV2", "critical|high": "SEV1", "critical|critical": "SEV1"
  };
  var DEFAULT_DEFS = {
    SEV1: { response_min: 5, announce_min: 15, notify_roles: ["租户管理员", "运维值班员"] },
    SEV2: { response_min: 15, announce_min: 30, notify_roles: ["租户管理员", "运维值班员"] },
    SEV3: { response_min: 60, announce_min: 120, notify_roles: ["运维值班员"] },
    SEV4: { response_min: 240, announce_min: 540, notify_roles: ["运维值班员"] }
  };

  var S = {
    sec: "matrix",
    busy: {},
    loading: {},
    loaded: {},
    matrix: null,
    matrixSnapshot: null,
    cells: null,
    defs: null,
    matrixDirty: false,
    matrixError: "",
    selectedCell: "",
    policies: [],
    policyService: "",
    ackRef: "",
    ackResult: null,
    preview: null,
    catalog: null,
    catalogArchived: false,
    slo: null,
    templates: null,
    templateKey: "",
    pmResult: null,
    editingPolicy: null,
    modalKind: "",
    modalCtrl: null,
    classifyImpact: "high",
    classifyUrgency: "critical",
    classify: null
  };
  var toastTimer = null;

  /* ---------------------------------------------------------------- 基础工具 */
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  /* R7 C/D 批 OpsKit 收敛（双保险）：ops-kit.js 已加载时优先复用 esc 单实现
   * （纯函数等价替换）；C 批未产出时本地实现兜底，不硬依赖 C 批时序 */
  esc = (global.OpsKit && global.OpsKit.esc) || esc;
  function $(id) { return document.getElementById(id); }
  function clone(value) {
    if (value == null) return value;
    try { return JSON.parse(JSON.stringify(value)); } catch (e) { return value; }
  }
  function hit(event, selector) {
    var target = event && event.target;
    return target && target.closest ? target.closest(selector) : null;
  }
  function num(value, fallback) {
    var n = Number(value);
    return isFinite(n) ? n : fallback;
  }
  function isInt(value) {
    return typeof value === "number" && isFinite(value) && Math.floor(value) === value;
  }
  function fmtTs(value) {
    if (value == null || value === "") return "—";
    var date;
    if (typeof value === "number" || /^\d+(\.\d+)?$/.test(String(value))) {
      var ts = Number(value);
      if (!isFinite(ts)) return String(value);
      if (ts > 1e12) ts = ts / 1000;
      date = new Date(ts * 1000);
    } else {
      date = new Date(value);
    }
    if (isNaN(date.getTime())) return String(value);
    try {
      return date.toLocaleString("zh-CN", {
        hour12: false, month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit"
      });
    } catch (e) { return String(value); }
  }
  function fmtNum(value, fallback) {
    if (value == null || value === "") return fallback == null ? "—" : fallback;
    var n = Number(value);
    if (!isFinite(n)) return fallback == null ? "—" : fallback;
    if (Math.abs(n) >= 10000) return (n / 10000).toFixed(1) + " 万";
    if (Math.abs(n) >= 100) return n.toFixed(0);
    if (Math.abs(n) >= 10) return n.toFixed(1);
    return n.toFixed(2).replace(/\.?0+$/, "");
  }
  function fmtPct(value) {
    if (value == null || value === "") return "未知";
    var n = Number(value);
    return isFinite(n) ? n + "%" : "未知";
  }
  function announceText(minutes) {
    return num(minutes, 0) === 540 ? "次日 09:00" : minutes + " 分";
  }
  function slaText(cell) {
    return "确认 " + cell.response_min + " 分 · 通告 " + announceText(cell.announce_min);
  }
  function sevClass(sev) { return "sev-" + String(sev || "SEV4").slice(3); }
  function normalizeSev(value) {
    var sev = String(value || "").toUpperCase();
    return SEVS.indexOf(sev) >= 0 ? sev : "SEV4";
  }
  function stateClass(state) {
    if (state === "healthy") return "is-ok";
    if (state === "at_risk") return "is-warn";
    if (state === "breached") return "is-bad";
    return "is-muted";
  }
  function qualityClass(quality) {
    if (quality === "fresh") return "is-ok";
    if (quality === "degraded") return "is-warn";
    return "is-muted";
  }
  function stateCn(state) { return STATE_CN[state] || state || "未知"; }
  function qualityCn(quality) { return QUALITY_CN[quality] || quality || "未知"; }
  function safeUrl(value) {
    var text = String(value || "");
    return /^\/(?!\/)/.test(text) ? text : "";
  }
  function ico(name, size) {
    return global.DS && global.DS.icon ? global.DS.icon(name, size || 14) : "";
  }

  function localToast(message, bad) {
    var el = $("sreToast");
    if (!el) return;
    el.textContent = String(message == null ? "" : message);
    el.classList.toggle("bad", !!bad);
    el.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove("show"); }, 2600);
  }

  /* R7 C/D 批 toast 单 DOM 收敛（双保险）：OpsKit.toast 存在时委托其提示
   * （message/bad 语义保持，提示 DOM 由 OpsKit 单例管理）；未加载或委托异常时
   * 回退本地 sreToast，避免与 C 批签名差异阻断提示 */
  var opsToast = global.OpsKit && global.OpsKit.toast;
  var toast = typeof opsToast === "function"
    ? function (message, bad) {
        try { opsToast(message, !!bad); }
        catch (e) { localToast(message, bad); }
      }
    : localToast;

  function api(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || "GET", credentials: "same-origin" };
    if (opts.body !== undefined) {
      init.headers = { "Content-Type": "application/json" };
      init.body = JSON.stringify(opts.body);
    }
    return global.fetch(path, init).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (data) {
        if (!res.ok || (data && data.ok === false)) {
          throw new Error((data && (data.error || data.message)) || ("HTTP " + res.status));
        }
        return data;
      });
    });
  }

  function ask(title, message, danger, okLabel) {
    if (typeof global.confirmModal === "function") {
      return global.confirmModal(title, message, !!danger, okLabel);
    }
    return Promise.resolve(true);
  }

  /* 确认弹窗本身也防重：双击只保留一个确认框，避免首个 Promise 悬挂 */
  function reserveConfirm(key) {
    if (S.busy[key]) return false;
    S.busy[key] = true;
    return true;
  }
  function releaseConfirm(key) { S.busy[key] = false; }

  function withBusy(key, button, work) {
    if (S.busy[key]) return Promise.resolve(undefined);
    S.busy[key] = true;
    if (button) {
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
    }
    function done() {
      S.busy[key] = false;
      if (button) {
        button.disabled = false;
        button.removeAttribute("aria-busy");
      }
    }
    var result;
    try {
      result = work();
    } catch (err) {
      done();
      return Promise.reject(err);
    }
    return Promise.resolve(result).then(function (value) {
      done();
      return value;
    }, function (err) {
      done();
      throw err;
    });
  }

  function loadingBlock(text) {
    return '<div class="v2-loading">' + esc(text || "加载中…") + "</div>";
  }
  function errorBlock(sec, message) {
    return '<div class="sre-state error" role="alert">' +
      '<span class="t">' + esc(SEC_CN[sec] || "数据") + "加载失败</span>" +
      esc(message || "请稍后重试") +
      '<div><button type="button" class="v2-btn sm" data-act="retry" data-sec="' +
      esc(sec) + '">重试</button></div></div>';
  }

  function renderHead(label, metric, updated) {
    var a = $("sreHeadSource"), b = $("sreHeadMetric"), c = $("sreHeadUpdated");
    if (a) a.textContent = label || "—";
    if (b) b.textContent = metric || "—";
    if (c) c.textContent = updated || "—";
  }

  /* ---------------------------------------------------------------- 分区切换 */
  function setSectionParam(sec) {
    try {
      var url = new URL(global.location.href);
      url.searchParams.set("sec", sec);
      global.history.replaceState(null, "", url.toString());
    } catch (e) { /* file:// 或受限环境忽略 */ }
  }

  function switchSection(sec, opts) {
    opts = opts || {};
    if (SECS.indexOf(sec) < 0) sec = "matrix";
    S.sec = sec;
    SECS.forEach(function (name) {
      var panel = $("sec-" + name);
      if (panel) panel.hidden = name !== sec;
      var tab = document.querySelector('#sreTabs [data-sec="' + name + '"]');
      if (tab) {
        var on = name === sec;
        tab.classList.toggle("on", on);
        tab.setAttribute("aria-selected", on ? "true" : "false");
        tab.tabIndex = on ? 0 : -1;
      }
    });
    if (!opts.skipUrl) setSectionParam(sec);
    loadSection(sec, !!opts.force);
  }

  function loadSection(sec, force) {
    if (S.loading[sec]) return;
    if (S.loaded[sec] && !force) return;
    if (sec === "matrix") return loadMatrix();
    if (sec === "escalation") return loadEscalation();
    if (sec === "catalog") return loadCatalog();
    if (sec === "slo") return loadSlo();
    if (sec === "postmortem") return loadPostmortem();
    return undefined;
  }

  /* ---------------------------------------------------------------- 严重度矩阵 */
  function applyMatrixPayload(payload) {
    payload = payload || {};
    S.matrix = clone(payload);
    S.matrixSnapshot = clone(payload);
    S.cells = {};
    var indexed = {};
    (payload.matrix || []).forEach(function (cell) {
      if (cell && IMPACTS.indexOf(cell.impact) >= 0 && URGENCIES.indexOf(cell.urgency) >= 0) {
        indexed[cell.impact + "|" + cell.urgency] = cell;
      }
    });
    IMPACTS.forEach(function (impact) {
      URGENCIES.forEach(function (urgency) {
        var key = impact + "|" + urgency;
        var fallback = ((payload.grid || {})[impact] || {})[urgency] || DEFAULT_MATRIX[key] || "SEV4";
        var raw = indexed[key] || { impact: impact, urgency: urgency, severity: fallback };
        S.cells[key] = {
          impact: impact,
          urgency: urgency,
          severity: normalizeSev(raw.severity || fallback),
          response_min: num(raw.response_min, 30),
          announce_min: num(raw.announce_min, 60),
          notify_roles: Array.isArray(raw.notify_roles) ? raw.notify_roles.slice() : [],
          enabled: raw.enabled !== false
        };
      });
    });
    S.defs = {};
    (payload.severities || []).forEach(function (def) {
      if (def && SEVS.indexOf(def.severity) >= 0) {
        S.defs[def.severity] = {
          response_min: num(def.response_min, 30),
          announce_min: num(def.announce_min, 60),
          notify_roles: Array.isArray(def.notify_roles) ? def.notify_roles.slice() : []
        };
      }
    });
    SEVS.forEach(function (sev) {
      if (!S.defs[sev]) {
        S.defs[sev] = {
          response_min: DEFAULT_DEFS[sev].response_min,
          announce_min: DEFAULT_DEFS[sev].announce_min,
          notify_roles: DEFAULT_DEFS[sev].notify_roles.slice()
        };
      }
    });
    Object.keys(S.cells).forEach(function (key) {
      var cell = S.cells[key], def = S.defs[cell.severity];
      if (def) {
        cell.response_min = def.response_min;
        cell.announce_min = def.announce_min;
        cell.notify_roles = def.notify_roles.slice();
      }
    });
    S.selectedCell = "";
    S.matrixDirty = false;
    S.matrixError = "";
  }

  function loadMatrix() {
    if (S.loading.matrix) return;
    S.loading.matrix = true;
    var panel = $("sec-matrix");
    if (panel) panel.innerHTML = loadingBlock("正在加载严重度矩阵…");
    api("/api/ext/sre/severity/matrix").then(function (data) {
      applyMatrixPayload(data);
      S.loaded.matrix = true;
      renderMatrix();
    }).catch(function (err) {
      renderSectionError("matrix", err.message);
    }).then(function () {
      S.loading.matrix = false;
    });
  }

  function renderSectionError(sec, message) {
    var panel = $("sec-" + sec);
    if (panel) panel.innerHTML = errorBlock(sec, message);
    renderHead(SEC_CN[sec] || "SRE", "加载失败", "—");
  }

  function countCellsBySev(sev) {
    return Object.keys(S.cells || {}).filter(function (key) {
      return S.cells[key].severity === sev;
    }).length;
  }

  function roleSuggestions() {
    var seen = {};
    var out = [];
    function add(role) {
      var text = String(role == null ? "" : role).trim();
      if (text && !seen[text]) { seen[text] = 1; out.push(text); }
    }
    ROLE_FALLBACK.forEach(add);
    SEVS.forEach(function (sev) { ((S.defs || {})[sev] || {}).notify_roles && ((S.defs || {})[sev].notify_roles || []).forEach(add); });
    (S.policies || []).forEach(function (policy) {
      (policy.steps || []).forEach(function (step) { add(step.role); });
    });
    return out;
  }

  function matrixStateText() {
    return S.matrixDirty ? "；存在未保存修改。" : "；与最近一次加载一致。";
  }

  function cellTitle(impact, urgency, cell) {
    return "影响 " + LEVEL_CN[impact] + " / 紧急度 " + LEVEL_CN[urgency] +
      "：" + cell.severity + "（" + slaText(cell) + "）";
  }

  function cellHtml(impact, urgency) {
    var key = impact + "|" + urgency;
    var cell = S.cells[key];
    var selected = S.selectedCell === key;
    return '<td><button type="button" class="sre-cell ' + sevClass(cell.severity) +
      (selected ? " sel" : "") + '" data-cell="' + key + '" data-impact="' + impact +
      '" data-urgency="' + urgency + '" data-sev="' + cell.severity +
      '" aria-pressed="' + (selected ? "true" : "false") +
      '" title="' + esc(cellTitle(impact, urgency, cell)) + '">' +
      '<span class="sre-sev">' + esc(cell.severity) + "</span>" +
      '<span class="sre-sla">' + esc(slaText(cell)) + "</span></button></td>";
  }

  function pickerHtml() {
    if (!S.selectedCell || !S.cells[S.selectedCell]) {
      return '<div class="sre-hint">点击矩阵任意单元格，再在下方选择 SEV；修改 SEV 会同步该档位的确认/通告时限与通知角色。</div>';
    }
    var parts = S.selectedCell.split("|");
    return '<div class="sre-picker" id="sreCellPicker">' +
      '<div class="sre-picker-info">已选：影响 <b>' + LEVEL_CN[parts[0]] +
      "</b> · 紧急度 <b>" + LEVEL_CN[parts[1]] + "</b></div>" +
      '<div class="sre-picker-btns">' + SEVS.map(function (sev) {
        return '<button type="button" class="sre-pick ' + sevClass(sev) +
          '" data-pick-sev="' + sev + '">' + sev + "</button>";
      }).join("") + "</div></div>";
  }

  function defCardHtml(sev) {
    var def = S.defs[sev];
    return '<div class="sre-def ' + sevClass(sev) + '" data-def-card="' + sev + '">' +
      '<div class="sre-def-head"><span class="sre-sev">' + sev + "</span>" +
      '<span class="v2-muted">' + countCellsBySev(sev) + " 个单元格</span></div>" +
      '<label class="sre-fld">确认时限（分钟）' +
      '<input class="v2-in sre-num" type="number" min="0" max="525600" ' +
      'data-def-sev="' + sev + '" data-def-field="response_min" value="' +
      esc(def.response_min) + '"></label>' +
      '<label class="sre-fld">通告时限' +
      (sev === "SEV4" ? "（540 分 = 次日 09:00）" : "（分钟）") +
      '<input class="v2-in sre-num" type="number" min="0" max="525600" ' +
      'data-def-sev="' + sev + '" data-def-field="announce_min" value="' +
      esc(def.announce_min) + '"></label>' +
      '<label class="sre-fld">通知角色（逗号分隔）' +
      '<input class="v2-in" type="text" data-def-sev="' + sev +
      '" data-def-field="notify_roles" value="' +
      esc((def.notify_roles || []).join(", ")) + '"></label></div>';
  }

  function classifyResultHtml() {
    var result = S.classify;
    if (!result) return "选择影响与紧急度后试算，结果不写入策略。";
    if (result.error) return '<span class="sre-bad">试算失败：' + esc(result.error) + "</span>";
    return '<div class="sre-result-main"><span class="sre-sev ' + sevClass(result.severity) +
      '">' + esc(result.severity) + "</span>" +
      "<b>影响 " + LEVEL_CN[result.impact] + " · 紧急度 " + LEVEL_CN[result.urgency] + "</b>" +
      "<span>确认 " + esc(fmtNum(result.response_min, "—")) + " 分 · 通告 " +
      esc(result.announce_mode === "next_day_09:00" ? "次日 09:00" : fmtNum(result.announce_min, "—") + " 分") +
      "</span><span>命中策略：" + esc(result.policy === "tenant" ? "租户覆盖" : "平台默认") +
      "</span><span>通知角色：" + esc((result.notify_roles || []).join("、") || "—") + "</span></div>";
  }

  function renderMatrix() {
    if (!S.cells || !S.defs) return;
    var panel = $("sec-matrix");
    if (!panel) return;
    var source = S.matrix && S.matrix.source === "tenant_overrides" ? "租户覆盖" : "平台默认";
    var updated = S.matrix && S.matrix.updated ? fmtTs(S.matrix.updated) : "未记录";
    var roles = roleSuggestions();
    var html = '<div class="v2-panel">' +
      '<div class="sre-toolbar"><div class="sre-toolbar-main"><b>4×4 严重度矩阵</b> ' +
      '影响范围 × 紧急度组合，共 16 格。来源：' + esc(source) +
      '<span id="sreMatrixState">' + matrixStateText() + "</span></div>" +
      '<div class="sre-toolbar-actions">' +
      '<span class="v2-tag ' + (S.matrixDirty ? "warn" : "gray") + '">' +
      (S.matrixDirty ? "未保存" : "已同步") + "</span>" +
      '<button type="button" class="v2-btn" data-act="reset-matrix">' + ico("refresh") + " 重置</button>" +
      '<button type="button" class="v2-btn pri" data-act="save-matrix"' +
      (S.matrixDirty ? "" : " disabled") + ">保存矩阵</button>" +
      "</div></div>";
    if (S.matrixError) {
      html += '<div class="sre-alert" role="alert"><span>' + esc(S.matrixError) +
        '</span><button type="button" class="v2-btn sm" data-act="save-matrix">重试保存</button></div>';
    }
    html += '<div class="sre-matrix-scroll"><table class="sre-matrix" aria-label="严重度矩阵">' +
      '<caption class="sre-sr">行为影响范围，列为紧急度，格内为严重度与时限</caption><thead><tr>' +
      "<th scope=\"col\">影响 \\ 紧急度</th>" + URGENCIES.map(function (urgency) {
        return '<th scope="col">' + LEVEL_CN[urgency] + "</th>";
      }).join("") + "</tr></thead><tbody>";
    IMPACTS.forEach(function (impact) {
      html += '<tr><th scope="row">' + LEVEL_CN[impact] + "</th>" +
        URGENCIES.map(function (urgency) { return cellHtml(impact, urgency); }).join("") +
        "</tr>";
    });
    html += "</tbody></table></div>" + pickerHtml() + "</div>";

    html += '<div class="v2-panel"><h2>SEV 定义与时限</h2>' +
      '<p class="hint">修改某档位的时限/角色后会同步到该 SEV 的所有单元格；保存时后端还会校验确认 ≤ 通告、且时限随严重度递减单调放宽。</p>' +
      '<div class="sre-def-grid">' + SEVS.map(defCardHtml).join("") + "</div>" +
      '<datalist id="sreRoleList">' + roles.map(function (role) {
        return '<option value="' + esc(role) + '"></option>';
      }).join("") + "</datalist></div>";

    html += '<div class="v2-panel"><h2>严重度试算器</h2>' +
      '<p class="hint">调用 severity/classify 纯函数试算，不落库；保存矩阵后结果会随策略变化。</p>' +
      '<div class="sre-inline-form">' +
      '<label class="sre-fld">影响范围<select class="v2-sel" id="sreClassifyImpact">' +
      IMPACTS.map(function (value) {
        return '<option value="' + value + '"' +
          (S.classifyImpact === value ? " selected" : "") + ">" + LEVEL_CN[value] + "</option>";
      }).join("") + "</select></label>" +
      '<label class="sre-fld">紧急度<select class="v2-sel" id="sreClassifyUrgency">' +
      URGENCIES.map(function (value) {
        return '<option value="' + value + '"' +
          (S.classifyUrgency === value ? " selected" : "") + ">" + LEVEL_CN[value] + "</option>";
      }).join("") + "</select></label>" +
      '<button type="button" class="v2-btn pri" id="sreClassifyBtn" data-act="classify">试算</button>' +
      "</div>" +
      '<div class="sre-result" id="sreClassifyResult" aria-live="polite">' +
      classifyResultHtml() + "</div></div>";

    panel.innerHTML = html;
    renderHead("严重度矩阵", "16 个组合 · 来源 " + source, updated);
  }

  function selectCell(key) {
    S.selectedCell = key;
    renderMatrix();
  }

  function pickSeverity(sev) {
    if (!S.selectedCell || !S.cells[S.selectedCell]) {
      toast("请先点击矩阵中的一个单元格", true);
      return;
    }
    var def = S.defs[sev];
    var cell = S.cells[S.selectedCell];
    cell.severity = sev;
    cell.response_min = def.response_min;
    cell.announce_min = def.announce_min;
    cell.notify_roles = def.notify_roles.slice();
    cell.enabled = true;
    S.matrixDirty = true;
    S.matrixError = "";
    renderMatrix();
  }

  function collectMatrixEdits() {
    if (!S.cells || !S.defs) return;
    Array.prototype.forEach.call(document.querySelectorAll("[data-def-sev]"), function (el) {
      var sev = el.getAttribute("data-def-sev");
      var field = el.getAttribute("data-def-field");
      var def = S.defs[sev];
      if (!def) return;
      if (field === "notify_roles") {
        def.notify_roles = String(el.value || "").split(/[,，]/)
          .map(function (item) { return item.trim(); })
          .filter(function (item, index, list) { return item && list.indexOf(item) === index; });
      } else {
        def[field] = num(el.value, 0);
      }
    });
    Object.keys(S.cells).forEach(function (key) {
      var cell = S.cells[key];
      var def = S.defs[cell.severity];
      if (!def) return;
      cell.response_min = def.response_min;
      cell.announce_min = def.announce_min;
      cell.notify_roles = def.notify_roles.slice();
    });
  }

  function syncMatrixDirtyUi() {
    var save = document.querySelector('#sec-matrix .sre-toolbar-actions [data-act="save-matrix"]');
    if (save) {
      if (S.matrixDirty) save.removeAttribute("disabled");
      else save.setAttribute("disabled", "disabled");
    }
    var tag = document.querySelector("#sec-matrix .sre-toolbar-actions .v2-tag");
    if (tag) {
      tag.textContent = S.matrixDirty ? "未保存" : "已同步";
      tag.classList.toggle("warn", S.matrixDirty);
      tag.classList.toggle("gray", !S.matrixDirty);
    }
  }

  /* 定义卡改值不走整段重渲染：避免 blur→change 时替换保存按钮导致点击丢失 */
  function refreshMatrixDerived() {
    Array.prototype.forEach.call(document.querySelectorAll("#sec-matrix [data-cell]"), function (btn) {
      var key = btn.getAttribute("data-cell");
      var cell = S.cells[key];
      if (!cell) return;
      btn.setAttribute("data-sev", cell.severity);
      btn.setAttribute("title", cellTitle(cell.impact, cell.urgency, cell));
      var sla = btn.querySelector(".sre-sla");
      if (sla) sla.textContent = slaText(cell);
    });
    var state = $("sreMatrixState");
    if (state) state.textContent = matrixStateText();
    var stale = document.querySelector("#sec-matrix .sre-alert");
    if (stale) stale.remove();
    syncMatrixDirtyUi();
  }

  function validateMatrix() {
    for (var i = 0; i < SEVS.length; i++) {
      var sev = SEVS[i];
      var def = S.defs[sev];
      if (!isInt(def.response_min) || def.response_min < 0) return sev + " 确认时限必须为非负整数";
      if (!isInt(def.announce_min) || def.announce_min < 0) return sev + " 通告时限必须为非负整数";
      if (def.response_min > def.announce_min) return sev + " 确认时限不能晚于通告时限";
      if (i > 0) {
        var stricter = S.defs[SEVS[i - 1]];
        if (stricter.response_min > def.response_min) return "确认时限必须随严重度递减而单调放宽";
        if (stricter.announce_min > def.announce_min) return "通告时限必须随严重度递减而单调放宽";
      }
    }
    return "";
  }

  function matrixPayload() {
    return {
      matrix: Object.keys(S.cells).map(function (key) { return clone(S.cells[key]); }),
      severities: SEVS.map(function (sev) {
        return {
          severity: sev,
          response_min: S.defs[sev].response_min,
          announce_min: S.defs[sev].announce_min,
          notify_roles: S.defs[sev].notify_roles.slice()
        };
      })
    };
  }

  function saveMatrix(button) {
    collectMatrixEdits();
    var message = validateMatrix();
    if (message) {
      S.matrixError = message;
      renderMatrix();
      toast(message, true);
      return;
    }
    if (!reserveConfirm("confirm-save-matrix")) return;
    ask("保存严重度矩阵", "将写入 16 个单元格的严重度、确认/通告时限与通知角色，并覆盖当前租户策略。", false, "保存")
      .then(function (ok) {
        releaseConfirm("confirm-save-matrix");
        if (!ok) return;
        withBusy("save-matrix", button, function () {
          return api("/api/ext/sre/severity/policy", { method: "POST", body: matrixPayload() })
            .then(function (data) {
              applyMatrixPayload(data);
              S.loaded.matrix = true;
              renderMatrix();
              toast("严重度矩阵已保存");
            })
            .catch(function (err) {
              S.matrixError = "保存失败：" + err.message + "（当前修改已保留）";
              renderMatrix();
              toast("保存失败：" + err.message, true);
            });
        });
      });
  }

  function resetMatrix() {
    if (!reserveConfirm("confirm-reset-matrix")) return;
    ask("重置矩阵", "将丢弃尚未保存的单元格修改，恢复为最近一次加载的策略。", true, "重置")
      .then(function (ok) {
        releaseConfirm("confirm-reset-matrix");
        if (!ok) return;
        applyMatrixPayload(S.matrixSnapshot || S.matrix);
        renderMatrix();
        toast("已恢复最近一次加载的矩阵");
      });
  }

  function runClassify(button) {
    var impact = S.classifyImpact;
    var urgency = S.classifyUrgency;
    var impactEl = $("sreClassifyImpact"), urgencyEl = $("sreClassifyUrgency");
    if (impactEl) impact = impactEl.value;
    if (urgencyEl) urgency = urgencyEl.value;
    S.classifyImpact = impact;
    S.classifyUrgency = urgency;
    return withBusy("classify", button, function () {
      return api("/api/ext/sre/severity/classify", {
        method: "POST", body: { impact: impact, urgency: urgency }
      }).then(function (result) {
        S.classify = result;
        var box = $("sreClassifyResult");
        if (box) box.innerHTML = classifyResultHtml();
      }).catch(function (err) {
        S.classify = { error: err.message };
        var box = $("sreClassifyResult");
        if (box) box.innerHTML = classifyResultHtml();
        toast("试算失败：" + err.message, true);
      });
    });
  }

  /* ---------------------------------------------------------------- 升级策略 */
  function loadEscalation() {
    if (S.loading.escalation) return;
    S.loading.escalation = true;
    var panel = $("sec-escalation");
    if (panel) panel.innerHTML = loadingBlock("正在加载升级策略…");
    var url = "/api/ext/sre/escalation/policies";
    if (S.policyService) url += "?service=" + encodeURIComponent(S.policyService);
    api(url).then(function (data) {
      S.policies = (data && data.policies) || [];
      S.loaded.escalation = true;
      renderEscalation();
    }).catch(function (err) {
      renderSectionError("escalation", err.message);
    }).then(function () {
      S.loading.escalation = false;
    });
  }

  function findPolicy(id) {
    for (var i = 0; i < S.policies.length; i++) {
      if (S.policies[i].id === id) return S.policies[i];
    }
    return null;
  }

  function policyStepsText(policy) {
    var steps = policy.steps || [];
    if (!steps.length) return "—";
    return steps.map(function (step, index) {
      return '<span title="' + esc(step.channel || "") + '"><b>' + (index + 1) + ".</b> " +
        esc(fmtNum(step.after_min, "0")) + " 分 · " + esc(step.role || "—") +
        " / " + esc(step.channel || "—") + "</span>";
    }).join(" → ");
  }

  function ackResultHtml() {
    if (!S.ackResult) return "确认后停止后续升级；演示需存在进行中的升级状态（由事故处置流程启动）。";
    if (S.ackResult.error) return '<span class="sre-bad">' + esc(S.ackResult.error) + "</span>";
    return '状态：<b>' + esc(S.ackResult.status || "acked") + "</b>" +
      " · 停止后续升级：<b>" + (S.ackResult.stopped ? "是" : "否") + "</b>" +
      " · 当前步骤：" + esc(fmtNum((S.ackResult.current_step || 0) + 1, "1")) +
      (S.ackResult.acked_at ? " · 确认时间：" + esc(fmtTs(S.ackResult.acked_at)) : "") +
      (S.ackResult.authorization ? " · 授权：" + esc(S.ackResult.authorization) : "");
  }

  function renderEscalation() {
    var panel = $("sec-escalation");
    if (!panel) return;
    var rows = S.policies.map(function (policy) {
      return '<tr data-policy-row="' + esc(policy.id) + '">' +
        '<td class="wrap"><b>' + esc(policy.name || "未命名策略") + "</b>" +
        '<div class="v2-muted" style="font-size:10.5px">' + esc(policy.id) + "</div></td>" +
        "<td>" + esc(policy.service_code || "全部服务") + "</td>" +
        '<td class="wrap"><div class="sre-policy-steps">' + policyStepsText(policy) + "</div></td>" +
        '<td class="num">' + esc(fmtNum(policy.ack_timeout_min, "—")) + " 分</td>" +
        "<td>" + (policy.enabled ? '<span class="sre-q is-ok">启用</span>' : '<span class="sre-q is-muted">停用</span>') + "</td>" +
        "<td>" + esc(fmtTs(policy.updated)) + "</td>" +
        '<td><button type="button" class="v2-btn sm" data-act="edit-policy" data-id="' +
        esc(policy.id) + '">编辑</button> ' +
        '<button type="button" class="v2-btn sm" data-act="preview-policy" data-id="' +
        esc(policy.id) + '">预览</button></td></tr>';
    }).join("");

    var html = '<div class="v2-panel">' +
      '<div class="sre-toolbar"><div class="sre-toolbar-main"><b>升级策略</b> ' +
      "steps 按 after_min 严格递增推进，确认后停止后续升级；预览不落库。</div>" +
      '<div class="sre-toolbar-actions">' +
      '<div class="sre-fld" style="margin:0"><span>服务编码过滤</span>' +
      '<input class="v2-in" id="srePolicyService" placeholder="如 checkout" value="' +
      esc(S.policyService) + '"></div>' +
      '<button type="button" class="v2-btn" data-act="filter-policies">查询</button>' +
      '<button type="button" class="v2-btn pri" data-act="new-policy">' + ico("plus") + " 新建策略</button>" +
      "</div></div>";
    if (!S.policies.length) {
      html += '<div class="v2-empty">没有匹配的升级策略。可新建一个从第一级值班人开始逐级升级。</div>';
    } else {
      html += '<div class="v2-table-wrap"><table class="v2-tb"><thead><tr>' +
        "<th scope=\"col\">策略</th><th scope=\"col\">服务</th><th scope=\"col\">步骤</th>" +
        "<th scope=\"col\">确认时限</th><th scope=\"col\">状态</th><th scope=\"col\">更新</th>" +
        "<th scope=\"col\">操作</th></tr></thead><tbody>" + rows + "</tbody></table></div>";
    }
    html += "</div>";

    html += '<div class="v2-panel"><h2>升级确认演示</h2>' +
      '<p class="hint">调用 escalation/ack；仅当值人员或管理员可确认，非当值人返回 403。失败时保留已填事故引用。</p>' +
      '<div class="sre-ack-panel">' +
      '<label class="sre-fld"><span>事故引用 incident_ref</span>' +
      '<input class="v2-in" id="sreAckRef" placeholder="如 inc-20261211-001" value="' +
      esc(S.ackRef) + '"></label>' +
      '<button type="button" class="v2-btn pri" data-act="ack-demo">确认并停止升级</button>' +
      '<div class="sre-ack-result" id="sreAckResult" aria-live="polite">' +
      ackResultHtml() + "</div></div></div>";

    panel.innerHTML = html;
    renderHead("升级策略", S.policies.length + " 个策略", "预览不上库");
  }

  function defaultPolicy() {
    var roles = roleSuggestions();
    return {
      id: "", service_code: "", name: "",
      steps: [{ after_min: 0, role: roles[0] || "运维值班员", channel: "站内信" }],
      ack_timeout_min: 15, repeat_min: 30, enabled: true
    };
  }

  function normalizePolicy(policy) {
    policy = clone(policy) || {};
    var steps = Array.isArray(policy.steps) ? policy.steps : [];
    if (!steps.length) steps = [{ after_min: 0, role: roleSuggestions()[0] || "运维值班员", channel: "站内信" }];
    policy.steps = steps.map(function (step, index) {
      return {
        after_min: num(step.after_min, index === 0 ? 0 : index * 15),
        role: step.role || roleSuggestions()[0] || "运维值班员",
        channel: step.channel || "站内信"
      };
    });
    policy.ack_timeout_min = num(policy.ack_timeout_min, 15);
    policy.repeat_min = num(policy.repeat_min, 30);
    policy.enabled = policy.enabled !== false;
    policy.name = policy.name || "";
    policy.service_code = policy.service_code || "";
    policy.id = policy.id || "";
    return policy;
  }

  function channelOptions(current) {
    var list = CHANNELS.slice();
    if (current && list.indexOf(current) < 0) list.unshift(current);
    return list.map(function (channel) {
      return '<option value="' + esc(channel) + '"' +
        (channel === current ? " selected" : "") + ">" + esc(channel) + "</option>";
    }).join("");
  }

  /* R7 D 批：升级步骤为 1–10 动态行（数组语义超出 FormEngine 单字段模型），
   * 步骤行保留自定义段渲染，由 addStep/removeStep 局部刷新 */
  function policyStepsHtml(policy) {
    return policy.steps.map(function (step, index) {
      return '<div class="sre-step-row" data-step-row="' + index + '">' +
        '<span class="sre-step-no">' + (index + 1) + "</span>" +
        '<label class="sre-fld"><span>after_min（分）</span>' +
        '<input class="v2-in sre-num" type="number" min="0" max="525600" data-step-field="after_min" value="' +
        esc(step.after_min) + '"></label>' +
        '<label class="sre-fld"><span>角色</span>' +
        '<input class="v2-in" list="sreRoleList" data-step-field="role" value="' +
        esc(step.role) + '"></label>' +
        '<label class="sre-fld"><span>渠道</span>' +
        '<select class="v2-sel" data-step-field="channel">' + channelOptions(step.channel) +
        "</select></label>" +
        '<button type="button" class="v2-btn sm danger" data-act="remove-step" data-idx="' +
        index + '">删除</button></div>';
    }).join("");
  }

  /* R7 D 批：policy 表单 FormEngine schema 化（itsm 已示范路线）。
   * 基础字段走 schema（name/service_code/ack_timeout_min/repeat_min/enabled），
   * 步骤区与错误框作为自定义段追加在 FormEngine 输出之后 */
  function policyFormBody(policy) {
    return function (host) {
      var ctrl = FormEngine.render(host, [
        { key: "name", label: "策略名称", required: true, full: true, maxlen: 120 },
        { key: "service_code", label: "服务编码（留空 = 全部服务）", maxlen: 80 },
        { key: "ack_timeout_min", label: "确认时限（分钟）", type: "number", min: 0, max: 1440 },
        { key: "repeat_min", label: "重复提醒（分钟）", type: "number", min: 0, max: 1440 },
        { key: "enabled", label: "启用状态", type: "select", options: [["1", "启用"], ["0", "停用"]] }
      ], { values: {
        name: policy.name || "",
        service_code: policy.service_code || "",
        ack_timeout_min: policy.ack_timeout_min,
        repeat_min: policy.repeat_min,
        enabled: policy.enabled ? "1" : "0"
      } });
      var extra = document.createElement("div");
      extra.innerHTML =
        '<div class="sre-step-head"><span>升级步骤（1–10 步，after_min 必须严格递增）</span>' +
        '<button type="button" class="v2-btn sm" data-act="add-step">添加步骤</button></div>' +
        '<div id="sreSteps">' + policyStepsHtml(policy) + "</div>" +
        '<datalist id="sreRoleList">' + roleSuggestions().map(function (role) {
          return '<option value="' + esc(role) + '"></option>';
        }).join("") + "</datalist>" +
        '<div class="sre-form-err" id="srePolicyErr" role="alert"></div>';
      host.appendChild(extra);
      return ctrl;
    };
  }

  function openPolicyModal(policy) {
    S.editingPolicy = normalizePolicy(policy || defaultPolicy());
    openModal(S.editingPolicy.id ? "编辑升级策略" : "新建升级策略",
      policyFormBody(S.editingPolicy),
      '<button type="button" class="v2-btn" data-act="modal-close">取消</button>' +
      '<button type="button" class="v2-btn pri" data-act="save-policy">保存策略</button>',
      "policy");
  }

  function setPolicyError(message) {
    var box = $("srePolicyErr");
    if (box) box.textContent = message || "";
  }

  function collectPolicyDraft() {
    if (!S.editingPolicy) return null;
    var ctrl = S.modalCtrl;
    if (!ctrl) return S.editingPolicy;
    /* R7 D 批：基础字段改从 FormEngine ctrl.getValues() 收集（原逐 DOM id 读取语义不变：
       number 空值 Number("") === 0、select "1"/"0" 转 boolean、字符串 trim） */
    var values = ctrl.getValues();
    var policy = S.editingPolicy;
    policy.name = String(values.name || "").trim();
    policy.service_code = String(values.service_code || "").trim();
    policy.ack_timeout_min = Number(values.ack_timeout_min);
    policy.repeat_min = Number(values.repeat_min);
    policy.enabled = String(values.enabled) === "1";
    var rows = document.querySelectorAll("#sreSteps [data-step-row]");
    policy.steps = Array.prototype.map.call(rows, function (row) {
      function val(field) {
        var el = row.querySelector('[data-step-field="' + field + '"]');
        return el ? String(el.value == null ? "" : el.value).trim() : "";
      }
      return {
        after_min: val("after_min") === "" ? NaN : Number(val("after_min")),
        role: val("role"),
        channel: val("channel")
      };
    });
    return policy;
  }

  function validatePolicy(policy) {
    if (!policy.name) return "请填写策略名称";
    if (!isInt(policy.ack_timeout_min) || policy.ack_timeout_min < 0 || policy.ack_timeout_min > 1440) {
      return "确认时限必须为 0–1440 的整数";
    }
    if (!isInt(policy.repeat_min) || policy.repeat_min < 0 || policy.repeat_min > 1440) {
      return "重复提醒必须为 0–1440 的整数";
    }
    if (!policy.steps.length || policy.steps.length > 10) return "steps 必须为 1–10 个升级步骤";
    var previous = -1;
    for (var i = 0; i < policy.steps.length; i++) {
      var step = policy.steps[i];
      if (!isInt(step.after_min) || step.after_min < 0) {
        return "第 " + (i + 1) + " 步 after_min 必须为非负整数";
      }
      if (i > 0 && step.after_min <= previous) {
        return "第 " + (i + 1) + " 步 after_min 必须大于第 " + i + " 步（严格递增）";
      }
      previous = step.after_min;
      if (!step.role) return "第 " + (i + 1) + " 步请填写升级角色";
      if (!step.channel) return "第 " + (i + 1) + " 步请选择升级渠道";
    }
    return "";
  }

  function addStep() {
    var policy = collectPolicyDraft();
    if (!policy) return;
    if (policy.steps.length >= 10) {
      setPolicyError("最多 10 个升级步骤");
      return;
    }
    var last = policy.steps[policy.steps.length - 1];
    policy.steps.push({
      after_min: num(last && last.after_min, 0) + 15,
      role: roleSuggestions()[0] || "运维值班员",
      channel: "站内信"
    });
    /* R7 D 批：FormEngine 基础字段不重渲染，仅局部刷新步骤区（输入不丢失） */
    var steps = $("sreSteps");
    if (steps) steps.innerHTML = policyStepsHtml(policy);
  }

  function removeStep(index) {
    var policy = collectPolicyDraft();
    if (!policy) return;
    if (policy.steps.length <= 1) {
      setPolicyError("至少保留 1 个升级步骤");
      return;
    }
    policy.steps.splice(index, 1);
    var steps = $("sreSteps");
    if (steps) steps.innerHTML = policyStepsHtml(policy);
  }

  function savePolicy(button) {
    /* R7 D 批：先跑 FormEngine 字段级校验（required/数值范围，标红首错字段），
       再走原 validatePolicy 业务级校验（isInt/严格递增/1–10 步），语义不变 */
    var ctrl = S.modalCtrl;
    if (ctrl && !ctrl.validate()) return;
    var policy = collectPolicyDraft();
    if (!policy) return;
    var message = validatePolicy(policy);
    if (message) {
      setPolicyError(message);
      return;
    }
    setPolicyError("");
    if (!reserveConfirm("confirm-save-policy")) return;
    ask("保存升级策略", "将保存「" + policy.name + "」及其 " + policy.steps.length + " 个升级步骤。", false, "保存")
      .then(function (ok) {
        releaseConfirm("confirm-save-policy");
        if (!ok) return;
        withBusy("save-policy", button, function () {
          var body = {
            service_code: policy.service_code,
            name: policy.name,
            steps: policy.steps,
            ack_timeout_min: policy.ack_timeout_min,
            repeat_min: policy.repeat_min,
            enabled: policy.enabled
          };
          if (policy.id) body.id = policy.id;
          return api("/api/ext/sre/escalation/policy", { method: "POST", body: body })
            .then(function () {
              closeModal();
              toast("升级策略已保存");
              S.loaded.escalation = false;
              loadEscalation();
            })
            .catch(function (err) {
              setPolicyError("保存失败：" + err.message + "（输入已保留）");
              toast("保存失败：" + err.message, true);
            });
        });
      });
  }

  function previewTimelineHtml(data) {
    var steps = data.steps || [];
    var policyName = data.policy && typeof data.policy === "object" ? data.policy.name : data.policy;
    var meta = '<div class="sre-preview-meta">' +
      "<span>策略：" + esc(policyName || data.policy_id || "—") + "</span>" +
      "<span>开始：" + esc(fmtTs(data.start)) + "</span>" +
      "<span>确认时限：" + esc(fmtNum(data.ack_timeout_min, "—")) + " 分</span>" +
      "<span>重复：" + esc(fmtNum(data.repeat_min, "—")) + " 分 / 至确认</span>" +
      '<span>' + (data.persisted ? "已落库" : "仅预览，不落库") + "</span></div>";
    if (!steps.length) return meta + '<div class="v2-empty">该策略没有可预览的步骤。</div>';
    return meta + '<ol class="sre-timeline">' + steps.map(function (step, index) {
      return '<li data-testid="preview-step" data-step="' + (step.step || index + 1) + '">' +
        '<div class="sre-tl-head"><b>第 ' + esc(step.step || index + 1) + " 级</b>" +
        '<span class="sre-q is-muted">延后 ' + esc(fmtNum(step.after_min, "0")) + " 分</span></div>" +
        '<div>触发：' + esc(fmtTs(step.due)) + " · 角色 <b>" + esc(step.role || "—") +
        "</b> · 渠道 " + esc(step.channel || "—") + "</div>" +
        '<div class="sre-tl-sub">确认截止：' + esc(fmtTs(step.ack_deadline)) + "</div></li>";
    }).join("") + "</ol>";
  }

  function openPreview(payload, button) {
    return withBusy("preview-policy", button, function () {
      return api("/api/ext/sre/escalation/preview", { method: "POST", body: payload })
        .then(function (data) {
          S.preview = data;
          openModal("升级时间轴预览", previewTimelineHtml(data),
            '<button type="button" class="v2-btn" data-act="modal-close">关闭</button>',
            "preview");
        })
        .catch(function (err) {
          openModal("预览失败", '<div class="sre-state error" role="alert">' +
            "<span class=\"t\">无法生成时间轴</span>" + esc(err.message) + "</div>",
            '<button type="button" class="v2-btn" data-act="modal-close">关闭</button>',
            "preview");
          toast("预览失败：" + err.message, true);
        });
    });
  }

  function previewPolicy(id, button) {
    if (!id) return;
    openPreview({ policy_id: id }, button);
  }

  function ackDemo(button) {
    var input = $("sreAckRef");
    var ref = input ? String(input.value || "").trim() : S.ackRef;
    S.ackRef = ref;
    if (!ref) {
      toast("请填写事故引用", true);
      if (input) input.focus();
      return;
    }
    if (!reserveConfirm("confirm-ack")) return;
    ask("确认升级", "将确认事故「" + ref + "」的当前升级步骤并停止后续升级。", false, "确认")
      .then(function (ok) {
        releaseConfirm("confirm-ack");
        if (!ok) return;
        withBusy("ack-demo", button, function () {
          return api("/api/ext/sre/escalation/ack", {
            method: "POST", body: { incident_ref: ref }
          }).then(function (data) {
            S.ackResult = data;
            var box = $("sreAckResult");
            if (box) box.innerHTML = ackResultHtml();
            toast("已确认，后续升级停止");
          }).catch(function (err) {
            S.ackResult = { error: "确认失败：" + err.message + "（事故引用已保留）" };
            var box = $("sreAckResult");
            if (box) box.innerHTML = ackResultHtml();
            toast("确认失败：" + err.message, true);
          });
        });
      });
  }

  /* ---------------------------------------------------------------- 服务目录 */
  function loadCatalog() {
    if (S.loading.catalog) return;
    S.loading.catalog = true;
    var panel = $("sec-catalog");
    if (panel) panel.innerHTML = loadingBlock("正在聚合服务目录与 SLO 摘要…");
    api("/api/ext/sre/catalog/overview?include_archived=" + (S.catalogArchived ? "1" : "0"))
      .then(function (data) {
        S.catalog = data || {};
        S.loaded.catalog = true;
        renderCatalog();
      }).catch(function (err) {
        renderSectionError("catalog", err.message);
      }).then(function () {
        S.loading.catalog = false;
      });
  }

  function catalogSloHtml(service) {
    var slo = service.slo || {};
    var slos = slo.slos || {};
    var keys = Object.keys(slos);
    if (!keys.length) {
      return '<div class="sre-mini-list"><div class="sre-mini-row"><span>SLO 摘要</span>' +
        '<span class="sre-mini-val"><span class="sre-q is-muted">未知</span></span></div></div>';
    }
    return '<div class="sre-mini-list">' + keys.map(function (sli) {
      var item = slos[sli] || {};
      return '<div class="sre-mini-row"><span><span class="sre-dot ' +
        stateClass(item.state) + '"></span>' + esc(sli) + "</span>" +
        '<span class="sre-mini-val">目标 ' + esc(fmtPct(item.target)) +
        " · 当前 " + esc(fmtPct(item.actual)) + "</span></div>";
    }).join("") + "</div>";
  }

  function renderCatalog() {
    var panel = $("sec-catalog");
    if (!panel) return;
    var data = S.catalog || {};
    var services = data.services || [];
    var summary = data.slo_summary || {};
    var cards = services.map(function (service) {
      var deps = service.dependency_details && service.dependency_details.length
        ? service.dependency_details : (service.dependencies || []).map(function (code) {
          return { code: code, name: code };
        });
      var cmdb = safeUrl(service.cmdb_url || (service.cmdb_ref
        ? "/cmdb-console?ci=" + encodeURIComponent(service.cmdb_ref) : ""));
      var owner = String(service.owner || "").trim();
      return '<article class="sre-cat-card" data-service="' + esc(service.code) + '">' +
        '<div class="sre-card-head"><div><h3>' + esc(service.name || service.code) + "</h3>" +
        '<div class="sre-code">' + esc(service.code) + "</div></div>" +
        '<div class="sre-chips">' +
        (service.environment ? '<span class="sre-chip">' + esc(service.environment) + "</span>" : "") +
        (service.lifecycle && service.lifecycle !== "active"
          ? '<span class="sre-q is-muted">' + esc(service.lifecycle) + "</span>" : "") +
        "</div></div>" +
        '<div class="sre-meta"><span>Owner <b class="' + (owner ? "" : "sre-warn-text") + '">' +
        esc(owner || "未设置") + "</b></span>" +
        "<span>依赖 <b>" + deps.length + "</b></span>" +
        "<span>SLO 质量 <b>" + esc(qualityCn((service.slo || {}).quality)) + "</b></span>" +
        ((service.slo || {}).risk ? '<span class="sre-q is-bad">存在风险</span>' : "") +
        "</div>" +
        (deps.length ? '<div class="sre-chips">' + deps.map(function (dep) {
          return '<span class="sre-chip" title="' + esc(dep.code) + '">' + esc(dep.name || dep.code) + "</span>";
        }).join("") + "</div>" : "") +
        catalogSloHtml(service) +
        '<div class="sre-cat-foot"><span class="sre-code">revision ' +
        esc(fmtNum(service.catalog_revision, "1")) + "</span>" +
        (cmdb ? '<a class="sre-link" href="' + esc(cmdb) +
          '" target="_blank" rel="noopener">CMDB 查看</a>' : '<span class="v2-muted">无 CMDB 引用</span>') +
        "</div></article>";
    }).join("");

    var html = '<div class="v2-panel"><div class="sre-toolbar"><div class="sre-toolbar-main">' +
      "<b>服务目录</b> 聚合服务、owner、依赖、CMDB 引用与当前 SLO 摘要；目录数据仍由 sre_pilot.catalog 持有。</div>" +
      '<div class="sre-toolbar-actions">' +
      '<label class="sre-check"><input type="checkbox" id="sreCatalogArchived"' +
      (S.catalogArchived ? " checked" : "") + "> 包含归档服务</label></div></div>" +
      '<div class="sre-kpis">' +
      '<div class="sre-kpi"><div class="l">服务数</div><div class="v">' +
      esc(fmtNum(data.count, "0")) + '</div><div class="s">catalog/overview</div></div>' +
      '<div class="sre-kpi"><div class="l">SLO 健康</div><div class="v">' +
      esc(fmtNum(summary.healthy, "0")) + '</div><div class="s">无风险服务</div></div>' +
      '<div class="sre-kpi"><div class="l">SLO 风险</div><div class="v">' +
      esc(fmtNum(summary.at_risk, "0")) + '</div><div class="s">存在 breach / unknown</div></div>' +
      "</div>" +
      (cards ? '<div class="sre-card-grid">' + cards + "</div>"
        : '<div class="v2-empty">当前目录没有可展示的服务。</div>') +
      "</div>";
    panel.innerHTML = html;
    renderHead("服务目录", services.length + " 个服务",
      data.generated_at ? fmtTs(data.generated_at) : "—");
  }

  /* ---------------------------------------------------------------- SLO 卡片 */
  function loadSlo() {
    if (S.loading.slo) return;
    S.loading.slo = true;
    var panel = $("sec-slo");
    if (panel) panel.innerHTML = loadingBlock("正在计算 SLO 预算与燃尽率…");
    api("/api/ext/sre/slo/cards").then(function (data) {
      S.slo = data || {};
      S.loaded.slo = true;
      renderSlo();
    }).catch(function (err) {
      renderSectionError("slo", err.message);
    }).then(function () {
      S.loading.slo = false;
    });
  }

  function sloTableHtml(card) {
    var slos = card.slos || [];
    if (!slos.length) {
      return '<div class="sre-mini-list"><div class="sre-mini-row"><span>SLI</span>' +
        '<span class="sre-mini-val"><span class="sre-q is-muted">未知</span></span></div></div>';
    }
    return '<table class="sre-slo-table"><thead><tr>' +
      "<th scope=\"col\">SLI</th><th scope=\"col\">目标</th><th scope=\"col\">当前</th>" +
      "<th scope=\"col\">预算剩余</th><th scope=\"col\">燃尽</th><th scope=\"col\">状态</th>" +
      "</tr></thead><tbody>" + slos.map(function (item) {
        return "<tr><td>" + esc(item.sli) + "</td>" +
          '<td class="num">' + esc(fmtPct(item.target)) + "</td>" +
          '<td class="num">' + esc(fmtPct(item.actual)) + "</td>" +
          '<td class="num">' + esc(fmtNum(item.remaining, "未知")) + "</td>" +
          '<td class="num">' + esc(fmtNum(item.burn_rate, "未知")) + "</td>" +
          '<td><span class="sre-q ' + stateClass(item.state) + '">' +
          esc(stateCn(item.state)) + "</span></td></tr>";
      }).join("") + "</tbody></table>";
  }

  function renderSlo() {
    var panel = $("sec-slo");
    if (!panel) return;
    var data = S.slo || {};
    var cards = data.cards || [];
    var summary = data.summary || {};
    var cardsHtml = cards.map(function (card) {
      var budget = card.budget || {};
      var burn = card.burn_evaluation || {};
      return '<article class="sre-slo-card" data-service="' + esc(card.service) + '">' +
        '<div class="sre-card-head"><div><h3>' + esc(card.name || card.service) + "</h3>" +
        '<div class="sre-code">' + esc(card.service) + "</div></div>" +
        '<div class="sre-chips"><span class="sre-quality ' + qualityClass(card.quality) +
        '">质量 ' + esc(qualityCn(card.quality)) + "</span>" +
        (card.risk ? '<span class="sre-q is-bad">风险</span>' : '<span class="sre-q is-ok">平稳</span>') +
        "</div></div>" +
        '<div class="sre-meta"><span>Owner <b>' + esc(card.owner || "未设置") + "</b></span>" +
        "<span>环境 <b>" + esc(card.environment || "—") + "</b></span>" +
        "<span>窗口 <b>" + esc(budget.window || "—") + "</b></span>" +
        "<span>策略版本 <b>" + esc(budget.policy_revision || "—") + "</b></span>" +
        "<span>燃尽评估 <b>" + esc(burn.decision || "—") + "</b></span></div>" +
        sloTableHtml(card) + "</article>";
    }).join("");

    var html = '<div class="v2-panel"><div class="sre-toolbar"><div class="sre-toolbar-main">' +
      "<b>SLO 卡片</b> 目标/当前值/预算剩余/燃尽率与质量三色来自 slo/cards 只读聚合；写策略仍走既有接口。</div>" +
      '<div class="sre-toolbar-actions"><span class="v2-tag gray">只读聚合</span></div></div>' +
      '<div class="sre-kpis">' +
      '<div class="sre-kpi"><div class="l">服务</div><div class="v">' + esc(fmtNum(summary.services, "0")) + "</div><div class=\"s\">slo/cards</div></div>" +
      '<div class="sre-kpi"><div class="l">SLO 数</div><div class="v">' + esc(fmtNum(summary.slos, "0")) + "</div><div class=\"s\">全部 SLI</div></div>" +
      '<div class="sre-kpi"><div class="l">风险服务</div><div class="v">' + esc(fmtNum(summary.at_risk, "0")) + "</div><div class=\"s\">breached / unknown</div></div>" +
      '<div class="sre-kpi"><div class="l">预算耗尽</div><div class="v">' + esc(fmtNum(summary.breached, "0")) + "</div><div class=\"s\">SLO 条目</div></div>" +
      '<div class="sre-kpi"><div class="l">质量未知</div><div class="v">' + esc(fmtNum(summary.unknown, "0")) + "</div><div class=\"s\">需补采数据</div></div>" +
      "</div>" +
      (cardsHtml ? '<div class="sre-card-grid">' + cardsHtml + "</div>"
        : '<div class="v2-empty">当前没有 SLO 卡片；请先在既有 SLO 策略中配置目标。</div>') +
      "</div>";
    panel.innerHTML = html;
    renderHead("SLO 卡片", cards.length + " 个服务", data.generated_at ? fmtTs(data.generated_at) : "—");
  }

  /* ---------------------------------------------------------------- 复盘模板 */
  function loadPostmortem() {
    if (S.loading.postmortem) return;
    S.loading.postmortem = true;
    var panel = $("sec-postmortem");
    if (panel) panel.innerHTML = loadingBlock("正在读取复盘模板…");
    api("/api/ext/sre/postmortem/templates").then(function (data) {
      S.templates = (data && data.templates) || [];
      S.loaded.postmortem = true;
      if (!S.templateKey || !S.templates.some(function (tpl) { return tpl.template === S.templateKey; })) {
        S.templateKey = S.templates.length ? S.templates[0].template : "";
      }
      renderPostmortem();
    }).catch(function (err) {
      renderSectionError("postmortem", err.message);
    }).then(function () {
      S.loading.postmortem = false;
    });
  }

  function templateSections(tpl) {
    if (!tpl || !Array.isArray(tpl.sections)) return [];
    return tpl.sections.map(function (section) {
      if (typeof section === "string") return { key: section, label: section, required: false };
      return {
        key: section.key || "",
        label: section.label || section.key || "未命名章节",
        required: !!section.required
      };
    });
  }

  function selectedTemplate() {
    for (var i = 0; i < (S.templates || []).length; i++) {
      if (S.templates[i].template === S.templateKey) return S.templates[i];
    }
    return (S.templates || [])[0] || null;
  }

  function renderPostmortem() {
    var panel = $("sec-postmortem");
    if (!panel) return;
    var templates = S.templates || [];
    var current = selectedTemplate();
    var banner = "";
    if (S.pmResult) {
      var links = S.pmResult.links || {};
      banner = '<div class="sre-banner"><span>复盘草稿已创建：<b>' +
        esc(S.pmResult.reference || "—") + "</b> · 来源 " +
        esc(S.pmResult.source || "—") + " · " +
        (S.pmResult.replayed ? "复用已有复盘（幂等）" : "新建草稿") +
        (links.ticket_ref ? " · 工单 " + esc(links.ticket_ref) : "") +
        (links.incident_ref ? " · 事故 " + esc(links.incident_ref) : "") +
        '</span><a class="sre-link" href="/sre-pilot?view=review" target="_blank" rel="noopener">打开复盘中心</a></div>';
    }
    var list = templates.map(function (tpl) {
      var sections = templateSections(tpl);
      return '<button type="button" class="sre-tpl' +
        (tpl.template === S.templateKey ? " on" : "") + '" data-template="' +
        esc(tpl.template) + '" aria-pressed="' + (tpl.template === S.templateKey ? "true" : "false") + '">' +
        '<span class="nm"><span>' + esc(tpl.name || tpl.template) + "</span>" +
        '<span class="sre-code">v' + esc(fmtNum(tpl.version, "1")) + "</span></span>" +
        '<span class="ds">' + esc(tpl.template) + " · " + sections.length + " 个章节 · 更新 " +
        esc(fmtTs(tpl.updated_at || tpl.updated)) + "</span></button>";
    }).join("");

    var detail = "";
    if (current) {
      var sections = templateSections(current);
      detail = '<div class="sre-meta"><span>模板 <b>' + esc(current.name || current.template) + "</b></span>" +
        "<span>编码 <b>" + esc(current.template) + "</b></span>" +
        "<span>版本 <b>v" + esc(fmtNum(current.version, "1")) + "</b></span>" +
        "<span>更新 <b>" + esc(fmtTs(current.updated_at || current.updated)) + "</b></span></div>" +
        '<div style="margin-top:8px">' + sections.map(function (section) {
          return '<div class="sre-tpl-sec"><span>' + esc(section.label) +
            (section.required ? ' <span class="sre-q is-warn">必填</span>' : "") +
            '</span><span class="k">' + esc(section.key) + "</span></div>";
        }).join("") + "</div>";
    } else {
      detail = '<div class="v2-empty">暂无模板。可先「从工单建复盘」，后端会自动准备默认模板。</div>';
    }

    var html = banner + '<div class="v2-panel"><div class="sre-toolbar"><div class="sre-toolbar-main">' +
      "<b>复盘模板</b> 模板与章节来自 review_ops；从工单/事故创建复盘只落 draft，不自动发布。</div>" +
      '<div class="sre-toolbar-actions">' +
      '<button type="button" class="v2-btn pri" data-act="new-postmortem">' + ico("plus") + " 从工单建复盘</button>" +
      "</div></div>" +
      '<div class="sre-split"><div class="v2-panel" style="margin:0"><h2>模板列表</h2>' +
      '<div class="sre-tpl-list">' + (list || '<div class="v2-empty">暂无复盘模板</div>') + "</div></div>" +
      '<div class="v2-panel" style="margin:0"><h2>模板预览</h2>' + detail + "</div></div></div>";
    panel.innerHTML = html;
    renderHead("复盘模板", templates.length + " 个模板", S.pmResult ? "已创建复盘草稿" : "review_ops");
  }

  /* R7 D 批：复盘表单 FormEngine schema 化（itsm 已示范路线）。
   * ticket/incident 跨字段「至少填一个」校验超出单字段 required 模型，
   * 保留在 savePostmortem（提示框 srePmErr 追加在 FormEngine 输出之后） */
  function openPostmortemModal() {
    var options = (S.templates || []).map(function (tpl) {
      return [tpl.template, tpl.name || tpl.template];
    });
    if (!options.length) options = [["default", "默认模板（后端自动创建）"]];
    openModal("从工单或事故创建复盘",
      function (host) {
        var ctrl = FormEngine.render(host, {
          desc: "工单与事故引用至少填一个；同一事故/工单重复提交会返回已有复盘（replayed）。",
          fields: [
            { key: "ticket", label: "ITSM 工单引用", maxlen: 96, placeholder: "ticket id / code" },
            { key: "incident", label: "SRE 事故引用", maxlen: 96, placeholder: "incident ref" },
            { key: "template", label: "复盘模板", type: "select", options: options },
            { key: "service", label: "服务编码", maxlen: 80, placeholder: "可选" },
            { key: "impact", label: "影响范围", type: "textarea", rows: 2, full: true,
              placeholder: "留空则从工单/事故读取" },
            { key: "root_cause", label: "根因", type: "textarea", rows: 2, full: true,
              placeholder: "留空则从工单/事故读取" },
            { key: "recovery", label: "恢复过程", type: "textarea", rows: 2, full: true,
              placeholder: "留空则从工单/事故读取" },
            { key: "improvement", label: "改进措施", type: "textarea", rows: 2, full: true,
              placeholder: "留空则从工单/事故读取" }
          ]
        }, { values: { template: S.templateKey || (options[0] && options[0][0]) } });
        var err = document.createElement("div");
        err.className = "sre-form-err";
        err.id = "srePmErr";
        err.setAttribute("role", "alert");
        host.appendChild(err);
        return ctrl;
      },
      '<button type="button" class="v2-btn" data-act="modal-close">取消</button>' +
      '<button type="button" class="v2-btn pri" data-act="save-postmortem">创建复盘草稿</button>',
      "postmortem");
  }

  function setPmError(message) {
    var box = $("srePmErr");
    if (box) box.textContent = message || "";
  }

  function savePostmortem(button) {
    /* R7 D 批：改从 FormEngine ctrl.getValues() 收集（原逐 DOM id 读取语义不变） */
    var values = S.modalCtrl ? S.modalCtrl.getValues() : {};
    var ticket = String(values.ticket || "").trim();
    var incident = String(values.incident || "").trim();
    if (!ticket && !incident) {
      setPmError("请至少填写工单引用或事故引用");
      return;
    }
    var body = {};
    if (ticket) body.ticket_ref = ticket;
    if (incident) body.incident_ref = incident;
    var template = String(values.template || "").trim();
    if (template) body.template = template;
    var service = String(values.service || "").trim();
    if (service) body.service = service;
    var fields = {};
    ["impact", "root_cause", "recovery", "improvement"].forEach(function (key) {
      var value = String(values[key] || "").trim();
      if (value) fields[key] = value;
    });
    if (Object.keys(fields).length) body.fields = fields;
    setPmError("");
    if (!reserveConfirm("confirm-save-postmortem")) return;
    ask("创建复盘草稿", "将从" + (incident ? "事故 " + incident : "工单 " + ticket) + "生成复盘草稿。", false, "创建")
      .then(function (ok) {
        releaseConfirm("confirm-save-postmortem");
        if (!ok) return;
        withBusy("save-postmortem", button, function () {
          return api("/api/ext/sre/postmortem/from_ticket", { method: "POST", body: body })
            .then(function (data) {
              S.pmResult = data;
              closeModal();
              S.loaded.postmortem = false;
              loadPostmortem();
              toast(data.replayed ? "已复用已有复盘草稿" : "复盘草稿已创建");
            })
            .catch(function (err) {
              setPmError("创建失败：" + err.message + "（输入已保留）");
              toast("创建失败：" + err.message, true);
            });
        });
      });
  }

  /* ---------------------------------------------------------------- 弹窗 */
  /* R7 D 批 FormEngine 收敛：body 为函数时走 FormEngine 渲染（itsm 已示范路线），
   * 返回的 ctrl 存入 S.modalCtrl 供保存逻辑 getValues()/validate()；
   * body 为字符串时仍为纯展示弹窗（时间轴预览 / 错误态）。sre-modal 外壳不变 */
  function openModal(title, body, footer, kind) {
    var mask = $("sreModalMask");
    if (!mask) return;
    S.modalKind = kind || "";
    S.modalCtrl = null;
    var titleEl = $("sreModalTitle");
    if (titleEl) titleEl.textContent = title || "详情";
    var bodyEl = $("sreModalBody");
    if (bodyEl) {
      bodyEl.innerHTML = "";
      if (typeof body === "function") {
        S.modalCtrl = body(bodyEl) || null;
      } else {
        bodyEl.innerHTML = body || "";
      }
    }
    var footEl = $("sreModalFoot");
    if (footEl) footEl.innerHTML = footer || "";
    mask.hidden = false;
    var first = bodyEl ? bodyEl.querySelector("input, select, textarea, button") : null;
    var focusTarget = first || $("sreModalX");
    if (focusTarget && focusTarget.focus) {
      try { focusTarget.focus(); } catch (e) { /* 忽略不可聚焦元素 */ }
    }
  }

  function closeModal() {
    var mask = $("sreModalMask");
    if (mask) mask.hidden = true;
    S.modalKind = "";
    S.modalCtrl = null;
    S.editingPolicy = null;
  }

  /* ---------------------------------------------------------------- 事件绑定 */
  function bindTabs() {
    var tabs = $("sreTabs");
    if (!tabs) return;
    tabs.addEventListener("click", function (event) {
      var tab = hit(event, "[data-sec]");
      if (!tab) return;
      switchSection(tab.getAttribute("data-sec"));
    });
    tabs.addEventListener("keydown", function (event) {
      var keys = { ArrowRight: 1, ArrowLeft: -1, Home: "first", End: "last" };
      var move = keys[event.key];
      if (!move) return;
      var current = S.sec;
      var index = SECS.indexOf(current);
      var next = move === "first" ? 0 : move === "last" ? SECS.length - 1 :
        (index + move + SECS.length) % SECS.length;
      event.preventDefault();
      switchSection(SECS[next]);
      var tab = document.querySelector('#sreTabs [data-sec="' + SECS[next] + '"]');
      if (tab && tab.focus) tab.focus();
    });
  }

  function bindView() {
    var view = $("sreView");
    if (!view) return;
    view.addEventListener("click", function (event) {
      var cell = hit(event, "[data-cell]");
      if (cell) { selectCell(cell.getAttribute("data-cell")); return; }
      var pick = hit(event, "[data-pick-sev]");
      if (pick) { pickSeverity(pick.getAttribute("data-pick-sev")); return; }
      var tpl = hit(event, "[data-template]");
      if (tpl) {
        S.templateKey = tpl.getAttribute("data-template");
        renderPostmortem();
        return;
      }
      var action = hit(event, "[data-act]");
      if (!action) return;
      var act = action.getAttribute("data-act");
      if (act === "retry") { loadSection(action.getAttribute("data-sec") || S.sec, true); return; }
      if (act === "save-matrix") { saveMatrix(action); return; }
      if (act === "reset-matrix") { resetMatrix(); return; }
      if (act === "classify") { runClassify(action); return; }
      if (act === "new-policy") { openPolicyModal(null); return; }
      if (act === "edit-policy") { openPolicyModal(findPolicy(action.getAttribute("data-id"))); return; }
      if (act === "preview-policy") { previewPolicy(action.getAttribute("data-id"), action); return; }
      if (act === "filter-policies") {
        var input = $("srePolicyService");
        S.policyService = input ? String(input.value || "").trim() : "";
        S.loaded.escalation = false;
        loadEscalation();
        return;
      }
      if (act === "ack-demo") { ackDemo(action); return; }
      if (act === "new-postmortem") { openPostmortemModal(); return; }
    });

    view.addEventListener("change", function (event) {
      var def = hit(event, "[data-def-sev]");
      if (def) {
        collectMatrixEdits();
        S.matrixDirty = true;
        S.matrixError = "";
        refreshMatrixDerived();
        return;
      }
      var archived = hit(event, "#sreCatalogArchived");
      if (archived) {
        S.catalogArchived = !!archived.checked;
        S.loaded.catalog = false;
        loadCatalog();
        return;
      }
      var impact = hit(event, "#sreClassifyImpact");
      if (impact) { S.classifyImpact = impact.value; return; }
      var urgency = hit(event, "#sreClassifyUrgency");
      if (urgency) { S.classifyUrgency = urgency.value; return; }
      var ackInput = hit(event, "#sreAckRef");
      if (ackInput) { S.ackRef = String(ackInput.value || "").trim(); }
    });

    view.addEventListener("input", function (event) {
      var ackInput = hit(event, "#sreAckRef");
      if (ackInput) S.ackRef = String(ackInput.value || "").trim();
    });
  }

  function bindModal() {
    var mask = $("sreModalMask");
    if (!mask) return;
    mask.addEventListener("click", function (event) {
      if (event.target === mask) { closeModal(); return; }
      var action = hit(event, "[data-act]");
      if (!action) return;
      var act = action.getAttribute("data-act");
      if (act === "modal-close") { closeModal(); return; }
      if (act === "add-step") { addStep(); return; }
      if (act === "remove-step") { removeStep(Number(action.getAttribute("data-idx"))); return; }
      if (act === "save-policy") { savePolicy(action); return; }
      if (act === "save-postmortem") { savePostmortem(action); return; }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape" || !mask || mask.hidden) return;
      /* 确认/提示弹窗在最上层时，Escape 只关闭它，不连带关掉页面弹窗与未保存输入 */
      if (document.querySelector(".cx-mask")) return;
      closeModal();
    });
  }

  function init() {
    var DS = global.DS;
    if (DS) {
      try { DS.initBrand(); } catch (e) { /* 非关键 */ }
      try { DS.bindThemeBridge(); } catch (e) { /* 非关键 */ }
    }
    bindTabs();
    bindView();
    bindModal();
    var sec = "matrix";
    try {
      var requested = new URLSearchParams(global.location.search).get("sec");
      if (requested && SECS.indexOf(requested) >= 0) sec = requested;
    } catch (e) { /* 非浏览器环境回退矩阵 */ }
    switchSection(sec, { skipUrl: true });
  }

  global.SreConsole = {
    state: S,
    switchSection: switchSection,
    reload: loadSection,
    renderMatrix: renderMatrix
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})(typeof window !== "undefined" ? window : this);
