/* form-engine.js — FormSchema 表单渲染器（T3.1）
 *
 * 单一渲染引擎收敛三套历史表单实现（门户 openForm / ops-console openForm /
 * console-ext 内联表单），配置型功能「改 JSON 不改代码」：
 *
 *   FormEngine.render(container, schema, opts) → ctrl
 *     schema = { title, desc, mode: "create"|"edit"|"view", submitLabel,
 *                fields: [FieldSpec, ...] }
 *     FieldSpec = {
 *       key, label, type, required, default, options, placeholder, help,
 *       full, readonly, rows, min, max, minlen, maxlen, pattern,
 *       when: { field, eq|ne|in|not_in }          // 联动显隐（隐藏字段不提交）
 *     }
 *     type: text | textarea | number | select | radio | checkbox | switch |
 *           date | datetime | password | tags | hidden
 *     ctrl = { getValues(), validate(), setMode(m), onChange(fn) }
 *
 * 兼容层：旧门户字段 {name,label,type,value,options,required} 与
 * ops-console 字段 {k,title,type,def,full,help,readonly} 自动规范化。
 */
(function (global) {
  "use strict";

  /* 样式随引擎走：任一页面引入 form-engine.js 即获得 fe-* 样式（幂等注入） */
  if (!document.getElementById("fe-style")) {
    var st = document.createElement("style");
    st.id = "fe-style";
    st.textContent = ".fe-desc{grid-column:1/-1;font-size:12px;color:#5b6b62;margin-bottom:6px}" +
      '.fe-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px}' +
      '.fe-grid .fe-fld{display:flex;flex-direction:column;gap:4px;min-width:0}' +
      ".fe-grid .fe-full{grid-column:1/-1}" +
      '.fe-lab{font-size:12px;font-weight:600;color:inherit}' +
      '.fe-req{color:#d94b3d;font-style:normal;margin-left:2px}' +
      '.fe-help{font-size:11px;color:#6b7a71}' +
      '.fe-err{font-size:11px;color:#d94b3d;min-height:14px}' +
      '.fe-fld input,.fe-fld select,.fe-fld textarea{border:1px solid #d6e2da;border-radius:8px;' +
      "padding:7px 10px;font-size:13px;background:#fff;color:inherit;width:100%;box-sizing:border-box}" +
      '.fe-fld input:focus,.fe-fld select:focus,.fe-fld textarea:focus{outline:none;' +
      "border-color:var(--ds-brand,#0A7F4B);box-shadow:0 0 0 2px color-mix(in srgb, var(--ds-brand,#0A7F4B) 12%, transparent)}" +
      '.fe-bad input,.fe-bad select,.fe-bad textarea{border-color:#d94b3d}' +
      '.fe-fld input:disabled,.fe-fld select:disabled,.fe-fld textarea:disabled{background:#f2f5f3;' +
      "color:#80908a;cursor:not-allowed}" +
      '.fe-radio{display:flex;gap:12px;flex-wrap:wrap;padding-top:2px}' +
      '.fe-opt{display:inline-flex;align-items:center;gap:5px;font-size:13px}' +
      '.fe-switch{display:inline-flex;align-items:center;gap:8px;cursor:pointer}' +
      ".fe-switch input{width:auto}" +
      '@media(max-width:720px){.fe-grid{grid-template-columns:1fr}}';
    document.head.appendChild(st);
  }

  var TYPES = ["text", "textarea", "number", "select", "radio", "checkbox",
    "switch", "date", "datetime", "password", "tags", "hidden"];

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function toArray(v) { return v == null ? [] : (Array.isArray(v) ? v : [v]); }

  function normOptions(o) {
    return toArray(o).map(function (x) {
      if (x && typeof x === "object") {
        return { value: x.value != null ? x.value : x[0],
                 label: x.label != null ? x.label : x[1] };
      }
      return { value: x, label: String(x) };
    });
  }

  /* 三套字段格式 → 规范 FieldSpec */
  function normField(f) {
    f = f || {};
    var key = f.key || f.name || f.k || "";
    var def = f.default != null ? f.default
      : (f.value != null ? f.value : (f.def != null ? f.def : ""));
    var type = f.type || "text";
    var out = {
      key: key,
      label: f.label || f.title || key,
      type: type === "hidden" ? "hidden" : (TYPES.indexOf(type) >= 0 ? type : "text"),
      default: def,
      options: normOptions(f.options),
      required: !!(f.required || f.req),
      full: !!f.full,
      help: f.help || "",
      placeholder: f.placeholder || "",
      readonly: !!f.readonly,
      when: f.when || null,
      min: f.min, max: f.max,
      minlen: f.minlen, maxlen: f.maxlen,
      pattern: f.pattern || "",
    };
    if (f.rows) out.rows = parseInt(f.rows, 10) || 3;
    if (out.type === "hidden") out.hidden = true;
    return out;
  }

  function normalize(fieldsOrSchema) {
    var s = fieldsOrSchema || [];
    if (!Array.isArray(s) && typeof s === "object") {
      return {
        title: s.title || "",
        desc: s.desc || "",
        mode: s.mode === "view" || s.mode === "edit" ? s.mode : "create",
        submitLabel: s.submitLabel || "确定",
        fields: (s.fields || []).map(normField),
      };
    }
    return { title: "", desc: "", mode: "create", submitLabel: "确定",
             fields: toArray(s).map(normField) };
  }

  function whenMatch(when, values) {
    if (!when || !when.field) return true;
    var s = String(values[when.field] == null ? "" : values[when.field]);
    if ("eq" in when && s !== String(when.eq)) return false;
    if ("ne" in when && s === String(when.ne)) return false;
    if ("in" in when && toArray(when.in).map(String).indexOf(s) < 0) return false;
    if ("not_in" in when && toArray(when.not_in).map(String).indexOf(s) >= 0) return false;
    return true;
  }

  function validateField(f, raw) {
    if (f.hidden || f.type === "hidden") return null;
    var v = raw == null ? "" : String(raw).trim();
    if (f.required && !v) return "必填";
    if (!v) return null;
    if (f.type === "number") {
      var n = Number(v);
      if (isNaN(n)) return "必须是数字";
      if (f.min != null && n < f.min) return "不能小于 " + f.min;
      if (f.max != null && n > f.max) return "不能大于 " + f.max;
    } else {
      if (f.minlen != null && v.length < f.minlen) return "至少 " + f.minlen + " 个字符";
      if (f.maxlen != null && v.length > f.maxlen) return "最多 " + f.maxlen + " 个字符";
    }
    if (f.pattern) {
      try { if (!(new RegExp(f.pattern)).test(v)) return "格式不符"; } catch (e) { /* 非法正则跳过 */ }
    }
    return null;
  }

  function inputHtml(f, val, disabled) {
    var v = val == null ? "" : val;
    var id = "fe_" + f.key;
    var dis = disabled ? " disabled" : "";
    var ro = f.readonly && !disabled ? " readonly" : "";
    var ph = f.placeholder ? ' placeholder="' + esc(f.placeholder) + '"' : "";
    var h = "";
    if (f.type === "hidden") {
      return '<input type="hidden" id="' + id + '" data-key="' + esc(f.key) + '" value="' + esc(v) + '">';
    }
    if (f.type === "textarea") {
      h = '<textarea id="' + id + '" data-key="' + esc(f.key) + '" rows="' + (f.rows || 3) + '"' +
        ph + dis + ro + ">" + esc(v) + "</textarea>";
    } else if (f.type === "select") {
      h = '<select id="' + id + '" data-key="' + esc(f.key) + '"' + dis + ro + ">" +
        f.options.map(function (o) {
          return '<option value="' + esc(o.value) + '"' +
            (String(o.value) === String(v) ? " selected" : "") + ">" + esc(o.label) + "</option>";
        }).join("") + "</select>";
    } else if (f.type === "radio") {
      h = '<div class="fe-radio" data-key="' + esc(f.key) + '">' +
        f.options.map(function (o) {
          return '<label class="fe-opt"><input type="radio" name="' + id + '" value="' +
            esc(o.value) + '"' + (String(o.value) === String(v) ? " checked" : "") + dis + ro +
            ">" + esc(o.label) + "</label>";
        }).join("") + "</div>";
    } else if (f.type === "checkbox" || f.type === "switch") {
      var on = v === true || v === "1" || v === 1 || v === "true" || v === "启用" || v === "on";
      if (f.type === "switch") {
        h = '<label class="fe-switch"><input type="checkbox" id="' + id + '" data-key="' +
          esc(f.key) + '" data-type="' + f.type + '"' + (on ? " checked" : "") + dis + ro +
          '><span class="fe-slider"></span><span class="fe-lab">' + (on ? "已启用" : "已停用") +
          "</span></label>";
      } else {
        h = '<select id="' + id + '" data-key="' + esc(f.key) + '"' + dis + ro + ">" +
          '<option value="1"' + (on ? " selected" : "") + '>启用</option>' +
          '<option value="0"' + (!on ? " selected" : "") + ">停用</option></select>";
      }
    } else if (f.type === "tags") {
      // 标签输入：逗号分隔自由输入，收集时拆为数组
      h = '<input type="text" id="' + id + '" data-key="' + esc(f.key) +
        '" data-type="tags" value="' + esc(Array.isArray(v) ? v.join(",") : v) + '"' +
        ' placeholder="多个值用逗号分隔"' + ph + dis + ro + ">";
    } else {
      var t = f.type === "number" ? "number" : (f.type === "password" ? "password" :
        (f.type === "date" ? "date" : (f.type === "datetime" ? "datetime-local" : "text")));
      h = '<input type="' + t + '" id="' + id + '" data-key="' + esc(f.key) + '" value="' +
        esc(v) + '"' + ph + dis + ro +
        (f.min != null && f.type === "number" ? ' min="' + f.min + '"' : "") +
        (f.max != null && f.type === "number" ? ' max="' + f.max + '"' : "") +
        (f.maxlen ? ' maxlength="' + f.maxlen + '"' : "") + ">";
    }
    return h;
  }

  function fieldHtml(f, val, mode) {
    if (f.type === "hidden") return inputHtml(f, val, false);
    var dis = mode === "view";
    var req = f.required ? ' <i class="fe-req">*</i>' : "";
    var help = f.help ? '<div class="fe-help">' + esc(f.help) + "</div>" : "";
    return '<div class="fe-fld' + (f.full ? " fe-full" : "") + '" data-key="' + esc(f.key) + '">' +
      '<label class="fe-lab">' + esc(f.label) + req + "</label>" +
      inputHtml(f, val, dis) + help + '<div class="fe-err"></div></div>';
  }

  /* 渲染入口 */
  function render(container, fieldsOrSchema, opts) {
    opts = opts || {};
    var schema = normalize(fieldsOrSchema);
    if (opts.mode) schema.mode = opts.mode;
    var values = {};
    Object.keys(opts.values || {}).forEach(function (k) { values[k] = opts.values[k]; });
    // create 模式 default 生效；edit 模式 values 优先、default 兜底；view 模式同 edit
    schema.fields.forEach(function (f) {
      if (values[f.key] == null && f.default != null && f.default !== "") {
        values[f.key] = f.default;
      }
      if (values[f.key] == null) values[f.key] = "";
    });

    var html = schema.desc ? '<div class="fe-desc">' + esc(schema.desc) + "</div>" : "";
    html += '<div class="fe-grid">' +
      schema.fields.map(function (f) { return fieldHtml(f, values[f.key], schema.mode); }).join("") +
      "</div>";
    container.innerHTML = html;

    var changeFns = [];

    function readField(f) {
      var el = container.querySelector('[id="fe_' + f.key + '"]');
      if (!el) {
        // radio 走 name 组
        var rd = container.querySelector('input[name="fe_' + f.key + '"]:checked');
        return rd ? rd.value : values[f.key];
      }
      if (f.type === "checkbox" || f.type === "switch") {
        if (el.tagName === "SELECT") return el.value === "1" ? 1 : 0;
        return !!el.checked;
      }
      if (f.type === "tags") {
        return el.value.split(/[,，]/).map(function (s) { return s.trim(); })
          .filter(function (s) { return s; });
      }
      if (f.type === "number") {
        return el.value === "" ? "" : Number(el.value);
      }
      return el.value;
    }

    function collect() {
      var out = {};
      schema.fields.forEach(function (f) {
        out[f.key] = readField(f);
      });
      return out;
    }

    function visible(f, cur) {
      return f.hidden || f.type === "hidden" ? true : whenMatch(f.when, cur);
    }

    /* when 联动：值变化时重算全部字段显隐；隐藏字段不参与提交 */
    function refreshWhen() {
      var cur = collect();
      schema.fields.forEach(function (f) {
        var box = container.querySelector('.fe-fld[data-key="' + f.key + '"]');
        if (!box || f.hidden || f.type === "hidden") return;
        var show = whenMatch(f.when, cur);
        box.style.display = show ? "" : "none";
        box.setAttribute("aria-hidden", show ? "false" : "true");
      });
    }

    function showErr(f, msg) {
      var box = container.querySelector('.fe-fld[data-key="' + f.key + '"]');
      if (!box) return;
      var err = box.querySelector(".fe-err");
      if (err) err.textContent = msg || "";
      box.classList.toggle("fe-bad", !!msg);
    }

    var ctrl = {
      getValues: function () {
        var cur = collect();
        var out = {};
        schema.fields.forEach(function (f) {
          if (!visible(f, cur)) return;   // 联动隐藏的字段不提交
          out[f.key] = cur[f.key];
        });
        return out;
      },
      validate: function () {
        if (schema.mode === "view") return true;
        var cur = ctrl.getValues();
        var firstBad = null;
        schema.fields.forEach(function (f) {
          if (!visible(f, cur)) { showErr(f, ""); return; }
          var msg = validateField(f, cur[f.key]);
          showErr(f, msg || "");
          if (msg && !firstBad) firstBad = f;
        });
        if (firstBad) {
          var box = container.querySelector('.fe-fld[data-key="' + firstBad.key + '"]');
          var el = box && (box.querySelector("input,select,textarea") || box);
          if (el && el.focus) try { el.focus(); } catch (e) { /* view 模式忽略 */ }
        }
        return !firstBad;
      },
      setMode: function (m) {
        schema.mode = (m === "view" || m === "edit") ? m : "create";
        container.querySelectorAll(".fe-fld input,.fe-fld select,.fe-fld textarea")
          .forEach(function (el) { el.disabled = schema.mode === "view" || el.dataset.ro === "1"; });
      },
      onChange: function (fn) { if (typeof fn === "function") changeFns.push(fn); },
      submitLabel: schema.submitLabel,
      mode: schema.mode,
      destroy: function () { container.innerHTML = ""; changeFns = []; },
    };

    container.addEventListener("input", function () {
      refreshWhen();
      changeFns.forEach(function (fn) { try { fn(ctrl.getValues()); } catch (e) { /* 单个监听失败不影响 */ } });
    });
    container.addEventListener("change", function () {
      // switch 的文案与 checkbox 数字即时更新
      container.querySelectorAll(".fe-switch input[type=checkbox]").forEach(function (el) {
        var lab = el.parentElement.querySelector(".fe-lab");
        if (lab) lab.textContent = el.checked ? "已启用" : "已停用";
      });
      refreshWhen();
      changeFns.forEach(function (fn) { try { fn(ctrl.getValues()); } catch (e) { /* 同上 */ } });
    });
    refreshWhen();
    return ctrl;
  }

  global.FormEngine = { render: render, normalize: normalize,
    validateField: validateField, whenMatch: whenMatch, TYPES: TYPES };
})(window);
