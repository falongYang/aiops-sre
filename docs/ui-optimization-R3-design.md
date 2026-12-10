# UI 体验升级 R3：收尾与打磨 · 规划与设计

> 阶段：R3（T5 之后的收尾轮）
> 输入基线：`docs/ui-optimization-T5-acceptance.md`（三、已知边界与后续项）、`docs/前端体验升级设计与开发计划.md`（T5.1–T5.4 设计基线）、`code/web/` 现状走查（2026-12-10）
> 性质：本文档只做规划与设计，不含实现代码。执行代理按「工作包拆分」逐包实施。

---

## 一、R3 目标与范围

### 1.1 目标

以 T5 验收文档「已知边界与后续项」为清单，完成六个方向的收尾：

| # | 方向 | T5 遗留现状（走查证据） |
|---|---|---|
| 1 | 组件别名层映射表（T5.1） | 权威类名 `.ds-btn/.ds-badge/.ds-table` 在 `design-system.css` 中 **0 处定义**（R2 P4 只做了参数对齐层）；历史类名 6 套并存：按钮 8 类（`.vact/.v2-btn/.cx-btn/.ou-btn/.pt-btn/.act-btn/.btn/.mini`）、表格 5 套（`table/.v2-tb/.cx-table/.ptbl/.dt-tbl`）、徽章 4 套（`.badge/.v2-badge/.cx-tag/.tag`） |
| 2 | 存量 emoji → SVG 迁移（T5.3） | `icons.js` 26 图标就绪但 `DS.icon()` 全站仅 3 处消费（ops-console.js:887、alert-console.html:232/616）；存量点位：app.js `OV_ICONS` 18 组 emoji（app.js:25-35）、`overviewIcon` 兜底 12 emoji（app.js:36-41）、侧栏菜单 icon（app.js:692，emoji 由后端 `iam.py` MENU 下发）、顶栏 5 按钮 emoji（app.js:105-146）、导出/批量按钮（app.js:1051-1057）、命令面板（app.js:1706-1711）、theme-panel.js 5 处（147-162）、ui-enhance.js 空态图标（:32） |
| 3 | 暗色主题完整度（T5.2） | 门户 Q6/Q6b 较完整；**能力页 `design-tokens.css` 暗色块缺**：h1–h4 标题色（内嵌硬编码 `#111` 不翻转）、通用 `table th/td` 背景边框（dark 块只覆盖 `.v2-tb` 系，design-tokens.css:121-124）、`tr:hover td` 浅色 hover、两控制台内嵌浅底容器（`.tbox #fcfefd`、`.hist #fbfdfc`、`.fp-item #fbfdfc`、`.facet .f #f2f8f4`、`.mini-bar #fbfdfc`、`.chain #f7fbf8`、`.link-card #fff`）暗色下不翻转 |
| 4 | 响应式四档断点（T5.4） | 目标四档 900/1000/1120/1400+print；散点残留：**850**（ops-console.html:159）、**860**（console-ext.css）、**1080**（workbench.css:212/228）、**1240**（styles.css:57） |
| 5 | 空态/骨架/错误态统一（T5.3） | `.ds-state/.ds-skeleton-line` 样式已有（design-system.css:331-350）但**无 JS API**；app.js 错误态 `err-box` 无重试（app.js:928）；能力页 `v2-loading/v2-empty/.empty/.errbox` 各自为政 |
| 6 | 可访问性补齐（R2 P6 纵深） | 侧栏 `mod-head/sub-item` 是 `div onclick`，**无 role/tabindex/键盘事件**（app.js:692-711）；图表 `canvas` 无 `role="img"/aria-label`；无 skip-link；quick-item 无 `aria-current` |

### 1.2 不做的边界（明确排除）

- **不引入任何第三方运行时依赖 / 构建 / 框架**（保持原生 JS + Python 标准库）
- **不动权限模型、多租户、菜单下发契约**：`iam.py` MENU 的 `icon` 字段继续下发 emoji，前端做映射（避免后端改动级联影响 share-view/大屏等消费方）；本轮 `service/` 仅允许零改动
- **不换技术栈、不改后端业务逻辑**（批量转工单/批量恢复、向导 RCA 增强均登记 P2 不实施）
- **不做全页一次性 emoji 替换**：能力页内部散点 emoji（log-ai/log-explorer/metric-explorer/glossary/ingest-studio 等）按「改动处迁移」策略继续渐进，本轮只覆盖菜单/概览卡/顶栏/命令面板/高频操作按钮
- **不动大屏独立主题体系**（screen-common.js 色板保持独立视觉语言）
- **不删任何历史类名**（别名层为叠加式映射，向后兼容）
- **`ops_publish/` 不改**（由 `./deploy.sh build` 同步）

### 1.3 规模预算

全部工作包合计预估 **≤ 720 行**（产品代码约 400 行 + 验证脚本约 320 行），在 800 行上限内。

---

## 二、工作包拆分（R3.1–R3.7）

> 每个工作包：改动文件清单（路径已逐一确认存在）→ 具体改动内容 → 验收标准（可执行）→ 预估规模。
> 通用回归基线（每个包完成后必须跑）：
> ```bash
> cd code
> python3 -m compileall -q service                 # 零输出
> for f in web/*.js; do node --check "$f"; done    # 零输出
> python3 -m unittest discover tests               # Ran 610+ tests ... OK
> ```

---

### R3.1 组件别名层映射表落地【P0 · T5.1 收尾】

**目标**：定义权威组件类 `.ds-btn/.ds-badge/.ds-table`，历史类名经组合选择器映射到同一套参数规则；映射表登记成文（见本节表格，后续新代码必须使用权威类名）。

**改动文件**：
| 文件 | 改动 |
|---|---|
| `code/web/design-system.css` | 文件末尾新增「T5.1 组件别名层」区块（约 +90 行，叠加式、不删历史规则、不含布局几何） |
| `code/web/verification/ui-r3-alias.cjs` | 新增 JSDOM 验证脚本（约 60 行，参考既有 `ui-r2-p2-ds-tokens.cjs` 结构） |

**具体改动内容**（design-system.css 末尾追加三个子块）：

1. **按钮权威类 `.ds-btn`**（变体 `primary/ghost/danger/mini`）：
   - 共享参数：`min-height:30px`、`border-radius:var(--ds-r-ctrl)`、`padding`、`transition`、`:focus-visible` 焦点环、`:active` 微沉；
   - 组合选择器映射：`.ds-btn, .vact, .v2-btn, .cx-btn, .ou-btn, .pt-btn, .act-btn, .btn, .mini { …共享参数 }`（沿用 R2 P4「只统一参数、不写布局」模式，`.vact.primary/.ds-btn.primary` 等变体同组）。
2. **徽标权威类 `.ds-badge`**（tone `ok/warn/bad/info/muted`）：胶囊圆角 20px + tone 底/字色全部消费 `--ds-*`；组合选择器映射 `.badge, .v2-badge, .cx-tag, .tag`。
3. **表格权威类 `.ds-table`**：表头底色 `var(--ds-surface-2)`、行 hover、`th/td` 边框色；组合选择器映射 `.v2-tb, .cx-table, .ptbl, .dt-tbl`（基础 `table` 已由既有规则覆盖）。

**权威类名 ↔ 历史类名映射表**（登记在本节，作为后续走查依据）：

| 组件 | 权威类名 | 收编的历史类名 | 变体/语气 |
|---|---|---|---|
| 按钮 | `.ds-btn` | `.vact` `.v2-btn` `.cx-btn` `.ou-btn` `.pt-btn` `.act-btn` `.btn` `.mini` | `primary/ghost/danger/mini` |
| 表格 | `.ds-table` | `table` `.v2-tb` `.cx-table` `.ptbl` `.dt-tbl` | — |
| 徽标 | `.ds-badge` | `.badge` `.v2-badge` `.cx-tag` `.tag` | `ok/warn/bad/info/muted`（历史 `b-ok/b-warn/b-alarm/b-off` 保持原样） |

**验收标准**：
```bash
# 1) 权威类已定义（静态断言，可直接跑）
grep -c "\.ds-btn\s*{\|\.ds-btn,\|\.ds-badge\|\.ds-table" code/web/design-system.css   # 期望 ≥ 3

# 2) JSDOM 断言：插入 <button class="ds-btn primary"> 后 computed 圆角 === "8px"（--ds-r-ctrl）；
#    .vact 与 .ds-btn 参数一致；.ds-badge.ok 底色 === --ds-brand-50
NODE_PATH=... node code/web/verification/ui-r3-alias.cjs   # 期望 PASS，EXIT=0

# 3) 新增代码零旧类名走查（本轮新增代码中不出现 .vact 等旧类名的新用法）
```

**预估规模**：中（产品代码 ~90 行 + 脚本 ~60 行）

---

### R3.2 存量 emoji → SVG 迁移【P0 · T5.3 收尾】

**目标**：菜单 / 概览卡 / 顶栏 / 命令面板 / 高频操作按钮的 emoji 全部替换为 `DS.icon()` SVG，全部替换点保留 emoji 回退（`(window.DS && DS.icon) ? DS.icon(x) : "🔔"` 模式，无脚本环境不破）；`icons.js` 从 26 图标扩到 47。

**icons.js 新增图标清单（21 个，基于现有 26 个补缺）**：

| 分组 | 新增图标名 | 覆盖 emoji | 消费点 |
|---|---|---|---|
| 菜单域 | `home` `heart` `scroll` `trending-up` `archive` `shield` `monitor` `satellite` `wrench` `book` `help-circle` | 🏠 💚 📜 📈 🗂️ 🛡️ 📺 🛰️ 🔧 📖 ❓ | 侧栏菜单（15 模块，其中 clock/bell/chart/settings 已有） |
| 顶栏域 | `palette` `link` `menu` | 🎨 🔗 ☰ | 外观/分享/汉堡按钮（moon/sun/search/bell 已有） |
| 概览卡域 | `building` `key` `ticket` `mail` `rocket` `puzzle` `trending-down` | 🏢 🔐 🎫 ✉️ 🚀 🧩 📉 | OV_ICONS 正则组（server/user/users 等已有） |

**emoji → icon name 权威映射**（新增于 `app.js`，前端侧映射，后端 `iam.py` 不动）：

```
🏠 home   💚 heart   ⏱️ clock   🔔 bell    📜 scroll  📈 trending-up
🗂️ archive 🛡️ shield 📺 monitor 📊 chart   🛰️ satellite 🔧 wrench
⚙️ settings 📖 book  ❓ help-circle 🎨 palette 🔗 link  ☰ menu
🏢 building 🔐 key   🎫 ticket  ✉️ mail    🚀 rocket  🧩 puzzle  📉 trending-down
```

**改动文件**：
| 文件 | 改动 |
|---|---|
| `code/web/icons.js` | ICONS 对象新增 21 个 symbol path（+~26 行）；头部注释「图标全集 26 个」更新为 47 个 |
| `code/web/app.js` | ① `OV_ICONS`（:25-35）18 组 emoji 值改为 icon name（"alert"/"scroll"/…）；② `overviewIcon`（:36-41）module 兜底表同步改 icon name；③ 新增 `EMOJI2ICON` 映射表 + `menuIcon(emoji)` 辅助（+~40 行）；④ `renderSidebar` mod-head（:692）`${m.icon}` → `menuIcon(m.icon)`（SVG + emoji 回退）；⑤ `renderTopbar` 5 按钮（:105/:115/:124/:136/:146）emoji → `DS.icon`（cmdkBtn=search、shareBtn=link、themeBtn=moon/sun 按 :346 切换、settingsBtn=palette、bellBtn=bell）；⑥ sbToggle ☰（:614）→ menu；⑦ 导出按钮 ⬇（:1051/:1053）→ download；⑧ 批量按钮 ☑（:1057）→ list（与 alert-console 一致）；⑨ 错误态 ⚠（:928）→ warn；⑩ 命令面板 `g.icon/it.icon`（:1706/:1711）经 `menuIcon()` 渲染。合计净改动 ~75 行 |
| `code/web/theme-panel.js` | :147-162 五处 emoji（🎨/☀️/🌙/🖥/⚙）→ `DS.icon`（theme-panel.js 在 portal.html 中位于 icons.js 之后加载，DS 可用；保留 emoji 回退），~8 行 |
| `code/web/ui-enhance.js` | :32 空态图标 🗂️ → `(window.DS&&DS.icon)?DS.icon("archive",30):"🗂️"`，~2 行 |
| `code/web/alert-console.html` | :66 batchBtn 文案 `☑ 批量` 与 :616 `batchIcon` 回退串（✕/☑）→ close/check 图标回退；:64 exportBtn ⬇ → download，~4 行 |
| `code/web/ops-console.js` | :887 已迁移保持；扫剩余顶频按钮 emoji 按同模式补迁（预计 ≤2 处），~4 行 |
| `code/web/cmdb-console.html` | :293 前补 `<script src="/static/icons.js"></script>`（+1 行；该页后续若用 `DS.icon` 即生效） |
| `code/web/verification/ui-r3-icons.cjs` | 新增 JSDOM 验证脚本（~80 行） |

**验收标准**：
```bash
# 1) 图标数量与映射完整性（node 单行断言）
node -e "global.window={};require('./code/web/icons.js');console.log(window.DS.ICONS.length)"
# 期望输出 47

# 2) OV_ICONS 值全部为合法 icon name（正则 ^[a-z][a-z-]*$），且 EMOJI2ICON 覆盖
#    service/iam.py MENU 全部 15 个 icon emoji（脚本静态读取 iam.py 对比）
NODE_PATH=... node code/web/verification/ui-r3-icons.cjs   # 期望 PASS，EXIT=0

# 3) JSDOM 渲染 renderSidebar 后：mod-head 内含 <svg class="ds-icon"> 与 <use href="#ds-i-...">
```

**预估规模**：大（产品代码 ~120 行 + 脚本 ~80 行）

---

### R3.3 能力页暗色主题完整度补齐【P1 · T5.2 收尾】

**目标**：`design-tokens.css` 暗色块补齐能力页通用覆盖，消除暗色下「白底容器 / #111 标题 / 浅色 hover」残留；两控制台内嵌样式的暗色明显硬伤微调。

**改动文件**：
| 文件 | 改动 |
|---|---|
| `code/web/design-tokens.css` | 暗色区块（:92-130 之后）追加「能力页暗色兜底」子块（+~42 行）：① `html[data-theme="dark"] h1,h2,h3,h4,.panel h2,h1 b` → `color:var(--ds-ink)`；② 通用 `table th/td` 背景/边框（对齐门户 Q6b：th=surface-2、td=surface、border-color=line）；③ `tr:hover td` → `var(--ds-brand-50)`；④ 浅底容器 `.tbox,.hist,.fp-item,.mini-bar,.chain,.link-card,.facet .f` → `background:var(--ds-surface-2);border-color:var(--ds-line)`；⑤ `.chain .n,.fp-item` 白底 → surface。遵循既有边界：暗色兜底允许颜色覆盖（dark 块 :104-118 已有先例），不含任何几何规则 |
| `code/web/ops-console.html` | 内嵌样式两处暗色硬伤：`td{border-bottom:1px solid #f0f3f1}` → `var(--line-2)`；`th{background:#fafcfb}` → `var(--surface-2)`，~2 行 |
| `code/web/cmdb-console.html` | 同上两处（:62-63），~2 行 |
| `code/web/verification/ui-r3-dark.cjs` | 新增 JSDOM 验证脚本（~55 行） |

**验收标准**：
```bash
# JSDOM：加载 design-tokens.css + 两 console 内嵌样式，切 html[data-theme="dark"] 后断言：
#   h1 computed color === "rgb(230, 239, 233)"（#E6EFE9）
#   td computed border-bottom-color === #2C3A32 系（--ds-line 暗色值）
#   .tbox computed background-color === #1F2B24 系（--ds-surface-2 暗色值）
NODE_PATH=... node code/web/verification/ui-r3-dark.cjs   # 期望 PASS，EXIT=0

# 人工走查（登记到 R3 验收文档）：ops-console / cmdb-console 双主题截图对比，
# 暗色下无白底残留块、标题/正文可读
```

**预估规模**：中（产品代码 ~46 行 + 脚本 ~55 行）

---

### R3.4 响应式断点收敛四档【P1 · T5.4 收尾】

**目标**：全站断点收敛为 **900/1000/1120/1400 + print** 四档（设计基线 6.4），消灭 850/860/1080/1240 散点。

**改动文件与逐处明细**：
| 文件 | 行 | 现值 | 改为 |
|---|---|---|---|
| `code/web/ops-console.html` | :159 | `@media(max-width:850px){.mbox .body{grid-template-columns:1fr}}` | 900px |
| `code/web/console-ext.css` | （唯一 @media） | `@media(max-width:860px)` | 900px |
| `code/web/workbench.css` | :212 | `@media(max-width:1080px){.wb-fgrid{…}}` | 1120px |
| `code/web/workbench.css` | :228 | `@media(max-width:1080px){.wb-row…}` | 1120px |
| `code/web/styles.css` | :57 | `@media (max-width:1240px){.scope-chip 隐藏…}` | 1120px |

不动：`v2.css`（900/1000 ✓ 已合规）、`cmdb-console.html`（:87 1000px ✓）、`design-system.css`（900/1120/1400 ✓）、`platform-polish.css`（print ✓）。

**验收标准**：
```bash
# 断点清零断言：除四档与 print/reduced-motion 外无其它 max-width
grep -rn "max-width" code/web/*.css code/web/*.html \
  | grep -v "900px\|1000px\|1120px\|1400px\|width:150px\|width:130px\|min-width\|max-width:420px\|max-width:220px\|max-width:320px\|max-width:360px\|max-width:none\|width:120px\|width:110px\|width:170px\|width:210px\|width:132px"
# 期望：无 @media 断点类输出（逐条确认剩余均为组件宽度字面量而非 @media 条件）
# 更精确版本：
grep -rn "@media[^{]*max-width" code/web/*.css code/web/*.html \
  | grep -v "900px\|1000px\|1120px\|1400px\|print\|prefers-reduced-motion"
# 期望输出为空
```

**预估规模**：小（5 行改动）

---

### R3.5 空态 / 骨架 / 错误态三态统一【P1 · T5.3 收尾】

**目标**：提供全站统一的三态 JS API（`DS.empty/DS.error/DS.skeleton`，挂 `DS` 命名空间），门户主流程与告警台接入；错误态带重试。

**设计决策**：API 落点放 `code/web/ds-tokens.js`（`DS` 命名空间唯一权威、四控制台与门户均已引入，不改任何 HTML script 标签）；样式复用既有 `.ds-state/.ds-skeleton-line`（design-system.css:331-350），仅补 error 变体。

**改动文件**：
| 文件 | 改动 |
|---|---|
| `code/web/ds-tokens.js` | 末尾（DS namespace 内）新增三态工厂（+~52 行）：`DS.empty(el,{title,desc,icon,action:{label,drill|onclick}})`、`DS.error(el,{msg,retry})`（retry 回调渲染「重试」按钮）、`DS.skeleton(el,{lines})`；全部幂等（清空 el 后注入） |
| `code/web/design-system.css` | `.ds-state.error` 变体（图标 danger 色、desc 错误文案色）+ `.ds-state-act.ghost`（次级动作按钮），+~10 行 |
| `code/web/app.js` | :928 `renderView` 的 catch 分支：`err-box ⚠` → `DS.error`（重试 = 重新 `renderView(module,sub,params)`），~8 行 |
| `code/web/ui-enhance.js` | :22-36 空表空态改调 `DS.empty`（图标/文案/结构保持，复用 R3.2 的 archive 图标），~15 行 |
| `code/web/alert-console.html` | `loadDetail`（:200-206）的 `v2-loading/v2-empty` → `DS.skeleton/DS.empty`（该页已引入 ds-tokens.js:97 与 icons.js:102，直接可用），~6 行 |
| `code/web/verification/ui-r3-states.cjs` | 新增 JSDOM 验证脚本（~60 行） |

**验收标准**：
```bash
# JSDOM 断言：
#   DS.empty(box,{title:"暂无数据"}) 后 box 内存在 .ds-state.ds-empty 与 .ds-state-title
#   DS.error(box,{msg:"x",retry:fn}) 后点击重试按钮 fn 被调用（spy 计数 === 1）
#   DS.skeleton(box,{lines:3}) 后 box 内存在 3 条 .ds-skeleton-line
NODE_PATH=... node code/web/verification/ui-r3-states.cjs   # 期望 PASS，EXIT=0

# 门户手动走查：断网/后端停服时视图区出现统一错误态 + 重试按钮；重试恢复视图
```

**预估规模**：中（产品代码 ~91 行 + 脚本 ~60 行）

---

### R3.6 可访问性补齐【P1 · R2 P6 纵深】

**目标**：侧栏键盘可达、图表可感知（aria）、skip-link、当前位置标注。

**改动文件**：
| 文件 | 改动 |
|---|---|
| `code/web/app.js` | ① `renderSidebar`：mod-head（:692）补 `role="button" tabindex="0" aria-expanded`（随 open 状态同步）、sub-item（:707-710）补 `role="button" tabindex="0"` 与当前视图 `aria-current="page"`；quick-item（:755）补 `aria-current`；② 侧栏键盘委托：扩展现有 keydown（:876-883 模式）至 `.mod-head/.sub-item`（Enter/Space 触发 click，与概览卡同路径）；③ `drawChart` 挂点（:1134-1138）：canvas 补 `role="img"` + `aria-label=ch.title`。合计 ~32 行 |
| `code/web/portal.html` | body 首行（:21 `<div id="login">` 之前）加 `<a class="skip-link" href="#view">跳到主内容</a>`，+1 行 |
| `code/web/design-system.css` | `.skip-link` 样式（视觉隐藏、`:focus` 时左上角可见），+~9 行 |
| `code/web/verification/ui-r3-a11y.cjs` | 新增 JSDOM 验证脚本（~65 行） |

**验收标准**：
```bash
# JSDOM 断言：
#   renderSidebar 后 mod-head 有 tabindex="0" 且 keydown Enter 触发 open 切换
#   sub-item Enter 触发 openSub（断言 location.hash 变化）
#   概览渲染后 canvas 存在 role="img" 且 aria-label 非空
#   portal.html 文本含 skip-link
NODE_PATH=... node code/web/verification/ui-r3-a11y.cjs   # 期望 PASS，EXIT=0
```

**预估规模**：中（产品代码 ~42 行 + 脚本 ~65 行）

---

### R3.7 R3 回归收口与验收归档【P0】

**目标**：汇总回归 + 验收文档归档（`docs/ui-optimization-R3-acceptance.md`，验收时生成，沿用既有命名规范）。

**改动文件**：无产品代码；新增验收文档 1 份。

**验收标准**（全绿后 R3 关闭）：
```bash
cd code
python3 -m compileall -q service                    # 零输出
python3 -m unittest discover tests                  # Ran 610+ tests ... OK（约 150s）
for f in web/*.js; do node --check "$f"; done       # 零输出
NODE_PATH=... node code/web/verification/ui-r3-alias.cjs    # PASS
NODE_PATH=... node code/web/verification/ui-r3-icons.cjs    # PASS
NODE_PATH=... node code/web/verification/ui-r3-dark.cjs     # PASS
NODE_PATH=... node code/web/verification/ui-r3-states.cjs   # PASS
NODE_PATH=... node code/web/verification/ui-r3-a11y.cjs     # PASS
# 断点清零断言（见 R3.4）；./deploy.sh build 同步 ops_publish 后走查镜像
```

**预估规模**：小（仅文档与跑批）

---

## 三、优先级排序

| 级别 | 工作包 | 排序理由 |
|---|---|---|
| **P0（本轮必做）** | R3.2 emoji→SVG 迁移 | T5 验收「已知边界」点名的核心遗留；`icons.js` 扩充是 R3.5 空态图标的前置依赖，必须最先完成 |
| | R3.1 别名层映射表 | T5.1 明确「完整 alias 映射表留待后续全量落图」，是设计基线 6.2 的收口项；纯 CSS 叠加、风险最低 |
| | R3.7 回归收口 | 每包的验收断言最终汇总结论，R3 关闭条件 |
| **P1（应该做）** | R3.3 暗色完整度 | T5.2「能力页暗色对齐门户」的未竟部分，能力页暗色下白底/黑字残留是可感知缺陷 |
| | R3.4 断点收敛四档 | 设计基线 6.4 明确要求；改动仅 5 行，性价比最高 |
| | R3.5 三态统一 | 设计基线 5.2「空态/超时重试」规范的能力页落地；依赖 R3.2 |
| | R3.6 a11y 补齐 | R2 P6 纵深推进；侧栏键盘不可达是可访问性硬缺口 |
| **P2（可延后，登记不实施）** | ① 批量处置扩展：批量转工单/批量恢复（T5 遗留第 4 条；`batchRun` 已预留并发与失败收集，`alert-console.html` `batchGo` 扩 kind 即可）<br>② 向导「根因确认」增强：RCA_RULES 空时联动大模型分析页（T5 遗留第 3 条）<br>③ 能力页全量 emoji 清理（log-ai/log-explorer/metric-explorer/glossary/ingest-studio 内部散点）<br>④ aria-live 播报（toast/加载完成状态变更）<br>⑤ 收藏 ★/☆、frame-bar ↻⛶↗ 等字形符号 SVG 化<br>⑥ WCAG AA 对比度全站走查（b-warn 浅底色字等） | ①② 属业务功能扩展非 UI 收尾；③ 体量大（数百处）超出 800 行预算且无视觉一致性风险；④⑤⑥ 均为增强项，本轮聚焦 T5 遗留六方向 |

---

## 四、依赖关系

```
R3.2 icons.js 扩充（21 图标）
   │
   ├─→ R3.2b emoji 迁移（app.js / theme-panel / ui-enhance / alert-console / ops-console）
   │        │
   │        └─→ R3.5 三态统一（依赖 archive 图标 + ui-enhance 改造点）
   │
R3.1 别名层（无依赖，纯 CSS，可与 R3.2 并行）
R3.3 暗色补齐（无依赖，仅依赖 R3.4 无关；建议在 R3.1 后做，避免 CSS 末尾区块冲突）
R3.4 断点收敛（无依赖，任意时点插入）
R3.6 a11y 补齐（软依赖 R3.2：aria-label 文案沿用，无硬依赖）
R3.7 回归收口（依赖以上全部完成）
```

关键依赖只有一条硬链：**R3.2（icons.js 扩充）→ R3.5（三态 API 使用 archive 图标）**。其余包相互独立，可并行。

**代理 c 建议执行顺序**（兼顾依赖与风险递进）：

1. **R3.2a**：`icons.js` 扩 21 图标（先跑 `ui-r3-icons.cjs` 图标数量断言）
2. **R3.1**：`design-system.css` 别名层（纯叠加，最安全，先立权威类）
3. **R3.2b**：app.js / theme-panel.js / ui-enhance.js / alert-console.html / ops-console.js / cmdb-console.html 的 emoji 迁移（每文件改完即 `node --check`）
4. **R3.3**：design-tokens.css 暗色兜底 + 两 console 内嵌微调
5. **R3.4**：断点收敛 5 处（顺手完成）
6. **R3.5**：ds-tokens.js 三态 API + app.js/ui-enhance/alert-console 接入
7. **R3.6**：app.js 侧栏键盘 + portal.html skip-link + canvas aria
8. **R3.7**：五个验证脚本全跑 + 全量回归（compileall / 610+ unittest / node --check / deploy.sh build）+ 归档验收文档

每步完成后执行通用回归基线（见第二节开头命令块），全部绿后再进入下一步。

---

## 五、风险与回退

| 风险 | 缓解 |
|---|---|
| emoji→SVG 后侧栏图标视觉回归（对齐/大小） | `.mod-head .ico` 容器样式在 design-system.css 已有 `font-size:15px`，SVG 尺寸统一 16px；走查清单登记双主题截图；映射表保留 emoji 回退，`DS` 缺脚本时原样渲染 |
| 断点值变化影响临界区间布局（850→900、1080→1120、1240→1120） | 四档是设计基线 6.4 既定目标；改动仅影响 40px 临界带内的收窄时机；走查清单登记四档宽度截图 |
| 别名层组合选择器与既有样式优先级冲突 | 严格沿用 R2 P4「只统一参数、不写布局」模式，叠加在文件末尾（加载顺序权威），不写 `!important` 军备竞赛 |
| ds-tokens.js 职责扩展（令牌桥 → 三态工厂） | `DS` 是全站唯一命名空间权威，三态工厂复用 `.ds-state` 既有样式类；`ds-tokens.js` 头部注释同步说明职责边界 |
| `iam.py` emoji 契约未来变更 | 前端 `EMOJI2ICON` 为唯一映射点，查不到的 emoji 原样回退，后端可独立演进 |

---

## 六、完成标准

- T5 验收「已知边界与后续项」中：别名层映射表 ✅ 落地、存量 emoji 核心面 ✅ 迁移（菜单/概览/顶栏/命令面板/高频按钮）
- 六方向（别名层 / emoji / 暗色 / 断点 / 三态 / a11y）验收断言全绿
- 全量回归零异常（compileall / 610+ unittest / node --check 全 JS）
- `docs/ui-optimization-R3-acceptance.md` 归档验收证据；P2 登记项移交后续轮次

---

## 七、R3 × D01–D15 协同说明（执行代理 c · 2026-12-10 登记）

> 依据：`docs/optimization-design.html` D01–D15 优化项 × R3 收尾轮交叉核对。
> 原则：本轮 `service/` 允许零改动；凡涉及后端契约的 D 项只登记结论与防护，不重构。

| D 项 | 一句话内容 | R3 轮结论 | 证据 / 防护 |
|---|---|---|---|
| **D08** | 菜单数据模型重构（`service/iam.py` MENU_FULL/MENU 收敛为单一声明 + 数据驱动派生） | **判定未落地，本轮不实施**：MENU_FULL（:18）与 MENU（:157）双声明并存，重构涉及 `/api/view` 鉴权、别名重定向、面包屑三处派生链，超出 R3 预算与「service 仅允许零改动」边界 | CI 一致性断言 `tests/test_ui_upgrade.py::R3UIConsistencyTests::test_d08_menu_full_covers_menu`：侧栏 MENU 每个入口（含 merge 历史项）必须在 MENU_FULL 有鉴权点，新增菜单漏配即测试失败（对应 optimization-design.html「菜单一致性断言通过」验收口径） |
| **D15①** | v3_search 功能菜单检索别名（`s.key` 增加语义别名匹配） | **后端已落地，无需改动**：`service/ext_v3.py:764-835` `v3_search` 功能菜单组匹配 `m.title + s.title + s.key`（:781-782），系统/指标/模板/词条/接入配置五组同样 title+key 双匹配；MENU 数据模型无独立 alias 字段 | 源码核对（:764-835）逐组确认；R3.2 前端侧以 EMOJI2ICON 覆盖 MENU 全部 15 个 icon emoji（test_r32），与检索别名无耦合 |
| D01–D07 / D09–D14 | 告警流水线、值班、根因、SLI/版本、容量等后端治理项 | 不涉及 UI 层，R3 轮零改动 | — |

**R3 前端消费 D 项的两条落地**：

1. **R3.2 侧栏/命令面板图标 SVG 化**消费 `iam.py` MENU `icon` 字段（emoji 契约不变，前端 `EMOJI2ICON` 为唯一映射点，查不到的 emoji 转义回退原字符，后端可独立演进——对应本文档 1.2 节「不动菜单下发契约」边界）。
2. **R3.7 CI 断言**（D08 防护 + R3.2 映射完整性）已入 `test_ui_upgrade.py`，`python3 -m unittest discover tests` 全量 618 项内回归。
