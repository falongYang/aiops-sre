# 变更日志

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
