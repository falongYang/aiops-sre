# -*- coding: utf-8 -*-
"""R6 电信契合缺口补齐 · 告警治理规则引擎（alertgov）。

新告警入库前先过治理管道 ``process``：静默 → 压缩 → 重保标记 → 风暴 → 根因评分 → 放行。
- 静默：双表合并判定——alertgov ``silence_rules``（租户内 enabled 规则）与 engine
  ``silences``（alert-console 创建的全局静默，无 tenant 列）任一命中即丢弃计数；
- 压缩：同 (system, rule) 300 秒滑动窗口内第 2 条起合并，首条放行并附 compress_group；
- 重保标记：``platform.assurance`` 存在时调 ``annotate(alert, tenant, now)`` 注入重保上下文；
- 风暴：5 分钟滑动速率 > max(2.0, 3×日均基线) 记 storm 事件，回落 < 1.0 自动恢复；
- 根因评分：同源聚集 +0.4 / 拓扑传播 +0.3 / 级别权重 SEV1+0.2、SEV2+0.1 / 时间相关 +0.1，≥ 0.6 时 upsert RCA 案例（同 system open 复用、confidence 取最大、evidence 追加）；
- 治理计数每 60 秒聚合落 ``gov_stats``，``tick`` 时强制 flush 并检测风暴恢复。
本模块不 import assurance / cmdb / itsm：重保与 CMDB 拓扑均通过 ``platform`` 引用动态
探测，能力缺失时自动跳过对应因子，保证模块可独立运行与测试。
"""
import hashlib
import json
import threading
import time
import uuid
from collections import deque

API_PREFIX = "/api/ext/alertgov/"
SEVERITIES = ("SEV1", "SEV2", "SEV3", "SEV4")
#: 各口径级别 → SEV1-SEV4 归一表（对齐 sre_ext.SEVERITIES）
SEV_MAP = {
    "sev1": "SEV1", "p1": "SEV1", "critical": "SEV1", "fatal": "SEV1", "紧急": "SEV1",
    "sev2": "SEV2", "p2": "SEV2", "high": "SEV2", "error": "SEV2", "严重": "SEV2",
    "sev3": "SEV3", "p3": "SEV3", "medium": "SEV3", "warn": "SEV3", "warning": "SEV3", "一般": "SEV3",
    "sev4": "SEV4", "p4": "SEV4", "low": "SEV4", "info": "SEV4", "debug": "SEV4", "提示": "SEV4",
}
COMPRESS_WINDOW, COMPRESS_MAXLEN = 300.0, 50        # 压缩滑动窗口（秒）/ 单组容量
RECENT_WINDOW, RECENT_MAXLEN = 300.0, 500           # 同源聚集窗口（秒）/ 单系统容量
UPSTREAM_WINDOW, UPSTREAM_MAX_DELTA = 600.0, 120.0  # 上游活跃窗口 / 时间相关 ts 差上限（秒）
STORM_WINDOW, STORM_WIN_MAXLEN = 300.0, 100000      # 风暴速率窗口（秒）/ 容量上限
STORM_MIN_RATE, STORM_RECOVER_RATE = 2.0, 1.0       # 风暴触发 / 恢复速率（条/秒）
RCA_THRESHOLD = 0.6                                 # RCA 生成阈值
LEVEL_WEIGHTS = {"SEV1": 0.2, "SEV2": 0.1}
COUNTERS = ("received", "silenced", "compressed", "stored", "stormed")
GET_ROUTES = ("stats", "storms", "rcas", "silences")
POST_ROUTES = ("process", "storm/ack", "rca/confirm", "rca/dismiss",
               "silence", "silence/disable")

# 双兼容 DDL：类型选取 SQLite / MySQL 均支持（itsm.py 同模式），id 单列主键
_DDL = (
    """CREATE TABLE IF NOT EXISTS silence_rules(
        id VARCHAR(64) NOT NULL, tenant VARCHAR(64) NOT NULL,
        sys VARCHAR(128) NOT NULL DEFAULT '*', level VARCHAR(16) NOT NULL DEFAULT 'all',
        start_ts REAL NOT NULL DEFAULT 0, end_ts REAL NOT NULL DEFAULT 0,
        reason VARCHAR(255) NOT NULL DEFAULT '', source VARCHAR(24) NOT NULL DEFAULT 'manual',
        enabled INT NOT NULL DEFAULT 1, created_by VARCHAR(64) NOT NULL DEFAULT '',
        created REAL NOT NULL DEFAULT 0, PRIMARY KEY (id))""",
    """CREATE TABLE IF NOT EXISTS alert_storms(
        id VARCHAR(64) NOT NULL, tenant VARCHAR(64) NOT NULL,
        window_start REAL NOT NULL DEFAULT 0, window_end REAL NOT NULL DEFAULT 0,
        peak_rate REAL NOT NULL DEFAULT 0, avg_rate REAL NOT NULL DEFAULT 0,
        systems TEXT, status VARCHAR(16) NOT NULL DEFAULT 'open',
        created REAL NOT NULL DEFAULT 0, PRIMARY KEY (id))""",
    """CREATE TABLE IF NOT EXISTS rca_cases(
        id VARCHAR(64) NOT NULL, tenant VARCHAR(64) NOT NULL,
        ts REAL NOT NULL DEFAULT 0, system VARCHAR(128) NOT NULL DEFAULT '',
        root_alert_id VARCHAR(128) NOT NULL DEFAULT '',
        confidence REAL NOT NULL DEFAULT 0, evidence TEXT,
        status VARCHAR(16) NOT NULL DEFAULT 'open', confirmed_by VARCHAR(64) NOT NULL DEFAULT '',
        created REAL NOT NULL DEFAULT 0, PRIMARY KEY (id))""",
    """CREATE TABLE IF NOT EXISTS gov_stats(
        id VARCHAR(64) NOT NULL, tenant VARCHAR(64) NOT NULL,
        ts REAL NOT NULL DEFAULT 0, received INT NOT NULL DEFAULT 0,
        silenced INT NOT NULL DEFAULT 0, compressed INT NOT NULL DEFAULT 0,
        stored INT NOT NULL DEFAULT 0, stormed INT NOT NULL DEFAULT 0,
        PRIMARY KEY (id))""",
)
_INDEX_SQLITE = (
    "CREATE INDEX IF NOT EXISTS idx_alertgov_silence ON silence_rules(tenant,enabled)",
    "CREATE INDEX IF NOT EXISTS idx_alertgov_storm ON alert_storms(tenant,status,created)",
    "CREATE INDEX IF NOT EXISTS idx_alertgov_rca ON rca_cases(tenant,status,system)",
    "CREATE INDEX IF NOT EXISTS idx_alertgov_stats ON gov_stats(tenant,ts)",
)
_INDEX_MYSQL = (
    ("idx_alertgov_silence", "silence_rules", ("tenant", "enabled")),
    ("idx_alertgov_storm", "alert_storms", ("tenant", "status", "created")),
    ("idx_alertgov_rca", "rca_cases", ("tenant", "status", "system")),
    ("idx_alertgov_stats", "gov_stats", ("tenant", "ts")),
)


def sev_norm(level):
    """把各口径级别归一为 SEV1-SEV4；未知或缺失按最低 SEV4 处理，不虚增评分。"""
    return SEV_MAP.get(str(level).strip().lower(), "SEV4")


def _route(path):
    # 剥掉 /api/ext/alertgov/ 前缀，返回路由名
    return str(path or "").split("?", 1)[0].strip("/").replace("api/ext/alertgov/", "")


def _uid(prefix, *parts):
    raw = "|".join(str(p) for p in parts)
    return "%s-%s" % (prefix, hashlib.md5(raw.encode("utf-8")).hexdigest()[:16])


class AlertGovService:
    """告警治理规则引擎：静默 / 压缩 / 风暴 / 根因评分与治理统计。"""

    def __init__(self, repo, iam=None, platform=None):
        self.repo, self.iam, self.platform = repo, iam, platform
        self._lock = threading.RLock()
        self._ensured = False
        # 内存滑动窗口（_lock 保护）：压缩 / 同源聚集 / 风暴 / 统计缓冲
        self._compress, self._compress_counts = {}, {}  # tenant -> {(system, rule): deque[ts] / 压缩计数}
        self._compress_groups = {}  # tenant -> {(system, rule): 组长压缩组键}，窗口内复用
        self._recent, self._storm_win, self._stats = {}, {}, {}
        self.ensure()

    # ------------------------------------------------------------------ 建表
    def ensure(self):
        """幂等创建告警治理四表与索引（SQLite / MySQL 双兼容）。"""
        if self._ensured:
            return self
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
                        pass  # 索引已存在则忽略
            self._ensured = True
        return self

    # ------------------------------------------------------------------ 管道
    def process(self, tenant, alert, now=None):
        """治理管道入口：返回 {actions, alert}，actions 记录命中的治理动作。"""
        self.ensure()
        if not isinstance(alert, dict):
            raise ValueError("alert 必须为 dict 对象")
        try:
            now = float(now) if now is not None else time.time()
        except (TypeError, ValueError):
            now = time.time()
        alert = dict(alert)
        ts = self._alert_ts(alert, now)
        system = str(alert.get("system") or "")
        rule = str(alert.get("rule") or alert.get("fingerprint") or "")
        level = sev_norm(alert.get("level"))
        alert.update({"ts": ts, "system": system, "rule": rule, "level": level})
        actions = []
        with self._lock:
            self._bump(tenant, "received", now)
            if self._silence_hit(tenant, system, level, now):  # 阶段 1 静默：命中即丢弃
                self._bump(tenant, "silenced", now)
                return {"actions": actions + ["silenced"], "alert": alert}
            passed, group = self._compress_track(tenant, system, rule, ts, now)
            alert["compress_group"] = group  # 阶段 2 压缩：组长与压缩条共用组键
            if not passed:
                self._bump(tenant, "compressed", now)
                return {"actions": actions + ["compressed"], "alert": alert}
            self._assurance_annotate(alert, tenant, now)  # 阶段 3 重保标记（动态探测）
            if self._storm_track(tenant, ts, system, now):  # 阶段 4 风暴
                actions.append("storm_tick")
                self._bump(tenant, "stormed", now)
            self._rca_score(tenant, alert, now)  # 阶段 5 根因评分（rca_score / rca_case）
            self._bump(tenant, "stored", now)  # 阶段 6 放行入库（调用方落 ext_alert_events）
        return {"actions": actions, "alert": alert}

    @staticmethod
    def _alert_ts(alert, now):
        # 解析告警 ts；缺失或非法时回退当前时间
        raw = alert.get("ts")
        if isinstance(raw, bool) or raw in (None, ""):
            return float(now)
        try:
            ts = float(raw)
        except (TypeError, ValueError):
            return float(now)
        return ts if ts > 0 else float(now)

    # ------------------------------------------------------------------ 静默
    def _silence_hit(self, tenant, system, level, now):
        # 双静默表合并判定：alertgov.silence_rules + engine silences（alert-console
        # 创建，全局表无 tenant 列），任一命中即静默
        try:
            rows = self.repo._q(
                "SELECT sys, level, start_ts, end_ts FROM silence_rules "
                "WHERE tenant=? AND enabled=1", (tenant,))
        except Exception:
            rows = []
        for row in rows:
            pattern = str(row.get("sys") or "*")
            if pattern != "*" and pattern != system:
                continue
            want = str(row.get("level") or "all")
            if want != "all" and want != level:
                continue
            try:
                start, end = float(row.get("start_ts") or 0), float(row.get("end_ts") or 0)
            except (TypeError, ValueError):
                continue
            if start <= now <= end:
                return True
        return self._engine_silence_hit(system, level, now)

    def _engine_silence_hit(self, system, level, now):
        # engine 静默表（silences）：scope_type=all/system 精确或通配 +
        # level_filter 归一匹配 + now 在窗口内；表缺失时静默跳过（容错）
        try:
            rows = self.repo._q(
                "SELECT scope_type, scope_value, level_filter, "
                "start_ts, end_ts FROM silences")
        except Exception:
            return False
        for row in rows:
            scope = str(row.get("scope_type") or "all")
            value = str(row.get("scope_value") or "")
            if scope in ("", "all"):
                if value not in ("", "*", system):
                    continue
            elif scope == "system":
                if value not in ("", "*", system):
                    continue
            else:
                continue  # dept 等范围无系统上下文，不参与本判定
            want = str(row.get("level_filter") or "all")
            if want not in ("all", "") and sev_norm(want) != level:
                continue
            try:
                start, end = float(row.get("start_ts") or 0), float(row.get("end_ts") or 0)
            except (TypeError, ValueError):
                continue
            if start <= now <= end:
                return True
        return False

    # ------------------------------------------------------------------ 压缩
    def _compress_track(self, tenant, system, rule, ts, now):
        # 同 (system, rule) 300 秒滑动窗口：首条创建窗口并生成组键，
        # 窗口内后续条压缩并复用组长组键；返回 (是否放行, 压缩组键)
        key = (system, rule)
        bucket = self._compress.setdefault(tenant, {})
        groups = self._compress_groups.setdefault(tenant, {})
        win = bucket.get(key)
        if win is None:
            win = bucket[key] = deque(maxlen=COMPRESS_MAXLEN)
        cut = now - COMPRESS_WINDOW
        while win and float(win[0]) < cut:
            win.popleft()
        if win:
            counts = self._compress_counts.setdefault(tenant, {})
            counts[key] = int(counts.get(key) or 0) + 1
            return False, groups.get(key) or ""
        group = "%s|%s|%d" % (system, rule, int(now))
        groups[key] = group
        win.append(float(ts))
        return True, group

    # ------------------------------------------------------------------ 重保
    def _assurance_annotate(self, alert, tenant, now):
        # 动态探测重保服务并注入标记；兼容 annotate(alert, tenant) 旧签名
        assurance = getattr(self.platform, "assurance", None) if self.platform is not None else None
        annotate = getattr(assurance, "annotate", None) if assurance is not None else None
        if not callable(annotate):
            return
        try:
            annotate(alert, tenant, now)
        except TypeError:
            try:
                annotate(alert, tenant)
            except Exception:
                pass
        except Exception:
            pass

    # ------------------------------------------------------------------ 风暴
    def _storm_track(self, tenant, ts, system, now):
        # 维护 5 分钟告警速率窗口；True 表示当前处于风暴期间（含本次触发）
        win = self._storm_win.get(tenant)
        if win is None:
            win = self._storm_win[tenant] = deque(maxlen=STORM_WIN_MAXLEN)
        win.append(float(ts))
        cut = now - STORM_WINDOW
        while win and float(win[0]) < cut:
            win.popleft()
        rate = len(win) / STORM_WINDOW
        storm = self._open_storm(tenant)
        if storm is None:
            if rate > max(STORM_MIN_RATE, 3.0 * self._baseline_rate(tenant, now)):
                self._create_storm(tenant, win, rate, system, now)
                return True
            return False
        if rate < STORM_RECOVER_RATE:
            self._recover_storm(tenant, storm, now)
            return False
        if rate > float(storm.get("peak_rate") or 0.0):
            self.repo._exec("UPDATE alert_storms SET peak_rate=? WHERE tenant=? AND id=?",
                            (rate, tenant, storm["id"]))
        return True

    def _open_storm(self, tenant):
        try:
            rows = self.repo._q(
                "SELECT * FROM alert_storms WHERE tenant=? AND status='open' "
                "ORDER BY created DESC LIMIT 1", (tenant,))
        except Exception:
            return None
        return rows[0] if rows else None

    def _create_storm(self, tenant, win, rate, system, now):
        # 创建风暴事件：window_start 取窗口内最早告警，systems 汇总涉及系统
        systems = {system} if system else set()
        for name, rec in (self._recent.get(tenant) or {}).items():
            if rec and float(rec[-1]["ts"]) >= now - STORM_WINDOW:
                systems.add(name)
        sid = "storm-%s" % uuid.uuid4().hex[:16]
        start = float(win[0]) if win else now - STORM_WINDOW
        self.repo._exec(
            "INSERT INTO alert_storms(id,tenant,window_start,window_end,peak_rate,"
            "avg_rate,systems,status,created) VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, tenant, start, 0.0, rate, rate,
             ",".join(sorted(x for x in systems if x)), "open", now))

    def _recover_storm(self, tenant, storm, now):
        # 闭合风暴窗口：status → recovered，window_end 缺省补当前时间
        window_end = float(storm.get("window_end") or 0.0) or float(now)
        self.repo._exec("UPDATE alert_storms SET status='recovered', window_end=? "
                        "WHERE tenant=? AND id=?", (window_end, tenant, storm["id"]))

    def _storm_recover_check(self, tenant, now):
        # tick 路径的风暴恢复检测：窗口滑出后速率回落即自动恢复
        win = self._storm_win.get(tenant)
        if win:
            cut = now - STORM_WINDOW
            while win and float(win[0]) < cut:
                win.popleft()
        rate = (len(win) / STORM_WINDOW) if win else 0.0
        storm = self._open_storm(tenant)
        if storm is not None and rate < STORM_RECOVER_RATE:
            self._recover_storm(tenant, storm, now)

    def _baseline_rate(self, tenant, now):
        # 最近 24h 治理吞吐的日均速率（条/秒），无历史时为 0
        try:
            rows = self.repo._q("SELECT SUM(received) AS n FROM gov_stats "
                                "WHERE tenant=? AND ts>=?", (tenant, now - 86400.0))
        except Exception:
            return 0.0
        total = float(rows[0].get("n") or 0.0) if rows else 0.0
        return total / 86400.0 if total > 0 else 0.0

    # ------------------------------------------------------------------ 根因
    def _rca_score(self, tenant, alert, now):
        # 规则引擎评分：同源聚集 / 拓扑传播 / 级别权重 / 时间相关，≥0.6 生成案例
        system, score, evidence = alert["system"], 0.0, []
        bucket = self._recent.setdefault(tenant, {})
        rec = bucket.get(system)
        if rec is None:
            rec = bucket[system] = deque(maxlen=RECENT_MAXLEN)
        cut = now - RECENT_WINDOW
        while rec and float(rec[0]["ts"]) < cut:
            rec.popleft()
        rec.append({"ts": alert["ts"], "rule": alert["rule"], "level": alert["level"]})
        rules = {item["rule"] for item in rec if item.get("rule")}  # 因子 1 同源聚集
        if len(rules) >= 3:
            score += 0.4
            evidence.append({"factor": "同源聚集", "score": 0.4, "ts": alert["ts"],
                             "detail": "系统 %s 5 分钟内出现 %d 条不同规则告警"
                                       % (system or "-", len(rules))})
        ups = self._upstream_systems(tenant, system)  # 因子 2/4 拓扑传播 + 时间相关
        ups_alerts = self._upstream_alerts(tenant, set(ups), now) if ups else []
        if ups_alerts:
            score += 0.3
            evidence.append({"factor": "拓扑传播", "score": 0.3, "ts": alert["ts"],
                             "detail": "上游 %s 存在活跃告警"
                                       % "、".join(sorted({a["system"] for a in ups_alerts}))})
            delta = min(abs(alert["ts"] - item["ts"]) for item in ups_alerts)
            if delta < UPSTREAM_MAX_DELTA:
                score += 0.1
                evidence.append({"factor": "时间相关", "score": 0.1, "ts": alert["ts"],
                                 "detail": "上游告警与本告警时差 %.0f 秒" % delta})
        weight = LEVEL_WEIGHTS.get(alert["level"])  # 因子 3 级别权重
        if weight:
            score += weight
            evidence.append({"factor": "级别权重", "score": weight, "ts": alert["ts"],
                             "detail": "%s 级别加权" % alert["level"]})
        score = round(score, 2)
        alert["rca_score"] = score
        if score >= RCA_THRESHOLD:
            alert["rca_case"] = self._upsert_rca_case(
                tenant, alert, score, evidence, now)["id"]

    def _upstream_systems(self, tenant, system):
        # CMDB 上游推导：优先 impact_upstream，否则 find_ci + rels（depends_on / calls）
        cmdb = getattr(self.platform, "cmdb", None) if self.platform is not None else None
        if cmdb is None or not system:
            return []
        impact = getattr(cmdb, "impact_upstream", None)
        if callable(impact):
            try:
                result = impact(tenant, system)
            except Exception:
                return []
            if isinstance(result, (list, tuple, set)):
                return [str(x) for x in result if x]
            return [str(result)] if result else []
        find, rels = getattr(cmdb, "find_ci", None), getattr(cmdb, "rels", None)
        if not callable(find) or not callable(rels):
            return []
        try:
            ci = find(tenant, system) or {}
            rows = rels(tenant, ci_id=ci.get("id")) if ci.get("id") else []
        except Exception:
            return []
        out, seen, cid = [], set(), ci.get("id")
        for row in rows or []:
            if row.get("src_id") != cid or row.get("rel_key") not in ("depends_on", "calls"):
                continue
            name = row.get("dst_name") or row.get("dst_id")
            if name and name not in seen:
                seen.add(name)
                out.append(str(name))
        return out

    def _upstream_alerts(self, tenant, upstreams, now):
        # 收集上游系统的活跃告警：内存近期窗口 + ext_alert_events 表（10 分钟）
        out = []
        for name, rec in (self._recent.get(tenant) or {}).items():
            if name not in upstreams or not rec:
                continue
            for item in rec:
                if float(item["ts"]) >= now - UPSTREAM_WINDOW:
                    out.append({"system": name, "ts": float(item["ts"]),
                                "rule": item.get("rule") or ""})
        for row in self.recent_alerts(tenant, now - UPSTREAM_WINDOW, now):
            name = str(row.get("system") or "")
            if name in upstreams:
                out.append({"system": name, "ts": float(row.get("ts") or 0),
                            "rule": str(row.get("fingerprint") or row.get("rule") or "")})
        return out

    def _upsert_rca_case(self, tenant, alert, score, evidence, now):
        # 评分达阈值时 upsert RCA 案例：同 system open 复用，confidence 取最大
        system = alert["system"]
        root_id = str(alert.get("id") or "%s|%s|%s" % (system, alert["rule"], alert["ts"]))
        rows = self.repo._q(
            "SELECT * FROM rca_cases WHERE tenant=? AND system=? AND status='open' "
            "ORDER BY created DESC LIMIT 1", (tenant, system))
        merged, confidence = list(evidence), score
        if rows:
            row = rows[0]
            case_id, root_id = row["id"], row.get("root_alert_id") or root_id
            created, confirmed_by = float(row.get("created") or now), row.get("confirmed_by") or ""
            confidence = max(float(row.get("confidence") or 0.0), score)
            try:
                old = json.loads(row.get("evidence") or "[]")
            except (ValueError, TypeError):
                old = []
            merged = (old if isinstance(old, list) else []) + evidence
        else:
            case_id, created, confirmed_by = "rca-%s" % uuid.uuid4().hex[:16], float(now), ""
            confidence = score
        self.repo._upsert(
            "rca_cases",
            ("id", "tenant", "ts", "system", "root_alert_id", "confidence",
             "evidence", "status", "confirmed_by", "created"),
            (case_id, tenant, alert["ts"], system, root_id, confidence,
             json.dumps(merged, ensure_ascii=False), "open", confirmed_by, created))
        return {"id": case_id, "confidence": confidence}

    # ------------------------------------------------------------------ 统计
    @staticmethod
    def _empty_stats(now):
        return {"ts": float(now), **{key: 0 for key in COUNTERS}}

    def _bump(self, tenant, key, now):
        # 治理计数 +1；跨 60 秒窗口时先把旧窗口聚合落表
        st = self._stats.get(tenant)
        if st is None:
            st = self._stats[tenant] = self._empty_stats(now)
        elif now - float(st.get("ts") or 0.0) >= 60.0:
            self._flush_stats(tenant, now)
            st = self._stats[tenant] = self._stats.get(tenant) or self._empty_stats(now)
        st[key] = int(st.get(key) or 0) + 1

    def _flush_stats(self, tenant, now=None):
        # 把当前统计窗口聚合写入 gov_stats 并重置；无数据时仅重置时间戳
        now = float(now) if now is not None else time.time()
        st = self._stats.get(tenant)
        if st is None:
            return False
        if sum(int(st.get(k) or 0) for k in COUNTERS) > 0:
            start = float(st.get("ts") or now)
            try:
                self.repo._upsert(
                    "gov_stats",
                    ("id", "tenant", "ts", "received", "silenced",
                     "compressed", "stored", "stormed"),
                    (_uid("gs", tenant, int(start)), tenant, start,
                     int(st.get("received") or 0), int(st.get("silenced") or 0),
                     int(st.get("compressed") or 0), int(st.get("stored") or 0),
                     int(st.get("stormed") or 0)))
            except Exception:
                return False
        self._stats[tenant] = self._empty_stats(now)
        return True

    def _count_since(self, table, tenant, since):
        try:
            rows = self.repo._q("SELECT COUNT(*) AS n FROM %s WHERE tenant=? AND created>=?"
                                % table, (tenant, since))
        except Exception:
            return 0
        return int(rows[0].get("n") or 0) if rows else 0

    def stats(self, tenant, days=7, now=None):
        """治理统计：按小时聚合 series + 全期 totals + 风暴 / RCA 计数（空表全零）。"""
        self.ensure()
        try:
            days = max(1, min(90, int(days)))
        except (TypeError, ValueError):
            days = 7
        now = float(now) if now is not None else time.time()
        since = now - days * 86400.0
        with self._lock:
            self._flush_stats(tenant, now)
            try:
                rows = self.repo._q("SELECT * FROM gov_stats WHERE tenant=? AND ts>=? "
                                    "ORDER BY ts", (tenant, since))
            except Exception:
                rows = []
        totals, buckets = {key: 0 for key in COUNTERS}, {}
        for row in rows:
            hour = int(float(row.get("ts") or 0) // 3600) * 3600
            bucket = buckets.setdefault(hour, {
                "ts": hour, "received": 0, "silenced": 0, "compressed": 0, "stored": 0})
            for key in COUNTERS:
                value = int(row.get(key) or 0)
                totals[key] += value
                if key != "stormed":
                    bucket[key] += value
        return {"days": days, "series": [buckets[k] for k in sorted(buckets)],
                "totals": totals,
                "storms": self._count_since("alert_storms", tenant, since),
                "rcas": self._count_since("rca_cases", tenant, since)}

    def tick(self, tenant, now=None):
        """周期心跳：flush 统计 + 风暴恢复检测，返回治理摘要。"""
        self.ensure()
        try:
            now = float(now) if now is not None else time.time()
        except (TypeError, ValueError):
            now = time.time()
        with self._lock:
            self._storm_recover_check(tenant, now)
            self._flush_stats(tenant, now)
            try:
                rows = self.repo._q("SELECT COUNT(*) AS n FROM alert_storms "
                                    "WHERE tenant=? AND status='open'", (tenant,))
            except Exception:
                rows = []
            st = self._stats.get(tenant) or self._empty_stats(now)
            return {"tenant": tenant, "ts": now,
                    "open_storms": int(rows[0].get("n") or 0) if rows else 0,
                    "stats_buffer": {key: int(st.get(key) or 0) for key in COUNTERS}}

    # ------------------------------------------------------------------ 查询
    def recent_alerts(self, tenant, start_ts, end_ts):
        # 查询窗口内真实告警事件（ext_alert_events）；表缺失或异常时返回空列表
        try:
            rows = self.repo._q(
                "SELECT * FROM ext_alert_events WHERE tenant=? AND ts>=? AND ts<=? "
                "ORDER BY ts LIMIT 20000", (tenant, float(start_ts), float(end_ts)))
        except Exception:
            return []
        return [dict(r) for r in rows]

    def _list(self, table, tenant, status="", view=None):
        sql, args = "SELECT * FROM %s WHERE tenant=?" % table, [tenant]
        if status:
            sql, args = sql + " AND status=?", args + [str(status)]
        try:
            rows = self.repo._q(sql + " ORDER BY created DESC LIMIT 500", tuple(args))
        except Exception:
            return []
        return [(view(r) if view else dict(r)) for r in rows]

    def list_silences(self, tenant):
        return self._list("silence_rules", tenant)

    def list_storms(self, tenant, status=""):
        return self._list("alert_storms", tenant, status, self._storm_view)

    def list_rcas(self, tenant, status=""):
        return self._list("rca_cases", tenant, status, self._rca_view)

    @staticmethod
    def _storm_view(row):
        row = dict(row)
        row["systems"] = [x for x in str(row.get("systems") or "").split(",") if x]
        return row

    @staticmethod
    def _rca_view(row):
        row = dict(row)
        raw = row.get("evidence")
        try:
            parsed = json.loads(raw) if isinstance(raw, str) and raw.strip() else raw
        except (ValueError, TypeError):
            parsed = []
        row["evidence"] = parsed if isinstance(parsed, list) else []
        return row

    # ------------------------------------------------------------------ 写操作
    def create_silence(self, tenant, payload, user=""):
        # 创建静默规则：sys/level 支持通配，level 归一为 all 或 SEV1-SEV4
        if not isinstance(payload, dict):
            raise ValueError("静默规则必须为 JSON 对象")
        system = str(payload.get("sys") or payload.get("system") or "*").strip() or "*"
        level = str(payload.get("level") or "all").strip() or "all"
        level = sev_norm(level) if level != "all" else level
        try:
            start_ts, end_ts = (float(payload.get("start_ts") or 0.0),
                                float(payload.get("end_ts") or 0.0))
        except (TypeError, ValueError):
            raise ValueError("静默窗口时间必须为数字")
        if end_ts <= start_ts:
            raise ValueError("静默窗口 end_ts 必须大于 start_ts")
        source = str(payload.get("source") or "manual")
        source = source if source in ("manual", "assurance") else "manual"
        row = {"id": _uid("sil", tenant, system, level, int(start_ts)),
               "tenant": tenant, "sys": system, "level": level,
               "start_ts": start_ts, "end_ts": end_ts,
               "reason": str(payload.get("reason") or "")[:240], "source": source,
               "enabled": 1, "created_by": str(user or ""), "created": time.time()}
        self.repo._upsert(
            "silence_rules",
            ("id", "tenant", "sys", "level", "start_ts", "end_ts", "reason",
             "source", "enabled", "created_by", "created"), tuple(row.values()))
        return row

    def disable_silence(self, tenant, sid):
        # 停用静默规则（enabled=0），不存在时报错
        sid = str(sid or "").strip()
        if not sid:
            raise ValueError("缺少静默规则 id")
        if not self.repo._q("SELECT id FROM silence_rules WHERE tenant=? AND id=?",
                            (tenant, sid)):
            raise ValueError("静默规则不存在: %s" % sid)
        self.repo._exec("UPDATE silence_rules SET enabled=0 WHERE tenant=? AND id=?",
                        (tenant, sid))
        return sid
    def ack_storm(self, tenant, sid):
        # 人工确认风暴恢复：status → recovered，闭合 window_end（幂等）
        sid = str(sid or "").strip()
        if not sid:
            raise ValueError("缺少风暴事件 id")
        rows = self.repo._q("SELECT * FROM alert_storms WHERE tenant=? AND id=?", (tenant, sid))
        if not rows:
            raise ValueError("风暴事件不存在: %s" % sid)
        row = dict(rows[0])
        if row.get("status") != "recovered":
            self._recover_storm(tenant, row, time.time())
            row = dict(self.repo._q("SELECT * FROM alert_storms WHERE tenant=? AND id=?",
                                    (tenant, sid))[0])
        return self._storm_view(row)

    def set_rca_status(self, tenant, rid, status, by=""):
        # RCA 案例人工裁决：confirmed / dismissed
        if status not in ("confirmed", "dismissed"):
            raise ValueError("不支持的 RCA 状态: %s" % status)
        rid = str(rid or "").strip()
        if not rid:
            raise ValueError("缺少 RCA 案例 id")
        rows = self.repo._q("SELECT * FROM rca_cases WHERE tenant=? AND id=?",
                            (tenant, rid))
        if not rows:
            raise ValueError("RCA 案例不存在: %s" % rid)
        self.repo._exec("UPDATE rca_cases SET status=?, confirmed_by=? WHERE tenant=? AND id=?",
                        (status, str(by or ""), tenant, rid))
        row = dict(rows[0])
        row.update({"status": status, "confirmed_by": str(by or "")})
        return self._rca_view(row)

    # ------------------------------------------------------------------ API 分派
    def api_get(self, tenant, path, query=None):
        """GET 统一入口 (code, body)：stats / storms / rcas / silences。"""
        self.ensure()
        route = _route(path)
        query = query if isinstance(query, dict) else {}
        try:
            if route == "stats":
                return 200, self.stats(tenant, query.get("days", 7))
            if route == "storms":
                return 200, {"storms": self.list_storms(tenant, query.get("status") or "")}
            if route == "rcas":
                return 200, {"rcas": self.list_rcas(tenant, query.get("status") or "")}
            if route == "silences":
                return 200, {"silences": self.list_silences(tenant)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 404, {"error": "not_found", "path": str(path)}

    def api_post(self, tenant, user, path, body):
        """POST 统一入口 (code, body)：process / storm/ack / rca/* / silence*。"""
        self.ensure()
        route = _route(path)
        if route not in POST_ROUTES:
            return 404, {"error": "not_found", "path": str(path)}
        if not isinstance(body, dict):
            return 400, {"error": "请求体必须为 JSON 对象"}
        try:
            if route == "process":
                if not isinstance(body.get("alert"), dict):
                    return 400, {"error": "alert 必须为对象"}
                return 200, self.process(tenant, body["alert"], body.get("now"))
            if route == "storm/ack":
                return 200, {"storm": self.ack_storm(tenant, body.get("id"))}
            if route in ("rca/confirm", "rca/dismiss"):
                status = "confirmed" if route == "rca/confirm" else "dismissed"
                return 200, {"rca": self.set_rca_status(
                    tenant, body.get("id"), status, body.get("by") or user)}
            if route == "silence":
                return 200, {"silence": self.create_silence(tenant, body, user)}
            if route == "silence/disable":
                return 200, {"ok": True, "id": self.disable_silence(tenant, body.get("id"))}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 404, {"error": "not_found", "path": str(path)}
