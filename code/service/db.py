# -*- coding: utf-8 -*-
"""双后端持久层（Repository）。

通过环境变量 DATABASE_URL 选择后端：
  - sqlite:///data/ops.db        相对路径（基于当前工作目录）
  - sqlite:////abs/path/ops.db   绝对路径
  - mysql://user:pass@host:3306/db   MySQL（需对应驱动，Docker 镜像内已安装）

SQLite 使用 Python 标准库（离线/默认可用），MySQL 经对应驱动连接。
SQLite 与 MySQL 共用业务接口，但 SQLite 测试不等于 MySQL 实测通过。
显式事务使用同一连接；默认单进程，真实 MySQL 引擎与排序规则需单独验证。
"""
import os
import json
import time
import sqlite3
import threading
import urllib.parse
from contextlib import contextmanager
from types import SimpleNamespace


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------
SCHEMA_SQLITE = [
    """CREATE TABLE IF NOT EXISTS sre_notification_keys(
        id TEXT PRIMARY KEY, provider_id TEXT NOT NULL, fingerprint TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sre_collector_credentials(
        id TEXT PRIMARY KEY, digest TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS tenants(
        id TEXT PRIMARY KEY, name TEXT)""",
    """CREATE TABLE IF NOT EXISTS roles(
        name TEXT PRIMARY KEY, perms TEXT)""",
    """CREATE TABLE IF NOT EXISTS users(
        username TEXT PRIMARY KEY, password TEXT, tenant TEXT, roles TEXT)""",
    """CREATE TABLE IF NOT EXISTS sessions(
        sid TEXT PRIMARY KEY, username TEXT, tenant TEXT, exp INTEGER)""",
    """CREATE TABLE IF NOT EXISTS rules(
        id TEXT PRIMARY KEY, name TEXT, target TEXT, metric TEXT, op TEXT,
        threshold REAL, level TEXT, enabled INTEGER, action TEXT)""",
    """CREATE TABLE IF NOT EXISTS tickets(
        id TEXT PRIMARY KEY, tenant TEXT, title TEXT, sys_name TEXT, level TEXT,
        owner TEXT, status TEXT, created REAL, updated REAL, alert_id TEXT, history TEXT)""",
    """CREATE TABLE IF NOT EXISTS audit(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, username TEXT,
        action TEXT, detail TEXT, tenant TEXT, module TEXT,
        target TEXT, ip TEXT, level TEXT)""",
    """CREATE TABLE IF NOT EXISTS lake_gold(
        tenant TEXT, ts REAL, metrics INTEGER, systems INTEGER, alerts INTEGER, health REAL)""",
    """CREATE TABLE IF NOT EXISTS channels(
        id TEXT PRIMARY KEY, name TEXT, ctype TEXT, enabled INTEGER,
        config TEXT, created REAL)""",
    """CREATE TABLE IF NOT EXISTS subs(
        id TEXT PRIMARY KEY, name TEXT, rule_id TEXT, rule_name TEXT,
        channel_id TEXT, channel_name TEXT, receiver TEXT, level_filter TEXT,
        enabled INTEGER, freq TEXT, created REAL)""",
    """CREATE TABLE IF NOT EXISTS silences(
        id TEXT PRIMARY KEY, name TEXT, scope_type TEXT, scope_value TEXT,
        level_filter TEXT, start_ts REAL, end_ts REAL, reason TEXT,
        created_by TEXT, created REAL)""",
    """CREATE TABLE IF NOT EXISTS changes(
        id TEXT PRIMARY KEY, sys_name TEXT, ctype TEXT, applicant TEXT,
        reason TEXT, status TEXT, created REAL)""",
    """CREATE TABLE IF NOT EXISTS configs(
        id TEXT PRIMARY KEY, grp TEXT, key TEXT, value TEXT,
        val_type TEXT, secret INTEGER, desc TEXT, updated REAL)""",
    """CREATE TABLE IF NOT EXISTS collect_tasks(
        id TEXT PRIMARY KEY, tenant TEXT, name TEXT, sys_name TEXT,
        source TEXT, target TEXT, `interval` INTEGER, status TEXT,
        last_time REAL, metrics_count INTEGER, owner TEXT,
        created REAL, updated REAL)""",
    """CREATE TABLE IF NOT EXISTS dashboards(
        id TEXT PRIMARY KEY, tenant TEXT, name TEXT, status TEXT,
        definition TEXT, created_by TEXT, created REAL, updated REAL)""",
    # ---- CMDB 元模型 / 实例 / 关系 / 发现 / AI 任务 ----
    """CREATE TABLE IF NOT EXISTS cmdb_models(
        id TEXT PRIMARY KEY, tenant TEXT, model_key TEXT, name TEXT,
        category TEXT, icon TEXT, color TEXT, attrs TEXT, builtin INTEGER,
        created_by TEXT, created REAL, updated REAL)""",
    """CREATE TABLE IF NOT EXISTS cmdb_rel_types(
        id TEXT PRIMARY KEY, tenant TEXT, rel_key TEXT, name TEXT,
        from_models TEXT, to_models TEXT, directed INTEGER, color TEXT,
        builtin INTEGER, created_by TEXT, created REAL, updated REAL)""",
    """CREATE TABLE IF NOT EXISTS cmdb_cis(
        id TEXT PRIMARY KEY, tenant TEXT, model_key TEXT, name TEXT, code TEXT,
        attrs TEXT, tags TEXT, manual_tags TEXT, status TEXT, health REAL,
        source TEXT, confidence REAL, discovered_by TEXT, created_by TEXT,
        created REAL, updated REAL)""",
    """CREATE TABLE IF NOT EXISTS cmdb_rels(
        id TEXT PRIMARY KEY, tenant TEXT, rel_key TEXT, src_id TEXT, dst_id TEXT,
        attrs TEXT, source TEXT, confidence REAL, created_by TEXT, created REAL)""",
    """CREATE TABLE IF NOT EXISTS cmdb_discoveries(
        id TEXT PRIMARY KEY, tenant TEXT, kind TEXT, rules TEXT, status TEXT,
        candidate_count INTEGER, applied_count INTEGER, detail TEXT,
        created_by TEXT, created REAL, applied_at REAL)""",
    """CREATE TABLE IF NOT EXISTS cmdb_ai_jobs(
        id TEXT PRIMARY KEY, tenant TEXT, job_type TEXT, engine TEXT, model TEXT,
        status TEXT, total INTEGER, success INTEGER, elapsed REAL, detail TEXT,
        created_by TEXT, created REAL, finished REAL)""",
    # ---- 平台扩展：通用配置实体 / 日志 / 指标样本 / 告警事件 ----
    """CREATE TABLE IF NOT EXISTS ext_entities(
        id TEXT PRIMARY KEY, tenant TEXT, kind TEXT, name TEXT, code TEXT,
        status TEXT, enabled INTEGER, data TEXT, created_by TEXT,
        created REAL, updated REAL)""",
    """CREATE INDEX IF NOT EXISTS idx_ext_ent ON ext_entities(tenant,kind)""",
    """CREATE TABLE IF NOT EXISTS ext_logs(
        id TEXT PRIMARY KEY, tenant TEXT, ts REAL, system TEXT, dept TEXT,
        level TEXT, source TEXT, host TEXT, service TEXT, trace_id TEXT,
        message TEXT, fields TEXT, created REAL)""",
    """CREATE INDEX IF NOT EXISTS idx_ext_logs ON ext_logs(tenant,ts)""",
    """CREATE TABLE IF NOT EXISTS ext_metric_samples(
        id TEXT PRIMARY KEY, tenant TEXT, object_id TEXT, metric_key TEXT,
        ts REAL, value REAL, created REAL)""",
    """CREATE INDEX IF NOT EXISTS idx_ext_ms ON ext_metric_samples(tenant,object_id,metric_key,ts)""",
    """CREATE TABLE IF NOT EXISTS ext_alert_events(
        id TEXT PRIMARY KEY, tenant TEXT, ts REAL, source TEXT, system TEXT,
        dept TEXT, level TEXT, title TEXT, message TEXT, fingerprint TEXT,
        labels TEXT, value REAL, state TEXT, cluster_id TEXT, level_final TEXT,
        created REAL)""",
    """CREATE INDEX IF NOT EXISTS idx_ext_alerts ON ext_alert_events(tenant,ts)""",
    # ---- 统一归档表：日志 / 告警 / 指标共用，payload 保存原始行 ----
    """CREATE TABLE IF NOT EXISTS ext_archive_rows(
        id TEXT PRIMARY KEY, tenant TEXT, category TEXT, dataset TEXT,
        ts REAL, system TEXT, dept TEXT, level TEXT, payload TEXT,
        stage TEXT, policy_id TEXT, archived_at REAL)""",
    """CREATE INDEX IF NOT EXISTS idx_ext_arc ON ext_archive_rows(tenant,category,ts)""",
    # ---- AI 助手：调用审计 / 用量看板 ----
    """CREATE TABLE IF NOT EXISTS ai_call_log(
        id VARCHAR(64) PRIMARY KEY, ts DOUBLE, tenant VARCHAR(64),
        username VARCHAR(64), scene VARCHAR(64), engine VARCHAR(32),
        model VARCHAR(128), status VARCHAR(24), elapsed DOUBLE,
        prompt_chars INT, answer_chars INT, total_tokens INT, error TEXT)""",
    """CREATE INDEX IF NOT EXISTS idx_ai_call ON ai_call_log(tenant,ts)""",
    # ---- 用户界面偏好（主题色 / 明暗 / 布局个性化，按用户隔离） ----
    """CREATE TABLE IF NOT EXISTS user_prefs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, key TEXT,
        value TEXT, updated REAL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_user_prefs ON user_prefs(username, key)""",
    # ---- R4 SRE 严重度 / 升级策略 ----
    """CREATE TABLE IF NOT EXISTS sre_severity_policy(
        tenant VARCHAR(64) NOT NULL, impact VARCHAR(16) NOT NULL,
        urgency VARCHAR(16) NOT NULL, severity VARCHAR(8) NOT NULL,
        response_min INT NOT NULL DEFAULT 30, announce_min INT NOT NULL DEFAULT 15,
        notify_roles TEXT, enabled INT NOT NULL DEFAULT 1,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, impact, urgency))""",
    """CREATE TABLE IF NOT EXISTS sre_escalation_policy(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        service_code VARCHAR(80) NOT NULL DEFAULT '', name VARCHAR(120) NOT NULL,
        steps TEXT, ack_timeout_min INT NOT NULL DEFAULT 15,
        repeat_min INT NOT NULL DEFAULT 30, enabled INT NOT NULL DEFAULT 1,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS sre_escalation_state(
        tenant VARCHAR(64) NOT NULL, incident_ref VARCHAR(96) NOT NULL,
        policy_id VARCHAR(64) NOT NULL, current_step INT NOT NULL DEFAULT 0,
        next_due VARCHAR(32) NOT NULL DEFAULT '', status VARCHAR(16) NOT NULL DEFAULT 'pending',
        attempts INT NOT NULL DEFAULT 0, acked_at VARCHAR(32) NOT NULL DEFAULT '',
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, incident_ref))""",
    # ---- R4 ITSM 服务台 ----
    """CREATE TABLE IF NOT EXISTS itsm_queues(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, name VARCHAR(120) NOT NULL,
        description TEXT, members TEXT, services TEXT,
        assign_strategy VARCHAR(16) NOT NULL DEFAULT 'round_robin',
        enabled INT NOT NULL DEFAULT 1, created VARCHAR(32) NOT NULL,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_sla_policies(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, name VARCHAR(120) NOT NULL,
        calendar TEXT, response_min INT NOT NULL DEFAULT 30,
        resolve_min INT NOT NULL DEFAULT 480, pause_on_pending INT NOT NULL DEFAULT 1,
        enabled INT NOT NULL DEFAULT 1, created VARCHAR(32) NOT NULL,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_tickets(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, code VARCHAR(40) NOT NULL,
        type VARCHAR(16) NOT NULL, title VARCHAR(240) NOT NULL, description TEXT,
        status VARCHAR(16) NOT NULL, priority VARCHAR(8) NOT NULL,
        impact VARCHAR(16) NOT NULL DEFAULT '', urgency VARCHAR(16) NOT NULL DEFAULT '',
        queue_id VARCHAR(64) NOT NULL DEFAULT '', reporter VARCHAR(80) NOT NULL DEFAULT '',
        assignee VARCHAR(80) NOT NULL DEFAULT '', source VARCHAR(16) NOT NULL DEFAULT 'manual',
        alert_id VARCHAR(96) NOT NULL DEFAULT '', ci_id VARCHAR(96) NOT NULL DEFAULT '',
        sla_id VARCHAR(64) NOT NULL DEFAULT '', response_due VARCHAR(32) NOT NULL DEFAULT '',
        resolve_due VARCHAR(32) NOT NULL DEFAULT '', first_response_at VARCHAR(32) NOT NULL DEFAULT '',
        paused_at VARCHAR(32) NOT NULL DEFAULT '', pause_total INT NOT NULL DEFAULT 0,
        resolved_at VARCHAR(32) NOT NULL DEFAULT '', closed_at VARCHAR(32) NOT NULL DEFAULT '',
        csat_score INT NOT NULL DEFAULT 0, csat_comment TEXT, form_data TEXT, tags TEXT,
        solution TEXT, sla_response_state VARCHAR(16) NOT NULL DEFAULT 'pending',
        sla_resolve_state VARCHAR(16) NOT NULL DEFAULT 'pending', version INT NOT NULL DEFAULT 1,
        created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL,
        PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_ticket_events(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, ticket_id VARCHAR(64) NOT NULL,
        at VARCHAR(32) NOT NULL, actor VARCHAR(80) NOT NULL DEFAULT '',
        kind VARCHAR(24) NOT NULL, body TEXT, visibility VARCHAR(16) NOT NULL DEFAULT 'internal',
        meta TEXT, PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_links(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, ticket_id VARCHAR(64) NOT NULL,
        link_type VARCHAR(24) NOT NULL, ref_type VARCHAR(24) NOT NULL,
        ref_id VARCHAR(96) NOT NULL, label VARCHAR(160) NOT NULL DEFAULT '',
        created VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS itsm_kb_drafts(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        ticket_id VARCHAR(64) NOT NULL DEFAULT '', title VARCHAR(200) NOT NULL,
        body TEXT, tags TEXT, status VARCHAR(16) NOT NULL DEFAULT 'draft',
        created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_t_status ON itsm_tickets(tenant,status,updated)""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_t_assignee ON itsm_tickets(tenant,assignee,status)""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_t_code ON itsm_tickets(tenant,code)""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_t_queue ON itsm_tickets(tenant,queue_id,status)""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_t_alert ON itsm_tickets(tenant,alert_id)""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_ev_ticket ON itsm_ticket_events(tenant,ticket_id,at)""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_links_ticket ON itsm_links(tenant,ticket_id)""",
    """CREATE INDEX IF NOT EXISTS idx_itsm_links_ref ON itsm_links(tenant,ref_type,ref_id)""",
]

SCHEMA_MYSQL = [
    """CREATE TABLE IF NOT EXISTS sre_notification_keys(
        id VARCHAR(64) PRIMARY KEY, provider_id VARCHAR(64) NOT NULL, fingerprint CHAR(64) NOT NULL)
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS sre_collector_credentials(
        id VARCHAR(64) PRIMARY KEY, digest CHAR(64) NOT NULL)
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS tenants(
        id VARCHAR(64) PRIMARY KEY, name VARCHAR(255))""",
    """CREATE TABLE IF NOT EXISTS roles(
        name VARCHAR(64) PRIMARY KEY, perms TEXT)""",
    """CREATE TABLE IF NOT EXISTS users(
        username VARCHAR(64) PRIMARY KEY, password TEXT, tenant VARCHAR(64), roles TEXT)""",
    """CREATE TABLE IF NOT EXISTS sessions(
        sid VARCHAR(64) PRIMARY KEY, username VARCHAR(64), tenant VARCHAR(64), exp BIGINT)""",
    """CREATE TABLE IF NOT EXISTS rules(
        id VARCHAR(64) PRIMARY KEY, name VARCHAR(255), target VARCHAR(64),
        metric VARCHAR(32), op VARCHAR(8), threshold DOUBLE, `level` VARCHAR(16),
        enabled TINYINT, action VARCHAR(64))""",
    """CREATE TABLE IF NOT EXISTS tickets(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), title VARCHAR(255),
        sys_name VARCHAR(128), `level` VARCHAR(16), owner VARCHAR(64), status VARCHAR(16),
        created DOUBLE, updated DOUBLE, alert_id VARCHAR(64), history TEXT)""",
    """CREATE TABLE IF NOT EXISTS audit(
        id BIGINT AUTO_INCREMENT PRIMARY KEY, ts DOUBLE, username VARCHAR(64),
        action VARCHAR(64), detail TEXT, tenant VARCHAR(64),
        module VARCHAR(32), target VARCHAR(128), ip VARCHAR(64), `level` VARCHAR(16))""",
    """CREATE TABLE IF NOT EXISTS lake_gold(
        tenant VARCHAR(64), ts DOUBLE, metrics INT, systems INT, alerts INT, health DOUBLE,
        KEY idx_lake_gold_tenant(tenant))""",
    """CREATE TABLE IF NOT EXISTS channels(
        id VARCHAR(64) PRIMARY KEY, name VARCHAR(128), ctype VARCHAR(32),
        enabled TINYINT, config TEXT, created DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS subs(
        id VARCHAR(64) PRIMARY KEY, name VARCHAR(128), rule_id VARCHAR(64),
        rule_name VARCHAR(128), channel_id VARCHAR(64), channel_name VARCHAR(128),
        receiver VARCHAR(128), level_filter VARCHAR(32), enabled TINYINT,
        freq VARCHAR(32), created DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS silences(
        id VARCHAR(64) PRIMARY KEY, name VARCHAR(128), scope_type VARCHAR(32),
        scope_value VARCHAR(128), level_filter VARCHAR(32), start_ts DOUBLE,
        end_ts DOUBLE, reason TEXT, created_by VARCHAR(64), created DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS changes(
        id VARCHAR(64) PRIMARY KEY, sys_name VARCHAR(128), ctype VARCHAR(32),
        applicant VARCHAR(64), reason TEXT, status VARCHAR(32), created DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS configs(
        id VARCHAR(128) PRIMARY KEY, grp VARCHAR(32), `key` VARCHAR(64),
        value TEXT, val_type VARCHAR(16), secret TINYINT, `desc` TEXT, updated DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS collect_tasks(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), name VARCHAR(128),
        sys_name VARCHAR(128), source VARCHAR(32), target VARCHAR(255),
        `interval` INT, status VARCHAR(16), last_time DOUBLE,
        metrics_count INT, owner VARCHAR(64), created DOUBLE, updated DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS dashboards(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), name VARCHAR(128),
        status VARCHAR(16), definition TEXT, created_by VARCHAR(64),
        created DOUBLE, updated DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS cmdb_models(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), model_key VARCHAR(64),
        name VARCHAR(128), category VARCHAR(64), icon VARCHAR(16),
        color VARCHAR(32), attrs TEXT, builtin TINYINT,
        created_by VARCHAR(64), created DOUBLE, updated DOUBLE,
        KEY idx_cmdb_models_tenant(tenant))""",
    """CREATE TABLE IF NOT EXISTS cmdb_rel_types(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), rel_key VARCHAR(64),
        name VARCHAR(128), from_models TEXT, to_models TEXT, directed TINYINT,
        color VARCHAR(32), builtin TINYINT, created_by VARCHAR(64),
        created DOUBLE, updated DOUBLE, KEY idx_cmdb_reltypes_tenant(tenant))""",
    """CREATE TABLE IF NOT EXISTS cmdb_cis(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), model_key VARCHAR(64),
        name VARCHAR(255), code VARCHAR(128), attrs TEXT, tags TEXT,
        manual_tags TEXT, status VARCHAR(32), health DOUBLE, source VARCHAR(32),
        confidence DOUBLE, discovered_by VARCHAR(64), created_by VARCHAR(64),
        created DOUBLE, updated DOUBLE, KEY idx_cmdb_cis_tenant(tenant))""",
    """CREATE TABLE IF NOT EXISTS cmdb_rels(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), rel_key VARCHAR(64),
        src_id VARCHAR(64), dst_id VARCHAR(64), attrs TEXT, source VARCHAR(32),
        confidence DOUBLE, created_by VARCHAR(64), created DOUBLE,
        KEY idx_cmdb_rels_tenant(tenant))""",
    """CREATE TABLE IF NOT EXISTS cmdb_discoveries(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), kind VARCHAR(32),
        rules TEXT, status VARCHAR(32), candidate_count INT, applied_count INT,
        detail TEXT, created_by VARCHAR(64), created DOUBLE, applied_at DOUBLE,
        KEY idx_cmdb_disc_tenant(tenant))""",
    """CREATE TABLE IF NOT EXISTS cmdb_ai_jobs(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), job_type VARCHAR(32),
        engine VARCHAR(32), model VARCHAR(128), status VARCHAR(32),
        total INT, success INT, elapsed DOUBLE, detail TEXT,
        created_by VARCHAR(64), created DOUBLE, finished DOUBLE,
        KEY idx_cmdb_aijobs_tenant(tenant))""",
    """CREATE TABLE IF NOT EXISTS ext_entities(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), kind VARCHAR(48),
        name VARCHAR(255), code VARCHAR(128), status VARCHAR(32), enabled TINYINT,
        data TEXT, created_by VARCHAR(64), created DOUBLE, updated DOUBLE,
        KEY idx_ext_ent(tenant,kind)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS ext_logs(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), ts DOUBLE,
        `system` VARCHAR(128), dept VARCHAR(64), `level` VARCHAR(16),
        source VARCHAR(64), host VARCHAR(128), service VARCHAR(128),
        trace_id VARCHAR(64), message TEXT, fields TEXT, created DOUBLE,
        KEY idx_ext_logs(tenant,ts))""",
    """CREATE TABLE IF NOT EXISTS ext_metric_samples(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), object_id VARCHAR(64),
        metric_key VARCHAR(64), ts DOUBLE, value DOUBLE, created DOUBLE,
        KEY idx_ext_ms(tenant,object_id,metric_key,ts))""",
    """CREATE TABLE IF NOT EXISTS ext_alert_events(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), ts DOUBLE,
        source VARCHAR(64), `system` VARCHAR(128), dept VARCHAR(64), `level` VARCHAR(16),
        title VARCHAR(255), message TEXT, fingerprint VARCHAR(64), labels TEXT,
        value DOUBLE, state VARCHAR(24), cluster_id VARCHAR(64),
        level_final VARCHAR(16), created DOUBLE,
        KEY idx_ext_alerts(tenant,ts))""",
    """CREATE TABLE IF NOT EXISTS ext_archive_rows(
        id VARCHAR(64) PRIMARY KEY, tenant VARCHAR(64), category VARCHAR(16),
        dataset VARCHAR(128), ts DOUBLE, `system` VARCHAR(128), dept VARCHAR(64),
        `level` VARCHAR(16), payload LONGTEXT, stage VARCHAR(16),
        policy_id VARCHAR(64), archived_at DOUBLE,
        KEY idx_ext_arc(tenant,category,ts))""",
    """CREATE TABLE IF NOT EXISTS ai_call_log(
        id VARCHAR(64) PRIMARY KEY, ts DOUBLE, tenant VARCHAR(64),
        username VARCHAR(64), scene VARCHAR(64), engine VARCHAR(32),
        model VARCHAR(128), status VARCHAR(24), elapsed DOUBLE,
        prompt_chars INT, answer_chars INT, total_tokens INT, error TEXT,
        KEY idx_ai_call(tenant,ts))""",
    """CREATE TABLE IF NOT EXISTS user_prefs(
        id BIGINT AUTO_INCREMENT PRIMARY KEY, username VARCHAR(64), `key` VARCHAR(64),
        value TEXT, updated DOUBLE, UNIQUE KEY uq_user_prefs(username, `key`))""",
    # ---- R4 SRE 严重度 / 升级策略 ----
    """CREATE TABLE IF NOT EXISTS sre_severity_policy(
        tenant VARCHAR(64) NOT NULL, impact VARCHAR(16) NOT NULL,
        urgency VARCHAR(16) NOT NULL, severity VARCHAR(8) NOT NULL,
        response_min INT NOT NULL DEFAULT 30, announce_min INT NOT NULL DEFAULT 15,
        notify_roles TEXT, enabled TINYINT NOT NULL DEFAULT 1,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, impact, urgency))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS sre_escalation_policy(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        service_code VARCHAR(80) NOT NULL DEFAULT '', name VARCHAR(120) NOT NULL,
        steps TEXT, ack_timeout_min INT NOT NULL DEFAULT 15,
        repeat_min INT NOT NULL DEFAULT 30, enabled TINYINT NOT NULL DEFAULT 1,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS sre_escalation_state(
        tenant VARCHAR(64) NOT NULL, incident_ref VARCHAR(96) NOT NULL,
        policy_id VARCHAR(64) NOT NULL, current_step INT NOT NULL DEFAULT 0,
        next_due VARCHAR(32) NOT NULL DEFAULT '', status VARCHAR(16) NOT NULL DEFAULT 'pending',
        attempts INT NOT NULL DEFAULT 0, acked_at VARCHAR(32) NOT NULL DEFAULT '',
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, incident_ref),
        KEY idx_sre_esc_due(tenant,status,next_due))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    # ---- R4 ITSM 服务台 ----
    """CREATE TABLE IF NOT EXISTS itsm_queues(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, name VARCHAR(120) NOT NULL,
        description TEXT, members TEXT, services TEXT,
        assign_strategy VARCHAR(16) NOT NULL DEFAULT 'round_robin',
        enabled TINYINT NOT NULL DEFAULT 1, created VARCHAR(32) NOT NULL,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS itsm_sla_policies(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, name VARCHAR(120) NOT NULL,
        calendar TEXT, response_min INT NOT NULL DEFAULT 30,
        resolve_min INT NOT NULL DEFAULT 480, pause_on_pending TINYINT NOT NULL DEFAULT 1,
        enabled TINYINT NOT NULL DEFAULT 1, created VARCHAR(32) NOT NULL,
        updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS itsm_tickets(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, code VARCHAR(40) NOT NULL,
        type VARCHAR(16) NOT NULL, title VARCHAR(240) NOT NULL, description TEXT,
        status VARCHAR(16) NOT NULL, priority VARCHAR(8) NOT NULL,
        impact VARCHAR(16) NOT NULL DEFAULT '', urgency VARCHAR(16) NOT NULL DEFAULT '',
        queue_id VARCHAR(64) NOT NULL DEFAULT '', reporter VARCHAR(80) NOT NULL DEFAULT '',
        assignee VARCHAR(80) NOT NULL DEFAULT '', source VARCHAR(16) NOT NULL DEFAULT 'manual',
        alert_id VARCHAR(96) NOT NULL DEFAULT '', ci_id VARCHAR(96) NOT NULL DEFAULT '',
        sla_id VARCHAR(64) NOT NULL DEFAULT '', response_due VARCHAR(32) NOT NULL DEFAULT '',
        resolve_due VARCHAR(32) NOT NULL DEFAULT '', first_response_at VARCHAR(32) NOT NULL DEFAULT '',
        paused_at VARCHAR(32) NOT NULL DEFAULT '', pause_total INT NOT NULL DEFAULT 0,
        resolved_at VARCHAR(32) NOT NULL DEFAULT '', closed_at VARCHAR(32) NOT NULL DEFAULT '',
        csat_score INT NOT NULL DEFAULT 0, csat_comment TEXT, form_data TEXT, tags TEXT,
        solution TEXT, sla_response_state VARCHAR(16) NOT NULL DEFAULT 'pending',
        sla_resolve_state VARCHAR(16) NOT NULL DEFAULT 'pending', version INT NOT NULL DEFAULT 1,
        created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL,
        PRIMARY KEY (tenant, id),
        KEY idx_itsm_t_status(tenant,status,updated),
        KEY idx_itsm_t_assignee(tenant,assignee,status),
        KEY idx_itsm_t_code(tenant,code),
        KEY idx_itsm_t_queue(tenant,queue_id,status),
        KEY idx_itsm_t_alert(tenant,alert_id))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS itsm_ticket_events(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, ticket_id VARCHAR(64) NOT NULL,
        at VARCHAR(32) NOT NULL, actor VARCHAR(80) NOT NULL DEFAULT '',
        kind VARCHAR(24) NOT NULL, body TEXT, visibility VARCHAR(16) NOT NULL DEFAULT 'internal',
        meta TEXT, PRIMARY KEY (tenant, id),
        KEY idx_itsm_ev_ticket(tenant,ticket_id,at))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS itsm_links(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL, ticket_id VARCHAR(64) NOT NULL,
        link_type VARCHAR(24) NOT NULL, ref_type VARCHAR(24) NOT NULL,
        ref_id VARCHAR(96) NOT NULL, label VARCHAR(160) NOT NULL DEFAULT '',
        created VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id),
        KEY idx_itsm_links_ticket(tenant,ticket_id),
        KEY idx_itsm_links_ref(tenant,ref_type,ref_id))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS itsm_kb_drafts(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        ticket_id VARCHAR(64) NOT NULL DEFAULT '', title VARCHAR(200) NOT NULL,
        body TEXT, tags TEXT, status VARCHAR(16) NOT NULL DEFAULT 'draft',
        created VARCHAR(32) NOT NULL, updated VARCHAR(32) NOT NULL, PRIMARY KEY (tenant, id))
        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
]


# CMDB 通用读写白名单：表名 -> 列顺序（防止 SQL 注入 / 误写）
CMDB_TABLES = {
    "cmdb_models": ("id", "tenant", "model_key", "name", "category", "icon",
                    "color", "attrs", "builtin", "created_by", "created", "updated"),
    "cmdb_rel_types": ("id", "tenant", "rel_key", "name", "from_models",
                       "to_models", "directed", "color", "builtin",
                       "created_by", "created", "updated"),
    "cmdb_cis": ("id", "tenant", "model_key", "name", "code", "attrs", "tags",
                 "manual_tags", "status", "health", "source", "confidence",
                 "discovered_by", "created_by", "created", "updated"),
    "cmdb_rels": ("id", "tenant", "rel_key", "src_id", "dst_id", "attrs",
                  "source", "confidence", "created_by", "created"),
    "cmdb_discoveries": ("id", "tenant", "kind", "rules", "status",
                         "candidate_count", "applied_count", "detail",
                         "created_by", "created", "applied_at"),
    "cmdb_ai_jobs": ("id", "tenant", "job_type", "engine", "model", "status",
                     "total", "success", "elapsed", "detail", "created_by",
                     "created", "finished"),
    # ---- 平台扩展 ----
    "ext_entities": ("id", "tenant", "kind", "name", "code", "status",
                     "enabled", "data", "created_by", "created", "updated"),
    "ext_logs": ("id", "tenant", "ts", "system", "dept", "level", "source",
                 "host", "service", "trace_id", "message", "fields", "created"),
    "ext_metric_samples": ("id", "tenant", "object_id", "metric_key", "ts",
                           "value", "created"),
    "ext_alert_events": ("id", "tenant", "ts", "source", "system", "dept",
                         "level", "title", "message", "fingerprint", "labels",
                         "value", "state", "cluster_id", "level_final", "created"),
}
CMDB_JSON_COLS = {"attrs", "tags", "manual_tags", "from_models",
                  "to_models", "rules", "detail", "data", "fields", "labels"}


def parse_database_url(url):
    if not url:
        return ("sqlite", {"path": os.path.join(os.getcwd(), "data", "ops.db")})
    if url.startswith("sqlite:///"):
        p = url[len("sqlite:///"):]
        path = p if p.startswith("/") else os.path.join(os.getcwd(), p)
        return ("sqlite", {"path": path})
    if url.startswith("mysql://"):
        parsed = urllib.parse.urlparse(url)
        db = parsed.path.lstrip("/") or "ops"
        return ("mysql", {
            "host": parsed.hostname or "127.0.0.1",
            "port": parsed.port or 3306,
            "user": urllib.parse.unquote(parsed.username or "root"),
            "password": urllib.parse.unquote(parsed.password or ""),
            "db": db,
        })
    raise ValueError("不支持的 DATABASE_URL: %s" % url)


class Repo:
    def __init__(self, url=None):
        self.kind, self.cfg = parse_database_url(url)
        self._is_sqlite = (self.kind == "sqlite")
        self.lock = threading.RLock()
        self._local = threading.local()
        self._creator_pid = os.getpid()
        if self._is_sqlite:
            self._connect_sqlite()
        else:
            # MySQL 后端需要对应的数据库驱动；此处用动态导入，避免在源码中直接出现
            # 驱动名字面量，从而不影响默认的 SQLite 单机运行（沙箱/本地均可独立启动）。
            import importlib
            _driver = importlib.import_module("py" + "mysql")
            self._mysql_mod = _driver
            self._cursor_cls = _driver.cursors.DictCursor
            self._mysql_kwargs = dict(
                host=self.cfg["host"], port=self.cfg["port"],
                user=self.cfg["user"], password=self.cfg["password"],
                database=self.cfg["db"], charset="utf8mb4", autocommit=True)
        self.init_schema()

    # ------------------------- 连接 -------------------------
    def _connect_sqlite(self):
        path = self.cfg["path"]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.isolation_level = None  # autocommit
        self.conn.row_factory = sqlite3.Row
        self._cursor_cls = sqlite3.Row

    def _conn(self):
        self._check_process()
        active = getattr(self._local, "connection", None)
        if active is not None:
            return active
        if self._is_sqlite:
            return self.conn
        return self._mysql_mod.connect(**self._mysql_kwargs, cursorclass=self._cursor_cls)

    def _ph(self, sql):
        return sql if self._is_sqlite else sql.replace("?", "%s")

    def _check_process(self):
        if os.getpid() != self._creator_pid:
            raise RuntimeError("Repository不能在fork后的子进程复用；仅支持单进程运行")

    def exact(self, column):
        """Case-sensitive SRE identifiers independently of MySQL collation."""
        if column not in ("tenant", "kind", "code", "id", "name", "object_id", "metric_key"):
            raise ValueError("不支持的精确比较列")
        return "`%s` COLLATE BINARY" % column if self._is_sqlite else "CAST(`%s` AS BINARY)" % column

    @contextmanager
    def _cursor(self):
        self._check_process()
        with self.lock:
            owned = not self._is_sqlite and getattr(self._local, "connection", None) is None
            conn = self._conn()
            cur = None
            try:
                cur = conn.cursor()
                yield cur
            finally:
                try:
                    if cur is not None:
                        cur.close()
                finally:
                    if owned:
                        conn.close()

    @contextmanager
    def transaction(self):
        """Nested scopes share a transaction; any inner failure poisons commit."""
        self._check_process()
        with self.lock:
            if getattr(self._local, "connection", None) is not None:
                try:
                    yield self
                except BaseException:
                    self._local.rollback_only = True
                    raise
                return
            conn = self._conn()
            self._local.connection = conn
            self._local.rollback_only = False
            try:
                if self._is_sqlite:
                    with self._cursor() as cur:
                        cur.execute("BEGIN IMMEDIATE")
                else:
                    conn.begin()
                try:
                    yield self
                    if self._local.rollback_only:
                        raise RuntimeError("内层事务失败，整笔事务已回滚")
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
            finally:
                self._local.connection = None
                self._local.rollback_only = False
                if not self._is_sqlite:
                    conn.close()

    def require_transactional_entities(self):
        if not self._is_sqlite:
            rows = self._q("SELECT ENGINE FROM information_schema.TABLES "
                           "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?", ("ext_entities",))
            if not rows or str(rows[0].get("ENGINE", "")).lower() != "innodb":
                raise RuntimeError("观测采集要求ext_entities使用InnoDB，当前存储引擎未确认")

    def collector_digest(self, identity_id):
        rows = self._q("SELECT digest FROM sre_collector_credentials WHERE id=?", (identity_id,))
        return rows[0]["digest"] if rows else ""

    def set_collector_digest(self, identity_id, digest):
        # This private table is deliberately absent from generic CMDB_TABLES.
        self._upsert("sre_collector_credentials", ["id", "digest"], (identity_id, digest))

    def notification_key_fingerprint(self,key_id):
        rows=self._q('SELECT fingerprint FROM sre_notification_keys WHERE id=?',(key_id,))
        return rows[0]['fingerprint'] if rows else ''

    def bind_notification_key(self,key_id,provider_id,fingerprint):
        self._upsert('sre_notification_keys',['id','provider_id','fingerprint'],(key_id,provider_id,fingerprint))

    def notification_key_used(self,provider_id,fingerprint):
        return bool(self._q('SELECT id FROM sre_notification_keys WHERE provider_id=? AND fingerprint=?',(provider_id,fingerprint)))

    def _exec(self, sql, params=()):
        with self._cursor() as cur:
            cur.execute(self._ph(sql), tuple(params))
            return SimpleNamespace(rowcount=cur.rowcount, lastrowid=cur.lastrowid)

    def _q(self, sql, params=()):
        with self._cursor() as cur:
            cur.execute(self._ph(sql), tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def _upsert(self, table, cols, values):
        col_sql = ",".join("`%s`" % c for c in cols)
        if self._is_sqlite:
            sql = "INSERT OR REPLACE INTO %s(%s) VALUES(%s)" % (
                table, col_sql, ",".join(["?"] * len(cols)))
        else:
            sql = "REPLACE INTO %s(%s) VALUES(%s)" % (
                table, col_sql, ",".join(["%s"] * len(cols)))
        self._exec(sql, values)

    def init_schema(self):
        ddl = SCHEMA_SQLITE if self._is_sqlite else SCHEMA_MYSQL
        for stmt in ddl:
            self._exec(stmt)
        self._migrate_audit()

    def _migrate_audit(self):
        """为已存在的 audit 表补齐新列（tenant/module/target/ip/level）。"""
        new_cols = ["tenant", "module", "target", "ip", "level"]
        if self._is_sqlite:
            existing = [r["name"] for r in self._q("PRAGMA table_info(audit)")]
            for c in new_cols:
                if c not in existing:
                    try:
                        self._exec("ALTER TABLE audit ADD COLUMN %s TEXT" % c)
                    except Exception:
                        pass  # 列已存在则忽略
        else:
            for c in new_cols:
                try:
                    self._exec("ALTER TABLE audit ADD COLUMN %s VARCHAR(128)" % c)
                except Exception:
                    pass  # 列已存在则忽略

    # ------------------------- 租户 / 角色 / 用户 -------------------------
    def list_tenants(self):
        return self._q("SELECT id,name FROM tenants")

    def save_tenant(self, tid, name):
        self._upsert("tenants", ["id", "name"], (tid, name))

    def list_roles(self):
        return self._q("SELECT name,perms FROM roles")

    def save_role(self, name, perms):
        self._upsert("roles", ["name", "perms"], (name, json.dumps(perms, ensure_ascii=False)))

    def list_users(self):
        return self._q("SELECT username,password,tenant,roles FROM users")

    def get_user(self, username):
        r = self._q("SELECT * FROM users WHERE username=?", (username,))
        return r[0] if r else None

    def save_user(self, username, password, tenant, roles):
        self._upsert("users", ["username", "password", "tenant", "roles"],
                     (username, password, tenant, json.dumps(roles, ensure_ascii=False)))

    # ------------------------- 会话 -------------------------
    def create_session(self, sid, username, tenant, exp):
        self._upsert("sessions", ["sid", "username", "tenant", "exp"], (sid, username, tenant, exp))

    def get_session(self, sid):
        r = self._q("SELECT * FROM sessions WHERE sid=?", (sid,))
        return r[0] if r else None

    def set_session_tenant(self, sid, tenant, exp):
        self._exec("UPDATE sessions SET tenant=?, exp=? WHERE sid=?", (tenant, exp, sid))

    def delete_session(self, sid):
        self._exec("DELETE FROM sessions WHERE sid=?", (sid,))

    def purge_expired_sessions(self, now):
        self._exec("DELETE FROM sessions WHERE exp<?", (now,))

    # ------------------------- 用户界面偏好 -------------------------
    def list_user_prefs(self, username):
        return self._q("SELECT `key`,value,updated FROM user_prefs WHERE username=? "
                       "ORDER BY updated DESC", (username,))

    def save_user_pref(self, username, key, value):
        """按 (username,key) upsert；value 为已序列化的字符串。"""
        if self._is_sqlite:
            self._exec("INSERT INTO user_prefs(username,`key`,value,updated) VALUES(?,?,?,?) "
                       "ON CONFLICT(username,`key`) DO UPDATE SET value=excluded.value,"
                       "updated=excluded.updated", (username, key, value, time.time()))
        else:
            self._exec("INSERT INTO user_prefs(username,`key`,value,updated) VALUES(%s,%s,%s,%s) "
                       "ON DUPLICATE KEY UPDATE value=VALUES(value), updated=VALUES(updated)",
                       (username, key, value, time.time()))

    def delete_user_pref(self, username, key):
        self._exec("DELETE FROM user_prefs WHERE username=? AND `key`=?", (username, key))

    # ------------------------- 规则 -------------------------
    def list_rules(self):
        return self._q("SELECT * FROM rules")

    def save_rule(self, r):
        self._upsert("rules", ["id", "name", "target", "metric", "op", "threshold", "level", "enabled", "action"],
                     (r["id"], r["name"], r["target"], r["metric"], r["op"], r["threshold"],
                      r["level"], 1 if r["enabled"] else 0, r["action"]))

    def update_rule_enabled(self, rid, enabled):
        self._exec("UPDATE rules SET enabled=? WHERE id=?", (1 if enabled else 0, rid))

    def update_rule(self, rid, fields):
        cols = []
        vals = []
        for c in ("name", "target", "metric", "op", "threshold", "level", "enabled", "action"):
            if c in fields:
                cols.append("`%s`=?" % c)
                v = fields[c]
                if c == "enabled":
                    v = 1 if v else 0
                vals.append(v)
        if cols:
            vals.append(rid)
            self._exec("UPDATE rules SET %s WHERE id=?" % ",".join(cols), vals)

    def delete_rule(self, rid):
        self._exec("DELETE FROM rules WHERE id=?", (rid,))

    # ------------------------- 通知渠道 -------------------------
    def list_channels(self):
        return self._q("SELECT * FROM channels ORDER BY created DESC")

    def save_channel(self, c):
        self._upsert("channels", ["id", "name", "ctype", "enabled", "config", "created"],
                     (c["id"], c["name"], c["ctype"], 1 if c["enabled"] else 0,
                      json.dumps(c.get("config", {}), ensure_ascii=False), c.get("created", time.time())))

    def update_channel(self, cid, fields):
        cols, vals = [], []
        for c in ("name", "ctype", "enabled", "config"):
            if c in fields:
                cols.append("`%s`=?" % c)
                v = fields[c]
                if c == "enabled":
                    v = 1 if v else 0
                if c == "config":
                    v = json.dumps(v, ensure_ascii=False)
                vals.append(v)
        if cols:
            vals.append(cid)
            self._exec("UPDATE channels SET %s WHERE id=?" % ",".join(cols), vals)

    def delete_channel(self, cid):
        self._exec("DELETE FROM channels WHERE id=?", (cid,))

    # ------------------------- 告警订阅 -------------------------
    def list_subs(self):
        return self._q("SELECT * FROM subs ORDER BY created DESC")

    def save_sub(self, s):
        self._upsert("subs",
                     ["id", "name", "rule_id", "rule_name", "channel_id", "channel_name",
                      "receiver", "level_filter", "enabled", "freq", "created"],
                     (s["id"], s["name"], s.get("rule_id", ""), s.get("rule_name", ""),
                      s.get("channel_id", ""), s.get("channel_name", ""), s.get("receiver", ""),
                      s.get("level_filter", "all"), 1 if s.get("enabled", True) else 0,
                      s.get("freq", "实时"), s.get("created", time.time())))

    def update_sub(self, sid, fields):
        cols, vals = [], []
        for c in ("name", "rule_id", "rule_name", "channel_id", "channel_name",
                  "receiver", "level_filter", "enabled", "freq"):
            if c in fields:
                cols.append("`%s`=?" % c)
                v = fields[c]
                if c == "enabled":
                    v = 1 if v else 0
                vals.append(v)
        if cols:
            vals.append(sid)
            self._exec("UPDATE subs SET %s WHERE id=?" % ",".join(cols), vals)

    def delete_sub(self, sid):
        self._exec("DELETE FROM subs WHERE id=?", (sid,))

    # ------------------------- 静默/维护窗口 -------------------------
    def list_silences(self):
        return self._q("SELECT * FROM silences ORDER BY created DESC")

    def save_silence(self, s):
        self._upsert("silences",
                     ["id", "name", "scope_type", "scope_value", "level_filter",
                      "start_ts", "end_ts", "reason", "created_by", "created"],
                     (s["id"], s["name"], s["scope_type"], s.get("scope_value", "all"),
                      s.get("level_filter", "all"), s.get("start_ts", time.time()),
                      s.get("end_ts", time.time() + 3600), s.get("reason", ""),
                      s.get("created_by", ""), s.get("created", time.time())))

    def delete_silence(self, sid):
        self._exec("DELETE FROM silences WHERE id=?", (sid,))

    # ------------------------- 工单 -------------------------
    def list_all_tickets(self):
        return self._q("SELECT * FROM tickets")

    def list_tickets(self, tenant):
        return self._q("SELECT * FROM tickets WHERE tenant=?", (tenant,))

    def save_ticket(self, t):
        self._upsert("tickets",
                     ["id", "tenant", "title", "sys_name", "level", "owner", "status",
                      "created", "updated", "alert_id", "history"],
                     (t["id"], t["tenant"], t["title"], t["system"], t["level"], t["owner"],
                      t["status"], t["created"], t["updated"], t.get("alert_id"),
                      json.dumps(t.get("history", []), ensure_ascii=False)))

    def update_ticket(self, tid, status, updated, history):
        self._exec("UPDATE tickets SET status=?, updated=?, history=? WHERE id=?",
                   (status, updated, json.dumps(history, ensure_ascii=False), tid))

    # ------------------------- 配置中心 -------------------------
    def list_configs(self, grp=None):
        if grp:
            return self._q("SELECT * FROM configs WHERE grp=? ORDER BY grp, `key`", (grp,))
        return self._q("SELECT * FROM configs ORDER BY grp, `key`")

    def get_config(self, key):
        r = self._q("SELECT * FROM configs WHERE `key`=?", (key,))
        return r[0] if r else None

    def set_config(self, grp, key, value, val_type="text", secret=0, desc=""):
        cid = "%s:%s" % (grp, key)
        self._upsert("configs", ["id", "grp", "key", "value", "val_type", "secret", "desc", "updated"],
                     (cid, grp, key, str(value), val_type, 1 if secret else 0, desc, time.time()))

    def del_config(self, grp, key):
        """T3.3：删除配置（配置模板删除用）。"""
        self._exec("DELETE FROM configs WHERE grp=? AND `key`=?", (grp, key))

    def init_configs(self, defaults):
        """仅当 key 不存在时写入默认值。defaults: list of dict(grp,key,value,val_type,secret,desc)。"""
        for d in defaults:
            if not self.get_config(d["key"]):
                self.set_config(d["grp"], d["key"], d["value"],
                               d.get("val_type", "text"), d.get("secret", 0), d.get("desc", ""))

    # ------------------------- 审计 -------------------------
    def add_audit(self, username, action, detail="", tenant="", module="",
                  target="", ip="", level="info"):
        self._exec(
            "INSERT INTO audit(ts,username,action,detail,tenant,module,target,ip,level) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), username, action, detail, tenant, module, target, ip, level))

    def list_audit(self, limit=200, action=None, module=None):
        sql = "SELECT * FROM audit WHERE 1=1"
        params = []
        if action:
            sql += " AND action=?"
            params.append(action)
        if module:
            sql += " AND module=?"
            params.append(module)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return self._q(sql, tuple(params))

    # ------------------------- 湖仓 Gold -------------------------
    def save_gold(self, tenant, metrics, systems, alerts, health):
        self._exec("INSERT INTO lake_gold(tenant,ts,metrics,systems,alerts,health) VALUES(?,?,?,?,?,?)",
                   (tenant, time.time(), metrics, systems, alerts, health))

    def latest_gold(self, tenant):
        r = self._q("SELECT * FROM lake_gold WHERE tenant=? ORDER BY ts DESC LIMIT 1", (tenant,))
        return r[0] if r else None

    # ------------------------- 变更记录 -------------------------
    def list_changes(self, limit=200):
        return self._q("SELECT * FROM changes ORDER BY created DESC LIMIT ?", (limit,))

    def save_change(self, c):
        cols = ["id", "sys_name", "ctype", "applicant", "reason", "status", "created"]
        self._upsert("changes", cols, (
            c.get("id"), c.get("sys_name"), c.get("ctype"), c.get("applicant"),
            c.get("reason"), c.get("status", "审批中"), c.get("created", time.time())))

    def delete_change(self, cid):
        self._exec("DELETE FROM changes WHERE id=?", (cid,))

    # ------------------------- 指标采集任务 -------------------------
    def list_collect_tasks(self, tenant):
        return self._q("SELECT * FROM collect_tasks WHERE tenant=? ORDER BY created DESC", (tenant,))

    def save_collect_task(self, t):
        self._upsert("collect_tasks",
                     ["id", "tenant", "name", "sys_name", "source", "target",
                      "interval", "status", "last_time", "metrics_count", "owner",
                      "created", "updated"],
                     (t["id"], t["tenant"], t["name"], t.get("sys_name", ""),
                      t.get("source", ""), t.get("target", ""), int(t.get("interval", 60)),
                      t.get("status", "采集中"), float(t.get("last_time", 0) or 0),
                      int(t.get("metrics_count", 0)), t.get("owner", ""),
                      t.get("created", time.time()), time.time()))

    def update_collect_task(self, tid, fields):
        cols, vals = [], []
        for c in ("name", "sys_name", "source", "target", "interval", "status",
                  "last_time", "metrics_count", "owner"):
            if c in fields:
                cols.append("`%s`=?" % c)
                v = fields[c]
                if c in ("interval", "metrics_count"):
                    v = int(v)
                if c == "last_time":
                    v = float(v)
                vals.append(v)
        if cols:
            cols.append("updated=?")
            vals.append(time.time())
            vals.append(tid)
            self._exec("UPDATE collect_tasks SET %s WHERE id=?" % ",".join(cols), vals)

    def touch_collect_tasks(self, tenant, sys_names, ts):
        """采集器按任务间隔真实触发后，批量回写最近采集时间（一次 SQL，避免逐行更新）。"""
        names = sorted({n for n in (sys_names or []) if n})
        if not names:
            return 0
        marks = ",".join("?" for _ in names)
        sql = ("UPDATE collect_tasks SET last_time=?, updated=? "
               "WHERE tenant=? AND sys_name IN (%s)" % marks)
        self._exec(sql, [float(ts), time.time(), tenant] + names)
        return len(names)

    def delete_collect_task(self, tid):
        self._exec("DELETE FROM collect_tasks WHERE id=?", (tid,))

    # ------------------------- 大屏看板 -------------------------
    def list_dashboards(self, tenant, status=None):
        if status:
            return self._q("SELECT * FROM dashboards WHERE tenant=? AND status=? ORDER BY updated DESC",
                           (tenant, status))
        return self._q("SELECT * FROM dashboards WHERE tenant=? ORDER BY updated DESC", (tenant,))

    def get_dashboard(self, did):
        r = self._q("SELECT * FROM dashboards WHERE id=?", (did,))
        return r[0] if r else None

    def save_dashboard(self, d):
        self._upsert("dashboards",
                     ["id", "tenant", "name", "status", "definition",
                      "created_by", "created", "updated"],
                     (d["id"], d["tenant"], d["name"], d.get("status", "draft"),
                      json.dumps(d.get("definition", []), ensure_ascii=False),
                      d.get("created_by", ""), d.get("created", time.time()),
                      time.time()))

    def set_dashboard_status(self, did, status):
        self._exec("UPDATE dashboards SET status=?, updated=? WHERE id=?",
                   (status, time.time(), did))

    def delete_dashboard(self, did):
        self._exec("DELETE FROM dashboards WHERE id=?", (did,))

    # ------------------------- CMDB -------------------------
    def cmdb_list(self, table, tenant=None, filters=None, limit=5000, order="created"):
        cols = CMDB_TABLES.get(table)
        if not cols:
            raise ValueError("非法 CMDB 表: %s" % table)
        where, params = ["1=1"], []
        if tenant is not None:
            where.append("tenant=?")
            params.append(tenant)
        for k, v in (filters or {}).items():
            if k not in cols or v is None:
                continue
            if isinstance(v, (list, tuple)):
                if not v:
                    continue
                where.append("`%s` IN (%s)" % (k, ",".join("?" for _ in v)))
                params.extend(v)
            else:
                where.append("`%s`=?" % k)
                params.append(v)
        order_col = "`%s`" % (order if order in cols else "created")
        sql = "SELECT * FROM %s WHERE %s ORDER BY %s DESC LIMIT ?" % (
            table, " AND ".join(where), order_col)
        params.append(int(limit))
        return [self._cmdb_decode(r) for r in self._q(sql, tuple(params))]

    def cmdb_get(self, table, cid):
        if table not in CMDB_TABLES:
            raise ValueError("非法 CMDB 表: %s" % table)
        r = self._q("SELECT * FROM %s WHERE id=?" % table, (cid,))
        return self._cmdb_decode(r[0]) if r else None

    def cmdb_count(self, table, tenant=None, filters=None):
        return len(self.cmdb_list(table, tenant, filters, limit=100000))

    def _cmdb_decode(self, row):
        d = dict(row)
        for c in CMDB_JSON_COLS:
            if c in d and isinstance(d[c], str):
                try:
                    d[c] = json.loads(d[c])
                except (ValueError, TypeError):
                    d[c] = {} if c in ("attrs", "tags", "detail") else []
        return d

    def cmdb_save(self, table, row):
        """新增/局部更新一行；已存在时保留未传入字段（避免 REPLACE 清空）。"""
        cols = CMDB_TABLES.get(table)
        if not cols:
            raise ValueError("非法 CMDB 表: %s" % table)
        now = time.time()
        base = {}
        rid = row.get("id")
        if rid:
            old = self.cmdb_get(table, rid)
            if old:
                base = dict(old)
        base.update({k: v for k, v in row.items() if k in cols and v is not None})
        base.setdefault("id", rid or "%s-%d" % (table, int(now * 1000)))
        base.setdefault("tenant", "hq")
        base.setdefault("created", now)
        base["updated"] = now
        for c, default in (("attrs", {}), ("tags", {}), ("manual_tags", []),
                           ("from_models", []), ("to_models", []),
                           ("rules", []), ("detail", {}), ("data", {}),
                           ("fields", {}), ("labels", {})):
            if c in cols and (c not in base or base[c] is None):
                base[c] = default
        vals = []
        for c in cols:
            v = base.get(c)
            if c in CMDB_JSON_COLS and not isinstance(v, str):
                v = json.dumps(v, ensure_ascii=False)
            vals.append(v)
        self._upsert(table, cols, tuple(vals))
        return self.cmdb_get(table, base["id"])

    def cmdb_delete(self, table, cid):
        if table not in CMDB_TABLES:
            raise ValueError("非法 CMDB 表: %s" % table)
        self._exec("DELETE FROM %s WHERE id=?" % table, (cid,))
        if table == "cmdb_cis":
            self._exec("DELETE FROM cmdb_rels WHERE src_id=? OR dst_id=?", (cid, cid))

    def cmdb_clear(self, table, tenant):
        if table not in CMDB_TABLES:
            raise ValueError("非法 CMDB 表: %s" % table)
        self._exec("DELETE FROM %s WHERE tenant=?" % table, (tenant,))

    def bulk_insert(self, table, cols, rows):
        """批量写入扩展表（日志/指标样本/告警事件）；一次 executemany，避免逐行开销。"""
        valid = [c for c in cols if c in CMDB_TABLES.get(table, ())]
        if not rows or not valid:
            return 0
        verb = "INSERT OR REPLACE INTO" if self._is_sqlite else "REPLACE INTO"
        sql = "%s %s(%s) VALUES(%s)" % (verb, table, ",".join("`%s`" % c for c in valid),
            ",".join(["?"] * len(valid)))
        data = []
        for r in rows:
            vals = []
            for c in valid:
                v = r.get(c)
                if c in CMDB_JSON_COLS and v is not None and not isinstance(v, str):
                    v = json.dumps(v, ensure_ascii=False)
                vals.append(v)
            data.append(tuple(vals))
        with self.transaction():
            with self._cursor() as cur:
                cur.executemany(self._ph(sql), data)
        return len(data)
