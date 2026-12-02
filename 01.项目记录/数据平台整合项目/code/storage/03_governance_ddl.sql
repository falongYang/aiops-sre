-- ============================================================================
-- 治理与语义层 DDL（Apache Iceberg · Spark SQL 兼容）
-- 项目：数据平台整合项目       角色：E010 后端/存储专家
-- 对应详细设计：
--   7.1 数据质量（规则/健康分/门禁）   7.2 元数据与血缘
--   7.3 资产盘点与分级分类             6.3 指标/维度建模（语义层）
--   9.3 核心数据模型：metric_def / quality_rule / data_asset / lineage
-- ============================================================================

-- 1) 指标口径中心（metric_def）：6,157 项指标“一次定义、处处复用”，杜绝报表漂移。
CREATE TABLE governance.metric_def (
  metric_id       STRING     COMMENT '指标唯一ID',
  metric_name     STRING     COMMENT '指标名称',
  metric_group    STRING     COMMENT '指标分组/主题域（主机/网络/业务…）',
  definition_type STRING     COMMENT 'ATOMIC 原子 / DERIVED 派生',
  expr            STRING     COMMENT '口径表达式（SQL/DSL），一次定义处处复用',
  grain           STRING     COMMENT '统计粒度 system/day/dept',
  unit            STRING     COMMENT '计量单位',
  owner           STRING     COMMENT '指标责任人',
  status          STRING     COMMENT 'DRAFT / ACTIVE / DEPRECATED',
  version         INT        COMMENT '口径版本（变更评审 + 回滚）',
  created_at      TIMESTAMP  COMMENT '创建时间',
  updated_at      TIMESTAMP  COMMENT '更新时间'
)
USING iceberg
PARTITIONED BY (bucket(32, metric_group))
TBLPROPERTIES ('format-version' = '2')
COMMENT '指标语义层-口径中心：6,157 项指标一次定义、处处复用';

-- 2) 质量规则（quality_rule）：质量门禁，默认阻断 Gold 发布。
CREATE TABLE governance.quality_rule (
  rule_id     STRING     COMMENT '规则ID',
  dataset     STRING     COMMENT '作用数据集（层.表，如 lake.silver.metric_std）',
  rule_type   STRING     COMMENT 'NOT_NULL / RANGE / UNIQUE / ROWCOUNT_VOLATILITY / TIMELINESS',
  expr        STRING     COMMENT '校验表达式',
  threshold   STRING     COMMENT '阈值/期望',
  severity    STRING     COMMENT 'ERROR / WARN',
  action      STRING     COMMENT 'BLOCK(门禁阻断) / WARN / QUARANTINE',
  owner       STRING     COMMENT '规则责任人',
  enabled     BOOLEAN    COMMENT '是否启用',
  created_at  TIMESTAMP  COMMENT '创建时间'
)
USING iceberg
PARTITIONED BY (rule_type)
TBLPROPERTIES ('format-version' = '2')
COMMENT '数据质量规则：质量门禁，默认阻断 Gold 发布';

-- 3) 资产与分级（data_asset）：自动登记、分级分类；Gold 登记为数据产品并定责。
CREATE TABLE governance.data_asset (
  asset_id       STRING     COMMENT '资产ID',
  asset_name     STRING     COMMENT '资产/表名',
  layer          STRING     COMMENT 'BRONZE / SILVER / GOLD / PLATINUM',
  domain         STRING     COMMENT '业务域',
  dept           STRING     COMMENT '归属部门',
  classification STRING     COMMENT '分级 公开 / 内部 / 敏感 / 机密',
  owner          STRING     COMMENT '资产责任人',
  product_flag   BOOLEAN    COMMENT '是否登记为数据产品',
  system_count   INT        COMMENT '关联系统数（维度冗余）',
  metric_count   INT        COMMENT '纳管指标数（维度冗余）',
  row_count      BIGINT     COMMENT '近期行数',
  updated_at     TIMESTAMP  COMMENT '更新时间'
)
USING iceberg
PARTITIONED BY (layer)
TBLPROPERTIES ('format-version' = '2')
COMMENT '资产盘点与分级分类，Gold 登记为数据产品并定责';

-- 4) 血缘（lineage）：解析 SQL/DAG 生成字段级血缘，支撑影响分析。
CREATE TABLE governance.lineage (
  node_from    STRING     COMMENT '上游表/字段',
  node_to      STRING     COMMENT '下游表/字段',
  lineage_type STRING     COMMENT 'TABLE / FIELD 级血缘',
  job_id       STRING     COMMENT '产出作业ID',
  generated_at TIMESTAMP  COMMENT '血缘生成时间'
)
USING iceberg
PARTITIONED BY (days(generated_at))
TBLPROPERTIES ('format-version' = '2')
COMMENT '元数据血缘：解析 SQL/DAG 生成字段级血缘，支撑影响/变更评估';
