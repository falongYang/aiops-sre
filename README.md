# 智能运维监控平台（aiops-sre）

> 面向"新一代智能运维监控平台整合项目"的**生产级可运行平台**：统一门户 + RBAC 多租户 + 告警/日志/指标/CMDB/SRE/大屏/报表/平台监控/系统管理 + 告警规则引擎 + 工单状态机 + Medallion 数据湖 + 月度告警汇报闭环 + AI 助手。
>
> 本文档目标是：**任何拿到本项目文件的人，都能独立完成开发、设计、测试、部署、上线、使用与运维接手**。最后更新：2026-12-02。

---

## 0. 一分钟导航

SRE 本轮交付以[集成验证记录](docs/sre-delivery-verification.md)和[运行与恢复指南](docs/sre-operations.md)为准。当前集成验收仍有后端阻塞项，不能据本文的历史交付描述认定新闭环已通过验收。

| 我想… | 去哪里 |
|---|---|
| 先看平台长什么样 | [线上演示地址](#91-线上演示环境)、[使用指南](#9-使用指南) |
|在本地跑起来 | [本地开发启动](#71-本地开发启动) |
| 在 ECS/服务器上部署 | [生产部署](#11-部署与运维) |
| 用 Docker 一键起 | [Docker 镜像包](#113-方式-c-容器化一键镜像包) |
| 了解代码怎么写 | [架构设计](#5-架构与设计)、[开发指南](#7-开发指南) |
| 验证功能是否正常 | [测试与验收](#8-测试与验收) |
| 接手项目从哪开始 | [接手者清单](#14-接手者清单) |
| 查配置/账号/路径 | [配置参考](#12-配置参考) |

---

## 1. 项目坐标

| 项 | 内容 |
|---|---|
| 项目名 | 智能运维监控平台 / aiops-sre |
| Git 地址 | https://github.com/falongYang/aiops-sre |
| 本地规范路径（迁移后） | `/Users/loganyang/project_idea/aiops-sre` |
| 历史工作区路径（保留副本） | `/Users/loganyang/WorkBuddy/AI员工` |
| 线上演示地址 | https://ops-monitor-platform.app.workbuddy.host/?sharecode=L3SKLFBDOB （API 必须带 `?sharecode=L3SKLFBDOB`，否则 403） |
| 部署包交付物 | `dist/ops-platform-deploy-1.1.0.tar.gz` |
| 当前阶段 | 已交付 M2–M7 与 SRE 可靠性 40 阶段（30 主线 + 10 扩展）；一键部署包 + Docker 镜像包已完成 |
| 当前版本 | 部署包 `VERSION = 1.1.0` |

> 注意：本地目录是**从历史工作区完整迁移过来的文件副本，不是 Git 工作树**（无 `.git`）。要接入远端仓库，推荐 `git clone https://github.com/falongYang/aiops-sre.git` 后把本目录文件复制进克隆目录再提交；不要在旧目录直接 `git init` 后强推，以免产生无关历史。

---

## 2. 业务背景、现状与目标

### 2.1 背景
依据"新一代智能运维监控平台整合项目"要求，完成 **5 个部门、65 套系统**的接入与指标梳理，累计指标 **6,157 个**。核心业务场景包括：告警处置与月度告警汇报、日志检索分析、指标监控、CMDB 资产与拓扑、SRE 可靠性管理、大屏态势展示。

### 2.2 当前现状（截至 2026-12-02）

| 维度 | 现状 |
|---|---|
| 系统接入 | 65 套系统纳管，63 套已完成 100% 接入；总部/省分/外部三租户分别为 65/15/8 套 |
| 指标 | 累计 6,157 个，5 个部门口径一致；指标目录样例 130 条；指标管理/CMDB 已真实化，不再随机占位 |
| 功能规模 | 14 个模块、55 个子菜单，权限平铺表 93 项；合并后旧地址通过别名重定向保持可用 |
| 报表 | 业务模块不再内嵌汇总图表；报表中心「汇总图表中心」聚合 6 组、24 张图表，支持筛选/明细/CSV 导出 |
| 引擎 | 告警规则引擎每 20s 求值；工单状态机受控流转；静默维护真实抑制；Medallion 数据湖落盘 |
| 汇报 | 月度告警报告由真实引擎/工单/底座数据生成，支持自包含 HTML 一键导出（企业绿主题，可打印/转 Word） |
| 持久化 | SQLite（默认、零依赖）与 MySQL 8（可选）双后端；用户/租户/角色/会话/审计/规则/工单/通知配置/变更记录全落库 |
| 交付 | 主机直装、systemd、Docker 三种方式；已打 `ops-platform-deploy-1.1.0.tar.gz` 交付包（含 SRE 可靠性 40 阶段） |
| 线上 | 已发布至 WorkBuddy 托管地址（见 §1），分享码访问 |

历史快照见 `项目进度状态报告.md`（记录 M2–M7 各阶段验收细节，其中"9 模块 / 33 子菜单"为**合并前**口径，最新口径以本文和代码为准）。

### 2.3 目标与演进方向

1. **已完成**：统一门户、多租户/RBAC、告警/日志/指标/CMDB/大屏/报表/平台监控/系统管理、规则引擎、工单、数据湖、告警配置中心、月报闭环、指标与 CMDB 真实化、菜单合并、图表收拢、自动化部署包、Docker 镜像包。
2. **待决策/待演进**：
   - 接入真实 Kafka + ClickHouse 实时采集、Iceberg/Spark 湖仓落地，替换当前文件 Collector / 文件仓库（应用已做优雅降级，缺组件不影响核心功能）。
   - 月度汇报历史月份改为真实快照序列（当前仅本月为真实值，其余为基线演示序列）。
   - 月报 HTML 经 html-to-docx 固化进标准 Word/PPT 模板，形成"分析→文档化"全自动闭环。
   - 补齐日志管理、平台监控等模块的剩余演示数据。
   - 工单系统 SSO 打通；AI 助手接入真实大模型密钥（当前为离线语义分析）。

---

## 3. 功能地图（最新 14 模块 / 55 子菜单）

| 模块 | 子菜单 |
|---|---|
| 工作台 | 运维总览 |
| 健康度管理 | 健康总览 · 权重配置 |
| 任务中心 | 任务中心 · 接入工作台 |
| 告警管理 | 告警处置台 · 告警规则 · 通知与订阅 · 静默维护 · 告警分析 · 告警工单 · 告警压缩策略 · 告警智能分析 |
| 日志管理 | 日志检索 · 日志告警规则 · 日志智能分析 |
| 指标管理 | 指标探索 · 指标目录 · 指标分析 |
| CMDB 配置管理 | 配置项台账 · 模型与拓扑 · 应用地图 · 影响面分析 · 变更记录 |
| SRE 可靠性工程 | SLO 预算 · 可靠性指标 · 交付效能 · 事故与复盘 · 自动化与执行 · 燃尽告警策略 · 值班排班 · 部署与变更 |
| 监控大屏 | 态势大屏 · 大屏设计器 |
| 报表中心 | 汇总图表中心 · 月度告警 · 健康报告 · 报告快照 · 报表资产 |
| 平台监控 | 组件总览 · 调度任务 · 资源用量 · 数据流监控 · 平台日志 |
| 配置中心 | 配置管理 · 归档策略 |
| 系统管理 | 系统总览 · 用户与角色 · 权限管理 · 组织与租户 · 系统参数 · 操作审计 · 分享链接 · 在线会话 |
| 平台帮助 | 帮助与字典 |

**菜单合并约定**：合并采用"一个入口 + 页内分区（sections）"，不是删除功能。`service/iam.py` 中 `MENU` 的子菜单带 `sections` 指向被合并的旧视图；`MENU_ALIASES` 把旧地址重定向到新入口；权限校验查全量能力表 `MENU_FLAT`，避免越权。新增/调整菜单时务必同步这三处。

**汇总图表约定**：业务视图底层 builder 仍产出 `charts` 数据，但 `views.py` 的 `build()` 出口对业务模块清空 `charts`（并打 `charts_moved: true`）；报表中心 `report/charts` 通过 `/api/ext/report/charts` 聚合展示。不要在业务页面重新加柱状图/饼图。

---

## 4. 目录结构

```
aiops-sre/
├── README.md                       # 本文（接手总入口）
├── 项目进度状态报告.md              # M2–M7 阶段验收历史快照
├── 智能运维监控平台_交付说明.*      # 交付说明（docx/html）
├── 数据平台概要设计.html            # 数据平台设计材料
├── 00.团队管理/ , 01.项目记录/ , 运维大屏/   # 管理与配套资料
├── code/                           # 【开发源码】改代码只改这里
│   ├── server.py                   # HTTP 入口（ThreadingHTTPServer）
│   ├── service/                    # 后端：iam/views/api/data/db/engine/ticket/lake/notify/reporting/dataflow/cmdb/ext 等
│   ├── web/                        # 原生 SPA 前端：portal.html + app.js + 各模块 js/css/html
│   ├── db/init/01_schema.sql       # MySQL 初始化 DDL
│   ├── Dockerfile , docker-compose*.yml , run_portal.sh
│   └── data/                       # 开发态运行时数据（SQLite/数据湖/samples）
├── ops_publish/                    # 【运行目录】由 code/ 同步而来，含 data/ 与 start.sh
├── ops-deploy/                     # 【自动化部署包】install.sh / start.sh / pack.sh / Docker 全套 / 文档
│   ├── Dockerfile , docker-compose.yml , docker-compose.mysql.yml , docker-start.sh
│   ├── install.sh , pack.sh , deploy.conf.example , ops.service , VERSION
│   ├── scripts/{common,healthcheck,backup,restore}.sh
│   ├── README.md , DEPLOY_GUIDE.md
│   └── app/                        # pack.sh 生成的干净代码副本（不含运行时数据）
├── dist/                           # 交付归档：ops-platform-deploy-1.0.0.tar.gz
└── deploy.sh                       # 开发机同步 code/ → ops_publish/ 并管理本地进程
```

**两个代码目录的关系**：`code/` 是唯一源码真相；`ops_publish/` 是可运行副本（运行时数据 `data/` 不会被同步覆盖）。改完代码执行 `./deploy.sh build` 或 `./deploy.sh restart` 同步；直接改 `ops_publish/` 会在下次同步时丢失。

---

## 5. 架构与设计

### 5.1 技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 后端 | Python 3 标准库 `http.server` / `ThreadingHTTPServer` | 零第三方依赖，可离线运行；Python ≥ 3.8（本地实测 3.13.12） |
| 前端 | 原生 HTML/CSS/JS SPA | 无构建步骤；`web/portal.html` 单页入口，`app.js` 负责路由/菜单/视图渲染 |
| 持久化 | `service/db.py` Repository | SQLite 默认；MySQL 8 通过 `DATABASE_URL` 切换，仅此时动态加载 `pymysql` |
| 引擎 | `engine.py` / `ticket.py` / `lake.py` / `notify.py` / `reporting.py` | 告警求值、工单状态机、Bronze/Silver/Gold 数据湖、通知分发、月报生成 |
| 数据流 | `dataflow.py` | Kafka/ClickHouse/Iceberg 接入口；组件缺失时优雅降级，默认不走外部管道 |
| 图表 | 自绘 SVG/Canvas + `report-charts.js` | 企业绿主题、黑色标题；业务模块只出表格，汇总图统一在报表中心 |
| 容器 | `python:3.12-slim` + Compose | 非 root 用户 `ops`，命名卷持久化，`/api/health` 健康检查 |
| 托管 | 直装 / systemd / Docker / WorkBuddy 应用托管 | 四种运行形态，配置一致可互迁 |

### 5.2 请求链路

```
浏览器 portal.html
  → /api/login → /api/me（返回 menu + menu_aliases + menu_titles + 角色权限）
  → 点击菜单 → app.js openSub(module, sub)（解析别名/分区高亮）
  → GET /api/view?module=...&sub=...（后端 views.build() 取数）
  → TableView / analysis / report-charts 等契约渲染
  → 行内动作走 /api/engine/*、/api/ticket/*、/api/notify/*、/api/cmdb/* 等
```

### 5.3 关键设计

- **多租户**：三租户 `hq`（总部 65 套）/ `prov-a`（省分 15 套）/ `ext-b`（外部 8 套），会话 Cookie + 租户切换 `/api/tenant/switch`，数据按 tenant 过滤。
- **RBAC**：`PBKDF2` 口令哈希 + 会话 Cookie；权限字符串（如 `alert:*`、`sys:view`），菜单渲染与 API 双重拦截；`dev_zhang` 访问系统管理返回 403 为预期行为。
- **确定性数据底座**：种子化 RNG + 统一 `sysState` 派生跨模块数据，重启后数据一致；IP/拓扑/SLA 由系统名确定性生成。
- **视图契约 `TableView`**：`{summary, columns, rows, charts, actions, tables, type, insights, formulas, scope, generated}`；前端不识别 `type` 时自动回退通用渲染。
- **安全**：分享链接令牌鉴权 + 过期/吊销；操作审计落库；AI 密钥写在配置中心而非代码/部署包。

---

## 6. 环境与依赖

### 6.1 本地环境（当前开发机实测）

| 项 | 值 |
|---|---|
| 系统 | macOS (darwin) |
| Python | 3.13.12（后端要求 ≥ 3.8） |
| Node.js | v22.22.2（**仅前端工具/验证用，运行平台不需要**） |
| rsync / curl / tar | 已具备（部署脚本使用；无 rsync 时部分脚本退化 cp） |
| Docker CLI | 有，但本机 daemon 未启动，无法真实 build/run；配置已通过 `docker compose config` 校验 |
| Git | 已安装，可访问 GitHub（远端 HEAD 已探测到提交） |

### 6.2 目标环境（生产/ECS）

| 项 | 要求 |
|---|---|
| OS | Linux（CentOS/RHEL/Ubuntu/麒麟/UOS 等），macOS 亦可开发调试 |
| Python | ≥ 3.8，标准库即可；MySQL 后端需 `pymysql` |
| 数据库 | SQLite（默认，零依赖）或 MySQL 8.0（需数据库已存在/有建库权限） |
| 工具 | `curl`、`tar`；`rsync` 可选 |
| 端口 | 默认 8080，可用 `PORT` / `HOST_PORT` 修改；HTTPS/域名由外部 Nginx 负责 |
| 默认安装路径 | `/opt/ops-platform`（ECS 上未显式改过时即此路径） |

### 6.3 配置变量

| 变量 | 默认值 | 作用 |
|---|---|---|
| `PORT` | `8080` | 服务监听端口（`server.py` / `start.sh` / `install.sh`） |
| `DATABASE_URL` | 未设置 → `sqlite:///data/ops.db` | 数据库后端；MySQL 示例 `mysql://root:pwd@127.0.0.1:3306/ops` |
| `OPS_ADMIN_PASSWORD` | `Admin@123` | 覆盖 `admin` 初始口令，**仅在库里无用户时生效** |
| `HOST_PORT` | `8080` | Docker 对外映射端口（容器内固定 8080） |
| `INSTALL_DIR` | `/opt/ops-platform` | 主机直装根目录 |
| `ENABLE_SYSTEMD` | `auto` | `auto/yes/no`，是否注册 systemd 单元 |
| `RUN_USER` | `root` | systemd 运行用户 |

配置样例：`ops-deploy/deploy.conf.example`（主机直装）、`ops-deploy/ops.env.example`（Docker）。

---

## 7. 开发指南

### 7.1 本地开发启动

```bash
cd /Users/loganyang/project_idea/aiops-sre

# 方式 A：一键启动当前运行目录（推荐，自动探测目录、加载 .env、健康检查）
cd ops_publish && ./start.sh
# 其它：./start.sh --status | --stop | --port 9090 | --dir <目录>

# 方式 B：从源码同步后启动（开发迭代）
cd .. && ./deploy.sh restart --port 8080
# 其它：./deploy.sh build | start | stop | status | logs [N]

# 方式 C：纯源码直跑（cwd 决定 data/ 位置）
cd code && python3 server.py
```

启动后访问 `http://localhost:8080/`。健康探测（注意绕过本机代理）：
`env -u http_proxy -u https_proxy curl -s http://localhost:8080/api/health` → `{"status":"ok"}`。

### 7.2 常见开发任务

| 任务 | 改动位置 | 注意事项 |
|---|---|---|
| 新增菜单/子菜单 | `service/iam.py` 的 `MENU`、权限表、`MENU_ALIASES` | 同步 `MENU_FLAT` 与角色能力；合并入口要写 `sections` |
| 新增视图 | `service/views.py` 增加 `v_<module>_<sub>`，返回 `TableView` | 在 `build()` 注册；业务页不要返回 `charts` |
| 新增 API | `service/api.py` 或 `service/ext.py` | 沿用 `/api/...` 前缀；写权限校验；`ext.py` 为扩展接口 |
| 改前端交互 | `web/app.js`、`web/*-{css,js,html}` | 改完执行 `./deploy.sh build` 同步到 `ops_publish/` |
| 改数据库结构 | `service/db.py` 的 SQLite/MySQL DDL + `db/init/01_schema.sql` | 保持双后端一致；用 `CREATE TABLE IF NOT EXISTS` 保证向后兼容 |
| 改告警逻辑 | `service/engine.py` / `notify.py` | 规则求值周期 20s；静默维护会真实抑制告警 |
| 改月报 | `service/reporting.py` | 导出接口 `/api/report/monthly/export`，企业绿主题 |

**发布前必做**：删除 `ops_publish/**/__pycache__`（pyc 中含 `pymysql` 字面量会触发托管沙箱拦截）。

---

### 7.3 SRE 五阶段增量

在 **SRE 可靠性工程 → SLO 预算 → 服务可靠性工作台** 登记服务、查询预算、处置事故并回查诊断。发布事件与失败结果通过接口接入。见 [五阶段开发计划](docs/sre-five-stage-plan.md) 与 [SRE 接入手册](docs/sre-integration.md)。

## 8. 测试与验收

### 8.1 测试资产现状

仓库现有 `code/tests/test_sre_pilot.py`（unittest，含 SRE 数据质量及持久化事故、发布与诊断流程）与 `.github/workflows/test.yml`（push/PR 自动跑测试 + compileall）。其余模块仍以"脚本化遍历 + 手工端到端验收"为主，建议逐步补充回归测试。

### 8.2 可复现的检查命令

```bash
# 1) Python 语法与已有单元测试
python3 -m compileall -q code/service code/server.py
cd code && python3 -m unittest discover -s tests -v && cd ..

# 2) 视图遍历（所有 /api/view 组合应无异常）
#    在本地服务起来后，用 /api/me 的 menu 逐个访问 /api/view?module=..&sub=..

# 3) 核心接口
curl -s http://localhost:8080/api/health
curl -s http://localhost:8080/api/me
curl -s 'http://localhost:8080/api/view?module=report&sub=charts'
curl -s 'http://localhost:8080/api/ext/report/charts'
curl -s 'http://localhost:8080/api/report/monthly'

# 4) 前端语法（有 Node 时）
node --check web/app.js && node --check web/report-charts.js

# 5) 部署包脚本
bash -n ops-deploy/install.sh ops-deploy/start.sh ops-deploy/docker-start.sh ops-deploy/pack.sh

# 6) Compose 配置（daemon 未启动也能校验）
cd ops-deploy && docker compose -f docker-compose.yml config >/dev/null \
  && docker compose -f docker-compose.yml -f docker-compose.mysql.yml config >/dev/null
```

### 8.3 历史验收结论（已通过）

- 视图遍历 100 个组合 0 异常；业务模块 0 残留汇总图表；4 类角色无越权。
- 前端 jsdom 33 项断言通过；菜单别名重定向/分区高亮正常。
- 租户隔离 65/15/8；总部指标精确 6,157；CMDB 65 套系统指标数全部非零。
- 规则引擎、工单流转、静默抑制（活跃告警 169→0→169）、通知分发、月报导出、持久化跨重启均实测通过。
- 部署包 `install → health → 口令注入 → backup → restore → upgrade(幂等) → uninstall` 全流程通过；交付态解包安装通过。
- `docker compose config`（基础 + MySQL 叠加）通过；本机 daemon 未启动，未做真实 build/run。

### 8.4 上线前验收清单（建议逐项打勾）

- [ ] `admin` 口令已通过 `OPS_ADMIN_PASSWORD` 覆盖，且首登后已改密
- [ ] `/api/health` 200；首页与 14 个模块均可打开
- [ ] 4 类角色菜单与 403 行为符合预期；租户切换数据隔离正确
- [ ] 报表中心 6 组图表可见，CSV 导出可用；业务页无汇总图表
- [ ] 告警规则启停/建单/工单流转/静默抑制闭环有效
- [ ] 月度告警报告数据与真实告警/工单一致，HTML 导出可打印
- [ ] 备份可恢复；升级后 `data/` 与 `.env` 未被覆盖
- [ ] 线上链接带 sharecode 可访问 API；`__pycache__` 已清理

---

## 9. 使用指南

### 9.1 登录与账号

| 角色 | 用户名 | 初始口令 | 可见范围 |
|---|---|---|---|
| 超级管理员 | `admin` | `Admin@123`（可被 `OPS_ADMIN_PASSWORD` 覆盖） | 全部模块，可切全部租户 |
| 租户管理员 | `ops_admin` | `OpsAdmin@123` | 总部租户内全部模块 |
| 数据开发 | `dev_zhang` | `Dev@123` | 无系统管理，访问返回 403 |
| 运维值班员 | `operator_li` | `Ops@123` | 受限值守子集 |
| 只读访客 | `viewer_wang` | `View@123` | 最小只读集 |

> 生产环境务必改掉全部默认口令。

### 9.2 常用操作路径

| 目标 | 操作 |
|---|---|
| 看整体态势 | 工作台 → 运维总览；监控大屏 → 态势大屏 |
| 处理告警 | 告警管理 → 告警处置台；行内"建单"→ 告警工单流转 |
| 配告警规则/通知 | 告警规则（表单化增删改启停）→ 通知与订阅（渠道+接收人+级别）→ 静默维护 |
| 查日志 | 日志管理 → 日志检索 / 日志智能分析 |
| 查指标 | 指标管理 → 指标探索 / 指标目录 / 指标分析 |
| 看资产与拓扑 | CMDB 配置管理 → 配置项台账 / 模型与拓扑 / 应用地图 / 影响面分析 |
| 做月度汇报 | 报表中心 → 月度告警 → 点"导出月度告警汇报"得到自包含 HTML（可打印/转 Word/PDF） |
| 看所有汇总图表 | 报表中心 → 汇总图表中心（6 组 24 张，按主题/类型/关键字筛选，可展开明细、导出 CSV） |
| 分享只读视图 | 系统管理 → 分享链接，或顶栏"分享"按钮生成令牌链接 |
| 查平台自身状态 | 平台监控 → 组件总览 / 调度任务 / 资源用量 / 数据流监控 / 平台日志 |

### 9.3 线上演示环境

- 地址：https://ops-monitor-platform.app.workbuddy.host/?sharecode=L3SKLFBDOB
- 注意：API 请求必须带 `?sharecode=L3SKLFBDOB`；线上 AI 助手为离线语义分析，未配置大模型密钥。

---

## 10. 构建与发布

### 10.1 生成交付包

```bash
cd ops-deploy && ./pack.sh
# 产出 ../dist/ops-platform-deploy-1.1.0.tar.gz
# pack.sh 把 ../code 干净复制进 app/（剔除 data/、__pycache__、容器文件等）
```

### 10.2 发布到 WorkBuddy 托管（当前线上方式）

1. 在 `code/` 完成开发与验收；`./deploy.sh build` 同步到 `ops_publish/`。
2. 清理 `ops_publish/**/__pycache__` 与 pyc。
3. 把 `ops_publish/` 的代码同步到 WorkBuddy 应用发布目录 `/Users/loganyang/WorkBuddy/AI员工/ops_publish/`（按 deploy.sh 排除规则排除 `data/`、`logs/`、`start.sh`、容器文件，保留 `.wbapp_*.genie` 平台标记）。
4. 在 WorkBuddy 桌面应用打开「智能运维监控平台」，点「发布」动作；链接沿用 `https://ops-monitor-platform.app.workbuddy.host/?sharecode=L3SKLFBDOB`。
5. 线上复验：带 sharecode 访问首页与 `/api/me`、`/api/view?module=report&sub=charts`、`/api/health`。

### 10.3 发布到自己的服务器/容器

见下一节。

---

## 11. 部署与运维

### 11.1 方式 A：主机直装（默认）

```bash
tar -xzf dist/ops-platform-deploy-1.1.0.tar.gz
cd ops-platform-deploy-*/ops-deploy
cp deploy.conf.example deploy.conf && vi deploy.conf
sudo ./install.sh install --config deploy.conf
# 或：sudo ./install.sh install PORT=8080 OPS_ADMIN_PASSWORD='New@123'
```

安装后：`/opt/ops-platform/app/` 为代码，`data/`/`logs/` 为运行时目录，`.env` 为配置。

### 11.2 方式 B：systemd

`ENABLE_SYSTEMD=yes`（或 `auto` 且 root）会注册 `/etc/systemd/system/ops-platform.service`：

```bash
systemctl status ops-platform
journalctl -u ops-platform -f
systemctl restart ops-platform
```

### 11.3 方式 C：容器化一键镜像包

```bash
cd ops-deploy
./docker-start.sh                 # 默认 SQLite，访问 http://localhost:8080/
./docker-start.sh --mysql         # 叠加 MySQL 8（utf8mb4，自动建表）
./docker-start.sh --port 9090     # 指定宿主机端口
./docker-start.sh --logs          # 跟踪日志
./docker-start.sh --down          # 停止并移除容器（数据卷保留）
```

镜像基于 `python:3.12-slim`，非 root 用户运行，数据卷 `ops_data`/`ops_logs`/`mysql_data` 持久化；健康检查复用 `/api/health`。高级数据流组件（Kafka/ClickHouse/Iceberg）未纳入默认镜像，代码里另有 `code/docker-compose.dataflow.yml` 可参考扩展。

### 11.4 免安装一键拉起

`ops-deploy/start.sh` 可脱离 `install.sh` 直接拉起：自动探测应用目录（脚本目录/当前目录/相邻 `app`、`code`、`ops_publish`/`INSTALL_DIR`），加载 `.env` 并等待健康检查；已注册 systemd 时自动委派 `systemctl`。

### 11.5 日常运维

```bash
cd ops-deploy
./install.sh start | stop | restart | status | logs [N]
./install.sh upgrade --src /path/to/new/app      # 自动备份，保留 data/ 与 .env
./install.sh backup  --out /data/backups
./install.sh restore /data/backups/ops-backup-*.tar.gz   # --no-start 仅恢复
./install.sh uninstall [--yes]
./install.sh version | check
```

- 日志：`$INSTALL_DIR/logs/server.log`；systemd 用 `journalctl -u ops-platform`。
- 升级只替换代码，不碰 `data/` 与 `.env`；新增表由 `Repo` 幂等补齐。
- 忘记 admin 口令：停服 → 删除 `app/data/ops.db` → 重启重新播种（生产请用备份恢复替代，不要直接删库）。
- 本机代理导致 curl 探测 502 时，使用 `curl --noproxy '*'` 或 `env -u http_proxy -u https_proxy curl ...`。

---

## 12. 配置参考

| 配置文件 | 用途 |
|---|---|
| `ops-deploy/deploy.conf.example` | 主机直装样例（INSTALL_DIR/PORT/DB_TYPE/DATABASE_URL/OPS_ADMIN_PASSWORD/ENABLE_SYSTEMD/RUN_USER） |
| `ops-deploy/ops.env.example` | Docker 运行样例（HOST_PORT/DATABASE_URL/OPS_ADMIN_PASSWORD 等） |
| `$INSTALL_DIR/.env` | 实际运行配置，由 install.sh 写入；备份会包含它 |
| `$INSTALL_DIR/.ops.pid` / `.ops.port` | 运行态 PID 与端口 |
| `code/db/init/01_schema.sql` | MySQL 8 初始化 DDL（8 张表） |
| `code/web/api-docs.html` | 平台内 API 文档页 |

默认 SQLite 库位于应用 `data/ops.db`（cwd 决定路径；容器内为 `/app/data/ops.db`）。数据湖与样例在 `data/lake/`、`data/samples/`。

---

## 13. 已知限制与排错

| 现象/限制 | 说明与处理 |
|---|---|
| 部分模块仍是演示数据 | 日志检索/采集/分析/归档、平台监控五视图等仍有占位数据；见 §2.3 演进项 |
| 月报历史月份为基线序列 | 仅本月真实，其余为演示序列；接真实快照后再替换 |
| AI 助手离线语义分析 | 未配置大模型密钥；密钥应写入配置中心，不进代码/部署包 |
| 外部数据流组件缺失 | Kafka/ClickHouse/Iceberg 优雅降级，核心功能不受影响 |
| 线上 API 403 | 必须带 `?sharecode=L3SKLFBDOB` |
| 本地 curl 健康检查 502 | 出网代理导致，`--noproxy '*'` 绕过 |
| Docker daemon 未启动 | 本机只能校验配置；ECS/服务器上执行 `./docker-start.sh` 即可真实构建 |
| 旧链接打不开 | 菜单合并后旧地址有别名重定向；若新模块未配置别名，检查 `MENU_ALIASES` |
| 启动超时 | 查 `logs/server.log` 或 `journalctl`；确认端口未被占用 |

---

## 14. 接手者清单

按此顺序可在最短时间内接住项目：

1. **拿到代码**：`git clone https://github.com/falongYang/aiops-sre.git`，把本地副本文件复制进克隆目录（当前副本无 `.git`）。
2. **本地跑起来**：`cd ops_publish && ./start.sh`，用 `admin` 登录，按 §9 走一遍主要菜单。
3. **读三份文档**：本文 → `项目进度状态报告.md` → `ops-deploy/DEPLOY_GUIDE.md`。
4. **改一处代码走通闭环**：例如改某个 `web/*.js`，`./deploy.sh build` 后刷新页面确认生效。
5. **跑一遍验收**：按 §8.2 命令 + §8.4 清单。
6. **打交付包并部署**：`ops-deploy/pack.sh` → 目标机 `install.sh install` 或 `docker-start.sh`。
7. **接 Git 协作**：建立分支策略（建议 `main` 保护 + feature 分支），把本文列为 PR 必读。
8. **补自动化测试**：优先给视图遍历、RBAC、菜单别名、月报导出加回归测试。

---

## 15. 术语表

| 术语 | 含义 |
|---|---|
| `sysState` | 统一系统状态数据源，派生健康度/告警/指标等跨模块数据 |
| `TableView` | 后端视图统一返回契约（summary/columns/rows/charts/actions/tables 等） |
| Medallion | Bronze/Silver/Gold 分层数据湖，本项目用本地文件仓库实现，接口兼容 Iceberg |
| 租户 | hq（总部）/ prov-a（省分）/ ext-b（外部）三套数据隔离空间 |
| 静默维护 | 按全局/部门/系统 + 级别 + 时间窗抑制告警，引擎真实生效 |
| 分享链接 | 令牌鉴权的免登录只读视图链接，可过期/吊销 |
| sharecode | WorkBuddy 托管访问码，API 必须携带 |

---

## 16. 文档索引

- 本文：`README.md`
- 阶段验收：`项目进度状态报告.md`
- 交付说明：`智能运维监控平台_交付说明.docx` / `.html`
- 设计材料：`数据平台概要设计.html`
- 部署包说明：`ops-deploy/README.md`
- 部署运维指南：`ops-deploy/DEPLOY_GUIDE.md`
- 平台内 API 文档：`code/web/api-docs.html`
- 项目记忆：`.workbuddy/memory/YYYY-MM-DD.md`（按日期记录开发决策与验证结论）
