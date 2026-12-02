# 智能运维监控平台 · 代码工程（一期）

> 项目：P001 智能运维监控平台整合项目 ｜ 开工日期：2026-10-29 ｜ 依据：《详细设计文档 V2.1》
> 技术栈：SpringBoot/SpringCloud (Java) + Go (Agent) + Apache Flink + Vue3

## 工程结构

```
code/
├── sql/                    # 数据库脚本（MySQL 8.x）
│   └── V1__core_schema.sql # 14 张核心表 DDL（对应设计文档第六部分）
├── flink-jobs/             # 实时计算任务（Maven 多模块，Flink 1.17+ on K8s）
│   └── src/main/java/com/post/aiops/flink/
│       ├── MetricProcessJob.java   # 任务1：指标清洗/打标/分钟聚合（8.2）
│       ├── AlertDetectJob.java     # 任务2：告警规则检测，BroadcastState 热更新（8.3/12.4.1）
│       └── AlertDenoiseJob.java    # 任务3：告警降噪四步流水线（8.4/12.2.1）
├── agent-collector/        # 轻量采集 Agent（Go，COLLECT-04）
│   └── main.go             # 注册/采集/批量上报/断线本地缓冲
├── services/               # 微服务（SpringBoot，L2 业务应用服务层）
│   ├── cmdb-service/       # CI/拓扑/批量导入（接口规范 7.2）
│   ├── alert-service/      # 规则管理/事件/静默/通知（7.6）
│   ├── metric-service/     # 指标字典/查询/血缘（7.4）
│   ├── health-service/     # 健康度评分（12.7 公式）+ 每日落库
│   └── ai-gateway/         # L3 模型网关：多模型路由/降级/ai_audit 审计
└── frontend/               # Vue3 + ElementPlus + ECharts（L1）
    └── admin/              # PC 管理端：CMDB 管理 / 告警中心
```

## 统一约定（所有开发者必读）

1. **指标协议**：`{timestamp, metric, value, tags{ci_code, business_system, ip, env}}`（6.5）
2. **Kafka Topic**：`metrics` / `logs` / `traces` / `raw-alerts` / `standard-alerts` / `rca-tasks` / `alert-rules`
3. **Flink**：Checkpoint 60s EXACTLY_ONCE；RocksDB 状态后端；Watermark 延迟 10s；所有 Sink 幂等
4. **告警幂等**：唯一键 `sha256(ci_code + metric_key + bucket_start)`，MySQL 唯一索引双保险
5. **接口规范**：HTTPS + `/api/v1` 前缀 + Bearer Token + 统一响应 `{code, message, data}`；所有查询强制 `business_system` 过滤
6. **降级原则**：AI 能力为增强项非依赖项，模型网关不可用时告警检测走规则引擎

## 构建运行

```bash
# 数据库初始化
mysql -h <host> -u aiops -p < sql/V1__core_schema.sql

# Flink 作业
cd flink-jobs && mvn clean package && flink run target/flink-jobs-1.0.0.jar

# 采集 Agent
cd agent-collector && go build -o aiops-agent . && ./aiops-agent -server http://gateway:8080
```

## 当前状态（一期冲刺）

- [x] sql/V1__core_schema.sql
- [x] flink-jobs 三个核心 Job 骨架
- [x] agent-collector 骨架
- [ ] cmdb-service / alert-service / health-service（E005，截止 11-10 ~ 11-18）
- [ ] ai-gateway（E005，截止 11-14）
- [ ] frontend 管理端（E005，截止 11-20）
- [ ] 测试环境部署（E008，截止 11-10）
