-- =============================================================
-- 智能运维监控平台 · 核心库 V1（对应设计文档 V2.1 第六部分）
-- 执行人：E005 开发 ｜ 日期：2026-10-29
-- =============================================================
CREATE DATABASE IF NOT EXISTS aiops DEFAULT CHARSET utf8mb4;
USE aiops;

-- 表1：cmdb_ci 配置项主表
CREATE TABLE cmdb_ci (
  id BIGINT PRIMARY KEY AUTO_INCREMENT COMMENT 'CI唯一ID',
  ci_code VARCHAR(64) UNIQUE NOT NULL COMMENT 'CI唯一编码，用于指标标签关联',
  ci_type TINYINT NOT NULL COMMENT '1基础资源 2服务资源 3业务资源',
  ci_class VARCHAR(64) NOT NULL COMMENT '主机/MySQL/Redis/CRM系统/统一身份认证',
  ci_name VARCHAR(128) NOT NULL COMMENT '实例名称',
  ip_address VARCHAR(32) COMMENT '主机IP',
  port INT COMMENT '服务端口',
  business_system VARCHAR(64) NOT NULL COMMENT '归属业务：crm / auth_server（扩展：5部门65系统）',
  env VARCHAR(32) COMMENT '生产/测试环境',
  owner VARCHAR(64) COMMENT '运维负责人',
  status TINYINT NOT NULL COMMENT '0下线 1正常 2维护',
  extra_json TEXT COMMENT '扩展属性JSON',
  create_time DATETIME DEFAULT NOW(),
  update_time DATETIME DEFAULT NOW(),
  KEY idx_biz (business_system, ci_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表2：cmdb_relation CI 拓扑关系表（同步图数据库）
CREATE TABLE cmdb_relation (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  source_ci_id BIGINT NOT NULL COMMENT '上游CI ID',
  target_ci_id BIGINT NOT NULL COMMENT '下游CI ID',
  relation_type VARCHAR(32) NOT NULL COMMENT '部署/调用/依赖/组成',
  create_time DATETIME DEFAULT NOW(),
  UNIQUE KEY uk_source_target (source_ci_id, target_ci_id, relation_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表3：alert_rule 告警规则表
CREATE TABLE alert_rule (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  rule_name VARCHAR(128) NOT NULL,
  metric_key VARCHAR(128) NOT NULL,
  ci_id BIGINT COMMENT '绑定CI，为空则全局生效',
  threshold_type TINYINT NOT NULL COMMENT '1固定阈值 2动态基线',
  threshold_value VARCHAR(256) COMMENT '阈值条件，如cpu>90持续5分钟',
  baseline_id BIGINT COMMENT '关联动态基线ID',
  severity TINYINT NOT NULL COMMENT 'P0-P3',
  business_system VARCHAR(64) COMMENT 'crm/auth_server',
  status TINYINT DEFAULT 1,
  create_time DATETIME DEFAULT NOW()
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表4：alert_event 告警事件主表（按月分表 alert_event_YYYYMM）
CREATE TABLE alert_event (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  event_uuid VARCHAR(64) UNIQUE NOT NULL,
  rule_id BIGINT NOT NULL,
  ci_id BIGINT NOT NULL,
  ci_code VARCHAR(64) NOT NULL,
  business_system VARCHAR(64) NOT NULL,
  metric_key VARCHAR(128) NOT NULL,
  alert_value DECIMAL(16,2),
  severity TINYINT NOT NULL,
  alert_time DATETIME NOT NULL,
  recover_time DATETIME COMMENT '恢复时间',
  event_status TINYINT NOT NULL COMMENT '0告警中 1已确认 2已恢复 3已关闭',
  converge_parent_id VARCHAR(64) COMMENT '合并父事件ID',
  root_cause TEXT COMMENT 'RCA根因结论(JSON)',
  evidence_json TEXT COMMENT '证据链JSON',
  change_id BIGINT COMMENT '关联变更ID',
  handler VARCHAR(64) COMMENT '处理人',
  handle_time DATETIME COMMENT '处理时间',
  ai_analysis TEXT COMMENT '大模型分析结论',
  create_time DATETIME DEFAULT NOW(),
  KEY idx_status_time (event_status, alert_time),
  KEY idx_biz_time (business_system, alert_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表5：cmdb_change 配置变更记录表
CREATE TABLE cmdb_change (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  ci_id BIGINT NOT NULL,
  change_type VARCHAR(64) COMMENT '版本发布/服务重启/配置修改',
  change_content TEXT,
  change_time DATETIME NOT NULL,
  operator VARCHAR(64),
  create_time DATETIME DEFAULT NOW(),
  KEY idx_ci_time (ci_id, change_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表6：business_health_score 业务健康度打分表
CREATE TABLE business_health_score (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  business_system VARCHAR(64) NOT NULL,
  score_date DATE NOT NULL,
  total_score INT NOT NULL,
  resource_score INT COMMENT '基础资源得分',
  middleware_score INT COMMENT '中间件得分',
  app_score INT COMMENT '应用业务得分',
  defect_content TEXT COMMENT '扣分短板项',
  ai_report TEXT COMMENT '大模型诊断报告',
  create_time DATETIME DEFAULT NOW(),
  UNIQUE KEY uk_biz_date (business_system, score_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表7：metric_dict 指标字典表（指标知识模型）
CREATE TABLE metric_dict (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  metric_key VARCHAR(128) UNIQUE NOT NULL COMMENT '指标唯一标识',
  metric_name VARCHAR(128) COMMENT '指标中文名',
  unit VARCHAR(32) COMMENT '单位',
  biz_domain VARCHAR(64) COMMENT '业务域',
  definition TEXT COMMENT '口径定义',
  related_metrics TEXT COMMENT '关联指标JSON',
  analysis_cases TEXT COMMENT '分析案例ID列表',
  quality_score DECIMAL(5,2) COMMENT '指标质量评分',
  ai_desc TEXT COMMENT '大模型语义标注',
  create_time DATETIME DEFAULT NOW()
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表8：metric_lineage 指标血缘表
CREATE TABLE metric_lineage (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  source_metric VARCHAR(128) NOT NULL COMMENT '上游指标',
  target_metric VARCHAR(128) NOT NULL COMMENT '下游派生指标',
  lineage_type VARCHAR(32) COMMENT '派生/关联/告警血缘',
  explain_text TEXT COMMENT '血缘解释(大模型)',
  create_time DATETIME DEFAULT NOW(),
  UNIQUE KEY uk_lineage (source_metric, target_metric, lineage_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表9：metric_baseline 动态基线表
CREATE TABLE metric_baseline (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  metric_key VARCHAR(128) NOT NULL,
  ci_id BIGINT NOT NULL,
  baseline_type VARCHAR(32) COMMENT 'hourly/daily/weekly',
  upper_json TEXT COMMENT '上限曲线JSON(时序)',
  lower_json TEXT COMMENT '下限曲线JSON',
  model_version VARCHAR(64) COMMENT '基线模型版本',
  confidence DECIMAL(5,2) COMMENT '置信度',
  status TINYINT DEFAULT 1,
  update_time DATETIME DEFAULT NOW(),
  UNIQUE KEY uk_metric_ci (metric_key, ci_id, baseline_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表10：kb_document 知识库文档表
CREATE TABLE kb_document (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  doc_title VARCHAR(256) NOT NULL,
  doc_type VARCHAR(32) COMMENT '复盘/处置/手册/治理报告/分析案例',
  source_type VARCHAR(32) COMMENT '自动抽取/人工录入',
  source_id VARCHAR(64) COMMENT '来源记录ID(如告警事件ID)',
  content TEXT COMMENT '原文',
  chunk_ids TEXT COMMENT '切分块ID列表',
  vector_status TINYINT DEFAULT 0 COMMENT '0未向量化 1已向量化',
  status TINYINT DEFAULT 1 COMMENT '1有效 0下线',
  owner VARCHAR(64),
  create_time DATETIME DEFAULT NOW(),
  update_time DATETIME DEFAULT NOW()
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表11：ai_agent 智能体注册表
CREATE TABLE ai_agent (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  agent_code VARCHAR(64) UNIQUE NOT NULL COMMENT 'crm_agent/metric_agent/log_agent/alert_agent/rca_agent',
  agent_name VARCHAR(128) NOT NULL,
  description TEXT COMMENT '职责描述(用于路由)',
  tool_list TEXT COMMENT '可用工具ID列表JSON',
  prompt_template TEXT COMMENT 'Prompt模板',
  permission_scope VARCHAR(64) COMMENT '权限范围',
  status TINYINT DEFAULT 1,
  create_time DATETIME DEFAULT NOW()
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表12：ai_skill 技能沉淀表
CREATE TABLE ai_skill (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  skill_code VARCHAR(64) UNIQUE NOT NULL,
  skill_name VARCHAR(128) NOT NULL,
  flow_json TEXT COMMENT '流程定义JSON(步骤/工具/条件)',
  source_case TEXT COMMENT '来源案例',
  version INT DEFAULT 1,
  status TINYINT DEFAULT 1 COMMENT '0草稿 1已发布 2下线',
  owner VARCHAR(64),
  create_time DATETIME DEFAULT NOW()
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表13：alert_ai_analysis 告警AI分析记录表
CREATE TABLE alert_ai_analysis (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  event_uuid VARCHAR(64) NOT NULL,
  analysis_type VARCHAR(32) COMMENT '联合分析/处置建议/复盘',
  context_json TEXT COMMENT '告警档案(六类上下文)',
  result_json TEXT COMMENT 'AI结论JSON',
  evidence_refs TEXT COMMENT '证据引用列表',
  model_name VARCHAR(64),
  latency_ms INT COMMENT '耗时',
  status TINYINT COMMENT '0待审核 1已确认 2已驳回',
  create_time DATETIME DEFAULT NOW(),
  KEY idx_event (event_uuid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 表14：ai_audit AI操作审计表
CREATE TABLE ai_audit (
  id BIGINT PRIMARY KEY AUTO_INCREMENT,
  operator VARCHAR(64) NOT NULL,
  action_type VARCHAR(32) COMMENT 'NL2SQL/建模建议/修复执行/报告生成',
  request_text TEXT COMMENT '用户输入',
  response_text TEXT COMMENT 'AI输出',
  permission_check VARCHAR(16) COMMENT 'PASS/DENY',
  biz_system VARCHAR(64),
  create_time DATETIME DEFAULT NOW()
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 告警事件按月分表模板（示例：2026年10月）
-- CREATE TABLE alert_event_202610 LIKE alert_event;
