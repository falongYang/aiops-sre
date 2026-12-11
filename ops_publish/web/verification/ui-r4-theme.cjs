/* UI R4.1 验收：全站主题色系统（11 级品牌阶 / 对比度 / 语义解耦 / 主题桥 / 旧色清零）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r4-theme.cjs
 * 覆盖：8 套预设各派生 11 级色阶；brand-600 对白底 ≥4.5；on-brand 对 brand-500/600 ≥4.5；
 *       暗色品牌对深底 ≥4.5；--ds-ok 与品牌解耦；模拟 ops:theme 后根变量更新；
 *       主题面板滑杆/11 级 swatch/三组对比度提示；静态扫描旧品牌绿清零。
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const root = path.resolve(__dirname, "../../..");
const web = path.join(root, "code/web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");
let pass = 0;
const ok = (name, fn) => { fn(); pass++; console.log("  ✓ " + name); };

console.log("UI R4.1 · 全站主题色系统验收");

const dsJs = read("ds-tokens.js"), dsCss = read("design-system.css"),
      dtCss = read("design-tokens.css"), tpJs = read("theme-panel.js");
const LEVELS = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950];
const DEEP = "#121A15";
const WHITE = "#FFFFFF";

function boot() {
  const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>",
    { url: "http://localhost/", runScripts: "outside-only" });
  dom.window.eval(dsJs);
  return dom;
}
const dom0 = boot();
const w0 = dom0.window;
const ck = w0.DS.colorKit;

/* ---------- 1. 令牌与 API 兼容 ---------- */
ok("DS 兼容 API 完整（FB/SEQ/PRESETS/colorKit/setBrand/brand/initBrand/bindThemeBridge）", () => {
  for (const k of ["get", "palette", "onChange", "setBrand", "brand", "initBrand",
    "bindThemeBridge", "emit"]) assert.equal(typeof w0.DS[k], "function", "缺少 " + k);
  assert.ok(w0.DS.FB && w0.DS.SEQ && Array.isArray(w0.DS.PRESETS), "缺少常量表");
  for (const k of ["hexToRgb", "rgbToHex", "rgbToHsl", "hslToRgb", "relLum",
    "contrast", "contrastText", "brandInk", "scale", "isValidHex"]) {
    assert.equal(typeof ck[k], "function", "colorKit 缺少 " + k);
  }
});
ok("8 套预设齐全且 hex 合法", () => {
  assert.equal(w0.DS.PRESETS.length, 8);
  for (const p of w0.DS.PRESETS) assert.ok(ck.isValidHex(p.hex), p.key + " 非法 hex " + p.hex);
});
ok("design-system.css / design-tokens.css 均定义 11 级品牌阶 + brand-2 + on-brand + brand-soft", () => {
  for (const css of [dsCss, dtCss]) {
    for (const lv of LEVELS) {
      assert.match(css, new RegExp("--ds-brand-" + lv + "\\s*:"), "缺少 brand-" + lv);
    }
    assert.match(css, /--ds-brand-2\s*:/);
    assert.match(css, /--ds-on-brand\s*:/);
    assert.match(css, /--ds-brand-soft\s*:\s*color-mix\(/);
    assert.match(css, /--ds-brand-fg\s*:\s*var\(--ds-on-brand\)/);
  }
});
ok("两份令牌文件 --ds-brand 默认值一致（Python 单测同源契约）", () => {
  const def = (css) => (css.match(/--ds-brand:\s*(#[0-9A-Fa-f]{6})/) || [])[1].toUpperCase();
  assert.equal(def(dsCss), def(dtCss));
});

/* ---------- 2. 8 预设 × 11 级派生 + WCAG 对比度 ---------- */
for (const p of w0.DS.PRESETS) {
  ok("预设 " + p.key + "（" + p.hex + "）派生 11 级色阶并注入", () => {
    w0.DS.setBrand(p.hex, { persist: false, dark: false });
    for (const lv of LEVELS) {
      const c = w0.DS.get("brand-" + lv);
      assert.ok(ck.isValidHex(c), "brand-" + lv + " 未派生/非法：" + c);
    }
    w0.DS.setBrand(p.hex, { persist: false, dark: true });
    for (const lv of LEVELS) {
      const c = w0.DS.get("brand-" + lv);
      assert.ok(ck.isValidHex(c), "暗色 brand-" + lv + " 未派生/非法：" + c);
    }
    assert.match(w0.DS.get("brand-soft"), /color-mix\(/);
  });
  ok("预设 " + p.key + "：brand-600 对白底 ≥4.5、on-brand 对 500/600 ≥4.5", () => {
    w0.DS.setBrand(p.hex, { persist: false, dark: false });
    const b500 = w0.DS.get("brand-500"), b600 = w0.DS.get("brand-600");
    const on = w0.DS.get("on-brand");
    assert.equal(on, w0.DS.get("brand-fg"), "on-brand 与 brand-fg 别名不一致");
    assert.ok(["#FFFFFF", "#000000"].includes(on), "on-brand 非黑白：" + on);
    assert.ok(ck.contrast(b600, WHITE) >= 4.5,
      "brand-600 " + b600 + " 对白底仅 " + ck.contrast(b600, WHITE).toFixed(2));
    assert.ok(ck.contrast(on, b500) >= 4.5,
      "on-brand 对 brand-500 仅 " + ck.contrast(on, b500).toFixed(2));
    assert.ok(ck.contrast(on, b600) >= 4.5,
      "on-brand 对 brand-600 仅 " + ck.contrast(on, b600).toFixed(2));
  });
  ok("预设 " + p.key + "：暗色 500 对深底 " + DEEP + " ≥4.5", () => {
    w0.DS.setBrand(p.hex, { persist: false, dark: true });
    const b500 = w0.DS.get("brand-500");
    assert.ok(ck.contrast(b500, DEEP) >= 4.5,
      "暗色品牌 " + b500 + " 对深底仅 " + ck.contrast(b500, DEEP).toFixed(2));
  });
}
ok("brand-600 对白底不足时自动加深（浅琥珀色验证）", () => {
  const sc = ck.scale("#FFD400");
  assert.ok(ck.relLum(ck.hexToRgb(sc[6])) < ck.relLum(ck.hexToRgb(sc[5])), "600 未比 500 深");
  assert.ok(ck.contrast(sc[6], WHITE) >= 4.5, "自动加深后仍不足 4.5");
});

/* ---------- 3. --ds-ok 与品牌解耦 ---------- */
ok("inject() 不写入 --ds-ok（切品牌不改语义成功色）", () => {
  const injectBody = (dsJs.match(/function inject\(hex, dark\) \{[\s\S]*?\n  \}/) || [""])[0];
  assert.ok(injectBody, "未找到 inject()");
  assert.ok(!/--ds-ok/.test(injectBody), "inject() 仍在改写 --ds-ok");
});
ok("JSDOM：setBrand 蓝/紫后 --ds-ok 保持外部语义值", () => {
  const dom = boot();
  const w = dom.window, doc = w.document.documentElement;
  doc.style.setProperty("--ds-ok", "#135724");
  doc.style.setProperty("--ds-warn", "#E9871A");
  w.DS.setBrand("#2563EB", { persist: false });
  assert.equal(w.DS.get("ok"), "#135724", "品牌切换污染了 --ds-ok");
  assert.equal(w.DS.get("warn"), "#E9871A", "品牌切换污染了 --ds-warn");
  w.DS.setBrand("#7C3AED", { persist: false });
  assert.equal(w.DS.get("ok"), "#135724", "第二次切换污染了 --ds-ok");
  dom.window.close();
});

/* ---------- 4. setBrand 注入 11 级 + 主题桥 ---------- */
ok("setBrand 注入 --ds-brand/-2/-50…-950/-on-brand/-soft", () => {
  const dom = boot();
  const w = dom.window, doc = w.document.documentElement;
  w.DS.setBrand("#2563EB", { persist: false });
  const sc = w.DS.colorKit.scale("#2563EB");
  assert.equal(w.DS.get("brand"), sc[5], "--ds-brand 未指向 500");
  for (let i = 0; i < LEVELS.length; i++) {
    assert.equal(w.DS.get("brand-" + LEVELS[i]), sc[i], "brand-" + LEVELS[i] + " 未注入");
  }
  assert.ok(w.DS.get("brand-2"), "--ds-brand-2 未注入");
  assert.ok(/color-mix\(/.test(w.DS.get("brand-soft")), "--ds-brand-soft 未用 color-mix");
  assert.equal(w.DS.get("on-brand"), w.DS.get("brand-fg"), "on-brand 与 brand-fg 别名不一致");
  assert.ok(["#FFFFFF", "#000000"].includes(w.DS.get("on-brand")), "on-brand 非黑白");
  dom.window.close();
});
ok("模拟 ops:theme 广播后根变量与 data-theme 更新", () => {
  const dom = boot();
  const w = dom.window;
  w.DS.bindThemeBridge();
  w.dispatchEvent(new w.MessageEvent("message", {
    data: { type: "ops:theme", theme: "dark", brand: "#0D9488" }
  }));
  assert.equal(w.document.documentElement.dataset.theme, "dark", "data-theme 未切换");
  const sc = w.DS.colorKit.scale("#0D9488", true);
  assert.equal(w.DS.get("brand"), sc[5], "暗色品牌变量未按暗色模式派生");
  assert.ok(w.DS.get("brand-950"), "暗色 11 级未注入");
  w.dispatchEvent(new w.MessageEvent("message", {
    data: { type: "ops:theme", theme: "light", brand: "#DC2626" }
  }));
  assert.equal(w.document.documentElement.dataset.theme, "light");
  assert.equal(w.DS.get("brand"), w.DS.colorKit.scale("#DC2626")[5], "浅色品牌未重算");
  dom.window.close();
});

/* ---------- 5. 主题面板：滑杆 / 11 级 swatch / 三组对比度 ---------- */
ok("theme-panel 提供 R/G/B 三滑杆并与 Hex/取色器联动", () => {
  assert.match(tpJs, /type="range"/);
  assert.match(tpJs, /rangeRow\("tpR", "R"\)/);
  assert.match(tpJs, /rangeRow\("tpG", "G"\)/);
  assert.match(tpJs, /rangeRow\("tpB", "B"\)/);
  assert.match(tpJs, /tpHex/);
  assert.match(tpJs, /tpColor/);
  assert.match(tpJs, /\[rI, gI, bI\]\.forEach/);
  assert.match(tpJs, /pushHex\(hex, "rgb"\)/);
});
ok("theme-panel 渲染 11 级 swatch 与三组对比度提示", () => {
  assert.match(tpJs, /SCALE_LEVELS = \[50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950\]/);
  assert.match(tpJs, /grid-template-columns:repeat\(11,1fr\)/);
  const cells = tpJs.match(/cell\("正文 \/ 白底"|cell\("按钮 \/ 前景"|cell\("暗色 \/ 深底"/g) || [];
  assert.equal(cells.length, 3, "对比度提示不足三组");
  assert.match(tpJs, /4\.5/);
});

/* ---------- 6. 静态扫描：旧品牌绿清零 ---------- */
const EXEMPT_FILE = /(^bizops-ops-bigscreen\.html$|^ops-console\.(html|js)$)/;
const LEGACY = /#009B4D|#2EB872|rgba\(\s*0\s*,\s*155\s*,\s*77|rgba\(\s*46\s*,\s*184\s*,\s*114/i;
const SEMANTIC = /(--ds-ok|"ok"\s*:|\bok\s*[:=])/i;
function codeLines(file) {
  const text = read(file);
  const out = [];
  let block = false;
  text.split(/\r?\n/).forEach((line, i) => {
    let s = line;
    if (block) { if (s.includes("*/")) { block = false; s = s.split("*/").slice(1).join("*/"); } else return; }
    while (s.includes("/*")) {
      const end = s.indexOf("*/", s.indexOf("/*"));
      if (end < 0) { s = s.slice(0, s.indexOf("/*")); block = true; break; }
      s = s.slice(0, s.indexOf("/*")) + s.slice(end + 2);
    }
    s = s.replace(/\/\/.*$/, "").replace(/<!--[\s\S]*?-->/g, "");
    if (/^\s*\*/.test(s) || /^\s*<!--/.test(s)) return;
    out.push([i + 1, s]);
  });
  return out;
}
const files = fs.readdirSync(web).filter((f) => /\.(css|js|html)$/.test(f));
const hits = [], exempt = [];
for (const f of files) {
  for (const [ln, line] of codeLines(f)) {
    if (!LEGACY.test(line)) continue;
    if (EXEMPT_FILE.test(f)) { exempt.push(f + ":" + ln); continue; }
    if (SEMANTIC.test(line)) { exempt.push(f + ":" + ln + "（语义色）"); continue; }
    hits.push(f + ":" + ln + "  " + line.trim());
  }
}
ok("code/web 旧品牌绿清零（豁免大屏 / ops-console 独占 / 语义色 / 注释）", () => {
  assert.equal(hits.length, 0, "仍有旧品牌绿残留：\n" + hits.join("\n"));
});
console.log("    · 豁免 " + exempt.length + " 处：" + exempt.join("，"));

/* ---------- 6. 主题一致性与顶栏布局（反馈修复：iframe 绿按钮/快捷入口 emoji/品牌居中） ---------- */
ok("bindThemeBridge 先 initBrand（iframe 首次打开继承已选品牌，不再默认绿）", () => {
  const src = fs.readFileSync(path.join(web, "ds-tokens.js"), "utf8");
  const body = src.split("function bindThemeBridge")[1] || "";
  const head = body.slice(0, body.indexOf("addEventListener"));
  assert.match(head, /initBrand\s*\(/);
});
ok("快捷入口图标走 menuIcon（emoji → SVG 品牌色）", () => {
  const src = fs.readFileSync(path.join(web, "app.js"), "utf8");
  const quick = src.split("function renderQuick")[1].split("function ")[0];
  assert.match(quick, /menuIcon\s*\(\s*q\.icon/);
});
ok("顶栏品牌区左对齐 + 右侧工具区自适应靠右", () => {
  const css = fs.readFileSync(path.join(web, "styles.css"), "utf8");
  const topbar = css.split(".topbar{")[1].split("}")[0];
  assert.match(topbar, /justify-content:flex-start/);
  const right = css.split(".topbar-right{")[1].split("}")[0];
  assert.match(right, /margin-left:auto/);
});

console.log("PASS: UI R4.1 全站主题色系统 " + pass + " 项断言全部通过");
dom0.window.close();
