# 数据平台整合项目 · 层间集成契约（Integration Contract）

> 版本：v1.0 ｜ 签发：P002 项目经理 ｜ 依据：《数据平台详细设计》《数据平台工作任务分解与派工单》
> 作用：锁定各工作包（WP-01~WP-07）之间的数据接口，确保"孤立脚手架"收敛为**一条可运行的端到端流水线**。

---

## 1. 端到端数据流（一图概览）

```
[数据源] 65套系统/6,157指标
   │
   ▼ WP-01 数据集成层 (Go: connector/Job/checkpoint/retry)
[ Bronze 区 ] 原始落地
   │
   ├──────────────┬───────────────────────────────┐
   ▼              ▼                                ▼
WP-04 开发层   WP-03 实时通道                  WP-02 湖仓(Iceberg Medallion)
(DAG/转换)     (Kafka→Gold 流式聚合)           (Bronze/Silver/Gold/Platinum)
                 │                                │
                 ▼                                ▼
            [ Gold.alert_top10 ]  ◄──── 统一指标/语义层口径 ────┘
                 │
                 ▼ WP-06 数据服务层 (Go: API 网关 + Repository 接口)
            GET /api/v1/metrics/alert_top10
                 │  (统一信封 apiEnvelope)
                 ▼
            WP-06 前端大屏 (dashboard.html) / 告警中心 / 自助分析
```

**核心原则（项目经理决策）**：
- **口径单一来源**：`alert_count` 指标只在语义层（Gold + storage 包）定义一次，大屏/告警/自助分析同源消费，杜绝报表漂移。
- **Repository 解耦**：Service 只依赖 `storage.Repository` 接口；`memory` 桩 ↔ `file`(实时 Gold) ↔ `iceberg`(生产) 可零改业务代码切换。
- **治理内建**：质量门禁（WP-05）默认开启，未通过则阻断 Gold 发布（详见详细设计）。

---

## 2. Gold → 服务层 契约（关键打通点）

### 2.1 实时通道产出（`code/realtime/gold_alert_top10.json`）
由 WP-03 实时通道写入，服务层 `file` 数据源直接消费：

```json
{
  "latest": {
    "window_start": 1793283900.0,
    "window_seconds": 10.0,
    "by_system": {
      "SYS-A": { "count": 27, "severity": {"critical":10,"warning":5,"info":12} },
      "SYS-C": { "count": 4,  "severity": {"warning":2,"critical":1,"info":1} }
    }
  },
  "history": [ "..." ],
  "alerts":  [ "..." ]
}
```

**映射规则**（`storage.NewFileRepository`）：
`latest.by_system` → `[]AlertTopItem{ Dimension:"system", Name:<key>, AlertCount:<count> }`，
按 `AlertCount` 降序取 TOP N。`DeptHealthList` 在文件未携带时回退种子（生产由 `Gold.dept_health` 表提供）。

### 2.2 服务层 API 信封（`apiEnvelope`）
所有接口统一返回，前端/推送一致解析：

```json
{ "code": 0, "message": "ok", "data": <业务体>, "trace_id": "...", "generated_at": "..." }
```

| 方法 | 路径 | 业务体 `data` | 设计对应 |
|---|---|---|---|
| GET | `/api/v1/metrics/alert_top10?dimension=system&period=2026-10&top=10&apikey=demo-key` | `{metric,dimension,period,top:[{dimension,name,value,period,updated_at}],source,generated_at}` | 8.2 / 9.2 |
| GET | `/api/v1/metrics/dept_health?period=2026-10` | `{metric,period,items:[{dept,score,alert_count,healthy_pct,period}]}` | 7.1 |
| POST | `/api/v1/push` | `{accepted,target,channel,note}`（占位，生产接 Kafka/Webhook） | 8.3 |
| GET | `/health` `/healthz` | `{status,service,gold_fresh}`（免鉴权） | 10 |

前端大屏解析：`t.data.top` → 柱状图（`name`/`value`）；`d.data.items` → 部门健康度（`dept`/`score`/`alert_count`）。

### 2.3 数据源切换
| `GOLD_SOURCE` | 行为 | 用途 |
|---|---|---|
| `memory`（默认） | 内置与智能运维一致的静态示例 | 演示/单测 |
| `file:/abs/path/gold_alert_top10.json` | 从实时通道 Gold 输出加载 | 端到端集成验证 |
| （规划）`iceberg:thrift://...` | `NewIcebergRepository` 接真实 Gold 表 | 生产落地 |

---

## 3. 其他层间契约（已对齐，摘要）

- **WP-01 → Bronze**：连接器以 `Job{mode, schedule, source, sink, offset}` 描述，offset 持久化到本地文件（断点续传），脏数据隔离 `quarantine`。
- **WP-02 湖仓**：Iceberg Medallion 表（`bronze`/`silver`/`gold`/`platinum`），指标语义层 `metric_def`、质量 `quality_rule`、资产 `data_asset`、血缘 `lineage`；Gold 表 `alert_top10`/`dept_health` 的口径与上述信封一致。
- **WP-04 开发层**：DAG（Task 类型 集成/转换/质量 + 依赖边 + 调度），质量门禁节点可阻断下游（已演示 `quality_gate → API发布 skipped`）。
- **WP-05 治理层**：质量规则（非空/值域/唯一/波动/及时性）+ 五维健康分 + 门禁；资产分级；RBAC/ABAC + 字段脱敏 + 审计日志。
- **WP-07 DevOps**：CI（GitHub Actions/GitLab CI）、可观测四指标（新鲜度/质量/失败率/成本）、成本配额。

---

## 4. 统一平台运行时（M1.5 → 完整可运行平台）

为把 6 个孤立脚手架收敛为**一条端到端可运行流水线**，新增统一编排器 `code/platform.py` 与共享运行时存储 `code/.runtime/`：

```
code/.runtime/
  bronze/alerts_raw.jsonl      # WP-01 集成层落地（脏数据已隔离到 quarantine）
  silver/alerts_clean.jsonl    # WP-04 开发层清洗去重
  gold/alert_top10.json        # WP-04 聚合 + WP-05 门禁通过后发布（服务层数据源）
  gold/_candidate.json         # 门禁前候选
  gold/alert_top10_live.json   # WP-03 实时通道并行路径
  quarantine/dirty.jsonl        # WP-01 脏数据隔离
  offsets/                     # WP-01 断点续传位点
  govern/audit.jsonl           # WP-05 审计日志
```

**编排顺序（对应里程碑 M2/M3 收敛）**：
1. `stage_ingest`（WP-01）：65 套系统事件接入 → Bronze + 脏数据隔离 + 位点。
2. `stage_develop`（WP-04）：DAG 驱动 Bronze→Silver→Gold 真实转换（非桩）。
3. `stage_govern`（WP-05）：质量规则引擎 + 门禁；**通过才发布** Gold，并同源派生部门健康度。
4. `stage_realtime`（WP-03）：Kafka→Gold 秒级聚合（并行实时路径）。
5. `stage_serve`（WP-06）：Go 网关以 `GOLD_SOURCE=file:` 读 Gold，并**同源托管大屏**（`/`）。
6. `stage_verify`：9 项断言（Bronze/Silver/Gold/门禁/部门同源/服务/API/大屏）全过即“完整可运行”。

**大屏同源**：服务层在 `/` 托管 `web/dashboard.html`，大屏以相对路径 `/api/...` 拉取，规避 file:// 跨域；离线时回退静态示例。

---

## 5. 运行与验证

```bash
# 完整平台（一键）：集成→开发→治理→服务→大屏 + 自动验证
cd code/ops && ./run_platform.sh

# 仅验证（假设服务已在运行）
./run_platform.sh --verify-only

# 端到端：仅实时通道 → 服务层 → API（含缓存 HIT 验证）
./run_e2e.sh

# 单服务（内存桩）演示
./run.sh

# 可观测采集
./run.sh observe
```

**验收通过标准（完整可运行平台）**：
1. `python3 platform.py` 全流程退出码 0，验证 9/9 PASS。
2. `GET /health` 返回 `status=up`；`GET /api/v1/metrics/alert_top10` 返回 `source=gold(file:...)` 且 top 为实时聚合值。
3. `GET /` 同源返回大屏 HTML，前端自动拉取实时数据（离线回退静态示例）。
4. `go build ./service` 与 `go build ./integration` 通过；`realtime`/`governance`/`dev` Python 包可运行。
