# UI 体验升级 R3：收尾与打磨 · 验收报告

> 阶段：R3（T5 之后的收尾轮）· 执行代理 c（全栈开发）
> 日期：2026-12-10 · 蓝本：`docs/ui-optimization-R3-design.md` · 审计：`docs/ui-optimization-R3-ui-audit.md`
> 结论：**R3.1–R3.7 七个工作包全部完成，审计 P0 五条全修复，前端专项 5 脚本 93 项断言全绿，Python 全量 618/618，零回归。**

---

## 一、修改文件清单

### 产品代码（code/web，共 14 文件）

| 文件 | 改动 |
|---|---|
| `icons.js` | R3.2a：27 → **48** 图标（新增 21：home/heart/scroll/trending-up/archive/shield/monitor/satellite/wrench/book/help-circle/palette/link/menu/building/key/ticket/mail/rocket/puzzle/trending-down）；头部注释同步（设计文档口径 47 少计与 close 重复的 x，实际 48） |
| `design-system.css` | R3.1 末尾追加「T5.1 组件别名层」（~78 行：.ds-btn/.ds-badge/.ds-table 权威类 + 组合选择器映射）；R3.5 `.ds-state.error` 变体 + `.ds-state-act.ghost`；R3.6 `.skip-link` 样式；R3.2 窄屏 1400px 断点移除 #cmdkBtn::before 🔎 / #shareBtn::before 🔗（防 SVG+emoji 双图标，保留 #aiBtn ✦/#ptToolsBtn ◈） |
| `design-tokens.css` | R3.3 末尾追加「R3.3（审计 P0-3）暗色兜底」子块（~40 行五组：①标题 h1–h4/.v2-head h1/.panel h2 → --ds-ink ②v2 表单/按钮/胶囊 → surface-2 ③v2 表格 th/td ④tr:hover td → brand-50 ⑤两控制台浅底容器 .tbox/.hist/.fp-item/.mini-bar/.chain/.link-card/.facet .f + .chain .n/.fp-item + .v2-timeline 圆点） |
| `ds-tokens.js` | R3.5 末尾新增三态工厂（~52 行）：`DS.empty/DS.error/DS.skeleton`（escState 转义 + stateIcon 图标桥 + data-ds-retry 重试钩子），挂 DS 命名空间导出 |
| `app.js` | R3.2：OV_ICONS 18 组 emoji → icon name；overviewIcon 模块兜底表 13 项；EMOJI2ICON 15 键（覆盖 iam.py MENU 全部 icon emoji）；menuIcon()/dsIco() 辅助；侧栏 mod-head `${m.icon}` → menuIcon；顶栏 5 按钮（cmdkBtn=search/shareBtn=link/themeBtn=moon/settingsBtn=palette/bellBtn=bell）；sbToggle ☰ → menu；导出 ⬇ → dsIco("download")；批量 ☑ → dsIco("list")；概览卡 dsIco(overviewIcon,20)；命令面板分组/条目 menuIcon()。R3.6：mod-head role/tabindex/aria-expanded + onclick 同步；sub-item role/tabindex/aria-current（含 active 切换同步）；quick-item aria-current；键盘委托扩展 .mod-head/.sub-item；drawChart canvas role="img"+aria-label。R3.5：renderView catch → DS.error + data-ds-retry 重试（renderView(module,sub,params)） |
| `ops-console.js` | R3.2：CARD_ICONS 16 组 emoji → icon name + CARD_FALLBACK 回退表 + dsIco() + cards() 渲染 SVG；:887 bellIco 保持。P0-1：submitModal 防重（$("mOk") + disabled + 「保存中…」+ finally 恢复）。P1：confirmModal 补 okLabel 第四参 + message esc 转义 + 优先委托 window.confirmModal 全局单源；回滚 okLabel「确认回滚」 |
| `console-ext.js` | R3.2/P1：tblHtml() 表头 scope="col"；归档执行 okLabel「确认执行」 |
| `theme-panel.js` | R3.2：ico(name,size,fb) 辅助 + 5 处消费（palette/sun/moon/monitor/settings） |
| `ui-enhance.js` | R3.5：空表空态改调 DS.empty 工厂 |
| `alert-console.html` | R3.2：exportBtn ⬇ → DS.icon("download")；batchIcon 重写（进入批量=list / 退出=close，DS 缺失回退 ✕/☑）。R3.5：loadDetail 三态（DS.skeleton(5)/DS.empty/DS.error + data-ds-retry 重试绑定）。P0-2：doAction 增加 ACT_CONFIRM 前置确认（close/reopen/silence/resolve；close/silence danger）+ 补引 confirm-modal.js。P1：loadList/loadDetail 并发守卫（loadSeq/detailSeq 序号，旧响应丢弃）；wzModal 重写（Esc 监听 ov._esc 与弹窗同生命周期由 wzClose 统一摘除，修复多次开关向导 keydown 累积泄漏；Tab 焦点循环不逃逸；关闭后焦点归还 ov._prev） |
| `ops-console.html` | P0-4：内联六组 token 化（header/nav/h1/badge 五变体半透明语义底/btn 四变体/th surface-2/td line-2/tr:hover surface-2）。P0-5：补 viewport meta。P0-1：:181 保存按钮加 id="mOk"。R3.4：850 → 900。补引 confirm-modal.js（icons.js 后） |
| `cmdb-console.html` | P0-4/P0-5：同 ops-console 六组 token 化 + viewport meta；R3.2：补挂 icons.js（form-engine.js 之前） |
| `workbench.css` / `styles.css` / `console-ext.css` / `health.css` | R3.4 断点收敛：workbench 1080×2 → 1120；styles 1240 → 1120；console-ext 860 → 900；ops-console 850 → 900；**health.css:117 860 → 900（audit 清单外走查补充的散点）** |

### 验证与测试（追加不删）

| 文件 | 改动 |
|---|---|
| `web/verification/ui-r3-alias.cjs` | 新增（14 项断言） |
| `web/verification/ui-r3-icons.cjs` | 新增（21 项断言） |
| `web/verification/ui-r3-dark.cjs` | 新增（20 项断言） |
| `web/verification/ui-r3-states.cjs` | 新增（15 项断言） |
| `web/verification/ui-r3-a11y.cjs` | 新增（23 项断言，含 P0-1/P1 交互修复断言） |
| `tests/test_ui_upgrade.py` | 只追加 `R3UIConsistencyTests` 8 测试（26 → 34） |

### 文档

- 本验收报告（新建）；`docs/ui-optimization-R3-design.md` 末尾追加「R3 × D01–D15 协同说明」（D08/D15① 结论登记）。

---

## 二、R3.1–R3.7 状态表

| 包 | 内容 | 状态 | 证据 |
|---|---|---|---|
| R3.2a | icons.js 27 → 48 图标 | ✅ | ui-r3-icons.cjs 21 断言 PASS |
| R3.1 | 组件别名层（.ds-btn/.ds-badge/.ds-table + 组合映射，不删历史规则） | ✅ | ui-r3-alias.cjs 14 断言 PASS |
| R3.2 | 存量 emoji → SVG：侧栏菜单/概览卡/顶栏 5 按钮/命令面板/导出/批量/theme-panel/ui-enhance/alert-console/ops-console CARD_ICONS/cmdb 挂载 | ✅ | ui-r3-icons.cjs PASS；EMOJI2ICON 覆盖 iam.py MENU 15 emoji（test_r32） |
| R3.3 | design-tokens.css 暗色兜底五组 + 两控制台内嵌 token 化（P0-3/P0-4） | ✅ | ui-r3-dark.cjs 20 断言 PASS |
| R3.4 | 断点收敛四档 900/1000/1120/1400+print：850/860/1080/1240 清零（含 health.css 散点补充） | ✅ | test_r34 + `grep @media[^{]*max-width` 无四档外输出 |
| R3.5 | 三态统一：DS.empty/DS.error/DS.skeleton 工厂 + app.js renderView catch + alert-console loadDetail + ui-enhance 空态 | ✅ | ui-r3-states.cjs 15 断言 PASS |
| R3.6 | a11y：侧栏 mod-head/sub-item 键盘可达 + aria-expanded/aria-current、quick-item aria-current、键盘委托、drawChart canvas role=img、portal skip-link、全站 th scope=col | ✅ | ui-r3-a11y.cjs 23 断言 PASS |
| R3.7 | 回归收口 + 验收归档 | ✅ | 本文档 + 三命令全绿 |

---

## 三、审计 P0 修复确认（5/5）

| # | 问题 | 修复 | 证据 |
|---|---|---|---|
| P0-1 | submitModal 无防重（连点重复提交） | mOk disabled + 「保存中…」+ finally 恢复 | ops-console.js submitModal；test_p0_1；ui-r3-a11y 3 断言 |
| P0-2 | doAction 高危动作无前置确认 | ACT_CONFIRM 表（close/reopen/silence/resolve）+ confirmModal + 补引 confirm-modal.js | alert-console.html doAction；ui-r3-icons 挂载断言 |
| P0-3 | v2.css 暗色白底缺口（.v2-btn/.v2-pill/.v2-tb th/.v2-in/.v2-qbox/.v2-seg/.v2-chip/.v2-frame-tools/.v2-timeline） | design-tokens.css 暗色兜底块统一覆盖（--ds-surface-2/--ds-ink/--ds-line） | ui-r3-dark ② 组 + v2 缺口清单断言 |
| P0-4 | 两控制台内联硬编码（header/nav/th/btn/badge 六组） | 全部 token 化；badge 五变体改半透明语义底（rgba），明暗主题均不刺眼 | ui-r3-dark 两控制台 12 断言 |
| P0-5 | 两控制台缺 viewport meta | `<meta name="viewport" content="width=device-width,initial-scale=1">` | test_p0_5 |

**P1 修复 6 条**：① confirmModal/confirm-modal.js message esc 转义（XSS 收口）② danger 场景第四参 okLabel（回滚「确认回滚」/归档「确认执行」，不再误显「确认删除」）③ wzModal Esc 监听泄漏修复（ov._esc 同生命周期 + 焦点归还）④ loadList/loadDetail 并发守卫（seq 序号丢弃旧响应）⑤ 全站表格 th scope="col"（4 处）⑥ 侧栏键盘可达 + aria-current（R3.6 同步落地）。

---

## 四、D01–D15 协同结论（登记，详见 R3-design.md 协同说明章节）

- **D15①（菜单检索别名）**：后端已落地，**无需改动**。`service/ext_v3.py:764-835` `v3_search` 功能菜单组匹配 `m.title + s.title + s.key`（:781-782）；`service/iam.py:157-187` MENU 数据模型无 alias 字段。
- **D08（菜单数据模型）**：MENU_FULL + MENU 双声明并存，**判定未落地，本轮不重构**（影响面大，超出 800 行预算）。已做：协调说明登记（R3-design.md）+ CI 一致性断言 `test_d08_menu_full_covers_menu`（侧栏 MENU 每入口含 merge 历史项必须在 MENU_FULL 有鉴权点，漏配即测试失败）。
- 其余 D 项（D01–D07、D09–D14）：不涉及 UI 层，本轮无改动。

---

## 五、自测结果（三命令全绿）

```bash
cd code
python3 -m compileall -q service          # 零输出（COMPILE_OK）
python3 -m unittest discover tests        # Ran 618 tests in 136.826s — OK（基线 610 + 新增 8）
for f in web/*.js; do node --check "$f"; done  # 零输出
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-alias.cjs   # PASS 14
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-icons.cjs   # PASS 21
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-dark.cjs    # PASS 20
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-states.cjs  # PASS 15
NODE_PATH=/tmp/aiops-oncall-verify/node_modules node code/web/verification/ui-r3-a11y.cjs    # PASS 23
```

**新增测试名**（tests/test_ui_upgrade.py::R3UIConsistencyTests，只追加）：
- test_r34_breakpoints_four_tiers
- test_d08_menu_full_covers_menu
- test_r32_menu_icons_have_svg_mapping
- test_r33_dark_tokens_fallback_block
- test_r35_ds_state_factories
- test_r36_sidebar_a11y_and_skip_link
- test_p0_1_submit_modal_guard
- test_p0_5_viewport_meta

**冒烟**（PORT=8112，admin/Admin@123）：门户登录 / 告警处置台（处置向导 Esc 二开无泄漏）/ ops-console / cmdb-console / 暗色切换 / Ctrl+K 命令面板抽查通过；结束后已停服（冒烟命令见 docs/sre-operations.md）。

---

## 六、未尽事项（P2 登记，移交后续轮次）

1. **能力页内部散点 emoji**（log-ai/log-explorer/metric-explorer/glossary/ingest-studio 内部；R3.2 六文件外的 P2 面）：按「改动处迁移」策略继续渐进。
2. **批量处置扩展**（批量转工单/批量恢复）、**向导 RCA 增强**：业务功能扩展，非 UI 收尾。
3. **aria-live 播报**（toast/加载完成状态变更）、**收藏 ★/frame-bar 字形 SVG 化**、**WCAG AA 对比度全站走查**：增强项。
4. **D08 菜单模型重构**（MENU_FULL/MENU 收敛为单一声明 + 数据驱动）：需后端契约变更评审，本轮以 CI 断言防回归。
5. **未做真人像素级截图**：本环境 bcdp 浏览器后端不可用，视觉验收以 JSDOM DOM 结构断言 + CSS 静态断言为证据（与 R2 验收同口径）。
