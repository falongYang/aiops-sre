# 智能运维监控平台 · 自动化部署包

把整套平台的部署与运维整合为一个**自包含、可分发**的部署包，支持一键安装、升级、备份、恢复、卸载，以及可选 systemd / Docker 托管。默认 **零第三方依赖**（Python 3.8+ 标准库 + SQLite），亦可切换 MySQL 后端。

> 适用于：将平台交付给各业务单位/运维团队，或在内网离线服务器上长期运行。

## 目录结构

```
ops-deploy/
├── install.sh            # 主程序：安装 + 全生命周期管理（主机直装 / systemd）
├── start.sh              # 一键启动脚本（自动探测目录/加载配置/健康检查）
├── pack.sh               # 生成可分发归档 dist/ops-platform-deploy-<版本>.tar.gz
├── Dockerfile            # 生产镜像（python:3.12-slim，内置 pymysql）
├── docker-compose.yml    # 容器编排（默认 SQLite 后端，开箱即用）
├── docker-compose.mysql.yml  # MySQL 后端叠加（可选）
├── docker-start.sh       # 一键容器化部署（build + up，--mysql/--port/--down）
├── .dockerignore
├── ops.env.example       # Docker 运行配置样例
├── deploy.conf.example   # 主机直装配置样例（端口/数据库/初始口令/安装路径）
├── ops.service           # systemd 单元样例
├── VERSION               # 部署包版本号
├── README.md             # 本文件
├── DEPLOY_GUIDE.md       # 详细部署与运维指南
└── scripts/
    ├── common.sh         # 公共函数
    ├── healthcheck.sh    # 健康检查
    ├── backup.sh         # 备份运行时数据 + 配置
    └── restore.sh        # 从备份恢复
```

## 快速开始

### 1. 生成交付包（开发机）

```bash
cd ops-deploy
./pack.sh
# 产出： ../dist/ops-platform-deploy-<版本>.tar.gz
```

### 2. 在目标服务器安装

```bash
tar -xzf ops-platform-deploy-<版本>.tar.gz
cd ops-platform-deploy-*/ops-deploy

# 静默安装（推荐）：编辑 deploy.conf 后
sudo ./install.sh install --config deploy.conf

# 或交互式（按提示输入端口/数据库/口令）
sudo ./install.sh install

# 或单行覆盖
sudo ./install.sh install PORT=8080 OPS_ADMIN_PASSWORD='New@123'
```

安装完成后访问 `http://<服务器IP>:8080/`，管理员 `admin / <设置的口令>`。

## 一键启动（免安装 / 快速拉起）

部署包内置 `start.sh`，可脱离 `install.sh` 直接拉起服务，自动定位应用目录、加载 `.env`、等待健康检查：

```bash
./start.sh                       # 自动探测 ./app、../code、../ops_publish 等
./start.sh --dir /opt/ops-platform   # 指定安装/源码目录
./start.sh --port 9090           # 临时覆盖端口（不改 .env）
./start.sh --status              # 查看运行状态
./start.sh --stop                # 停止服务
```

已注册 systemd 单元时，`start.sh` 会自动委派 `systemctl` 启停；其余场景以 `nohup` 后台进程方式运行，PID 写入 `.ops.pid`、端口写入 `.ops.port`。

## Docker 一键镜像包（环境隔离 / 快速分发）

部署包内置完整容器化能力，构建上下文即本目录，开箱即用：

```bash
# 一键启动（默认 SQLite，零依赖）
./docker-start.sh                 # 构建镜像并启动，访问 http://localhost:8080/

# 附带 MySQL 后端（自动叠加 mysql 服务 + 自动建表）
./docker-start.sh --mysql

# 其他
./docker-start.sh --port 9090     # 指定宿主机端口
./docker-start.sh --down          # 停止并移除容器（数据卷保留）
./docker-start.sh --logs          # 跟踪日志
```

镜像与编排文件：`Dockerfile`、`docker-compose.yml`（默认 SQLite）、`docker-compose.mysql.yml`（MySQL 叠加）、`ops.env.example`（运行配置样例）。数据持久化在 Docker 命名卷，容器重建不丢；健康检查复用 `/api/health`，镜像以非 root 用户运行。详见 [`DEPLOY_GUIDE.md`](./DEPLOY_GUIDE.md) 的「C. Docker」章节。

## 常用运维命令

```bash
./install.sh start | stop | restart | status | logs [N]   # 服务管理
./install.sh upgrade --src <新版源码目录>                  # 升级（自动备份）
./install.sh backup  --out /data/backups                  # 备份
./install.sh restore <备份.tar.gz>                        # 恢复
./install.sh uninstall                                    # 卸载
./install.sh version | check                              # 版本 / 预检+健康
```

## 默认账号

| 角色 | 用户名 | 默认口令 |
|---|---|---|
| 超级管理员 | `admin` | `Admin@123`（可用 `OPS_ADMIN_PASSWORD` 覆盖） |
| 租户管理员 | `ops_admin` | `OpsAdmin@123` |
| 数据开发 | `dev_zhang` | `Dev@123` |
| 运维值班员 | `operator_li` | `Ops@123` |
| 只读访客 | `viewer_wang` | `View@123` |

> 生产环境务必通过 `deploy.conf` 设置 `OPS_ADMIN_PASSWORD`，并在首次登录后修改口令。

详见 [`DEPLOY_GUIDE.md`](./DEPLOY_GUIDE.md)。
