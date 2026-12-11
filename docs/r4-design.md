# R4 实施设计：主题色、版式、SRE、ITSM

- 范围：R4.1 全站主题色系统、R4.2 页面留白整改、R4.3 SRE 可靠性扩展、R4.4 ITSM 服务台 MVP。
- 约束：不引入第三方依赖、不更换技术栈；SQLite 默认可跑，MySQL 同构；全部改动可回退；只新增必要表和文件。
- 结论：R4.1/R4.2 以现有 `ds-tokens.js` 和 CSS 令牌为单一事实源做收敛；R4.3 适配既有 SRE 能力，只补 3 张策略/状态表；R4.4 新建 `itsm_*` 表族，旧 `tickets` 冻结保留用于回滚。

## 0. 结论与回退

### 0.1 回退边界

- R4.1/R4.2：纯前端令牌与样式改动，回退对应提交即恢复；不改数据。
- R4.3：新增 3 表与只读聚合接口，回退时删除新表/新页并移除菜单项即可，既有 SRE 数据不动。
- R4.4：旧 `tickets` 表与旧接口保留；设置 `OPS_ITSM_LEGACY=1` 恢复旧写路径，回退菜单/路由后旧工单流程可继续使用。

## 1. R4.1 全站主题色系统

### 1.1 机制

- `ds-tokens.js` 保持唯一运行时入口：`DS.setBrand(hex,{dark,persist})` 派生 `--ds-brand-50/100/200/300/400/500/600/700/800/900/950`；`--ds-brand` 仍是当前主色语义（不假设等于 500），`--ds-brand-2` 为次级品牌色，`--ds-on-brand` 取黑/白中对比度更高者并保留 `--ds-brand-fg` 别名，`--ds-brand-soft` 用 `color-mix()` 生成；若前景仍不足 4.5，按钮底自动退到 `brand-600/700`。
- 语义状态色与品牌色解耦：`--ds-ok` 固定语义绿（成功），`--ds-warn/--ds-danger/--ds-info` 保持固定语义；品牌切换不得改写 `--ds-ok`。
- 字面量改为令牌或 `color-mix()`；图表首色用 `DS.get("brand")`、次色用 `DS.get("brand-2")`，阈值语义色保留。
- 主题面板保留 8 套预设、浅色/暗色/跟随系统和远端偏好；RGB 三个数字输入改为 R/G/B 各 0–255 range 滑杆，与 Hex/取色器双向联动，并实时渲染 11 级色阶预览和对比度告警（正文、按钮、暗色三组）。
- 广播协议不变：`app.js` 的 `ops:theme` 携带 `{theme,brand}`；所有 iframe 页面加载 `ds-tokens.js` 并调用 `DS.bindThemeBridge()`；独立页调用 `DS.initBrand()`。

### 1.2 精确落点

| 优先级 | 文件:行 | 改法 |
|---|---|---|
| P0 | `code/web/design-system.css:22-26,85,99` | 补齐 11 级品牌阶、`--ds-brand-2/--ds-on-brand`；`--g2/--green2/--cx-green2` 统一改 `var(--ds-brand-2)`。 |
| P0 | `code/web/design-tokens.css:27-31` | 补 `--ds-brand-2` 与 `--ds-brand-50/100/.../950` 兜底，禁止再写死 `#2EB872`。 |
| P0 | `code/web/design-system.css:189,213,493` | 顶栏渐变改品牌阶 `color-mix`；选中阴影改品牌透明色；暗色顶栏改 `--ds-brand` 58%→42% 混合。 |
| P0 | `code/web/design-system.css:476+`（暗色段） | 补 `.hp,.hp-wrap` 暗色重绑，覆盖 `--ds-brand-soft/on-brand`；暗色表面不使用纯品牌浅色。 |
| P0 | `code/web/ds-tokens.js:186` | 删除 `--ds-ok=brand`，成功色独立；保留 `FB/SEQ/PRESETS/colorKit/bindThemeBridge` API 兼容。 |
| P0 | `code/web/theme-panel.js` | RGB 数字输入改滑杆；新增 11 级色阶 swatch、对比度提示；保存仍走 `/api/prefs`。 |
| P0 | `code/web/workbench.css:2,48,131` | `--g/--gd/--gl` 改 `var(--ds-brand/-600/-50)`；绿色阴影改 `color-mix`。 |
| P0 | `code/web/analytics.css:2` | 同 `.wb`，改品牌令牌。 |
| P0 | `code/web/health.css:2,22` | `--hp-green/--hp-green2/--hp-l` 改品牌令牌；暗色选择器补 `.hp,.hp-wrap`。 |
| P0 | `code/web/report-charts.css:2,68,74-81` | 作用域变量改品牌令牌；左侧边线、sec-chip、moved-tip、link-btn 字面量全部改 `var(--ds-brand*)`。 |
| P0 | `code/web/ui-kit.css:64-65,87-88,94,109-110,118-124` | 12 处 `#009B4D/#007a3c/#e8f6ee` 分别改 500/600/50。 |
| P0 | `code/web/ops-ui.css:8,14,167,176,179,183,187,193,215,229-231` | `.ou-dark` 的 `--ou-green` 改 `var(--ds-brand-2)`；cp-gauge/cp-rank/cp-lights/combo 焦点改令牌或 `color-mix`。 |
| P0 | `code/web/app.js:5-6,197,252,1205,1215,1547,1588,1593,275-282` | `const GREEN` 改惰性 `green()`；toast/标签/趋势/画布改令牌或 `DS.get`；订阅保存、全部已读同理。 |
| P0 | `code/web/workbench.js:7,23` | `var G` 改 `DS.get("brand")`；注入样式改 `var(--ds-brand)`/`color-mix`。 |
| P0 | `code/web/ops-console.html:11,39,45,47,51,93,126`；`ops-console.js:1614,1668,1690` | 根变量、active 阴影、子导航悬浮边、tag、toast、黄金徽标、Sparkline 改品牌令牌；深色 toast 可保持中性。 |
| P0 | `code/web/cmdb-console.html:122,298`；`cmdb-console.js:9,36,148-187,310-320,468` | 补 `ds-tokens.js`；`GREEN` 改 `DS.get`；`--green2` 改 `var(--ds-brand-2)`；桥接统一 `DS.bindThemeBridge()`。 |
| P0 | `code/web/dashboard.html:11,13,23,31,53-54` | 标题底线、卡片标题、进度渐变、`GREEN/PALETTE` 改品牌令牌/`DS.palette()`。 |
| P0 | `code/web/screen-builder.html:10-11,15,27,44`；`dashboard-view.html:10-11,15,20,24,43` | 补 `ds-tokens.js` + 主题桥；`--green/--green-2`、发布徽标、表格 hover 改品牌阶/`color-mix`。 |
| P1 | `code/web/share-view.html:8,13,59,91,145,157` | 补 `ds-tokens.js` + `DS.initBrand()`；根变量、徽标、ECharts 首色、页脚链接改品牌令牌/`DS.get`。 |
| P1 | `code/web/log-ai.html:14,48,284`；`metric-explorer.html:173` | 圆点、结论框左边线、图表系列、环比正数改品牌令牌/`DS.get`。 |
| P1 | `code/web/styles.css:23,67,79,113`；`design-system.css:157,297,602` | 登录渐变、侧栏内阴影、搜索/弹窗 focus 环、主按钮阴影改 `color-mix` 品牌透明色。 |
| P1 | `code/web/v2.css:70`；`alert-console.html:78` | 搜索框边框改 `--ds-brand-50`；页脚改中性 `--ds-surface-2`。 |
| P1 | `code/web/form-engine.js` 注入样式 | 表单边框/焦点/按钮的固定绿改 `var(--ds-brand*)`，避免新 ITSM 表单继承旧色。 |
| P2 | `code/web/platform-polish.css:79,89`；`sre-pilot.css:5,20` | FAB/刷新边框、返回链接、focus 改品牌令牌。 |
| P2 | `code/web/screen-common.js:12,18,20,451-496,823-913`；`v2.js:9` | 图表首/次色改 `DS.get("brand")/("brand-2")`；语义阈值保留。 |
| 豁免 | `code/web/bizops-ops-bigscreen.html:15-32` | 固定青绿演示大屏，标注为设计预期，不纳入本轮品牌化。 |

### 1.3 验收

- `node code/web/verification/ui-r4-theme.cjs`：8 套预设各派生 11 级色阶；`brand-600` 对白底 ≥4.5、`on-brand` 对承载按钮底（brand-500/600）≥4.5、暗色品牌对深底 ≥4.5；语义 `--ds-ok` 不随品牌变化；模拟 `ops:theme` 后 iframe 根变量更新。
- 静态扫描：上述 P0/P1 文件不再出现 `#009B4D|#2EB872|rgba(0,155,77|rgba(46,184,114`（豁免大屏、语义色、注释除外）。
- 回归：`cd code && python3 -m unittest discover -s tests -v` 中平台/前端相关用例全绿。

## 2. R4.2 页面留白与版式

### 2.1 版式令牌

- `design-system.css` 新增：`--ds-content-max:1840px`、`--ds-content-pad-x:clamp(20px,2.5vw,44px)`、`--ds-reading-max:900px`、`--ds-form-max:1200px`、`--ds-grid-gap:clamp(12px,1vw,20px)`。
- 原则：控制台/列表/拓扑全宽流式；长文/表单用内层 `--ds-reading-max/--ds-form-max` 约束，不再由页面根容器写死窄宽。

### 2.2 精确落点

| 优先级 | 文件:行 | 改法 |
|---|---|---|
| P0 | `code/web/v2.css:16` | `.v2-wrap{max-width:none;padding:16px var(--ds-content-pad-x) 46px}`；影响 alert-console/glossary/ingest-studio/log-ai/log-explorer/metric-explorer/api-docs 7 页。 |
| P0 | `code/web/sre-pilot.css:2` | `main{max-width:none;margin:2rem auto;padding:0 var(--ds-content-pad-x)}`；长表单统一 `section{max-width:var(--ds-form-max);margin-inline:auto}`。 |
| P0 | `code/web/share-view.html:11` | `.wrap{max-width:min(1440px,100%);margin:0 auto}`；多卡片按 `auto-fit` 扩展。 |
| P1 | `code/web/cmdb-console.html:88` | `.split{grid-template-columns:minmax(0,1fr) minmax(300px,360px)}`；`@media(max-width:1280px)` 单列。 |
| P2 | `code/web/ops-console.html:120` | `.mbox{width:min(720px,100%)}`，为双列工单表单留空间。 |
| 豁免 | `code/web/bizops-ops-bigscreen.html:29,264-271` | 1920×1080 舞台按设计预期，不调整。 |

### 2.3 验收

- `node code/web/verification/ui-r4-layout.cjs`：静态断言 `v2.css:16` 无 1560、`sre-pilot.css:2` 无 920、`share-view.html:11` 无 1080；`.v2-wrap/.sre-pilot main/.share .wrap` 计算宽度在 1920/2560 下无横向滚动且内容区 ≥ 视口 92%；cmdb 1280 以下为单列。
- 人工抽查 9 个留白页 + cmdb/ops-console，确认表格、图表、弹窗不被拉伸破坏。

## 3. R4.3 SRE 可靠性扩展

### 3.1 边界与复用

| 能力 | 复用对象 | 本轮只补 |
|---|---|---|
| 服务目录 | `sre_pilot.catalog`（`sre_catalog.py`）：owner/dependencies/cmdb_ref/labels/revision | `catalog/overview` 聚合 + CMDB 跳转，不新建目录表。 |
| SLO/燃尽 | `sre_pilot.budgets/burns`、`ext_sre.sre_slos/sre_burn` | `slo/cards` 只读聚合；写策略仍走既有接口。 |
| 事故 | `ext_sre` 的 `incident`（kind=`incident`，中文状态；本轮补 SEV4 策略输出） | 统一事故登记 + 严重度策略/升级状态；`pilot_incident` 仅只读关联，禁止双写。 |
| 值班 | `sre_pilot` 排班（primary/backup/escalate_seconds/shifts/overrides）与 `ext_sre.sre_oncall_current` | 多级升级策略与确认时限，不重做排班。 |
| 复盘 | `sre_review_ops` 的 template/postmortem/action 与 `sre_knowledge` 推荐 | 模板列表、从工单建复盘、只读统计。 |

### 3.2 数据模型

仅新增 3 张表，DDL 同时追加到 `code/service/db.py` 的 `SCHEMA_SQLITE` 与 `SCHEMA_MYSQL`（MySQL 补 `KEY`，写入用 `_upsert`）。

```sql
CREATE TABLE IF NOT EXISTS sre_severity_policy (
 tenant VARCHAR(64) NOT NULL, impact VARCHAR(16) NOT NULL, urgency VARCHAR(16) NOT NULL,
 severity VARCHAR(8) NOT NULL, response_min INT NOT NULL DEFAULT 30,
 announce_min INT NOT NULL DEFAULT 15, notify_roles TEXT, enabled INT NOT NULL DEFAULT 1,
 updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, impact, urgency));
CREATE TABLE IF NOT EXISTS sre_escalation_policy (
 tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, service_code VARCHAR(80) NOT NULL DEFAULT '',
 name VARCHAR(120) NOT NULL, steps TEXT, ack_timeout_min INT NOT NULL DEFAULT 15,
 repeat_min INT NOT NULL DEFAULT 30, enabled INT NOT NULL DEFAULT 1,
 updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id));
CREATE TABLE IF NOT EXISTS sre_escalation_state (
 tenant VARCHAR(64) NOT NULL, incident_ref VARCHAR(96) NOT NULL,
 policy_id VARCHAR(64) NOT NULL, current_step INT NOT NULL DEFAULT 0,
 next_due VARCHAR(32) NOT NULL DEFAULT '', status VARCHAR(16) NOT NULL DEFAULT 'pending',
 attempts INT NOT NULL DEFAULT 0, acked_at VARCHAR(32) NOT NULL DEFAULT '',
 updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, incident_ref));
```

默认严重度矩阵（impact/urgency 各 low/medium/high/critical）：

| impact↓ / urgency→ | low | medium | high | critical |
|---|---|---|---|---|
| low | SEV4 | SEV4 | SEV3 | SEV3 |
| medium | SEV4 | SEV3 | SEV3 | SEV2 |
| high | SEV3 | SEV3 | SEV2 | SEV1 |
| critical | SEV3 | SEV2 | SEV1 | SEV1 |

确认/通告时限：SEV1 5/15、SEV2 15/30、SEV3 60/120、SEV4 240/次日 09:00（分钟）。策略可按租户覆盖，保存时校验 severity 枚举与时限单调性。

### 3.3 API

| 方法/路径 | 权限 | 说明 |
|---|---|---|
| `GET /api/ext/sre/severity/matrix` | `ext:read` | 返回 4×4 矩阵、SEV 定义、通知角色、更新时间。 |
| `POST /api/ext/sre/severity/policy` | `ext:admin` | 批量保存矩阵/时限，校验枚举、时限 ≥0、角色存在。 |
| `POST /api/ext/sre/severity/classify` | `ext:read` | 入参 `{impact,urgency}`，返回 severity/时限/命中策略，纯函数。 |
| `GET /api/ext/sre/escalation/policies` | `ext:read` | 列表；可按 service 过滤。 |
| `POST /api/ext/sre/escalation/policy` | `ext:admin` | 保存 steps；steps 为 `[{after_min,role,channel}]`，时限递增校验。 |
| `POST /api/ext/sre/escalation/preview` | `ext:read` | 返回时间轴预览，不落库。 |
| `POST /api/ext/sre/escalation/ack` | `ext:read` + 当值/管理员 | 值班人确认，状态置 `acked`，停止后续升级；非当值人 403。 |
| `GET /api/ext/sre/catalog/overview` | `ext:read` | 目录服务 + owner + 依赖 + CMDB 引用 + 当前 SLO 摘要。 |
| `GET /api/ext/sre/slo/cards` | `ext:read` | 服务/SLO/预算/燃尽率/质量标识卡片。 |
| `GET /api/ext/sre/postmortem/templates` | `ext:read` | 读取 `review_ops` 模板。 |
| `POST /api/ext/sre/postmortem/from_ticket` | `ext:admin` | 从 ITSM 工单或事故建复盘草稿，写 `review_ops`，返回引用。 |
| `GET /api/ext/sre/workbench/cards` | `ext:read` | P1 事故、待确认升级、SLO 风险三组卡片。 |

`SREExtService` 建议新建 `code/service/sre_ext.py`，实现 `api_get/api_post/tick(tenant)`；由 `PlatformService` 持有并分派。`tick` 每 60 秒扫描 `sre_escalation_state.next_due`，到期推进 step、写站内信；重复通知以 `(incident_ref,step,attempt)` 幂等。确认后不再升级。

### 3.4 前端

- 新建 `code/web/sre-console.html/.js/.css`，五个分区：严重度矩阵（4×4 可点击编辑）、升级策略（steps 时间轴 + 预览）、服务目录（目录/owner/依赖/CMDB 链接）、SLO 卡片、复盘模板。
- `code/web/ops-console.js` TABS 新增一个 `sre-service`（标题“SRE 服务与策略”），iframe 指向 `/sre-console?solo=SRE`；不新增多个菜单项。
- `code/web/workbench.js` 增加“P1 事故 / 升级待确认 / SLO 风险”三张卡片，数据来自 `workbench/cards`；由集成阶段追加，避免与 R4.1 主题改动冲突。
- 菜单：`iam.py` 的 `MENU/MENU_FULL` 在 SRE 下新增 `sre-service` 子项；`views.py` 的 `OPS_CONSOLE_SUBS` 增加 `("sre","service") -> "sre-service"`。静态路由 `api.py` 增加 `/sre-console`。

### 3.5 验收

- `code/tests/test_sre_ext.py`：矩阵全 16 组合、非法枚举、租户隔离、策略覆盖、升级 step 推进/确认停止/重复通知幂等、目录聚合不写新表、复盘引用不重复建。
- `code/tests/test_sre_ext_http.py`：`ext:read/ext:admin` 403、GET/POST 契约、`from_ticket` 与事故关联。
- `code/tests/frontend/test_sre_console_dom.cjs`：矩阵 16 格、预览时间轴、五个分区可切换。
- 手工：`curl` 分类 SEV1；创建策略→事故→tick 推进→ack 停止；服务目录跳 CMDB；复盘模板打开。

## 4. R4.4 ITSM 服务台 MVP

### 4.1 数据模型

新建 `code/service/itsm.py`，DDL 追加到 `db.py`；旧 `tickets` 表不改列，避免 `INSERT OR REPLACE` 固定列丢字段。

```sql
CREATE TABLE IF NOT EXISTS itsm_queues (
 tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, name VARCHAR(120) NOT NULL,
 description TEXT, members TEXT, services TEXT, assign_strategy VARCHAR(16) NOT NULL DEFAULT 'round_robin',
 enabled INT NOT NULL DEFAULT 1, created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL,
 PRIMARY KEY (tenant, id));
CREATE TABLE IF NOT EXISTS itsm_sla_policies (
 tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, name VARCHAR(120) NOT NULL,
 calendar TEXT, response_min INT NOT NULL DEFAULT 30, resolve_min INT NOT NULL DEFAULT 480,
 pause_on_pending INT NOT NULL DEFAULT 1, enabled INT NOT NULL DEFAULT 1,
 created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id));
CREATE TABLE IF NOT EXISTS itsm_tickets (
 tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, code VARCHAR(40) NOT NULL,
 type VARCHAR(16) NOT NULL, title VARCHAR(240) NOT NULL, description TEXT,
 status VARCHAR(16) NOT NULL, priority VARCHAR(8) NOT NULL, impact VARCHAR(16) NOT NULL DEFAULT '',
 urgency VARCHAR(16) NOT NULL DEFAULT '', queue_id VARCHAR(64) NOT NULL DEFAULT '',
 reporter VARCHAR(80) NOT NULL DEFAULT '', assignee VARCHAR(80) NOT NULL DEFAULT '',
 source VARCHAR(16) NOT NULL DEFAULT 'manual', alert_id VARCHAR(96) NOT NULL DEFAULT '',
 ci_id VARCHAR(96) NOT NULL DEFAULT '', sla_id VARCHAR(64) NOT NULL DEFAULT '',
 response_due VARCHAR(32) NOT NULL DEFAULT '', resolve_due VARCHAR(32) NOT NULL DEFAULT '',
 first_response_at VARCHAR(32) NOT NULL DEFAULT '', paused_at VARCHAR(32) NOT NULL DEFAULT '',
 pause_total INT NOT NULL DEFAULT 0, resolved_at VARCHAR(32) NOT NULL DEFAULT '',
 closed_at VARCHAR(32) NOT NULL DEFAULT '', csat_score INT NOT NULL DEFAULT 0,
 csat_comment TEXT, form_data TEXT, tags TEXT, solution TEXT,
 sla_response_state VARCHAR(16) NOT NULL DEFAULT 'pending',
 sla_resolve_state VARCHAR(16) NOT NULL DEFAULT 'pending', version INT NOT NULL DEFAULT 1,
 created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id));
CREATE TABLE IF NOT EXISTS itsm_ticket_events (
 tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, ticket_id VARCHAR(64) NOT NULL,
 at VARCHAR(32) NOT NULL, actor VARCHAR(80) NOT NULL DEFAULT '', kind VARCHAR(24) NOT NULL,
 body TEXT, visibility VARCHAR(16) NOT NULL DEFAULT 'internal', meta TEXT,
 PRIMARY KEY (tenant, id));
CREATE TABLE IF NOT EXISTS itsm_links (
 tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, ticket_id VARCHAR(64) NOT NULL,
 link_type VARCHAR(24) NOT NULL, ref_type VARCHAR(24) NOT NULL, ref_id VARCHAR(96) NOT NULL,
 label VARCHAR(160) NOT NULL DEFAULT '', created VARCHAR(32) NOT NULL,
 PRIMARY KEY (tenant, id));
CREATE TABLE IF NOT EXISTS itsm_kb_drafts (
 tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, ticket_id VARCHAR(64) NOT NULL DEFAULT '',
 title VARCHAR(200) NOT NULL, body TEXT, tags TEXT, status VARCHAR(16) NOT NULL DEFAULT 'draft',
 created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id));
```

MySQL 版本补索引：`itsm_tickets(tenant,status,updated)`、`(tenant,assignee,status)`、`(tenant,code)`、`(tenant,queue_id,status)`、`(tenant,alert_id)`；`itsm_ticket_events(tenant,ticket_id,at)`；`itsm_links(tenant,ticket_id)`、`(tenant,ref_type,ref_id)`。

### 4.2 状态机、优先级与 SLA

- 状态：`new → assigned → in_progress → pending → resolved → closed`；`pending → in_progress`（验证失败）；`resolved/closed → in_progress`（重开）；`resolved` 可 72 小时后自动 `closed`（可配置，0 关闭）。每次流转写 `itsm_ticket_events` 并 `version+1`。
- 优先级矩阵（impact×urgency，权重 1–4，`score=impact*urgency`；P1 12–16、P2 8–11、P3 4–7、P4 1–3）：

| impact↓ / urgency→ | 低 | 中 | 高 | 紧急 |
|---|---|---|---|---|
| 低 | P4 | P4 | P4 | P3 |
| 中 | P4 | P3 | P3 | P2 |
| 高 | P4 | P3 | P2 | P1 |
| 紧急 | P3 | P2 | P1 | P1 |

- 默认 SLA（工作分钟，响应/解决）：P1 15/240、P2 30/480、P3 240/4320、P4 480/7200；默认工作日历 `{"tz":"Asia/Shanghai","days":[1,2,3,4,5],"windows":[["09:00","18:00"]],"holidays":[]}`，纯 Python 按日窗口累加，无第三方库。
- 响应 SLA 不暂停；解决 SLA 在 `pending` 暂停，回 `in_progress` 时把暂停时长累加 `pause_total` 并顺延 `resolve_due`。读取时计算 `met/at_risk/breached/paused`（剩余 <20% 或 <30 分钟为 at_risk）；`tick` 只写一次 `sla_breach` 事件（`meta.key=sla:response|sla:resolve`），站内信失败不影响主流程。
- 待验证（`pending`）回退到 `in_progress` 时清空 `resolved_at`；重开清空 `closed_at/resolved_at` 和 CSAT；关闭才允许评价，一单一评。

### 4.3 API 与权限

接口统一复用 `ext:read`（GET）/`ext:admin`（POST）；`itsm:view/itsm:manage` 只用于菜单和按钮显隐，不额外拦截接口，避免既有角色 403。所有写操作 `iam.audit(user,"itsm_*",...)`，租户只取会话。
工单可见性在服务层收口：admin 全量；队列成员看本队列；其他用户仅 reporter/assignee 可见。无权限详情返回 404，列表默认按可见范围过滤，避免 ID 枚举。

| 方法/路径 | 说明 |
|---|---|
| `GET /api/ext/itsm/meta` | 类型、状态、优先级、队列、SLA、当前值班人、可用 CI 首屏。 |
| `GET /api/ext/itsm/tickets` | 过滤 status/type/priority/queue/assignee/keyword/overdue/from/to/page/size；返回 `total,rows,summary`。 |
| `GET /api/ext/itsm/ticket` | 详情 + 时间线 + 链接 + CI 影响摘要 + 知识推荐。 |
| `POST /api/ext/itsm/ticket` | 新建；`form_data` 按类型必填校验；服务端计算优先级与 due。 |
| `POST /api/ext/itsm/ticket/transition` | `{id,to,body}`，校验状态机；写事件与首次响应。 |
| `POST /api/ext/itsm/ticket/assign` | `{id, assignee?, mode:"user|oncall|auto", queue_id?}`；`oncall` 取当值主/备，`auto` 取队列未关闭最少者。 |
| `POST /api/ext/itsm/ticket/event` | 评论/备注/附件描述/公开回复；公开回复写 `first_response_at`。 |
| `POST /api/ext/itsm/ticket/csat` | `{id,score:1-5,comment}`；仅 reporter/admin、closed 且未评价。 |
| `POST /api/ext/itsm/ticket/from_alert` | 告警转工单；级别映射 P1–P4，按 `alert_id` 幂等。 |
| `GET /api/ext/itsm/stats` | 汇总/状态/类型/优先级/队列/趋势/坐席；按 from/to 过滤。 |
| `GET/POST /api/ext/itsm/queue` | 队列列表/保存（成员、服务、分配策略）。 |
| `GET/POST /api/ext/itsm/sla` | SLA 策略列表/保存（工作日历、响应/解决分钟）。 |
| `GET /api/ext/itsm/kb/suggest` | 代理 `sre_pilot.knowledge.handle("POST","knowledge_recommend",...)`，只引用。 |
| `POST /api/ext/itsm/kb/draft` | 保存知识草稿；发布到 SRE 知识源为 P1。 |
| `GET /api/ext/itsm/my` | 我的待办/我处理的/我上报的，供工作台卡片。 |
| `POST /api/ext/itsm/tick` | 管理员手动触发 SLA/自动关闭（`ext:admin`）。 |

类型必填（`TYPE_FIELDS`）：`incident` 需 system/impact_scope；`request` 需 catalog_item；`change` 需 change_window/rollback_plan/risk_level；`problem` 需 affected_services。放 `form_data`，不扩表。

### 4.4 迁移与联动

- `ItsmService.ensure()` 惰性执行：`itsm_tickets` 为空且旧 `tickets` 有数据时，一次性复制；保留原 id，`code=ITSM-LEGACY-<id>`，`source=legacy`；状态映射 待处理→new、处理中→in_progress、已恢复→pending、已关闭→closed；`level` 映射 P1–P4；`owner→assignee`、`sys_name→form_data.system`；`history` 转事件，`alert_id` 保留。重复执行按 id 幂等。
- 旧 `/api/ext/ticket/*` 与 `ext.py` 的 `ticket_*` 默认只读/兼容；仅 `OPS_ITSM_LEGACY=1` 时允许旧写，用于回滚。`ticket.py` 不改。
- `ext_v3.py:733-741` 的 `ticket` 动作改调 `itsm.from_alert`，映射 紧急→P1、严重→P2、一般→P3、提示→P4；返回 `ticket_id/code/priority`，告警回写 `ticket_id`。
- CMDB：`ci_id` + `itsm_links`（`link_type=ci`）；详情调 `cmdb.ci/rels` 生成只读影响摘要，跳 `/cmdb-console?ci=...`；不复制 CMDB 数据。
- 值班：`assign mode=oncall` 调 `ext_sre.sre_oncall_current`，详情展示主/备/下一班；无排班时回退队列策略。
- 知识库：`kb/suggest` 调 `sre_knowledge`，命中带 evidence/reference；`kb/draft` 只落草稿，不自动发布。
- 工作台：`ext.py.workbench` 增加 `itsm` 块（我的待办、队列积压、SLA 风险、今日关闭）；`workbench.js` 增加卡片与跳转 `/itsm-console?tab=tickets&ticket=...`。
- 站内信：分派、公开回复、SLA 违约、升级待确认复用现有 `NotifyService`；无收件人时只写事件，不报错。

### 4.5 前端

- 新建 `code/web/itsm-console.html/.js/.css`，加载 `ds-tokens.js`、`design-tokens.css`、`form-engine.js`，接主题桥；`api.py` 增加 `/itsm-console` 静态路由。
- 四个 tab：工单（筛选 + 队列表 + 详情抽屉）、看板（按状态列，按钮流转，不做拖拽）、队列/SLA 配置、统计。统计含总量/未结/超时/平均响应/平均解决/SLA 达成率/CSAT/趋势/坐席。
- 新建/编辑用 `FormEngine.render`，`when` 按 type 显示 incident/request/change/problem 专属字段；详情抽屉含基本信息、SLA 倒计时（前端每秒按 due 计算）、时间线、关联 CI/告警/知识、评价。
- `ops-console.js/html` 新增 ITSM 组：`itsm-tickets/itsm-board/itsm-queues/itsm-sla/itsm-stats`，iframe 指向 `/itsm-console?tab=...&solo=ITSM`；旧 `ticket-list` 保留一格“告警工单（旧）”并标注只读，下一版本移除。
- `iam.py` 新增顶级 `ITSM 服务台`，子项 tickets/board/queues/sla/stats；`itsm:view` 给全部运维角色，`itsm:manage` 给 admin/sre_lead；`views.py` 增加 `(itsm,tickets|board|queues|sla|stats)` 映射；门户可直连 `/itsm-console`，也支持 ops-console 内嵌。

### 4.6 验收

- `code/tests/test_itsm.py`：优先级 16 组合、状态机合法/非法、首次响应、pending 暂停与回退顺延、breached 幂等、自动关闭、CSAT 一单一评、类型必填、迁移幂等、租户隔离。
- `code/tests/test_itsm_http.py`：列表过滤/分页、详情、创建、流转、分派（user/oncall/auto）、评论、from_alert 幂等、stats、queue/sla、kb suggest、`ext:admin` 403。
- `code/tests/frontend/test_itsm_console_dom.cjs`：四 tab、筛选、详情抽屉、SLA 倒计时、FormEngine 类型联动、主题桥。
- 手工：告警→工单→分派当值→pending→resolved→评价→closed；SLA 到期产生一次违约事件；旧数据迁移后可查、可回滚。

## 5. 工作包、批次与工作量

| 工作包 | P0 改动量（行，估算） | 主要内容 |
|---|---:|---|
| R4.1 主题色 | 480 | `ds-tokens.js` 140、CSS 令牌/消费点 220、验证 120 |
| R4.2 留白 | 140 | CSS/HTML 30、验证 110 |
| R4.3 SRE | 780 | 后端 380、前端 280、测试 120 |
| R4.4 ITSM | 1600 | 后端 620、DDL 70、前端 550、测试 360 |
| 合计 | ≈3000 | 不含文档与手工验收 |

- 批次 1（3 代理并行）：A=主题+版式（独占 `ds-tokens.js/design-system.css/design-tokens.css/theme-panel.js/v2.css/sre-pilot.css/share-view.html/cmdb-console.*/workbench.*/analytics.css/health.css/report-charts.css/ui-kit.css/ops-ui.css/dashboard.html/screen-builder.html/dashboard-view.html/app.js/form-engine.js`）；B=ITSM 后端（新建 `itsm.py` + 单测，不碰公共注册文件）；C=SRE 后端（新建 `sre_ext.py` + 单测，不碰公共注册文件）。
- 批次 2（3 代理并行）：D=ITSM+SRE 控制台入口（独占 `itsm-console.*/ops-console.js/html`，一次性加 ITSM 组和 `sre-service` tab）；E=SRE 页面（独占 `sre-console.*`）；I=集成（独占 `db.py/ext.py/iam.py/views.py/api.py/ext_v3.py`，统一注册 ITSM/SRE 表、服务、路由、菜单，追加工作台卡片）。
- 批次 3（1–2 代理）：F=全量回归与验收脚本（`ui-r4-theme/layout`、Python 单测、前端 DOM、手工冒烟）；G=代码审查与文档收尾。总计建议 6 名开发 + 1 名集成/QA。
- 热点文件规则：`db.py/ext.py/iam.py/views.py/api.py/ext_v3.py` 仅 I 修改；`ops-console.*` 仅 D；`workbench.js` 先 A 改主题、后 I 追加卡片；`ticket.py` 全员禁改；B/C 的接口签名以本文为准，I 只做注册和适配。

## 6. 验收命令汇总

```bash
cd /Users/loganyang/project_idea/aiops-sre
node code/web/verification/ui-r4-theme.cjs
node code/web/verification/ui-r4-layout.cjs
node code/tests/frontend/test_itsm_console_dom.cjs
node code/tests/frontend/test_sre_console_dom.cjs
cd code && python3 -m unittest discover -s tests -p 'test_itsm*.py' -v
cd code && python3 -m unittest discover -s tests -p 'test_sre_ext*.py' -v
cd /Users/loganyang/project_idea/aiops-sre/code && python3 -m unittest discover -s tests -v
```

- 通过标准：上述命令 0 失败；9 个留白页在 1920/2560 无横向滚动；8 套预设下按钮/顶栏/图表/iframe 同步换色；告警转工单、SLA 违约、多级升级确认、旧数据迁移四条链路手工走通；`git diff` 无第三方依赖、无旧 `tickets` 表结构变更。
