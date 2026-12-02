# 湖仓存储与数据模型 · Schema 说明

> 数据平台整合项目｜角色 E010（后端/存储专家）｜详细设计 v1.0 对齐
> 表格式：**Apache Iceberg**（format-version=2），Spark SQL 兼容；同一 Iceberg 表由 Spark(批)/Flink(流写)/Trino(交互查) 共用，规避云锁定。

## 一、分层职责（Medallion）

| 层 | 职责 | 特征 | 分区约定 | 本项目示例 |
|---|---|---|---|---|
| **Bronze** | 原始落地（系统记录） | 不可变、追加写、保留原始格式 | `days(ingest_ts), src_system` | 原始告警/指标 |
| **Silver** | 清洗校验、标准化 | 去重、类型修正、关联口径、基础校验 | `days(ingest_ts), src_system` | 标准化告警/指标 |
| **Gold** | 业务就绪/聚合 | 维度建模、KPI、口径固化，即 API | `stat_period` | 指标日聚合、告警TOP10、部门健康度 |
| **Platinum** | 特征/高级分析 | ML 特征、预测结果 | `feature_date` | 告警预测特征 |

> 治理内建：接入即落目录、产出即注册资产、质量即规则（详细设计 7 节）。

## 二、各表字段含义

### Bronze
- **`lake.bronze.alert_raw`** 原始告警落地：`src_system` 来源系统、`payload` 原始 JSON（不可变审计依据）、`ingest_ts` 入湖时间、`batch_id` 批次（幂等）、`op_type` CDC 类型。
- **`lake.bronze.metric_raw`** 原始指标采样：`metric_code` 原始编码（待映射口径）、`raw_value` 原始数值（字符串，脏数据隔离）、`metric_time` 业务时间。

### Silver
- **`lake.silver.alert_std`** 标准化告警：`alert_id` 幂等键、`system` 规范系统名、`alert_level` P1–P4、`alert_type` 类型、`occur_ts` 发生时间、`metric_time` 关联指标时间。
- **`lake.silver.metric_std`** 标准化指标：`metric_id` 关联 `metric_def`、`metric_value` 数值、`quality_flag` OK/QUARANTINE。

### Gold
- **`lake.gold.metric_daily`** 指标日聚合：`metric_id`+`src_system`+`stat_period` 唯一，承载 6,157 指标复用。
- **`lake.gold.alert_top10`** 告警 TOP10：`dimension='system'`、`name` 系统、`alert_count`、`p1_count`、`rank_no` 排名（字段对齐 `gold.go`）。
- **`lake.gold.dept_health`** 部门健康度：`score` 综合分、`alert_count`、`healthy_pct` 健康指标占比%、五维子分（quality/compute/storage/dev/security）（字段对齐 `gold.go`）。

### Platinum
- **`lake.platinum.alert_pred_feature`** 告警预测特征：`alert_7d_avg/std`、`p1_ratio`、`metric_stab`、`label`。

### 治理与语义层（`governance`）
- **`metric_def`** 指标口径中心：`expr` 口径表达式、`grain` 粒度、`status`/`version` 生命周期。
- **`quality_rule`** 质量规则：`rule_type` 校验类型、`threshold` 阈值、`action`(BLOCK/WARN/QUARANTINE)。
- **`data_asset`** 资产与分级：`layer`、`classification`(公开/内部/敏感/机密)、`product_flag` 数据产品标记。
- **`lineage`** 血缘：`node_from/to`、`lineage_type`(TABLE/FIELD)、`job_id`。

## 三、指标口径定义示例（一次定义、处处复用）

本项目 6,157 项指标在 `governance.metric_def` **统一定义一次**，大屏、告警、自助分析通过语义层查询 API 复用同一 `expr`，杜绝报表漂移。

```sql
INSERT INTO governance.metric_def VALUES
('M-ALERT-CNT','告警数量','告警','ATOMIC',
 'SELECT COUNT(*) FROM lake.silver.alert_std WHERE system = ${system} AND CAST(occur_ts AS DATE)=${stat_date}',
 'system/day','次','E010','ACTIVE',1,CURRENT_TIMESTAMP(),CURRENT_TIMESTAMP()),
('M-DEPT-HEALTH','部门健康分','健康度','DERIVED',
 'quality_score*0.35 + compute*0.20 + storage*0.15 + dev*0.15 + security*0.15',
 'dept/day','分','E010','ACTIVE',1,CURRENT_TIMESTAMP(),CURRENT_TIMESTAMP());
```

复用方式：Gold 表（`alert_top10`/`dept_health`）由该口径经 ETL 固化；应用层调用 `/api/v1/metrics/...` 时，语义层解析 `expr` 返回一致结果。

## 四、质量规则示例

```sql
INSERT INTO governance.quality_rule VALUES
('Q-ALERT-01','lake.silver.alert_std','NOT_NULL','alert_id IS NOT NULL','0','ERROR','BLOCK','E010',true,CURRENT_TIMESTAMP()),
('Q-METRIC-01','lake.silver.metric_std','RANGE','metric_value >= 0','下限0','WARN','QUARANTINE','E010',true,CURRENT_TIMESTAMP()),
('Q-INGEST-01','lake.bronze.metric_raw','TIMELINESS','ingest_ts >= now()-interval 1 day','T+1','ERROR','WARN','E010',true,CURRENT_TIMESTAMP());
```

规则经质量门禁执行，ERROR+BLOCK 默认**阻断 Gold 发布**（详细设计 7.1）。

## 五、文件清单

| 文件 | 内容 |
|---|---|
| `01_medallion_ddl.sql` | Bronze/Silver/Gold/Platinum 全量建表，Iceberg 语法 + 分区 |
| `02_gold_examples.sql` | 告警 TOP10 / 部门健康度 的写入(INSERT OVERWRITE) 与查询示例 |
| `03_governance_ddl.sql` | `metric_def`/`quality_rule`/`data_asset`/`lineage` 治理语义层 |
| `schema.md` | 本说明文档 |

> 执行顺序建议：先 `03_governance_ddl.sql`（建库与治理表），再 `01_medallion_ddl.sql`，最后 `02_gold_examples.sql`（依赖前两者）。
