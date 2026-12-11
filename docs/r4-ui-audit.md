# R4 UI 审计报告（页面留白 / 菜单品牌 / 主题切换覆盖率）

- 审计范围：`code/web/*.html` 全量 16 页及其引用的 CSS/JS；`code/ops_publish/` 未纳入。
- 审计方式：静态读取样式与脚本，按 1920 / 2560 宽屏推算内容区几何；未修改任何代码。
- 主题机制：`ds-tokens.js` 注入 `--ds-brand/-2/-600/-700/-50`；门户经 `postMessage` 广播 `ops:theme`，能力页需 `DS.bindThemeBridge()` 接收。
- 总判断：留白问题集中在 9 个独立页；菜单主体多数已令牌化，CMDB 与大屏壳是例外；主题切换的红点是“局部作用域变量 / 内联色 / 次级品牌色”覆盖根令牌。

## 一、逐页总览

| 页面 | A 留白 | B 菜单品牌 | C 主题覆盖 | 主要证据 |
|---|---|---|---|---|
| `portal.html` | 绿 | 黄 | 红 | `.content` 全宽 `styles.css:116`；暗色顶栏固定绿 `design-system.css:493`；工作台/健康/报表局部变量覆盖 |
| `ops-console.html` | 绿 | 黄 | 黄 | `main` 全宽 `:55`；导航跟品牌但阴影/悬浮边固定 `:39,45,47`；tag/toast/qm 固定绿 |
| `alert-console.html` | 红 | — | 绿 | `v2-wrap` 1560px `v2.css:16`；仅页脚 `#f6faf7` 轻微绿底 |
| `cmdb-console.html` | 绿 | 红 | 红 | 主区流式，右栏固定 300px `:88`；未加载 `ds-tokens.js`；画布/脚本固定 `GREEN` |
| `glossary.html` | 红 | — | 绿 | `v2-wrap` 1560px |
| `screen-builder.html` | 绿 | 黄 | 红 | 深色壳全宽；顶栏/tabs 固定绿且无主题桥 `:10-11,15,27` |
| `ingest-studio.html` | 红 | — | 绿 | `v2-wrap` 1560px |
| `log-ai.html` | 红 | — | 黄 | `v2-wrap` 1560px；`:14,48,284` 固定 `#00a05a` |
| `log-explorer.html` | 红 | — | 绿 | `v2-wrap` 1560px |
| `metric-explorer.html` | 红 | — | 黄 | `v2-wrap` 1560px；`:173` 环比正数固定绿 |
| `api-docs.html` | 红 | — | 绿 | `v2-wrap` 1560px |
| `dashboard.html` | 绿 | — | 红 | 全宽；CSS/JS 整体固定绿 `:11,13,23,31,53-54` |
| `dashboard-view.html` | 绿 | 黄 | 红 | 全宽；深色壳次级绿固定 `:10-11,43` |
| `share-view.html` | 红 | — | 红 | `max-width:1080px` `:11`；全页固定绿 `:8,13,59,91` |
| `sre-pilot.html` | 红 | 黄 | 红 | `max-width:920px` `sre-pilot.css:2`；链接/焦点固定深绿 `:5,20` |
| `bizops-ops-bigscreen.html` | 黄 | — | 红 | 固定 1920×1080 舞台等比缩放 `:29,264-271`，超宽屏必有黑边；配色固定（设计预期） |

评级口径：绿=该维度无阻断问题；黄=主路径可用但有明显例外；红=用户可稳定感知不一致或大面积留白；—=页面无菜单/不适用。
汇总：A 红 9、黄 1、绿 6；B 红 1、黄 5、—10；C 红 8、黄 3、绿 5。

## 二、维度 A：页面留白

| 优先级 | 文件:行号 | 现状（1920 / 2560 实测推算） | 建议值 |
|---|---|---|---|
| P0 | `v2.css:16` | `.v2-wrap{max-width:1560px;margin:0 auto;padding:16px 20px 46px}`。独立打开 1920 每侧空 180px，2560 每侧空 500px；门户 iframe 内 2560 每侧仍空约 334px。影响 alert-console / glossary / ingest-studio / log-ai / log-explorer / metric-explorer / api-docs。 | 改为 `max-width:none;padding:16px clamp(20px,2.5vw,44px) 46px`；若必须设上限，用 `max-width:min(1840px,100%)`。 |
| P0 | `sre-pilot.css:2` | `main{max-width:920px;margin:2rem auto;padding:0 1rem}`。1920 每侧空 484px，2560 每侧空 804px，为全站最窄内容列。 | `max-width:none`，外层 `padding:2rem clamp(16px,3vw,56px)`；长表单可再给 `section{max-width:1200px}` 内层约束。 |
| P0 | `share-view.html:11` | `.wrap{max-width:1080px;margin:0 auto}`。1920 每侧空 420px，2560 每侧空 740px，只读分享页大面积空白。 | `max-width:1440px`（或 `min(1440px,100%)`），`body` 的 `padding:28px` 可保留。 |
| P2 | `cmdb-console.html:88` | `.split{grid-template-columns:1fr 300px}`，宽屏下详情列固定 300px，主表/拓扑被挤在左侧。 | `grid-template-columns:minmax(0,1fr) minmax(300px,360px)`，并在 `@media(max-width:1280px)` 保持单列。 |
| P3 | `ops-console.html:120` | 弹窗 `.mbox{width:min(620px,100%)}`，双列字段在 620px 下偏窄，但属弹窗非页面留白。 | 可调至 `min(720px,100%)`；非必须。 |
| P3 | `bizops-ops-bigscreen.html:29,264-271` | 固定 1920×1080，`scale=Math.min(sx,sy)`；16:9 屏无黑边，21:9 超宽屏左右黑边。 | 设计预期，不建议改；若要适配 21:9，另做响应式舞台方案。 |

通过项：`portal.html` 的 `.content`（`styles.css:116`）、`ops-console.html` 的 `main`（`:55`）、`dashboard.html`、`screen-builder.html`、`dashboard-view.html` 均为全宽流式，无 max-width 留白。

## 三、维度 B：菜单与主题色一致性

| 优先级 | 文件:行号 | 现状 | 建议值 |
|---|---|---|---|
| P0 | `cmdb-console.html:122,298`；`cmdb-console.js:36` | 只加载 `design-tokens.css`，未加载 `ds-tokens.js`；`DS.bindThemeBridge` 判断不成立，fallback 只设 `data-theme`，品牌色广播收不到。导航 `--green` 永远停在默认绿。 | 在 `cmdb-console.js` 之前补 `<script src="/static/ds-tokens.js"></script>`；导航 `--green2:#2EB872` 改 `var(--ds-brand-2)`。 |
| P1 | `design-system.css:493` | 暗色门户顶栏 `linear-gradient(90deg,#14663B,#0E4E2D)` 硬编码绿色；切蓝/紫后顶栏仍绿。浅色顶栏 `:189` 已正确消费 `--ds-brand`。 | `linear-gradient(90deg,color-mix(in srgb,var(--ds-brand) 58%,#000),color-mix(in srgb,var(--ds-brand) 42%,#000))`。 |
| P1 | `styles.css:67,113` | 侧栏内阴影 `rgba(0,155,77,.04)`、选中圆点 `rgba(0,155,77,.14)` 固定绿；菜单主体已跟品牌。 | 阴影改 `color-mix(in srgb,var(--ds-brand) 14%,transparent)`；内阴影同理降到 4%。 |
| P1 | `ops-console.html:39,45,47` | 主导航 active 背景已跟 `--green`，但 active 阴影 `rgba(0,155,77,.22)`、子导航悬浮边 `#bfe3ce` 固定绿。 | 阴影改 `color-mix(in srgb,var(--ds-brand) 22%,transparent)`；边框改 `var(--green-l)`。 |
| P1 | `screen-builder.html:10-11,15,27`；`dashboard-view.html:10-11,15,20,24` | 深色大屏壳的 `--green/--green-2` 固定绿，且未加载 `ds-tokens.js`/未接主题桥；顶栏、tabs、分段控件不随品牌。 | 补 `ds-tokens.js` + `DS.bindThemeBridge()`；`--green:var(--ds-brand)`、`--green-2:var(--ds-brand-2)`；`#2ee08a` 等改为 `color-mix`。 |
| P2 | `platform-polish.css:79,89` | 右侧 FAB / 刷新按钮边框 `#bfe3ce` 固定浅绿。 | 改 `var(--ds-brand-50)` 或 `color-mix(in srgb,var(--pt-green) 32%,#fff)`。 |
| P2 | `sre-pilot.css:5,20` | 返回门户链接与 `:focus-visible` 固定 `#126047`；页面无菜单，但品牌切换后链接仍深绿。 | 改 `var(--ds-brand-600)` / `var(--ds-brand)`。 |

## 四、维度 C：主题色切换覆盖率

| 优先级 | 文件:行号 | 现状 | 建议值 |
|---|---|---|---|
| P0 | `design-system.css:85,99`；`design-tokens.css:27-31` | 主色已重绑 `--ds-brand`，但次级品牌色 `--g2/--green2/--cx-green2` 仍写死 `#2EB872`；`--ds-brand-2` 已注入却没有 CSS 消费者。所有次级进度条、渐变第二色切品牌后仍绿。 | 三处统一改 `var(--ds-brand-2)`；需要渐变的组件补 `--ds-brand-2` 消费。 |
| P0 | `workbench.css:2` | `.wb{--g:#009B4D;--gd:#007a3c;--gl:#e6f6ee;...}` 作用域覆盖根令牌。门户默认落地页的 KPI 左边条、按钮、进度条、圆点在浅色下永远绿（暗色已被 `design-system.css:584-586` 纠正）。 | 改 `--g:var(--ds-brand);--gd:var(--ds-brand-600);--gl:var(--ds-brand-50)`。 |
| P0 | `analytics.css:2` | `.an` 同样作用域写死主色，分析视图浅色不跟随品牌。 | 同上。 |
| P0 | `health.css:2,22`；`design-system.css:583-586` | `.hp-wrap{--hp-green:#009B4D;--hp-green2:#2EB872;--hp-l:#e8f6ee}`；暗色重绑注释写了 `.hp`，选择器却只有 `.wb/.an/.rc`，健康度视图明暗都保持绿。 | `--hp-green:var(--ds-brand);--hp-green2:var(--ds-brand-2);--hp-l:var(--ds-brand-50)`；暗色选择器补 `.hp,.hp-wrap`。 |
| P0 | `report-charts.css:2,68,74-81` | `.rc` 作用域写死主色；另有左侧边线、sec-chip、moved-tip、link-btn 直接写 `#009B4D/#007a3c/#e9f7ef`，报表视图不跟随。 | 变量改 `var(--ds-brand*)`；68/74-81 的字面量全部令牌化。 |
| P0 | `ui-kit.css:64-65,87-88,94,109-110,118-124` | UI dock、弹窗偏好、表格工具栏、排序箭头共 12 处硬编码 `#009B4D/#007a3c/#e8f6ee`，全站可见且完全不消费令牌。 | 分别改 `var(--ds-brand)`、`var(--ds-brand-600)`、`var(--ds-brand-50)`。 |
| P0 | `app.js:6,197,252,275-282,1215`；画布 `:1205,1547,1588,1593` | `const GREEN="#009B4D"` 固定；站内信“全部已读”、订阅保存、toast、动作标签内联绿；canvas 趋势也读 `GREEN`。 | 改惰性 `const green=()=>DS.get("brand")`；内联 toast/链接改 CSS 类或 `var(--ds-brand*)`；`DS.onChange` 已能重绘。 |
| P0 | `workbench.js:7,23` | `var G="#009B4D"`（未用 `DS.get`）；值班卡悬浮边/阴影内联固定绿。 | `G` 改 `DS.get("brand")`；注入样式改 `var(--ds-brand)`/`color-mix`。 |
| P0 | `cmdb-console.html:298`；`cmdb-console.js:9,148-187,310-320,468` | 未加载 `ds-tokens.js`；`const GREEN="#009B4D"` 驱动卡片、拓扑、徽标；成功文案 `#087a3d`。 | 补脚本与主题桥；`GREEN` 改 `DS.get("brand")`；标签/成功色改 `var(--green-d)`。 |
| P0 | `dashboard.html:11,13,23,31,53-54` | 标题底线、卡片标题、进度渐变、`GREEN` 与 12 色 `PALETTE` 全部固定绿；页面虽引 `design-tokens.css`，样式未消费。 | 改 `var(--ds-brand*)`；`PALETTE` 用 `DS.palette()`；或明确标注为固定品牌大屏。 |
| P0 | `screen-builder.html:10-11,44`；`dashboard-view.html:10-11,43` | `--green-2:#2EB872`、发布徽标 `#0c3b25/#5fe0a0`、表格 hover `rgba(46,184,114,.18)` 固定绿，且无品牌运行时。 | 补桥；`--green-2` 改 `var(--ds-brand-2)`；徽标/hover 改 `color-mix`。 |
| P0 | `ops-ui.css:13-18,167,183,187,193,216,231` | `.ou-dark` 作用域把 `--ou-green` 固定为 `#2EB872`，覆盖根级品牌映射；cp-gauge/cp-rank/cp-lights 与 combo 焦点/高亮直接写绿。 | `.ou-dark{--ou-green:var(--ds-brand-2);--ou-green-d:var(--ds-brand);--ou-green-l:var(--ds-brand-50)}`；cp-* 与 combo 改令牌/`color-mix`。 |
| P1 | `share-view.html:8,13,59,91,145,157` | 根变量、徽标、ECharts `gd`/`colors`、页脚链接均为固定绿；未加载 `ds-tokens.js`，无法应用已保存品牌。 | 补 `ds-tokens.js` + `DS.initBrand()`（若独立打开）；颜色改 `var(--ds-brand*)`，图表首色用 `DS.get("brand")`。 |
| P1 | `log-ai.html:14,48,284` | 标题圆点、结论框左边线、ECharts 系列固定 `#00a05a`。 | 改 `var(--ds-brand)`；图表色用 `DS.get("brand")`。 |
| P1 | `metric-explorer.html:173` | 环比正数固定 `#009B4D`。 | 改 `var(--ds-brand-600)` 或 `DS.get("brand")`。 |
| P1 | `ops-console.html:51,93,126`；`ops-console.js:1614,1668,1690` | 问号悬浮 `#008a44`、tag 文字 `#087a3d`、toast 深绿、黄金徽标边框与趋势/Sparkline 固定绿。 | 分别改 `var(--green-d)`、`var(--green-d)`、保留深色 toast（中性）、`var(--green)`/`DS.get("brand")`。 |
| P2 | `design-system.css:157,213,297,602`；`styles.css:23,79` | 登录渐变、侧栏选中阴影、弹窗 focus 环、主按钮阴影、登录页渐变、搜索 focus 环仍含 `rgba(0,155,77)` / `#009B4D`。 | 登录渐变改 `var(--ds-brand)/-600/-700`；阴影改 `color-mix(in srgb,var(--ds-brand) 12%,transparent)`。 |
| P2 | `v2.css:70`；`alert-console.html:78` | 能力页搜索框边框 `#bfe3ce`、告警台页脚 `#f6faf7` 为浅绿底。 | 改 `var(--ds-brand-50)` / `color-mix`；页脚若为中性可用 `var(--ds-surface-2)`。 |
| P2 | `screen-common.js:12,18,20,451-496,823-913`；`v2.js:9` | 大屏图表色板、渐变、阈值色固定绿；`v2.js` 仅回退色板固定（运行时优先 `DS.palette()`）。 | 首/次色改 `DS.get("brand")`/`DS.get("brand-2")`；阈值语义色可保留。 |
| P2 | `bizops-ops-bigscreen.html:15-32` | 整体青绿暗色配色固定，未纳入品牌令牌；属独立演示大屏。 | 若纳入平台品牌，先定义 `--bg-0/--cyan/--green` 的品牌映射；否则标注为设计预期。 |

### 逐页“会变 / 不会变”清单

| 页面 | 会随品牌变 | 不会随品牌变 |
|---|---|---|
| `portal.html` | 侧栏 active/图标/hover、浅色顶栏、快捷入口、`.b-*` 徽标、绝大多数按钮 | 工作台 `.wb`、分析 `.an`、健康 `.hp`、报表 `.rc` 的局部主色；暗色顶栏；铃铛/toast/登录渐变；UI dock |
| `ops-console.html` | 主导航/子导航 active、按钮、问号圆底、tag 背景、下拉 hover | 导航阴影与悬浮边；tag 文字；toast；黄金徽标边框；趋势/Sparkline |
| `alert-console.html` | v2 tabs/tag/按钮/focus 环 | 页脚 `#f6faf7`（轻微）；深色 tooltip（中性） |
| `glossary.html` | v2 tabs/按钮/focus 环 | 无 |
| `ingest-studio.html` | v2 tabs/按钮/focus 环 | 无 |
| `log-explorer.html` | v2 tabs/按钮/focus 环 | 无 |
| `log-ai.html` | v2 tabs/按钮/focus 环 | 标题圆点、结论框左边线、ECharts 日志总量系列 |
| `metric-explorer.html` | v2 tabs/按钮/focus 环 | 环比正数 `#009B4D` |
| `api-docs.html` | v2 tabs/按钮/focus 环 | 无 |
| `cmdb-console.html` | 仅 `data-theme` 明暗（经 fallback）；品牌色不变 | 导航 active、tag、toast、拓扑/卡片/徽标全部 `GREEN` |
| `screen-builder.html` | 当前无桥；补桥后仅明暗 | 顶栏/tabs/按钮/发布徽标/画布图表固定绿 |
| `dashboard-view.html` | 当前无桥；补桥后仅明暗 | 顶栏/KPI/面板/链接 hover/发布徽标固定绿 |
| `dashboard.html` | 无 | 标题、卡片、进度条、ECharts 色板全部固定绿 |
| `share-view.html` | 无（未加载品牌运行时） | 徽标、图表、链接全部固定绿 |
| `sre-pilot.html` | 无 | 返回链接、焦点环 `#126047` |
| `bizops-ops-bigscreen.html` | 无 | 整套青绿/青色大屏配色（设计预期） |

## 五、按文件聚合改造清单

| 文件 | 行级点位 | 主要内容 | 优先级 |
|---|---:|---|---|
| `v2.css` | 2 | 1560px 上限、搜索框浅绿边 | P0 |
| `sre-pilot.css` | 3 | 920px 上限、链接/焦点深绿 | P0 |
| `share-view.html` | 6 | 1080px 上限、全页固定绿、缺品牌初始化 | P0 |
| `workbench.css` | 1 | `.wb` 作用域主色 | P0 |
| `analytics.css` | 1 | `.an` 作用域主色 | P0 |
| `health.css` | 2 | `.hp-wrap` 作用域主色、按钮 hover 固定绿 | P0 |
| `report-charts.css` | 7 | `.rc` 作用域 + 6 处直接绿 | P0 |
| `design-system.css` | 8 | 次级色映射、暗色顶栏、登录渐变、3 处阴影 | P0 |
| `styles.css` | 5 | 登录渐变、搜索/侧栏/选中阴影、浅绿边框 | P1 |
| `ui-kit.css` | 12 | dock/弹窗/表格工具栏/排序箭头 | P0 |
| `ops-ui.css` | 7 | `.ou-dark` 变量组 + cp-* 4 处 + combo 2 处 | P0 |
| `app.js` | 7 | `GREEN` 常量、铃铛/订阅/toast/动作标签/canvas | P0 |
| `workbench.js` | 3 | `G` 常量、值班卡悬浮样式 | P0 |
| `ops-console.html` + `ops-console.js` | 9 | 导航阴影/悬浮边、tag、toast、黄金徽标、趋势/Sparkline | P1 |
| `cmdb-console.html` + `cmdb-console.js` | 8 | 缺 `ds-tokens.js`、根变量、tag/toast/`GREEN`/成功色 | P0 |
| `dashboard.html` | 6 | CSS 标题/渐变 + `GREEN`/`PALETTE` | P0 |
| `dashboard-view.html` + `screen-builder.html` | 8 | `--green-2`、发布徽标、hover、无主题桥 | P0 |
| `screen-common.js` + `v2.js` | 6 | 图表色板/渐变/阈值色、回退色板 | P1 |
| `log-ai.html` + `metric-explorer.html` + `alert-console.html` | 5 | 3 处 `#00a05a`、1 处环比绿、1 处页脚浅绿 | P1 |
| `design-tokens.css` | 4 | `--green2/--g2/--cx-green2` 次色映射、暗色 `--ds-brand-2` 缺失 | P0 |
| `platform-polish.css` / `console-ext.css` / `ai-assistant.css/js` / `confirm-modal.js` / `form-engine.js` / `wz-steps.js` | 13 | FAB 边框、hover、AI 提示、焦点环、步骤点 | P2 |

统计：约 120 个行级点位，32 个文件；按选择器/变量组合并后约 70 个改点。P0 核心为 12 组（主题作用域、CMDB 主题桥、UI dock、大屏壳、宽度上限），其余为 P1/P2 收尾。

## 六、Top 10 观感问题

| # | 问题 | 证据 | 最小修复 |
|---|---|---|---|
| 1 | 切蓝/紫后工作台仍全绿 | `workbench.css:2` | 作用域变量改 `var(--ds-brand*)` |
| 2 | 健康度视图浅色/暗色都保持绿 | `health.css:2`；`design-system.css:583-586` 漏 `.hp` | 变量映射 + 暗色选择器补 `.hp,.hp-wrap` |
| 3 | 切品牌对 CMDB 完全无效，拓扑仍绿 | `cmdb-console.html:298`；`cmdb-console.js:9` | 补 `ds-tokens.js`，`GREEN` 改 `DS.get` |
| 4 | 7 个能力页在大屏两侧大面积空白 | `v2.css:16` | 去掉 1560px 上限并放大水平 padding |
| 5 | 报表 chip/左边线仍是企业绿 | `report-charts.css:68,74-81` | 字面量全部换 `--ds-brand*` |
| 6 | 暗色门户顶栏始终绿 | `design-system.css:493` | 用 `color-mix` 从 `--ds-brand` 派生 |
| 7 | 所有次级进度条/渐变第二色不跟随 | `design-system.css:85,99`；`design-tokens.css:27-31` | `--g2/--green2/--cx-green2 → var(--ds-brand-2)` |
| 8 | 右下 UI dock 白底绿块与品牌色冲突 | `ui-kit.css:64-124` | 12 处换品牌令牌 |
| 9 | SRE 工作台在 2560 下每侧空约 804px | `sre-pilot.css:2` | 去掉 920px 上限 |
| 10 | 分享页 2560 下每侧空约 740px | `share-view.html:11` | 1080 → 1440 或流式 |

## 七、结论

- A 留白：门户与控制台主框架已正确全宽；问题集中在统一 `.v2-wrap` 上限（7 页）与 `share-view`、`sre-pilot` 两个独立窄容器，共 9 页红。优先改 3 条规则即可覆盖。
- B 菜单：门户浅色、运维控制台、能力页 tabs 基本跟随品牌；真正不一致的是 CMDB（缺运行时，红）、暗色门户顶栏、ops-console 悬浮/阴影、大屏壳与 SRE 固定深绿，共 1 红 5 黄。
- C 主题：8 页红、3 页黄、5 页绿。根因不是“没有令牌”，而是三层覆盖：局部作用域变量（`.wb/.an/.rc/.hp`）、内联/常量色（`app.js/workbench.js/cmdb/大屏`）、次级品牌色映射缺失（`--g2` 等）。先修令牌映射与作用域变量，再清内联色，可把红页从 8 降到 1（仅固定配色大屏）。
