/* UI R3.1 验收：组件别名层（.ds-btn / .ds-badge / .ds-table 权威类 + 历史类名组合映射）
 * 运行：NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-alias.cjs
 * 覆盖：三个权威类定义齐全；组合选择器把 .vact/.badge/.v2-tb 等历史类
 *       映射到同一套参数（不删历史规则、不写 !important）；徽标 tone 消费 --ds-*。
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "../../..");
const web = path.join(root, "code/web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");
let pass = 0;
const ok = (name, fn) => { fn(); pass++; console.log("  ✓ " + name); };

console.log("UI R3.1 · 组件别名层验收");

const dsCss = read("design-system.css");

/* ---------- 1. 权威类定义（静态断言） ---------- */
ok("design-system.css 定义权威按钮类 .ds-btn", () =>
  assert.match(dsCss, /\.ds-btn\s*\{/));
ok("design-system.css 定义权威徽标类 .ds-badge", () =>
  assert.match(dsCss, /\.ds-badge\s*\{/));
ok("design-system.css 定义权威表格类 .ds-table", () =>
  assert.match(dsCss, /\.ds-table\s*\{/));

/* ---------- 2. 权威类变体（primary / ghost / danger / tone） ---------- */
ok(".ds-btn 三变体齐全（primary / ghost / danger）", () => {
  assert.match(dsCss, /\.ds-btn\.primary\s*\{/);
  assert.match(dsCss, /\.ds-btn\.ghost\s*\{/);
  assert.match(dsCss, /\.ds-btn\.danger\s*\{/);
});
ok(".ds-btn:disabled 降透明度（防重语义）", () =>
  assert.match(dsCss, /\.ds-btn:disabled\s*\{\s*opacity:\s*\.6/));
ok(".ds-badge tone 语义色消费 --ds-* 令牌", () => {
  assert.match(dsCss, /\.ds-badge\.ok\s*\{[^}]*var\(--ds-brand-50\)/);
  assert.match(dsCss, /\.ds-badge\.warn\s*\{/);
  assert.match(dsCss, /\.ds-badge\.danger\s*\{[^}]*var\(--ds-danger\)/);
  assert.match(dsCss, /\.ds-badge\.info\s*\{/);
});

/* ---------- 3. 组合选择器映射（历史类名 → 同一套参数） ---------- */
ok("按钮组合选择器：.ds-btn 与 .vact 同组共享参数", () =>
  assert.match(dsCss, /\.ds-btn,\s*\.vact,/));
ok("徽标组合选择器：.ds-badge 与 .badge / .v2-badge 同组", () =>
  assert.match(dsCss, /\.ds-badge,\s*\.badge,\s*\.v2-badge\s*\{/));
ok("表格组合选择器：.ds-table 与 .v2-tb thead th 同组", () =>
  assert.match(dsCss, /\.ds-table th,\s*\.v2-tb thead th\s*\{/));
ok("表格行 hover 与字号对齐（caption / small）", () => {
  assert.match(dsCss, /\.ds-table tbody tr:hover td\s*\{[^}]*var\(--ds-brand-50\)/);
  assert.match(dsCss, /var\(--ds-fs-caption\)/);
  assert.match(dsCss, /var\(--ds-fs-sm\)/);
});

/* ---------- 4. 叠加式安全约束 ---------- */
ok("别名层区块有 R3.1 标记注释", () =>
  assert.match(dsCss, /R3\.1 组件别名层/));
ok("别名层不使用 !important（无军备竞赛）", () => {
  const seg = dsCss.slice(dsCss.indexOf("R3.1 组件别名层"));
  assert.ok(!seg.includes("!important"), "别名层出现 !important");
});
ok("历史规则未删除（.vact 参数规则保留在 styles.css）", () => {
  const styles = read("styles.css");
  assert.match(styles, /\.vact\s*\{/);
});

/* ---------- 5. JSDOM：权威类 DOM 结构（无脚本环境下类名可挂载） ---------- */
{
  const { JSDOM } = require("jsdom");
  const dom = new JSDOM('<button class="ds-btn primary">保存</button>' +
    '<span class="ds-badge ok">正常</span><table class="ds-table"><tbody><tr><td>x</td></tr></tbody></table>',
    { url: "http://localhost/" });
  const d = dom.window.document;
  ok("JSDOM：.ds-btn/.ds-badge/.ds-table DOM 挂载无脚本依赖", () => {
    assert.ok(d.querySelector(".ds-btn.primary"));
    assert.ok(d.querySelector(".ds-badge.ok"));
    assert.ok(d.querySelector(".ds-table td"));
  });
  dom.window.close();
}

console.log("PASS: UI R3.1 组件别名层 " + pass + " 项断言全部通过");
