# 数据服务层 · API 网关脚手架（code/service）

后端协同小组（E010）交付。对应《数据平台详细设计 v1.0》**第 8 节 数据服务层**。
纯 Go 标准库，无外部依赖，`go build` 即可构建；离线可运行。

## 构建与运行

> 顶层 `code/go.mod` 为单模块 `github.com/dataplatform/scaffold`，Service 与 Storage 同模块，便于对接 Gold 表。

```bash
cd code
go build -o bin/service ./service      # 构建
./bin/service                          # 启动（默认 :8080）
# 或一键： make -C ../ops run    （见 code/ops）
```

环境变量（均为占位、可缺省）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` | `8080` | 监听端口 |
| `API_TOKENS` | `demo-token` | 合法 Bearer Token（逗号分隔） |
| `API_KEYS` | `demo-key` | 合法 apikey（逗号分隔） |
| `RATE_PER_SEC` | `20` | 单 IP 限流速率 |
| `RATE_BURST` | `40` | 限流桶容量 |
| `CACHE_TTL_SECONDS` | `30` | GET 缓存加速 TTL |
| `GOLD_SOURCE` | `memory` | Gold 数据源：`memory` 内存桩 ｜ `file:/path/gold_alert_top10.json` 实时通道 Gold 输出（端到端集成用） |
| `PERIOD` | `2026-10` | 默认统计周期，透传至 Repository |

## 接口契约

| 方法 | 路径 | 说明 | 设计对应 |
|---|---|---|---|
| GET | `/api/v1/metrics/alert_top10?dimension=system&period=2026-10&top=10` | 告警 TOP10（默认 10） | 8.2 / 9.2 指标查询 API |
| GET | `/api/v1/metrics/dept_health?period=2026-10` | 部门健康度（大屏卡片） | 7.1 五维健康分 |
| POST | `/api/v1/push` | 数据推送占位（大屏/告警/业务） | 8.3 数据推送 |
| GET | `/health` `/healthz` | 存活/就绪探针（免鉴权） | 10 可观测 |

快速验证：

```bash
curl 'http://localhost:8080/api/v1/metrics/alert_top10?apikey=demo-key'
curl -H 'Authorization: Bearer demo-token' 'http://localhost:8080/api/v1/metrics/dept_health'
curl -X POST 'http://localhost:8080/api/v1/push?apikey=demo-key' \
  -d '{"target":"dashboard","channel":"webhook","payload":{"top10":true}}'
```

鉴权失败返回 `401`；超限返回 `429`；命中缓存响应头带 `X-Cache: HIT`。

## 与详细设计 8.x 的对应

- **8.1 API 网关**：`gateway.go` 实现 `authMiddleware`（Token/密钥占位）、`rateLimiter`（令牌桶限流）、`responseCache`（缓存加速占位）。三者以中间件链组合，生产可替换为 APISIX/Kong（3.3 技术栈选型）。
- **8.2 指标/语义层**：`handlers.go` 的 `alertTop10` 固化口径（metric=alert_count、维度=system、周期=period），保证大屏/告警/自助分析同源（杜绝报表漂移，6.3 节）。
- **8.3 数据推送**：`push` 为占位端点，演示将 TOP10 日报推送至大屏/告警中心/业务系统（真实落地接 Kafka/Webhook）。
- **9.3 数据模型 / 5 节 Gold**：数据来自 `../storage`（Gold 层内存桩），表结构 `gold.alert_top10`、`gold.dept_health` 与 DDL 口径一致。后续将 `storage.NewMemoryRepository()` 替换为 `NewIcebergRepository()` 即可对接真实 Iceberg Gold 表，Service 业务代码零改动。

## 模块结构

```
code/service/
  main.go       入口：装配仓储、路由、网关中间件链、服务启动
  gateway.go    鉴权 / 限流 / 缓存加速 中间件（8.1）
  handlers.go   指标查询、部门健康度、推送、探针（8.2/8.3）
  util.go       统一响应信封与工具函数
  README.md     本文件
code/storage/
  gold.go       Gold 层数据模型与 Repository 接口（内存实现，对接 5/9.3 节）
```
