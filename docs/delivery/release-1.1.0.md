# 发布记录 v1.1.0

## 发布概要

| 项 | 值 |
|---|---|
| 版本 | 1.1.0（由 1.0.0 升次版本号，SRE 40 阶段为向后兼容新功能） |
| 提交 | `2bde5b3` chore(release): v1.1.0 — sync ops_publish mirror with SRE 40 stages, bump VERSION, add CHANGELOG |
| Tag | `v1.1.0`（annotated，指向 2bde5b3） |
| 远端 | `origin/main` = 2bde5b3；`refs/tags/v1.1.0` 已推送 |
| 交付包 | `dist/ops-platform-deploy-1.1.0.tar.gz`（1.6M） |
| 线上地址 | https://ops-monitor-platform.app.workbuddy.host/?sharecode=L3SKLFBDOB |
| 发布时间 | 2026-12-08 09:16 +08:00 |

## 发布前门禁

- 全量回归：`PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -q` → **584 tests OK**（134s，退出 0）。
- 警告 `pyiceberg 客户端不可用: No module named 'pyiceberg'` 为非阻断（可选依赖）。
- 工作树干净，HEAD=a518347 与 origin/main 一致。
- 同步前备份 WorkBuddy 发布目录到 `dist/release-backups/20261208-0914/ops_publish`（74M）。

## 已完成动作

1. **版本标记**：`ops-deploy/VERSION` 1.0.0→1.1.0；README.md 版本/阶段/部署说明引用同步更新；新增 `CHANGELOG.md`。
2. **本地发布镜像**：`./deploy.sh build` 把 `code/` 同步到 `ops_publish/`（73 个 service 文件，全部新 SRE 模块到位），运行时 `data/` 保留。
3. **交付包**：`cd ops-deploy && ./pack.sh` 生成 `dist/ops-platform-deploy-1.1.0.tar.gz`；解包验证 VERSION=1.1.0、关键文件齐全（api.py/ext.py/sre_pilot.py/sre_selfcheck.py/sre_chaos.py/install.sh）、`compileall` 通过。
4. **WorkBuddy 发布目录同步**：`ops_publish/` → `/Users/loganyang/WorkBuddy/AI员工/ops_publish/`（rsync --delete，排除 data/logs/db/start.sh/docker/.ops.*，保留 `.ops.port`/`.ops.log`/平台标记，genie 标记在父目录不受影响）。同步后 73 个 service 文件、无 pyc、运行时数据保留。
5. **本地部署验证**：`./deploy.sh start --port 18082` 真实启动，health=`{"status":"ok"}`，admin 登录成功，`selfcheck_report` 返回四项自检真实数据、`openapi_catalog` 返回空目录（诚实空态），验证后已停止服务。
6. **提交与标记**：提交 2bde5b3，打 annotated tag v1.1.0，一并推送 origin（HTTP/1.1 成功，`git ls-remote` 复核 main 与 tag 均到位）。

## 未完成 / 需人工动作

**线上托管上线尚未执行。** 当前工具集无 WorkBuddy 平台发布能力（mcp-workbuddy 仅 obsidian/wps-import；无 CLI publish API；WorkBuddy 为独立 Electron 桌面应用，不在本会话浏览器可控范围）。

线上状态探测（2026-12-08 09:17）：
- `GET /?sharecode=...` → 200，`/api/health?sharecode=...` → `{"status":"ok"}`（旧版在线）。
- 带 admin session 访问新端点 `selfcheck_report`、`openapi_catalog` → 返回 `标识必须为 1–80 个字母、数字或 ._:-`（旧代码 ext.py 行为）；同请求在本地新代码返回正常数据。
- **结论：线上仍运行旧版本，同步到发布目录不会自动触发平台上线。**

**请在 WorkBuddy 桌面应用手动完成最后一步：**
1. 打开 WorkBuddy → 「智能运维监控平台」应用（appId `wbapp_TvT52S8XrPCkySM9otRV9q`，本地目录即 `ops_publish/`）。
2. 点「发布」，等待平台重新部署。
3. 复验：带 sharecode 访问首页、`/api/health`、`/api/me`；登录后可访问 `/api/ext/sre/pilot/selfcheck_report` 返回自检数据（不再报 identifier 错误）。

## 限制与边界

- 真实生产数据源（MySQL/Prometheus/供应商/生产故障注入）未在发布前环境验证；相关 SRE 模块以本地固定时钟 + SQLite + 环回 HTTP + 显式 blocker 标注，不冒称真机通过。
- 线上分享码访问机制：API 必须带 `?sharecode=L3SKLFBDOB`，否则 403。
- `ops-deploy/app/` 与 `dist/` 为 gitignore 构建产物，不入版本库；交付以 tar.gz 归档为准。
- 打标/建 Release 由本次发布动作完成（annotated tag 已推送）；GitHub Release 页面未创建（无证据表明项目使用该流程）。
