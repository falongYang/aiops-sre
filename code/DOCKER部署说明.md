# 智能运维监控平台 · Docker 部署说明

> 将平台及所需环境资源（MySQL 8 持久化、phpMyAdmin 运维控制台）全部容器化。
> 平台自身仅依赖 Python 标准库（MySQL 后端可选装对应驱动），可完全离线构建与运行。

## 一、环境资源清单（容器内）

| 服务 | 镜像 | 端口 | 说明 |
|---|---|---|---|
| ops-platform | 本地构建（python:3.12-slim） | 8080 | 统一门户 / 9 大模块 / 引擎 / 工单 / 湖仓 |
| ops-mysql | mysql:8.0 | 3306 | 持久化后端：租户/用户/角色/会话/规则/工单/审计/湖仓 Gold |
| ops-phpmyadmin | phpmyadmin:latest | 8081 | 数据库可视运维（可选） |

持久化卷：`mysql_data`（业务库）、`lake_data`（Medallion 湖仓文件）。

## 二、快速启动

```bash
cd code
./run_portal.sh docker        # 等价于 docker compose up -d --build
```

启动后访问：
- 平台门户： http://localhost:8080/
- 数据库控制台： http://localhost:8081/ （账号 root / ops123456）

停止：
```bash
./run_portal.sh stop          # docker compose down
```

## 三、持久化后端说明

平台通过环境变量 `DATABASE_URL` 选择后端，双后端代码复用同一套 Repository：

- `mysql://root:ops123456@mysql:3306/ops` —— **Docker 默认**，数据落入 MySQL。
- `sqlite:///data/ops.db` —— 离线/单机回退，零依赖。

表结构由 `db/init/01_schema.sql` 在 MySQL 首次启动时自动创建；应用启动时还会以
`IF NOT EXISTS` 幂等校验，二者可共存。

身份（用户/租户/角色）、会话、操作审计、告警规则、工单、湖仓 Gold KPI 均落库，
服务重启后数据不丢失。

## 四、本地无 Docker 时的运行方式

本机若未安装 Docker，可直接用 SQLite 后端本地运行（功能完全一致）：

```bash
cd code
python3 server.py            # 或 ./run_portal.sh
```

## 五、演示账号

`admin / Admin@123`（超管）· `post_admin / PostAdmin@123`（租户管理员）·
`dev_zhang / Dev@123`（数据开发）· `operator_li / Ops@123`（运维）·
`viewer_wang / View@123`（只读）

## 六、常见运维

- 查看平台日志： `docker compose logs -f ops`
- 重置数据库： `docker compose down -v` （删除卷后重建）
- 仅改代码不重建镜像： `docker compose up -d --build ops`
- 数据库备份： `docker exec ops-mysql mysqldump -uroot -pops123456 ops > ops_$(date +%F).sql`
