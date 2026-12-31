# -*- coding: utf-8 -*-
"""R6 数据接入扩展：通道管理 + Webhook 采集 + 令牌桶限流 + Syslog 解析。

- 表由 ``IngestService.ensure()`` 幂等创建，SQLite / MySQL 双兼容 DDL
  （MySQL 追加 ``ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`` 后缀）。
- 不 import assurance：告警治理经 ``platform.alertgov`` 动态探测，未接入时
  事件仍正常落 ``raw_events``（status=stored）；``sev_norm`` 为纯函数，
  统一引用 ``service.alertgov`` 权威版（alertgov 不反向 import 本模块）。
- ``gov.process`` 放行（含压缩）后把 normalized 事件映射落 ``ext_alert_events``，
  silenced 不落表；治理异常静默吞掉，不影响接入主链路。
- Syslog 的 UDP 监听不在本进程实现（保持零依赖单进程）：部署方可选
  ``nc -u -l 514 | while read line; do curl -d "{...}" webhook; done``
  桥接，本模块仅提供 ``parse_syslog`` 纯函数做 RFC3164 简化解析。
"""
import json
import re
import secrets
import threading
import time
import uuid

from service.alertgov import sev_norm

PROTOCOLS = ("webhook", "syslog", "pull")
DEFAULT_RATE = 10
RATE_MIN = 1
RATE_MAX = 1000
EVENT_STATUSES = ("received", "stored", "dropped")
DROP_REASONS = ("", "rate_limited", "missing_fields", "invalid_payload")

# RFC3164 简化格式：<PRI>Mmm dd hh:mm:ss HOST TAG: MSG
_SYSLOG_RE = re.compile(
    r"^<(\d{1,3})>([A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})"
    r"\s+(\S+)\s+([^:\s]+):\s*(.*)$")

# SEV1-SEV4 → 展示口径级别（ext_alert_events.level 与全站告警口径一致）
SEV_CN = {"SEV1": "紧急", "SEV2": "严重", "SEV3": "一般", "SEV4": "提示"}

_DDL = (
    """CREATE TABLE IF NOT EXISTS ingest_channels(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        `key` VARCHAR(96) NOT NULL, name VARCHAR(160) NOT NULL,
        protocol VARCHAR(16) NOT NULL DEFAULT 'webhook',
        token VARCHAR(128) NOT NULL,
        rate_per_sec REAL NOT NULL DEFAULT 10,
        enabled INT NOT NULL DEFAULT 1,
        `desc` TEXT,
        created VARCHAR(32) NOT NULL, rotated VARCHAR(32) NOT NULL,
        PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS raw_events(
        tenant VARCHAR(64) NOT NULL, id VARCHAR(64) NOT NULL,
        channel_key VARCHAR(96) NOT NULL, received_ts REAL NOT NULL,
        payload TEXT, normalized TEXT,
        status VARCHAR(16) NOT NULL DEFAULT 'received',
        drop_reason VARCHAR(48) NOT NULL DEFAULT '',
        PRIMARY KEY (tenant, id))""",
)

_INDEX_SQLITE = (
    "CREATE INDEX IF NOT EXISTS idx_ingest_ch_key ON ingest_channels(tenant,`key`)",
    "CREATE INDEX IF NOT EXISTS idx_raw_evt_ts ON raw_events(tenant,received_ts)",
    "CREATE INDEX IF NOT EXISTS idx_raw_evt_ch ON raw_events(tenant,channel_key,status)",
)

_INDEX_MYSQL = (
    ("idx_ingest_ch_key", "ingest_channels", ("tenant", "`key`")),
    ("idx_raw_evt_ts", "raw_events", ("tenant", "received_ts")),
    ("idx_raw_evt_ch", "raw_events", ("tenant", "channel_key", "status")),
)


def _js(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def parse_syslog(line):
    """RFC3164 简化解析纯函数。

    成功 → ``{pri, facility, severity, ts_text, host, tag, msg}``；
    失败 → ``{"raw": line}``（原文回退，由调用方决定丢弃或旁路）。
    """
    text = str(line or "").strip()
    match = _SYSLOG_RE.match(text)
    if not match:
        return {"raw": text}
    pri = int(match.group(1))
    return {
        "pri": pri,
        "facility": pri // 8,
        "severity": pri % 8,
        "ts_text": match.group(2),
        "host": match.group(3),
        "tag": match.group(4),
        "msg": match.group(5),
    }


class IngestService:
    """数据接入服务：通道生命周期、令牌桶限流、字段归一化与告警转发。"""

    def __init__(self, repo, iam=None, platform=None, clock=None):
        self.repo = repo
        self.iam = iam
        self.platform = platform
        self.clock = clock or time.time
        self._lock = threading.RLock()
        # 令牌桶：(tenant, key) → (tokens, last_refill_ts)
        self._bucket = {}
        self._ensured = False
        self.ensure()

    # ------------------------------------------------------------------ 建表
    def ensure(self):
        """幂等创建 ingest_channels / raw_events 表与索引。"""
        with self._lock:
            if self._ensured:
                return self
            repo = self.repo
            if repo is None:
                return self
            sqlite = bool(getattr(repo, "_is_sqlite", True))
            suffix = "" if sqlite else " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            for sql in _DDL:
                repo._exec(sql + suffix)
            if sqlite:
                for sql in _INDEX_SQLITE:
                    repo._exec(sql)
            else:
                for name, table, cols in _INDEX_MYSQL:
                    try:
                        repo._exec("CREATE INDEX %s ON %s(%s)" % (
                            name, table, ",".join("`%s`" % c for c in cols)))
                    except Exception:
                        pass
            self._ensured = True
        return self

    def _now(self):
        return float(self.clock())

    @staticmethod
    def _fmt_ts(ts):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))

    # ------------------------------------------------------------------ 通道
    def _find_by_key(self, tenant, key):
        rows = self.repo._q(
            "SELECT * FROM ingest_channels WHERE tenant=? AND `key`=?", (tenant, key))
        return dict(rows[0]) if rows else None

    def _find(self, tenant, cid):
        """按通道 id 或 key 查找（API 侧两者都接受）。"""
        rows = self.repo._q(
            "SELECT * FROM ingest_channels WHERE tenant=? AND (id=? OR `key`=?)",
            (tenant, cid, cid))
        return dict(rows[0]) if rows else None

    @staticmethod
    def _mask_token(token):
        token = str(token or "")
        if len(token) <= 4:
            return "****"
        return "****" + token[-4:]

    def _public(self, channel, mask=True):
        """通道对外视图：默认脱敏 token，仅创建 / 轮换时返回明文。"""
        out = dict(channel)
        token = str(out.get("token") or "")
        out["token"] = self._mask_token(token) if mask else token
        out["rate_per_sec"] = int(float(out.get("rate_per_sec") or DEFAULT_RATE))
        out["enabled"] = int(out.get("enabled") or 0)
        return out

    def create_channel(self, tenant, payload):
        """创建通道：key 租户内唯一（重复 400），返回 (code, {channel, token})。"""
        payload = payload if isinstance(payload, dict) else {}
        key = str(payload.get("key") or "").strip()
        if not key:
            return (400, {"error": "通道 key 必填"})
        name = str(payload.get("name") or key).strip()
        protocol = str(payload.get("protocol") or "webhook").strip().lower()
        if protocol not in PROTOCOLS:
            return (400, {"error": "protocol 仅支持 %s" % "/".join(PROTOCOLS)})
        try:
            rate = int(float(payload.get("rate_per_sec", DEFAULT_RATE)))
        except (TypeError, ValueError):
            rate = DEFAULT_RATE
        rate = max(RATE_MIN, min(RATE_MAX, rate))
        now = self._now()
        cid = uuid.uuid4().hex[:12]
        token = secrets.token_urlsafe(24)
        with self._lock:
            if self._find_by_key(tenant, key):
                return (400, {"error": "通道 key 已存在: %s" % key})
            channel = {
                "tenant": tenant, "id": cid, "key": key, "name": name,
                "protocol": protocol, "token": token, "rate_per_sec": float(rate),
                "enabled": 1, "desc": str(payload.get("desc") or ""),
                "created": self._fmt_ts(now), "rotated": self._fmt_ts(now),
            }
            self.repo._upsert(
                "ingest_channels",
                ("tenant", "id", "key", "name", "protocol", "token",
                 "rate_per_sec", "enabled", "desc", "created", "rotated"),
                (tenant, cid, key, name, protocol, token, float(rate), 1,
                 channel["desc"], channel["created"], channel["rotated"]))
        return (200, {"channel": self._public(channel, mask=False), "token": token})

    def rotate_token(self, tenant, cid):
        """轮换通道令牌：旧令牌立即失效。"""
        with self._lock:
            channel = self._find(tenant, cid)
            if not channel:
                return (404, {"error": "通道不存在: %s" % cid})
            token = secrets.token_urlsafe(24)
            rotated = self._fmt_ts(self._now())
            self.repo._exec(
                "UPDATE ingest_channels SET token=?, rotated=? WHERE tenant=? AND id=?",
                (token, rotated, tenant, channel["id"]))
        return (200, {"id": channel["id"], "key": channel["key"],
                      "token": token, "rotated": rotated})

    def _set_enabled(self, tenant, cid, enabled):
        with self._lock:
            channel = self._find(tenant, cid)
            if not channel:
                return (404, {"error": "通道不存在: %s" % cid})
            self.repo._exec(
                "UPDATE ingest_channels SET enabled=? WHERE tenant=? AND id=?",
                (int(enabled), tenant, channel["id"]))
            channel["enabled"] = int(enabled)
        return (200, {"channel": self._public(channel)})

    def disable_channel(self, tenant, cid):
        return self._set_enabled(tenant, cid, 0)

    def enable_channel(self, tenant, cid):
        return self._set_enabled(tenant, cid, 1)

    def list_channels(self, tenant):
        """通道列表：token 脱敏只显后 4 位（****abcd）。"""
        rows = self.repo._q(
            "SELECT * FROM ingest_channels WHERE tenant=? ORDER BY created, id", (tenant,))
        return [self._public(dict(row)) for row in rows]

    # ------------------------------------------------------------------ 接入
    def _alertgov(self):
        platform = self.platform
        if platform is None:
            return None
        return getattr(platform, "alertgov", None)

    def _bucket_take(self, tenant, key, rate, now):
        """令牌桶：容量与补充速率均为 rate_per_sec，首次满桶，线程安全。"""
        capacity = max(1.0, float(rate or DEFAULT_RATE))
        bucket_key = (str(tenant), str(key))
        with self._lock:
            tokens, last = self._bucket.get(bucket_key, (capacity, now))
            tokens = min(capacity, tokens + max(0.0, now - last) * capacity)
            if tokens >= 1.0:
                self._bucket[bucket_key] = (tokens - 1.0, now)
                return True
            self._bucket[bucket_key] = (tokens, now)
            return False

    def _record(self, tenant, key, now, event, normalized, status, drop_reason=""):
        rid = uuid.uuid4().hex[:16]
        self.repo._exec(
            "INSERT INTO raw_events(tenant,id,channel_key,received_ts,payload,"
            "normalized,status,drop_reason) VALUES(?,?,?,?,?,?,?,?)",
            (tenant, rid, str(key), float(now), _js(event),
             _js(normalized) if normalized else "", status, drop_reason))
        return rid

    def _store_alert_event(self, tenant, key, normalized, gov_alert, actions=None):
        """治理放行后把 normalized 事件映射落 ``ext_alert_events``。

        字段映射：rule→fingerprint、level→level_final（SEV 口径），展示级别
        ``level`` 用中文口径与全站告警一致；compressed 行 labels 合并
        compress_group/gov 标记，通过行合并 assurance / rca 标记（JSON merge）。
        """
        actions = list(actions or [])
        sev = sev_norm(normalized.get("level"))
        labels = {"origin": "ingest", "channel": str(key)}
        if "compressed" in actions:
            labels["compress_group"] = (gov_alert or {}).get("compress_group") or ""
            labels["gov"] = "compressed"
        for mark in ("assurance", "rca_score", "rca_case"):
            value = (gov_alert or {}).get(mark)
            if value not in (None, ""):
                labels[mark] = value
        row = {
            "id": str(normalized.get("id") or ("ae:ingest:" + uuid.uuid4().hex[:16])),
            "tenant": tenant,
            "ts": float(normalized.get("ts") or self._now()),
            "source": str(key),
            "system": normalized.get("system") or "",
            "dept": str(normalized.get("dept") or ""),
            "level": SEV_CN.get(sev, sev),
            "title": str(normalized.get("rule") or "外部告警"),
            "message": str(normalized.get("message") or normalized.get("rule") or ""),
            "fingerprint": str(normalized.get("rule") or ""),
            "labels": labels,
            "value": float(normalized.get("value") or 0),
            "state": "firing",
            "cluster_id": "",
            "level_final": sev,
            "created": float(normalized.get("received_ts") or self._now()),
        }
        self.repo.bulk_insert(
            "ext_alert_events",
            ("id", "tenant", "ts", "source", "system", "dept", "level",
             "title", "message", "fingerprint", "labels", "value", "state",
             "cluster_id", "level_final", "created"), [row])
        return row

    def normalize(self, event, now=None):
        """字段归一化：接受 {ts,system,rule,level,message,source} 或蛇形同义。

        ``sys_name``→system、``name``→rule、``sev``→level；
        ts 缺省 now；level 经 sev_norm（low/medium/high/critical→SEV4/3/2/1）；
        必填 system/rule 缺失 → (None, "missing_fields")。
        """
        now = float(now if now is not None else self._now())
        if not isinstance(event, dict):
            return None, "missing_fields"
        system = str(event.get("system") if event.get("system") not in (None, "")
                     else event.get("sys_name") or "").strip()
        rule = str(event.get("rule") if event.get("rule") not in (None, "")
                   else event.get("name") or "").strip()
        if not system or not rule:
            return None, "missing_fields"
        raw_ts = event.get("ts")
        try:
            ts = float(raw_ts) if raw_ts not in (None, "") else now
        except (TypeError, ValueError):
            ts = now
        raw_level = event.get("level") if event.get("level") not in (None, "") \
            else event.get("sev")
        message = str(event.get("message") if event.get("message") not in (None, "")
                      else event.get("msg") or "")
        return {
            "system": system, "rule": rule,
            "level": sev_norm(raw_level),
            "message": message,
            "source": str(event.get("source") or ""),
            "ts": ts, "received_ts": now,
        }, None

    def ingest(self, tenant, key, token, events, now=None):
        """Webhook 入口：校验通道 → 限流 → 归一化 → 落 raw_events → 治理放行后落 ext_alert_events。"""
        with self._lock:
            channel = self._find_by_key(tenant, key)
        if not channel:
            return (404, {"error": "通道不存在: %s" % key})
        if not int(channel.get("enabled") or 0):
            return (403, {"error": "通道已禁用: %s" % key})
        if str(token or "") != str(channel.get("token") or ""):
            return (403, {"error": "令牌校验失败"})
        if not isinstance(events, (list, tuple)):
            return (400, {"error": "events 必须为数组"})
        now = float(now if now is not None else self._now())
        rate = float(channel.get("rate_per_sec") or DEFAULT_RATE)
        accepted = dropped = alerts_stored = 0
        gov = self._alertgov()
        for event in events:
            if not self._bucket_take(tenant, key, rate, now):
                self._record(tenant, key, now, event, None, "dropped", "rate_limited")
                dropped += 1
                continue
            normalized, reason = self.normalize(event, now=now)
            if normalized is None:
                self._record(tenant, key, now, event, None, "dropped",
                             reason or "missing_fields")
                dropped += 1
                continue
            self._record(tenant, key, now, event, normalized, "stored")
            accepted += 1
            if gov is not None:
                try:
                    result = gov.process(tenant, normalized) or {}
                    actions = result.get("actions") or []
                    if "silenced" not in actions:
                        self._store_alert_event(tenant, key, normalized,
                                                result.get("alert"), actions)
                        alerts_stored += 1
                except Exception:
                    pass  # 告警治理故障不影响接入主链路
        return (200, {"accepted": accepted, "dropped": dropped,
                      "alerts_stored": alerts_stored})

    # ------------------------------------------------------------------ 统计
    def stats(self, tenant, days=1):
        """raw_events 聚合：按小时 series + 通道维度 + 丢弃原因分布（空表容错）。"""
        try:
            days = max(1, min(30, int(days or 1)))
        except (TypeError, ValueError):
            days = 1
        since = self._now() - days * 86400
        rows = self.repo._q(
            "SELECT * FROM raw_events WHERE tenant=? AND received_ts>=? "
            "ORDER BY received_ts, id", (tenant, since))
        series_map = {}
        channels_map = {}
        drops = {}
        for row in rows:
            status = str(row.get("status") or "")
            hour = int(float(row.get("received_ts") or 0) // 3600 * 3600)
            bucket = series_map.setdefault(
                hour, {"ts": hour, "received": 0, "stored": 0, "dropped": 0})
            bucket["received"] += 1
            if status == "stored":
                bucket["stored"] += 1
            elif status == "dropped":
                bucket["dropped"] += 1
                reason = str(row.get("drop_reason") or "unknown")
                drops[reason] = drops.get(reason, 0) + 1
            ckey = str(row.get("channel_key") or "")
            stat = channels_map.setdefault(
                ckey, {"key": ckey, "received": 0, "dropped": 0})
            stat["received"] += 1
            if status == "dropped":
                stat["dropped"] += 1
        return {
            "series": [series_map[k] for k in sorted(series_map)],
            "channels": [channels_map[k] for k in sorted(channels_map)],
            "drops_by_reason": drops,
        }

    # ------------------------------------------------------------------ API
    @staticmethod
    def _route(path):
        route = str(path or "").split("?", 1)[0].strip("/")
        if route.startswith("api/ext/ingest/"):
            route = route[len("api/ext/ingest/"):]
        return route

    def test_channel(self, tenant, cid, events=None):
        """通道连通性测试：用通道自身令牌模拟推送（缺省 3 条样例事件）。"""
        with self._lock:
            channel = self._find(tenant, cid)
        if not channel:
            return (404, {"error": "通道不存在: %s" % cid})
        if not isinstance(events, (list, tuple)) or not events:
            events = [
                {"system": "ingest-selfcheck", "rule": "channel-test-1",
                 "level": "medium", "message": "数据接入通道测试事件 1",
                 "source": channel.get("key")},
                {"system": "ingest-selfcheck", "rule": "channel-test-2",
                 "level": "high", "message": "数据接入通道测试事件 2",
                 "source": channel.get("key")},
                {"system": "ingest-selfcheck", "rule": "channel-test-3",
                 "level": "low", "message": "数据接入通道测试事件 3",
                 "source": channel.get("key")},
            ]
        return self.ingest(tenant, channel.get("key"), channel.get("token"),
                           list(events))

    def api_get(self, tenant, path, query=None):
        query = query if isinstance(query, dict) else {}
        route = self._route(path)
        if route == "channels":
            return (200, {"channels": self.list_channels(tenant)})
        if route == "stats":
            try:
                days = int(query.get("days", 1))
            except (TypeError, ValueError):
                days = 1
            return (200, self.stats(tenant, days))
        return (404, {"error": "未知数据接入接口: %s" % route})

    def api_post(self, tenant, user, path, body):
        body = body if isinstance(body, dict) else {}
        route = self._route(path)
        if route == "channel":
            return self.create_channel(tenant, body)
        if route == "channel/rotate":
            cid = str(body.get("id") or body.get("key") or "").strip()
            if not cid:
                return (400, {"error": "id 必填"})
            return self.rotate_token(tenant, cid)
        if route == "channel/disable":
            return self.disable_channel(tenant, str(body.get("id") or body.get("key") or ""))
        if route == "channel/enable":
            return self.enable_channel(tenant, str(body.get("id") or body.get("key") or ""))
        if route == "channel/test":
            cid = str(body.get("id") or body.get("key") or "").strip()
            if not cid:
                return (400, {"error": "id 必填"})
            events = body.get("events")
            return self.test_channel(tenant, cid, events)
        return (404, {"error": "未知数据接入接口: %s" % route})
