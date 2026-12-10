-- 智能运维监控平台 - MySQL 初始化 Schema
-- 由 docker-compose 的 mysql 服务在首次启动时自动执行（/docker-entrypoint-initdb.d）
-- 应用层 Repo 也会以 IF NOT EXISTS 幂等建表，二者可共存。

CREATE TABLE IF NOT EXISTS tenants(
    id VARCHAR(64) PRIMARY KEY,
    name VARCHAR(255)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS roles(
    name VARCHAR(64) PRIMARY KEY,
    perms TEXT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS users(
    username VARCHAR(64) PRIMARY KEY,
    password TEXT,
    tenant VARCHAR(64),
    roles TEXT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS sessions(
    sid VARCHAR(64) PRIMARY KEY,
    username VARCHAR(64),
    tenant VARCHAR(64),
    exp BIGINT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS rules(
    id VARCHAR(64) PRIMARY KEY,
    name VARCHAR(255),
    target VARCHAR(64),
    metric VARCHAR(32),
    op VARCHAR(8),
    threshold DOUBLE,
    level VARCHAR(16),
    enabled TINYINT,
    action VARCHAR(64)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tickets(
    id VARCHAR(64) PRIMARY KEY,
    tenant VARCHAR(64),
    title VARCHAR(255),
    sys_name VARCHAR(128),
    level VARCHAR(16),
    owner VARCHAR(64),
    status VARCHAR(16),
    created DOUBLE,
    updated DOUBLE,
    alert_id VARCHAR(64),
    history TEXT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS audit(
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    ts DOUBLE,
    username VARCHAR(64),
    action VARCHAR(64),
    detail TEXT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS lake_gold(
    tenant VARCHAR(64),
    ts DOUBLE,
    metrics INT,
    systems INT,
    alerts INT,
    health DOUBLE,
    KEY idx_lake_gold_tenant(tenant)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS user_prefs(
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(64),
    `key` VARCHAR(64),
    value TEXT,
    updated DOUBLE,
    UNIQUE KEY uq_user_prefs(username, `key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
