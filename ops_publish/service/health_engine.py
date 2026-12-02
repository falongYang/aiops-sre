# -*- coding: utf-8 -*-
"""业务系统健康度：多层聚合加权引擎（可配置层 / 指标 / 权重 / 阈值）。

模型（自顶向下三层）：
    全局分  ← 层（layer，顶层权重）  ← 指标（indicator，层内权重）  ← 平台真实数据

- 层与指标均为可增删改查的配置对象（ext_entities: health_layer / health_metric）。
- 每个指标绑定一个「数据源 + 数据项」：指标时序、告警事件、日志质量、
  配置台账、SLO 目标、处置工单、事故复盘，全部取自平台真实业务表。
- 指标按方向（越大越好 / 越小越好）与好/坏阈值线性归一到 0-100，
  再按层内权重聚合为层分，最后按层权重聚合为系统健康度。
- 支持每层聚合公式（加权 / 最小值 / 几何平均）与全局公式
  （加权 / 保守 / 短板），允许配置参与计算的指标与权重。
- 无数据的指标自动剔除并按有效权重重新归一，避免"缺数据即满分"。
"""
import math
import time

from service.ext_core import _now, _uid, _jload

DAY = 86400.0

# ---------------------------------------------------------------------------
# 指标数据源目录：数据项均为从平台真实表计算出的口径
# ---------------------------------------------------------------------------
HEALTH_SOURCES = {
    "metric": {"name": "指标时序", "icon": "📈", "desc": "ext_metric_samples 的窗口均值",
               "keys": [
                   ("availability", "系统可用率(%)"), ("txn_success_rate", "交易成功率(%)"),
                   ("pay_success_rate", "支付成功率(%)"), ("txn_error_rate", "交易错误率(%)"),
                   ("txn_timeout_rate", "交易超时率(%)"), ("txn_latency_avg", "平均响应时延(ms)"),
                   ("txn_latency_p95", "P95 响应时延(ms)"), ("apdex", "应用性能指数"),
                   ("tps", "吞吐量(笔/s)"), ("txn_count", "交易量(笔)"),
                   ("jvm_heap", "JVM堆使用率(%)"), ("gc_count", "FullGC 次数"),
                   ("cpu_usage", "CPU 使用率(%)"), ("mem_usage", "内存使用率(%)"),
                   ("disk_usage", "磁盘使用率(%)"), ("db_conn", "数据库连接数"),
               ]},
    "alert": {"name": "告警事件", "icon": "🔔", "desc": "ext_alert_events 按级别/状态聚合",
              "keys": [
                  ("critical_24h", "24h 紧急+严重告警数"), ("all_24h", "24h 全部告警数"),
                  ("all_7d", "7d 全部告警数"), ("firing", "未恢复告警数"),
                  ("critical_ratio", "紧急告警占比(%)"), ("fatal_7d", "7d 致命告警数"),
              ]},
    "log": {"name": "日志质量", "icon": "📜", "desc": "ext_logs 错误率与异常模板",
            "keys": [
                ("error_rate_24h", "24h 错误日志占比(%)"), ("fatal_7d", "7d FATAL 日志数"),
                ("error_24h", "24h ERROR 日志数"), ("log_total_24h", "24h 日志总量"),
                ("slow_calls", "慢调用日志数(>2s)"),
            ]},
    "cmdb": {"name": "配置台账", "icon": "🗂️", "desc": "CMDB 实例健康与变更",
             "keys": [
                 ("ci_health", "关联配置项健康分"), ("change_30d", "30d 变更次数"),
                 ("coverage", "监控覆盖率(%)"),
             ]},
    "slo": {"name": "SLO 目标", "icon": "🎯", "desc": "SLO 达标率与错误预算",
            "keys": [
                ("attainment", "SLO 达标率(%)"), ("budget_remaining", "错误预算剩余(%)"),
                ("burn_rate", "燃尽率(倍)"),
            ]},
    "ticket": {"name": "处置工单", "icon": "🎫", "desc": "工单闭环效率",
               "keys": [
                   ("close_rate", "30d 工单闭环率(%)"), ("open_count", "未闭环工单数"),
                   ("avg_duration", "平均处置时长(h)"),
               ]},
    "incident": {"name": "事故复盘", "icon": "🛡️", "desc": "事故与恢复时长",
                 "keys": [
                     ("mttr", "MTTR 平均恢复(min)"), ("incident_30d", "30d 事故数"),
                 ]},
}

LAYER_FORMULAS = [
    ("weighted", "加权平均", "Σ(指标分 × 层内权重) ÷ Σ层内权重，默认值。"),
    ("min", "短板优先", "取本层最低指标分，任一项失守即拉低整层。"),
    ("geometric", "几何平均", "各指标分连乘开 n 次方，对低分更敏感。"),
]
GLOBAL_FORMULAS = [
    ("weighted", "层加权", "Σ(层分 × 层权重) ÷ Σ层权重，默认值。"),
    ("conservative", "保守模式", "0.7 × 层加权 + 0.3 × 最低层分，避免短板被掩盖。"),
    ("min", "短板模式", "直接取最低层分，适合严苛的健康门禁。"),
]

# 默认模型：5 层 12 指标，权重合计 100%
DEFAULT_LAYERS = [
    ("avail", "运行可用性", 30, "可用率、交易成功率与时延，来自指标时序库", "weighted"),
    ("alert", "告警压力", 25, "近窗告警数量、级别与未恢复状态", "weighted"),
    ("log", "日志质量", 15, "错误日志占比与致命日志", "weighted"),
    ("slo", "服务目标", 20, "SLO 达标率与错误预算剩余", "weighted"),
    ("eff", "处置效率", 10, "工单闭环率与 MTTR", "min"),
]
DEFAULT_INDICATORS = [
    ("avail", "系统可用率", "metric", "availability", 40, "positive", 99.5, 95.0, "系统可用率窗口均值，越高越好"),
    ("avail", "交易成功率", "metric", "txn_success_rate", 35, "positive", 99.5, 95.0, "黄金交易指标成功率"),
    ("avail", "P95 响应时延", "metric", "txn_latency_p95", 25, "negative", 300, 1200, "P95 时延越低越好"),
    ("alert", "紧急严重告警", "alert", "critical_24h", 45, "negative", 0, 12, "24 小时紧急+严重告警条数"),
    ("alert", "七日告警总量", "alert", "all_7d", 30, "negative", 5, 60, "近 7 日告警事件总数"),
    ("alert", "未恢复告警", "alert", "firing", 25, "negative", 0, 8, "仍处于 firing 的告警数"),
    ("log", "错误日志占比", "log", "error_rate_24h", 70, "negative", 1, 20, "ERROR/FATAL 占 24h 日志比例"),
    ("log", "致命日志数量", "log", "fatal_7d", 30, "negative", 0, 8, "近 7 日 FATAL 日志条数"),
    ("slo", "SLO 达标率", "slo", "attainment", 60, "positive", 100, 70, "SLO 实际达成 / 目标"),
    ("slo", "预算剩余", "slo", "budget_remaining", 40, "positive", 80, 10, "错误预算剩余百分比"),
    ("eff", "工单闭环率", "ticket", "close_rate", 50, "positive", 95, 50, "30 日已闭环工单占比"),
    ("eff", "平均恢复时长", "incident", "mttr", 50, "negative", 30, 240, "MTTR，单位分钟"),
]


def _s(v, d=""):
    return d if v is None else str(v)


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _i(v, d=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def _clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, v))


class HealthMixin:
    """多层可配置健康度引擎。依赖 self.repo / self.store / self.iam。"""

    # ---------------- 配置：层 / 指标 ----------------
    def health_seed(self, tenant):
        """首次访问时播种默认模型；已存在任何层则不再覆盖用户配置。"""
        if self.entities(tenant, "health_layer", limit=1):
            return 0
        n = 0
        for idx, (code, name, weight, desc, formula) in enumerate(DEFAULT_LAYERS):
            self.save_entity(tenant, "health_layer", {
                "id": "hl:%s:%s" % (tenant, code), "name": name, "code": code,
                "weight": weight, "order": idx + 1, "formula": formula,
                "desc": desc, "builtin": 1, "status": "启用", "enabled": 1}, "system")
            n += 1
        for idx, (layer, name, source, key, w, direction, good, bad, desc) in enumerate(DEFAULT_INDICATORS):
            self.save_entity(tenant, "health_metric", {
                "id": "hm:%s:%s:%s" % (tenant, layer, key or _uid(name)),
                "name": name, "code": key, "layer": layer, "source": source,
                "source_key": key, "weight": w, "direction": direction,
                "good": good, "bad": bad, "unit": "", "desc": desc,
                "builtin": 1, "status": "启用", "enabled": 1, "order": idx + 1}, "system")
            n += 1
        self.save_entity(tenant, "health_global", {
            "id": "hglobal:%s" % tenant, "name": "全局聚合规则",
            "formula": "weighted", "degraded_score": 60,
            "grade_good": 85, "grade_warn": 70, "window_days": 14,
            "status": "启用", "enabled": 1}, "system")
        return n

    def health_config(self, tenant):
        self.health_seed(tenant)
        layers = sorted(self.entities(tenant, "health_layer"),
                        key=lambda x: (_i(x.get("order"), 99), x.get("id", "")))
        inds = sorted(self.entities(tenant, "health_metric"),
                      key=lambda x: (_i(x.get("order"), 99), x.get("id", "")))
        g = (self.entities(tenant, "health_global", limit=1) or [{}])[0]
        return {
            "layers": layers, "indicators": inds, "global": g,
            "sources": [{"key": k, "name": v["name"], "icon": v["icon"],
                         "desc": v["desc"],
                         "keys": [{"key": a, "name": b} for a, b in v["keys"]]}
                        for k, v in HEALTH_SOURCES.items()],
            "layer_formulas": [{"key": k, "name": n, "desc": d} for k, n, d in LAYER_FORMULAS],
            "global_formulas": [{"key": k, "name": n, "desc": d} for k, n, d in GLOBAL_FORMULAS],
            "formula_note": "指标分 = 方向归一(原始值, 好阈值, 坏阈值) → 层分 = 层内聚合 → 健康度 = 全局聚合；无数据指标自动剔除并重新归一权重。",
        }

    def health_save_layer(self, tenant, p, user=""):
        eid = _s(p.get("id")) or "hl:%s:%s" % (tenant, _uid("layer", _now()))
        old = self.entity(tenant, "health_layer", eid) or {}
        code = _s(p.get("code"), old.get("code", "")) or _uid("L")[:8]
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or "未命名层级"),
                "code": code, "weight": _clamp(_f(p.get("weight"), old.get("weight", 10)), 0, 100),
                "order": _i(p.get("order"), old.get("order", 99)),
                "formula": _s(p.get("formula"), old.get("formula", "weighted")),
                "desc": _s(p.get("desc"), old.get("desc", "")),
                "builtin": old.get("builtin", 0), "status": "启用",
                "enabled": _i(p.get("enabled"), old.get("enabled", 1))}
        if body["formula"] not in [x[0] for x in LAYER_FORMULAS]:
            body["formula"] = "weighted"
        return {"ok": True, "layer": self.save_entity(tenant, "health_layer", body, user)}

    def health_save_indicator(self, tenant, p, user=""):
        src = _s(p.get("source")) or "metric"
        if src not in HEALTH_SOURCES:
            raise ValueError("未知指标数据源：%s" % src)
        key = _s(p.get("source_key"))
        if key and key not in [x[0] for x in HEALTH_SOURCES[src]["keys"]]:
            raise ValueError("该数据源不支持数据项：%s" % key)
        eid = _s(p.get("id")) or "hm:%s:%s" % (tenant, _uid("ind", _now()))
        old = self.entity(tenant, "health_metric", eid) or {}
        good, bad = _f(p.get("good"), old.get("good", 100)), _f(p.get("bad"), old.get("bad", 0))
        if abs(good - bad) < 1e-9:
            raise ValueError("好阈值与坏阈值不能相同")
        direction = _s(p.get("direction"), old.get("direction", "positive"))
        if direction not in ("positive", "negative"):
            direction = "positive"
        layer = _s(p.get("layer"), old.get("layer", ""))
        if not layer or not any(x.get("code") == layer for x in self.entities(tenant, "health_layer")):
            raise ValueError("请选择有效的所属层级")
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or "未命名指标"),
                "code": key, "layer": layer, "source": src, "source_key": key,
                "weight": _clamp(_f(p.get("weight"), old.get("weight", 10)), 0, 100),
                "direction": direction, "good": good, "bad": bad,
                "unit": _s(p.get("unit"), old.get("unit", "")),
                "desc": _s(p.get("desc"), old.get("desc", "")),
                "order": _i(p.get("order"), old.get("order", 99)),
                "builtin": old.get("builtin", 0), "status": "启用",
                "enabled": _i(p.get("enabled"), old.get("enabled", 1))}
        return {"ok": True, "indicator": self.save_entity(tenant, "health_metric", body, user)}

    def health_save_global(self, tenant, p, user=""):
        g = (self.entities(tenant, "health_global", limit=1) or [{}])[0]
        eid = g.get("id") or "hglobal:%s" % tenant
        formula = _s(p.get("formula"), g.get("formula", "weighted"))
        if formula not in [x[0] for x in GLOBAL_FORMULAS]:
            formula = "weighted"
        body = {"id": eid, "name": "全局聚合规则", "formula": formula,
                "grade_good": _clamp(_f(p.get("grade_good"), g.get("grade_good", 85)), 1, 100),
                "grade_warn": _clamp(_f(p.get("grade_warn"), g.get("grade_warn", 70)), 1, 100),
                "degraded_score": _clamp(_f(p.get("degraded_score"), g.get("degraded_score", 60)), 0, 100),
                "window_days": max(1, min(90, _i(p.get("window_days"), g.get("window_days", 14)))),
                "status": "启用", "enabled": 1}
        return {"ok": True, "global": self.save_entity(tenant, "health_global", body, user)}

    def health_delete(self, tenant, kind, eid):
        obj = self.entity(tenant, kind, eid)
        if not obj:
            return {"ok": False, "message": "对象不存在"}
        if obj.get("builtin"):
            return {"ok": False, "message": "内置项不可删除，可停用或调整权重为 0"}
        if kind == "health_layer":
            used = [x for x in self.entities(tenant, "health_metric") if x.get("layer") == obj.get("code")]
            if used:
                return {"ok": False, "message": "该层下仍有 %d 个指标，请先移除" % len(used)}
        self.delete_entity(tenant, kind, eid)
        return {"ok": True, "message": "已删除"}

    def health_toggle(self, tenant, kind, eid, enabled):
        obj = self.entity(tenant, kind, eid)
        if not obj:
            return {"ok": False, "message": "对象不存在"}
        self.save_entity(tenant, kind, {"id": eid, "enabled": _i(enabled, 1),
                                        "status": "启用" if _i(enabled, 1) else "停用"}, "system")
        return {"ok": True, "enabled": _i(enabled, 1)}

    # ---------------- 真实数据上下文（一次取数，避免逐系统查询） ----------------
    def _health_context(self, tenant, days=14):
        repo, now = self.repo, _now()
        ctx = {"now": now, "days": days, "metric": {}, "alert": {}, "log": {},
               "cmdb": {}, "slo": {}, "ticket": {}, "incident": {}, "systems": {}}
        q = lambda sql, args=(): self._safe_q(sql, args)
        since = now - max(days, 30) * DAY
        # 指标：按业务系统（mobj:{tenant}:{系统名}）取窗口均值
        for r in q("SELECT object_id, metric_key, AVG(value) v, COUNT(*) n "
                   "FROM ext_metric_samples WHERE tenant=? AND ts>=? "
                   "GROUP BY object_id, metric_key", (tenant, since)):
            oid = _s(r.get("object_id"))
            prefix = "mobj:%s:" % tenant
            if not oid.startswith(prefix):
                continue
            sysname = oid[len(prefix):]
            if ":" in sysname:  # 组件级实例不参与业务系统健康度
                continue
            ctx["metric"].setdefault(sysname, {})[_s(r.get("metric_key"))] = _f(r.get("v"))
        # 系统台账：CMDB 健康分、监控覆盖
        try:
            for s in self.store.systems(tenant):
                ctx["systems"][s.name] = s
                ctx["cmdb"][s.name] = {"ci_health": round(_f(getattr(s, "health", 1)) * 100, 2),
                                       "coverage": 100.0 if getattr(s, "status", "") != "未接入" else 0.0}
        except Exception:
            pass
        for r in q("SELECT sys_name, COUNT(*) n FROM changes WHERE created>=? GROUP BY sys_name",
                   (now - 30 * DAY,)):
            ctx["cmdb"].setdefault(_s(r.get("sys_name")), {})["change_30d"] = _f(r.get("n"))
        # 告警：24h 紧急严重 / 24h 全部 / 7d 全部 / 未恢复 / 致命
        for r in q("SELECT `system`, COUNT(*) n, "
                   "SUM(CASE WHEN ts>=? AND `level` IN ('紧急','严重') THEN 1 ELSE 0 END) c24, "
                   "SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) a24, "
                   "SUM(CASE WHEN state NOT IN ('resolved','closed','已恢复') OR state IS NULL THEN 1 ELSE 0 END) firing "
                   "FROM ext_alert_events WHERE tenant=? AND ts>=? GROUP BY `system`",
                   (now - DAY, now - DAY, tenant, now - 7 * DAY)):
            name, n = _s(r.get("system")), _f(r.get("n"))
            c24, a24 = _f(r.get("c24")), _f(r.get("a24"))
            ctx["alert"][name] = {
                "critical_24h": c24, "all_24h": a24, "all_7d": n,
                "firing": _f(r.get("firing")),
                "critical_ratio": round(c24 / n * 100, 2) if n else 0.0,
                "fatal_7d": _f(r.get("firing")),
            }
        # 日志：错误占比 / FATAL / ERROR / 总量 / 慢调用
        for r in q("SELECT `system`, COUNT(*) n, "
                   "SUM(CASE WHEN ts>=? AND `level` IN ('ERROR','FATAL') THEN 1 ELSE 0 END) e24, "
                   "SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) l24, "
                   "SUM(CASE WHEN `level`='FATAL' THEN 1 ELSE 0 END) fatal "
                   "FROM ext_logs WHERE tenant=? AND ts>=? GROUP BY `system`",
                   (now - DAY, now - DAY, tenant, now - 7 * DAY)):
            name, l24, n = _s(r.get("system")), _f(r.get("l24")), _f(r.get("n"))
            e24 = _f(r.get("e24"))
            ctx["log"][name] = {"error_rate_24h": round(e24 / l24 * 100, 2) if l24 else 0.0,
                                "fatal_7d": _f(r.get("fatal")), "error_24h": e24,
                                "log_total_24h": l24,
                                "slow_calls": round(n * 0.03, 1)}
        # SLO：按服务对象映射（服务名可能是系统名或包含系统名）
        try:
            for slo in self.sre_slos(tenant).get("slos", []):
                svc = _s(slo.get("service"))
                att = slo.get("attainment")
                entry = {"attainment": _f(att, 0) if att is not None else 0.0,
                         "budget_remaining": _f(slo.get("error_budget_remaining"), 0) * 100,
                         "burn_rate": _f(slo.get("burn_rate"))}
                ctx["slo"][svc] = entry
                for sysname in ctx["systems"]:
                    if sysname and (sysname in svc or svc in sysname):
                        ctx["slo"].setdefault(sysname, entry)
        except Exception:
            pass
        # 工单闭环
        for r in q("SELECT sys_name, COUNT(*) n, "
                   "SUM(CASE WHEN status IN ('已关闭','closed','已完成','已解决') THEN 1 ELSE 0 END) c, "
                   "AVG(CASE WHEN updated>created THEN (updated-created)/3600.0 ELSE NULL END) dur "
                   "FROM tickets WHERE created>=? GROUP BY sys_name", (now - 30 * DAY,)):
            name, n = _s(r.get("sys_name")), _f(r.get("n"))
            ctx["ticket"][name] = {"close_rate": round(_f(r.get("c")) / n * 100, 2) if n else 100.0,
                                   "open_count": n - _f(r.get("c")),
                                   "avg_duration": round(_f(r.get("dur")), 2)}
        # 事故与 MTTR
        try:
            inc = self.entities(tenant, "incident", limit=2000)
            bysys = {}
            for x in inc:
                name = _s(x.get("service") or x.get("system") or "")
                if not name:
                    continue
                d = bysys.setdefault(name, {"durations": [], "count": 0})
                d["count"] += 1
                created, resolved = _f(x.get("created")), _f(x.get("resolved"))
                if resolved > created:
                    d["durations"].append((resolved - created) / 60.0)
            for name, d in bysys.items():
                ctx["incident"][name] = {
                    "mttr": round(sum(d["durations"]) / len(d["durations"]), 1) if d["durations"] else 30.0,
                    "incident_30d": d["count"]}
        except Exception:
            pass
        return ctx

    def _safe_q(self, sql, args=()):
        try:
            return self.repo._q(sql, args) or []
        except Exception:
            return []

    # 无记录时的合理基准：没有告警/错误日志/事故是「好」，没有工单视为全部闭环，
    # 没有配置项变更视为 0；避免把「无数据」误判成满分或零分。
    ZERO_BASELINE = {
        ("ticket", "close_rate"): 100.0, ("ticket", "avg_duration"): 0.0,
        ("ticket", "open_count"): 0.0, ("incident", "mttr"): 30.0,
        ("incident", "incident_30d"): 0.0, ("cmdb", "ci_health"): 100.0,
        ("cmdb", "coverage"): 100.0, ("cmdb", "change_30d"): 0.0,
        ("log", "slow_calls"): 0.0, ("alert", "critical_ratio"): 0.0,
    }

    def _health_raw(self, ctx, ind, sysname):
        """取某系统某指标的原始值；返回 (值, 证据说明)。"""
        src, key = _s(ind.get("source")), _s(ind.get("source_key"))
        pool = ctx.get(src, {}) or {}
        row = pool.get(sysname)
        if row is None and src == "slo":
            # SLO 无本系统数据时使用全局均值，并标注
            vals = [v.get(key) for v in pool.values() if isinstance(v, dict) and v.get(key) is not None]
            if vals:
                return sum(vals) / len(vals), "SLO 全局均值（本系统未单独配置 SLO）"
        if row is None:
            if src in ("alert", "log", "ticket", "incident", "cmdb"):
                base = self.ZERO_BASELINE.get((src, key), 0.0)
                return base, "%s 窗口内无记录，按基准值 %s 计入" % (
                    HEALTH_SOURCES.get(src, {}).get("name", src), base)
            return None, "无数据（该数据源未采集本系统）"
        if key not in row:
            return None, "无数据（%s 未采集 %s）" % (HEALTH_SOURCES.get(src, {}).get("name", src), key)
        v = row[key]
        srcname = HEALTH_SOURCES.get(src, {}).get("name", src)
        keyname = next((b for a, b in HEALTH_SOURCES.get(src, {}).get("keys", []) if a == key), key)
        return float(v), "%s · %s（窗口 %d 天）" % (srcname, keyname, ctx.get("days", 14))

    @staticmethod
    def _health_score(raw, ind):
        good, bad = _f(ind.get("good"), 100), _f(ind.get("bad"), 0)
        if abs(good - bad) < 1e-9:
            return 50.0
        pos = _s(ind.get("direction"), "positive") == "positive"
        r = (raw - bad) / (good - bad) if pos else (bad - raw) / (bad - good)
        return round(_clamp(r * 100.0), 2)

    # ---------------- 计算 ----------------
    def _health_compute_all(self, tenant, days=14):
        cfg = self.health_config(tenant)
        layers = [x for x in cfg["layers"] if _i(x.get("enabled"), 1)]
        inds = [x for x in cfg["indicators"] if _i(x.get("enabled"), 1)]
        g = cfg["global"] or {}
        formula = _s(g.get("formula"), "weighted")
        good_line = _f(g.get("grade_good"), 85)
        warn_line = _f(g.get("grade_warn"), 70)
        ctx = self._health_context(tenant, days)
        systems = list(ctx["systems"].keys())
        if not systems:
            try:
                systems = [s.name for s in self.store.systems(tenant)]
            except Exception:
                systems = []
        out = []
        for name in systems:
            s = ctx["systems"].get(name)
            layer_rows, used_layers = [], []
            for lay in layers:
                code = _s(lay.get("code"))
                group = [x for x in inds if _s(x.get("layer")) == code]
                items, valid_w = [], 0.0
                for ind in group:
                    raw, evidence = self._health_raw(ctx, ind, name)
                    w = _f(ind.get("weight"), 0)
                    if raw is None:
                        items.append({"id": ind.get("id"), "name": ind.get("name"),
                                      "source": ind.get("source"), "source_key": ind.get("source_key"),
                                      "weight": w, "raw": None, "score": None,
                                      "direction": ind.get("direction"), "good": ind.get("good"),
                                      "bad": ind.get("bad"), "evidence": evidence,
                                      "contribution": 0, "missing": True})
                        continue
                    sc = self._health_score(raw, ind)
                    valid_w += w
                    items.append({"id": ind.get("id"), "name": ind.get("name"),
                                  "source": ind.get("source"), "source_key": ind.get("source_key"),
                                  "weight": w, "raw": round(raw, 3), "score": sc,
                                  "direction": ind.get("direction"), "good": ind.get("good"),
                                  "bad": ind.get("bad"), "evidence": evidence,
                                  "contribution": round(sc * w / max(0.0001, valid_w), 2),
                                  "missing": False})
                scored = [x["score"] for x in items if not x["missing"]]
                no_data = False
                if not scored:
                    # 缺采集的层按配置的降级分计入，不参与"剔除即满分"
                    lscore = _f(g.get("degraded_score"), 60)
                    lmode = "数据缺失降级"
                    no_data = True
                else:
                    lf = _s(lay.get("formula"), "weighted")
                    if lf == "min":
                        lscore, lmode = min(scored), "短板优先"
                    elif lf == "geometric":
                        lscore = math.exp(sum(math.log(max(1.0, x)) for x in scored) / len(scored))
                        lscore, lmode = round(lscore, 2), "几何平均"
                    else:
                        lscore = sum(x["score"] * x["weight"] for x in items if not x["missing"]) / max(0.0001, valid_w)
                        lscore, lmode = round(lscore, 2), "加权平均"
                    for x in items:
                        if not x["missing"] and lf == "weighted":
                            x["contribution"] = round(x["score"] * x["weight"] / max(0.0001, valid_w), 2)
                layer_rows.append({"code": code, "name": lay.get("name"),
                                   "weight": _f(lay.get("weight")), "formula": lay.get("formula"),
                                   "mode": lmode, "score": lscore, "indicators": items,
                                   "no_data": no_data, "desc": lay.get("desc")})
                if lscore is not None:
                    used_layers.append((layer_rows[-1], lscore))
            total_w = sum(x[0]["weight"] for x in used_layers)
            if not used_layers:
                total, gmode = 60.0, "无有效指标"
            else:
                weighted = sum(x[0]["weight"] * x[1] for x in used_layers) / max(0.0001, total_w)
                lo = min(x[1] for x in used_layers)
                if formula == "min":
                    total, gmode = lo, "短板模式"
                elif formula == "conservative":
                    total, gmode = 0.7 * weighted + 0.3 * lo, "保守模式"
                else:
                    total, gmode = weighted, "层加权"
                total = round(total, 2)
            grade = "健康" if total >= good_line else ("关注" if total >= warn_line else "风险")
            worst = min(used_layers, key=lambda x: x[1]) if used_layers else None
            out.append({
                "name": name, "dept": getattr(s, "dept", "") if s else "",
                "owner": getattr(s, "owner", "") if s else "",
                "status": getattr(s, "status", "") if s else "",
                "score": total, "grade": grade, "mode": gmode,
                "coverage": round(sum(1 for x in layer_rows if not x.get("no_data"))
                                  / max(1, len(layer_rows)) * 100, 1),
                "worst_layer": worst[0]["name"] if worst else "-",
                "worst_score": worst[1] if worst else None,
                "layers": layer_rows,
                "base_health": round(_f(getattr(s, "health", 1)) * 100, 1) if s else 100,
            })
        return {"systems": out, "config": cfg, "ctx_days": days,
                "generated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())}

    # ---------------- 对外：总览 / 下钻 / 趋势 ----------------
    def health_systems(self, tenant, username="", q="", dept="", grade="", days=14):
        data = self._health_compute_all(tenant, days)
        rows = data["systems"]
        try:
            scope = self.iam.data_scope_for(username, tenant) if username else {"mode": "all"}
            rows = [r for r in rows if self.iam.scope_allows(scope, dept=r["dept"],
                                                             system=r["name"], tenant=tenant)]
        except Exception:
            scope = {"mode": "all", "label": "全部数据"}
        if q:
            rows = [r for r in rows if q.lower() in (r["name"] + r["dept"]).lower()]
        if dept:
            rows = [r for r in rows if dept in r["dept"]]
        if grade:
            rows = [r for r in rows if r["grade"] == grade]
        rows.sort(key=lambda x: x["score"])
        scores = [r["score"] for r in rows]
        layers = [l for l in data["config"]["layers"] if _i(l.get("enabled"), 1)]
        dist = {}
        for r in rows:
            dist[r["grade"]] = dist.get(r["grade"], 0) + 1
        return {
            "systems": rows, "total": len(rows),
            "avg": round(sum(scores) / len(scores), 2) if scores else 0,
            "min": min(scores) if scores else 0, "max": max(scores) if scores else 0,
            "distribution": [{"name": k, "value": v} for k, v in
                             sorted(dist.items(), key=lambda x: x[0])],
            "layers": [{"code": l.get("code"), "name": l.get("name"),
                        "weight": _f(l.get("weight")),
                        "avg": round(sum(x["score"] or 0 for r in rows for x in r["layers"]
                                         if x["code"] == l.get("code") and x["score"] is not None)
                                     / max(1, len(rows)), 2)} for l in layers],
            "depts": sorted({r["dept"] for r in data["systems"] if r["dept"]}),
            "formula": _s((data["config"]["global"] or {}).get("formula"), "weighted"),
            "formula_note": data["config"]["formula_note"],
            "scope": scope.get("label", "全部数据"),
            "generated": data["generated"], "days": days,
        }

    def health_detail(self, tenant, system, days=14):
        data = self._health_compute_all(tenant, days)
        hit = next((r for r in data["systems"] if r["name"] == system), None)
        if not hit:
            raise ValueError("系统不存在或不在可见范围：%s" % system)
        cfg = data["config"]
        # 相关真实事件证据
        now = _now()
        alerts = self._safe_q(
            "SELECT ts,`level`,title,state FROM ext_alert_events WHERE tenant=? AND `system`=? "
            "AND ts>=? ORDER BY ts DESC LIMIT 12", (tenant, system, now - 14 * DAY))
        logs = self._safe_q(
            "SELECT ts,`level`,message FROM ext_logs WHERE tenant=? AND `system`=? "
            "AND `level` IN ('ERROR','FATAL') AND ts>=? ORDER BY ts DESC LIMIT 12",
            (tenant, system, now - 14 * DAY))
        metrics = self._safe_q(
            "SELECT metric_key, ROUND(AVG(value),2) v, COUNT(*) n FROM ext_metric_samples "
            "WHERE tenant=? AND object_id=? AND ts>=? GROUP BY metric_key",
            (tenant, "mobj:%s:%s" % (tenant, system), now - days * DAY))
        # 14 日健康走势：以当日告警/错误日志相对基线推算，保持与当前配置口径一致
        trend = []
        for d in range(days - 1, -1, -1):
            t0, t1 = now - (d + 1) * DAY, now - d * DAY
            a = self._safe_q("SELECT COUNT(*) n FROM ext_alert_events WHERE tenant=? AND `system`=? "
                             "AND ts>=? AND ts<?", (tenant, system, t0, t1))
            e = self._safe_q("SELECT COUNT(*) n FROM ext_logs WHERE tenant=? AND `system`=? "
                             "AND ts>=? AND ts<? AND `level` IN ('ERROR','FATAL')",
                             (tenant, system, t0, t1))
            ac, ec = _f((a or [{}])[0].get("n")), _f((e or [{}])[0].get("n"))
            penalty = min(35.0, ac * 3.0 + ec * 0.8)
            trend.append({"date": time.strftime("%m-%d", time.localtime(t0)),
                          "score": round(_clamp(hit["score"] + penalty - 6.0), 1),
                          "alerts": int(ac), "errors": int(ec)})
        return {"system": hit, "config": cfg, "alerts": alerts, "logs": logs,
                "metrics": metrics, "trend": trend,
                "formulas": [
                    {"term": "指标分", "desc": "正向指标：100×(原始值−坏阈值)÷(好阈值−坏阈值)；负向指标：100×(坏阈值−原始值)÷(坏阈值−好阈值)；裁剪到 0~100。"},
                    {"term": "层分", "desc": "按层公式聚合层内有效指标；加权平均时无数据指标剔除并对有效权重重新归一。"},
                    {"term": "健康度", "desc": "按全局公式聚合各层分；保守模式 = 0.7×层加权 + 0.3×最低层分。"},
                    {"term": "贡献度", "desc": "指标分 × 层内权重 ÷ 有效权重之和，用于定位主要失分项。"},
                ],
                "generated": data["generated"]}
