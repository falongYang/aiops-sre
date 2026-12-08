# -*- coding: utf-8 -*-
"""平台扩展·核心层：通用实体存储、真实日志中心、以监控对象实例为主的指标体系。

设计要点：
  - 配置类对象统一落在 ext_entities（kind 区分），复用 Repo.cmdb_* 的双后端 JSON 读写；
  - 高频数据（日志、指标样本、告警事件）用专用表 + SQL 过滤，结构化字段存 JSON 文本；
  - 所有示例数据由 DataStore 的真实 65 套系统确定性派生，不是随机数示意。
"""
import hashlib
import json
import math
import re
import time

LEVELS = ("紧急", "严重", "一般", "提示")
LOG_LEVELS = ("INFO", "WARN", "ERROR", "DEBUG", "FATAL")

# ---------------------------------------------------------------------------
# 日志接入方式 / 告警接入方式（供控制台展示与表单渲染）
# ---------------------------------------------------------------------------
LOG_INGEST_KINDS = [
    {"key": "filebeat", "name": "Filebeat 文件采集", "icon": "📄", "desc": "采集应用落盘日志，支持多行合并与断点续传",
     "fields": [{"key": "paths", "title": "日志路径", "default": "/var/log/app/*.log"},
                {"key": "multiline", "title": "多行合并", "default": r"^\d{4}-\d{2}-\d{2}"},
                {"key": "encoding", "title": "编码", "default": "utf-8"}]},
    {"key": "syslog", "name": "Syslog / Rsyslog", "icon": "🖥️", "desc": "接收标准 syslog UDP/TCP 流，解析 RFC3164/5424",
     "fields": [{"key": "host", "title": "监听地址", "default": "0.0.0.0"},
                {"key": "port", "title": "端口", "default": "514"},
                {"key": "protocol", "title": "协议", "default": "udp"}]},
    {"key": "kafka", "name": "Kafka 消息流", "icon": "🌊", "desc": "订阅 Kafka Topic 消费日志，按分区保存消费位点",
     "fields": [{"key": "brokers", "title": "Broker", "default": "127.0.0.1:9092"},
                {"key": "topic", "title": "Topic", "default": "ops-logs"},
                {"key": "group", "title": "消费组", "default": "ops-log-center"}]},
    {"key": "http", "name": "HTTP API 推送", "icon": "🌐", "desc": "应用通过 /api/ext/log/push 直接批量推送 JSON 日志",
     "fields": [{"key": "token", "title": "接入令牌", "default": "ops-log-token"},
                {"key": "batch", "title": "单批上限", "default": "500"}]},
    {"key": "sdk", "name": "应用 SDK 埋点", "icon": "🧩", "desc": "Java/Go Agent 自动采集 Trace 与结构化字段",
     "fields": [{"key": "lang", "title": "语言", "default": "Java"},
                {"key": "sample_rate", "title": "采样率", "default": "1.0"}]},
    {"key": "otel", "name": "OpenTelemetry", "icon": "🔭", "desc": "OTLP 协议接收日志，自动关联 TraceID/SpanID",
     "fields": [{"key": "endpoint", "title": "OTLP 端点", "default": "http://127.0.0.1:4318"},
                {"key": "resource", "title": "资源属性", "default": "service.name"}]},
    {"key": "database", "name": "数据库增量读取", "icon": "🗄️", "desc": "按自增 ID / 更新时间增量拉取业务日志表",
     "fields": [{"key": "dsn", "title": "连接串", "default": "mysql://ops@127.0.0.1:3306/ops"},
                {"key": "table", "title": "表名", "default": "biz_operation_log"},
                {"key": "inc_col", "title": "增量列", "default": "updated_at"}]},
]

ALERT_INGEST_KINDS = [
    {"key": "webhook", "name": "通用 Webhook", "icon": "🪝", "desc": "POST JSON 到 /api/ext/alert/push，支持签名校验",
     "fields": [{"key": "token", "title": "接入令牌", "default": "ops-alert-token", "required": True},
                {"key": "secret", "title": "签名密钥", "default": "", "type": "password"},
                {"key": "sign_header", "title": "签名请求头", "default": "X-Ops-Sign"},
                {"key": "batch_max", "title": "单批上限", "default": "500", "type": "number"}]},
    {"key": "prometheus", "name": "Prometheus Alertmanager", "icon": "🔥", "desc": "接收 Alertmanager v2 webhook，自动映射 labels",
     "fields": [{"key": "endpoint", "title": "回调路径", "default": "/api/ext/alert/push", "required": True},
                {"key": "route_by", "title": "路由标签", "default": "service", "hint": "用哪个 label 映射业务系统"},
                {"key": "severity_map", "title": "级别映射", "default": "critical:紧急,warning:一般"},
                {"key": "token", "title": "接入令牌", "default": "ops-promo-token"}]},
    {"key": "zabbix", "name": "Zabbix", "icon": "📟", "desc": "通过 Media Type 脚本推送触发器告警",
     "fields": [{"key": "api_url", "title": "Zabbix API", "default": "http://127.0.0.1/api_jsonrpc.php", "required": True},
                {"key": "api_token", "title": "API Token", "default": "", "type": "password"},
                {"key": "poll_interval", "title": "轮询间隔(秒)", "default": "60", "type": "number"},
                {"key": "min_severity", "title": "最低级别", "default": "一般", "type": "select",
                 "options": ["一般", "严重", "紧急"]}]},
    {"key": "email", "name": "邮件网关", "icon": "✉️", "desc": "解析监控邮件主题/正文生成告警事件",
     "fields": [{"key": "imap_host", "title": "IMAP 主机", "default": "imap.ops.local", "required": True},
                {"key": "imap_port", "title": "端口", "default": "993", "type": "number"},
                {"key": "mailbox", "title": "收件箱", "default": "INBOX"},
                {"key": "subject_pattern", "title": "主题匹配", "default": "(?i)\\[alert\\]"}]},
    {"key": "kafka", "name": "Kafka 告警流", "icon": "🌊", "desc": "消费统一告警 Topic，支持多租户标签路由",
     "fields": [{"key": "brokers", "title": "Broker", "default": "127.0.0.1:9092", "required": True},
                {"key": "topic", "title": "Topic", "default": "ops-alerts"},
                {"key": "group", "title": "消费组", "default": "ops-alert-center"},
                {"key": "offset", "title": "位点策略", "default": "latest", "type": "select",
                 "options": ["latest", "earliest"]}]},
    {"key": "snmp", "name": "SNMP Trap", "icon": "📡", "desc": "接收网络设备 Trap，映射 OID 到标准告警字段",
     "fields": [{"key": "listen_host", "title": "监听地址", "default": "0.0.0.0"},
                {"key": "port", "title": "端口", "default": "162", "type": "number"},
                {"key": "community", "title": "Community", "default": "public"},
                {"key": "version", "title": "SNMP 版本", "default": "v2c", "type": "select",
                 "options": ["v1", "v2c", "v3"]}]},
    {"key": "cloud", "name": "云监控同步", "icon": "☁️", "desc": "对接云监控告警回调，自动归一化级别与资源",
     "fields": [{"key": "provider", "title": "云厂商", "default": "阿里云", "type": "select",
                 "options": ["阿里云", "腾讯云", "华为云", "AWS"]},
                {"key": "region", "title": "地域", "default": "cn-beijing"},
                {"key": "secret_key", "title": "回调密钥", "default": "", "type": "password"},
                {"key": "sync_interval", "title": "同步间隔(秒)", "default": "120", "type": "number"}]},
    {"key": "api", "name": "业务自研 API", "icon": "🔌", "desc": "业务系统直接调用接入 API 上报自定义告警",
     "fields": [{"key": "token", "title": "接入令牌", "default": "ops-api-token", "required": True},
                {"key": "path", "title": "上报路径", "default": "/api/ext/alert/push"},
                {"key": "rate_limit", "title": "限流(条/分)", "default": "1000", "type": "number"},
                {"key": "schema", "title": "报文版本", "default": "v2"}]},
]

# 指标接入方式：每种方式都有自己专属的参数集合（前端按 fields 动态渲染）
METRIC_INGEST_KINDS = [
    {"key": "prometheus", "name": "Prometheus Exporter", "icon": "📈", "desc": "按间隔拉取 /metrics 文本并解析为指标点",
     "fields": [{"key": "scrape_url", "title": "抓取地址", "default": "http://127.0.0.1:9100/metrics", "required": True},
                {"key": "interval", "title": "采集间隔(秒)", "default": "30", "type": "number"},
                {"key": "metric_filter", "title": "指标过滤", "default": "^(node_|jvm_)"},
                {"key": "timeout", "title": "超时(秒)", "default": "5", "type": "number"}]},
    {"key": "telegraf", "name": "Telegraf / Agent", "icon": "🤖", "desc": "主机 Agent 上报系统与应用指标",
     "fields": [{"key": "agent_endpoint", "title": "接收地址", "default": "http://127.0.0.1:8086", "required": True},
                {"key": "interval", "title": "上报间隔(秒)", "default": "15", "type": "number"},
                {"key": "plugin", "title": "采集插件", "default": "cpu,mem,disk", "type": "select",
                 "options": ["cpu,mem,disk", "cpu,mem,net", "jvm", "mysql", "all"]},
                {"key": "tags", "title": "附加标签", "default": "env=prod"}]},
    {"key": "jmx", "name": "JMX / JVM", "icon": "☕", "desc": "通过 JMX 读取 MBean 指标（堆、GC、线程）",
     "fields": [{"key": "jmx_url", "title": "JMX 地址", "default": "service:jmx:rmi:///jndi/rmi://127.0.0.1:9999/jmxrmi", "required": True},
                {"key": "mbean_pattern", "title": "MBean 匹配", "default": "java.lang:type=*"},
                {"key": "interval", "title": "采集间隔(秒)", "default": "30", "type": "number"}]},
    {"key": "http_api", "name": "HTTP API 推送", "icon": "🌐", "desc": "业务系统直接 POST JSON 批量上报指标点",
     "fields": [{"key": "token", "title": "接入令牌", "default": "ops-metric-token", "required": True},
                {"key": "path", "title": "接收路径", "default": "/api/ext/v2/ingest/push"},
                {"key": "batch_max", "title": "单批上限", "default": "500", "type": "number"}]},
    {"key": "jdbc", "name": "数据库轮询", "icon": "🗄️", "desc": "按 SQL 定时拉取业务表数值型字段",
     "fields": [{"key": "dsn", "title": "连接串", "default": "mysql://ops@127.0.0.1:3306/ops", "required": True},
                {"key": "sql", "title": "查询 SQL", "default": "SELECT name, value FROM biz_metrics", "type": "textarea"},
                {"key": "value_col", "title": "数值列", "default": "value"},
                {"key": "interval", "title": "轮询间隔(秒)", "default": "60", "type": "number"}]},
    {"key": "kafka", "name": "Kafka 指标流", "icon": "🌊", "desc": "消费时序指标 Topic，按分区写入样本表",
     "fields": [{"key": "brokers", "title": "Broker", "default": "127.0.0.1:9092", "required": True},
                {"key": "topic", "title": "Topic", "default": "ops-metrics"},
                {"key": "group", "title": "消费组", "default": "ops-metric-center"},
                {"key": "format", "title": "报文格式", "default": "json", "type": "select",
                 "options": ["json", "influx", "protobuf"]}]},
]

# ---------------------------------------------------------------------------
# 指标体系定义：域 → 分类 → 指标；golden=1 表示黄金交易/体验指标
# ---------------------------------------------------------------------------
METRIC_DEFS = [
    ("txn_count", "交易量", "业务交易", "业务量", "笔", "counter", 1, "单位时间交易总笔数", 0, 200000),
    ("txn_success_rate", "交易成功率", "业务交易", "黄金交易", "%", "gauge", 1, "成功交易占比", 95, 100),
    ("txn_amount", "交易金额", "业务交易", "业务量", "万元", "counter", 0, "单位时间交易金额", 0, 5000),
    ("pay_success_rate", "支付成功率", "业务交易", "黄金交易", "%", "gauge", 1, "支付链路成功率", 96, 100),
    ("txn_latency_avg", "平均响应时延", "业务交易", "黄金交易", "ms", "gauge", 1, "交易平均耗时", 0, 800),
    ("txn_latency_p95", "P95 响应时延", "业务交易", "黄金交易", "ms", "gauge", 1, "95 分位交易耗时", 0, 1500),
    ("txn_error_rate", "交易错误率", "业务交易", "黄金交易", "%", "gauge", 1, "失败交易占比", 0, 3),
    ("txn_timeout_rate", "交易超时率", "业务交易", "黄金交易", "%", "gauge", 1, "超时交易占比", 0, 2),
    ("tps", "吞吐量 TPS", "业务交易", "业务量", "笔/s", "gauge", 0, "每秒处理交易数", 0, 3000),
    ("refund_rate", "退款率", "业务交易", "业务量", "%", "gauge", 0, "退款交易占比", 0, 5),
    ("jvm_heap", "JVM 堆使用率", "应用性能", "运行时", "%", "gauge", 0, "JVM 老年代+新生代占用", 0, 85),
    ("gc_count", "FullGC 次数", "应用性能", "运行时", "次", "counter", 0, "单位时间 Full GC 次数", 0, 10),
    ("thread_active", "活跃线程数", "应用性能", "运行时", "个", "gauge", 0, "线程池活跃线程", 0, 500),
    ("pool_usage", "连接池使用率", "应用性能", "运行时", "%", "gauge", 0, "数据库/HTTP 连接池占用", 0, 85),
    ("session_count", "在线会话数", "应用性能", "运行时", "个", "gauge", 0, "当前活跃会话", 0, 20000),
    ("api_qps", "接口 QPS", "应用性能", "吞吐", "次/s", "gauge", 0, "应用接口每秒请求数", 0, 5000),
    ("cpu_usage", "CPU 使用率", "资源性能", "主机", "%", "gauge", 0, "主机 CPU 平均占用", 0, 80),
    ("mem_usage", "内存使用率", "资源性能", "主机", "%", "gauge", 0, "主机内存占用", 0, 85),
    ("disk_io", "磁盘 IO 等待", "资源性能", "主机", "ms", "gauge", 0, "磁盘平均 IO 等待", 0, 50),
    ("net_traffic", "网络流量", "资源性能", "主机", "Mbps", "gauge", 0, "网卡吞吐", 0, 1000),
    ("db_qps", "数据库 QPS", "资源性能", "数据库", "次/s", "gauge", 0, "数据库每秒查询数", 0, 8000),
    ("slow_sql", "慢 SQL 数", "资源性能", "数据库", "条", "counter", 0, "单位时间慢查询数量", 0, 50),
    ("db_conn", "数据库连接数", "资源性能", "数据库", "个", "gauge", 0, "当前活跃连接", 0, 500),
    ("replica_lag", "主备延迟", "资源性能", "数据库", "s", "gauge", 0, "主备复制延迟", 0, 10),
    ("availability", "可用率", "可用性", "SLO", "%", "gauge", 0, "系统可用时间占比", 99, 100),
    ("mttr", "平均恢复时长", "可用性", "SLO", "min", "gauge", 0, "故障平均恢复时间", 0, 60),
    ("apdex", "Apdex 满意度", "体验质量", "终端体验", "分", "gauge", 0, "应用性能指数", 0.8, 1),
    ("page_first_paint", "首屏耗时", "体验质量", "终端体验", "ms", "gauge", 0, "页面首次渲染耗时", 0, 2000),
    ("data_delay", "数据同步延迟", "数据质量", "数据链路", "s", "gauge", 0, "入湖/入仓延迟", 0, 120),
    ("data_completeness", "数据完整率", "数据质量", "数据链路", "%", "gauge", 0, "数据完整性校验通过率", 95, 100),
]

OBJ_METRICS = {
    "biz_system": ["txn_success_rate", "txn_latency_avg", "txn_latency_p95", "txn_error_rate",
                   "txn_count", "tps", "availability", "apdex"],
    "app_module": ["jvm_heap", "gc_count", "thread_active", "pool_usage", "api_qps", "session_count"],
    "host": ["cpu_usage", "mem_usage", "disk_io", "net_traffic", "availability", "mttr"],
    "database": ["db_qps", "slow_sql", "db_conn", "replica_lag", "data_delay", "data_completeness"],
}

LOG_TEMPLATES = {
    "ERROR": [
        ("交易接口 {api} 响应超时，耗时 {duration_ms}ms，err_code=ETIMEOUT", "ETIMEOUT", 504),
        ("{api} 调用下游 GaussDB 主库失败：connection reset，err_code=DB_CONN_RESET", "DB_CONN_RESET", 500),
        ("订单提交异常 NullPointerException at OrderService.submit，err_code=APP_NPE", "APP_NPE", 500),
        ("消息队列投递失败，topic=ops-txn，重试 {retry} 次后仍失败，err_code=MQ_SEND_FAIL", "MQ_SEND_FAIL", 500),
        ("缓存集群节点 {host} 不可达，触发熔断，err_code=CACHE_DOWN", "CACHE_DOWN", 503),
    ],
    "FATAL": [
        ("核心交易链路不可用，健康检查连续失败，触发主备切换，err_code=SERVICE_DOWN", "SERVICE_DOWN", 503),
        ("数据库连接池耗尽，活跃连接 {db_conn}，err_code=POOL_EXHAUSTED", "POOL_EXHAUSTED", 500),
    ],
    "WARN": [
        ("连接池使用率达到 {pool_usage}%，接近告警阈值", "POOL_HIGH", 200),
        ("接口 {api} 响应时间 {duration_ms}ms 超过慢调用阈值", "SLOW_API", 200),
        ("JVM 堆使用率 {jvm_heap}%，FullGC {gc_count} 次", "JVM_HIGH", 200),
        ("数据同步延迟 {data_delay}s，接近 SLA 上限", "SYNC_DELAY", 200),
        ("主备复制延迟 {replica_lag}s，请关注", "REPLICA_LAG", 200),
    ],
    "INFO": [
        ("定时任务 日终对账 执行完成，处理 {txn_count} 笔，耗时 {duration_ms}ms", "", 200),
        ("接口 {api} 处理成功，耗时 {duration_ms}ms，status=200", "", 200),
        ("交易链路 {api} 完成，交易金额 {amount} 万元", "", 200),
        ("服务注册成功，实例 {host} 已加入负载", "", 200),
        ("批量任务 指标聚合 完成，输出 {txn_count} 条记录", "", 200),
    ],
    "DEBUG": [
        ("GET {api} 200 {duration_ms}ms trace={trace_id}", "", 200),
        ("缓存命中 key=biz:{system}:config", "", 200),
        ("SQL 执行完成，rows=1，耗时 {duration_ms}ms", "", 200),
    ],
}

QUERY_TOKEN = re.compile(r'^([A-Za-z_][\w.]*)\s*(>=|<=|!=|=|>|<|:)\s*(.+)$')


def _now():
    return time.time()


def _uid(*parts):
    raw = "|".join(str(x) for x in parts)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:20]


def _unit(key):
    """确定性 [0,1) 伪随机，保证重启后示例数据完全一致。"""
    return int(hashlib.md5(str(key).encode("utf-8")).hexdigest()[:8], 16) / 4294967295.0


def _fmt(ts, pattern="%Y-%m-%d %H:%M:%S"):
    return time.strftime(pattern, time.localtime(float(ts)))


_DUR_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(v, default=300):
    """把窗口/时长统一解析为秒数。

    支持：纯整数("300")、带单位("5m"/"300s"/"2h"/"1d"/"1w")、浮点；
    非法或缺失时回退 default，绝不让规则求值因格式问题整批失败。
    """
    if v in (None, "", 0, 0.0):
        return int(default)
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().lower()
    if not s:
        return int(default)
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([smhdw]?)$", s)
    if not m:
        try:
            return int(float(s))
        except ValueError:
            return int(default)
    num = float(m.group(1))
    unit = m.group(2) or "s"
    return int(num * _DUR_UNITS[unit])


def _jload(v, default=None):
    if isinstance(v, (dict, list)):
        return v
    if isinstance(v, str):
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            pass
    return {} if default is None else default


class CoreMixin:
    """通用实体 + 日志中心 + 指标体系。依赖 self.repo / self.store / self.cmdb。"""

    # ==================== 通用实体 ====================
    _ENT_COLS = {"id", "name", "code", "status", "enabled", "created_by",
                 "tenant", "kind", "created", "updated", "data"}

    def _ent_view(self, r):
        d = dict(r)
        data = _jload(d.pop("data", {}), {})
        out = dict(data) if isinstance(data, dict) else {}
        out.update({k: v for k, v in d.items() if v is not None})
        out["enabled"] = int(out.get("enabled") or 0)
        if out.get("kind") == "pilot_collector_identity":
            out.pop("credential_digest", None)
        return out

    def entities(self, tenant, kind, limit=2000):
        rows = self.repo.cmdb_list("ext_entities", tenant, {"kind": kind}, limit=limit)
        return [self._ent_view(r) for r in rows]

    def entity(self, tenant, kind, eid):
        r = self.repo.cmdb_get("ext_entities", eid)
        if not r or r.get("tenant") != tenant or r.get("kind") != kind:
            return None
        return self._ent_view(r)

    def save_entity(self, tenant, kind, p, user=""):
        eid = str(p.get("id") or "") or ("%s-%s-%s" % (kind, tenant, _uid(kind, tenant, _now())))
        old = self.repo.cmdb_get("ext_entities", eid) or {}
        if old.get("tenant") not in (None, tenant):
            raise ValueError("无权修改其他租户的对象")
        if old and old.get("kind") != kind:
            raise ValueError("对象类型不匹配")
        data = _jload(old.get("data"), {})
        if not isinstance(data, dict):
            data = {}
        for k, v in p.items():
            if k not in self._ENT_COLS:
                data[k] = v
        if isinstance(p.get("data"), dict):
            data.update(p["data"])
        row = {
            "id": eid, "tenant": tenant, "kind": kind,
            "name": p.get("name", old.get("name") or eid),
            "code": p.get("code", old.get("code") or ""),
            "status": p.get("status", old.get("status") or "启用"),
            "enabled": int(bool(p.get("enabled", old.get("enabled", 1)))),
            "created_by": old.get("created_by") or user,
            "created": p.get("created", old.get("created") or _now()),
            "updated": _now(),
            "data": data,
        }
        return self._ent_view(self.repo.cmdb_save("ext_entities", row))

    def delete_entity(self, tenant, kind, eid):
        e = self.entity(tenant, kind, eid)
        if not e:
            return False
        self.repo.cmdb_delete("ext_entities", eid)
        return True

    # ==================== 播种 ====================
    def bootstrap(self, tenants=None):
        tenants = tenants or list(self.store.tenant_systems.keys()) or ["hq"]
        stat = {}
        for t in tenants:
            s = {"metric_defs": self._seed_metric_defs(t),
                 "metric_objects": self._seed_metric_objects(t),
                 "metric_samples": self._seed_metric_samples(t),
                 "logs": self._seed_logs(t),
                 "alert_sources": self._seed_alert_sources(t),
                 "compress_policies": self._seed_compress_policies(t),
                 "log_sources": self._seed_log_sources(t),
                 "log_rules": self._seed_log_rules(t),
                 "alert_events": self._seed_alert_events(t),
                 "orgs": self._seed_orgs(t),
                 "settings": self._seed_settings(t),
                 "sre": self.sre_seed(t)}
            stat[t] = s
        return stat

    def _seed_metric_defs(self, tenant):
        if self.entities(tenant, "metric_def", limit=1):
            return 0
        n = 0
        for (key, name, domain, cat, unit, mtype, golden, desc, lo, hi) in METRIC_DEFS:
            self.save_entity(tenant, "metric_def", {
                "id": "mdef:%s:%s" % (tenant, key), "name": name, "code": key,
                "key": key, "domain": domain, "category": cat, "unit": unit,
                "mtype": mtype, "golden": golden, "desc": desc,
                "warn": hi if golden and unit == "%" else hi * 0.85,
                "critical": hi * 1.05, "lower": lo, "upper": hi,
                "builtin": 1, "status": "启用"}, "system")
            n += 1
        return n

    def _seed_metric_objects(self, tenant):
        if self.entities(tenant, "metric_object", limit=1):
            return 0
        cis = self.repo.cmdb_list("cmdb_cis", tenant, limit=20000) if self.cmdb else []
        by_model = {}
        for c in cis:
            by_model.setdefault(c.get("model_key"), []).append(c)
        systems = self.store.systems(tenant)
        objs = []
        for s in systems:
            objs.append({"id": "mobj:%s:%s" % (tenant, s.name), "name": s.name,
                         "kind": "biz_system", "dept": s.dept, "owner": s.owner,
                         "status": s.status, "metrics": OBJ_METRICS["biz_system"],
                         "ci_id": next((c["id"] for c in by_model.get("biz_system", [])
                                        if c["name"] == s.name), ""),
                         "alerts": s.alerts, "health": s.health,
                         "desc": "%s · 业务系统监控实例" % s.dept})
        # 组件实例：每 3 套系统抽 1 组 host / db / module，实例来自真实 CMDB
        for i, s in enumerate(systems):
            if i % 3:
                continue
            for mk in ("host", "database", "app_module"):
                pool = [c for c in by_model.get(mk, [])
                        if s.name in (c.get("name") or "") or s.name in str(c.get("attrs") or {})]
                c = pool[0] if pool else (by_model.get(mk) or [{}])[i % max(1, len(by_model.get(mk) or [{}]))]
                if not c.get("id"):
                    continue
                objs.append({"id": "mobj:%s:%s:%s" % (tenant, s.name, mk),
                             "name": c["name"], "kind": mk, "dept": s.dept,
                             "owner": s.owner, "status": c.get("status") or "正常",
                             "metrics": OBJ_METRICS[mk], "ci_id": c["id"],
                             "parent": s.name, "alerts": 0, "health": c.get("health") or 1.0,
                             "desc": "%s 的 %s 实例" % (s.name, mk)})
        for o in objs:
            self.save_entity(tenant, "metric_object", o, "system")
        return len(objs)

    def _metric_value(self, key, lo, hi, hour, bad=False, golden_bad=False):
        """确定性时序：日周期 + 噪声；异常系统在业务时段注入尖峰，便于演示异常检测。"""
        wave = math.sin((hour - 8) / 24.0 * 2 * math.pi)
        base = 0.42 + 0.26 * wave + 0.32 * _unit((key, "base"))
        noise = (_unit((key, hour, "n")) - 0.5) * 0.16
        v = max(0.0, min(1.0, base + noise))
        if golden_bad and 9 <= hour <= 20 and _unit((key, hour, "spike")) > 0.62:
            v = min(1.0, v + 0.38)
        if bad and _unit((key, hour, "bad")) > 0.8:
            v = min(1.0, v + 0.2)
        return round(lo + (hi - lo) * v, 3)

    def _seed_metric_samples(self, tenant):
        if self.repo._q("SELECT 1 FROM ext_metric_samples WHERE tenant=? LIMIT 1", (tenant,)):
            return 0
        defs = {d["code"]: d for d in self.entities(tenant, "metric_def")}
        objs = self.entities(tenant, "metric_object")
        hour0 = int(_now() // 3600) * 3600
        rows = []
        for o in objs:
            bad = o.get("status") in ("预警", "告警", "离线") or (o.get("health") or 1) < 0.8
            for mk in (o.get("metrics") or [])[:8]:
                d = defs.get(mk)
                if not d:
                    continue
                lo, hi = float(d.get("lower") or 0), float(d.get("upper") or 100)
                golden_bad = bool(d.get("golden")) and mk in ("txn_error_rate", "txn_latency_p95",
                                                              "txn_latency_avg", "txn_timeout_rate")
                for h in range(24):
                    ts = hour0 - (23 - h) * 3600
                    key = (tenant, o["id"], mk, h)
                    rows.append({"id": "ms:" + _uid(*key), "tenant": tenant,
                                 "object_id": o["id"], "metric_key": mk,
                                 "ts": ts, "value": self._metric_value(key, lo, hi, h, bad, golden_bad),
                                 "created": _now()})
        # 分批 executemany，兼顾 MySQL max_allowed_packet
        for i in range(0, len(rows), 5000):
            self.repo.bulk_insert("ext_metric_samples",
                                  ["id", "tenant", "object_id", "metric_key", "ts", "value", "created"],
                                  rows[i:i + 5000])
        return len(rows)

    def _make_log(self, tenant, s, ts, idx):
        u = _unit((tenant, s.name, idx, "lvl"))
        bad = s.status in ("预警", "告警", "离线")
        if bad and u > 0.72:
            level = "FATAL" if u > 0.94 else "ERROR"
        elif u > 0.86 or (bad and u > 0.55):
            level = "ERROR"
        elif u > 0.62:
            level = "WARN"
        elif u > 0.18:
            level = "INFO"
        else:
            level = "DEBUG"
        tmpl = LOG_TEMPLATES[level][int(_unit((tenant, s.name, idx, "t")) * 1000) % len(LOG_TEMPLATES[level])]
        msg, err_code, http_status = tmpl
        host = "node-%s-%02d" % (tenant, int(_unit((s.name, idx, "h")) * 20) + 1)
        api = ["/api/v1/order/submit", "/api/v1/query", "/api/v1/pay/confirm",
               "/api/v1/user/login", "/api/v1/waybill/trace"][int(_unit((s.name, idx, "a")) * 1000) % 5]
        duration = int(20 + _unit((s.name, idx, "d")) * (2600 if bad else 420))
        fields = {
            "http_status": http_status + (100 if level in ("ERROR", "FATAL") and http_status == 200 else 0),
            "duration_ms": duration * (4 if level in ("ERROR", "FATAL") else 1),
            "err_code": err_code, "api": api, "client_ip": "10.%d.%d.%d" % (
                int(_unit((s.name, idx, "i1")) * 60), int(_unit((s.name, idx, "i2")) * 255),
                int(_unit((s.name, idx, "i3")) * 255)),
            "pool_usage": int(40 + _unit((s.name, idx, "p")) * 55),
            "jvm_heap": int(35 + _unit((s.name, idx, "j")) * 60),
            "gc_count": int(_unit((s.name, idx, "g")) * 8),
            "txn_count": int(100 + _unit((s.name, idx, "c")) * 9000),
            "db_conn": int(50 + _unit((s.name, idx, "b")) * 420),
            "data_delay": int(_unit((s.name, idx, "y")) * 130),
            "replica_lag": round(_unit((s.name, idx, "r")) * 12, 1),
            "retry": int(_unit((s.name, idx, "q")) * 4),
            "amount": round(_unit((s.name, idx, "m")) * 80, 2),
            "biz_type": ["物流", "金融", "政务", "电商"][int(_unit((s.name, idx, "z")) * 1000) % 4],
        }
        trace = _uid(s.name, idx, "trace")[:12]
        message = msg.format(host=host, trace_id=trace, system=s.name, **fields)
        return {"id": "log:" + _uid(tenant, s.name, idx, ts), "tenant": tenant,
                "ts": ts, "system": s.name, "dept": s.dept, "level": level,
                "source": "filebeat", "host": host,
                "service": s.name.replace("系统", "") + "-service", "trace_id": trace,
                "message": message, "fields": fields, "created": ts}

    def _seed_logs(self, tenant):
        if self.repo._q("SELECT 1 FROM ext_logs WHERE tenant=? LIMIT 1", (tenant,)):
            return 0
        systems = self.store.systems(tenant)
        now = _now()
        rows = []
        for i, s in enumerate(systems):
            for j in range(16):
                ts = now - (16 - j) * 3600 / 4.0 - _unit((s.name, j, "off")) * 600
                rows.append(self._make_log(tenant, s, round(ts, 2), i * 100 + j))
        for i in range(0, len(rows), 3000):
            self.repo.bulk_insert("ext_logs",
                                  ["id", "tenant", "ts", "system", "dept", "level", "source",
                                   "host", "service", "trace_id", "message", "fields", "created"],
                                  rows[i:i + 3000])
        return len(rows)

    # ==================== 日志中心 ====================
    def _log_rows(self, tenant, since, until):
        rows = self.repo._q(
            "SELECT * FROM ext_logs WHERE tenant=? AND ts>=? AND ts<=? ORDER BY ts DESC LIMIT 20000",
            (tenant, float(since), float(until)))
        # 逻辑层屏蔽归档：归档行与热表行合并成同一结构，上层检索无感
        if hasattr(self, "archive_supplement"):
            try:
                rows = list(rows) + self.archive_supplement(tenant, "log", since, until)
            except Exception:
                pass
        out = []
        for r in rows:
            d = dict(r)
            d["fields"] = _jload(d.get("fields"), {})
            d["time"] = _fmt(d["ts"])
            out.append(d)
        return out

    @staticmethod
    def _tokenize(query):
        """结构化查询：key:value / key>=n / key!=v / -取反 / 裸词全文 / OR 分组。"""
        if not query:
            return []
        parts = re.findall(r'-?[^\s]+|"[^"]*"', str(query))
        # 支持带引号的短语
        raw = re.findall(r'(?:-?"[^"]*")|(?:-?\S+)', str(query))
        groups, cur = [], []
        for tok in raw:
            if tok.upper() == "OR":
                groups.append(cur)
                cur = []
                continue
            neg = tok.startswith("-")
            t = tok[1:] if neg else tok
            t = t.strip('"')
            if t.upper() == "AND" or not t:
                continue
            m = QUERY_TOKEN.match(t)
            if m:
                cur.append((m.group(1), m.group(2), m.group(3), neg))
            else:
                cur.append(("", ":", t, neg))
        groups.append(cur)
        return [g for g in groups if g]

    @staticmethod
    def _log_match(row, groups):
        def field_val(k):
            if k in row:
                return row[k]
            return (row.get("fields") or {}).get(k)

        def one(cond):
            k, op, v, neg = cond
            if not k:
                hay = " ".join(str(row.get(x) or "") for x in
                               ("message", "system", "service", "host", "dept", "level", "trace_id"))
                ok = str(v).lower() in hay.lower()
            else:
                fv = field_val(k)
                if fv is None:
                    ok = False
                elif op in (">", ">=", "<", "<=", "=", "!="):
                    try:
                        a, b = float(fv), float(v)
                        ok = {">": a > b, ">=": a >= b, "<": a < b,
                              "<=": a <= b, "=": a == b, "!=": a != b}[op]
                    except (TypeError, ValueError):
                        ok = False
                else:
                    ok = str(v).lower() in str(fv).lower()
            return (not ok) if neg else ok

        return any(all(one(c) for c in g) for g in groups)

    def log_query(self, tenant, opts=None):
        o = opts or {}
        until = float(o.get("until") or _now())
        since = float(o.get("since") or (until - 24 * 3600))
        rows = self._log_rows(tenant, since, until)
        if o.get("level"):
            rows = [r for r in rows if r.get("level") == o["level"]]
        if o.get("system"):
            rows = [r for r in rows if o["system"] in (r.get("system") or "")]
        if o.get("source"):
            rows = [r for r in rows if r["source"] == o["source"]]
        groups = self._tokenize(o.get("q") or o.get("query") or "")
        if groups:
            rows = [r for r in rows if self._log_match(r, groups)]
        total = len(rows)
        # 时间直方图（按小时）
        buckets = {}
        for r in rows:
            b = int(r["ts"] // 3600) * 3600
            buckets.setdefault(b, {"ts": b, "time": _fmt(b, "%m-%d %H:%M"), "total": 0, "ERROR": 0})
            buckets[b]["total"] += 1
            if r.get("level") in ("ERROR", "FATAL"):
                buckets[b]["ERROR"] += 1
        hist = [buckets[k] for k in sorted(buckets)]
        # 字段聚合
        facets = {}
        for f in ("level", "system", "service", "err_code", "http_status", "biz_type"):
            c = {}
            for r in rows:
                v = r.get(f) if f in ("level", "system", "service") else (r["fields"] or {}).get(f)
                if v in (None, ""):
                    continue
                c[str(v)] = c.get(str(v), 0) + 1
            facets[f] = [{"value": k, "count": v} for k, v in
                         sorted(c.items(), key=lambda x: -x[1])[:10]]
        try:
            limit = min(500, max(1, int(o.get("limit") or 100)))
        except (TypeError, ValueError):
            limit = 100
        try:
            offset = max(0, int(o.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        page = rows[offset:offset + limit]
        return {"total": total, "rows": page, "histogram": hist, "facets": facets,
                "since": since, "until": until, "query": o.get("q") or "",
                "fields": ["level", "system", "dept", "service", "host", "trace_id", "http_status",
                           "duration_ms", "err_code", "api", "client_ip", "pool_usage",
                           "biz_type", "retry", "db_conn", "data_delay"]}

    def log_stats(self, tenant):
        rows = self._log_rows(tenant, _now() - 24 * 3600, _now())
        by_level = {}
        for r in rows:
            by_level[r["level"]] = by_level.get(r["level"], 0) + 1
        srcs = self.entities(tenant, "log_source")
        batches = self.entities(tenant, "log_batch")
        return {"total": len(rows), "today": len(rows), "by_level": by_level,
                "errors": by_level.get("ERROR", 0) + by_level.get("FATAL", 0),
                "sources": len(srcs), "active_sources": sum(1 for s in srcs if s.get("enabled")),
                "batches": len(batches),
                "ingested": sum(int(b.get("count") or 0) for b in batches),
                "rules": len(self.entities(tenant, "log_rule")),
                "systems": len({r["system"] for r in rows})}

    def _seed_log_sources(self, tenant):
        if self.entities(tenant, "log_source", limit=1):
            return 0
        n = 0
        for i, k in enumerate(LOG_INGEST_KINDS[:4]):
            cfg = {f["key"]: f["default"] for f in k.get("fields", [])}
            self.save_entity(tenant, "log_source", {
                "id": "lsrc:%s:%s" % (tenant, k["key"]), "name": k["name"], "code": k["key"],
                "kind": k["key"], "kind_name": k["name"], "desc": k["desc"], "config": cfg,
                "format": "json", "cursor": _now() - 3600, "checkpoint": 0,
                "total": 0, "status": "正常", "enabled": 1 if i < 3 else 0}, "system")
            n += 1
        return n

    def _seed_log_rules(self, tenant):
        if self.entities(tenant, "log_rule", limit=1):
            return 0
        rules = [
            ("ERROR 日志突增", "level:ERROR", "严重", 300, 5, "同一系统 5 分钟内 ERROR 超过 5 条"),
            ("交易接口超时", "err_code:ETIMEOUT duration_ms>1000", "紧急", 600, 3, "交易超时且耗时超 1 秒"),
            ("数据库连接异常", "err_code:DB_CONN_RESET", "紧急", 600, 2, "下游数据库连接被重置"),
            ("慢调用治理", "duration_ms>2000", "一般", 1800, 8, "接口耗时超过 2 秒"),
            ("服务不可用", "level:FATAL", "紧急", 900, 1, "致命日志立即告警"),
        ]
        for name, q, level, window, thr, desc in rules:
            self.save_entity(tenant, "log_rule", {
                "id": "lr:%s:%s" % (tenant, _uid(name)), "name": name, "query": q,
                "level": level, "window": window, "threshold": thr, "desc": desc,
                "hits": 0, "last_match": 0, "status": "启用", "enabled": 1}, "system")
        return len(rules)

    def log_ingest(self, tenant, source_id, count=20, user="", payloads=None):
        """增量接入：按游标推进，只写入新产生的数据；外部推送可直接传 payloads。"""
        src = self.entity(tenant, "log_source", source_id)
        if not src:
            raise ValueError("日志接入源不存在")
        if not src.get("enabled"):
            raise ValueError("该接入源已停用")
        systems = self.store.systems(tenant)
        cursor = float(src.get("cursor") or (_now() - 3600))
        rows = []
        if payloads:
            for i, p in enumerate(payloads[:500]):
                ts = float(p.get("ts") or (cursor + (i + 1) * 0.5))
                r = {"id": "log:" + _uid(tenant, source_id, ts, i),
                     "tenant": tenant, "ts": ts,
                     "system": p.get("system") or (systems[i % len(systems)].name if systems else "-"),
                     "dept": p.get("dept") or "", "level": p.get("level") or "INFO",
                     "source": p.get("source") or src.get("code"),
                     "host": p.get("host") or "push-node", "service": p.get("service") or "",
                     "trace_id": p.get("trace_id") or "", "message": p.get("message") or "",
                     "fields": p.get("fields") or {}, "created": ts}
                if not r["dept"] and systems:
                    r["dept"] = next((s.dept for s in systems if s.name == r["system"]), "")
                rows.append(r)
        else:
            try:
                count = min(200, max(1, int(count)))
            except (TypeError, ValueError):
                count = 20
            step = 12.0
            for i in range(count):
                ts = cursor + (i + 1) * step
                s = systems[int(_unit((tenant, source_id, ts, "s")) * 1000) % len(systems)]
                r = self._make_log(tenant, s, round(ts, 2), int(ts * 100) + i)
                r["id"] = "log:inc:" + _uid(tenant, source_id, ts, i)
                r["source"] = src.get("code") or "filebeat"
                rows.append(r)
        if not rows:
            return {"ok": True, "count": 0, "cursor": cursor, "message": "无新增日志"}
        self.repo.bulk_insert("ext_logs",
                              ["id", "tenant", "ts", "system", "dept", "level", "source",
                               "host", "service", "trace_id", "message", "fields", "created"], rows)
        new_cursor = max(r["ts"] for r in rows)
        batch = self.save_entity(tenant, "log_batch", {
            "name": "%s 增量批次 %s" % (src["name"], _fmt(new_cursor, "%H:%M:%S")),
            "source_id": source_id, "source_name": src["name"], "kind": src.get("kind"),
            "from_cursor": cursor, "to_cursor": new_cursor, "count": len(rows),
            "status": "成功", "created_by": user}, user)
        self.save_entity(tenant, "log_source", {
            "id": source_id, "cursor": new_cursor,
            "checkpoint": int(src.get("checkpoint") or 0) + len(rows),
            "total": int(src.get("total") or 0) + len(rows),
            "last_run": _now(), "status": "正常", "last_error": ""}, user)
        return {"ok": True, "count": len(rows), "cursor": new_cursor,
                "from_cursor": cursor, "batch_id": batch["id"],
                "message": "增量接入 %d 条日志，游标 %s → %s" % (
                    len(rows), _fmt(cursor), _fmt(new_cursor))}

    def run_log_rules(self, tenant, user=""):
        now = _now()
        out = []
        for rule in self.entities(tenant, "log_rule"):
            if not rule.get("enabled"):
                continue
            res = self.log_query(tenant, {"q": rule.get("query"),
                                         "since": now - parse_duration(rule.get("window"), 300),
                                         "until": now, "limit": 1})
            hits = res["total"]
            fired = hits >= parse_duration(rule.get("threshold"), 1)
            self.save_entity(tenant, "log_rule", {
                "id": rule["id"], "hits": int(rule.get("hits") or 0) + (1 if fired else 0),
                "last_match": now if fired else rule.get("last_match"),
                "last_hits": hits, "status": "命中" if fired else "正常"}, user)
            if fired:
                self._push_alert(tenant, {
                    "source": "log_rule:" + rule.get("code", rule["id"]),
                    "system": (res["rows"][0] or {}).get("system", "多系统") if res["rows"] else "多系统",
                    "level": rule.get("level", "一般"), "title": "日志规则命中：" + rule["name"],
                    "message": "查询[%s] 在 %ss 窗口内命中 %d 条，阈值 %s" % (
                        rule.get("query"), rule.get("window"), hits, rule.get("threshold")),
                    "fingerprint": _uid(tenant, rule["id"], int(now // 300)),
                    "labels": {"rule_id": rule["id"], "hits": hits, "origin": "log"}})
            out.append({"id": rule["id"], "name": rule["name"], "hits": hits,
                        "threshold": rule["threshold"], "fired": fired})
        return {"rules": out, "fired": sum(1 for x in out if x["fired"]), "checked": len(out)}

    # ==================== 指标体系 ====================
    def metric_tree(self, tenant):
        defs = self.entities(tenant, "metric_def")
        objs = self.entities(tenant, "metric_object")
        tree = {}
        for d in defs:
            tree.setdefault(d.get("domain") or "其他", {}).setdefault(
                d.get("category") or "未分类", []).append(d)
        kinds = {}
        for o in objs:
            kinds[o.get("kind")] = kinds.get(o.get("kind"), 0) + 1
        return {"defs": defs, "objects": objs, "tree": tree, "kinds": kinds,
                "golden": [d for d in defs if d.get("golden")],
                "sample_count": self.repo._q(
                    "SELECT COUNT(*) AS n FROM ext_metric_samples WHERE tenant=?", (tenant,))[0]["n"],
                "stats": {"defs": len(defs), "domains": len(tree),
                          "objects": len(objs), "golden": sum(1 for d in defs if d.get("golden"))}}

    def metric_objects(self, tenant, kind="", q="", limit=500):
        objs = self.entities(tenant, "metric_object", limit=5000)
        if kind:
            objs = [o for o in objs if o.get("kind") == kind]
        if q:
            objs = [o for o in objs if q in (o.get("name") or "") or q in (o.get("dept") or "")]
        return objs[:limit]

    def metric_query(self, tenant, opts=None):
        o = opts or {}
        hours = min(720, max(1, int(o.get("hours") or 24)))
        until = _now()
        since = until - hours * 3600
        sql = "SELECT * FROM ext_metric_samples WHERE tenant=? AND ts>=?"
        args = [tenant, since]
        if o.get("object_id"):
            sql += " AND object_id=?"
            args.append(o["object_id"])
        if o.get("metric_key"):
            sql += " AND metric_key=?"
            args.append(o["metric_key"])
        sql += " ORDER BY ts ASC LIMIT 60000"
        rows = self.repo._q(sql, tuple(args))
        # 逻辑层屏蔽归档：指标归档采样点并入时序，不影响上层聚合
        if hasattr(self, "archive_supplement"):
            try:
                extra = self.archive_supplement(tenant, "metric", since, _now())
                filt = [r for r in extra
                        if (not o.get("object_id") or r.get("object_id") == o["object_id"])
                        and (not o.get("metric_key") or r.get("metric_key") == o["metric_key"])]
                rows = list(rows) + filt
            except Exception:
                pass
        series = {}
        for r in rows:
            key = (r["object_id"], r["metric_key"])
            series.setdefault(key, []).append({"ts": r["ts"], "time": _fmt(r["ts"], "%m-%d %H:%M"),
                                              "value": float(r["value"] or 0)})
        defs = {d["code"]: d for d in self.entities(tenant, "metric_def")}
        objs = {x["id"]: x for x in self.entities(tenant, "metric_object")}
        out = []
        for (oid, mk), pts in series.items():
            vals = [p["value"] for p in pts]
            sv = sorted(vals)
            n = len(sv)
            d, ob = defs.get(mk, {}), objs.get(oid, {})
            half = max(1, n // 2)
            prev, cur = sum(sv[:half]) / half, sum(sv[half:]) / max(1, n - half)
            trend = round((cur - prev) / abs(prev) * 100, 1) if prev else 0.0
            out.append({"object_id": oid, "object": ob.get("name") or oid,
                        "metric_key": mk, "metric": d.get("name") or mk,
                        "unit": d.get("unit") or "", "domain": d.get("domain") or "",
                        "golden": d.get("golden") or 0, "points": pts,
                        "stats": {"min": round(min(sv), 3), "max": round(max(sv), 3),
                                  "avg": round(sum(sv) / n, 3),
                                  "p95": round(sv[min(n - 1, int(n * 0.95))], 3),
                                  "latest": round(vals[-1], 3), "change": trend,
                                  "count": n}})
        out.sort(key=lambda x: (not x["golden"], x["metric_key"], x["object"]))
        try:
            cap = min(3000, max(1, int(o.get("limit_series") or 80)))
        except (TypeError, ValueError):
            cap = 80
        page = out[:cap]
        return {"series": page, "total": len(out), "since": since, "until": until,
                "hours": hours, "points": sum(len(x["points"]) for x in page),
                "defs": list(defs.values()), "objects": list(objs.values())[:300]}

    @staticmethod
    def _pearson(a, b):
        n = min(len(a), len(b))
        if n < 3:
            return 0.0
        a, b = a[:n], b[:n]
        ma, mb = sum(a) / n, sum(b) / n
        num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        da = math.sqrt(sum((x - ma) ** 2 for x in a))
        db = math.sqrt(sum((y - mb) ** 2 for y in b))
        return round(num / (da * db), 3) if da and db else 0.0

    def metric_analysis(self, tenant, mode="overview", opts=None):
        o = opts or {}
        # 仅 TOP 排行按单个指标过滤；总览/异常/相关性/健康评分需要全量序列
        mk = (o.get("metric_key") or "") if mode == "top" else ""
        q = self.metric_query(tenant, {"hours": o.get("hours") or 24,
                                      "object_id": o.get("object_id") or "",
                                      "metric_key": mk, "limit_series": 3000})
        series = q["series"]
        if mode == "top":
            mk = o.get("metric_key") or "txn_latency_p95"
            arr = [{"object": s["object"], "metric": s["metric"], "value": s["stats"]["latest"],
                    "avg": s["stats"]["avg"], "max": s["stats"]["max"],
                    "change": s["stats"]["change"], "unit": s["unit"]}
                   for s in series if s["metric_key"] == mk]
            arr.sort(key=lambda x: -(x["value"] or 0))
            return {"mode": mode, "metric_key": mk, "items": arr[:int(o.get("limit") or 20)],
                    "total": len(arr)}
        if mode == "anomaly":
            items = []
            for s in series:
                vals = [p["value"] for p in s["points"]]
                n = len(vals)
                if n < 6:
                    continue
                mean = sum(vals) / n
                sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / n) or 0.0001
                spikes = [{"time": s["points"][i]["time"], "value": round(vals[i], 3),
                           "sigma": round((vals[i] - mean) / sd, 2)}
                          for i in range(n) if abs(vals[i] - mean) > 2.2 * sd]
                if spikes:
                    items.append({"object": s["object"], "metric": s["metric"],
                                  "metric_key": s["metric_key"], "mean": round(mean, 3),
                                  "sigma": round(sd, 3), "count": len(spikes),
                                  "max_sigma": max(abs(x["sigma"]) for x in spikes),
                                  "spikes": spikes[:5]})
            items.sort(key=lambda x: -x["max_sigma"])
            return {"mode": mode, "items": items[:50], "total": len(items),
                    "scanned": len(series)}
        if mode == "correlation":
            by_obj = {}
            for s in series:
                by_obj.setdefault(s["object_id"], {})[s["metric_key"]] = [p["value"] for p in s["points"]]
            mk1 = o.get("metric_a") or "txn_latency_p95"
            mk2 = o.get("metric_b") or "txn_error_rate"
            items = []
            for oid, d in by_obj.items():
                if mk1 in d and mk2 in d:
                    items.append({"object_id": oid, "object": next(
                        (s["object"] for s in series if s["object_id"] == oid), oid),
                        "coefficient": self._pearson(d[mk1], d[mk2])})
            items.sort(key=lambda x: -abs(x["coefficient"]))
            return {"mode": mode, "metric_a": mk1, "metric_b": mk2,
                    "items": items[:30], "total": len(items)}
        if mode == "health":
            defs = {d["code"]: d for d in self.entities(tenant, "metric_def")}
            by_obj = {}
            for s in series:
                d = defs.get(s["metric_key"], {})
                warn = float(d.get("warn") or d.get("upper") or 100)
                bad = 1 if (s["golden"] and s["stats"]["latest"] > warn * 0.98) else 0
                by_obj.setdefault(s["object_id"], {"object": s["object"], "bad": 0, "total": 0})
                by_obj[s["object_id"]]["bad"] += bad
                by_obj[s["object_id"]]["total"] += 1
            items = []
            for oid, v in by_obj.items():
                score = round(100 * (1 - v["bad"] / max(1, v["total"])), 1)
                items.append({"object_id": oid, "object": v["object"], "score": score,
                              "violations": v["bad"], "metrics": v["total"],
                              "level": "健康" if score >= 90 else "关注" if score >= 75 else "风险"})
            items.sort(key=lambda x: x["score"])
            return {"mode": mode, "items": items[:60], "total": len(items)}
        # overview
        domains = {}
        for s in series:
            domains[s["domain"]] = domains.get(s["domain"], 0) + 1
        golden = [s for s in series if s["golden"]]
        return {"mode": "overview", "stats": ({
            "series": len(series), "points": sum(len(s["points"]) for s in series),
            "objects": len({s["object_id"] for s in series}),
            "golden_series": len(golden),
            "avg_change": round(sum(s["stats"]["change"] for s in series) / max(1, len(series)), 2)}
            if series else {"series": 0, "points": 0, "objects": 0,
                            "golden_series": 0, "avg_change": 0}),
            "domains": [{"name": k, "count": v} for k, v in sorted(domains.items(), key=lambda x: -x[1])],
            "golden_latest": [{"object": s["object"], "metric": s["metric"],
                               "value": s["stats"]["latest"], "unit": s["unit"],
                               "change": s["stats"]["change"]} for s in golden[:12]]}
