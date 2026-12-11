/* ==========================================================================
 * theme-panel.js —— 主题与外观设置面板（T1.3：多主题色 + RGB 自由调节）
 * --------------------------------------------------------------------------
 * 右侧抽屉：外观模式（浅色 / 暗色 / 跟随系统）× 品牌色（预设主题 + RGB/HSL/
 * 十六进制/原生取色器四式输入，实时全站预览）。显示偏好沿用 ui-kit.js。
 * 持久化：localStorage 即时生效（离线可用），登录后合并保存到 /api/prefs
 * （跨设备随账号漫游）。依赖 ds-tokens.js（DS.setBrand / DS.PRESETS）。
 * 暴露全局：ThemePanel.open() / ThemePanel.close() / ThemePanel.syncStatus()
 * ========================================================================== */
(function (global) {
  "use strict";

  var DS = global.DS;
  var MODE_KEY = "ops.theme.mode";
  var SYNC_STATE = "idle"; // idle | saving | saved | local

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* R3.2：主题面板 emoji 图标迁移到 icons.js SVG（icons.js 未加载时回退 emoji） */
  function ico(name, size, fb) {
    return (global.DS && global.DS.icon) ? global.DS.icon(name, size) : (fb || "");
  }

  function mode() {
    try { return global.localStorage.getItem(MODE_KEY) || "light"; } catch (e) { return "light"; }
  }
  function resolved() {
    var m = mode();
    if (m === "auto") {
      try { return (global.matchMedia && global.matchMedia("(prefers-color-scheme: dark)").matches)
        ? "dark" : "light"; } catch (e) { return "light"; }
    }
    return m === "dark" ? "dark" : "light";
  }

  function toast(msg, err) {
    if (global.OpsUI && global.OpsUI.toast) { global.OpsUI.toast(msg, err); return; }
    try { global.console.log("[theme]", msg); } catch (e) {}
  }

  /* ---------------- 后端同步（登录态 fire-and-forget） ---------------- */
  var syncTimer = null;
  function saveRemote() {
    if (!global.fetch) { SYNC_STATE = "local"; syncStatus(); return; }
    SYNC_STATE = "saving"; syncStatus();
    clearTimeout(syncTimer);
    syncTimer = setTimeout(function () {
      var body = JSON.stringify({ prefs: {
        theme: mode(),
        brand: DS ? DS.brand() : null
      } });
      global.fetch("/api/prefs", { method: "POST",
        headers: { "Content-Type": "application/json" }, body: body
      }).then(function (r) {
        SYNC_STATE = r.ok ? "saved" : "local"; syncStatus();
      }).catch(function () { SYNC_STATE = "local"; syncStatus(); });
    }, 900);
  }

  function syncStatusText() {
    if (SYNC_STATE === "saving") return "保存中…";
    if (SYNC_STATE === "saved") return "已同步到账号，跨设备生效";
    if (SYNC_STATE === "local") return "仅保存在本机（登录后自动同步）";
    return "";
  }
  function syncStatus() {
    var el = document.getElementById("tpSync");
    if (el) el.textContent = syncStatusText();
  }

  /* ---------------- 样式（内嵌注入，消费 --ds-* 令牌） ---------------- */
  var STYLE = [
    ".tp-mask{position:fixed;inset:0;z-index:11000;background:rgba(10,24,16,.28);opacity:0;pointer-events:none;transition:opacity .18s}",
    ".tp-mask.show{opacity:1;pointer-events:auto}",
    ".tp-panel{position:fixed;top:0;right:0;height:100%;width:min(392px,94vw);z-index:11001;",
    "  background:var(--ds-surface,#fff);border-left:1px solid var(--ds-line,#E2E9E5);",
    "  box-shadow:var(--ds-shadow-pop,0 12px 32px rgba(20,50,35,.16));",
    "  transform:translateX(102%);transition:transform .22s cubic-bezier(.2,.7,.2,1);",
    "  display:flex;flex-direction:column;font-size:var(--ds-fs-body,14px);color:var(--ds-ink,#16241C)}",
    ".tp-mask.show .tp-panel{transform:translateX(0)}",
    ".tp-head{display:flex;align-items:center;padding:16px 18px 12px;border-bottom:1px solid var(--ds-line-2,#EDF2EF)}",
    ".tp-head b{flex:1;font-size:16px}",
    ".tp-x{cursor:pointer;border:none;background:none;font-size:20px;color:var(--ds-muted,#6B7A72);line-height:1;padding:4px 6px}",
    ".tp-body{flex:1;overflow:auto;padding:6px 18px 18px}",
    ".tp-sec{padding:14px 0;border-bottom:1px dashed var(--ds-line,#E2E9E5)}",
    ".tp-sec:last-child{border-bottom:none}",
    ".tp-t{font-weight:700;margin-bottom:4px}",
    ".tp-d{font-size:12px;color:var(--ds-muted,#6B7A72);line-height:1.6;margin-bottom:10px}",
    ".tp-seg{display:flex;gap:6px}",
    ".tp-seg button{flex:1;height:34px;border:1px solid var(--ds-line,#E2E9E5);border-radius:var(--ds-r-ctrl,8px);",
    "  background:var(--ds-surface-2,#FBFDFC);color:var(--ds-ink,#16241C);cursor:pointer;font-size:13px}",
    ".tp-seg button.on{background:var(--ds-brand,#008844);color:var(--ds-on-brand,#000);border-color:transparent;font-weight:700}",
    ".tp-swatches{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}",
    ".tp-sw{border:none;background:none;cursor:pointer;text-align:center;padding:4px 2px;border-radius:10px}",
    ".tp-sw .dot{width:30px;height:30px;border-radius:50%;margin:0 auto 5px;border:2px solid var(--ds-line,#E2E9E5)}",
    ".tp-sw.on .dot{outline:2px solid var(--ds-ink,#16241C);outline-offset:2px}",
    ".tp-sw span{font-size:11.5px;color:var(--ds-ink-2,#33453A)}",
    ".tp-row{display:flex;gap:8px;align-items:center;margin-top:10px}",
    ".tp-row label{font-size:12px;color:var(--ds-muted,#6B7A72);width:44px;flex:0 0 auto}",
    ".tp-row input[type=number]{width:64px;padding:5px 6px;border:1px solid var(--ds-line,#E2E9E5);",
    "  border-radius:8px;background:var(--ds-surface-2,#FBFDFC);color:var(--ds-ink,#16241C);font-size:12.5px}",
    ".tp-row input[type=text]{flex:1;padding:5px 8px;border:1px solid var(--ds-line,#E2E9E5);",
    "  border-radius:8px;background:var(--ds-surface-2,#FBFDFC);color:var(--ds-ink,#16241C);font-size:12.5px;",
    "  font-family:ui-monospace,Menlo,monospace;text-transform:uppercase}",
    ".tp-color{width:42px;height:32px;padding:2px;border:1px solid var(--ds-line,#E2E9E5);border-radius:8px;background:none;cursor:pointer}",
    ".tp-range{flex:1;min-width:0;height:22px;accent-color:var(--ds-brand,#008844);cursor:pointer}",
    ".tp-num{width:34px;text-align:right;font-size:11.5px;color:var(--ds-muted,#6B7A72);font-variant-numeric:tabular-nums}",
    ".tp-scale{display:grid;grid-template-columns:repeat(11,1fr);gap:2px;margin-top:12px}",
    ".tp-scale i{display:block;height:22px;border-radius:4px;border:1px solid rgba(0,0,0,.06)}",
    ".tp-cx{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin-top:8px}",
    ".tp-cx span{font-size:10.5px;padding:5px 6px;border-radius:6px;background:var(--ds-surface-2,#FBFDFC);",
    "  border:1px solid var(--ds-line,#E2E9E5);color:var(--ds-muted,#6B7A72);line-height:1.45}",
    ".tp-cx b{display:block;font-size:12px;color:var(--ds-ink,#16241C)}",
    ".tp-cx .good b{color:var(--ds-brand-600,#008844)}",
    ".tp-cx .bad b{color:var(--ds-danger,#D94B3D)}",
    ".tp-hint{font-size:11.5px;color:var(--ds-muted,#6B7A72);margin-top:10px;line-height:1.6}",
    ".tp-link{background:var(--ds-brand-50,#EEF6F2);color:var(--ds-brand-600,#008844);border:1px solid var(--ds-brand-50,#EEF6F2);",
    "  border-radius:8px;padding:7px 12px;cursor:pointer;font-size:12.5px}",
    ".tp-foot{display:flex;gap:10px;align-items:center;padding:12px 18px;border-top:1px solid var(--ds-line-2,#EDF2EF)}",
    ".tp-foot .st{flex:1;font-size:11.5px;color:var(--ds-muted,#6B7A72)}",
    ".tp-ghost{border:1px solid var(--ds-line,#E2E9E5);background:none;color:var(--ds-ink-2,#33453A);",
    "  border-radius:8px;padding:7px 14px;cursor:pointer;font-size:12.5px}",
    ".tp-ok{background:var(--ds-brand,#008844);color:var(--ds-on-brand,#000);border:none;border-radius:8px;padding:7px 18px;cursor:pointer;font-weight:700}"
  ].join("");

  var mask = null;

  /* ---------------- 自定义色输入行：四式联动 ---------------- */
  function fieldRow(label, fields) {
    return '<div class="tp-row"><label>' + esc(label) + "</label>" + fields + "</div>";
  }
  function numInput(id, max) {
    return '<input type="number" id="' + id + '" min="0" max="' + max + '" step="1">';
  }

  function rangeRow(id, label) {
    return '<div class="tp-row"><label>' + esc(label) + '</label>' +
      '<input type="range" id="' + id + '" min="0" max="255" step="1" class="tp-range" ' +
      'aria-label="' + esc(label) + ' 通道">' +
      '<output class="tp-num" id="' + id + 'v" for="' + id + '">0</output></div>';
  }
  function customHtml() {
    return [
      '<div style="height:10px"></div>',
      '<div class="tp-row"><label>取色</label>',
      '<input type="color" id="tpColor" class="tp-color" aria-label="打开系统取色器">',
      '<input type="text" id="tpHex" maxlength="7" placeholder="#008844" spellcheck="false"></div>',
      rangeRow("tpR", "R"), rangeRow("tpG", "G"), rangeRow("tpB", "B"),
      fieldRow("HSL", numInput("tpH", 360) + numInput("tpS", 100) + numInput("tpL", 100)),
      '<div class="tp-scale" id="tpScale" aria-label="品牌色 11 级色阶"></div>',
      '<div class="tp-cx" id="tpCx" aria-label="品牌色对比度提示"></div>',
      '<div class="tp-hint">滑杆 / Hex / 取色器实时联动；11 级色阶与正文、按钮、暗色三组',
      '对比度即时预览。品牌色之上的文字按 WCAG 自动适配黑 / 白。</div>'
    ].join("");
  }
  function syncOut(id, val) {
    var o = mask && mask.querySelector("#" + id + "v");
    if (o) o.textContent = Math.round(val);
  }
  var SCALE_LEVELS = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950];
  function renderScale(hex) {
    if (!mask) return;
    var box = mask.querySelector("#tpScale"), cx = mask.querySelector("#tpCx");
    var sc = DS && DS.colorKit && DS.colorKit.scale ? DS.colorKit.scale(hex) : null;
    if (!box || !sc) { if (box) box.innerHTML = ""; if (cx) cx.innerHTML = ""; return; }
    box.innerHTML = sc.map(function (c, i) {
      return '<i style="background:' + c + '" title="' + SCALE_LEVELS[i] + " · " + c + '"></i>';
    }).join("");
    if (!cx) return;
    var c = DS.colorKit.contrast;
    var ink = (DS.get && DS.get("on-brand")) || DS.colorKit.brandInk(sc[5]);
    var body = c(sc[6], "#FFFFFF");
    var btn = Math.min(c(ink, sc[5]), c(ink, sc[6]));
    var dark = c(sc[5], "#121A15");
    var cell = function (label, val) {
      return '<span class="' + (val >= 4.5 ? "good" : "bad") + '"><b>' +
        val.toFixed(2) + ":1</b>" + label + "</span>";
    };
    cx.innerHTML = cell("正文 / 白底", body) + cell("按钮 / 前景", btn) + cell("暗色 / 深底", dark);
  }

  function build() {
    var st = document.createElement("style");
    st.textContent = STYLE;
    document.head.appendChild(st);

    mask = document.createElement("div");
    mask.className = "tp-mask";
    mask.innerHTML =
      '<div class="tp-panel" role="dialog" aria-label="主题与外观设置">' +
        '<div class="tp-head"><b>' + ico("palette", 16, "🎨") + " 主题与外观</b>" +
          '<button type="button" class="tp-x" id="tpClose" title="关闭">×</button></div>' +
        '<div class="tp-body">' +
          '<div class="tp-sec"><div class="tp-t">外观模式</div>' +
            '<div class="tp-d">跟随系统时随操作系统明暗偏好自动切换。</div>' +
            '<div class="tp-seg" id="tpMode">' +
              '<button type="button" data-v="light">' + ico("sun", 14, "☀️") + " 浅色</button>" +
              '<button type="button" data-v="dark">' + ico("moon", 14, "🌙") + " 暗色</button>" +
              '<button type="button" data-v="auto">' + ico("monitor", 14, "🖥") + " 跟随系统</button></div></div>" +
          '<div class="tp-sec"><div class="tp-t">主题色</div>' +
            '<div class="tp-d">选择预设或自定义任意颜色，图表、组件、按钮全站同步生效。</div>' +
            '<div class="tp-swatches" id="tpSwatches"></div>' +
            '<div id="tpCustom">' + customHtml() + "</div></div>" +
          '<div class="tp-sec"><div class="tp-t">显示偏好</div>' +
            '<div class="tp-d">界面密度、字号、斑马纹、圆角、动效等在显示偏好中心设置。</div>' +
            '<button type="button" class="tp-link" id="tpUIKit">' + ico("settings", 13, "⚙") + " 打开显示偏好中心</button></div>" +
        "</div>" +
        '<div class="tp-foot"><span class="st" id="tpSync"></span>' +
          '<button type="button" class="tp-ghost" id="tpReset">恢复默认</button>' +
          '<button type="button" class="tp-ok" id="tpDone">完成</button></div>' +
      "</div>";
    document.body.appendChild(mask);
    mask.addEventListener("click", function (e) { if (e.target === mask) close(); });
    mask.querySelector("#tpClose").onclick = close;
    mask.querySelector("#tpDone").onclick = close;
    mask.querySelector("#tpUIKit").onclick = function () {
      close();
      if (global.UIKit && global.UIKit.open) global.UIKit.open("prefs");
    };
    mask.querySelector("#tpReset").onclick = function () {
      if (!(global.confirmModal ? global.confirmModal("恢复默认", "恢复默认主题色（企业绿）与浅色外观？", true)
            : global.confirm("恢复默认主题色（企业绿）与浅色外观？"))) return;
      try { global.localStorage.removeItem("ops.brand.v1"); } catch (e) {}
      try { global.localStorage.setItem(MODE_KEY, "light"); } catch (e) {}
      applyAll("light", null);
      render();
      saveRemote();
      toast("已恢复默认主题");
    };

    /* 外观模式切换 */
    mask.querySelector("#tpMode").addEventListener("click", function (e) {
      var b = e.target.closest("button[data-v]");
      if (!b) return;
      try { global.localStorage.setItem(MODE_KEY, b.dataset.v); } catch (err) {}
      applyAll(resolved(), DS ? DS.brand() : null);
      render();
      saveRemote();
    });

    /* 预设色板 */
    var sw = mask.querySelector("#tpSwatches");
    sw.innerHTML = (DS ? DS.PRESETS : []).map(function (p) {
      return '<button type="button" class="tp-sw" data-hex="' + p.hex + '" data-key="' + p.key + '">' +
        '<span class="dot" style="background:' + p.hex + '"></span><span>' + esc(p.name) + "</span></button>";
    }).join("");
    sw.addEventListener("click", function (e) {
      var b = e.target.closest(".tp-sw");
      if (!b) return;
      applyAll(resolved(), b.dataset.hex);
      render();
      saveRemote();
    });

    /* 自定义色：四式联动 */
    var c = mask.querySelector("#tpColor"), hx = mask.querySelector("#tpHex"),
        rI = mask.querySelector("#tpR"), gI = mask.querySelector("#tpG"), bI = mask.querySelector("#tpB"),
        hI = mask.querySelector("#tpH"), sI = mask.querySelector("#tpS"), lI = mask.querySelector("#tpL");
    var lock = false;
    function pushHex(hex, from) {
      if (!DS || !DS.colorKit.isValidHex(hex)) return;
      var rgb = DS.colorKit.hexToRgb(hex);
      var hsl = DS.colorKit.rgbToHsl(rgb.r, rgb.g, rgb.b);
      lock = true;
      if (from !== "color") c.value = hex;
      if (from !== "hex") hx.value = hex;
      if (from !== "rgb") {
        rI.value = Math.round(rgb.r); gI.value = Math.round(rgb.g); bI.value = Math.round(rgb.b);
      }
      syncOut("tpR", rgb.r); syncOut("tpG", rgb.g); syncOut("tpB", rgb.b);
      if (from !== "hsl") {
        hI.value = Math.round(hsl.h); sI.value = Math.round(hsl.s); lI.value = Math.round(hsl.l);
      }
      lock = false;
    }
    c.addEventListener("input", function () { if (!lock) { pushHex(c.value, "color"); commit(c.value); } });
    hx.addEventListener("change", function () { if (!lock && DS.colorKit.isValidHex(hx.value)) { pushHex(hx.value, "hex"); commit(hx.value); } });
    function rgbCommit() {
      if (lock) return;
      var r = +rI.value, g = +gI.value, b = +bI.value;
      if ([r,g,b].some(function (v) { return isNaN(v) || v < 0 || v > 255; })) return;
      var hex = DS.colorKit.rgbToHex(r, g, b);
      pushHex(hex, "rgb"); commit(hex);
    }
    function hslCommit() {
      if (lock) return;
      var h = +hI.value, s = +sI.value, l = +lI.value;
      if (isNaN(h) || isNaN(s) || isNaN(l) || h < 0 || h > 360 || s < 0 || s > 100 || l < 0 || l > 100) return;
      var o = DS.colorKit.hslToRgb(h, s, l);
      var hex = DS.colorKit.rgbToHex(o.r, o.g, o.b);
      pushHex(hex, "hsl"); commit(hex);
    }
    [rI, gI, bI].forEach(function (el) { el.addEventListener("input", rgbCommit); });
    [hI, sI, lI].forEach(function (el) { el.addEventListener("input", hslCommit); });
    function commit(hex) {
      applyAll(resolved(), hex);
      render();
      saveRemote();
    }
  }

  /* 应用明暗 + 品牌色：门户侧由 app.js 提供的主题函数接管广播 */
  function applyAll(theme, hex) {
    if (typeof global.applyThemeUI === "function") {
      global.applyThemeUI(theme, hex);
    } else {
      try { document.documentElement.dataset.theme = theme; } catch (e) {}
      if (DS) DS.setBrand(hex, { dark: theme === "dark" });
    }
  }

  function render() {
    if (!mask) return;
    var m = mode();
    mask.querySelectorAll("#tpMode button").forEach(function (b) {
      b.classList.toggle("on", b.dataset.v === m);
    });
    var cur = DS ? (DS.brand() || DS.get("brand")) : null;
    mask.querySelectorAll(".tp-sw").forEach(function (b) {
      b.classList.toggle("on", !!cur && b.dataset.hex.toUpperCase() === cur.toUpperCase());
    });
    if (cur) {
      var c = mask.querySelector("#tpColor"), hx = mask.querySelector("#tpHex");
      try { c.value = cur; } catch (e) {}
      hx.value = cur;
      var rgb = DS.colorKit.hexToRgb(cur);
      if (rgb) {
        var hsl = DS.colorKit.rgbToHsl(rgb.r, rgb.g, rgb.b);
        mask.querySelector("#tpR").value = Math.round(rgb.r);
        mask.querySelector("#tpG").value = Math.round(rgb.g);
        mask.querySelector("#tpB").value = Math.round(rgb.b);
        syncOut("tpR", rgb.r); syncOut("tpG", rgb.g); syncOut("tpB", rgb.b);
        mask.querySelector("#tpH").value = Math.round(hsl.h);
        mask.querySelector("#tpS").value = Math.round(hsl.s);
        mask.querySelector("#tpL").value = Math.round(hsl.l);
      }
      renderScale(cur);
    }
    syncStatus();
  }

  function open() {
    if (!mask) build();
    render();
    mask.classList.add("show");
  }
  function close() { if (mask) mask.classList.remove("show"); }

  global.ThemePanel = { open: open, close: close, syncStatus: syncStatus };
})(typeof window !== "undefined" ? window : this);
