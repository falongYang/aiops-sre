# 智能运维监控平台 · 部署与运维指南

本文覆盖从「生成交付包 → 安装 → 日常运维 → 升级/备份/卸载」的完整流程，并给出 SQLite / MySQL 两种后端与主机直装 / systemd / Docker 三种托管方式。

---

## 一、前置条件

| 项目 | 要求 |
|---|---|
| 操作系统 | Linux（CentOS/RHEL/Ubuntu/麒麟/UOS 等）；macOS 亦可开发调试 |
| Python | 3.8 及以上（仅标准库，无需 pip 安装任何包） |
| 数据库 | 默认 SQLite（零依赖）；可选 MySQL 8.0（需 `pymysql` 驱动） |
| 工具 | `curl`、`tar`；`rsync` 可选（无则自动退化为 cp） |
| 权限 | 安装到 `/opt/ops-platform` 建议用 root；也可装到任意有写权限的目录 |

> 反向代理（Nginx 暴露 80/443）与 HTTPS 由外部基础设施负责，部署包本身不绑定域名。

---

## 二、生成交付包（开发/打包机）

在开发机执行 `ops-deploy/pack.sh`，它会把 `../code` 干净复制进 `ops-deploy/app/`（剔除 `data/`、`__pycache__`、容器文件、`.genie` 等），并产出：

```
../dist/ops-platform-deploy-<版本>.tar.gz
```

将该 tar.gz 拷贝到目标服务器即可，无需携带原始代码库。

---

## 三、安装

### 1. 解包

```bash
tar -xzf ops-platform-deploy-<版本>.tar.gz
cd ops-platform-deploy-*/ops-deploy
```

### 2. 配置（可选，推荐生产环境）

复制并编辑配置样例：

```bash
cp deploy.conf.example deploy.conf
vi deploy.conf
```

关键项：

- `INSTALL_DIR`：安装根目录（默认 `/opt/ops-platform`）
- `PORT`：监听端口（默认 `8080`）
- `DB_TYPE`：`sqlite` 或 `mysql`
- `DATABASE_URL`：仅 MySQL 需要，如 `mysql://root:密码@127.0.0.1:3306/ops`
- `OPS_ADMIN_PASSWORD`：覆盖初始 `admin` 口令（**仅首次启动、无用户时生效**）
- `ENABLE_SYSTEMD`：`auto|yes|no`
- `RUN_USER`：systemd 下运行服务的系统用户（默认 root）

### 3. 执行安装

```bash
# 静默（配置文件）
sudo ./install.sh install --config deploy.conf

# 交互（按提示输入）
sudo ./install.sh install

# 单行覆盖
sudo ./install.sh install PORT=8080 OPS_ADMIN_PASSWORD='New@123'
```

安装过程会：

1. 预检 Python 版本、必要命令；若选 MySQL 则确保 `pymysql` 可用。
2. 将应用代码复制到 `$INSTALL_DIR/app`，并创建空运行时 `data/` 与 `logs/`。
3. 写入 `$INSTALL_DIR/.env`（端口、数据库、初始口令）。
4. 若选 MySQL，尝试自动建库（需 MySQL 客户端与权限，否则提示 DBA 预建）。
5. 若 `ENABLE_SYSTEMD=auto` 且为 root 且有 systemd，注册并启动 `ops-platform.service`；否则以 `nohup` 后台启动。
6. 轮询 `/api/health` 直至通过，打印访问地址与账号。

### 4. 验证

```bash
./install.sh status
./install.sh check          # 预检 + 健康检查
curl -s http://localhost:8080/api/health
```

浏览器访问 `http://<服务器IP>:8080/` 用 `admin / <口令>` 登录。

---

## 四、后端说明

### SQLite（默认，零依赖）

- 数据库文件：`$INSTALL_DIR/app/data/ops.db`
- 数据湖/样例：`$INSTALL_DIR/app/data/lake/`、`samples/`
- 表结构与初始配置、CMDB、扩展数据均在**首次启动自动建表并播种**，无需手动初始化。
- 适合单机、离线、演示、边缘节点。

### MySQL（可选）

- 在 `deploy.conf` 设置 `DB_TYPE=mysql` 与 `DATABASE_URL`。
- 应用层仍会幂等自检并建表；数据库本身需存在（安装脚本会尝试 `CREATE DATABASE IF NOT EXISTS`，失败则需 DBA 预建）。
- 需安装驱动：安装脚本会自动 `pip install pymysql`，或手动执行。
- 应用通过 `DATABASE_URL` 动态加载 `pymysql`，未配置时不引入任何第三方依赖。

---

## 五、托管方式

### A. 主机直装（默认，推荐生产）

`install.sh` 以 `nohup` 后台运行，`$INSTALL_DIR/.ops.pid` 记录进程号，`$INSTALL_DIR/logs/server.log` 记录日志。适用于无 systemd 的环境（如部分容器、macOS）。

### B. systemd（推荐 Linux 服务器）

`ENABLE_SYSTEMD=yes`（或 `auto` 且为 root）时注册 `/etc/systemd/system/ops-platform.service`：

```bash
systemctl status ops-platform
journalctl -u ops-platform -f
systemctl restart ops-platform
```

### C. Docker（一键镜像包，推荐环境隔离 / 快速分发）

部署包内置完整容器化能力，构建上下文即 `ops-deploy/` 本身，所有文件齐备：

```
ops-deploy/
├── Dockerfile                 # 生产镜像（python:3.12-slim，内置 pymysql）
├── .dockerignore
├── docker-compose.yml         # 默认 SQLite 后端，开箱即用
├── docker-compose.mysql.yml   # MySQL 后端叠加（可选）
├── docker-start.sh            # 一键：构建 + 启动（--mysql/--port/--down/--logs）
└── ops.env.example            # 运行配置样例（复制为 .env 使用）
```

**一键启动（SQLite，零依赖）：**

```bash
cd ops-deploy
./docker-start.sh                 # 构建镜像并后台启动，访问 http://localhost:8080/
./docker-start.sh --port 9090     # 指定宿主机端口
./docker-start.sh --logs          # 跟踪日志
```

**附带 MySQL 后端：**

```bash
./docker-start.sh --mysql         # 自动叠加 mysql 服务（utf8mb4 + 自动建表）
```

等价于：

```bash
docker compose -f docker-compose.yml -f docker-compose.mysql.yml up -d --build
```

**常用操作：**

```bash
docker compose ps                 # 查看容器状态
docker compose logs -f            # 跟踪日志
./docker-start.sh --down          # 停止并移除容器（数据卷 ops_data 保留）
```

**要点：**

- 应用固定监听容器内 `8080`；对外端口由 `HOST_PORT`（默认 8080）决定。
- 数据持久化在 Docker 命名卷 `ops_data` / `ops_logs` / `mysql_data`，容器重建不丢数据。
- 初始口令：`OPS_ADMIN_PASSWORD` 通过 `.env` 或环境变量注入（仅首次启动、无用户时生效）。
- 健康检查复用 `/api/health`；镜像以非 root 用户 `ops` 运行。
- 镜像与主机直装/ systemd 方式运行配置完全一致（端口、数据库、初始口令），可互相迁移。

---

## 六、升级

```bash
# 用新源码目录升级（自动先备份再替换代码，运行时数据 data/ 与配置 .env 原样保留）
sudo ./install.sh upgrade --src /path/to/new/app
```

说明：

- 升级只替换应用代码（`service/`、`web/`、`server.py`），**不会触碰 `data/`（数据库）与 `.env`**。
- 升级前自动备份到 `$INSTALL_DIR/backups/`。
- 应用向后兼容：旧数据在下次启动由 `Repo` 自动补齐新增表/列（幂等 `CREATE TABLE IF NOT EXISTS`）。

---

## 七、备份与恢复

### 备份

```bash
./install.sh backup --out /data/backups
# 产出： /data/backups/ops-backup-<时间戳>.tar.gz
```

默认在升级/备份时会先停止服务以保证一致性（SQLite 在线备份建议停机）。归档包含：

- `$INSTALL_DIR/app/data/`（SQLite 库、数据湖、样例）
- `$INSTALL_DIR/.env`（运行配置）

### 恢复

```bash
./install.sh restore /data/backups/ops-backup-<时间戳>.tar.gz
# 加 --no-start 仅恢复不启动
```

恢复会停止服务、覆盖 `data/` 与 `.env`（原有 `.env` 自动备份为 `.env.bak.<时间戳>`），再启动并做健康检查。

---

## 八、卸载

```bash
sudo ./install.sh uninstall        # 交互确认
sudo ./install.sh uninstall --yes  # 跳过确认（自动化场景）
```

会停止服务、移除 systemd 单元（若注册过）、删除 `$INSTALL_DIR`。

---

## 九、排错

| 现象 | 排查 |
|---|---|
| 启动超时 / 健康检查失败 | 查看 `$INSTALL_DIR/logs/server.log`；确认端口未被占用 |
| 端口冲突 | 修改 `deploy.conf` 的 `PORT` 或用 `PORT=新端口` 重新 `install`/`restart` |
| MySQL 连接失败 | 校验 `DATABASE_URL`、驱动（`python3 -c 'import pymysql'`）、数据库是否已建 |
| 忘记 admin 口令 | 停止服务 → 删除 `$INSTALL_DIR/app/data/ops.db` → 重新启动（将重新播种，含默认/注入口令）；生产请用备份恢复替代 |
| systemd 启动失败 | `journalctl -u ops-platform`；检查 `ops.service` 的 `WorkingDirectory`/`EnvironmentFile` 路径 |

---

## 十、安全建议

1. 生产务必设置 `OPS_ADMIN_PASSWORD`，首登后立即修改全部默认账号口令。
2. 通过反向代理（Nginx）启用 HTTPS，并限制 `/api/` 来源。
3. 数据库文件与 `.env` 仅限运维可读；备份归档同样含敏感数据，需加密留存。
4. 若启用 AI 大模型能力，密钥写在配置中心（`ai_api_key`），不在部署包内明文留存。
