# -*- coding: utf-8 -*-
"""智能运维实时数据流模块（Kafka + ClickHouse + Iceberg）。

数据流向：
    ┌──────────┐   ┌────────┐   ┌────────────┐   ┌─────────┐
    │ Collector│ → │ Kafka  │ → │ ClickHouse │ → │ Iceberg │
    │ (采集)   │   │ (总线) │   │ (时序存储) │   │ (湖仓)  │
    └──────────┘   └────────┘   └────────────┘   └─────────┘

设计原则：
  1. 所有外部依赖(Kafka/ClickHouse/Iceberg)均为「可选 + 懒加载」。
  2. 任一依赖不可用时，对应组件状态标记为「降级/未启用」，平台主流程不受影响。
  3. 采集到的事件来自 DataStore 中真实、确定性的系统状态(sysState)，非随机噪声。
  4. 自监控 health() 提供统一组件健康模型，供平台「自监控」视图消费。
"""
import os
import time
import json
import socket
import logging
import threading
import urllib.request
import urllib.error
from datetime import datetime, timezone

logger = logging.getLogger("ops.dataflow")

# ----------------------------- 可选依赖（懒导入） -----------------------------
KAFKA_OK = False
CH_OK = False
ICEBERG_OK = False
try:
    from kafka import KafkaProducer, KafkaConsumer
    from kafka.errors import KafkaError
    KAFKA_OK = True
except Exception as e:  # pragma: no cover
    logger.warning("kafka 客户端不可用: %s", e)

# ClickHouse 客户端使用标准库 urllib 实现，避免第三方驱动（clickhouse_connect）
# 与 ClickHouse 24.x HTTP 接口在建会话阶段不兼容（返回 404）的问题。
CH_OK = True

try:
    from pyiceberg.catalog import load_catalog
    from pyiceberg.schema import Schema as IceSchema
    from pyiceberg.types import (NestedField, StringType, DoubleType,
                                 TimestampType, LongType)
    import pyarrow as pa
    ICEBERG_OK = True
except Exception as e:  # pragma: no cover
    logger.warning("pyiceberg 客户端不可用: %s", e)


# ----------------------------- 默认配置 -----------------------------
DEFAULT_CONFIG = [
    {"grp": "dataflow", "key": "enabled", "value": "1", "val_type": "bool",
     "desc": "是否启用实时数据流(Kafka→ClickHouse→Iceberg)"},
    {"grp": "dataflow", "key": "kafka_brokers", "value": "127.0.0.1:9092", "val_type": "text",
     "desc": "Kafka 引导地址(bootstrap servers)"},
    {"grp": "dataflow", "key": "topic_metrics", "value": "ops.metrics", "val_type": "text",
     "desc": "指标事件 Topic"},
    {"grp": "dataflow", "key": "topic_alerts", "value": "ops.alerts", "val_type": "text",
     "desc": "告警事件 Topic"},
    {"grp": "dataflow", "key": "ch_host", "value": "127.0.0.1", "val_type": "text",
     "desc": "ClickHouse HTTP 地址"},
    {"grp": "dataflow", "key": "ch_port", "value": "8123", "val_type": "int",
     "desc": "ClickHouse HTTP 端口"},
    {"grp": "dataflow", "key": "ch_user", "value": "default", "val_type": "text", "desc": "ClickHouse 用户"},
    {"grp": "dataflow", "key": "ch_pass", "value": "", "val_type": "text", "secret": 1, "desc": "ClickHouse 密码"},
    {"grp": "dataflow", "key": "ch_db", "value": "ops", "val_type": "text", "desc": "ClickHouse 库名"},
    {"grp": "dataflow", "key": "iceberg_warehouse", "value": "data/iceberg_warehouse",
     "val_type": "text", "desc": "Iceberg 本地文件仓路径(生产建议指向 MinIO/S3)"},
    {"grp": "dataflow", "key": "iceberg_catalog", "value": "data/iceberg_catalog.db",
     "val_type": "text", "desc": "Iceberg 元数据目录(sqlite)"},
    {"grp": "dataflow", "key": "collector_interval", "value": "5", "val_type": "int",
     "desc": "采集调度周期(秒，兼容旧配置)"},
    {"grp": "dataflow", "key": "collect_tick", "value": "2", "val_type": "int",
     "desc": "采集调度粒度(秒)：每隔多久检查一次哪些采集任务到期"},
    {"grp": "dataflow", "key": "task_default_interval", "value": "60", "val_type": "int",
     "desc": "未配置任务的默认采集间隔(秒)"},
    {"grp": "dataflow", "key": "iceberg_interval", "value": "60", "val_type": "int",
     "desc": "Iceberg 快照周期(秒)"},
    {"grp": "dataflow", "key": "retention_days", "value": "30", "val_type": "int",
     "desc": "指标保留天数"},
]

STATUS_CODE = {"正常": 0, "预警": 1, "告警": 2, "离线": 3}


def _now_ms():
    return int(time.time() * 1000)


def _utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


class _ClickHouseClient:
    """基于标准库 urllib 的极简 ClickHouse HTTP 客户端（仅覆盖本项目所需能力）。

    仅依赖 stdlib，请求格式与 curl 完全一致，规避第三方驱动兼容性问题。
    """

    def __init__(self, host, port, user="default", password="", database="default", timeout=15):
        self.base = "http://%s:%s/" % (host, port)
        self.database = database
        self.user = user
        self.password = password
        self.timeout = timeout

    def _post(self, sql):
        from urllib.parse import urlencode
        params = {"database": self.database, "query": sql}
        url = self.base + "?" + urlencode(params)
        req = urllib.request.Request(url, data=b"", method="POST")
        if self.user:
            import base64
            token = base64.b64encode(
                ("%s:%s" % (self.user, self.password)).encode("utf-8")).decode("ascii")
            req.add_header("Authorization", "Basic %s" % token)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "ignore")
            except Exception:
                pass
            raise RuntimeError("ClickHouse HTTP %s: %s" % (e.code, body[:400]))

    def command(self, sql):
        """执行 DDL/管理语句，返回响应文本。"""
        return self._post(sql)

    def query(self, sql):
        """执行查询，返回带 result_rows（list[tuple]）的对象。"""
        if "FORMAT" not in sql.upper():
            sql = sql + " FORMAT JSONCompact"
        import json as _json
        text = self._post(sql)
        try:
            obj = _json.loads(text)
        except Exception:
            return _QueryResult([])
        meta = obj.get("meta", []) or []
        cols = [m.get("name") for m in meta]
        data = obj.get("data", []) or []
        rows = []
        for row in data:
            if isinstance(row, dict):
                rows.append(tuple(row.get(c) for c in cols))
            else:  # JSONCompact: data 为数组的数组
                rows.append(tuple(row))
        return _QueryResult(rows)

    def insert(self, table, rows, column_names):
        """批量 INSERT。rows 为元组列表，顺序与 column_names 对应。"""
        if not rows:
            return
        cols = ",".join(column_names)
        parts = []
        for r in rows:
            vals = []
            for v in r:
                if v is None:
                    vals.append("NULL")
                elif isinstance(v, bool):
                    vals.append("1" if v else "0")
                elif isinstance(v, (int, float)):
                    vals.append(str(v))
                else:
                    s = str(v).replace("'", "\\'")
                    vals.append("'%s'" % s)
            parts.append("(" + ",".join(vals) + ")")
        sql = "INSERT INTO %s (%s) VALUES %s" % (table, cols, ",".join(parts))
        self._post(sql)


class _QueryResult:
    def __init__(self, rows):
        self.result_rows = rows


class DataFlowManager:
    """实时数据流编排器：采集 → Kafka → ClickHouse → Iceberg。"""

    def __init__(self, repo=None, store=None, iam=None, base_dir=None):
        self.repo = repo
        self.store = store
        self.iam = iam
        self.base_dir = base_dir or os.getcwd()
        self.cfg = self._load_cfg()
        self.lock = threading.RLock()
        self._kafka = None
        self._ch = None
        self._ice_catalog = None
        self._stop = threading.Event()
        self._threads = []
        self.tenant = "hq"  # 默认主租户
        # 采集任务联动：被暂停/异常的系统在此集合中，collect_once 会跳过（按租户隔离）
        self.paused_systems = set()          # {(tenant, sys_name)}
        self.paused_lock = threading.RLock()
        # 按任务独立调度：每个系统有自己的采集间隔、上次采集时间与累计次数
        self.task_intervals = {}             # {(tenant, sys_name): int 秒}
        self.last_collect_at = {}            # {(tenant, sys_name): epoch 秒}
        self.collect_counts = {}             # {(tenant, sys_name): int 次}
        # 运行时指标（自监控消费）
        self.stats = {
            "running": False,
            "enabled": self.cfg.get("enabled", "1") == "1",
            "last_collect_ts": 0,
            "last_kafka_ts": 0,
            "last_ch_ts": 0,
            "last_iceberg_ts": 0,
            "kafka_produced": 0,
            "kafka_consumed": 0,
            "ch_metrics_rows": 0,
            "ch_alerts_rows": 0,
            "iceberg_metrics_rows": 0,
            "errors": 0,
            "lag": 0,
            "throughput": 0,
            "last_skipped": 0,      # 最近一次采集因任务暂停而跳过的系统数
            "paused_count": 0,      # 当前被暂停采集的系统数
            "last_deferred": 0,     # 最近一次调度因间隔未到期而延后的系统数
            "last_produced": 0,     # 最近一次调度实际产生的事件数
            "last_round_ts": 0,     # 最近一次调度时间
            "rounds": 0,            # 进程启动以来的调度轮次
            "scheduled_collects": 0,  # 按任务间隔真实触发的系统采集累计次数
        }
        self._ch_batch = []
        self._ch_batch_lock = threading.Lock()
        self._batch_count = 0

    # --------------------------- 配置 ---------------------------
    def _load_cfg(self):
        cfg = {d["key"]: d["value"] for d in DEFAULT_CONFIG}
        if self.repo is not None:
            try:
                for row in self.repo.list_configs("dataflow"):
                    cfg[row["key"]] = row["value"]
            except Exception as e:
                logger.warning("读取数据流配置失败，使用默认值: %s", e)
        return cfg

    def reload_cfg(self):
        self.cfg = self._load_cfg()
        self.stats["enabled"] = self.cfg.get("enabled", "1") == "1"

    # --------------------------- 懒连接 ---------------------------
    def kafka_producer(self):
        if not KAFKA_OK or not self.stats["enabled"]:
            return None
        if self._kafka is None:
            try:
                self._kafka = KafkaProducer(
                    bootstrap_servers=self.cfg["kafka_brokers"].split(","),
                    value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode("utf-8"),
                    acks=1, retries=3, linger_ms=50,
                    request_timeout_ms=5000,
                )
            except Exception as e:
                logger.warning("Kafka 生产者连接失败: %s", e)
                self._kafka = None
        return self._kafka

    def ch_client(self):
        if not CH_OK or not self.stats["enabled"]:
            return None
        if self._ch is None:
            try:
                self._ch = _ClickHouseClient(
                    host=self.cfg["ch_host"], port=int(self.cfg["ch_port"]),
                    user=self.cfg["ch_user"], password=self.cfg["ch_pass"],
                    database=self.cfg["ch_db"],
                )
                self._ensure_ch_schema()
            except Exception as e:
                logger.warning("ClickHouse 连接失败: %s", e)
                self._ch = None
        return self._ch

    def _ensure_ch_schema(self):
        client = self._ch
        if client is None:
            return
        client.command("""
            CREATE TABLE IF NOT EXISTS metrics (
                ts Int64,
                tenant String,
                system String,
                dept String,
                metric String,
                value Float64,
                status String,
                health Float64
            ) ENGINE = MergeTree ORDER BY (tenant, system, ts)
        """)
        client.command("""
            CREATE TABLE IF NOT EXISTS alerts (
                ts Int64,
                tenant String,
                system String,
                level String,
                message String
            ) ENGINE = MergeTree ORDER BY (tenant, ts)
        """)

    def ice_catalog(self):
        if not ICEBERG_OK or not self.stats["enabled"]:
            return None
        if self._ice_catalog is None:
            try:
                warehouse = os.path.join(self.base_dir, self.cfg["iceberg_warehouse"])
                catalog_db = os.path.join(self.base_dir, self.cfg["iceberg_catalog"])
                os.makedirs(warehouse, exist_ok=True)
                os.makedirs(os.path.dirname(catalog_db), exist_ok=True)
                self._ice_catalog = load_catalog(
                    "ops",
                    **{
                        "type": "sql",
                        "uri": "sqlite:///%s" % catalog_db,
                        "warehouse": warehouse,
                    })
                self._ensure_ice_tables()
            except Exception as e:
                logger.warning("Iceberg 目录加载失败: %s", e)
                self._ice_catalog = None
        return self._ice_catalog

    def _ice_schema(self):
        return IceSchema(
            NestedField(1, "ts", TimestampType(), required=False),
            NestedField(2, "tenant", StringType(), required=False),
            NestedField(3, "system", StringType(), required=False),
            NestedField(4, "dept", StringType(), required=False),
            NestedField(5, "metric", StringType(), required=False),
            NestedField(6, "value", DoubleType(), required=False),
            NestedField(7, "status", StringType(), required=False),
            NestedField(8, "health", DoubleType(), required=False),
        )

    def _ensure_ice_tables(self):
        cat = self._ice_catalog
        if cat is None:
            return
        try:
            try:
                cat.create_namespace("default")
            except Exception:
                pass
            if "default.metrics" not in cat.list_tables("default"):
                cat.create_table("default.metrics", self._ice_schema())
        except Exception as e:
            logger.warning("Iceberg 建表失败: %s", e)

    # --------------------------- 采集任务联动 ---------------------------
    def sync_collect_tasks(self, tenant=None):
        """从持久化任务表重建「暂停系统」集合与「各系统采集间隔」（新建/编辑/删除后调用）。

        两件事同时下发到采集器：
        1) 任务状态非「采集中」的系统不再产生采集事件；
        2) 任务的 interval 成为该系统独立的采集周期，collect_once 按到期时间判定。
        """
        tenant = tenant or self.tenant
        paused = set()
        intervals = {}
        if self.repo is not None:
            try:
                for c in self.repo.list_collect_tasks(tenant):
                    key = (tenant, c.get("sys_name", ""))
                    if c.get("status") != "采集中":
                        paused.add(key)
                    try:
                        intervals[key] = max(1, int(c.get("interval") or 60))
                    except (TypeError, ValueError):
                        intervals[key] = 60
            except Exception as e:
                logger.warning("同步采集任务失败: %s", e)
                return self.stats["paused_count"]
        with self.paused_lock:
            # 只替换本租户条目，保留其他租户（多租户隔离）
            self.paused_systems = {x for x in self.paused_systems if x[0] != tenant} | paused
            self.stats["paused_count"] = len(self.paused_systems)
        old_intervals = {k: v for k, v in self.task_intervals.items() if k[0] == tenant}
        self.task_intervals = {k: v for k, v in self.task_intervals.items()
                               if k[0] != tenant}
        self.task_intervals.update(intervals)
        # 间隔被改小时立即生效：把上次采集时间等效前移，无需再等完旧的周期
        for key, new_iv in intervals.items():
            old_iv = old_intervals.get(key)
            if old_iv and new_iv < old_iv and self.last_collect_at.get(key):
                self.last_collect_at[key] = max(
                    0, self.last_collect_at[key] - old_iv + new_iv)
        # 任务被删除后清掉残留的调度状态，避免 collect_detail 出现孤儿系统
        live = {k for k in intervals}
        for key in list(self.last_collect_at) + list(self.collect_counts):
            if key[0] == tenant and key not in live:
                self.last_collect_at.pop(key, None)
                self.collect_counts.pop(key, None)
        return len(paused)

    def set_collect_enabled(self, sys_name, enabled, tenant=None):
        """单独启停某系统的采集，供启停接口实时下发。"""
        tenant = tenant or self.tenant
        key = (tenant, sys_name)
        with self.paused_lock:
            if enabled:
                self.paused_systems.discard(key)
                # 恢复后让下一个调度 tick 立即采一次，无需再等一个完整间隔
                self.last_collect_at.pop(key, None)
            else:
                self.paused_systems.add(key)
            self.stats["paused_count"] = len(self.paused_systems)
        return enabled

    def set_task_interval(self, sys_name, interval, tenant=None):
        """编辑任务间隔后实时下发；间隔变小时让下一次调度尽快到期。"""
        tenant = tenant or self.tenant
        key = (tenant, sys_name)
        try:
            iv = max(1, int(interval))
        except (TypeError, ValueError):
            iv = 60
        old = self.task_intervals.get(key)
        self.task_intervals[key] = iv
        if old is not None and iv < old:
            last = self.last_collect_at.get(key, 0)
            self.last_collect_at[key] = max(0, last - old + iv)
        return iv

    def _tick_seconds(self):
        """调度粒度：collect_tick 优先，兼容旧的 collector_interval；限制 1~30 秒。"""
        try:
            v = int(self.cfg.get("collect_tick") or self.cfg.get("collector_interval") or 2)
        except (TypeError, ValueError):
            v = 2
        return max(1, min(v, 30))

    def _default_interval(self):
        try:
            return max(1, int(self.cfg.get("task_default_interval") or 60))
        except (TypeError, ValueError):
            return 60

    def is_collect_paused(self, sys_name, tenant=None):
        tenant = tenant or self.tenant
        with self.paused_lock:
            return (tenant, sys_name) in self.paused_systems

    def collect_runtime(self, tenant=None):
        """供 API / 视图读取的采集器联动 + 独立调度状态。"""
        tenant = tenant or self.tenant
        with self.paused_lock:
            names = sorted(n for t, n in self.paused_systems if t == tenant)
        now = time.time()
        default_iv = self._default_interval()
        next_due, due_now = None, 0
        for (t, name), last in list(self.last_collect_at.items()):
            if t != tenant or name in names or not last:
                continue
            iv = self.task_intervals.get((t, name), default_iv)
            left = last + iv - now
            if left <= 0:
                due_now += 1
                next_due = 0
            elif next_due is None or left < next_due:
                next_due = round(left, 1)
        return {
            "running": self.stats["running"],
            "enabled": self.stats["enabled"],
            "paused_count": len(names),
            "paused_systems": names,
            "last_skipped": self.stats.get("last_skipped", 0),
            "last_collect_ts": self.stats["last_collect_ts"],
            "kafka_produced": self.stats["kafka_produced"],
            "tick_seconds": self._tick_seconds(),
            "default_interval": default_iv,
            "interval_tasks": len([1 for k in self.task_intervals if k[0] == tenant]),
            "last_deferred": self.stats.get("last_deferred", 0),
            "last_produced": self.stats.get("last_produced", 0),
            "last_round_ts": self.stats.get("last_round_ts", 0),
            "rounds": self.stats.get("rounds", 0),
            "scheduled_collects": self.stats.get("scheduled_collects", 0),
            "due_now": due_now,
            "next_due_seconds": 0 if next_due is None else next_due,
        }

    def collect_detail(self, tenant=None):
        """逐系统的真实调度明细，供采集管理页展示（不落库，来自采集器运行时）。"""
        tenant = tenant or self.tenant
        now = time.time()
        default_iv = self._default_interval()
        with self.paused_lock:
            paused = {n for t, n in self.paused_systems if t == tenant}
        keys = set(self.task_intervals) | set(self.last_collect_at) | set(self.collect_counts)
        out = {}
        for key in keys:
            if key[0] != tenant:
                continue
            name = key[1]
            iv = self.task_intervals.get(key, default_iv)
            last = self.last_collect_at.get(key, 0)
            is_paused = name in paused
            out[name] = {
                "interval": iv,
                "last": last,
                "count": self.collect_counts.get(key, 0),
                "due_in": 0 if is_paused else (max(0, round(last + iv - now)) if last else 0),
                "paused": is_paused,
            }
        return out

    # --------------------------- 采集 → Kafka ---------------------------
    def collect_once(self, tenant=None, force=False):
        """读取 DataStore 中真实系统状态，按「每个采集任务自己的间隔」发布事件到 Kafka。

        force=True（手动「立即采集一次」）时忽略间隔，让所有未暂停系统立即采集；
        后台调度循环则用 force=False，只有到期系统真正产生事件。
        """
        tenant = tenant or self.tenant
        if not self.stats["enabled"] or self.store is None:
            return 0
        producer = self.kafka_producer()
        # 无 Kafka 时（未安装 kafka 客户端或 Broker 不可达）直接写入 ClickHouse，
        # 作为轻量降级模式，保证实时数据流管线（采集→ClickHouse）仍然可用。
        direct = (producer is None)
        n = 0
        skipped = 0
        deferred = 0
        due_names = []
        now_s = time.time()
        now = _now_ms()
        default_iv = self._default_interval()
        try:
            for s in self.store.systems(tenant):
                d = s.to_dict()
                name = d["name"]
                key = (tenant, name)
                # 采集任务被暂停/标记异常时，该系统不产生任何采集事件
                if self.is_collect_paused(name, tenant):
                    skipped += 1
                    continue
                # 按任务独立调度：未到自身间隔的系统本轮不采集
                iv = max(1, int(self.task_intervals.get(key, default_iv) or default_iv))
                last = self.last_collect_at.get(key, 0)
                if not force and last and (now_s - last) < iv:
                    deferred += 1
                    continue
                ev = {
                    "ts": now, "tenant": tenant, "system": name,
                    "dept": d["dept"], "metric": "alerts",
                    "value": d["alerts"], "status": d["status"], "health": d["health"],
                }
                if direct:
                    self._route_to_ch(self.cfg["topic_metrics"], ev)
                else:
                    producer.send(self.cfg["topic_metrics"], ev)
                n += 1
                # 异常系统额外产生告警事件
                if d["status"] in ("预警", "告警", "离线"):
                    aev = {
                        "ts": now, "tenant": tenant, "system": name,
                        "level": d["status"], "message": "%s 状态:%s 告警数:%s" % (
                            name, d["status"], d["alerts"]),
                    }
                    if direct:
                        self._route_to_ch(self.cfg["topic_alerts"], aev)
                    else:
                        producer.send(self.cfg["topic_alerts"], aev)
                    n += 1
                self.last_collect_at[key] = now_s
                self.collect_counts[key] = self.collect_counts.get(key, 0) + 1
                due_names.append(name)
            if producer is not None:
                producer.flush()
            # 批量回写「最近采集时间」，让列表页与数据库快照也反映真实调度
            if due_names and self.repo is not None:
                try:
                    self.repo.touch_collect_tasks(tenant, due_names, now_s)
                except Exception as e:
                    logger.warning("回写采集时间失败: %s", e)
            with self.lock:
                self.stats["last_collect_ts"] = now_s
                self.stats["kafka_produced"] += n
                self.stats["last_kafka_ts"] = now_s
                self.stats["last_skipped"] = skipped
                self.stats["last_deferred"] = deferred
                self.stats["last_produced"] = n
                self.stats["last_round_ts"] = now_s
                self.stats["rounds"] += 1
                self.stats["scheduled_collects"] += len(due_names)
            return n
        except Exception as e:
            logger.warning("采集发布失败: %s", e)
            with self.lock:
                self.stats["errors"] += 1
            return 0

    # --------------------------- Kafka → ClickHouse ---------------------------
    def _consume_loop(self):
        producer = self.kafka_producer()
        if producer is None:
            return
        try:
            consumer = KafkaConsumer(
                self.cfg["topic_metrics"], self.cfg["topic_alerts"],
                bootstrap_servers=self.cfg["kafka_brokers"].split(","),
                auto_offset_reset="latest", enable_auto_commit=True,
                group_id="ops-dataflow",
                value_deserializer=lambda v: json.loads(v.decode("utf-8")),
                consumer_timeout_ms=2000,
            )
        except Exception as e:
            logger.warning("Kafka 消费者创建失败: %s", e)
            return
        while not self._stop.is_set():
            try:
                for msg in consumer:
                    if self._stop.is_set():
                        break
                    self._route_to_ch(msg.topic, msg.value)
                    with self.lock:
                        self.stats["kafka_consumed"] += 1
            except Exception as e:
                logger.warning("消费循环异常: %s", e)
                time.sleep(2)
        try:
            consumer.close()
        except Exception:
            pass

    def _route_to_ch(self, topic, ev):
        client = self.ch_client()
        if client is None:
            return
        with self._ch_batch_lock:
            if topic == self.cfg["topic_metrics"]:
                self._ch_batch.append((
                    int(ev.get("ts", _now_ms())), ev.get("tenant", ""),
                    ev.get("system", ""), ev.get("dept", ""),
                    ev.get("metric", ""), float(ev.get("value", 0)),
                    ev.get("status", ""), float(ev.get("health", 0)),
                ))
            else:
                self._ch_batch.append((
                    int(ev.get("ts", _now_ms())), ev.get("tenant", ""),
                    ev.get("system", ""), ev.get("level", ""),
                    ev.get("message", ""),
                ))
        self._flush_ch_if_needed()

    def _flush_ch_if_needed(self):
        with self._ch_batch_lock:
            if len(self._ch_batch) < 50:
                return
            batch = self._ch_batch
            self._ch_batch = []
        self._flush_ch(batch)

    def _flush_ch(self, batch):
        if not batch:
            return
        client = self.ch_client()
        if client is None:
            return
        m_rows, a_rows = [], []
        for r in batch:
            if len(r) == 8:
                m_rows.append(r)
            elif len(r) == 5:
                a_rows.append(r)
        try:
            if m_rows:
                client.insert("metrics", m_rows,
                              column_names=["ts", "tenant", "system", "dept",
                                            "metric", "value", "status", "health"])
            if a_rows:
                client.insert("alerts", a_rows,
                              column_names=["ts", "tenant", "system", "level", "message"])
            with self.lock:
                self.stats["last_ch_ts"] = time.time()
                self.stats["ch_metrics_rows"] += len(m_rows)
                self.stats["ch_alerts_rows"] += len(a_rows)
        except Exception as e:
            logger.warning("ClickHouse 写入失败: %s", e)
            with self.lock:
                self.stats["errors"] += 1
            # 回退进缓冲，下次重试
            with self._ch_batch_lock:
                self._ch_batch.extend(batch)

    # --------------------------- ClickHouse → Iceberg ---------------------------
    def _iceberg_loop(self):
        interval = max(10, int(self.cfg.get("iceberg_interval", "60")))
        while not self._stop.is_set():
            self._stop.wait(interval)
            if self._stop.is_set():
                break
            self._snapshot_to_iceberg()

    def _snapshot_to_iceberg(self):
        cat = self.ice_catalog()
        if cat is None:
            return
        try:
            client = self.ch_client()
            if client is None:
                return
            rows = client.query(
                "SELECT ts, tenant, system, dept, metric, value, status, health "
                "FROM metrics ORDER BY ts DESC LIMIT 5000").result_rows
            if not rows:
                return
            import datetime as _dt

            def _to_dt(v):
                if v is None:
                    return None
                try:
                    return _dt.datetime.fromtimestamp(int(v) / 1000.0, tz=_dt.timezone.utc)
                except Exception:
                    return None

            records = []
            for r in rows:
                records.append({
                    "ts": _to_dt(r[0]),
                    "tenant": r[1], "system": r[2], "dept": r[3],
                    "metric": r[4], "value": float(r[5] if r[5] is not None else 0),
                    "status": r[6], "health": float(r[7] if r[7] is not None else 0),
                })
            pa_tbl = pa.Table.from_pylist(
                records,
                schema=cat.load_table("default.metrics").schema().as_arrow())
            cat.load_table("default.metrics").append(pa_tbl)
            with self.lock:
                self.stats["last_iceberg_ts"] = time.time()
                self.stats["iceberg_metrics_rows"] += len(rows)
        except Exception as e:
            logger.warning("Iceberg 快照失败: %s", e)
            with self.lock:
                self.stats["errors"] += 1

    # --------------------------- 主循环 ---------------------------
    def _collector_loop(self):
        # 调度循环只负责「按粒度检查到期」，各系统真正多久采一次由任务 interval 决定。
        # 每轮重新读配置，配置中心修改 collect_tick 后无需重启即可生效。
        while not self._stop.is_set():
            tick = self._tick_seconds()
            self.collect_once()
            self._flush_ch(self._drain_batch())
            self._stop.wait(tick)

    def _drain_batch(self):
        with self._ch_batch_lock:
            b = self._ch_batch
            self._ch_batch = []
        return b

    # --------------------------- 生命周期 ---------------------------
    def start(self):
        if not self.stats["enabled"]:
            logger.info("数据流未启用，跳过启动")
            return
        if self._threads:
            return
        self._stop.clear()
        # 从持久化任务表恢复暂停状态（服务重启后启停设置不丢失）
        self.sync_collect_tasks()
        # 采集 + 落库线程
        t1 = threading.Thread(target=self._collector_loop, name="df-collector", daemon=True)
        # 消费线程
        t2 = threading.Thread(target=self._consume_loop, name="df-consumer", daemon=True)
        # Iceberg 快照线程
        t3 = threading.Thread(target=self._iceberg_loop, name="df-iceberg", daemon=True)
        for t in (t1, t2, t3):
            t.start()
            self._threads.append(t)
        with self.lock:
            self.stats["running"] = True
        logger.info("数据流管理器已启动 (Kafka/ClickHouse/Iceberg)")

    def stop(self):
        self._stop.set()
        for t in self._threads:
            try:
                t.join(timeout=3)
            except Exception:
                pass
        self._threads = []
        with self.lock:
            self.stats["running"] = False

    # --------------------------- 自监控健康模型 ---------------------------
    def _ping(self, host, port, timeout=2):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect((host, int(port)))
            return True
        except Exception:
            return False
        finally:
            s.close()

    def health(self):
        """返回统一组件健康模型，供自监控视图消费。"""
        comps = []
        # 平台服务自身
        comps.append({
            "name": "平台服务", "type": "服务", "status": "健康",
            "health": 1.0, "detail": "HTTP 服务运行中", "last_check": time.time(),
        })
        # 数据库(平台主库)
        db_ok = False
        try:
            if self.repo is not None:
                self.repo._q("SELECT 1")
                db_ok = True
        except Exception:
            db_ok = False
        comps.append({
            "name": "主数据库", "type": "存储",
            "status": "健康" if db_ok else "异常",
            "health": 1.0 if db_ok else 0.0,
            "detail": "平台业务库(SQLite/MySQL)", "last_check": time.time(),
        })
        # Kafka
        kafka_enabled = self.stats["enabled"] and KAFKA_OK
        if not kafka_enabled:
            comps.append({"name": "Kafka 消息总线", "type": "中间件",
                          "status": "未启用(直写CH)",
                          "health": 0.0, "detail": "数据流直接写入 ClickHouse", "last_check": time.time()})
        else:
            ok = self._ping(self.cfg["kafka_brokers"].split(":")[0],
                            int(self.cfg["kafka_brokers"].split(":")[1] or 9092))
            comps.append({
                "name": "Kafka 消息总线", "type": "中间件",
                "status": "健康" if ok else "降级",
                "health": 1.0 if ok else 0.3,
                "detail": self.cfg["kafka_brokers"], "last_check": time.time(),
            })
        # ClickHouse
        ch_enabled = self.stats["enabled"]
        if not ch_enabled:
            comps.append({"name": "ClickHouse 时序库", "type": "存储", "status": "未启用",
                          "health": 0.0, "detail": "数据流未启用", "last_check": time.time()})
        else:
            ok = self._ping(self.cfg["ch_host"], int(self.cfg["ch_port"]))
            comps.append({
                "name": "ClickHouse 时序库", "type": "存储",
                "status": "健康" if ok else "降级",
                "health": 1.0 if ok else 0.3,
                "detail": "%s:%s/%s" % (self.cfg["ch_host"], self.cfg["ch_port"], self.cfg["ch_db"]),
                "last_check": time.time(),
            })
        # Iceberg
        if not ch_enabled:
            comps.append({"name": "Iceberg 湖仓", "type": "存储", "status": "未启用",
                          "health": 0.0, "detail": "数据流未启用", "last_check": time.time()})
        else:
            ok = ICEBERG_OK
            comps.append({
                "name": "Iceberg 湖仓", "type": "存储",
                "status": "健康" if ok else "降级",
                "health": 1.0 if ok else 0.3,
                "detail": self.cfg["iceberg_warehouse"], "last_check": time.time(),
            })
        # 数据流管道整体
        if not ch_enabled:
            pipe_status, pipe_health = "未启用", 0.0
        else:
            now = time.time()
            fresh = (now - self.stats["last_collect_ts"] < 120 and
                     now - self.stats["last_ch_ts"] < 120)
            pipe_status = "健康" if fresh else "降级"
            pipe_health = 1.0 if fresh else 0.4
        comps.append({
            "name": "数据流管道", "type": "管道",
            "status": pipe_status, "health": pipe_health,
            "detail": "采集→Kafka→ClickHouse→Iceberg", "last_check": time.time(),
        })
        return comps

    def snapshot(self):
        """供视图读取的运行态指标快照。"""
        with self.lock:
            return dict(self.stats)
