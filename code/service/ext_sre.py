# -*- coding: utf-8 -*-
"""SRE 与自动化运维能力层：SLI/SLO/错误预算、可靠性与 DORA 指标、自动化剧本(自愈)、事故管理。

所有对象复用通用实体表 ext_entities（kind: slo / incident / deployment / auto_playbook /
auto_run），与平台其它模块保持一致的持久化与权限模型；读操作 ext:read、写操作 ext:admin。
"""
import json
import time

from service.ext_core import _fmt, _now, _uid


class SREMixin:
    """依赖 self.repo / self.store / self.notify / self.tickets / self.iam。"""

    # 算法参数内置基准（可由配置中心「SRE 算法参数」覆盖）
    SRE_PARAM_DEFAULTS = {
        "burn_urgent": 14.4, "burn_high": 6.0,
        "risk_high": 0.25, "risk_mid": 0.5, "default_window_days": 30,
        "dora_freq_elite": 5.0, "dora_lead_elite_h": 24.0,
        "dora_lead_high_h": 168.0, "dora_cfr_low": 5.0, "dora_cfr_mid": 15.0,
        "mttr_elite_min": 60.0, "mttr_high_min": 10080.0,
    }

    def sre_params(self, tenant):
        """读取可配置的 SRE 算法参数；配置中心单例不存在时回落内置基准。"""
        p = dict(self.SRE_PARAM_DEFAULTS)
        rows = self.entities(tenant, "sre_config", limit=1)
        if not rows and hasattr(self, "config_seed"):
            self.config_seed(tenant)
            rows = self.entities(tenant, "sre_config", limit=1)
        if rows:
            for k in p:
                v = rows[0].get(k)
                if v is not None and str(v) != "":
                    try:
                        p[k] = float(v)
                    except (TypeError, ValueError):
                        pass
        return p

    # ==================== 播种（幂等） ====================
    def sre_seed(self, tenant):
        n = 0
        if not self.entities(tenant, "slo", limit=1):
            now = _now()
            self.save_entity(tenant, "slo", {
                "id": "slo:%s:avail" % tenant, "name": "核心交易系统-可用率",
                "service": "核心交易系统", "sli_type": "availability",
                "metric_key": "availability", "target": 99.9, "window_days": 28,
                "enabled": 1,
                "desc": "基于可用率指标计算，目标 99.9%，对应月度不可用约 43 分钟。"}, "system")
            self.save_entity(tenant, "slo", {
                "id": "slo:%s:lat" % tenant, "name": "支付网关-P95 时延达标",
                "service": "支付网关", "sli_type": "latency",
                "metric_key": "txn_latency_p95", "threshold": 1500, "target": 99.5,
                "window_days": 28, "enabled": 1,
                "desc": "P95 响应时延低于 1500ms 的请求占比目标 99.5%。"}, "system")
            self.save_entity(tenant, "slo", {
                "id": "slo:%s:err" % tenant, "name": "交易系统-错误率",
                "service": "核心交易系统", "sli_type": "error_rate",
                "metric_key": "txn_error_rate", "threshold": 1.0, "target": 99.0,
                "window_days": 28, "enabled": 1,
                "desc": "交易错误率低于 1% 的请求占比目标 99.0%。"}, "system")
            n += 3
        if not self.entities(tenant, "incident", limit=1):
            now = _now()
            day = 86400
            seed_inc = [
                ("INC-2301", "核心交易链路数据库主节点宕机", "核心交易系统", "SEV1",
                 now - 26 * day, now - 26 * day + 60, now - 26 * day + 95 * 60, "已恢复", "主库切换"),
                ("INC-2302", "支付网关 P95 时延突增", "支付网关", "SEV2",
                 now - 18 * day, now - 18 * day + 120, now - 18 * day + 40 * 60, "已恢复", "缓存击穿"),
                ("INC-2303", "Redis 集群节点网络抖动", "核心交易系统", "SEV3",
                 now - 12 * day, now - 12 * day + 30, now - 12 * day + 22 * 60, "已恢复", "交换机故障"),
                ("INC-2304", "批量对账任务阻塞", "数据平台部", "SEV3",
                 now - 6 * day, now - 6 * day + 90, now - 6 * day + 3 * 60, "已恢复", "锁竞争"),
                ("INC-2305", "电子渠道登录验证码服务超时", "渠道服务系统", "SEV2",
                 now - 2 * day, now - 2 * day + 45, 0, "处理中", ""),
            ]
            for iid, title, svc, sev, c, det, res, status, rc in seed_inc:
                self.save_entity(tenant, "incident", {
                    "id": "inc:%s:%s" % (tenant, iid), "code": iid, "title": title,
                    "service": svc, "severity": sev, "status": status,
                    "created": c, "detected": det, "resolved": res,
                    "root_cause": rc, "commander": "运维值班员",
                    "alert_id": "", "ticket_id": ""}, "system")
            n += 5
        if not self.entities(tenant, "deployment", limit=1):
            now = _now()
            day = 86400
            for k in range(12):
                ts = now - (k * 7 + (k % 3)) * day
                self.save_entity(tenant, "deployment", {
                    "id": "dep:%s:%d" % (tenant, k), "code": "DEP-%04d" % (2400 - k),
                    "service": ["核心交易系统", "支付网关", "渠道服务系统"][k % 3],
                    "ts": ts, "lead_time_min": 120 + (k * 37) % 600,
                    "failed": 1 if k in (3, 9) else 0,
                    "change_type": "版本升级", "operator": "发布平台"}, "system")
            n += 12
        if not self.entities(tenant, "auto_playbook", limit=1):
            self.save_entity(tenant, "auto_playbook", {
                "id": "pb:%s:cpu" % tenant, "name": "CPU 高负载自愈",
                "trigger": "alert", "enabled": 1,
                "match": {"level_filter": "严重", "system_contains": "",
                          "title_contains": "CPU"},
                "actions": [
                    {"type": "notify", "channel_id": "", "receiver": "平台运维组",
                     "level": "严重"},
                    {"type": "ticket", "title": "CPU 高负载自动处置工单",
                     "system": "自动判定", "level": "严重", "owner": "平台运维组"},
                    {"type": "script", "command": "kubectl top nodes | awk '$3>85{print $1}'"}],
                "desc": "告警命中后自动通知 + 生成工单 + 输出疑似高负载节点，便于快速止血。"}, "system")
            self.save_entity(tenant, "auto_playbook", {
                "id": "pb:%s:health" % tenant, "name": "应用健康检查 runbook",
                "trigger": "manual", "enabled": 1,
                "match": {}, "actions": [
                    {"type": "http", "method": "GET",
                     "url": "http://internal-health/check"},
                    {"type": "script", "command": "systemctl status app-* | grep -i active"}],
                "desc": "人工触发的一键健康检查，聚合 HTTP 探活与进程状态。"}, "system")
            n += 2
        return n

    # ==================== SLI 计算 ====================
    def _sli_samples(self, tenant, metric_key, since, until, object_id=None):
        exact = self.repo.exact
        sql = ("SELECT ts, value, object_id FROM ext_metric_samples "
               "WHERE %s=? AND %s=? AND ts>=? AND ts<=?") % (exact("tenant"),exact("metric_key"))
        args = [tenant, metric_key, since, until]
        if object_id:
            sql += " AND %s=?" % exact("object_id")
            args.append(object_id)
        return self.repo._q(sql, tuple(args))

    def _sli_value(self, tenant, sli_type, metric_key, threshold, since, until):
        """返回 SLI 数值（百分比制，便于与 SLO target 比较）。"""
        rows = self._sli_samples(tenant, metric_key, since, until)
        n = len(rows)
        if n == 0:
            return None, 0
        vals = [float(r["value"] or 0) for r in rows]
        if sli_type == "availability":
            return sum(vals) / n, n
        if sli_type == "latency":
            th = float(threshold or 1500)
            good = sum(1 for v in vals if v <= th)
            return good / n * 100.0, n
        if sli_type == "error_rate":
            th = float(threshold or 1.0)
            good = sum(1 for v in vals if v <= th)
            return good / n * 100.0, n
        if sli_type == "throughput":
            return sum(vals) / n, n
        return sum(vals) / n, n

    def _slo_status(self, tenant, slo):
        from service.sre_pilot import DAY, evaluate, number
        params = self.sre_params(tenant)
        now = _now()
        wdays = int(slo.get("window_days") or params["default_window_days"])
        target = number(slo.get("target", 99.0), 1, 99.99999)
        minimum = slo.get("min_events", 10)
        service_id = slo.get("service")
        sli = slo.get("sli_type", "availability")
        pilot = self.sre_pilot
        registered = pilot.get(tenant, "service", service_id)
        if sli not in ("availability", "latency"):
            registered = None
        if registered:
            # A registered service has a single source of truth and SLO version.
            wdays, target, minimum = registered["days"], registered[sli], registered["min_events"]
            samples = pilot.rows(tenant, "sample", service_id, now - wdays * DAY)
        else:
            rows = self._sli_samples(tenant, slo.get("metric_key"), now - wdays * DAY, now,
                                     slo.get("object_id") or service_id)
            samples = []
            for row in rows:
                value = float(row["value"])
                if sli == "availability":
                    number(value, 0, 100)
                    good = value / 100
                elif sli in ("latency", "error_rate"):
                    good = int(value <= float(slo.get("threshold") or (1500 if sli == "latency" else 1)))
                else:
                    raise ValueError("不支持的 SLI 类型")
                samples.append({"service": service_id, "sli": sli, "ts": row["ts"], "good": good, "total": 1})
        result = evaluate(samples, service_id, sli, target, now, wdays, minimum,
                          registered.get("policy") if registered else None)
        if registered:
            result = pilot.status(tenant, registered, now)["slos"][sli]
        remaining = result["remaining"]
        quality = result["quality"]
        if quality != "fresh":
            state = "数据过期" if quality == "stale" else "无数据" if not result["total"] else "样本不足"
        elif remaining <= 0:
            state = "预算耗尽"
        elif remaining < params["risk_high"] * 100:
            state = "高风险"
        elif remaining < params["risk_mid"] * 100:
            state = "中风险"
        else:
            state = "健康"
        return dict(result, id=slo.get("id"), name=slo.get("name"), service=service_id,
                    sli_type=sli, metric_key=slo.get("metric_key"), window_days=wdays,
                    npoints=result["total"], attainment=result["actual"],
                    error_budget_total=100 - target,
                    error_budget_consumed=None if remaining is None else 1 - remaining / 100,
                    error_budget_remaining=remaining, burn_rate=result["windows"]["1h"]["burn"],
                    slo_version=registered.get("slo_version", 1) if registered else slo.get("version", 1),
                    status=state)

    def sre_slos(self, tenant):
        self.sre_seed(tenant)
        slos = self.entities(tenant, "slo")
        return {"slos": [self._slo_status(tenant, s) for s in slos]}

    def sre_slo_save(self, tenant, p, user=""):
        slo_id = p.get("id") or "slo:%s:%s" % (tenant, _uid("slo", tenant, _now()))
        old = self.entity(tenant, "slo", slo_id) or {}
        body = {
            "id": slo_id, "name": p.get("name", old.get("name") or "未命名SLO"),
            "service": p.get("service", old.get("service") or ""),
            "sli_type": p.get("sli_type", old.get("sli_type") or "availability"),
            "metric_key": p.get("metric_key", old.get("metric_key") or "availability"),
            "threshold": p.get("threshold", old.get("threshold") or 0),
            "target": p.get("target", old.get("target") or 99.0),
            "window_days": p.get("window_days", old.get("window_days") or 28),
            "enabled": int(p.get("enabled", old.get("enabled", 1))),
            "desc": p.get("desc", old.get("desc") or ""),
        }
        from service.sre_pilot import number
        number(body["target"], 1, 99.99999)
        if type(body["window_days"]) is not int or not 1 <= body["window_days"] <= 90:
            raise ValueError("窗口必须是 1–90 天的整数")
        if body["sli_type"] not in ("availability", "latency", "error_rate"):
            raise ValueError("不支持的 SLI 类型")
        body["version"] = old.get("version", 0) + 1
        body["effective_at"] = _now()
        e = self.save_entity(tenant, "slo", body, user)
        return {"ok": True, "slo": self._slo_status(tenant, e)}

    def sre_slo_delete(self, tenant, eid):
        ok = self.delete_entity(tenant, "slo", eid)
        return {"ok": ok}

    def sre_error_budget(self, tenant, slo_id):
        slo = self.entity(tenant, "slo", slo_id)
        if not slo:
            raise ValueError("SLO 不存在")
        st = self._slo_status(tenant, slo)
        # 最近 24 小时每小时“好/坏”占比，用于错误预算趋势
        now = _now()
        series = []
        for h in range(24, 0, -1):
            t1, t2 = now - h * 3600, now - (h - 1) * 3600
            a, n = self._sli_value(tenant, slo.get("sli_type"), slo.get("metric_key"),
                                   slo.get("threshold"), t1, t2)
            series.append({"ts": t1, "time": _fmt(t1, "%m-%d %H:00"),
                           "good": round(a, 2) if a is not None else None, "n": n})
        st["hourly"] = series
        return {"status": st}

    def sre_burn(self, tenant):
        self.sre_seed(tenant)
        p = self.sre_params(tenant)
        rows = [self._slo_status(tenant, s) for s in self.entities(tenant, "slo")]
        for r in rows:
            if r["quality"] != "fresh":
                r["burn_alert"] = r["status"]
            elif r["severity"] == "page":
                r["burn_alert"] = "紧急(双窗口燃尽)"
            elif r["severity"] == "ticket":
                r["burn_alert"] = "工单(双窗口燃尽)"
            else:
                r["burn_alert"] = "正常"
        return {"burns": rows, "thresholds": {
            "urgent": p["burn_urgent"], "high": p["burn_high"]}}

    # ==================== 可靠性 & DORA ====================
    def sre_reliability(self, tenant, window_days=30):
        self.sre_seed(tenant)
        now = _now()
        since = now - window_days * 86400
        inc = [i for i in self.entities(tenant, "incident")
               if (i.get("created") or 0) >= since]
        resolved = [i for i in inc if i.get("resolved")]
        mttr = self._avg([(i["resolved"] - i["created"]) / 60.0 for i in resolved])
        mttd = self._avg([(i["detected"] - i["created"]) / 60.0 for i in resolved
                          if i.get("detected")])
        # MTBF：按服务相邻的“恢复→下次创建”间隔
        by_svc = {}
        for i in inc:
            by_svc.setdefault(i.get("service"), []).append(i)
        gaps = []
        for svc, lst in by_svc.items():
            lst.sort(key=lambda x: x.get("created") or 0)
            for a, b in zip(lst, lst[1:]):
                if a.get("resolved") and b.get("created"):
                    gaps.append((b["created"] - a["resolved"]) / 60.0)
        mtbf = self._avg(gaps)
        # 可用性：优先用 availability SLI，否则用事故推导
        av_slo = [s for s in self.entities(tenant, "slo")
                  if s.get("sli_type") == "availability"]
        avail = self._sli_value(tenant, "availability", "availability", 0,
                                since, now)[0] if av_slo else None
        if avail is None:
            total_min = window_days * 1440.0
            down_min = sum(max(0, (i.get("resolved") or now) - (i.get("detected") or i.get("created")))
                           / 60.0 for i in resolved)
            avail = round(max(0, 100.0 - down_min / total_min * 100.0), 3)
        sevs = {}
        status_cnt = {}
        for i in inc:
            sevs[i.get("severity")] = sevs.get(i.get("severity"), 0) + 1
            status_cnt[i.get("status")] = status_cnt.get(i.get("status"), 0) + 1
        return {
            "window_days": window_days,
            "mttr_min": round(mttr, 1), "mttd_min": round(mttd, 1),
            "mtbf_min": round(mtbf, 1),
            "availability": round(avail, 3) if avail is not None else None,
            "total": len(inc), "resolved": len(resolved),
            "open": len(inc) - len(resolved),
            "by_severity": sevs, "by_status": status_cnt,
        }

    def sre_dora(self, tenant, window_days=90):
        self.sre_seed(tenant)
        now = _now()
        since = now - window_days * 86400
        deps = [d for d in self.entities(tenant, "deployment") if (d.get("ts") or 0) >= since]
        total = len(deps)
        failed = [d for d in deps if d.get("failed")]
        freq_week = round(total / max(1, window_days) * 7, 2)
        lead = self._avg([float(d.get("lead_time_min") or 0) for d in deps])
        cfr = round(len(failed) / total * 100, 1) if total else 0.0
        rel = self.sre_reliability(tenant, window_days)
        return {
            "window_days": window_days,
            "deployment_frequency_per_week": freq_week,
            "lead_time_hours": round(lead / 60.0, 1) if lead else 0,
            "change_failure_rate": cfr,
            "mttr_min": rel["mttr_min"],
            "total_deploys": total, "failed_deploys": len(failed),
            "ratings": self._dora_rating(freq_week, lead / 60.0 if lead else 0,
                                         cfr, rel["mttr_min"],
                                         self.sre_params(tenant)),
        }

    def _dora_rating(self, freq, lead_h, cfr, mttr, params=None):
        p = params or self.SRE_PARAM_DEFAULTS

        def band(v, hi, mid):
            return "Elite" if v <= hi else ("High" if v <= mid else "Medium/Low")

        return {
            "deployment_frequency": "On-demand" if freq >= p["dora_freq_elite"]
                else ("Weekly" if freq >= 1 else "Monthly"),
            "lead_time": band(lead_h, p["dora_lead_elite_h"], p["dora_lead_high_h"]),
            "change_failure_rate": "Low" if cfr < p["dora_cfr_low"]
                else ("Medium" if cfr < p["dora_cfr_mid"] else "High"),
            "mttr": band(mttr, p["mttr_elite_min"], p["mttr_high_min"]),
        }

    @staticmethod
    def _avg(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else 0.0

    # ==================== 事故管理 ====================
    def sre_incidents(self, tenant, opts=None):
        self.sre_seed(tenant)
        o = opts or {}
        inc = self.entities(tenant, "incident")
        if o.get("status"):
            inc = [i for i in inc if i.get("status") == o["status"]]
        if o.get("severity"):
            inc = [i for i in inc if i.get("severity") == o["severity"]]
        if o.get("service"):
            inc = [i for i in inc if o["service"] in (i.get("service") or "")]
        inc.sort(key=lambda x: -(x.get("created") or 0))
        return {"incidents": inc, "total": len(inc)}

    def sre_incident_save(self, tenant, p, user=""):
        iid = p.get("id")
        old = self.entity(tenant, "incident", iid) if iid else None
        now = _now()
        body = {
            "id": iid or "inc:%s:INC-%d" % (tenant, int(now) % 100000),
            "code": p.get("code", (old or {}).get("code") or ("INC-%d" % int(now))),
            "title": p.get("title", (old or {}).get("title") or "未命名事故"),
            "service": p.get("service", (old or {}).get("service") or ""),
            "severity": p.get("severity", (old or {}).get("severity") or "SEV3"),
            "status": p.get("status", (old or {}).get("status") or "处理中"),
            "created": (old or {}).get("created") or now,
            "detected": p.get("detected", (old or {}).get("detected") or now),
            "resolved": p.get("resolved", (old or {}).get("resolved") or 0),
            "root_cause": p.get("root_cause", (old or {}).get("root_cause") or ""),
            "commander": p.get("commander", (old or {}).get("commander") or user or ""),
            "alert_id": p.get("alert_id", (old or {}).get("alert_id") or ""),
            "ticket_id": p.get("ticket_id", (old or {}).get("ticket_id") or ""),
        }
        if body["status"] in ("已恢复", "已关闭") and not body["resolved"]:
            body["resolved"] = now
        e = self.save_entity(tenant, "incident", body, user)
        if self.iam:
            self.iam.audit(user, "incident_save", "id=%s" % e["id"], module="sre")
        return {"ok": True, "incident": e}

    _INC_FLOW = {
        "待确认": ["处理中", "已关闭"], "处理中": ["已恢复"],
        "已恢复": ["已关闭", "处理中"], "已关闭": ["处理中"],
    }

    def sre_incident_transition(self, tenant, p, user=""):
        e = self.entity(tenant, "incident", p.get("id"))
        if not e:
            raise ValueError("事故不存在")
        to = p.get("to")
        allowed = self._INC_FLOW.get(e.get("status"))
        if not allowed or to not in allowed:
            raise ValueError("非法状态流转：%s → %s" % (e.get("status"), to))
        e["status"] = to
        if to in ("已恢复", "已关闭") and not e.get("resolved"):
            e["resolved"] = _now()
        self.save_entity(tenant, "incident", e, user)
        return {"ok": True, "incident": e}

    # ==================== 自动化运维 · 剧本与自愈 ====================
    def sre_playbooks(self, tenant):
        self.sre_seed(tenant)
        return {"playbooks": self.entities(tenant, "auto_playbook")}

    def sre_playbook_save(self, tenant, p, user=""):
        pid = p.get("id") or "pb:%s:%s" % (tenant, _uid("pb", tenant, _now()))
        old = self.entity(tenant, "auto_playbook", pid) or {}
        actions = p.get("actions")
        if isinstance(actions, str):
            try:
                actions = json.loads(actions)  # noqa: F821 (json 在模块级导入见下)
            except Exception:
                actions = old.get("actions") or []
        body = {
            "id": pid, "name": p.get("name", old.get("name") or "未命名剧本"),
            "trigger": p.get("trigger", old.get("trigger") or "manual"),
            "enabled": int(p.get("enabled", old.get("enabled", 1))),
            "match": p.get("match", old.get("match") or {}),
            "actions": actions if actions is not None else (old.get("actions") or []),
            "desc": p.get("desc", old.get("desc") or ""),
        }
        e = self.save_entity(tenant, "auto_playbook", body, user)
        return {"ok": True, "playbook": e}

    def sre_playbook_delete(self, tenant, eid):
        return {"ok": self.delete_entity(tenant, "auto_playbook", eid)}

    def sre_auto_run(self, tenant, p, user=""):
        pid = p.get("id") or p.get("playbook_id")
        pb = self.entity(tenant, "auto_playbook", pid) if pid else None
        if not pb:
            raise ValueError("剧本不存在")
        return self._run_playbook(tenant, pb, p.get("context") or {}, user)

    def _run_playbook(self, tenant, pb, ctx, user=""):
        now = _now()
        steps = []
        for i, a in enumerate(pb.get("actions") or []):
            atype = a.get("type", "script")
            rec = {"seq": i + 1, "type": atype, "status": "skipped",
                   "detail": "", "output": ""}
            if atype == "notify":
                if getattr(self, "notify", None):
                    try:
                        made = self.notify.on_alert(tenant, [{
                            "system": ctx.get("system", pb.get("name")),
                            "level": a.get("level", "严重"),
                            "title": a.get("title") or ctx.get("title", pb.get("name")),
                            "message": "自动化剧本触发通知"}])
                        rec.update(status="queued", detail="已提交订阅路由，送达结果见通知记录",
                                   output="notifications=%s" % made)
                    except Exception as e:
                        rec.update(status="error", detail=str(e)[:120])
                else:
                    rec.update(status="unconfigured", detail="通知服务未配置")
            elif atype == "ticket":
                if getattr(self, "tickets", None):
                    t = self.tickets.create(tenant, a.get("title") or pb.get("name"),
                                            a.get("system") or ctx.get("system", "-"),
                                            a.get("level", "严重"),
                                            a.get("owner") or user or "系统", "")
                    rec.update(status="done", detail="已生成处置工单",
                               output="ticket_id=%s" % t.id)
                else:
                    rec.update(status="unconfigured", detail="工单服务未配置")
            elif atype in ("http", "webhook"):
                rec.update(status="simulated",
                           detail="模拟调用 %s %s" % (a.get("method", "GET"), a.get("url")),
                           output=a.get("body") or "")
            elif atype == "script":
                rec.update(status="simulated", detail="模拟执行命令",
                           output=a.get("command") or "")
            else:
                rec.update(status="skipped", detail="未知动作类型")
            steps.append(rec)
        rid = "run:%s:%s" % (tenant, _uid("run", tenant, now))
        done = sum(1 for s in steps if s["status"] == "done")
        sim = sum(1 for s in steps if s["status"] == "simulated")
        states = {step["status"] for step in steps}
        status = ("failed" if "error" in states else "unconfigured" if "unconfigured" in states
                  else "simulated" if "simulated" in states else "queued" if "queued" in states
                  else "success" if states == {"done"} else "skipped")
        rec_entity = {
            "id": rid, "playbook_id": pb.get("id"), "playbook": pb.get("name"),
            "trigger": ctx.get("trigger", "manual"), "status": status,
            "execution_mode": "simulated" if sim else "platform_actions",
            "actor": user,
            "started": now, "finished": now, "steps": steps,
            "summary": "完成 %d 步，模拟 %d 步" % (done, sim),
            "context": ctx,
        }
        self.save_entity(tenant, "auto_run", rec_entity, user)
        if self.iam:
            self.iam.audit(user, "auto_run", "pb=%s steps=%d" % (pb.get("name"), len(steps)),
                           module="auto")
        return {"ok": True, "run": rec_entity}

    def sre_auto_records(self, tenant, limit=50):
        rows = self.entities(tenant, "auto_run", limit=limit)
        rows.sort(key=lambda x: -(x.get("started") or 0))
        return {"records": rows[:limit]}

    def sre_auto_on_alert(self, tenant, events, user=""):
        """告警接入后匹配并执行 alert 触发器剧本（失败静默）。"""
        if not events:
            return []
        pbs = [p for p in self.entities(tenant, "auto_playbook")
               if p.get("enabled") and p.get("trigger") == "alert"]
        out = []
        for ev in events:
            lv = ev.get("level"); sysn = ev.get("system") or ""
            title = (ev.get("title") or "") + " " + (ev.get("message") or "")
            for pb in pbs:
                m = pb.get("match") or {}
                lf = m.get("level_filter")
                if lf and lf != "all" and lf != lv:
                    continue
                sc = m.get("system_contains")
                if sc and sc not in sysn:
                    continue
                tc = m.get("title_contains")
                if tc and tc not in title:
                    continue
                try:
                    r = self._run_playbook(tenant, pb, {
                        "trigger": "alert", "system": sysn,
                        "level": lv, "title": ev.get("title"),
                        "alert_id": ev.get("id")}, user)
                    out.append(r["run"])
                except Exception:
                    pass
        return out

    # ==================== 细化：燃尽策略 / 值班 / 复盘 ====================
    def sre_policy_alerts(self, tenant, limit=50):
        rows = self.entities(tenant, "sre_policy_alert", limit=limit)
        rows.sort(key=lambda x: -(x.get("ts") or 0))
        return rows[:limit]

    def sre_policy_evaluate(self, tenant, user=""):
        """按燃尽率策略评估全部 SLO；命中且已过冷却期则生成告警记录。"""
        if hasattr(self, "config_seed"):
            self.config_seed(tenant)
        burns = self.sre_burn(tenant)["burns"]
        policies = [p for p in self.entities(tenant, "slo_alert_policy")
                    if p.get("enabled")]
        now = _now()
        recent = self.entities(tenant, "sre_policy_alert", limit=500)
        fired, matched = [], 0
        for b in burns:
            if b.get("actual") is None or b.get("quality") != "fresh":
                continue
            for pol in policies:
                sf = (pol.get("slo_filter") or "").strip()
                vf = (pol.get("service_filter") or "").strip()
                if sf and sf not in (b.get("name") or ""):
                    continue
                if vf and vf not in (b.get("service") or ""):
                    continue
                burn_th = float(pol.get("burn_threshold") or 6)
                budget_th = float(pol.get("budget_remaining_below") or 0)
                pair = ("5m", "1h") if burn_th >= 14.4 else ("30m", "6h")
                short, long = pol.get("short_window", pair[0]), pol.get("long_window", pair[1])
                values = [b.get("windows", {}).get(window, {}).get("burn") for window in (short, long)]
                hit_burn = all(value is not None and value >= burn_th for value in values)
                hit_budget = budget_th > 0 and (b.get("error_budget_remaining") or 0) <= budget_th
                if not (hit_burn or hit_budget):
                    continue
                matched += 1
                cool = float(pol.get("cooldown_min") or 30) * 60
                key = "%s|%s" % (pol.get("id"), b.get("id"))
                last = [a for a in recent if a.get("dedup_key") == key]
                if last and now - float(last[0].get("ts") or 0) < cool:
                    continue
                reason = ("燃尽率 %.2f ≥ %.2f" % (b.get("burn_rate") or 0, burn_th)) if hit_burn \
                    else ("错误预算剩余 %.2f%% ≤ %.2f%%" %
                          (b.get("error_budget_remaining") or 0, budget_th))
                rec = {
                    "id": "spa:%s:%d:%s" % (tenant, int(now * 1000), _uid(key, tenant, now)),
                    "name": "%s · %s" % (pol.get("name"), b.get("name")),
                    "policy_id": pol.get("id"), "policy_name": pol.get("name"),
                    "slo_id": b.get("id"), "slo_name": b.get("name"),
                    "service": b.get("service"), "dedup_key": key,
                    "severity": pol.get("severity") or "严重",
                    "channel": pol.get("channel") or "平台运维组",
                    "burn_rate": b.get("burn_rate"),
                    "budget_remaining": b.get("error_budget_remaining"),
                    "reason": reason, "ts": now, "status": "待处理", "enabled": 1}
                self.save_entity(tenant, "sre_policy_alert", rec, user)
                fired.append(rec)
        if self.iam:
            self.iam.audit(user or "system", "sre_policy_evaluate",
                           "slo=%d policy=%d hit=%d fired=%d" %
                           (len(burns), len(policies), matched, len(fired)), module="sre")
        return {"ok": True, "slo_count": len(burns), "policy_count": len(policies),
                "matched": matched, "triggered": len(fired), "alerts": fired}

    def sre_oncall_current(self, tenant):
        """按轮转起点、周期与班次计算当前主/备值班人。"""
        if hasattr(self, "config_seed"):
            self.config_seed(tenant)
        now = _now()
        out = []
        for s in self.entities(tenant, "oncall_schedule"):
            if not s.get("enabled"):
                continue
            members = s.get("members") or []
            if isinstance(members, str):
                try:
                    members = json.loads(members)
                except (TypeError, ValueError):
                    members = [x.strip() for x in members.split(",") if x.strip()]
            if not isinstance(members, list) or not members:
                continue
            days = max(1, int(s.get("rotation_days") or 7))
            hours = max(1, int(s.get("shift_hours") or 24))
            anchor = float(s.get("anchor_ts") or now)
            elapsed = max(0.0, now - anchor)
            idx = int(elapsed // (days * 86400)) % len(members)
            shift_no = int(elapsed // (hours * 3600))
            out.append({
                "id": s.get("id"), "name": s.get("name"), "role": s.get("role"),
                "current": members[idx], "members": members,
                "rotation_days": days, "shift_hours": hours,
                "shift_no": shift_no, "channel": s.get("channel") or "",
                "next": members[(idx + 1) % len(members)]})
        primary = next((x for x in out if x["role"] == "主值班"), out[0] if out else None)
        backup = next((x for x in out if x["role"] == "备值班"), None)
        return {"now": now, "primary": primary, "backup": backup, "schedules": out}

    def sre_postmortem_stats(self, tenant):
        """复盘覆盖率、改进项完成率与级别分布。"""
        if hasattr(self, "config_seed"):
            self.config_seed(tenant)
        incs = self.entities(tenant, "incident")
        closed = [i for i in incs if i.get("status") in ("已恢复", "已关闭")]
        pms = self.entities(tenant, "postmortem")
        covered = {p.get("incident_code") for p in pms if p.get("incident_code")}
        actions, done, by_sev = [], [], {}
        for p in pms:
            acts = p.get("action_items") or []
            if isinstance(acts, str):
                try:
                    acts = json.loads(acts)
                except (TypeError, ValueError):
                    acts = []
            if not isinstance(acts, list):
                acts = []
            actions.extend(acts)
            done.extend([a for a in acts
                         if isinstance(a, dict) and a.get("status") == "已完成"])
            sev = p.get("severity") or "未分级"
            by_sev[sev] = by_sev.get(sev, 0) + 1
        return {
            "incidents": len(incs), "closed_incidents": len(closed),
            "postmortems": len(pms),
            "coverage_rate": round(len(covered) / len(closed) * 100, 1) if closed else 0.0,
            "action_items": len(actions), "action_done": len(done),
            "action_done_rate": round(len(done) / len(actions) * 100, 1) if actions else 0.0,
            "by_severity": by_sev}
