# -*- coding: utf-8 -*-
"""平台 V2 能力层：接入配置 / ELK 风格日志检索 / 灵活日志告警规则 /
指标趋势 / 统一数据导出。

以 Mixin 方式混入 PlatformService，路由统一挂在 /api/ext/v2/* 下，
复用 ext_core 的真实数据表（ext_logs / ext_alert_events / ext_metric_samples）。
"""
import csv
import io
import json
import re
import time
import uuid

from service.ext_core import (_fmt, _now, LOG_INGEST_KINDS,
                              ALERT_INGEST_KINDS, METRIC_INGEST_KINDS)

V2_KINDS = {"alert": ALERT_INGEST_KINDS, "log": LOG_INGEST_KINDS,
            "metric": METRIC_INGEST_KINDS}
V2_KIND_NAMES = {"alert": "告警接入", "log": "日志接入", "metric": "指标接入"}
V2_PUSH = {
    "alert": "/api/ext/alert/push",
    "log": "/api/ext/log/push",
    "metric": "/api/ext/v2/ingest/push",
}

LOG_FIELD_DEFS = [
    {"key": "level", "title": "日志级别", "type": "text"},
    {"key": "system", "title": "业务系统", "type": "text"},
    {"key": "service", "title": "服务", "type": "text"},
    {"key": "host", "title": "主机", "type": "text"},
    {"key": "trace_id", "title": "TraceID", "type": "text"},
    {"key": "http_status", "title": "HTTP 状态码", "type": "num"},
    {"key": "duration_ms", "title": "耗时(ms)", "type": "num"},
    {"key": "err_code", "title": "错误码", "type": "text"},
    {"key": "api", "title": "接口", "type": "text"},
    {"key": "client_ip", "title": "客户端 IP", "type": "text"},
    {"key": "biz_type", "title": "业务类型", "type": "text"},
    {"key": "db_conn", "title": "数据库连接", "type": "num"},
    {"key": "data_delay", "title": "数据延迟", "type": "num"},
    {"key": "message", "title": "原始日志", "type": "text"},
]
LOG_FIELD_MAP = {f["key"]: f for f in LOG_FIELD_DEFS}
LOG_OPS = [
    {"key": "eq", "name": "等于", "hint": "field = value"},
    {"key": "ne", "name": "不等于", "hint": "field != value"},
    {"key": "contains", "name": "包含", "hint": "value 出现在字段中"},
    {"key": "regex", "name": "正则", "hint": "正则匹配字段值"},
    {"key": "gte", "name": "大于等于", "hint": "field >= value（数值）"},
    {"key": "lte", "name": "小于等于", "hint": "field <= value（数值）"},
    {"key": "exists", "name": "字段存在", "hint": "字段非空"},
]

QUERY_TEMPLATES = [
    {"name": "错误日志", "q": "level:ERROR", "desc": "只看 ERROR 级别"},
    {"name": "慢请求", "q": "duration_ms>=800", "desc": "耗时超过 800ms"},
    {"name": "服务端错误", "q": "http_status>=500", "desc": "5xx 状态码"},
    {"name": "连接超时", "q": "err_code:ETIMEOUT", "desc": "特定错误码"},
    {"name": "排除噪声", "q": "level:ERROR -biz_type:heartbeat", "desc": "ERROR 且排除心跳"},
    {"name": "多条件或", "q": "err_code:ETIMEOUT OR err_code:ECONNREFUSED", "desc": "OR 分组"},
]


def _v2_id(prefix="v2"):
    return "%s-%s" % (prefix, uuid.uuid4().hex[:12])


def _clamp(v, lo, hi, d):
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return d


def _num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _norm_fields(kinds):
    out = []
    for k in kinds or []:
        item = dict(k)
        fs = []
        for f in item.get("fields") or []:
            ff = dict(f)
            ff.setdefault("type", "text")
            ff.setdefault("required", False)
            ff.setdefault("hint", "")
            ff.setdefault("options", [])
            ff.setdefault("default", "")
            fs.append(ff)
        item["fields"] = fs
        out.append(item)
    return out


class V2Mixin(object):
    """平台 V2 能力（需由 PlatformService 提供 repo / entities / save_entity 等）。"""

    # ==================== 一、接入配置 ====================
    def v2_ingest_catalog(self, kind=""):
        kinds = [kind] if kind in V2_KINDS else list(V2_KINDS)
        out = {}
        for k in kinds:
            out[k] = {"name": V2_KIND_NAMES[k], "push": V2_PUSH[k],
                      "kinds": _norm_fields(V2_KINDS[k])}
        return {"catalog": out, "order": kinds}

    def v2_ingest_list(self, tenant, kind=""):
        # 注意：实体表本身有 kind 列（值为 ingest_config），业务域另存为 domain
        rows = [e for e in self.entities(tenant, "ingest_config")
                if not kind or e.get("domain") == kind]
        rows.sort(key=lambda x: _num(x.get("created"), 0), reverse=True)
        return {"configs": rows, "total": len(rows),
                "push": dict(V2_PUSH), "kinds": V2_KIND_NAMES}

    def v2_ingest_save(self, tenant, p, user=""):
        kind = str(p.get("kind") or p.get("domain") or "").strip()
        method = str(p.get("method") or "").strip()
        if kind not in V2_KINDS:
            raise ValueError("接入域只能是 alert / log / metric")
        catalog = next((x for x in V2_KINDS[kind] if x["key"] == method), None)
        if not catalog:
            raise ValueError("未知的接入方式：%s" % method)
        cfg = p.get("config") or {}
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except ValueError:
                cfg = {}
        if not isinstance(cfg, dict):
            raise ValueError("config 必须是对象")
        missing = [f["title"] for f in catalog.get("fields") or []
                   if f.get("required") and not str(cfg.get(f["key"]) or "").strip()]
        if missing:
            raise ValueError("缺少必填参数：" + "、".join(missing))
        cid = str(p.get("id") or "").strip() or _v2_id("ing")
        src_id = "v2src-" + cid
        name = str(p.get("name") or "").strip() or ("%s-%s" % (catalog["name"], cid[-4:]))
        token = str(cfg.get("token") or p.get("token") or "").strip()
        enabled = 1 if p.get("enabled", 1) else 0
        entity = self.save_entity(tenant, "ingest_config", {
            "id": cid, "name": name, "domain": kind, "method": method,
            "code": method, "config": cfg, "token": token,
            "source_id": src_id, "enabled": enabled,
            "desc": p.get("desc") or catalog.get("desc", ""),
        }, user)
        # 同步创建底层真实接入源，保证推送接口可直接落库
        try:
            if kind == "alert":
                self.save_entity(tenant, "alert_source", {
                    "id": src_id, "name": name, "code": src_id, "kind": "v2",
                    "token": token, "enabled": enabled, "status": "正常", "total": 0,
                    "endpoint": V2_PUSH["alert"], "desc": "由接入工作台创建",
                }, user)
            elif kind == "log":
                self.save_entity(tenant, "log_source", {
                    "id": src_id, "name": name, "code": method, "kind": method,
                    "enabled": enabled, "status": "正常", "total": 0,
                    "cursor": _now() - 3600, "desc": "由接入工作台创建",
                }, user)
        except Exception:
            pass
        return {"ok": True, "config": entity, "source_id": src_id,
                "push": V2_PUSH[kind], "message": "接入配置已保存，可立即推送真实数据"}

    def v2_ingest_delete(self, tenant, cid):
        e = self.entity(tenant, "ingest_config", str(cid))
        if not e:
            raise ValueError("接入配置不存在")
        self.delete_entity(tenant, "ingest_config", str(cid))
        try:
            self.delete_entity(tenant, "alert_source" if e.get("domain") == "alert"
                               else "log_source", e.get("source_id"))
        except Exception:
            pass
        return {"ok": True, "message": "已删除接入配置"}

    def v2_ingest_test(self, tenant, p, user=""):
        """按该接入方式的参数 schema 做真实校验（不依赖外部网络）。"""
        kind = str(p.get("kind") or "")
        method = str(p.get("method") or "")
        catalog = next((x for x in V2_KINDS.get(kind, []) if x["key"] == method), None)
        if not catalog:
            raise ValueError("未知的接入方式")
        cfg = p.get("config") or {}
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except ValueError:
                cfg = {}
        checks = []
        for f in catalog.get("fields") or []:
            v = str(cfg.get(f["key"], f.get("default", "")) or "").strip()
            ok = bool(v) or not f.get("required")
            hint = ""
            if ok and f.get("type") == "number" and v:
                ok = bool(re.match(r"^\d+(\.\d+)?$", v))
                hint = "需为数字" if not ok else ""
            if ok and ("port" in f["key"] or f["key"] == "port") and v:
                ok = 0 < _num(v, 0) < 65536
                hint = "端口需在 1~65535" if not ok else ""
            if ok and re.search(r"url|endpoint|dsn|host_path", f["key"], re.I) and v:
                ok = bool(re.match(r"^(/|https?://|[a-z]+://|[\w.-]+)", v, re.I))
                hint = "地址格式不正确" if not ok else ""
            checks.append({"name": f["title"], "ok": ok,
                           "hint": hint or ("" if ok else "必填参数为空")})
        bad = [c for c in checks if not c["ok"]]
        return {"ok": not bad, "checks": checks,
                "message": "参数校验通过，可执行样例推送" if not bad
                else "%d 项参数需修正" % len(bad)}

    def v2_ingest_push(self, tenant, p, user=""):
        """真实接入：把外部上报的数据写入告警/日志/指标真实表。"""
        cid = str(p.get("config_id") or p.get("id") or "").strip()
        cfg = self.entity(tenant, "ingest_config", cid) if cid else None
        if not cfg:
            raise ValueError("接入配置不存在，请先在接入工作台保存配置")
        if not cfg.get("enabled"):
            raise ValueError("该接入配置已停用")
        kind = cfg.get("domain") or ""
        src_id = cfg.get("source_id") or ("v2src-" + cid)
        if cfg.get("token") and p.get("token") and str(p["token"]) != str(cfg["token"]):
            raise ValueError("接入令牌校验失败")
        rows = p.get("rows")
        demo = bool(p.get("demo"))
        if not isinstance(rows, list) or not rows:
            if not demo:
                raise ValueError("rows 必须是非空数组，或使用 demo=1 推送样例数据")
            rows = self.v2_demo_rows(kind, cfg)
        now = _now()
        if kind == "alert":
            events = [self._v2_event(r, i, now) for i, r in enumerate(rows[:500])]
            res = self.alert_push(tenant, src_id, None, events, user)
            accepted = res.get("accepted", len(events))
        elif kind == "log":
            payloads = [self._v2_log(r, i, now) for i, r in enumerate(rows[:500])]
            res = self.log_ingest(tenant, src_id, user=user, payloads=payloads)
            accepted = res.get("count", len(payloads))
            # 日志告警规则在真实接入时立即求值
            try:
                self.v2_eval_log_rules(tenant, payloads, user, triggered=False)
            except Exception:
                pass
        elif kind == "metric":
            accepted = self._v2_metric_write(tenant, rows[:500], now)
            res = {"ok": True, "message": "写入 %d 个指标点" % accepted}
        else:
            raise ValueError("不支持的接入域")
        self.save_entity(tenant, "ingest_config", {
            "id": cid, "total": int(cfg.get("total") or 0) + accepted,
            "last_ingest": now, "status": "正常"}, user)
        return {"ok": True, "accepted": accepted, "kind": kind,
                "source_id": src_id, "message": "%s成功接入 %d 条真实数据" %
                                               (V2_KIND_NAMES.get(kind, ""), accepted)}

    def v2_demo_rows(self, kind, cfg):
        """生成可直接落库的样例报文（按接入方式不同给出不同字段）。"""
        n = _now()
        if kind == "alert":
            return [
                {"system": "渠道服务系统", "level": "严重", "title": "接口成功率下降",
                 "message": "接入工作台样例：订单查询接口成功率低于阈值", "value": 91.2,
                 "labels": {"source": cfg.get("method"), "demo": "1"}},
                {"system": "履约业务系统", "level": "一般", "title": "响应时延偏高",
                 "message": "接入工作台样例：P95 时延 980ms", "value": 980,
                 "labels": {"source": cfg.get("method"), "demo": "1"}},
            ]
        if kind == "log":
            return [
                {"system": "渠道服务系统", "level": "ERROR", "message": "订单查询超时 ETIMEOUT",
                 "service": "order-api", "host": "app-node-01",
                 "fields": {"http_status": 504, "duration_ms": 1240,
                            "err_code": "ETIMEOUT", "api": "/order/query",
                            "client_ip": "10.12.3.41", "biz_type": "trade"}},
                {"system": "履约业务系统", "level": "WARN", "message": "连接池使用率偏高",
                 "service": "fulfill-api", "host": "app-node-02",
                 "fields": {"http_status": 200, "duration_ms": 360,
                            "db_conn": 88, "biz_type": "fulfill"}},
            ]
        return [
            {"object_id": "obj-demo-01", "metric_key": "txn_latency_p95", "value": 742.5},
            {"object_id": "obj-demo-01", "metric_key": "txn_success_rate", "value": 98.7},
            {"object_id": "obj-demo-02", "metric_key": "txn_latency_p95", "value": 615.0},
        ]

    @staticmethod
    def _v2_event(r, i, now):
        r = r if isinstance(r, dict) else {}
        return {"id": r.get("id") or _v2_id("ale"),
                "ts": _num(r.get("ts"), now), "system": r.get("system") or "未命名系统",
                "dept": r.get("dept") or "", "level": r.get("level") or "一般",
                "title": r.get("title") or r.get("message") or "外部接入告警",
                "message": r.get("message") or "", "value": _num(r.get("value"), 0),
                "labels": r.get("labels") or {}}

    @staticmethod
    def _v2_log(r, i, now):
        r = r if isinstance(r, dict) else {}
        return {"ts": _num(r.get("ts"), now - i * 0.5),
                "system": r.get("system") or "", "dept": r.get("dept") or "",
                "level": r.get("level") or "INFO", "host": r.get("host") or "",
                "service": r.get("service") or "", "trace_id": r.get("trace_id") or "",
                "message": r.get("message") or "", "fields": r.get("fields") or {}}

    def _v2_metric_write(self, tenant, rows, now):
        # repo.bulk_insert 接收「字典列表」（内部按列名 r.get(c) 取值），不可传元组
        out = []
        for i, r in enumerate(rows):
            r = r if isinstance(r, dict) else {}
            out.append({"id": _v2_id("ms"), "tenant": tenant,
                        "object_id": str(r.get("object_id") or "external"),
                        "metric_key": str(r.get("metric_key") or "custom_metric"),
                        "ts": _num(r.get("ts"), now - i * 0.5),
                        "value": _num(r.get("value"), 0), "created": now})
        self.repo.bulk_insert("ext_metric_samples",
                              ["id", "tenant", "object_id", "metric_key", "ts", "value", "created"],
                              out)
        return len(out)

    # ==================== 二、ELK 风格日志检索 ====================
    @staticmethod
    def _v2_field(row, key):
        if key in ("message", "raw"):
            return str(row.get("message") or "")
        v = row.get(key)
        if v in (None, ""):
            v = (row.get("fields") or {}).get(key)
        if isinstance(v, (dict, list)):
            return json.dumps(v, ensure_ascii=False)
        return "" if v is None else str(v)

    @staticmethod
    def _v2_match_cond(row, c):
        key = str(c.get("field") or "")
        op = str(c.get("op") or "eq")
        val = str(c.get("value") or "")
        got = V2Mixin._v2_field(row, key)
        try:
            if op == "exists":
                return bool(got.strip())
            if op == "eq":
                return got.lower() == val.lower()
            if op == "ne":
                return got.lower() != val.lower()
            if op == "contains":
                return val.lower() in got.lower()
            if op == "regex":
                return bool(re.search(val, got, re.I))
            if op in ("gte", "lte", "gt", "lt"):
                a, b = _num(got, None), _num(val, None)
                if a is None or b is None:
                    return False
                return {"gte": a >= b, "lte": a <= b,
                        "gt": a > b, "lt": a < b}[op]
        except (re.error, TypeError, ValueError):
            return False
        return True

    @staticmethod
    def _v2_tokens(q):
        """检索语法：field:value / field>=n / -取反 / 裸词全文 / OR 分组 / "短语"。"""
        if not q:
            return []
        raw = re.findall(r'(?:-?"[^"]*")|(?:-?\S+)', str(q))
        groups, cur = [], []
        for tok in raw:
            if tok.upper() == "OR":
                if cur:
                    groups.append(cur)
                cur = []
                continue
            neg = tok.startswith("-")
            t = (tok[1:] if neg else tok).strip('"')
            if not t or t.upper() == "AND":
                continue
            m = re.match(r'^([\w.]+)\s*(>=|<=|!=|>|<|:|=)\s*(.*)$', t)
            if m:
                f, op, v = m.group(1), m.group(2), m.group(3).strip('"')
                cur.append({"field": f, "op": {">=": "gte", "<=": "lte", "!=": "ne",
                                               ">": "gt", "<": "lt", ":": "contains",
                                               "=": "eq"}[op], "value": v, "neg": neg})
            else:
                cur.append({"field": "", "op": "contains", "value": t, "neg": neg})
        if cur:
            groups.append(cur)
        return [g for g in groups if g]

    def _v2_scan_logs(self, tenant, o):
        until = _num(o.get("until"), 0) or _now()
        hours = _clamp(o.get("hours"), 1, 720, 24)
        since = _num(o.get("since"), 0) or (until - hours * 3600)
        if since > until:
            since, until = until, since
        rows = self._log_rows(tenant, since, until)
        mode = "raw" if o.get("mode") == "raw" else "structured"
        if o.get("level"):
            rows = [r for r in rows if r.get("level") == o["level"]]
        if o.get("system"):
            rows = [r for r in rows if str(o["system"]) in str(r.get("system") or "")]
        if o.get("service"):
            rows = [r for r in rows if str(o["service"]) in str(r.get("service") or "")]
        # 结构化条件构造器（field/op/value + AND/OR）
        conds = o.get("conditions") or []
        if isinstance(conds, str):
            try:
                conds = json.loads(conds)
            except ValueError:
                conds = []
        logic = "any" if o.get("logic") == "any" else "all"
        if conds:
            def _test(r):
                hits = [self._v2_match_cond(r, c) for c in conds if isinstance(c, dict)]
                return any(hits) if logic == "any" else all(hits)
            rows = [r for r in rows if _test(r)]
        # 查询语法（分组 OR，组内 AND）
        q = str(o.get("q") or "").strip()
        groups = self._v2_tokens(q)
        if groups:
            def _match(r):
                for g in groups:
                    ok = True
                    for c in g:
                        if c["field"]:
                            hit = self._v2_match_cond(r, c)
                        else:
                            scope = self._v2_field(r, "message") if mode == "raw" else \
                                " ".join([self._v2_field(r, "message")] +
                                         [self._v2_field(r, f["key"]) for f in LOG_FIELD_DEFS])
                            hit = c["value"].lower() in scope.lower()
                        if c.get("neg"):
                            hit = not hit
                        if not hit:
                            ok = False
                            break
                    if ok:
                        return True
                return False
            rows = [r for r in rows if _match(r)]
        return rows, since, until, mode, q

    def v2_log_search(self, tenant, o):
        t0 = time.time()
        rows, since, until, mode, q = self._v2_scan_logs(tenant, o)
        total = len(rows)
        # 字段侧栏聚合
        facets = {}
        for f in ("level", "system", "service", "err_code", "http_status", "biz_type"):
            c = {}
            for r in rows:
                v = self._v2_field(r, f)
                if v:
                    c[v] = c.get(v, 0) + 1
            facets[f] = [{"value": k, "count": v} for k, v in
                         sorted(c.items(), key=lambda x: -x[1])[:8]]
        offset = max(0, _clamp(o.get("offset"), 0, 1000000, 0))
        limit = _clamp(o.get("limit"), 1, 500, 50)
        page = []
        for r in rows[offset:offset + limit]:
            d = {"id": r.get("id"), "ts": r.get("ts"), "time": r.get("time") or _fmt(r.get("ts")),
                 "level": r.get("level"), "system": r.get("system"), "dept": r.get("dept"),
                 "service": r.get("service"), "host": r.get("host"),
                 "trace_id": r.get("trace_id"), "source": r.get("source"),
                 "message": r.get("message")}
            for f in LOG_FIELD_DEFS:
                if f["key"] in ("message",):
                    continue
                d[f["key"]] = self._v2_field(r, f["key"])
            d["fields"] = r.get("fields") or {}
            page.append(d)
        highlight = [c["value"] for g in self._v2_tokens(q) for c in g
                     if not c["field"] and not c.get("neg") and len(c["value"]) > 1]
        return {"total": total, "rows": page, "facets": facets, "fields": LOG_FIELD_DEFS,
                "ops": LOG_OPS, "templates": QUERY_TEMPLATES,
                "highlight": highlight[:8], "since": since, "until": until,
                "mode": mode, "q": q, "offset": offset, "limit": limit,
                "took_ms": int((time.time() - t0) * 1000)}

    def v2_log_saved(self, tenant, o=None):
        o = o or {}
        rows = self.entities(tenant, "log_saved_query")
        if o.get("q"):
            rows = [r for r in rows if o["q"] in str(r.get("q") or "")]
        return {"queries": rows, "total": len(rows)}

    # ==================== 三、灵活日志告警规则 ====================
    def v2_log_rules(self, tenant):
        rules = [e for e in self.entities(tenant, "log_rule_v2")]
        rules.sort(key=lambda x: _num(x.get("created"), 0), reverse=True)
        return {"rules": rules, "fields": LOG_FIELD_DEFS, "ops": LOG_OPS,
                "total": len(rules)}

    def v2_log_rule_save(self, tenant, p, user=""):
        name = str(p.get("name") or "").strip()
        if not name:
            raise ValueError("规则名称不能为空")
        conds = p.get("conditions") or []
        if isinstance(conds, str):
            try:
                conds = json.loads(conds)
            except ValueError:
                conds = []
        if not isinstance(conds, list):
            raise ValueError("conditions 必须是数组")
        bad = [c for c in conds if isinstance(c, dict) and
               c.get("field") and c["field"] not in LOG_FIELD_MAP]
        if bad:
            raise ValueError("未知字段：" + "、".join(str(c.get("field")) for c in bad[:3]))
        rid = str(p.get("id") or "").strip() or _v2_id("lrule")
        rule = self.save_entity(tenant, "log_rule_v2", {
            "id": rid, "name": name, "enabled": 1 if p.get("enabled", 1) else 0,
            "conditions": conds, "logic": "any" if p.get("logic") == "any" else "all",
            "window_min": _clamp(p.get("window_min"), 1, 1440, 5),
            "threshold": _clamp(p.get("threshold"), 1, 10000, 3),
            "group_by": str(p.get("group_by") or "system"),
            "level": str(p.get("level") or "严重"),
            "message": str(p.get("message") or name),
            "cooldown_min": _clamp(p.get("cooldown_min"), 0, 1440, 10),
            "hits": p.get("hits", 0), "last_match": p.get("last_match", 0),
            "desc": p.get("desc") or "自定义结构化日志告警规则",
        }, user)
        return {"ok": True, "rule": rule, "message": "规则已保存，日志接入时立即生效"}

    def v2_log_rule_delete(self, tenant, rid):
        ok = self.delete_entity(tenant, "log_rule_v2", str(rid))
        if not ok:
            raise ValueError("规则不存在")
        return {"ok": True, "message": "规则已删除"}

    def v2_eval_log_rules(self, tenant, rows=None, user="", triggered=True):
        """对日志行按规则求值；窗口内命中数达阈值则生成真实告警事件，冷却期去重。"""
        rules = [r for r in self.entities(tenant, "log_rule_v2") if r.get("enabled")]
        if not rules:
            return {"ok": True, "evaluated": len(rows or []), "fired": 0, "alerts": []}
        if rows is None:
            rows = self._log_rows(tenant, _now() - 3600, _now())
        now = _now()
        fired = []
        for rule in rules:
            conds = rule.get("conditions") or []
            logic = rule.get("logic") or "all"
            win = _clamp(rule.get("window_min"), 1, 1440, 5) * 60
            threshold = _clamp(rule.get("threshold"), 1, 10000, 3)
            hits = [r for r in rows if _num(r.get("ts"), now) >= now - win and
                    (any(self._v2_match_cond(r, c) for c in conds if isinstance(c, dict))
                     if logic == "any" else
                     all(self._v2_match_cond(r, c) for c in conds if isinstance(c, dict)))]
            if len(hits) < threshold:
                continue
            groups = {}
            for r in hits:
                g = str(self._v2_field(r, rule.get("group_by") or "system") or "全部")
                groups.setdefault(g, []).append(r)
            cool = _clamp(rule.get("cooldown_min"), 0, 1440, 10) * 60
            for g, hr in groups.items():
                if len(hr) < threshold:
                    continue
                last = _num(rule.get("last_match"), 0)
                if last and now - last < cool:
                    continue
                title = "%s｜%s" % (str(rule.get("message") or rule.get("name")), g)
                ev = {"id": _v2_id("lalert"), "ts": now,
                      "system": g, "level": rule.get("level") or "严重",
                      "title": title,
                      "message": "日志告警规则命中：%d 条日志 / 窗口 %s 分钟 / 阈值 %d；样例：%s" %
                                 (len(hr), rule.get("window_min"), threshold,
                                  str(hr[0].get("message") or "")[:100]),
                      "value": len(hr), "labels": {"rule_id": rule.get("id"),
                                                   "kind": "log_rule_v2"}}
                fired.append(ev)
                self.save_entity(tenant, "log_rule_v2", {
                    "id": rule["id"], "hits": int(rule.get("hits") or 0) + 1,
                    "last_match": now, "status": "命中"}, user)
        warning = ""
        if fired:
            bulk = []
            for e in fired:
                bulk.append({"id": e["id"], "tenant": tenant, "ts": e["ts"],
                             "source": "log_rule_v2", "system": e["system"], "dept": "",
                             "level": e["level"], "title": e["title"], "message": e["message"],
                             "fingerprint": "logrule:" + str(e["labels"]["rule_id"]),
                             "labels": e["labels"], "value": e["value"], "state": "活跃",
                             "cluster_id": "", "level_final": e["level"], "created": now})
            try:
                self.repo.bulk_insert("ext_alert_events",
                                      ["id", "tenant", "ts", "source", "system", "dept", "level",
                                       "title", "message", "fingerprint", "labels", "value",
                                       "state", "cluster_id", "level_final", "created"], bulk)
            except Exception as ex:
                warning = "告警写入失败: %s" % str(ex)[:120]
        return {"ok": True, "evaluated": len(rows), "fired": len(fired),
                "alerts": [{"title": e["title"], "level": e["level"]} for e in fired],
                "triggered": triggered, "warning": warning}

    # ==================== 四、指标趋势 ====================
    def v2_metric_series(self, tenant, o):
        hours = _clamp(o.get("hours"), 1, 720, 24)
        base = self.metric_query(tenant, {
            "hours": hours,
            "object_id": o.get("object_id") or "",
            "metric_key": o.get("metric_key") or "",
            "limit_series": _clamp(o.get("limit_series"), 1, 200, 40),
        })
        gran = str(o.get("gran") or "auto")
        out = []
        for s in base.get("series", []):
            pts = s.get("points") or []
            if gran != "raw" and len(pts) > 240:
                step = max(1, int(len(pts) / 240))
                pts = [pts[i] for i in range(0, len(pts), step)]
            out.append(dict(s, points=pts))
        return {"series": out, "total": base.get("total", len(out)),
                "since": base.get("since"), "until": base.get("until"),
                "hours": hours, "gran": gran,
                "defs": base.get("defs", []), "objects": base.get("objects", []),
                "points": sum(len(x["points"]) for x in out)}

    # ==================== 五、统一导出 ====================
    def v2_export(self, tenant, kind, o):
        o = o or {}
        hours = _clamp(o.get("hours"), 1, 8760, 24)
        until, since = _now(), _now() - hours * 3600
        if kind == "alert":
            rows = self.repo._q(
                "SELECT * FROM ext_alert_events WHERE tenant=? AND ts>=? AND ts<=? "
                "ORDER BY ts DESC LIMIT 20000", (tenant, since, until))
            cols = [("time", "时间"), ("system", "业务系统"), ("dept", "部门"),
                    ("level", "级别"), ("title", "告警标题"), ("message", "详情"),
                    ("value", "数值"), ("state", "状态"), ("source", "来源")]
            data = [{"time": _fmt(r.get("ts")), "system": r.get("system"),
                     "dept": r.get("dept"), "level": r.get("level"),
                     "title": r.get("title"), "message": r.get("message"),
                     "value": r.get("value"), "state": r.get("state"),
                     "source": r.get("source")} for r in rows]
        elif kind == "log":
            res = self.v2_log_search(tenant, dict(o, limit=500, offset=0, hours=hours))
            cols = [("time", "时间"), ("level", "级别"), ("system", "业务系统"),
                    ("service", "服务"), ("host", "主机"), ("trace_id", "TraceID"),
                    ("http_status", "HTTP状态码"), ("duration_ms", "耗时ms"),
                    ("err_code", "错误码"), ("api", "接口"), ("message", "原始日志")]
            data = [{k: r.get(k) for k, _ in cols} for r in res["rows"]]
        elif kind == "metric":
            sql = "SELECT * FROM ext_metric_samples WHERE tenant=? AND ts>=? AND ts<=?"
            args = [tenant, since, until]
            if o.get("object_id"):
                sql += " AND object_id=?"
                args.append(o["object_id"])
            if o.get("metric_key"):
                sql += " AND metric_key=?"
                args.append(o["metric_key"])
            rows = self.repo._q(sql + " ORDER BY ts DESC LIMIT 20000", tuple(args))
            cols = [("time", "时间"), ("object_id", "指标对象"),
                    ("metric_key", "指标编码"), ("value", "数值")]
            data = [{"time": _fmt(r.get("ts")), "object_id": r.get("object_id"),
                     "metric_key": r.get("metric_key"), "value": r.get("value")} for r in rows]
        else:
            raise ValueError("导出类型只能是 alert / log / metric")
        if o.get("level") and kind in ("alert", "log"):
            data = [r for r in data if str(r.get("level") or "") == str(o["level"])]
        if o.get("system"):
            data = [r for r in data if str(o["system"]) in str(r.get("system") or "")]
        return cols, data

    # ==================== 六、路由分派 ====================
    def v2_api_get(self, path, qs, session):
        if not path.startswith("/api/ext/v2/"):
            return None
        t, u = session["tenant"], session["user"]
        g = lambda k, d="": (qs.get(k, [d])[0] if isinstance(qs.get(k), list)
                             else qs.get(k, d))
        o = {k: (v[0] if isinstance(v, list) and v else v) for k, v in (qs or {}).items()}
        if path == "/api/ext/v2/ingest/catalog":
            return 200, self.v2_ingest_catalog(str(g("kind", "")))
        if path == "/api/ext/v2/ingest/configs":
            return 200, self.v2_ingest_list(t, str(g("kind", "")))
        if path == "/api/ext/v2/log/search":
            return 200, self.v2_log_search(t, o)
        if path == "/api/ext/v2/log/saved":
            return 200, self.v2_log_saved(t, o)
        if path == "/api/ext/v2/log/rules":
            return 200, self.v2_log_rules(t)
        if path == "/api/ext/v2/metric/series":
            return 200, self.v2_metric_series(t, o)
        if path == "/api/ext/v2/overview":
            return 200, {
                "ok": True,
                "configs": len(self.entities(t, "ingest_config")),
                "rules": len(self.entities(t, "log_rule_v2")),
                "saved_queries": len(self.entities(t, "log_saved_query")),
                "kinds": sum(len(v) for v in V2_KINDS.values()),
                "fields": len(LOG_FIELD_DEFS), "ops": len(LOG_OPS),
            }
        return 404, {"error": "未知 V2 接口: %s" % path}

    def v2_api_post(self, path, p, session):
        if not path.startswith("/api/ext/v2/"):
            return None
        t, u = session["tenant"], session["user"]
        p = p or {}
        if path == "/api/ext/v2/ingest/save":
            return 200, self.v2_ingest_save(t, p, u)
        if path == "/api/ext/v2/ingest/delete":
            return 200, self.v2_ingest_delete(t, str(p.get("id") or ""))
        if path == "/api/ext/v2/ingest/test":
            return 200, self.v2_ingest_test(t, p, u)
        if path == "/api/ext/v2/ingest/push":
            return 200, self.v2_ingest_push(t, p, u)
        if path == "/api/ext/v2/log/saved/save":
            q = str(p.get("q") or "").strip()
            if not q:
                raise ValueError("查询内容不能为空")
            return 200, {"ok": True, "query": self.save_entity(t, "log_saved_query", {
                "id": p.get("id") or _v2_id("lq"), "name": p.get("name") or q[:30],
                "q": q, "mode": p.get("mode") or "structured"}, u)}
        if path == "/api/ext/v2/log/saved/delete":
            return 200, {"ok": self.delete_entity(t, "log_saved_query", str(p.get("id") or ""))}
        if path == "/api/ext/v2/log/rules/save":
            return 200, self.v2_log_rule_save(t, p, u)
        if path == "/api/ext/v2/log/rules/delete":
            return 200, self.v2_log_rule_delete(t, str(p.get("id") or ""))
        if path == "/api/ext/v2/log/rules/eval":
            hours = _clamp(p.get("hours"), 1, 168, 1)
            rows = self._log_rows(t, _now() - hours * 3600, _now())
            return 200, self.v2_eval_log_rules(t, rows, u)
        return 404, {"error": "未知 V2 接口: %s" % path}

    # ==================== 七、CSV / JSON 序列化 ====================
    @staticmethod
    def v2_serialize(cols, rows, fmt="csv"):
        if fmt == "json":
            return json.dumps({"columns": [{"key": k, "title": t} for k, t in cols],
                               "rows": rows, "total": len(rows)},
                              ensure_ascii=False, indent=2).encode("utf-8")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([t for _, t in cols])
        for r in rows:
            w.writerow([r.get(k) if r.get(k) is not None else "" for k, _ in cols])
        return ("\ufeff" + buf.getvalue()).encode("utf-8")
