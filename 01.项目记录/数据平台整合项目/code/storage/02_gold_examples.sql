-- ============================================================================
-- 示例 Gold 表：告警数量 TOP10 / 部门健康度
-- 建表见 01_medallion_ddl.sql；本文件给出“写入(ETL)”与“查询(API)”示例。
-- 口径固化原则（详细设计 8.2）：同一口径在语义层定义一次，大屏/告警/自助复用。
-- ============================================================================

-- 1) 告警数量 TOP10（按 system 聚合当日告警）
--    口径：COUNT(*) 仅统计 Silver 已标准化告警；P1 单独计数；按数量降序排名。
INSERT OVERWRITE lake.gold.alert_top10
SELECT
  '2026-10-29'                                                     AS stat_period,
  'system'                                                         AS dimension,
  system                                                           AS name,
  COUNT(*)                                                         AS alert_count,
  SUM(CASE WHEN alert_level = 'P1' THEN 1 ELSE 0 END)              AS p1_count,
  ROW_NUMBER() OVER (ORDER BY COUNT(*) DESC)                        AS rank_no,
  CURRENT_TIMESTAMP()                                              AS updated_at
FROM lake.silver.alert_std
WHERE CAST(occur_ts AS DATE) = DATE '2026-10-29'
GROUP BY system;

-- 查询：取当日 TOP10（推送监控大屏 / 对外 API）
SELECT name, alert_count, p1_count, rank_no
FROM   lake.gold.alert_top10
WHERE  stat_period = '2026-10-29' AND dimension = 'system'
ORDER  BY rank_no
LIMIT  10;

-- 2) 部门健康度（五维评分；综合分=质量35% 计算20% 存储15% 研发15% 安全15%）
--    质量分来自 metric_std 的 OK 占比；维度部门取自治理层 data_asset。
INSERT OVERWRITE lake.gold.dept_health
WITH alert_agg AS (
  SELECT system, COUNT(*) AS alert_count
  FROM   lake.silver.alert_std
  WHERE  CAST(occur_ts AS DATE) = DATE '2026-10-29'
  GROUP  BY system
),
quality_agg AS (
  SELECT src_system,
         SUM(CASE WHEN quality_flag = 'OK' THEN 1 ELSE 0 END) * 100.0 / COUNT(*) AS quality_score
  FROM   lake.silver.metric_std
  WHERE  CAST(metric_time AS DATE) = DATE '2026-10-29'
  GROUP  BY src_system
)
SELECT
  '2026-10-29'                                                   AS stat_period,
  a.dept                                                         AS dept,
  ROUND(COALESCE(q.quality_score,100.0)*0.35 + 95.0*0.20
        + 90.0*0.15 + 92.0*0.15 + 98.0*0.15, 2)                  AS score,
  COALESCE(al.alert_count, 0)                                    AS alert_count,
  COALESCE(q.quality_score, 100.0)                               AS healthy_pct,
  COALESCE(q.quality_score, 100.0)                               AS quality_score,
  95.0                                                           AS compute_score,
  90.0                                                           AS storage_score,
  92.0                                                           AS dev_score,
  98.0                                                           AS security_score,
  CURRENT_TIMESTAMP()                                            AS updated_at
FROM        governance.data_asset a
LEFT JOIN   alert_agg   al ON al.system     = a.asset_name AND a.layer = 'SILVER'
LEFT JOIN   quality_agg q  ON q.src_system  = a.asset_name
WHERE       a.layer = 'SILVER'
GROUP BY    a.dept, al.alert_count, q.quality_score;

-- 查询：部门健康度排行
SELECT dept, score, quality_score, alert_count
FROM   lake.gold.dept_health
WHERE  stat_period = '2026-10-29'
ORDER  BY score DESC;
