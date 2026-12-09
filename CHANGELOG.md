# 变更日志

## 1.2.0 (2026-12-09)

### 新增：全站 UI 设计系统

在 M2–M7 与 SRE 40 阶段能力之上，完成一轮全站视觉与交互统一，**零功能回归、零后端改动**。

- 设计系统底座：`design-system.css`（339 行）定义 `--ds-*` 权威 token（色彩／字阶／圆角／阴影／间距／层叠），并把历史 9+ 套变量（`--green`/`--g`/`--ou-green`/`--pt-green`/`--cx-green`/`--ai-green` 等）重绑到新 token，既有组件自动获得一致视觉
- 轻量令牌层：`design-tokens.css`（60 行）注入 15 个独立能力页（告警台／日志检索／CMDB／SRE／大屏／帮助等），因这些页面各有内联精细样式，只统色彩字阶与 a11y，不改组件几何
- 交互增强：`ui-enhance.js`（63 行）提供空态、状态圆点、幂等装饰；用 WeakSet 标记已处理元素 + MutationObserver 适配动态渲染，重复调用不重复注入
- 覆盖范围：门户 SPA 主框架（登录／顶栏／侧栏／内容区／按钮／卡片／表格／弹窗）+ 14 模块 55 子菜单下的 16 个页面

### 兼容性

- **纯叠加式**：新增样式最后加载，不删除任何历史类名与内联样式，回退只需移除三处 `<link>`/`<script>`
- 后端零改动：`server.py` 与 `service/` 全部未触碰，API 契约不变

### 交付证据

- 前端专项：10/10 通过（既有 7 个 + 新增 `ui-p1-design-system` / `ui-p2-framework` / `ui-p3-p6-components` 3 个，合计 130 断言）
- Python 全量回归：`584 tests OK`
- 验收报告：`docs/ui-optimization-acceptance.md`；规划：`docs/superpowers/plans/2026-12-09-ui-optimization-plan.md`

### 发布

- 部署包版本：`1.2.0`
- 同步链路：`code/` → `ops_publish/` → WorkBuddy 应用发布目录 → 平台托管
- 线上：`https://ops-monitor-platform.app.workbuddy.host/?sharecode=L3SKLFBDOB`

### 限制

- 15 个独立页仅接入令牌层，未做组件级重排；如需统一组件几何，需逐页改造内联样式
- 大屏（`bizops-ops-bigscreen.html`）保留原有深色主题，仅色彩 token 对齐，不套用亮色设计系统

## 1.1.0 (2026-12-08)

### 新增：SRE 可靠性 40 阶段能力

在 M2–M7 基线之上交付 SRE 可靠性管理 40 个阶段（30 主线阶段 + 10 扩展阶段），覆盖：

- 采集与观测：只读诊断与脱敏证据包、容量分析、变更交付效能、故障注入编排
- 可靠性目标：SLI/SLO、错误预算、燃烧率告警、容量成本与 what-if 分析
- 运营流程：复盘整改、发布准入与豁免、受控自动化执行（沙箱优先 + 回滚升级）
- 自动化手册：版本化 runbook、审批计划、dry-run、异常检测、变更风险评分
- 智能能力：知识库与 runbook 推荐、智能运维助手（仅基于已登记事实+证据作答）
- 治理与开放：合规哈希链校验、联邦成员目录、开放端点注册表、平台自检、混沌工程编排

### 交付证据

- 全量回归：`584 tests OK`（Python unittest，`-W always::ResourceWarning`）
- 7 个前端 JSDOM 验证脚本全通过
- 中央 dispatch 真实接线集成测试覆盖新增动作
- 阶段 30 与阶段 31–40 验收报告见 `docs/delivery/`

### 发布

- 部署包：`dist/ops-platform-deploy-1.1.0.tar.gz`
- 同步链路：`code/` → `ops_publish/` → WorkBuddy 应用发布目录 → 平台托管
- 线上：`https://ops-monitor-platform.app.workbuddy.host/?sharecode=L3SKLFBDOB`

### 限制

- 真实生产数据源（MySQL/Prometheus/供应商/生产故障注入）未在发布前环境验证；相关模块以本地固定时钟 + SQLite + 环回 HTTP + 显式 blocker 标注
- WorkBuddy 线上上线由具备桌面应用权限的用户手动点「发布」触发；文件同步不等于平台上线
