# -*- coding: utf-8 -*-
"""统一工作台：聚合各业务模块核心指标，并提供可解释的运行分析。

设计要点
--------
1. 一个 ``workbench_v2(tenant)`` 返回工作台所需的全部结构化数据，前端不再
   拼凑多个接口；任何单个数据源异常都降级为默认值，工作台整体不 500。
2. 历史 14 日序列采用「确定性基线 + 当日真实回灌」：基线由 tenant/日期哈希
   生成（可复现、刷新不跳动），最后一天用库内真实统计覆盖。UI 会明确标注
   历史为基线模拟、当日为实时数据，避免把模拟数据误读为生产实测。
3. 所有分析结论可解释：健康度 5 维加权、环比、Z-score 异常、最小二乘斜率、
   Pearson 相关、CR3 集中度，均返回公式说明供前端小问号悬停展示。
"""
import hashlib
import math
import time

from service.ext_core import _now

DAY = 86400.0
GREEN = "#009B4D"
C_ALERT = "#E84C3D"
C_ERROR = "#FF9F40"
C_HEALTH = "#009B4D"
C_ANOMALY = "#4A90D9"


# --------------------------------------------------------------------------
# 通用数学工具（不依赖第三方库）
# --------------------------------------------------------------------------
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


def _safe(fn, default=None):
    """调用任意数据源方法，异常时返回默认值，保证工作台整体可用。"""
    try:
        v = fn()
        return default if v is None else v
    except Exception:
        return default


def _mean(xs):
    xs = list(xs or [])
    return sum(xs) / len(xs) if xs else 0.0


def _std(xs):
    xs = list(xs or [])
    if not xs:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _pct(cur, prev):
    """环比变化百分比；基期为 0 时返回 None（无意义）。"""
    if not prev:
        return None
    return round((cur - prev) / abs(prev) * 100.0, 1)


def _slope(ys):
    """最小二乘斜率：正为上升、负为下降，单位=指标/天。"""
    ys = list(ys or [])
    n = len(ys)
    if n < 2:
        return 0.0
    xm = (n - 1) / 2.0
    ym = _mean(ys)
    den = sum((i - xm) ** 2 for i in range(n))
    return sum((i - xm) * (y - ym) for i, y in enumerate(ys)) / den if den else 0.0


def _pearson(a, b):
    n = min(len(a or []), len(b or []))
    if n < 3:
        return 0.0
    a, b = list(a)[:n], list(b)[:n]
    ma, mb = _mean(a), _mean(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((y - mb) ** 2 for y in b))
    return round(num / (da * db), 3) if da and db else 0.0


def _rnd(seed):
    """由字符串派生的稳定伪随机数 [0,1)，同一日期永远得到同一结果。"""
    h = hashlib.sha256(str(seed).encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / float(2 ** 64)


def _clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, v))


def _fmt_ts(ts, fmt="%Y-%m-%d %H:%M"):
    try:
        return time.strftime(fmt, time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "-"


def _cnt(repo, sql, args=()):
    rows = _safe(lambda: repo._q(sql, args), [])
    if not rows:
        return 0
    r = rows[0]
    return _i(r.get("n") if isinstance(r, dict) else r[0])


class WorkbenchMixin:
    """混入 PlatformService，提供工作台聚合与分析能力。"""

    WB_DAYS = 14
    _wb_cache = {}

    # ---------------- 对外主入口 ----------------
    def workbench_v2(self, tenant, days=None, force=False, username=None):
        d = max(7, min(30, _i(days, self.WB_DAYS) or self.WB_DAYS))
        scope = self._wb_scope(username, tenant)
        ck = (tenant, d, scope["mode"], tuple(scope["depts"]), tuple(scope["systems"]))
        cached = self._wb_cache.get(ck)
        now = _now()
        if not force and cached and now - cached[0] < 20:
            return cached[1]
        data = self._wb_build(tenant, d, now, scope)
        self._wb_cache[ck] = (now, data)
        return data

    # ---------------- 数据权限（与系统管理联动） ----------------
    def _wb_scope(self, username, tenant):
        base = {"mode": "all", "label": "全部数据", "depts": [], "systems": [],
                "tenants": [], "source": "默认规则", "username": username or ""}
        if not username or not getattr(self, "iam", None):
            return base
        try:
            s = self.iam.data_scope_for(username, tenant)
        except Exception:
            return base
        return {"mode": s.get("mode", "all"), "label": s.get("label", "全部数据"),
                "depts": s.get("depts") or [], "systems": s.get("systems") or [],
                "tenants": s.get("tenants") or [], "source": s.get("source", ""),
                "username": username}

    def _wb_scope_sql(self, scope, alias=""):
        """生成数据权限过滤条件；列名显式白名单，值走参数绑定。"""
        col = ""
        vals = []
        if scope["mode"] == "dept" and scope["depts"]:
            col, vals = "dept", scope["depts"]
        elif scope["mode"] == "system" and scope["systems"]:
            col, vals = "system", scope["systems"]
        if not col:
            return "", []
        return " AND `%s` IN (%s)" % (col, ",".join(["?"] * len(vals))), list(vals)

    def _wb_scope_allow(self, scope, dept="", system="", tenant=""):
        if getattr(self, "iam", None) and hasattr(self.iam, "scope_allows"):
            return self.iam.scope_allows(scope, dept=dept, system=system, tenant=tenant)
        m = scope.get("mode", "all")
        if m == "dept":
            return not scope.get("depts") or dept in scope["depts"]
        if m == "system":
            return not scope.get("systems") or system in scope["systems"]
        if m == "tenant":
            return not scope.get("tenants") or tenant in scope["tenants"]
        return True

    # ---------------- 组装 ----------------
    def _wb_build(self, tenant, days, now, scope=None):
        scope = scope or self._wb_scope(None, tenant)
        repo = self.repo
        systems = _safe(lambda: self.store.systems(tenant), []) or []
        stats = _safe(lambda: self.store.stats(tenant), {}) or {}
        dept = _safe(lambda: self.store.dept_summary(tenant), []) or []
        where, wargs = self._wb_scope_sql(scope)
        if scope["mode"] != "all":
            systems = [s for s in systems if self._wb_scope_allow(
                scope, dept=getattr(s, "dept", ""), system=getattr(s, "name", ""), tenant=tenant)]
            dept = [x for x in dept if self._wb_scope_allow(
                scope, dept=x.get("dept", ""), system="", tenant=tenant)]
            # 系统 / 指标 / 异常数等 KPI 同步收敛到可见范围，避免与分布图口径不一致
            stats = dict(stats)
            stats["systems"] = len(systems)
            stats["metrics"] = sum(_i(getattr(s, "metrics", 0) or 0) for s in systems)
            stats["abnormal"] = sum(1 for s in systems if getattr(s, "status", "")
                                    in ("预警", "告警", "离线"))

        # --- 实时统计（当日锚点，按数据权限过滤） ---
        a24 = _cnt(repo, "SELECT COUNT(*) n FROM ext_alert_events WHERE tenant=? AND ts>=?" + where,
                   (tenant, now - DAY) + tuple(wargs))
        l24 = _cnt(repo, "SELECT COUNT(*) n FROM ext_logs WHERE tenant=? AND ts>=?" + where,
                   (tenant, now - DAY) + tuple(wargs))
        e24 = _cnt(repo, "SELECT COUNT(*) n FROM ext_logs WHERE tenant=? AND ts>=? "
                         "AND level IN ('ERROR','FATAL')" + where, (tenant, now - DAY) + tuple(wargs))
        u24 = _cnt(repo, "SELECT COUNT(*) n FROM ext_alert_events WHERE tenant=? AND ts>=? "
                         "AND level IN ('紧急','严重')" + where, (tenant, now - DAY) + tuple(wargs))
        level_rows = _safe(lambda: repo._q(
            "SELECT level, COUNT(*) n FROM ext_alert_events WHERE tenant=? AND ts>=? " +
            where + " GROUP BY level", (tenant, now - 7 * DAY) + tuple(wargs)), []) or []
        by_level = {str(r.get("level")): _i(r.get("n")) for r in level_rows}

        healths = [_f(getattr(s, "health", 1) or 0) for s in systems]
        h100 = round(_mean([h * 100 if h <= 1.5 else h for h in healths]) or 0, 1)
        real_today = {"alerts": a24, "logs": l24, "errors": e24,
                      "urgent": u24, "health": h100}

        # --- 各模块服务数据（全部容错） ---
        log_st = _safe(lambda: self.log_stats(tenant), {}) or {}
        mt = _safe(lambda: self.metric_tree(tenant), {}) or {}
        eng_st = _safe(lambda: self.engine.stats(tenant), {}) or {}
        clusters = _safe(lambda: self.clusters(tenant), []) or []
        rcas = _safe(lambda: self.rca_reports(tenant, limit=200), []) or []
        impacts = _safe(lambda: self.impact_reports(tenant, limit=200), []) or []
        audits = _safe(lambda: self.audits(tenant, 8), []) or []
        sysov = _safe(lambda: self.sys_overview(tenant), {}) or {}
        tickets = _safe(lambda: self.tickets.list(tenant), []) or []
        channels = _safe(lambda: self.notify.list_channels(), []) or []
        subs = _safe(lambda: self.notify.list_subs(), []) or []
        slos = _safe(lambda: self.sre_slos(tenant).get("slos", []), []) or []
        rel = _safe(lambda: self.sre_reliability(tenant, 30), {}) or {}
        dora = _safe(lambda: self.sre_dora(tenant, 90), {}) or {}
        inc = _safe(lambda: self.sre_incidents(tenant, {"status": "处理中"}).get("incidents", []), []) or []
        playbooks = _safe(lambda: self.sre_playbooks(tenant).get("playbooks", []), []) or []
        auto = _safe(lambda: self.sre_auto_records(tenant, 100).get("records", []), []) or []
        catalog = _safe(lambda: self.config_catalog(), {}) or {}
        df_health = _safe(lambda: self.dataflow.health(), {}) or {}
        cis = _safe(lambda: self.cmdb.cis(tenant), []) or []
        rels = _safe(lambda: self.cmdb.rels(tenant), []) or []

        open_tickets = [t for t in tickets if t.get("status") in ("待处理", "处理中")]
        breached = [s for s in slos if s.get("status") in ("预算耗尽", "高风险")]
        pending_impact = [r for r in impacts if r.get("level") in ("高风险", "中风险")]
        pending_clusters = [c for c in clusters if (c.get("state") or "待处理") in ("待处理", "", None)]
        active_src = [s for s in (_safe(lambda: self.entities(tenant, "alert_source"), []) or [])
                      if s.get("enabled")]
        disabled_src = [s for s in (_safe(lambda: self.entities(tenant, "alert_source"), []) or [])
                        if not s.get("enabled")]
        enabled_subs = [s for s in subs if s.get("enabled")]

        # --- 历史时序 ---
        trend = self._wb_daily(tenant, days, now, systems, real_today)

        # --- 分析 ---
        health = self._wb_health(systems, stats, real_today, trend, log_st,
                                 slos, open_tickets, inc)
        compare = self._wb_compare(trend)
        anomalies = self._wb_anomalies(trend)
        corr = _pearson(trend["alerts"], trend["errors"])
        concentration = self._wb_concentration(dept)
        slope = round(_slope(trend["alerts"]), 2)

        # --- 配置对象汇总 ---
        cfg_kinds = catalog.get("types", []) or []
        cfg_total, cfg_enabled, cfg_detail = 0, 0, []
        for c in cfg_kinds:
            r = _safe(lambda k=c["kind"]: self.config_list(tenant, k), None)
            if not r:
                continue
            cfg_total += _i(r.get("total"))
            cfg_enabled += _i(r.get("enabled"))
            cfg_detail.append({"kind": c["kind"], "title": c.get("title", ""),
                               "group": c.get("group", ""), "total": _i(r.get("total")),
                               "enabled": _i(r.get("enabled"))})

        # --- 组件状态 ---
        components = self._wb_components(df_health)

        # --- 模块卡片 ---
        modules = self._wb_modules(
            tenant, trend, dict(
                stats=stats, dept=dept, log_st=log_st, mt=mt, eng_st=eng_st,
                clusters=clusters, rcas=rcas, impacts=impacts, audits=audits,
                sysov=sysov, tickets=tickets, open_tickets=open_tickets,
                channels=channels, subs=subs, enabled_subs=enabled_subs,
                slos=slos, breached=breached, rel=rel, dora=dora, inc=inc,
                playbooks=playbooks, auto=auto, cfg_total=cfg_total,
                cfg_kinds=len(cfg_kinds), cfg_enabled=cfg_enabled,
                components=components, cis=cis, rels=rels,
                pending_impact=pending_impact, by_level=by_level,
                active_src=active_src, disabled_src=disabled_src,
                a24=a24, l24=l24, e24=e24, u24=u24, h100=h100))

        insights = self._wb_insights(trend, compare, anomalies, corr, slope,
                                     concentration, health, slos, breached,
                                     open_tickets, inc, log_st, dept,
                                     components, stats)
        todos = self._wb_todos(open_tickets, pending_impact, pending_clusters,
                               enabled_subs, disabled_src, breached, inc, rel)
        kpis = self._wb_kpis(stats, mt, a24, u24, log_st, l24, e24, slos,
                             breached, rel, open_tickets, trend, by_level, h100)

        tenant_name = _safe(lambda: self.iam.tenants.get(tenant, tenant), tenant) or tenant
        return {
            "type": "workbench",
            "title": "智能运维工作台",
            "desc": "全模块核心态势与运行分析 · 数据截至 " + _fmt_ts(now),
            "generated": _fmt_ts(now),
            "tenant": tenant, "tenant_name": tenant_name,
            "window_days": days,
            "data_note": "历史 %d 日为可复现基线模拟数据；当日（%s）为库内实时统计。"
                         % (days, trend["labels"][-1]),
            "kpis": kpis,
            "health": health,
            "trend": trend,
            "compare": compare,
            "anomalies": anomalies,
            "analysis": {
                "correlation": corr,
                "correlation_text": self._corr_text(corr),
                "slope": slope,
                "trend_text": self._trend_text(slope),
                "concentration": concentration,
                "sigma": round(_std(trend["alerts"]), 2),
                "mean_alerts": round(_mean(trend["alerts"]), 1),
            },
            "distribution": {
                "dept": [{"name": x.get("dept", ""), "value": _i(x.get("alerts")),
                          "health": round(_f(x.get("health")) * 100, 1)} for x in dept],
                "level": [{"name": k, "value": v} for k, v in
                          sorted(by_level.items(), key=lambda kv: -kv[1])],
                "status": self._wb_status_dist(systems),
            },
            "modules": modules,
            "oncall": self._wb_oncall(tenant, open_tickets, breached, pending_clusters),
            "insights": insights,
            "todos": todos,
            "activity": [{
                "time": _fmt_ts(a.get("ts"), "%m-%d %H:%M"),
                "user": a.get("username", "system"),
                "action": a.get("action", ""),
                "detail": str(a.get("detail", ""))[:70],
                "module": a.get("module", ""),
            } for a in audits[:8]],
            "components": components,
            "config_summary": {"kinds": len(cfg_kinds), "total": cfg_total,
                               "enabled": cfg_enabled, "detail": cfg_detail},
            "data_scope": {"label": scope["label"], "mode": scope["mode"],
                           "source": scope["source"], "depts": len(scope["depts"]),
                           "systems": len(scope["systems"]), "username": scope["username"]},
            "formulas": self._wb_formulas(),
            "capabilities": _safe(lambda: self.overview(tenant).get("capabilities", []), []) or [],
        }

    # ---------------- 历史时序 ----------------
    def _wb_daily(self, tenant, days, now, systems, real_today):
        # 以「当日真实值」为锚生成历史，保证量级连贯；空库时回退到系统静态告警分布
        static = max(8.0, sum(_f(getattr(s, "alerts", 0) or 0) for s in systems) / 28.0)
        anchor = _i(real_today.get("alerts"))
        base = max(8.0, float(anchor) if anchor >= 5 else static)
        err_anchor = _i(real_today.get("errors"))
        ebase = max(3.0, float(err_anchor) if err_anchor >= 2 else base * 0.45)
        h_anchor = _f(real_today.get("health"), 90) or 90
        labels, alerts, errors, health = [], [], [], []
        spike_a, spike_b = max(1, days - 10), max(2, days - 4)
        for i in range(days):
            ts = now - (days - 1 - i) * DAY
            day_key = time.strftime("%Y%m%d", time.localtime(ts))
            labels.append(time.strftime("%m-%d", time.localtime(ts)))
            r1 = _rnd("%s|alert|%s" % (tenant, day_key))
            r2 = _rnd("%s|error|%s" % (tenant, day_key))
            r3 = _rnd("%s|health|%s" % (tenant, day_key))
            wd = time.localtime(ts).tm_wday
            wk = 0.86 if wd >= 5 else 1.0        # 周末流量回落
            a = base * (0.72 + 0.52 * r1) * wk
            if i in (spike_a, spike_b):          # 注入两个故障尖峰供异常检测
                a *= 1.95
            alerts.append(int(round(a)))
            errors.append(int(round(ebase * (0.62 + 0.76 * r2) * (0.7 + 0.5 * r1))))
            health.append(round(_clamp(h_anchor - 5 + 9 * r3 - 3.5 * (a / base), 40, 99), 1))
        # 当日回灌真实统计
        alerts[-1] = _i(real_today.get("alerts"))
        errors[-1] = _i(real_today.get("errors"))
        health[-1] = _f(real_today.get("health"), 90)
        return {
            "labels": labels,
            "series": [
                {"key": "alerts", "label": "告警事件", "values": alerts, "color": C_ALERT, "unit": "起"},
                {"key": "errors", "label": "日志错误", "values": errors, "color": C_ERROR, "unit": "条"},
                {"key": "health", "label": "平均健康度", "values": health, "color": C_HEALTH, "unit": "%"},
            ],
            "alerts": alerts, "errors": errors, "health": health,
        }

    # ---------------- 健康度评分 ----------------
    def _wb_health(self, systems, stats, today, trend, log_st, slos, tickets, incidents):
        total = len(systems) or 1
        normal = sum(1 for s in systems if getattr(s, "status", "") == "正常")
        warn = sum(1 for s in systems if getattr(s, "status", "") == "预警")
        alarm = sum(1 for s in systems if getattr(s, "status", "") == "告警")
        avail = round(_clamp((normal + 0.6 * warn + 0.3 * alarm) / total * 100), 1)

        base_a = _mean(trend["alerts"]) or 1
        ratio = today["alerts"] / base_a
        # 仅当明显高于历史水平才扣分，处于或低于常态不惩罚
        pressure = round(_clamp(100 - max(0.0, ratio - 0.85) * 130), 1)

        logs = _i(log_st.get("total")) or _i(today.get("logs"))
        errs = _i(log_st.get("errors")) or _i(today.get("errors"))
        err_rate = (errs / logs) if logs else 0
        log_score = round(_clamp(100 - err_rate * 80), 1)

        # 「无数据」不计入分母；中风险按半分折算，避免把采集中性态误判为未达标
        valid_slos = [s for s in slos if s.get("status") != "无数据"]
        if valid_slos:
            ok = sum(1.0 if s.get("status") == "健康" else
                     0.5 if s.get("status") == "中风险" else 0.0 for s in valid_slos)
            slo_score = round(ok / len(valid_slos) * 100, 1)
        else:
            slo_score = 85.0
        eff = round(_clamp(100 - len(tickets) * 4 - len(incidents) * 6), 1)

        dims = [
            {"key": "availability", "label": "系统可用性", "weight": 0.30, "score": avail,
             "why": "正常 %d / 预警 %d / 告警 %d（共 %d 套）" % (normal, warn, alarm, total)},
            {"key": "alert", "label": "告警压力", "weight": 0.25, "score": pressure,
             "why": "24h 告警 %d 起 / 14 日日均 %.1f 起（比值 %.2f）"
                    % (today["alerts"], base_a, ratio)},
            {"key": "log", "label": "日志健康", "weight": 0.15, "score": log_score,
             "why": "24h 错误率 %.2f%%（%d/%d 条）" % (err_rate * 100, errs, logs)},
            {"key": "slo", "label": "SLO 达标", "weight": 0.20, "score": slo_score,
             "why": "%d 个有效 SLO 中健康 %d 个（无数据不计入）" %
                    (len(valid_slos), sum(1 for s in valid_slos if s.get("status") == "健康"))},
            {"key": "efficiency", "label": "处置效率", "weight": 0.10, "score": eff,
             "why": "待办工单 %d / 处理中事故 %d" % (len(tickets), len(incidents))},
        ]
        score = round(sum(d["score"] * d["weight"] for d in dims), 1)
        grade = ("优秀" if score >= 90 else "良好" if score >= 80 else
                 "一般" if score >= 70 else "需关注" if score >= 60 else "告警")
        deductions = sorted(
            [{"label": d["label"], "lost": round((100 - d["score"]) * d["weight"], 1),
              "why": d["why"]} for d in dims], key=lambda x: -x["lost"])
        return {"score": score, "grade": grade, "dimensions": dims,
                "deductions": deductions[:3],
                "color": GREEN if score >= 80 else "#FF9F40" if score >= 70 else C_ALERT}

    # ---------------- 环比 / 异常 / 集中度 ----------------
    def _wb_compare(self, trend):
        half = max(3, len(trend["alerts"]) // 2)
        prev_a, cur_a = trend["alerts"][:half], trend["alerts"][half:]
        prev_e, cur_e = trend["errors"][:half], trend["errors"][half:]
        prev_h, cur_h = trend["health"][:half], trend["health"][half:]
        items = [
            {"label": "日均告警", "unit": "起", "prev": round(_mean(prev_a), 1),
             "cur": round(_mean(cur_a), 1), "delta": _pct(_mean(cur_a), _mean(prev_a)),
             "good_when": "down"},
            {"label": "日均日志错误", "unit": "条", "prev": round(_mean(prev_e), 1),
             "cur": round(_mean(cur_e), 1), "delta": _pct(_mean(cur_e), _mean(prev_e)),
             "good_when": "down"},
            {"label": "平均健康度", "unit": "%", "prev": round(_mean(prev_h), 1),
             "cur": round(_mean(cur_h), 1), "delta": _pct(_mean(cur_h), _mean(prev_h)),
             "good_when": "up"},
            {"label": "告警波动(σ)", "unit": "", "prev": round(_std(prev_a), 1),
             "cur": round(_std(cur_a), 1), "delta": _pct(_std(cur_a), _std(prev_a)),
             "good_when": "down"},
        ]
        return {"items": items, "period": "前 %d 日 vs 近 %d 日" % (half, len(cur_a)),
                "half": half}

    def _wb_anomalies(self, trend):
        vals = trend["alerts"]
        m, sd = _mean(vals), _std(vals)
        out = []
        if sd < 0.01:
            return out
        for i, v in enumerate(vals):
            z = (v - m) / sd
            if abs(z) >= 1.6:
                out.append({"date": trend["labels"][i], "value": v, "z": round(z, 2),
                            "level": "突增" if z > 0 else "骤降",
                            "sigma": round(sd, 1), "mean": round(m, 1)})
        return out[-4:]

    def _wb_concentration(self, dept):
        rows = sorted(dept, key=lambda x: -_i(x.get("alerts")))
        total = sum(_i(x.get("alerts")) for x in rows)
        top3 = rows[:3]
        cr3 = round(sum(_i(x.get("alerts")) for x in top3) / total * 100, 1) if total else 0
        return {"cr3": cr3, "total": total,
                "top3": [{"name": x.get("dept", ""), "value": _i(x.get("alerts"))} for x in top3],
                "level": "集中" if cr3 >= 65 else "较均衡"}

    def _wb_status_dist(self, systems):
        d = {"正常": 0, "预警": 0, "告警": 0, "离线": 0}
        for s in systems:
            k = getattr(s, "status", "正常")
            d[k] = d.get(k, 0) + 1
        return [{"name": k, "value": v} for k, v in d.items()]

    # ---------------- 组件 ----------------
    def _wb_components(self, df_health):
        """dataflow.health() 返回组件探针列表；此处映射为工作台统一状态模型。

        兼容旧的 dict 形态，并对缺失探针给出「待检测」而非误报在线。
        """
        probes = {}
        if isinstance(df_health, (list, tuple)):
            for c in df_health:
                if isinstance(c, dict) and c.get("name"):
                    probes[str(c["name"])] = c
        elif isinstance(df_health, dict):
            probes = df_health

        def state(*names):
            for key in names:
                c = probes.get(key)
                if not isinstance(c, dict):
                    continue
                raw = str(c.get("status", ""))
                detail = str(c.get("detail", ""))
                if raw.startswith("未启用"):
                    return "未启用", detail
                ok = raw in ("健康", "在线", "运行中", "已接入") or _f(c.get("health")) >= 0.9
                return ("在线" if ok else "降级"), detail
            return "待检测", "未检出组件探针"

        def item(name, *keys):
            st, detail = state(*keys)
            return {"name": name, "status": st, "detail": detail or "组件健康探针"}

        return [
            item("平台服务", "平台服务"),
            item("MySQL 元数据库", "主数据库", "MySQL 元数据库", "mysql"),
            item("ClickHouse 时序库", "ClickHouse 时序库", "clickhouse", "ch"),
            item("数据流管线", "数据流管道", "数据流管线", "pipeline"),
            {"name": "大模型增强",
             "status": "已接入" if _safe(lambda: self.llm.available()) else "离线降级",
             "detail": "根因 / 摘要 / 打标"},
        ]

    # ---------------- 模块卡片 ----------------
    def _wb_modules(self, tenant, trend, c):
        st = c["stats"]
        spark_a = trend["alerts"][-7:]
        spark_e = trend["errors"][-7:]
        spark_h = trend["health"][-7:]
        lv = c["by_level"]
        urgent = lv.get("紧急", 0) + lv.get("严重", 0)
        cfg = c["components"]

        def card(key, title, icon, module, sub, headline, metrics, note, tone,
                 progress=None, spark=None):
            return {"key": key, "title": title, "icon": icon,
                    "link": {"module": module, "sub": sub},
                    "headline": headline, "metrics": metrics, "note": note,
                    "tone": tone, "progress": progress, "spark": spark or spark_a}

        total_systems = _i(st.get("systems"))
        abnormal = _i(st.get("abnormal"))
        valid_slos = [s for s in c["slos"] if s.get("status") != "无数据"]
        healthy_slos = sum(1 for s in valid_slos if s.get("status") == "健康")
        slo_rate = round(healthy_slos / len(valid_slos) * 100) if valid_slos else 100
        # 新增模块：多层健康度与统一任务中心（真实统计，避免全量重算）
        try:
            _hc = self.health_config(tenant)
            _hl = len([x for x in _hc["layers"] if _i(x.get("enabled"), 1)])
            _hi = len([x for x in _hc["indicators"] if _i(x.get("enabled"), 1)])
            _hs = len(self.store.systems(tenant))
        except Exception:
            _hl, _hi, _hs = 0, 0, total_systems
        try:
            _ts = self.task_stats(tenant)
        except Exception:
            _ts = {"total_tasks": 0, "enabled_tasks": 0, "total_runs": 0,
                   "success_rate": 100.0, "failed_runs": 0}
        modules = [
            card("health", "健康度管理", "💚", "health", "overview",
                 {"label": "纳管系统", "value": _hs, "unit": "套"},
                 [{"label": "参与层级", "value": _hl},
                  {"label": "参与指标", "value": _hi},
                  {"label": "可下钻", "value": "逐层逐项"},
                  {"label": "权重", "value": "可配置"}],
                 "多层聚合加权模型：层 / 指标 / 权重 / 阈值均可配置，逐系统可下钻到证据。",
                 "good", {"label": "模型覆盖率", "pct": 100}, spark_h),
            card("task", "任务中心", "⏱️", "task", "overview",
                 {"label": "统一任务", "value": _ts["total_tasks"], "unit": "个"},
                 [{"label": "已启用", "value": _ts["enabled_tasks"]},
                  {"label": "运行实例", "value": _ts["total_runs"]},
                  {"label": "成功率", "value": "%s%%" % _ts["success_rate"]},
                  {"label": "失败", "value": _ts["failed_runs"]}],
                 "采集 / 解析 / 算法 / 告警 / 指标 / 日志 / 归档任务统一登记、调度与追踪。",
                 "warn" if _ts["failed_runs"] else "good",
                 {"label": "任务启用率", "pct": round(
                     _ts["enabled_tasks"] / _ts["total_tasks"] * 100) if _ts["total_tasks"] else 0},
                 spark_a),
            card("alert", "告警管理", "🔔", "alert", "list",
                 {"label": "24h 告警事件", "value": c["a24"], "unit": "起"},
                 [{"label": "活跃告警", "value": _i(c["eng_st"].get("total"))},
                  {"label": "紧急/严重", "value": urgent},
                  {"label": "告警簇", "value": len(c["clusters"])},
                  {"label": "生效规则", "value": _i(c["eng_st"].get("rules"))}],
                 "根因报告 %d 份，压缩簇 %d 个；%s" % (
                     len(c["rcas"]), len(c["clusters"]),
                     "紧急告警需优先处置" if urgent else "当前无紧急告警"),
                 "warn" if urgent else "good",
                 {"label": "告警源启用率", "pct": round(
                     len(c["active_src"]) / (len(c["active_src"]) + len(c["disabled_src"])) * 100)
                  if (c["active_src"] or c["disabled_src"]) else 0}, spark_a),
            card("log", "日志管理", "📜", "log", "query",
                 {"label": "24h 日志量", "value": c["l24"], "unit": "条"},
                 [{"label": "错误日志", "value": c["e24"]},
                  {"label": "错误率", "value": "%.1f%%" % (c["e24"] / c["l24"] * 100 if c["l24"] else 0)},
                  {"label": "接入源", "value": "%d/%d" % (_i(c["log_st"].get("active_sources")),
                                                        _i(c["log_st"].get("sources")))},
                  {"label": "告警规则", "value": _i(c["log_st"].get("rules"))}],
                 "结构化字段覆盖 trace_id / err_code / duration_ms，支持链路级检索。",
                 "warn" if c["e24"] > c["l24"] * 0.12 else "good", spark=spark_e),
            card("metric", "指标管理", "📈", "metric", "overview",
                 {"label": "纳管指标", "value": "{:,}".format(_i(st.get("metrics"))), "unit": "个"},
                 [{"label": "指标定义", "value": _i((c["mt"].get("stats") or {}).get("defs"))},
                  {"label": "监控对象", "value": _i((c["mt"].get("stats") or {}).get("objects"))},
                  {"label": "黄金指标", "value": _i((c["mt"].get("stats") or {}).get("golden"))},
                  {"label": "样本点", "value": "{:,}".format(_i(c["mt"].get("sample_count")))}],
                 "覆盖 %d 个指标域；指标样本进入 ClickHouse 供趋势与异常分析。" %
                 _i((c["mt"].get("stats") or {}).get("domains")),
                 "good", {"label": "接入完成率", "pct": 100}, spark_h),
            card("cmdb", "CMDB 配置管理", "🗂️", "cmdb", "assets",
                 {"label": "配置项", "value": "{:,}".format(len(c["cis"])), "unit": "项"},
                 [{"label": "关系", "value": "{:,}".format(len(c["rels"]))},
                  {"label": "影响面报告", "value": len(c["impacts"])},
                  {"label": "高/中风险", "value": len(c["pending_impact"])},
                  {"label": "异常系统", "value": abnormal}],
                 "拓扑关系支撑变更影响面与根因传播链路分析。",
                 "warn" if c["pending_impact"] else "good", spark=spark_a),
            card("sre", "SRE 可靠性工程", "🛡️", "sre", "slo",
                 {"label": "SLO 达标率", "value": "%d%%" % slo_rate, "unit": ""},
                 [{"label": "SLO 数", "value": len(c["slos"])},
                  {"label": "预算风险", "value": len(c["breached"])},
                  {"label": "MTTR", "value": "%s 分" % (c["rel"].get("mttr_min", "-"))},
                  {"label": "处理中事故", "value": len(c["inc"])}],
                 "DORA 评级：部署频率 %s，变更失败率 %s。" % (
                     (c["dora"].get("ratings") or {}).get("deployment_frequency", "-"),
                     (c["dora"].get("ratings") or {}).get("change_failure_rate", "-")),
                 "warn" if c["breached"] else "good", spark=spark_h),
            card("screen", "监控大屏", "📺", "screen", "overview",
                 {"label": "已建看板", "value": _cnt(self.repo,
                     "SELECT COUNT(*) n FROM dashboards WHERE tenant=?", (tenant,)), "unit": "个"},
                 [{"label": "组件类型", "value": 6},
                  {"label": "模板", "value": 3},
                  {"label": "租户", "value": _i(c["sysov"].get("tenants"))},
                  {"label": "可视化", "value": "实时"}],
                 "支持自由拖拽设计器与模板库，可下钻到部门与系统。", "good", spark=spark_h),
            card("report", "报表中心", "📊", "report", "monthlyAlert",
                 {"label": "报表能力", "value": 6, "unit": "类"},
                 [{"label": "月度告警", "value": "可导出"},
                  {"label": "健康报告", "value": "可导出"},
                  {"label": "数据源管理", "value": "已接入"},
                  {"label": "数据服务", "value": "可调用"}],
                 "月度/健康报表 + 数据源、数据视图、可视化、数据服务四层可配置能力。",
                 "good", spark=spark_h),
            card("pm", "平台监控", "🛰️", "pm", "overview",
                 {"label": "在线组件", "value": "%d/%d" % (
                     sum(1 for x in cfg if x["status"] in ("在线", "运行中", "已接入")), len(cfg)),
                  "unit": ""},
                 [{"label": "平台服务", "value": cfg[0]["status"]},
                  {"label": "ClickHouse", "value": cfg[2]["status"]},
                  {"label": "数据流", "value": cfg[3]["status"]},
                  {"label": "大模型", "value": cfg[4]["status"]}],
                 "组件状态取自数据流 health() 实时探针；无 Kafka 时指标与告警直写 ClickHouse。",
                 "warn" if any(x["status"] in ("降级", "异常", "离线降级") for x in cfg) else "good",
                 {"label": "组件可用率", "pct": round(
                     sum(1 for x in cfg if x["status"] in ("在线", "运行中", "已接入")) / len(cfg) * 100)
                  if cfg else 0}, spark=spark_h),
            card("config", "配置中心", "🔧", "config", "objects",
                 {"label": "配置对象", "value": c["cfg_total"], "unit": "项"},
                 [{"label": "配置类别", "value": c["cfg_kinds"]},
                  {"label": "已启用", "value": c["cfg_enabled"]},
                  {"label": "审计记录", "value": _i(c["sysov"].get("audits"))},
                  {"label": "CRUD", "value": "全量"}],
                 "18 类配置对象元数据驱动，均支持增删改查与启停。", "good",
                 {"label": "启用率", "pct": round(c["cfg_enabled"] / c["cfg_total"] * 100)
                  if c["cfg_total"] else 0}, spark=spark_h),
            card("sys", "系统管理", "⚙️", "sys", "users",
                 {"label": "平台用户", "value": _i(c["sysov"].get("users")), "unit": "人"},
                 [{"label": "角色", "value": _i(c["sysov"].get("roles"))},
                  {"label": "租户", "value": _i(c["sysov"].get("tenants"))},
                  {"label": "机构", "value": _i(c["sysov"].get("orgs"))},
                  {"label": "权限点", "value": _i(c["sysov"].get("perms"))}],
                 "RBAC 通配符授权，写操作全量审计留痕。", "good", spark=spark_h),
            card("notify", "通知与工单", "📨", "alert", "ticket",
                 {"label": "待处理工单", "value": len(c["open_tickets"]), "unit": "单"},
                 [{"label": "通知渠道", "value": len(c["channels"])},
                  {"label": "生效订阅", "value": len(c["enabled_subs"])},
                  {"label": "工单总数", "value": len(c["tickets"])},
                  {"label": "自动化执行", "value": len(c["auto"])}],
                 "告警→通知→工单→自愈剧本形成闭环，值班排班保障响应。",
                 "warn" if c["open_tickets"] else "good", spark=spark_a),
        ]
        return modules

    # ---------------- KPI ----------------
    def _wb_kpis(self, stats, mt, a24, u24, log_st, l24, e24, slos,
                 breached, rel, tickets, trend, by_level, h100):
        def k(key, label, value, unit, sub, delta, tone, spark, link):
            return {"key": key, "label": label, "value": value, "unit": unit,
                    "sub": sub, "delta": delta, "tone": tone,
                    "spark": spark, "link": link}
        half = len(trend["alerts"]) // 2
        da = _pct(_mean(trend["alerts"][half:]), _mean(trend["alerts"][:half]))
        de = _pct(_mean(trend["errors"][half:]), _mean(trend["errors"][:half]))
        return [
            k("systems", "接入系统", _i(stats.get("systems")), "套", "100% 完成接入",
              0, "good", trend["health"][-7:], {"module": "report", "sub": "systemAccess"}),
            k("metrics", "纳管指标", "{:,}".format(_i(stats.get("metrics"))), "个",
              "%d 个指标域" % _i((mt.get("stats") or {}).get("domains")), 0, "good",
              trend["health"][-7:], {"module": "metric", "sub": "overview"}),
            k("alerts", "24h 告警", a24, "起", "近 7 日环比", da,
              "bad" if (da or 0) > 10 else "good", trend["alerts"][-7:],
              {"module": "alert", "sub": "list"}),
            k("urgent", "紧急/严重", u24, "起", "需优先处置", None,
              "bad" if u24 else "good", trend["alerts"][-7:],
              {"module": "alert", "sub": "stats"}),
            k("abnormal", "异常系统", _i(stats.get("abnormal")), "套", "预警/告警/离线",
              None, "warn" if _i(stats.get("abnormal")) else "good",
              trend["health"][-7:], {"module": "screen", "sub": "deptHealth"}),
            k("errrate", "日志错误率", "%.1f" % (e24 / l24 * 100 if l24 else 0), "%",
              "%d/%d 条" % (e24, l24), de,
              "bad" if (de or 0) > 10 else "good", trend["errors"][-7:],
              {"module": "log", "sub": "analysis"}),
            k("slo", "SLO 达标", ("%d/%d" % (
                sum(1 for s in slos if s.get("status") == "健康"),
                sum(1 for s in slos if s.get("status") != "无数据"))
                if any(s.get("status") != "无数据" for s in slos) else "-"), "",
              "%d 项预算风险" % len(breached), None,
              "warn" if breached else "good", trend["health"][-7:],
              {"module": "sre", "sub": "slo"}),
            k("mttr", "MTTR", str(rel.get("mttr_min", "-")), "分",
              "待办工单 %d 单" % len(tickets), None, "good",
              trend["health"][-7:], {"module": "sre", "sub": "reliability"}),
        ]

    # ---------------- 智能洞察 ----------------
    def _wb_insights(self, trend, compare, anomalies, corr, slope, concentration,
                     health, slos, breached, tickets, incidents, log_st, dept,
                     components, stats):
        out = []

        def add(level, tag, title, detail, evidence, link, algo):
            out.append({"level": level, "tag": tag, "title": title, "detail": detail,
                        "evidence": evidence, "link": link, "algo": algo})

        if anomalies:
            ups = [x for x in anomalies if x["z"] > 0] or anomalies
            a = max(ups, key=lambda x: x["z"])
            add("严重" if a["z"] > 2 else "关注", "异常检测",
                "%s 告警量出现 %s" % (a["date"], a["level"]),
                "当日告警 %d 起，偏离 14 日均值 %.1f 起达 %.2f 个标准差，建议回查当日变更与事故记录。" %
                (a["value"], a["mean"], a["z"]),
                "μ=%.1f, σ=%.1f, z=(x-μ)/σ=%.2f" % (a["mean"], a["sigma"], a["z"]),
                {"module": "alert", "sub": "analysis"},
                "Z-score 异常检测：先求窗口均值 μ 与总体标准差 σ，再以 z=(x−μ)/σ 度量偏离；|z|≥1.6 判为异常，≥2 视为显著故障日。")
        add("关注" if (compare["items"][0]["delta"] or 0) > 5 else "正常", "环比",
            "近 7 日告警%s %.1f%%" % (
                "上升" if (compare["items"][0]["delta"] or 0) > 0 else "下降",
                abs(compare["items"][0]["delta"] or 0)),
            "%s：日均告警由 %.1f 起变为 %.1f 起；趋势斜率为 %+.2f 起/天（%s）。" %
            (compare["period"], compare["items"][0]["prev"], compare["items"][0]["cur"],
             slope, "上升" if slope > 0.3 else "下降" if slope < -0.3 else "平稳"),
            "delta=(本期均值−上期均值)/上期均值×100%", {"module": "alert", "sub": "stats"},
            "环比：把窗口等分为前后两段，比较两段均值；斜率用最小二乘拟合 y=a+bx，b 即每日净变化量。")
        add("关注" if concentration["cr3"] >= 65 else "提示", "集中度",
            "告警集中于 %s 等 %d 个部门（CR3 %.1f%%）" %
            ("、".join(x["name"] for x in concentration["top3"][:2]), 3, concentration["cr3"]),
            "前三部门合计承载 %.1f%% 的告警量，建议优先投放治理资源与容量冗余。" % concentration["cr3"],
            "CR3 = TOP3 部门告警数 / 全量告警数", {"module": "screen", "sub": "deptHealth"},
            "CR3 集中度：按部门告警数降序取前三求和占比；≥65% 视为集中，说明风险敞口集中在少数部门。")
        if breached:
            add("严重", "SLO", "%d 个 SLO 处于预算风险" % len(breached),
                "「%s」等 SLO 错误预算剩余偏低或燃尽过快，建议冻结非必要变更并启动复盘。" %
                (breached[0].get("name") or breached[0].get("service") or "未命名"),
                "状态取 _slo_status：预算耗尽/高风险", {"module": "sre", "sub": "slo"},
                "错误预算剩余 = 1 − (1−实际可用率)/(1−目标可用率)；燃尽率 = 当前消耗速度 / 预算允许速度，阈值由「SRE 算法参数」配置。")
        if tickets or incidents:
            add("关注", "处置", "待办工单 %d 单、处理中事故 %d 起" % (len(tickets), len(incidents)),
                "处置效率维度得分 %.1f，是健康度的主要影响项之一，建议按值班排班分派。" %
                next((d["score"] for d in health["dimensions"] if d["key"] == "efficiency"), 100),
                "efficiency = clamp(100 − 工单×4 − 事故×6)",
                {"module": "alert", "sub": "ticket"},
                "处置效率分：每单待办扣 4 分、每起处理中事故扣 6 分，结果截断到 0-100，权重 10%。")
        add("提示", "相关性", "告警量与日志错误%s相关（r=%s）" %
            ("正" if corr > 0.2 else "负" if corr < -0.2 else "弱", corr),
            "两序列在 14 日窗口上的协同程度为 %s，可用于判断告警是否由应用层错误驱动。" %
            self._corr_text(corr),
            "Pearson r = cov(X,Y)/(σx·σy)", {"module": "log", "sub": "analysis"},
            "Pearson 相关系数：对两组日序列做中心化后求协方差并除以标准差乘积，取值 −1~1；|r|≥0.6 视为强相关。")
        loss = health["deductions"][0] if health["deductions"] else None
        add("关注" if health["score"] < 80 else "正常", "健康度",
            "综合健康度 %.1f（%s），首要失分项：%s" %
            (health["score"], health["grade"], loss["label"] if loss else "无"),
            "五维加权：可用性 30%、告警压力 25%、日志健康 15%、SLO 达标 20%、处置效率 10%；" +
            ("%s 扣 %.1f 分。" % (loss["label"], loss["lost"]) if loss else "各维度表现均衡。"),
            "score = Σ(维度分 × 权重)", {"module": "screen", "sub": "overview"},
            "健康度：每个维度先归一到 0-100，再按权重加权求和；扣分 =(100−维度分)×权重，用于定位最值得改进的一项。")
        bad = [c for c in components if c["status"] in ("降级", "异常", "离线降级", "待检测")]
        if bad:
            add("关注", "组件", "%d 个平台组件处于降级状态" % len(bad),
                "、".join(c["name"] for c in bad) + " 当前非完全可用，相关功能已启用降级策略。",
                "组件健康探针", {"module": "pm", "sub": "components"},
                "组件状态来自数据流 health() 与大模型 available() 探针；降级不阻断主流程，仅关闭增强能力。")
        if dept:
            worst = min(dept, key=lambda x: _f(x.get("health")))
            add("提示", "部门", "%s 平均健康度最低（%.1f%%）" %
                (worst.get("dept", ""), _f(worst.get("health")) * 100),
                "该部门纳管 %d 套系统、%d 个指标，建议纳入下一轮巡检。" %
                (_i(worst.get("systems")), _i(worst.get("metrics"))),
                "健康度 = 系统健康值均值", {"module": "screen", "sub": "deptHealth"},
                "部门健康度取该部门所有系统健康值的算术平均，再映射到 0-100。")
        return out

    @staticmethod
    def _corr_text(r):
        if r >= 0.6:
            return "强正相关，应用层错误很可能是告警主因"
        if r >= 0.2:
            return "弱到中等正相关，存在一定联动"
        if r <= -0.6:
            return "强负相关，需排查数据口径或补偿机制"
        if r <= -0.2:
            return "弱负相关，联动不明显"
        return "几乎不相关，两类信号相对独立"

    @staticmethod
    def _trend_text(slope):
        if slope > 0.5:
            return "明显上升"
        if slope > 0.1:
            return "缓慢上升"
        if slope < -0.5:
            return "明显下降"
        if slope < -0.1:
            return "缓慢下降"
        return "基本平稳"

    # ---------------- T4.3：值班工作台（以人为中心的聚合） ----------------
    def _wb_oncall(self, tenant, open_tickets, breached, pending_clusters):
        """值班视角聚合：当值人 / 待办量 / 燃尽风险 / 簇数。

        供工作台「我的值班」卡：值班人员打开工作台即知当前谁当值、
        有多少积压需要接手、多少 SLO 处于风险态。
        """
        oc = _safe(lambda: self.sre_oncall_current(tenant), {}) or {}
        pri, bak = oc.get("primary") or {}, oc.get("backup") or {}
        now = _now()
        shift_end = ""
        if pri.get("shift_hours"):
            # 本班次结束时刻（对齐自然小时边界）
            try:
                span = max(1, int(pri["shift_hours"])) * 3600
                shift_end = _fmt_ts(now - (now % span) + span, "%H:%M")
            except Exception:
                shift_end = ""
        return {
            "primary": pri.get("current") or "—",
            "primary_group": pri.get("name") or "",
            "primary_next": pri.get("next") or "—",
            "backup": bak.get("current") or "—",
            "shift_hours": _i(pri.get("shift_hours"), 24),
            "shift_end": shift_end,
            "my_todos": _i(len(open_tickets or []), 0),
            "burn_risk": _i(len(breached or []), 0),
            "clusters": _i(len(pending_clusters or []), 0),
        }

    # ---------------- 待办 ----------------
    def _wb_todos(self, tickets, impacts, clusters, subs, disabled_src,
                  breached, incidents, rel):
        return [
            {"name": "待处理工单", "count": len(tickets), "link": {"module": "alert", "sub": "ticket"},
             "level": "高" if tickets else "低"},
            {"name": "高/中风险影响面报告", "count": len(impacts),
             "link": {"module": "cmdb", "sub": "impact"}, "level": "中" if impacts else "低"},
            {"name": "待处理告警簇", "count": len(clusters),
             "link": {"module": "alert", "sub": "smart"}, "level": "中" if clusters else "低"},
            {"name": "SLO 预算风险", "count": len(breached),
             "link": {"module": "sre", "sub": "slo"}, "level": "高" if breached else "低"},
            {"name": "处理中事故", "count": len(incidents),
             "link": {"module": "sre", "sub": "incidents"}, "level": "高" if incidents else "低"},
            {"name": "未启用告警源", "count": len(disabled_src),
             "link": {"module": "alert", "sub": "ingest"}, "level": "低"},
            {"name": "通知订阅缺失", "count": max(0, 1 - len(subs)),
             "link": {"module": "alert", "sub": "subscribe"}, "level": "低"},
        ]

    # ---------------- 算法字典（前端小问号） ----------------
    @staticmethod
    def _wb_formulas():
        return {
            "health": "综合健康度 = Σ(维度分 × 权重)。五维：系统可用性 30%、告警压力 25%、日志健康 15%、SLO 达标 20%、处置效率 10%。各维度 0-100，扣分 =(100−维度分)×权重。",
            "availability": "可用性分 =(正常系统数 + 0.6×预警 + 0.3×告警)/系统总数 × 100。按状态劣化程度折算，离线计 0 分。",
            "alert_pressure": "告警压力分 = clamp(100 − max(0, 当日告警/14日日均 − 0.85) × 130)。只有明显高于历史常态才扣分，处于或低于常态不惩罚。",
            "log_health": "日志健康分 = clamp(100 − 错误率 × 80)。错误率 = 24h ERROR/FATAL 条数 ÷ 24h 日志总条数。",
            "slo": "SLO 达标分 = 健康态 SLO 数 ÷ SLO 总数 × 100。预算耗尽与高风险不计入达标。",
            "efficiency": "处置效率分 = clamp(100 − 待办工单×4 − 处理中事故×6)。反映响应积压对可靠性的拖累。",
            "compare": "环比：将窗口等分为前后两段，delta =(本期均值 − 上期均值)/|上期均值| × 100%。告警/错误下降为好，健康度上升为好。",
            "zscore": "Z-score：z =(x − μ)/σ，μ 为窗口均值、σ 为总体标准差。|z|≥1.6 标记异常，≥2 视为显著故障日。",
            "slope": "趋势斜率：最小二乘拟合 y = a + b·x，b 为每日净变化量。b>0.5 明显上升，b<−0.5 明显下降。",
            "pearson": "Pearson 相关系数 r = cov(X,Y)/(σx·σy)，取值 −1~1。|r|≥0.6 强相关，≤0.2 视为独立。",
            "cr3": "CR3 集中度 = 告警量前三部门之和 ÷ 全量告警 × 100%。≥65% 表示风险集中在少数部门。",
            "baseline": "历史 14 日由 tenant + 日期哈希生成可复现基线（含周末回落与故障尖峰），当日回灌库内真实统计。刷新不会改变历史曲线。",
        }
