# 实时通道骨架（WP-03 / 角色 E009）

> 对应《数据平台概要设计》《详细设计 v1.0》中的**实时通道**：`Kafka → Flink → Gold（秒级告警）`。
> 本骨架用**进程内总线（queue）模拟 Kafka**、**纯 Python 算子模拟 Flink**，零第三方依赖，可离线跑通一次聚合。

---

## 1. 实时 vs 批的分工

平台对“时效”诉求分两档，二者共用同一套 Medallion 分层与集成层：

| 通道 | 链路 | 时效 | 落点 | 典型场景 |
|---|---|---|---|---|
| **实时通道** | Kafka → Flink → Gold | **秒级** | Gold（聚合/特征） | 告警秒级、监控大屏 TOP10、异常即时推送 |
| **批通道** | 集成层 → Bronze → Silver → Gold | 分钟 / T+1 | Bronze/Silver/Gold | 全量复核、质量稽核、指标 T+1 重算、回填 |

- **实时**追求低时延、增量计算，适合“发生了什么”的即时感知；
- **批**追求完备与一致，做实时结果的复核、校正与长周期聚合（如 T+1 全量复核，避免实时侧丢窗/乱序带来的偏差）。
- 二者**最终都收敛到 Gold**，口径由指标语义层（《详细设计》6.3/9.3）统一固化，杜绝报表漂移。

---

## 2. 秒级告警如何落地

端到端落地路径（本骨架已跑通）：

```
业务系统/指标采集 → CDC → Kafka(topic: alert_raw)
        │ 扇出
        ├─[bronze-writer 组]→ Bronze（原始落盘，批通道复用）
        └─[realtime-gold 组]→ RealtimePipeline
                 ├─ WindowedAlertCounter  ：按 system 滚动窗口(默认10s)聚合告警数
                 ├─ AlertRuleEvaluator    ：窗口内某系统告警数 > 阈值(默认15) → 触发 SECOND_LEVEL_ALERT
                 └─ GoldSink             ：写 Gold，并对外暴露 latest 供大屏/TOP10 读取
```

- **“秒级”来自流式逐事件处理**：事件进入即被 `WindowedAlertCounter` 累加，窗口边界一到立即产出聚合 → `AlertRuleEvaluator` 判定 → 秒级告警写入 `gold.alerts` 并推送告警中心。
- 阈值、窗口大小均可在 `realtime_pipeline.py` 以 `--threshold / --window` 调整（对应《详细设计》10 非功能“性能/可观测”）。

---

## 3. 与集成层 Bronze 的衔接方式

衔接点正是 **Kafka Topic（alert_raw）这一共享入口**：

- 集成层（WP-01，自研 Go 集成服务）把原始告警事件写入 Bronze（Iceberg `lake.bronze.alert_raw`，不可变、追加、保留原始 JSON）；
- 实时通道订阅**同一个 Topic 的另一个消费者组**（`realtime-gold`）独立消费，**互不干扰、互不影响 offset**；
- 本骨架用 `Topic.subscribe(group)` 模拟 Kafka 多消费者组：`bronze-writer` 组落 Bronze，`realtime-gold` 组做实时聚合。二者读的是同一份原始流，保证实时与批“同源”。
- 衔接产物：`bronze_alert_raw.jsonl`（原始）+ `gold_alert_top10.json`（聚合），可对照复核。

> 真实生产：集成层写 Bronze 与 Flink 读 alert_raw 可并行；Bronze 同时是批通道的“重放/补数”来源，实时侧若需回灌，直接从 Bronze 读即可。

---

## 4. Flink 生产化时的替换点

本骨架是“可离线跑通的最小拓扑”，以下位置按生产替换、接口保持不变：

| 骨架组件 | 生产替换 | 保持不变 |
|---|---|---|
| `core/bus.py` 的 `Topic/Consumer` | 真实 Kafka 客户端（`kafka-python` / `confluent-kafka`） | `publish() / poll() / subscribe()` 接口 |
| `core/operators.WindowedAlertCounter` | Flink `KeyedProcessFunction` + 事件时间窗口 + **Watermark**（处理乱序/迟到） | 聚合口径（按 system 计数、severity 分布） |
| `core/operators.AlertRuleEvaluator` | Flink `ProcessFunction` / CEP，或下沉到告警规则引擎 | 阈值规则语义 |
| `sinks/gold_sink.py` | Flink 流式 Sink 写 Iceberg `gold.alert_top10` | 输出结构（window_start/by_system） |
| `sinks/bronze_sink.py` | 集成服务（WP-01）写 Iceberg `bronze.alert_raw` | 原始 payload 结构 |
| `sources/mock_kafka.py` | 业务系统 CDC / Kafka Producer | Topic 名与事件 schema |

关键点：**计算引擎可替换、表格式统一为 Iceberg**（避锁定原则，《详细设计》3.3/5.2），因此本骨架的算子逻辑可平移到 Flink，存储可平移到 Iceberg，无需重构。

---

## 5. 运行方式

```bash
# 前置：Python 3.8+，无任何第三方依赖
cd code/realtime

# 重放模式（默认）：用模拟数据跑通一次聚合，确定性、可离线
python3 realtime_pipeline.py

# 流式模式：持续产生并消费，演示秒级处理
python3 realtime_pipeline.py --stream

# 可调参数
python3 realtime_pipeline.py --events 200 --duration 60 --window 15 --threshold 20
```

运行后生成：
- `bronze_alert_raw.jsonl` —— 原始告警事件（集成层衔接产物）
- `gold_alert_top10.json` —— 各窗口聚合 + 历史 + 秒级告警（供大屏/告警中心消费）

---

## 6. 文件清单

```
code/realtime/
├── README.md                  # 本文档
├── requirements.txt           # 无第三方依赖声明
├── realtime_pipeline.py       # 入口：装配总线/双消费者组，跑通 demo
├── core/
│   ├── __init__.py
│   ├── bus.py                 # 进程内总线：Topic/Consumer/Bus（模拟 Kafka）
│   ├── types.py               # 数据模型：AlertEvent / WindowAggregate
│   ├── operators.py           # 转换算子：WindowedAlertCounter + AlertRuleEvaluator
│   └── pipeline.py            # 管线编排：消费→算子→写 Gold
├── sinks/
│   ├── __init__.py
│   ├── bronze_sink.py         # Bronze 落盘（集成层衔接）
│   └── gold_sink.py           # Gold 落盘（大屏/TOP10 消费）
└── sources/
    ├── __init__.py
    └── mock_kafka.py          # Mock Kafka 生产者（replay/stream 两种模式）
```
