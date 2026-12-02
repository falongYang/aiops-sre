# -*- coding: utf-8 -*-
"""报表中心：数据源管理 / 数据视图 / 可视化 / 数据服务。

四层对象均可增删改查、启停、在线预览：
    数据源 → 数据视图（SQL 或向导式字段配置） → 可视化（图表绑定） → 数据服务（API 发布）
全部查询落在平台真实表；自定义 SQL 走白名单与只读校验，避免注入与写操作。
"""
import json
import re
import time

from service.ext_core import _now, _uid, _fmt

REPORT_DS_TYPES = [
    {"key": "platform", "name": "平台内置数据集", "icon": "🧬", "desc": "直接查询平台主库表，无需额外连接",
     "fields": ["dataset"]},
    {"key": "mysql", "name": "MySQL 数据源", "icon": "🐬", "desc": "连接外部 MySQL 实例",
     "fields": ["host", "port", "database", "username", "password", "charset"]},
    {"key": "clickhouse", "name": "ClickHouse 数据源", "icon": "⚡", "desc": "连接时序分析库",
     "fields": ["host", "port", "database", "username", "password"]},
    {"key": "sqlite", "name": "SQLite 数据源", "icon": "🗃️", "desc": "本地文件型数据源",
     "fields": ["path"]},
    {"key": "api", "name": "REST API 数据源", "icon": "🌐", "desc": "拉取外部 JSON 接口",
     "fields": ["url", "method", "headers", "token"]},
    {"key": "file", "name": "文件数据源", "icon": "📄", "desc": "CSV / JSON 文件",
     "fields": ["path", "delimiter", "encoding"]},
]

REPORT_DATASETS = [
    {"key": "ext_logs", "name": "日志明细", "fields": ["id", "tenant", "ts", "system", "dept",
        "level", "source", "host", "service", "trace_id", "message", "created"]},
    {"key": "ext_alert_events", "name": "告警事件", "fields": ["id", "tenant", "ts", "source",
        "system", "dept", "level", "title", "message", "state", "created"]},
    {"key": "ext_metric_samples", "name": "指标样本", "fields": ["id", "tenant", "object_id",
        "metric_key", "ts", "value", "created"]},
    {"key": "ext_archive_rows", "name": "归档数据", "fields": ["id", "tenant", "category",
        "dataset", "ts", "system", "dept", "level", "stage", "archived_at"]},
    {"key": "audit", "name": "操作审计", "fields": ["id", "ts", "username", "action",
        "detail", "tenant", "module", "target", "level"]},
    {"key": "tickets", "name": "处置工单", "fields": ["id", "tenant", "title", "sys_name",
        "level", "owner", "status", "created", "updated"]},
    {"key": "cmdb_cis", "name": "配置台账", "fields": ["id", "tenant", "model_key", "name",
        "code", "status", "health", "created"]},
    {"key": "changes", "name": "变更记录", "fields": ["id", "sys_name", "ctype", "applicant",
        "status", "created"]},
    {"key": "ext_entities", "name": "配置对象", "fields": ["id", "tenant", "kind", "name",
        "code", "status", "enabled", "created", "updated"]},
    {"key": "collect_tasks", "name": "采集任务", "fields": ["id", "tenant", "name", "sys_name",
        "source", "status", "created"]},
    {"key": "lake_gold", "name": "数据湖快照", "fields": ["tenant", "ts", "metrics",
        "systems", "alerts", "health"]},
]
DATASET_KEYS = {d["key"]: d for d in REPORT_DATASETS}
CHART_TYPES = [
    {"key": "bar", "name": "柱状图"}, {"key": "line", "name": "折线图"},
    {"key": "pie", "name": "饼图"}, {"key": "donut", "name": "环形图"},
    {"key": "area", "name": "面积图"}, {"key": "table", "name": "数据表"},
]
AGGS = [{"key": "count", "name": "计数"}, {"key": "sum", "name": "求和"},
        {"key": "avg", "name": "平均值"}, {"key": "max", "name": "最大值"},
        {"key": "min", "name": "最小值"}]

REPORT_KINDS = {
    "ds_source": {"title": "数据源管理", "prefix": "rds"},
    "ds_view": {"title": "数据视图", "prefix": "rdv"},
    "ds_chart": {"title": "可视化设计", "prefix": "rdc"},
    "ds_service": {"title": "数据服务", "prefix": "rdsvc"},
}
DENY_SQL = re.compile(r"\b(insert|update|delete|drop|alter|create|replace|truncate|attach|pragma|"
                      r"grant|exec|execute|into|outfile|load_file|sleep|benchmark)\b", re.I)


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


def _j(v, default=None):
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v or "{}")
    except (ValueError, TypeError):
        return {} if default is None else default


class ReportHubMixin:
    """依赖 self.repo。"""

    def report_seed(self, tenant):
        if self.entities(tenant, "ds_source", limit=1):
            return 0
        self.save_entity(tenant, "ds_source", {
            "id": "rds:%s:platform" % tenant, "name": "平台主库", "code": "platform_main",
            "type": "platform", "dataset": "ext_logs", "host": "127.0.0.1", "port": 3306,
            "database": "ops", "enabled": 1, "status": "正常",
            "desc": "平台内置 MySQL / SQLite 主库，所有视图默认来源"}, "system")
        self.save_entity(tenant, "ds_source", {
            "id": "rds:%s:ch" % tenant, "name": "时序分析库", "code": "clickhouse_local",
            "type": "clickhouse", "host": "127.0.0.1", "port": 8123,
            "database": "ops", "enabled": 1, "status": "正常",
            "desc": "ClickHouse 时序库，用于大跨度指标与告警分析"}, "system")
        views = [
            ("告警级别分布", "alert_by_level", "ext_alert_events",
             "SELECT `level` AS name, COUNT(*) AS value FROM ext_alert_events "
             "WHERE tenant=? GROUP BY `level` ORDER BY value DESC", ["name", "value"]),
            ("部门日志分布", "log_by_dept", "ext_logs",
             "SELECT dept AS name, COUNT(*) AS value FROM ext_logs "
             "WHERE tenant=? GROUP BY dept ORDER BY value DESC", ["name", "value"]),
            ("系统告警排行", "alert_by_system", "ext_alert_events",
             "SELECT `system` AS name, COUNT(*) AS value FROM ext_alert_events "
             "WHERE tenant=? GROUP BY `system` ORDER BY value DESC LIMIT 20", ["name", "value"]),
            ("指标采样概览", "metric_by_key", "ext_metric_samples",
             "SELECT metric_key AS name, COUNT(*) AS value FROM ext_metric_samples "
             "WHERE tenant=? GROUP BY metric_key ORDER BY value DESC", ["name", "value"]),
        ]
        vids = []
        for name, code, dataset, sql, fields in views:
            vid = "rdv:%s:%s" % (tenant, code)
            vids.append(vid)
            self.save_entity(tenant, "ds_view", {
                "id": vid, "name": name, "code": code,
                "source_id": "rds:%s:platform" % tenant, "dataset": dataset,
                "sql": sql, "fields": fields, "filters": {}, "limit": 200,
                "enabled": 1, "status": "已发布", "refreshed": _now(),
                "desc": "基于平台真实表的只读聚合视图"}, "system")
        for i, (name, ctype, vid) in enumerate([
                ("告警级别柱状图", "bar", vids[0]),
                ("部门日志占比", "donut", vids[1]),
                ("告警 TOP 系统", "bar", vids[2])]):
            self.save_entity(tenant, "ds_chart", {
                "id": "rdc:%s:%d" % (tenant, i), "name": name, "view_id": vid,
                "chart_type": ctype, "x_field": "name", "y_field": "value",
                "agg": "sum", "color": "#009B4D", "enabled": 1, "status": "已发布",
                "desc": "绑定数据视图的图表配置"}, "system")
        self.save_entity(tenant, "ds_service", {
            "id": "rdsvc:%s:alert_level" % tenant, "name": "告警级别统计服务",
            "code": "alert_level_stats", "path": "/api/ext/report/service/call",
            "method": "GET", "view_id": vids[0], "params": ["tenant", "limit"],
            "auth": "session", "enabled": 1, "calls": 0, "status": "已发布",
            "desc": "对外提供告警级别分布 JSON 数据"}, "system")
        return 9

    def report_catalog(self, tenant):
        self.report_seed(tenant)
        return {"types": REPORT_DS_TYPES, "datasets": REPORT_DATASETS,
                "chart_types": CHART_TYPES, "aggs": AGGS,
                "views": self.entities(tenant, "ds_view"),
                "sources": self.entities(tenant, "ds_source"),
                "kinds": [{"key": k, "title": v["title"]} for k, v in REPORT_KINDS.items()]}

    def report_list(self, tenant, kind):
        if kind not in REPORT_KINDS:
            raise ValueError("未知对象类型：%s" % kind)
        self.report_seed(tenant)
        return {"items": self.entities(tenant, kind), "kind": kind,
                "title": REPORT_KINDS[kind]["title"], "catalog": self.report_catalog(tenant)}

    def report_save(self, tenant, kind, p, user=""):
        if kind not in REPORT_KINDS:
            raise ValueError("未知对象类型")
        eid = _s(p.get("id")) or "%s:%s:%s" % (REPORT_KINDS[kind]["prefix"], tenant, _uid(kind, _now()))
        old = self.entity(tenant, kind, eid) or {}
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or "未命名对象"),
                "code": _s(p.get("code"), old.get("code") or ""),
                "enabled": _i(p.get("enabled"), old.get("enabled", 1)),
                "status": "已发布", "desc": _s(p.get("desc"), old.get("desc", "")),
                "updated": _now()}
        if kind == "ds_source":
            typ = _s(p.get("type"), old.get("type", "platform"))
            if typ not in [x["key"] for x in REPORT_DS_TYPES]:
                raise ValueError("未知数据源类型")
            body.update({"type": typ, "host": _s(p.get("host"), old.get("host", "127.0.0.1")),
                         "port": _i(p.get("port"), old.get("port", 3306)),
                         "database": _s(p.get("database"), old.get("database", "ops")),
                         "username": _s(p.get("username"), old.get("username", "")),
                         "password": _s(p.get("password"), old.get("password", "")),
                         "url": _s(p.get("url"), old.get("url", "")),
                         "path": _s(p.get("path"), old.get("path", "")),
                         "dataset": _s(p.get("dataset"), old.get("dataset", "ext_logs")),
                         "last_test": old.get("last_test", 0),
                         "test_status": old.get("test_status", "未测试")})
        elif kind == "ds_view":
            sql = _s(p.get("sql"), old.get("sql", "")).strip()
            if sql:
                self._report_check_sql(sql)
            dataset = _s(p.get("dataset"), old.get("dataset", "ext_logs"))
            if dataset not in DATASET_KEYS:
                raise ValueError("数据集不在白名单")
            body.update({"source_id": _s(p.get("source_id"), old.get("source_id", "")),
                         "dataset": dataset, "sql": sql,
                         "fields": _j(p.get("fields"), old.get("fields") or []),
                         "filters": _j(p.get("filters"), old.get("filters") or {}),
                         "limit": max(1, min(5000, _i(p.get("limit"), old.get("limit", 200)))),
                         "refreshed": old.get("refreshed", 0)})
        elif kind == "ds_chart":
            ct = _s(p.get("chart_type"), old.get("chart_type", "bar"))
            if ct not in [x["key"] for x in CHART_TYPES]:
                raise ValueError("未知图表类型")
            body.update({"view_id": _s(p.get("view_id"), old.get("view_id", "")),
                         "chart_type": ct, "x_field": _s(p.get("x_field"), old.get("x_field", "name")),
                         "y_field": _s(p.get("y_field"), old.get("y_field", "value")),
                         "agg": _s(p.get("agg"), old.get("agg", "sum")),
                         "color": _s(p.get("color"), old.get("color", "#009B4D"))})
        else:
            body.update({"path": _s(p.get("path"), old.get("path", "/api/ext/report/service/call")),
                         "method": _s(p.get("method"), old.get("method", "GET")),
                         "view_id": _s(p.get("view_id"), old.get("view_id", "")),
                         "params": _j(p.get("params"), old.get("params") or []),
                         "auth": _s(p.get("auth"), old.get("auth", "session")),
                         "calls": _i(old.get("calls"))})
        return {"ok": True, "item": self.save_entity(tenant, kind, body, user)}

    def report_delete(self, tenant, kind, eid, user=""):
        if kind not in REPORT_KINDS:
            raise ValueError("未知对象类型")
        self.delete_entity(tenant, kind, eid)
        return {"ok": True, "message": "已删除"}

    def report_toggle(self, tenant, kind, eid, enabled, user=""):
        self.save_entity(tenant, kind, {"id": eid, "enabled": _i(enabled, 1),
                                        "status": "已发布" if _i(enabled, 1) else "已停用"}, user)
        return {"ok": True, "enabled": _i(enabled, 1)}

    # ---------------- 数据源测试 ----------------
    def report_ds_test(self, tenant, sid):
        src = self.entity(tenant, "ds_source", sid)
        if not src:
            raise ValueError("数据源不存在")
        typ, now = _s(src.get("type")), _now()
        checks, ok = [], True
        if typ in ("platform", "sqlite"):
            table = _s(src.get("dataset"), "ext_logs")
            if table not in DATASET_KEYS:
                ok, checks = False, ["数据集不在白名单"]
            else:
                try:
                    r = self.repo._q("SELECT COUNT(*) n FROM `%s`" % table, ()) or [{}]
                    cols = self.repo._q("SELECT * FROM `%s` LIMIT 1" % table, ()) or []
                    checks.append("连接成功：%s（%s 后端）" % (
                        "平台主库" if typ == "platform" else _s(src.get("path")),
                        "MySQL" if not self.repo._is_sqlite else "SQLite"))
                    checks.append("数据集 %s 共 %d 行" % (table, _i(r[0].get("n"))))
                    checks.append("可读取字段：%s" % "、".join(list(cols[0].keys())[:10]
                                                          if cols else []))
                except Exception as e:
                    ok, checks = False, ["查询失败：%s" % e]
        elif typ == "clickhouse":
            try:
                import urllib.request
                url = "http://%s:%d/?query=SELECT%%201" % (_s(src.get("host"), "127.0.0.1"),
                                                            _i(src.get("port"), 8123))
                with urllib.request.urlopen(url, timeout=3) as r:
                    body = r.read(80).decode("utf-8", "replace").strip()
                checks = ["ClickHouse HTTP 接口可达", "探针返回：%s" % body]
            except Exception as e:
                ok, checks = False, ["ClickHouse 未可达：%s" % str(e)[:100],
                                     "可继续配置视图，运行期会自动降级到平台主库"]
        elif typ == "api":
            url = _s(src.get("url"))
            checks.append("接口地址 %s" % (url or "未配置"))
            if not url.startswith(("http://", "https://")):
                ok = False
                checks.append("请填写合法 HTTP(S) 地址")
            else:
                try:
                    import urllib.request
                    with urllib.request.urlopen(url, timeout=3) as r:
                        checks.append("HTTP %d，响应可读" % r.status)
                except Exception as e:
                    checks.append("探测提示：%s（不影响保存配置）" % str(e)[:100])
        elif typ == "mysql":
            checks = ["目标 %s:%d/%s" % (_s(src.get("host")), _i(src.get("port"), 3306),
                                         _s(src.get("database"))),
                      "外部 MySQL 直连需部署网络可达；视图默认仍走平台主库"]
        else:
            import os
            path = _s(src.get("path"))
            ok = bool(path and os.path.exists(path))
            checks = ["文件 %s %s" % (path or "(未配置)", "存在" if ok else "不存在")]
        self.save_entity(tenant, "ds_source", {
            "id": sid, "last_test": now, "test_status": "通过" if ok else "异常"}, "system")
        return {"ok": ok, "name": src.get("name"), "type": typ,
                "checks": checks, "message": "连接测试通过" if ok else "连接测试未通过"}

    # ---------------- 数据视图执行 ----------------
    def _report_check_sql(self, sql):
        s = sql.strip().rstrip(";")
        if not re.match(r"^select\b", s, re.I):
            raise ValueError("仅允许 SELECT 只读查询")
        if ";" in s or DENY_SQL.search(s):
            raise ValueError("SQL 包含禁止的关键字或多语句")
        for t in re.findall(r"\b(?:from|join)\s+`?([a-zA-Z_][a-zA-Z0-9_]*)`?", s, re.I):
            if t.lower() not in DATASET_KEYS:
                raise ValueError("SQL 引用了未授权的表：%s" % t)
        return s

    def report_view_preview(self, tenant, vid, limit=100, params=None):
        v = self.entity(tenant, "ds_view", vid)
        if not v:
            raise ValueError("数据视图不存在")
        lim = max(1, min(1000, _i(limit, _i(v.get("limit"), 100))))
        sql = _s(v.get("sql")).strip()
        args = []
        if sql:
            safe = self._report_check_sql(sql)
            safe = re.sub(r"\bLIMIT\s+\d+\s*$", "", safe, flags=re.I).strip()
            if "?" in safe:
                args.append(tenant)
            sql = safe + " LIMIT %d" % lim
        else:
            table = _s(v.get("dataset"), "ext_logs")
            if table not in DATASET_KEYS:
                raise ValueError("数据集不在白名单")
            fields = [f for f in (_j(v.get("fields"), []) or []) if re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", str(f))]
            cols = ",".join("`%s`" % f for f in fields) if fields else "*"
            sql = "SELECT %s FROM `%s` WHERE tenant=?" % (cols, table)
            args.append(tenant)
            filters = _j(v.get("filters"), {}) or {}
            for k, val in filters.items():
                if re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", str(k)) and _s(val):
                    sql += " AND `%s`=?" % k
                    args.append(val)
            sql += " ORDER BY ts DESC LIMIT %d" % lim if "ts" in DATASET_KEYS[table]["fields"] \
                else " LIMIT %d" % lim
        try:
            rows = self.repo._q(sql, tuple(args)) or []
        except Exception as e:
            raise ValueError("视图执行失败：%s" % str(e)[:160])
        out = []
        for r in rows:
            d = {}
            for k, val in dict(r).items():
                d[k] = round(val, 4) if isinstance(val, float) else val
                if k in ("ts", "created", "updated", "archived_at") and isinstance(val, (int, float)) and val > 1e9:
                    d[k + "_str"] = _fmt(val)
            out.append(d)
        columns = [{"key": k, "title": k} for k in (out[0].keys() if out else [])]
        return {"view": v, "columns": columns, "rows": out,
                "total": len(out), "sql": sql, "limit": lim,
                "generated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())}

    # ---------------- 可视化预览 ----------------
    def report_chart_preview(self, tenant, cid):
        c = self.entity(tenant, "ds_chart", cid)
        if not c:
            raise ValueError("图表不存在")
        v = self.report_view_preview(tenant, _s(c.get("view_id")), 500)
        x, y, agg = _s(c.get("x_field"), "name"), _s(c.get("y_field"), "value"), _s(c.get("agg"), "sum")
        buckets = {}
        for row in v["rows"]:
            key = _s(row.get(x), "(空)")
            try:
                val = float(row.get(y) or 0)
            except (TypeError, ValueError):
                val = 0.0
            b = buckets.setdefault(key, {"name": key, "sum": 0.0, "count": 0,
                                         "max": val, "min": val, "values": []})
            b["sum"] += val
            b["count"] += 1
            b["max"], b["min"] = max(b["max"], val), min(b["min"], val)
            b["values"].append(val)
        data = []
        for b in buckets.values():
            if agg == "count":
                value = b["count"]
            elif agg == "avg":
                value = round(b["sum"] / max(1, b["count"]), 2)
            elif agg == "max":
                value = b["max"]
            elif agg == "min":
                value = b["min"]
            else:
                value = round(b["sum"], 2)
            data.append({"name": b["name"], "value": value})
        data.sort(key=lambda z: -_f(z["value"]))
        return {"chart": c, "chart_type": c.get("chart_type"),
                "labels": [d["name"] for d in data[:30]],
                "values": [d["value"] for d in data[:30]],
                "rows": data[:30], "total": len(data), "source_view": v["view"].get("name")}

    # ---------------- 数据服务调用 ----------------
    def report_service_call(self, tenant, code, params=None, user=""):
        svc = next((x for x in self.entities(tenant, "ds_service")
                    if x.get("code") == code or x.get("id") == code), None)
        if not svc:
            raise ValueError("数据服务不存在：%s" % code)
        if not _i(svc.get("enabled"), 1):
            raise ValueError("数据服务已停用")
        p = params or {}
        lim = _i(p.get("limit"), 100)
        r = self.report_view_preview(tenant, _s(svc.get("view_id")), lim)
        self.save_entity(tenant, "ds_service", {
            "id": svc["id"], "calls": _i(svc.get("calls")) + 1,
            "last_call": _now(), "last_caller": user or "system"}, user)
        return {"code": svc.get("code"), "name": svc.get("name"),
                "columns": [c["key"] for c in r["columns"]],
                "rows": r["rows"], "total": r["total"],
                "generated": r["generated"]}

    def report_hub_overview(self, tenant):
        self.report_seed(tenant)
        src = self.entities(tenant, "ds_source")
        views = self.entities(tenant, "ds_view")
        charts = self.entities(tenant, "ds_chart")
        svcs = self.entities(tenant, "ds_service")
        return {"sources": len(src), "views": len(views), "charts": len(charts),
                "services": len(svcs),
                "enabled_services": sum(1 for x in svcs if _i(x.get("enabled"), 1)),
                "calls": sum(_i(x.get("calls")) for x in svcs),
                "datasets": len(REPORT_DATASETS),
                "items": [{"name": "数据源", "count": len(src), "icon": "🗄️"},
                          {"name": "数据视图", "count": len(views), "icon": "🔍"},
                          {"name": "可视化", "count": len(charts), "icon": "📊"},
                          {"name": "数据服务", "count": len(svcs), "icon": "🔌"}]}
