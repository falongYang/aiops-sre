-- ============================================================================
-- 湖仓 Medallion 分层 DDL（Apache Iceberg · Spark SQL 兼容）
-- 项目：数据平台整合项目（智能运维统一数据底座）
-- 角色：E010 后端/存储专家       版本：详细设计 v1.0 对齐
-- 说明：
--   1. 统一对象存储底座 + 开放表格式 Iceberg（format-version=2），
--      同一张表可被 Spark(批)/Flink(流写)/Trino(交互查) 共用，规避云锁定。
--   2. 严禁旁路：所有数据必须经集成层统一写入 Bronze，再逐层精炼。
--   3. 分区约定：
--        Bronze/Silver  => days(ingest_ts) + src_system（对齐详细设计 5.1）
--        Gold           => stat_period（周期串，如 '2026-10' / '2026-10-29'）
--        Platinum       => feature_date
-- ============================================================================

-- 库（在 Iceberg Catalog 下建库；默认 catalog 名 lake / governance）
CREATE DATABASE IF NOT EXISTS lake;
CREATE DATABASE IF NOT EXISTS governance;

-- ----------------------------------------------------------------------------
-- Bronze：原始落地（系统记录）。不可变、追加写、保留原始格式；脏数据落 quarantine。
-- ----------------------------------------------------------------------------

-- 原始告警事件（对齐详细设计 5.1 示例）
CREATE TABLE lake.bronze.alert_raw (
  src_system   STRING     COMMENT '来源系统编码',
  payload      STRING     COMMENT '原始报文，保留 JSON 原文（不可变、审计依据）',
  ingest_ts    TIMESTAMP  COMMENT '入湖时间戳',
  batch_id     STRING     COMMENT '接入批次号（断点续传/幂等）',
  op_type      STRING     COMMENT '操作类型 I/U/D（CDC 场景）'
)
USING iceberg
PARTITIONED BY (days(ingest_ts), src_system)
TBLPROPERTIES (
  'format-version' = '2',
  'write.target-file-size-bytes' = '536870912',
  'write.parquet.compression-codec' = 'zstd'
)
COMMENT 'Bronze：各系统原始告警事件落地，保留原始格式';

-- 原始指标采样（63+ 系统上报的原始指标）
CREATE TABLE lake.bronze.metric_raw (
  src_system   STRING     COMMENT '来源系统编码',
  metric_code  STRING     COMMENT '指标原始编码（待映射到 governance.metric_def）',
  raw_value    STRING     COMMENT '原始数值（保留字符串，脏数据隔离用）',
  metric_time  TIMESTAMP  COMMENT '指标业务时间',
  ingest_ts    TIMESTAMP  COMMENT '入湖时间戳',
  batch_id     STRING     COMMENT '接入批次号',
  payload      STRING     COMMENT '原始扩展信息 JSON'
)
USING iceberg
PARTITIONED BY (days(ingest_ts), src_system)
TBLPROPERTIES (
  'format-version' = '2',
  'write.target-file-size-bytes' = '536870912'
)
COMMENT 'Bronze：各系统原始指标采样，保留原始编码与数值';

-- ----------------------------------------------------------------------------
-- Silver：清洗校验、标准化。去重、类型修正、关联口径、基础校验。
-- ----------------------------------------------------------------------------

-- 标准化告警（去重、级别/类型规范化、时间修正）
CREATE TABLE lake.silver.alert_std (
  alert_id     STRING     COMMENT '告警唯一标识（幂等键）',
  src_system   STRING     COMMENT '来源系统编码',
  system       STRING     COMMENT '规范系统名（关联 data_asset 维度）',
  alert_level  STRING     COMMENT '告警级别 P1/P2/P3/P4',
  alert_type   STRING     COMMENT '告警类型（性能/容量/异常…）',
  alert_msg    STRING     COMMENT '告警内容',
  occur_ts     TIMESTAMP  COMMENT '告警发生时间',
  metric_time  TIMESTAMP  COMMENT '关联指标时间',
  ingest_ts    TIMESTAMP  COMMENT '入湖时间戳',
  batch_id     STRING     COMMENT '接入批次号'
)
USING iceberg
PARTITIONED BY (days(ingest_ts), src_system)
TBLPROPERTIES ('format-version' = '2')
COMMENT 'Silver：标准化告警，去重 + 级别/类型规范化';

-- 标准化指标（类型修正、关联 metric_def 口径、脏数据打标）
CREATE TABLE lake.silver.metric_std (
  metric_id    STRING     COMMENT '标准指标ID（关联 governance.metric_def）',
  src_system   STRING     COMMENT '来源系统编码',
  metric_value DOUBLE     COMMENT '标准化数值',
  metric_time  TIMESTAMP  COMMENT '指标业务时间',
  ingest_ts    TIMESTAMP  COMMENT '入湖时间戳',
  batch_id     STRING     COMMENT '接入批次号',
  quality_flag STRING     COMMENT '质量标记 OK / QUARANTINE'
)
USING iceberg
PARTITIONED BY (days(ingest_ts), src_system)
TBLPROPERTIES ('format-version' = '2')
COMMENT 'Silver：标准化指标记录，绑定指标口径';

-- ----------------------------------------------------------------------------
-- Gold：业务就绪/聚合。维度建模、KPI、口径固化；即 API。
--   字段命名对齐 code/storage/gold.go 注释中的口径（alert_top10 / dept_health）。
-- ----------------------------------------------------------------------------

-- 指标日聚合（支撑 6,157 指标“一次定义、处处复用”）
CREATE TABLE lake.gold.metric_daily (
  stat_period   STRING     COMMENT '统计周期，如 2026-10-29',
  metric_id     STRING     COMMENT '标准指标ID（关联 metric_def）',
  src_system    STRING     COMMENT '来源系统编码',
  metric_value  DOUBLE     COMMENT '当日指标值（按口径聚合）',
  updated_at    TIMESTAMP  COMMENT '产出时间'
)
USING iceberg
PARTITIONED BY (stat_period, src_system)
TBLPROPERTIES ('format-version' = '2')
COMMENT 'Gold：指标日聚合，口径固化，服务化输出';

-- 告警数量 TOP10（按 system 聚合）—— 写入/查询见 02_gold_examples.sql
CREATE TABLE lake.gold.alert_top10 (
  stat_period   STRING     COMMENT '统计周期，如 2026-10 或 2026-10-29',
  dimension     STRING     COMMENT '聚合维度，固定 system',
  name          STRING     COMMENT '维度取值，如 SYS-A',
  alert_count   BIGINT     COMMENT '告警数量',
  p1_count      BIGINT     COMMENT 'P1 级告警数量（扩展）',
  rank_no       INT        COMMENT '排名（1=最多，扩展）',
  updated_at    TIMESTAMP  COMMENT '产出时间'
)
USING iceberg
PARTITIONED BY (stat_period)
TBLPROPERTIES ('format-version' = '2')
COMMENT 'Gold：告警数量 TOP10（按 system 聚合），推送监控大屏';

-- 部门健康度（五维健康分；字段对齐 gold.go DeptHealth）
CREATE TABLE lake.gold.dept_health (
  stat_period    STRING    COMMENT '统计周期',
  dept           STRING    COMMENT '部门',
  score          DOUBLE    COMMENT '综合健康分(0-100)',
  alert_count    BIGINT    COMMENT '告警数',
  healthy_pct    DOUBLE    COMMENT '健康指标占比%',
  quality_score  DOUBLE    COMMENT '质量分(扩展)',
  compute_score  DOUBLE    COMMENT '计算健康分(扩展)',
  storage_score  DOUBLE    COMMENT '存储健康分(扩展)',
  dev_score      DOUBLE    COMMENT '研发健康分(扩展)',
  security_score DOUBLE    COMMENT '安全健康分(扩展)',
  updated_at     TIMESTAMP COMMENT '产出时间'
)
USING iceberg
PARTITIONED BY (stat_period, dept)
TBLPROPERTIES ('format-version' = '2')
COMMENT 'Gold：部门健康度（五维健康分），支撑运维大屏';

-- ----------------------------------------------------------------------------
-- Platinum：特征/高级分析。ML 特征、预测结果。
-- ----------------------------------------------------------------------------

-- 告警预测特征（支撑告警预测模型，实时+历史特征）
CREATE TABLE lake.platinum.alert_pred_feature (
  feature_date   DATE     COMMENT '特征日期',
  system         STRING   COMMENT '系统名',
  alert_7d_avg   DOUBLE   COMMENT '近7日告警均值',
  alert_7d_std   DOUBLE   COMMENT '近7日告警标准差',
  p1_ratio       DOUBLE   COMMENT 'P1 占比',
  metric_stab    DOUBLE   COMMENT '关键指标稳定度',
  label          INT      COMMENT '标签 1=将发生高危告警 0=否'
)
USING iceberg
PARTITIONED BY (feature_date)
TBLPROPERTIES ('format-version' = '2')
COMMENT 'Platinum：告警预测特征表，供 ML 训练/推理';
