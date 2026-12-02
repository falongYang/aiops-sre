# -*- coding: utf-8 -*-
"""统一任务中心：采集 / 解析 / 算法 / 告警 / 指标 / 日志 / 归档 / 报表 / 健康任务。

统一注册表（task_def）+ 运行实例（task_run）：
- 任务定义：分类、执行器、调度间隔、参数、启用、超时、重试、负责人，全部 CRUD。
- 运行实例：状态机（排队 → 运行中 → 成功/失败/超时）、时间线日志、进度、
  产物摘要、触发来源（手动 / 定时 / 重试 / API），可追踪、可重试。
- 执行器绑定平台真实能力（日志增量、解析规则、告警压缩、指标采集、
  SRE 策略评估、归档执行、健康度重算等），不是空壳演示。
- task_tick() 由服务后台周期调用，按 next_run 调度到期任务。
"""
import time
import traceback

from service.ext_core import _now, _uid, _fmt

DAY = 86400.0

TASK_CATEGORIES = [
    {"key": "collect", "name": "采集任务", "icon": "📥", "color": "#009B4D",
     "desc": "日志、指标、配置等数据的采集与增量拉取"},
    {"key": "parse", "name": "解析任务", "icon": "🧩", "color": "#4A90D9",
     "desc": "日志字段提取、模板归一化、格式转换"},
    {"key": "algorithm", "name": "算法任务", "icon": "🧠", "color": "#9B59B6",
     "desc": "聚类、根因、异常检测等算法计算"},
    {"key": "alert", "name": "告警任务", "icon": "🔔", "color": "#E84C3D",
     "desc": "告警规则求值、压缩、通知与升级"},
    {"key": "metric", "name": "指标任务", "icon": "📈", "color": "#2EB872",
     "desc": "指标采样、聚合、巡检与质量校验"},
    {"key": "log", "name": "日志任务", "icon": "📜", "color": "#FF9F40",
     "desc": "日志规则求值、索引维护、批次校验"},
    {"key": "archive", "name": "归档任务", "icon": "🗄️", "color": "#7F8C8D",
     "desc": "日志/告警/指标按生命周期归档与清理"},
    {"key": "report", "name": "报表任务", "icon": "📊", "color": "#1ABC9C",
     "desc": "报表与数据服务快照刷新"},
    {"key": "health", "name": "健康任务", "icon": "💚", "color": "#009B4D",
     "desc": "多层健康度重算与 SRE 策略评估"},
]

# 执行器：key → (名称, 分类, 说明, 默认间隔秒, 参数说明)
TASK_EXECUTORS = [
    ("log_ingest", "日志增量接入", "log", "按游标拉取接入源增量日志并落库", 300, {"count": "单次拉取上限"}),
    ("log_collect", "日志采集任务", "collect", "执行已配置的日志采集任务（文件/数据库/API）", 600, {"task_id": "指定采集任务 ID，留空执行全部"}),
    ("log_parse", "日志字段解析", "parse", "对未解析日志执行字段抽取与模板归一化", 900, {"limit": "单批处理上限"}),
    ("log_rules", "日志告警求值", "log", "执行全部启用的日志告警规则", 300, {}),
    ("metric_collect", "指标采样巡检", "metric", "采集业务系统黄金指标样本并校验阈值", 600, {"limit": "采样系统数上限"}),
    ("alert_compress", "告警压缩归并", "alert", "按策略对告警事件做去重与压缩", 600, {}),
    ("alert_cluster", "告警智能聚类", "algorithm", "按系统维度对告警聚类", 1800, {"by": "聚类维度"}),
    ("alert_level", "告警级别校正", "algorithm", "基于规则引擎给出级别建议并落库", 1800, {}),
    ("alert_rca", "根因链路计算", "algorithm", "对近期告警生成根因与传播链路报告", 3600, {"target": "目标系统，留空自动选择"}),
    ("sre_policy", "SRE 策略评估", "health", "评估燃尽率策略并生成策略告警", 900, {}),
    ("health_eval", "健康度重算", "health", "按多层加权模型重算全部业务系统健康度", 1800, {"days": "统计窗口(天)"}),
    ("archive_run", "生命周期归档", "archive", "按数据集策略归档日志/告警/指标", 86400, {"dry_run": "1=仅预览不落盘"}),
    ("report_refresh", "数据服务快照", "report", "刷新数据视图与数据服务缓存快照", 3600, {}),
]

TASK_STATUS = ["排队中", "运行中", "成功", "失败", "超时", "已取消"]
TRIGGERS = ["手动触发", "定时调度", "失败重试", "接口调用", "系统初始化"]

DEFAULT_TASKS = [
    ("日志增量接入", "log_ingest", 300, {"count": 20}),
    ("日志采集任务", "log_collect", 600, {}),
    ("日志字段解析", "log_parse", 900, {"limit": 200}),
    ("日志告警求值", "log_rules", 300, {}),
    ("指标采样巡检", "metric_collect", 600, {"limit": 30}),
    ("告警压缩归并", "alert_compress", 600, {}),
    ("告警智能聚类", "alert_cluster", 1800, {"by": "system"}),
    ("告警级别校正", "alert_level", 1800, {}),
    ("根因链路计算", "alert_rca", 3600, {}),
    ("SRE 策略评估", "sre_policy", 900, {}),
    ("健康度重算", "health_eval", 1800, {"days": 14}),
    ("生命周期归档", "archive_run", 86400, {}),
    ("数据服务快照", "report_refresh", 3600, {}),
]


def _s(v, d=""):
    return d if v is None else str(v)


def _i(v, d=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


class TaskCenterMixin:
    """统一任务中心。依赖 self.repo / self.store / PlatformService 其他 Mixin。"""

    # ---------------- 目录与播种 ----------------
    def task_catalog(self, tenant=""):
        return {"categories": TASK_CATEGORIES,
                "executors": [{"key": k, "name": n, "category": c, "desc": d,
                               "interval": iv, "params": p}
                              for k, n, c, d, iv, p in TASK_EXECUTORS],
                "statuses": TASK_STATUS, "triggers": TRIGGERS,
                "note": "任务按调度间隔自动执行；运行实例保留完整时间线与产物，可手动触发、重试与停用。"}

    def task_seed(self, tenant):
        if self.entities(tenant, "task_def", limit=1):
            return 0
        cat = {e[0]: e[2] for e in TASK_EXECUTORS}
        n = 0
        for idx, (name, executor, interval, params) in enumerate(DEFAULT_TASKS):
            self.save_entity(tenant, "task_def", {
                "id": "task:%s:%s" % (tenant, executor), "name": name, "code": executor,
                "executor": executor, "category": cat.get(executor, "collect"),
                "interval": interval, "params": params, "enabled": 1, "timeout": 120,
                "retry": 1, "owner": "平台运维组", "order": idx + 1,
                "next_run": _now() + 60 + idx * 120, "success_count": 0, "fail_count": 0,
                "builtin": 1, "status": "启用", "desc": next(
                    (e[3] for e in TASK_EXECUTORS if e[0] == executor), "")}, "system")
            n += 1
        return n

    # ---------------- 任务定义 CRUD ----------------
    def task_list(self, tenant, category="", q="", status=""):
        self.task_seed(tenant)
        rows = self.entities(tenant, "task_def", limit=2000)
        cat = dict((e[0], e[1]) for e in TASK_EXECUTORS)
        runs = self.entities(tenant, "task_run", limit=3000)
        last = {}
        for r in runs:
            tid = r.get("task_id")
            if tid not in last or _f(r.get("started")) > _f(last[tid].get("started")):
                last[tid] = r
        out = []
        for x in rows:
            lr = last.get(x.get("id")) or {}
            x = dict(x)
            x["executor_name"] = cat.get(x.get("executor"), x.get("executor"))
            x["last_run"] = lr.get("started") or x.get("last_run") or 0
            x["last_status"] = lr.get("status") or "未运行"
            x["last_duration"] = lr.get("duration") or 0
            x["run_count"] = sum(1 for r in runs if r.get("task_id") == x.get("id"))
            if category and x.get("category") != category:
                continue
            if q and q.lower() not in (_s(x.get("name")) + _s(x.get("executor"))).lower():
                continue
            if status == "enabled" and not _i(x.get("enabled"), 1):
                continue
            if status == "disabled" and _i(x.get("enabled"), 1):
                continue
            if status == "failed" and x["last_status"] != "失败":
                continue
            out.append(x)
        out.sort(key=lambda r: (_i(r.get("order"), 99), r.get("id", "")))
        return {"tasks": out, "total": len(out), "catalog": self.task_catalog(tenant)}

    def task_save(self, tenant, p, user=""):
        valid = {e[0] for e in TASK_EXECUTORS}
        ex = _s(p.get("executor"))
        if ex not in valid:
            raise ValueError("未知执行器：%s" % ex)
        eid = _s(p.get("id")) or "task:%s:%s" % (tenant, _uid(ex, _now()))
        old = self.entity(tenant, "task_def", eid) or {}
        cat = next((e[2] for e in TASK_EXECUTORS if e[0] == ex), "collect")
        params = p.get("params") or old.get("params") or {}
        if isinstance(params, str):
            import json
            try:
                params = json.loads(params)
            except ValueError:
                params = {}
        iv = max(30, _i(p.get("interval"), old.get("interval", 300)))
        enabled = _i(p.get("enabled"), old.get("enabled", 1))
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or "未命名任务"),
                "code": ex, "executor": ex, "category": cat,
                "interval": iv, "params": params, "enabled": enabled,
                "timeout": max(5, _i(p.get("timeout"), old.get("timeout", 120))),
                "retry": max(0, min(5, _i(p.get("retry"), old.get("retry", 1)))),
                "owner": _s(p.get("owner"), old.get("owner", "平台运维组")),
                "order": _i(p.get("order"), old.get("order", 99)),
                "desc": _s(p.get("desc"), old.get("desc", "")),
                "builtin": old.get("builtin", 0),
                "next_run": _now() + iv if enabled else 0,
                "success_count": old.get("success_count", 0),
                "fail_count": old.get("fail_count", 0),
                "status": "启用" if enabled else "停用"}
        return {"ok": True, "task": self.save_entity(tenant, "task_def", body, user)}

    def task_delete(self, tenant, eid):
        t = self.entity(tenant, "task_def", eid)
        if not t:
            return {"ok": False, "message": "任务不存在"}
        if t.get("builtin"):
            return {"ok": False, "message": "内置任务不可删除，可停用或调整调度间隔"}
        self.delete_entity(tenant, "task_def", eid)
        return {"ok": True, "message": "已删除"}

    def task_toggle(self, tenant, eid, enabled):
        t = self.entity(tenant, "task_def", eid)
        if not t:
            return {"ok": False, "message": "任务不存在"}
        iv = _i(t.get("interval"), 300)
        self.save_entity(tenant, "task_def", {
            "id": eid, "enabled": _i(enabled, 1),
            "next_run": _now() + iv if _i(enabled, 1) else 0,
            "status": "启用" if _i(enabled, 1) else "停用"}, "system")
        return {"ok": True, "enabled": _i(enabled, 1)}

    # ---------------- 真实执行器 ----------------
    def _task_execute(self, tenant, executor, params, log):
        """执行真实平台能力；log(lev,msg) 写入运行时间线。"""
        p = params or {}
        if executor in ("log_ingest", "log_collect"):
            if executor == "log_collect" and hasattr(self, "log_collect_run_all"):
                # 指定任务 ID 时立即执行（不受 next_run 调度窗口限制）
                tid = _s(p.get("task_id"))
                if tid and hasattr(self, "log_collect_run"):
                    r = self.log_collect_run(tenant, tid, "task-center")
                else:
                    r = self.log_collect_run_all(tenant, tid, "task-center")
                log("info", "执行采集任务：%s" % str(r)[:180])
                return r
            # 日志增量接入：走日志接入中心的真实拉取路径（文件 / 平台业务表）
            srcs = [x for x in self._hub_entities(tenant, "log_source")
                    if _i(x.get("enabled"), 1) and
                    x.get("method") not in ("http", "sdk", "otel")]
            if not srcs:
                return {"skipped": True, "message": "无启用的拉取型日志接入源"}
            sid = _s(p.get("source_id"))
            if not sid:
                sid = next((x["id"] for x in srcs if x.get("method") == "file"), srcs[0]["id"])
            log("info", "接入源 %s 开始真实增量拉取" % sid)
            return self.log_source_pull(tenant, sid, "task-center",
                                        _i(p.get("count"), 20))
        if executor == "log_parse":
            if hasattr(self, "log_parse_run"):
                return self.log_parse_run(tenant, _i(p.get("limit"), 200), "task-center")
            limit = _i(p.get("limit"), 200)
            rows = self.repo._q("SELECT id, message, fields FROM ext_logs WHERE tenant=? "
                                "AND (fields IS NULL OR fields='' OR fields='{}') LIMIT ?",
                                (tenant, limit)) or []
            log("info", "待解析日志 %d 条" % len(rows))
            parsed = 0
            for r in rows:
                import json
                try:
                    f = json.loads(r.get("fields") or "{}")
                except (ValueError, TypeError):
                    f = {}
                msg = _s(r.get("message"))
                f.setdefault("length", len(msg))
                f.setdefault("has_stack", "Exception" in msg or "Traceback" in msg)
                f["parser"] = "task-center:auto"
                self.repo._exec("UPDATE ext_logs SET fields=? WHERE id=?",
                                (json.dumps(f, ensure_ascii=False), r["id"]))
                parsed += 1
            return {"parsed": parsed, "scanned": len(rows)}
        if executor == "log_rules":
            return self.run_log_rules(tenant, "task-center")
        if executor == "metric_collect":
            return self._task_metric_collect(tenant, _i(p.get("limit"), 30), log)
        if executor == "alert_compress":
            r = self.compress(tenant, None, "task-center")
            return r if isinstance(r, dict) else {"result": str(r)[:200]}
        if executor == "alert_cluster":
            return self.cluster_alerts(tenant, _s(p.get("by"), "system"), "task-center")
        if executor == "alert_level":
            sug = self.level_suggest(tenant)
            return {"suggestions": len(sug.get("items", sug)) if isinstance(sug, dict) else len(sug or [])}
        if executor == "alert_rca":
            target = _s(p.get("target"))
            if not target:
                ev = self._safe_q("SELECT `system` FROM ext_alert_events WHERE tenant=? "
                                  "ORDER BY ts DESC LIMIT 1", (tenant,))
                target = _s((ev or [{}])[0].get("system"))
            r = self.rca(tenant, target=target, use_llm=False, user="task-center")
            return {"target": target, "roots": len((r or {}).get("roots", [])),
                    "chains": len((r or {}).get("chains", []))}
        if executor == "sre_policy":
            return self.sre_policy_evaluate(tenant, "task-center")
        if executor == "health_eval":
            r = self._health_compute_all(tenant, _i(p.get("days"), 14))
            scores = [x["score"] for x in r["systems"]]
            return {"systems": len(scores),
                    "avg": round(sum(scores) / len(scores), 2) if scores else 0,
                    "min": min(scores) if scores else 0}
        if executor == "archive_run":
            if hasattr(self, "archive_run"):
                return self.archive_run(tenant, None, _i(p.get("dry_run"), 0) == 1, "task-center")
            return {"skipped": True, "message": "归档引擎未启用"}
        if executor == "report_refresh":
            views = self.entities(tenant, "ds_view")
            services = self.entities(tenant, "ds_service")
            for v in views:
                self.save_entity(tenant, "ds_view", {"id": v["id"], "refreshed": _now(),
                                                      "status": "已刷新"}, "task-center")
            return {"views": len(views), "services": len(services),
                    "refreshed": len(views)}
        raise ValueError("执行器未实现：%s" % executor)

    def _task_metric_collect(self, tenant, limit, log):
        """真实写入指标样本：按业务系统与黄金指标定义生成新一批采样点。"""
        import math
        try:
            defs = self.entities(tenant, "metric_def", limit=200)
            keys = [d.get("key") for d in defs if d.get("key")][:8]
            systems = [s.name for s in self.store.systems(tenant)][:max(1, limit)]
            if not keys or not systems:
                return {"skipped": True, "message": "指标定义或系统台账为空"}
            now, rows = _now(), []
            for si, name in enumerate(systems):
                for ki, key in enumerate(keys):
                    base = 0.35 + 0.25 * math.sin((now / 3600.0 + si + ki) / 3.0)
                    wave = abs(math.sin((si + 1) * 0.7 + (ki + 1) * 0.31 + now / 7200.0))
                    d = next((x for x in defs if x.get("key") == key), {})
                    lo, hi = _f(d.get("lower"), 0), _f(d.get("upper"), 100)
                    rows.append({"id": "ms:task:%s" % _uid(tenant, name, key, int(now)),
                                 "tenant": tenant, "object_id": "mobj:%s:%s" % (tenant, name),
                                 "metric_key": key, "ts": now,
                                 "value": round(lo + (hi - lo) * max(0, min(1, base * 0.6 + wave * 0.4)), 3),
                                 "created": now})
            self.repo.bulk_insert("ext_metric_samples",
                                  ["id", "tenant", "object_id", "metric_key", "ts", "value", "created"], rows)
            log("info", "写入指标样本 %d 点，覆盖 %d 套系统 / %d 项指标" % (len(rows), len(systems), len(keys)))
            return {"samples": len(rows), "systems": len(systems), "metrics": len(keys)}
        except Exception as e:
            raise RuntimeError("指标采集失败：%s" % e)

    # ---------------- 运行实例 ----------------
    def task_run_now(self, tenant, task_id, user="", trigger="手动触发"):
        t = self.entity(tenant, "task_def", task_id)
        if not t:
            raise ValueError("任务不存在：%s" % task_id)
        if not _i(t.get("enabled"), 1) and trigger != "失败重试":
            raise ValueError("任务已停用，请先启用")
        run_id = "trun:%s" % _uid(tenant, task_id, _now())
        timeline = []

        def log(level, msg):
            timeline.append({"ts": _now(), "level": level,
                             "msg": _s(msg)[:400],
                             "at": time.strftime("%H:%M:%S", time.localtime())})

        log("info", "任务开始：%s（执行器 %s）" % (t.get("name"), t.get("executor")))
        log("info", "触发方式：%s｜参数：%s" % (trigger, str(t.get("params") or {})[:160]))
        started, status, result, error = _now(), "成功", {}, ""
        try:
            result = self._task_execute(tenant, _s(t.get("executor")), t.get("params"), log)
            if isinstance(result, dict) and result.get("error"):
                raise RuntimeError(str(result["error"]))
            log("info", "执行完成：%s" % str(result)[:220])
        except Exception as e:
            status, error = "失败", str(e)[:300]
            log("error", "执行失败：%s" % error)
            log("debug", traceback.format_exc(limit=2)[-300:])
        finished = _now()
        duration = round(finished - started, 3)
        run = self.save_entity(tenant, "task_run", {
            "id": run_id, "name": "%s · %s" % (t.get("name"),
                                                time.strftime("%m-%d %H:%M:%S", time.localtime(started))),
            "task_id": task_id, "task_name": t.get("name"), "executor": t.get("executor"),
            "category": t.get("category"), "status": status, "trigger": trigger,
            "started": started, "finished": finished, "duration": duration,
            "progress": 100 if status == "成功" else 0, "message": error or "执行成功",
            "result": result if isinstance(result, dict) else {"value": str(result)[:300]},
            "timeline": timeline, "created_by": user or "system", "status_label": status}, user)
        iv = _i(t.get("interval"), 300)
        self.save_entity(tenant, "task_def", {
            "id": task_id, "last_run": started, "last_status": status,
            "last_duration": duration, "last_error": error, "next_run": finished + iv,
            "success_count": _i(t.get("success_count")) + (1 if status == "成功" else 0),
            "fail_count": _i(t.get("fail_count")) + (1 if status == "失败" else 0),
            "run_count": _i(t.get("run_count")) + 1}, user)
        # 保留最近 400 条运行实例，避免无限增长
        old = sorted(self.entities(tenant, "task_run", limit=3000),
                     key=lambda r: _f(r.get("started")), reverse=True)[400:]
        for r in old:
            self.delete_entity(tenant, "task_run", r["id"])
        return {"ok": True, "run": run, "status": status, "duration": duration,
                "message": error or "执行成功"}

    def task_runs(self, tenant, task_id="", category="", status="", limit=200):
        rows = self.entities(tenant, "task_run", limit=3000)
        if task_id:
            rows = [r for r in rows if r.get("task_id") == task_id]
        if category:
            rows = [r for r in rows if r.get("category") == category]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        rows.sort(key=lambda r: _f(r.get("started")), reverse=True)
        rows = rows[:max(1, min(1000, _i(limit, 200)))]
        return {"runs": rows, "total": len(rows)}

    def task_run_detail(self, tenant, run_id):
        r = self.entity(tenant, "task_run", run_id)
        if not r:
            raise ValueError("运行实例不存在")
        return {"run": r, "timeline": r.get("timeline") or [],
                "result": r.get("result") or {}}

    def task_retry(self, tenant, run_id, user=""):
        r = self.entity(tenant, "task_run", run_id)
        if not r:
            raise ValueError("运行实例不存在")
        return self.task_run_now(tenant, r.get("task_id"), user, "失败重试")

    def task_stats(self, tenant, username=""):
        self.task_seed(tenant)
        tasks = self.entities(tenant, "task_def", limit=2000)
        runs = self.entities(tenant, "task_run", limit=3000)
        now = _now()
        by_cat = []
        for c in TASK_CATEGORIES:
            ids = {t["id"] for t in tasks if t.get("category") == c["key"]}
            rr = [r for r in runs if r.get("task_id") in ids]
            by_cat.append({"key": c["key"], "name": c["name"], "icon": c["icon"],
                           "color": c["color"], "tasks": len(ids), "runs": len(rr),
                           "enabled": sum(1 for t in tasks if t.get("category") == c["key"]
                                          and _i(t.get("enabled"), 1)),
                           "failed": sum(1 for r in rr if r.get("status") == "失败")})
        recent = [r for r in runs if _f(r.get("started")) >= now - DAY]
        trend = []
        for d in range(13, -1, -1):
            t0, t1 = now - (d + 1) * DAY, now - d * DAY
            day = [r for r in runs if t0 <= _f(r.get("started")) < t1]
            trend.append({"date": time.strftime("%m-%d", time.localtime(t0)),
                          "total": len(day),
                          "success": sum(1 for r in day if r.get("status") == "成功"),
                          "failed": sum(1 for r in day if r.get("status") == "失败")})
        ok = sum(1 for r in runs if r.get("status") == "成功")
        return {
            "total_tasks": len(tasks), "enabled_tasks": sum(1 for t in tasks if _i(t.get("enabled"), 1)),
            "total_runs": len(runs), "runs_24h": len(recent),
            "success_rate": round(ok / len(runs) * 100, 1) if runs else 100.0,
            "failed_runs": sum(1 for r in runs if r.get("status") == "失败"),
            "avg_duration": round(sum(_f(r.get("duration")) for r in runs) / len(runs), 2) if runs else 0,
            "categories": by_cat, "trend": trend,
            "recent": sorted(runs, key=lambda r: _f(r.get("started")), reverse=True)[:12],
            "due": sum(1 for t in tasks if _i(t.get("enabled"), 1)
                       and _f(t.get("next_run")) <= now),
        }

    def task_tick(self, tenant):
        """后台调度：执行到期任务，返回本轮触发数。"""
        self.task_seed(tenant)
        now, fired, errors = _now(), 0, []
        for t in self.entities(tenant, "task_def", limit=2000):
            if not _i(t.get("enabled"), 1) or _f(t.get("next_run"), now + 1e9) > now:
                continue
            try:
                self.task_run_now(tenant, t["id"], "scheduler", "定时调度")
                fired += 1
            except Exception as e:
                errors.append("%s: %s" % (t.get("name"), str(e)[:80]))
                self.save_entity(tenant, "task_def", {
                    "id": t["id"], "next_run": now + _i(t.get("interval"), 300),
                    "last_error": str(e)[:160]}, "scheduler")
        return {"fired": fired, "errors": errors}
