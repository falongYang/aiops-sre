# 数据集成层 · 可运行脚手架（Go）

数据平台整合项目 —— 数据集成层（`code/integration`）的可运行脚手架。纯标准库实现，离线 `go build` 通过，不引入任何外部依赖。

## 与详细设计的对应点

| 详细设计章节 | 本脚手架落点 |
|---|---|
| 4.1 连接器抽象 | `internal/connector/connector.go`：`Reader`/`Writer` 接口（Open/Read/Watermark/Close 与 Open/Write/Commit/Close），与文档接口一一对应；`Job` 结构体含 `mode`(offline/incremental/realtime)、`schedule`、`source`、`sink`、`offset` 位点。 |
| 4.2 同步作业模型 | `Job` + `internal/engine/engine.go` 运行器：首跑全量、按位点续传并自动合并（全增量一体）。 |
| 4.3 自动 Schema 发现 | `internal/connector/schema.go`：`InferSchema` 从样本推断字段类型，模拟 Glue Crawler，结果随批次写入 Bronze 元数据。 |
| 4.4 本地代理混合接入 | `internal/connector/proxy.go`：`ProxyReader` 封装任意 Reader，打标“经本地代理中转”（SHIR 式出站加密语义）；`Job.ViaLocalAgent` 标记。 |
| 4.5 可靠性 | 断点续传：`checkpoint.go`（offset 持久化本地文件）；失败指数退避重试：`retry.go`（WithRetry）；脏数据隔离：`reliability/quarantine.go`（落入 quarantine 区）。 |
| 5.0/5.1 Bronze 层 | `internal/sinks/bronze.go`：按 `source_system/日期` 分区写 JSONL，模拟对象存储 + Iceberg 分区策略，保留原始 payload。 |

## 目录结构

```
code/integration/
├── go.mod
├── README.md
├── cmd/integrate/main.go        # 端到端演示入口
└── internal/
    ├── connector/               # 抽象层：接口/作业/注册表/重试/位点/代理/Schema
    ├── sources/                 # 示例源：kafka.go(进程内channel)、mysql.go(struct占位)
    ├── sinks/                   # 示例目标：bronze.go(本地文件模拟对象存储)
    ├── reliability/             # 脏数据隔离 quarantine
    └── engine/                  # 端到端运行器
```

## 构建与运行

```bash
cd code/integration
go build ./...                 # 离线构建，零外部依赖
go run ./cmd/integrate         # 跑通 读取 -> 校验/隔离 -> 写 Bronze
```

演示覆盖三类用例：Kafka 实时增量、MySQL 离线全量（经本地代理 + 脏数据隔离）、失败指数退避重试。

## 如何新增连接器插件

1. 实现 `connector.Reader`（源）或 `connector.Writer`（目标）接口。
2. 在 `init()` 或启动时调用 `connector.RegisterSource("name", factory)` / `connector.RegisterSink(...)`。
3. 在 `Job.SourceConfig`/`SinkConfig` 中以键值对传入连接参数；引擎无需改动。

示例（Kafka 真实客户端、MySQL 的 `database/sql`、对象存储 SDK）只需替换 `internal/sources`、`internal/sinks` 内的模拟实现，接口契约保持不变，即可平滑接入真实数据源。

## 65 套系统接入的落点

- **已 63 套**：通过常规连接器（Kafka/MySQL/对象存储等）直连或 VPC/专线接入，统一落 Bronze（见 `bronze.go` 的分区落地）。
- **剩余 2 套（P0）**：无法直连的 legacy / 国产化系统，经**本地代理**（`ProxyReader`，部署于本地/IDC 网络、出站加密）接入，在 `Job.ViaLocalAgent=true` 下统一落 Bronze，与既有 63 套走同一集成与校验/隔离链路，治理层对 65 套一视同仁。
- 接入即落目录（Schema 自动发现）、产出即注册资产，契合“治理内建”原则；Bronze 统一入口禁止旁路，保证 Medallion 分层不被绕过。
