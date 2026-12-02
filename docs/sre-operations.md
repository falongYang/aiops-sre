# SRE 运行与恢复指南

本指南针对 `code/` 源码和 `ops-deploy/` 部署工具；验收状态见 [验证记录](sre-delivery-verification.md)。

## 启动与采集

本地在 `code/` 目录执行 `python3 server.py`；默认监听 8080，数据库为相对当前目录的 `data/ops.db`。部署前设置独立的 `OPS_ADMIN_PASSWORD`（仅首次建用户生效），已有用户需在账号管理中更改密码。生产环境经 HTTPS 反向代理访问，并限制后端端口可达范围。

服务正常响应 `/api/health` 只证明进程存活。仍需以会话登录、登记服务、上传观测及查询状态验证业务链路。接口字段见 [接入契约](sre-integration.md)。

采集器使用独立、限定租户的账号，读取需 `ext:read`，写入需 `ext:admin`。当前写权限覆盖多种扩展操作，并非仅采集权限，应限制账号和凭据使用范围。凭据通过受限环境文件注入，禁止写进仓库、命令参数或发布包。平台的探针脚本登录后使用账号默认租户，不会自动切换到其他租户；上线前核对目标租户。

```sh
# 在已注入 OPS_SRE_USER、OPS_SRE_PASSWORD 的受限环境中运行
python3 code/sre_probe.py --platform http://127.0.0.1:8080 \
  --service checkout-prod --url https://checkout.example.com/health --latency-ms 500
```

探针每次执行只提交一次观测，持续采集需由目标环境的调度器运行。服务需预先登记。事件以租户、服务、来源、事件 ID 去重；重试应保持内容一致。重复执行探针会产生新的 ID，不代表同一请求重试。探针不会替用户补造历史数据。

通知由平台进程设置 `OPS_SRE_WEBHOOK_URL`，需 HTTPS；Docker 部署可放入受限的 `.env`，Compose 使用 `env_file` 传入。接收端按 `delivery_id` 去重；`accepted` 只代表接口接收，不代表值班员已阅读。未配置为 `unconfigured`。供应商可达性、回执和真实路由需在目标环境另行验收。

主机安装完成后，在安装根目录 `.env` 中补充通知变量，并通过同一安装实例的重启流程加载；systemd 使用该文件作为 `EnvironmentFile`。`install.sh` 的安装流程会重新生成 `.env`，默认只写端口、数据库及初始口令，因此重装前须保存自定义项，重装后核对通知配置。直接运行 `python3 server.py` 不会自动读取 `.env`，需由调用环境注入变量。环境文件须由运维保管；当前非 systemd 启动流程会将其作为 shell 配置加载。

## 打包、安装与复核

### 单次隔离 HTTP 联调

在仓库根目录执行以下一条命令，无需启动 8080 服务或提供现有账号：

```sh
PYTHONPATH=code:code/tests python3 -m unittest test_sre_integration.SREIntegrationTests.test_frontend_api_workflow -v
```

测试创建临时 SQLite、IAM 会话和 `127.0.0.1` 随机端口，使用真实 HTTP 路由与权限检查。流程为服务登记→空数据拒绝准入→健康采样→准入允许→发布事件与失败结果补录→值班查询→燃尽事故→备注→确认/恢复/关闭与复盘→多行动项及指定销项→只读诊断→月报核对，并校验无权限及跨租户拒绝。通知使用测试发送器，不向真实渠道发送。

正常结束或断言失败时，unittest 清理回调依次关闭 HTTP 服务、等待线程退出、释放端口、还原应用引用、关闭数据库并删除临时目录；无常驻后台进程。进程被强制终止时不能保证 Python 清理回调执行。本命令用于前端契约联调，不能代替浏览器点击、窄屏或键盘操作验收。

### 交付包检查

```sh
bash ops-deploy/pack.sh
mkdir -p /path/to/staging
tar -xzf dist/ops-platform-deploy-1.0.0.tar.gz -C /path/to/staging
cd /path/to/staging/ops-deploy
./install.sh install
```

归档顶层是 `ops-deploy/`，不是 `ops-platform-deploy-1.0.0/`。安装配置见 [配置样例](../ops-deploy/deploy.conf.example) 和 [部署说明](../ops-deploy/DEPLOY_GUIDE.md)。不要覆盖正在运行的源码目录来做实验；本次打包验证在临时目录执行，没有替换现有发布包。

解包后在 `ops-deploy/app/` 执行 `python3 -m unittest discover -s tests -v`，必须检查全量结果，不能只凭 HTTP 集成测试通过宣布准入闭环完成。容器构建、MySQL 和生产安装尚未由本轮验证。

## 备份、恢复与回滚

以下命令针对主机直装、默认 SQLite；在维护窗口执行，暂停采集写入并确认服务已停止。使用该安装实例配套的脚本，并显式指定安装路径，避免操作其他实例。

```sh
INSTALL_DIR=/opt/ops-platform bash ops-deploy/scripts/backup.sh --out /secure/backups
INSTALL_DIR=/opt/ops-platform bash ops-deploy/scripts/restore.sh /secure/backups/ops-backup-TIMESTAMP.tar.gz --no-start
INSTALL_DIR=/opt/ops-platform bash ops-deploy/install.sh start
```

备份含 `app/data` 及 `.env`，后者可能含凭据；备份目录仅允许运维账号访问。不要使用 `--no-stop` 对活跃 SQLite 做一致性备份。此次实际验证仅覆盖已停止的隔离实例，不覆盖脚本自动停启、systemd 或容器卷。

恢复会替换整个 `app/data`，会丢失备份之后的记录。恢复前再保存当前数据与配置，仅接受本系统产生并由运维保管的可信归档。MySQL 应使用数据库原生一致性备份与恢复；本脚本没有备份 MySQL 数据。容器卷恢复需独立方案和演练。

应用升级前保留旧交付包并备份数据；出现回归时停止服务，回退应用版本，必要时恢复对应版本数据，然后启动。旧应用与新数据结构是否兼容需先在隔离环境验证。本次改动只涉及测试和文档，可回退本次差异，无数据库迁移，也未执行线上发布，不产生云资源费用或线上停机。

恢复和发布后关注：登录及租户隔离、SLI 最近采样时间、预算负值/未知状态、事故时间线和整改项、通知失败与重复投递、执行记录的真实/模拟标识。当前 `release` 建议不能当作已实施的发布授权令牌。
