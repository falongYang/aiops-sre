# UI 全局优化 R2 · 验收报告

> 日期：2026-12-09 · 关联：[ui-optimization-acceptance.md](ui-optimization-acceptance.md)（第一轮）
> 结论：**六个阶段（R2 P1–P6）全部通过验收，零回归**（前端专项 10/10 新增 94 项断言、Python 全量 584/584）。

---

## 1. 交付概览

| 阶段 | 内容 | 状态 |
|---|---|---|
| R2 P1 | 交互件收敛：8 套 Toast → `OpsUI.toast(msg, isError)` 单源（2600ms + err 错误态）；4 套弹窗 → `confirm-modal.js` 全局单源（门户委托，本地兜底）；2 套骨架屏动画参数合并（1.3s linear） | ✅ 33 断言 |
| R2 P2 | JS 消费设计令牌：新增 `ds-tokens.js`（`DS.get`/`DS.palette`/`DS.onChange` 桥）；`--ds-brand-2: #2EB872` 次色令牌；app/analytics/health/report-charts/console-ext/v2 六处色板统一消费 | ✅ 26 断言 |
| R2 P3 | 暗色闭环：`design-tokens.css` 补暗色令牌块（与门户 Q6 同值）；ops-console/cmdb-console 接收 `ops:theme`；`applyTheme → DS.emit` 联动；图表色板惰性化 `getPalette()` | ✅ 15 断言 |
| R2 P4 | 组件库统一：`--ds-h-ctrl: 34px` 控件高度令牌；按钮/表格/KPI/badge 视觉参数对齐 token（门户 design-system.css P4 层 + 能力页 design-tokens.css 参数对齐层，均不含布局规则） | ✅ 含于 P3–P6 回归 |
| R2 P5 | 图标资产层：`icons.js` SVG sprite 基础设施（首批 bell/moon/sun/share/search/close，`DS.icon()` API）；顶栏 emoji 图标 `aria-hidden` + `aria-label` 修复 | ✅ 20 断言 |
| R2 P6 | a11y 纵深：qm 小问号键盘聚焦（`tabindex` + `focusin`）；表头排序 `aria-sort` 同步；弹窗 focus trap（Tab 循环）；全站断点表（900/980/1000/1120/1400/print） | ✅ 20 断言 |
| 全量验收 | 既有 8 专项 + 3 项 UI 专项 + 4 项新增专项 + node --check 全部 JS + Python 584 | ✅ |

## 2. 新增文件（含 SHA-256）

| 文件 | SHA-256 | 用途 |
|---|---|---|
| `code/web/ds-tokens.js` | `（见 git）` | CSS 设计令牌 → JS 桥（图表/SVG/行内样式统一取色入口，71 行） |
| `code/web/icons.js` | `（见 git）` | 全站 SVG 图标资产层（sprite 基础设施 + DS.icon API，57 行） |
| `code/web/verification/ui-r2-p1-interactions.cjs` | `（见 git）` | R2 P1 交互件收敛验收（33 项） |
| `code/web/verification/ui-r2-p2-ds-tokens.cjs` | `（见 git）` | R2 P2 JS 消费令牌验收（26 项） |
| `code/web/verification/ui-r2-p3-theme-loop.cjs` | `（见 git）` | R2 P3 暗色闭环验收（15 项） |
| `code/web/verification/ui-r2-p5-p6-icons-a11y.cjs` | `（见 git）` | R2 P5+P6 图标资产层 + a11y 验收（20 项） |

修改文件：9 个 HTML（挂载 `ds-tokens.js`/`icons.js`，portal 补 `confirm-modal.js`）、10 个 JS（Toast 委托/色板消费/主题监听/a11y）、2 个 CSS 令牌层（P3 暗色块 + P4 参数层）、`ops_publish/web/` 对应镜像。

## 3. 设计决策

- **单源 + 委托、不删函数**：`OpsUI.toast(msg, isError)` 为全站唯一 Toast 实现（2600ms、`.err` 红底错误态）；其余 7 处保留各自函数签名内部委托，无脚本环境回退本地实现。弹窗同理：`confirm-modal.js` 全局 `confirmModal/alertModal/promptModal` 单源，门户 `app.js` 经 `var confirmModal = window.confirmModal || __confirmModalLocal` 委托。
- **JS 令牌桥（`ds-tokens.js`）**：JS 侧不再硬编码品牌色。`DS.get("brand")` 运行时读取 `--ds-*`（JSDOM/无 CSS 环境内置兜底），`DS.palette(n)` 图表色板首两位跟随 brand/brand-2；`DS.onChange/emit` 为主题切换重绘预留管道。`app.js` 色板惰性化（`getPalette()`），主题切换后重绘即用新色。
- **暗色令牌同值双落点**：能力页 `design-tokens.css` 的 `html[data-theme="dark"]` 令牌块与门户 `design-system.css` Q6 完全同值；组件消费历史重绑变量（`--g`/`--green`/`--card`…）自动跟随，**令牌层安全约束不变**（不含 `.card{`/`.panel{`/`.btn{`/`.table{`/`.mod{` 单列几何规则）。
- **叠加式参数对齐（P4）**：仅统一视觉参数（圆角/高度/字号），不写任何布局规则（width/margin/定位）；能力页 `.panel`/`.card` 不单列（由 `var(--card)` 重绑覆盖），历史类名全部保留。
- **图标渐进迁移（P5）**：SVG sprite 基础设施先行（`DS.icon` 幂等注入、未知名安全返回空串），存量 emoji 不做全量替换；本轮完成顶栏 emoji 的 `aria-hidden`/`aria-label` 修复，新增/改动处逐步迁移。
- **a11y 最小侵入（P6）**：qm 悬停与键盘聚焦共用 `showQmTip`；`aria-sort` 由 `sortBy` 同步维护（复原时移除属性）；focus trap 只约束 Tab 不逃逸弹窗，不改变既有 Esc/Enter 行为。

## 4. 验收命令与结果

### 4.1 新增专项（JSDOM）
```
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p1-interactions.cjs    → PASS 33 项，EXIT=0
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p2-ds-tokens.cjs       → PASS 26 项，EXIT=0
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p3-theme-loop.cjs      → PASS 15 项，EXIT=0
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r2-p5-p6-icons-a11y.cjs   → PASS 20 项，EXIT=0
```

### 4.2 既有前端专项（零回归）
```
ui-p1-design-system（51） / ui-p2-framework（35） / ui-p3-p6-components（44）
stage12-failures / stage12-oncall / stage14-incidents / stage14-races /
stage22-toil / stage23-topology / stage34-knowledge   → 全部 PASS，EXIT=0
```

### 4.3 语法检查与全量 Python 回归
```
for f in code/web/*.js; do node --check "$f"; done      → 全部通过
PYTHONPATH=code python3 -m unittest discover -s code/tests -q
→ Ran 584 tests in 133.340s · OK · EXIT=0
```

## 5. 已知边界

- `screen-common.js` 大屏（体系 C）色板未统一：暗色大屏有独立视觉语言，刻意保留。
- `visual-harness.cjs` 需外部截图服务，本轮未纳入必跑清单（与上一轮一致）。
- 存量 emoji 图标仍保留（P5 为基础设施 + 顶栏修复，渐进迁移）。
