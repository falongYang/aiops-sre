# UI 合理性审计报告（R3 轮 · 代理 b）

- 审计对象：`code/web/` 全部前端页面（ops_publish/ 未触碰）
- 审计日期：2026-12-10
- 审计方式：逐文件阅读 + grep 模式扫描，全部行号经 read/grep 核实（允许 ±5 误差）
- 优先级定义：P0=功能/可用性受损或明显不一致，本轮必须修；P1=体验缺陷，应该修；P2=锦上添花，可延后
- 涉及核心文件：portal.html、app.js、ops-console.html、ops-console.js、alert-console.html、cmdb-console.html、cmdb-console.js、console-ext.js、v2.css、v2.js、design-tokens.css、ds-tokens.js、form-engine.js、icons.js、wz-steps.js、workbench.js、confirm-modal.js、theme-panel.js、platform-polish.css

---

## 一、布局与版式一致性

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P1 | ops-console.html:8-160 + cmdb-console.html:7-117 | 两控制台各自内联约 110 行整套组件样式（badge/btn/card/panel/table/modal/toast），90% 重复且与 design-system.css / v2.css 完全平行，已产生双份漂移源 | 抽出 `ops-common.css`（badge/btn/card/panel/table 等共用类），两页 `<link>` 引入；或直接复用 v2.css 的 v2-panel/v2-btn/v2-tb 体系，删除内联重复段 |
| P1 | ops-console.html:67-76 vs v2.css:74-84 vs ops-ui.css:40-45 | 按钮 6 套类名并存：`.btn`、`.v2-btn`（80 处）、`.ou-btn`、`.wb-btn`、`.cx-mini`（console-ext.js:116）、`.mini`（ops-console.js:133-135），圆角 7px/8px/6px/5px 不一，高度 26/32px 不一 | 以 `.v2-btn`（32px / radius 8px）为唯一标准；ops-console.html 的 `button.btn` 圆角改 8px，`.mini` padding 对齐 `.v2-btn.sm`；console-ext 的 cx-mini 逐步替换 |
| P1 | ops-console.html:115-123 + alert-console.html:15-27 + cmdb-console.html:102-111 + app.js:1326-1337 | 弹窗外壳 4 套实现：`.modal/.mbox`、`.v2-modal-ov/.wz-box`、`.overlay/.modal`、`.modal-overlay/.modal-box`，遮罩色 rgba(12,26,19,.45)/.5/.36/.55 四种 | 统一收敛到 confirm-modal.js 的 `.cx-mask/.cx-box`（已有 focus trap + aria-modal），或在 design-system.css 定义唯一 `.ds-dialog` 外壳，四处替换类名 |
| P2 | ops-console.html:73、76、79、82、120、135 等 | 字号碎片化：内联样式出现 10/10.5/11/11.5/12/12.5/13/14/19px 共 9 档，design-tokens.css:16-17 已定义 `--ds-fs-caption/sm/body/h4/h2` 五档却未被消费 | 逐条替换为 `var(--ds-fs-caption)`（10.5→12 合并）、`var(--ds-fs-sm)` 等，消灭 10px/10.5px 两个过小档 |
| P2 | ops-console.js:142-147 vs alert-console.html:109-116 vs app.js:43-51 | 状态徽标三套实现：`badge()`（ops-console）、`statusPill()/levelPill()`（alert-console）、`statusClass()/levelClass()`（app.js），色彩语义映射各自维护，"严重"在三处分别映射 amber/b/warn | 在 ui-kit.js 增加 `UIKit.statusBadge(value)` 统一实现（含语义色映射表），三处调用替换 |
| P2 | ops-console.html:17-19 vs 120 | `.mbox header` 与全局 `header{padding:14px 22px 10px;display:flex;...}` 选择器冲突，弹窗头靠 120 行逐属性覆盖（padding:14px 18px），全局 header 的 `justify-content:space-between;flex-wrap:wrap` 仍泄漏进弹窗头 | `.mbox header` 改名为 `.mbox .mh`（cmdb-console.html:106 已用 .mh），HTML 同步改类名，规避元素选择器污染 |
| P2 | ops-console.html:108 | `.hist .b span` 时间标签 font-size:9px，与全站最小可读字号（10.5px）不一致，投屏不可读 | 改 10px 并旋转 -45deg 或隔行显示，对齐 v2-tb 时间列 10.5px 惯例 |

## 二、交互合理性

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P0 | ops-console.js:222-240 + ops-console.html:181 | `submitModal()` 无防重：弹窗「保存」按钮 `onclick="OC.submitModal()"` 连点会重复提交表单（对比 app.js:1405 openForm 有 `okBtn.disabled=true` 防重）；且提交失败时按钮无「提交中…」状态 | submitModal 入口加 `var okBtn=document.querySelector('.mbox footer .btn:not(.gray)'); okBtn.disabled=true; okBtn.textContent="保存中…";`，finally 恢复；或给 footer 按钮加 id 便于定位 |
| P0 | alert-console.html:226-241、340-366 | `doAction()` 九个处置动作（认领/指派/标记恢复/关闭/重新打开/静默/转工单）全部无二次确认直接 POST，误触「关闭」「重新打开」立即改变告警终态；对比 ops-console.js:304 删除均有 confirmModal | 在 doAction 内对 `close/reopen/silence/resolve` 四个高影响动作前置确认：alert-console.html 补引 confirm-modal.js，`if(["close","reopen"].includes(act) && !(await confirmModal("确认", "确认对告警执行「标记恢复」？该操作写入时间线。", act==="close"))) return;` |
| P1 | alert-console.html:604-610 | 「查询」/翻页/Enter 三入口均直接 `loadList()`，无并发守卫与请求序号：快速连点时旧响应可能覆盖新结果（对比 app.js:904 RENDER_SEQ 序号守卫） | loadList 加 `var seq=++S.seq`，`await` 后 `if(seq!==S.seq) return;`；或 searchBtn 请求期间 disabled |
| P1 | alert-console.html:385-387 | wzModal 的 Esc 监听只在按 Esc 时移除；用户点 × / 取消 / 完成关闭时监听器泄漏，多次开关向导后按一次 Esc 触发多个残留回调 | 把 keydown 监听提为命名函数，wzClose(ov) 内统一 `document.removeEventListener("keydown", escHandler)` |
| P1 | alert-console.html:378-389 | 处置向导弹窗无焦点管理：`role="dialog" aria-modal="true"` 已声明但打开后焦点仍停留底层表格，键盘用户 Tab 会逃逸到底层（对比 confirm-modal.js:59-70 有 focus trap + :95 box.focus()） | wzModal 挂载后 `ov.querySelector(".wz-box").tabIndex=-1; ov.querySelector(".wz-box").focus();` 并补 Tab 循环 |
| P1 | cmdb-console.js:49-90 | `modal()` 通用弹窗无 Esc 关闭、无初始聚焦（对比 confirm-modal.js 支持 Esc/Enter）；用户只能鼠标点取消 | mClose/mCancel 之外补 `root.querySelector(".overlay").addEventListener("keydown", e=>{ if(e.key==="Escape") close(); })` 并对 .modal 做 tabIndex=-1+focus() |
| P1 | ops-console.js:169-206 | openForm 弹窗（ops-console.html:176-183）无 Esc 关闭、无打开聚焦；与 confirmModal（277 行有 focus）行为不一致 | $("modal") 上补 keydown Esc→closeModal；`$("mTitle").tabIndex=-1; $("mTitle").focus()` 或聚焦第一个输入框 |
| P1 | ops-console.js:253 | 本地 confirmModal 的 `message` 直接 innerHTML 未转义：304 行 `"确认删除「" + (r.name || r.id) + "」？"` 把 CI/用户名原样注入 DOM，名称含 `<img onerror>` 即 XSS（对比 app.js:1426 本地兜底版有 __escModal） | 253 行改 `esc(message || "")`；更优方案：ops-console.html 补引 confirm-modal.js 后整体删除 244-279 本地实现 |
| P2 | alert-console.html:596-597 | 批量执行失败项仅 `V2.toast` 汇总数 + `console.warn` 打印清单，用户看不到哪几条失败 | batchBar 内渲染失败明细列表：`$('batchBar').insertAdjacentHTML('beforeend', '<div class="v2-muted">失败：'+r.failed.map(f=>f.item.id+' '+f.error).join('；')+'</div>')` |
| P2 | alert-console.html:615-617 + app.js:519 | 批量按钮切换文案混用 emoji：「☑ 批量」「✕ 退出批量」（alert-console）「☑ 退出批量」（app.js:519），且切换后按钮宽度跳变 | 统一为 DS.icon("list")+" 批量" / DS.icon("close")+" 退出"，按钮加 min-width 防跳变 |

## 三、空态 / 加载态 / 错误态

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P1 | cmdb-console.html:143-158、161-174 | tab-models / tab-relations 初始渲染无加载占位：`<div class="cards" id="modelCards">`、`<div class="grid" id="modelGrid">` 在 loadCore() 返回前整块空白（对比 alert-console.html:76 有 `<div class="v2-loading">加载中…</div>`） | 静态 HTML 内预置 `<div class="cards" id="modelCards"><div class="empty">加载中…</div></div>`，其余 tab 同理；或 boot 前 main 加 loading 类 |
| P1 | ops-console.js:162 | `fail()` 错误态用 `⚠` 裸字符 + errbox，无「重试」入口；用户遇到接口失败只能刷新整页（console-ext.js 已有 `.pt-retry` 重试按钮可复用） | fail(el, ex) 改为 errbox + `<button class="mini pt-retry">重试</button>`，绑定后重新调用当前 render；⚠ 字符同步换 DS.icon("warn",13)（icons.js:189 行已加载） |
| P1 | cmdb-console.js:94-121 | loadCore() 六个 Promise.all 请求无逐项失败反馈：任一接口 5xx 时整个控制台 main 被替换成 notice（601-606 行），其余五个成功的数据也全部丢失 | 拆分容错：`const safe=p=>p.catch(e=>({__err:e.message}))`，单接口失败只在对应区块渲染错误态，不阻断其他 tab |
| P2 | alert-console.html:155 | 空态文案「当前筛选条件下没有告警」无下一步动作引导（对比 log-explorer.html:404「暂无保存的查询，可在检索页点击★保存当前查询」有引导） | 改为「当前筛选条件下没有告警，可扩大时间范围或清空关键词后重试」 |
| P2 | v2.js:126-128、144 | 折线图空态/坐标轴文字 `fill="#8a9a91"` 硬编码浅灰，暗色主题下（画布仍白）对比度尚可，但坐标网格 `stroke="#eef2ef"` 在暗色面板边框上几乎不可见 | 空态与轴色改经 DS.get("muted")/DS.get("line") 动态取值，DS.onChange 时重绘 |
| P2 | alert-console.html:597 | `console.warn("批量失败项：", r.failed)` 将用户不可见信息写入控制台而非界面（维度二已列失败明细方案，此条标记 console 输出收敛） | 与上条合并处理：界面渲染后删除 console.warn |

## 四、暗色主题完整度

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P0 | v2.css:15、21、76、109、113、248-252 + design-tokens.css:92-129 | v2 系页面（告警处置台/日志检索/指标趋势/接入工作台/平台字典/API 文档）在 `html[data-theme="dark"]` 下大面积白底黑字：`.v2-btn{background:#fff}`(76)、`.v2-tb th{background:#f7faf8;color:#000}`(109)、`.v2-pill{background:#fff}`(249)、`h1{color:#000}`(15,21)；design-tokens.css 暗色段只兜底了 table/input 边框（121-129 行），未覆盖上述组件，暗色面板上白色按钮/表头刺眼 | design-tokens.css 暗色段补齐：`html[data-theme="dark"] .v2-btn,html[data-theme="dark"] .v2-pill{background:var(--ds-surface-2);color:var(--ds-ink);border-color:var(--ds-line)} html[data-theme="dark"] .v2-tb th{background:var(--ds-surface-2);color:var(--ds-ink)} html[data-theme="dark"] .v2-head h1,html[data-theme="dark"] h1{color:var(--ds-ink)}` |
| P0 | ops-console.html:8-160 + cmdb-console.html:7-117 | 两控制台内联样式全量硬编码浅色：body #f4f7f5、header/nav background:#fff、th background:#fafcfb、.chain #f7fbf8、.badge.amber #fff4e6 等，且未加载 v2.css；design-tokens.css:112-118 仅兜底 .panel/.mbox，header/nav/button.btn/th/td/badge 暗色下全部保持白底 | 内联样式逐条替换 token：`header/nav/th→var(--ds-surface)`、边框→`var(--ds-line)`、文字→`var(--ds-ink)/var(--ds-muted)`、badge 语义色→`var(--ds-ok/warn/danger/info)`；或整体迁移到共享 CSS 后由暗色段统一覆盖 |
| P1 | app.js:172-174 | 站内信面板 bellPanel `style.cssText="...background:#fff;border:1px solid #d8e4dc..."` 内联硬编码，暗色下纯白弹层浮在暗色门户上 | 改 `background:var(--ds-surface);border:1px solid var(--ds-line);color:var(--ds-ink)`，条目分隔线用 var(--ds-line-2) |
| P1 | workbench.js:7、11-29 | 值班工作台色彩常量 `G/AMBER/RED/BLUE = #009B4D/#FF9F40/#E84C3D/#4A90D9` 模块级硬编码，不随品牌色/主题变化（对比 app.js:4 getPalette() 已走 DS）；wb-duty 注入样式 `background:linear-gradient(90deg,#f2faf5,#fbfdfc)`、`.wb-duty-cell{background:#fff}` 暗色下白卡 | 色彩改惰性函数 `var G=()=>DS.get("brand")`；注入样式消费 `var(--ds-surface-2)/var(--ds-line)` |
| P1 | app.js:1163-1169 | ACT_STYLES 六档操作按钮内联色全硬编码浅色（#fdecec/#fff3e6/#eaf2fd/#e6f6ee/#f2f5f3），暗色下红/橙按钮仍是浅底浅字浮在暗表格上 | 六档样式迁入 CSS 类（.act-btn.red 等）并在 design-tokens.css 暗色段给对应暗色值（如 red→rgba(240,115,106,.14)+#F0736A） |
| P1 | platform-polish.css:48-49、64、79 等 | `.pt-max` 单表放大层 `background:#fff!important`、pt-pop/pt-fab 共 12 处 #fff 硬编码，暗色下放大表格变全屏白底 | pt-max 改 `background:var(--ds-surface,#fff)!important`，pt-pop/pt-fab 同理替换 token |
| P2 | v2.css:253 | `html[data-theme="dark"] body{filter:none}` 是无效死代码（无任何 filter 实现配合），误导维护者以为已做暗色适配 | 删除该行，避免暗色完成度误判 |

## 五、响应式断点

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P0 | ops-console.html:4-5、cmdb-console.html:4-5 | 两控制台缺 `<meta name="viewport">`（portal.html:5、alert-console.html:5 均有）：窄窗口/移动端按 980px 布局视口整体缩放，表格文字不可读，媒体查询 (max-width:850px/1000px) 永不生效 | head 补 `<meta name="viewport" content="width=device-width,initial-scale=1">` |
| P1 | 全站 CSS 汇总：styles.css:57(1240)、form-engine.js:47(720)、ops-console.html:159(850)、console-ext.css:133(860)、health.css:117(860)、v2.css:128(900)/217(1000)、report-charts.css:43(900)、workbench.css:212/228(1080)、analytics.css:111(1180)/113(680)、dashboard.html:39(1100)、screen-builder.html:144(1100)、design-system.css:368(900)/413(1120)/423(1400)、sre-pilot.css:22(600)、ai-assistant.css:223(520) | 断点值 16 种碎片化：同为「双栏转单栏」的规则分别在 850/860/900/1000/1080/1100 六个不同宽度触发，同屏宽度下各页布局切换不同步 | 定三档标准断点 720/1024/1280（写入 design-tokens.css 注释作为规范），逐文件归一：850/860→900 组统一 900；1080/1100/1120→1024；1180/1240→1280；600/680/520→720 |
| P1 | alert-console.html:76 | `max-height:calc(100vh - 300px)` 魔法数：笔记本小屏（视口高 <760px）时列表高度被压到 300px 以下，叠加批量条+分页条后可滚动区域不足 3 行 | 加下限：`max-height:max(240px,calc(100vh - 300px))`，或列表容器改 flex 自适应 |
| P2 | dashboard.html:39 | kpis 网格仅 1100px 断点收 3 列，720px 以下仍 3 列挤压，数字/单位换行 | 补 `@media(max-width:720px){.kpis{grid-template-columns:1fr}.grid{grid-template-columns:1fr}}` |
| P2 | ops-console.html:97 | `.scroll{max-height:430px}`：小屏（高度 <900px）下单个表格占半屏以上，同页多表需反复滚动 | 改 `max-height:min(430px,60vh)` |
| P2 | alert-console.html:46-58 | 过滤器 select 固定内联宽（width:120/110/170/130px），小屏 5 个字段横排溢出（v2-bar 有 wrap 可换行但每行仍可能超宽） | 内联宽度改 CSS 类 `.v2-field .v2-sel{min-width:110px;max-width:170px;width:100%}`，窄屏自动收缩 |

## 六、图标一致性

emoji 热点扫描（icons.js 已提供 26 个 SVG 图标，DS.icon 可用页面应优先替换）：

| 热点文件 | emoji 数量 | 说明 |
|---|---|---|
| app.js | 63 | 顶栏按钮/概览卡/命令面板全 emoji |
| ai-assistant.js | 24 | 助手面板 |
| ops-console.js | 23 | 卡片图标映射表 + ▶ 按钮 |
| screen-builder.html | 13 | 设计器工具栏 |
| ingest-studio.html | 10 | 接入方式卡 |
| platform-polish.js / health.js / theme-panel.js | 7/6/5 | 弹层与提示 |
| 其余（log-explorer.html、alert-console.html、workbench.js 等 14 文件） | 1-5 | 零散 |

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P1 | app.js:105(🔎)、115(🔗)、124(🌙)、136(🎨)、146(🔔) | 门户顶栏五个主按钮全 emoji，而 icons.js:23-49 已有同名图标（search/share/moon/settings/bell）且 portal.html:81 已加载 icons.js；emoji 在不同 OS 上字形不一致且不可继承品牌色 | 逐个替换：`b.innerHTML=DS.icon("search",14)+" 检索"`、`DS.icon("share",14)+" 分享"`、`DS.icon("moon"/"sun",14)+" 主题"`（345-346 行已有明暗分支）、`DS.icon("settings",14)+" 外观"`、`DS.icon("bell",14)+" 站内信"` |
| P1 | alert-console.html:64(⬇)、66(☑)、400(🧭)、616(✕/☑) | 处置台按钮 emoji：导出应用 DS.icon("download")、批量用 DS.icon("list")、向导标题 🧭 换 DS.icon("alert",14) 或在 icons.js 补 compass 图标 | 见左；icons.js ICONS 增加 `compass:'<path d="M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z"/><path d="m14.5 9.5-1.5 4-4 1.5 1.5-4z"/>'` 后统一替换 |
| P1 | theme-panel.js:153-155 | 外观面板 ☀️ 浅色/🌙 暗色/🖥 跟随系统 三按钮 emoji（跨平台字形差异大，Win 上 🖥 常缺字形） | icons.js 已有 sun/moon：`data-v="light">`+DS.icon("sun",13)+" 浅色"，跟随系统用 DS.icon("settings",13)；注意 theme-panel.js 在 portal.html:84 于 icons.js(81 行) 之后加载，可直接调用 |
| P2 | ops-console.js:442、529、643、1361、1760 | 「▶」播放型按钮五处（用默认策略执行压缩/立即执行全部规则/运行根因分析/立即评估/分析影响面），与告警台同类动作按钮（纯文字 v2-btn）不一致 | 统一去掉 ▶ 改纯文字，或统一加 DS.icon("chevron-right",12) 前缀 |
| P2 | app.js:25-35 vs ops-console.js:93-101 | OV_ICONS 与 CARD_ICONS 两份「语义→emoji」映射表重复维护（正则与 emoji 高度重叠） | 合并为 icons.js 内单一 `DS.semanticIcon(label)`，两文件调用替换 |
| P2 | workbench.js:53 | 「🧑‍🔧 我的值班」emoji 属 ZWJ 序列，Win10 Chrome 回退为两个独立字形（扳手+人），显示破碎 | 改 `DS.icon("user",14)+" 我的值班"`（portal.html 已加载 icons.js） |

## 七、可访问性

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P1 | 全站表格：ops-console.js:124-126（table()）、app.js:1098-1099（renderTable）、alert-console.html:174-175、cmdb-console.js 各 render*、console-ext.js:107-109 | 所有表格 `th` 均无 `scope="col"`、无 caption，屏幕阅读器无法把表头关联到数据单元格 | 生成 thead 处统一改 `"<th scope=\"col\">" + ...`；panel 标题（如 alert-console.html:73「告警列表」h2）与表格补 `aria-describedby` 关联或加 `<caption class="sr-only">` |
| P1 | alert-console.html:179 + app.js:507/511 | 批量勾选 checkbox 无 aria-label：读屏用户只听到「复选框 未选中」，不知道勾的是哪条告警 | `'<input type="checkbox" class="wb-ck" aria-label="选中告警 '+E(r.title)+'" ...>'`；app.js 的 batch-all 补 `aria-label="全选本表"`（现有 title 不足以被读屏播报） |
| P1 | form-engine.js:204-206 | `.fe-lab` label 未用 for 关联输入（input 有 id="fe_"+key 却未利用），点击 label 不聚焦，读屏无法朗读字段名 | fieldHtml 里 label 加 `for="fe_' + esc(f.key) + '"`；radio 组（164-168 行）外补 `role="radiogroup" aria-label="字段名"` |
| P1 | alert-console.html:61、63、65 | 三个 `<label>&nbsp;</label>` 空占位（按钮对齐 hack），读屏逐个播报空标签产生噪音 | 占位行改 `<div class="v2-field btns" aria-hidden="true"><label>&nbsp;</label></div>` 或去掉 label，按钮容器用 margin-top 对齐 |
| P1 | workbench.js:132-138（wb-kpi）、237（wb-mod）、250（wb-ins） | 三类可点击卡片 div 无 tabindex/role/keydown，键盘用户完全无法进入模块下钻（对比 app.js:1070 卡片下钻已有 `tabindex="0" role="button"` 与 Enter 支持） | 三个模板加 `tabindex="0" role="button"`，host.onclick（367 行）里补 `if(e.key==="Enter")` 分支或统一在 keydown 监听中模拟 click |
| P1 | ops-console.html:186-193、alert-console.html:97-102 | 两页均未加载 confirm-modal.js，20 处删除确认走 ops-console.js:244 本地阉割版：无 aria-modal、无 focus trap（对比 confirm-modal.js:55-70 齐全）；告警台则完全没有确认弹窗能力 | 两页 head 补 `<script src="/static/confirm-modal.js"></script>`（置于 ops-console.js 之前）；ops-console.js 删除 244-279 本地实现，直接用全局版 |
| P2 | v2.css:123 | `.v2-empty{padding:34px;color:var(--muted);font-size:12.5px}`：#6b7a72 灰字在 #fff 上对比度约 4.6:1，12.5px 非粗体低于 AA 大字豁免线；10.5px 小字（alert-console.html:82 等）更差 | 空态文案色改 `var(--ds-ink-2,#33453A)`（对比度 >7:1），或字号 ≥14px 时保留 muted |
| P2 | alert-console.html:279、v2.js:112-175 | 趋势图 `<svg id="detailChart">` 无 role="img"/aria-label，V2.chart 输出无 title 元素（仅数据点 circle 有 title），折线主体对读屏不可见 | svg 容器加 `role="img" aria-label="关联指标趋势图，近 6 小时"`；V2.chart 顶层补 `<title>` 描述最大/最小值摘要 |

## 八、文案与术语一致性

| 优先级 | 位置 | 问题描述 | 建议修复方案 |
|---|---|---|---|
| P1 | confirm-modal.js:81 + ops-console.js:257-258 | danger 确认按钮文案硬编码「确认删除」，但 danger 也用于「回滚」（ops-console.js:1440）、「执行归档」（console-ext.js:862）、「踢出」（ops-console.js:2290）——回滚/归档弹窗里出现「确认删除」按钮，语义错误且惊吓用户 | confirmModal 增加第四参 `okLabel`：`(danger ? (okLabel||"确认删除") : "确认")`；回滚调用传「确认回滚」、归档传「确认执行」、踢出传「确认踢出」 |
| P2 | ops-console.js:291「＋ 新建」、cmdb-console.html:148-149「＋ 新建 CI 模型」、alert-console.html 无符号、screen-builder.html:161「＋ 新建空白看板」 | 新建类按钮全角「＋」与半角「+」混用，且有的按钮带符号有的不带 | 统一规范：新建按钮一律「＋ 新建XXX」（全角＋+空格），或全部去符号纯文字 |
| P2 | ops-console.js:355（处置工单）、alert-console.html:239（转工单）、workbench.js:58（待处理工单）、cmdb-console.html:168（工单标题） | 「工单」单称/「处置工单」全称混用；「告警处置台」全称与「（处置台）」简称（alert-console.html:590/593）混用 | 术语定级：首次出现用全称「告警处置台」，批注/日志类短上下文可用「处置台」；工单统一「处置工单」在菜单/标题，正文可用「工单」 |
| P2 | app.js:1329 | openForm 的 `${title}` 直接拼接未转义（title 来自后端 a.label / act.label），与同文件 escHtml 惯例不一致 | 改 `${escHtml(title)}` |
| P2 | v2.js:201「✕ 关闭」vs ops-console.html:401 wz-x「×」vs app.js:1329 modal-close「×」 | 关闭按钮字符三样：✕（U+2715）/×（U+00D7），视觉粗细不一 | 统一用 ×（U+00D7）并交由 CSS font-weight/size 控制，或全部换 DS.icon("close",12) |
| P2 | ops-console.js:162「⚠ 」+ alert-console.html:156「加载失败：」+ app.js:928「⚠ 」 | 错误前缀不统一：有的带 ⚠ 字符有的不带；「加载失败/检索失败/加载异常」动词不统一 | 错误态统一模板：DS.icon("warn",13) + 「加载失败：原因」；检索类保留「检索失败」但前缀图标统一 |

---

## 统计表

| 维度 | P0 | P1 | P2 | 小计 |
|---|---|---|---|---|
| 1. 布局与版式一致性 | 0 | 3 | 4 | 7 |
| 2. 交互合理性（含确认弹窗转义安全项） | 2 | 6 | 2 | 10 |
| 3. 空态/加载态/错误态 | 0 | 3 | 3 | 6 |
| 4. 暗色主题完整度 | 2 | 4 | 1 | 7 |
| 5. 响应式断点 | 1 | 2 | 3 | 6 |
| 6. 图标一致性 | 0 | 3 | 3 | 6 |
| 7. 可访问性 | 0 | 6 | 2 | 8 |
| 8. 文案与术语一致性 | 0 | 1 | 5 | 6 |
| **合计** | **5** | **28** | **23** | **56** |

## Top 10 最值得修

1. ops-console.js:222-240 弹窗「保存」无防重，连点重复提交表单（P0·交互）
2. alert-console.html:340-366 九个处置动作无二次确认，误触「关闭/重新打开」直接改终态（P0·交互）
3. v2.css:76/109/248-252 + design-tokens.css 暗色覆盖缺口：v2 系页面暗色下白底按钮/表头刺眼（P0·暗色）
4. ops-console.html:8-160 + cmdb-console.html:7-117 内联样式全量硬编码浅色，暗色模式整页不适配（P0·暗色）
5. ops-console.html:4-5 + cmdb-console.html:4-5 缺 viewport meta，移动端整页 980px 缩放不可用（P0·响应式）
6. ops-console.js:253 + confirm-modal.js:78 confirmModal message 未转义，CI/用户名可注入 DOM（P1·安全）
7. ops-console.html:186 / alert-console.html:97 未加载 confirm-modal.js，20 处确认弹窗无 focus trap/aria-modal（P1·可访问性）
8. 全站表格 th 无 scope="col"（ops-console.js:125、app.js:1099、alert-console.html:174 等），读屏表头失联（P1·可访问性）
9. app.js:105/115/124/136/146 顶栏五按钮 emoji 全量替换为 DS.icon（icons.js 已就绪，改动小收益大）（P1·图标）
10. 断点 16 种碎片化（850/860/900/1000/1080/1100/1120/1180/1240…），定三档 720/1024/1280 逐页归一（P1·响应式）

## 给代理 c 的修复范围建议

**P0 集合（本轮必须修，共 5 条）：**
1. ops-console.js submitModal 防重（加 disabled + 「保存中…」文案）
2. alert-console.html doAction 高影响动作二次确认（补引 confirm-modal.js + close/reopen/silence/resolve 前置确认）
3. design-tokens.css 暗色段补 v2 组件覆盖（.v2-btn/.v2-tb th/.v2-pill/h1）
4. ops-console.html / cmdb-console.html 内联样式 token 化（至少 header/nav/th/btn/badge 六组选择器）
5. ops-console.html / cmdb-console.html 补 viewport meta

**P1 建议至少覆盖（30 条中的优先 8 条）：** 确认弹窗转义（安全）、confirm-modal.js 全页接入、th scope、顶栏 emoji 换 SVG、message 转义、wzModal 焦点/Esc、loadList 并发守卫、断点归一。

**P2 可延后**：字号归一、徽标三套合并、空态引导文案等，建议放入下一轮技术债清单。
