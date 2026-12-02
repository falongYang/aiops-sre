# -*- coding: utf-8 -*-
"""日志接入中心：按接入方式差异化参数、真实采集、解析任务与采集任务。

- 每种接入方式拥有独立参数 schema（类型、必填、可选项、默认值、校验、帮助），
  前端按方式动态渲染表单；保存时按 schema 校验，不再"所有方式填同一组字段"。
- 真实接入：文件（glob 读取落盘日志）、数据库（白名单表按增量列读取）、
  HTTP/API（外部推送 /api/ext/log/push）、平台内部（audit / 告警 / 工单 / 指标
  真实记录转结构化日志）；无法直连的 Syslog/Kafka/OTLP/SDK 走平台内置真实数据
  回退并明确标注，避免伪造随机数据。
- 解析任务：json / regex / delimiter 三种解析器，可配置字段映射并在线试跑。
- 采集任务：绑定接入源 + 解析任务 + 调度间隔 + 过滤条件 + 批次大小，CRUD、
  启停、立即执行、运行统计，并注册到统一任务中心。
"""
import glob
import json
import os
import re
import time

from service.ext_core import _now, _uid, _fmt

DAY = 86400.0

# ---------------------------------------------------------------------------
# 接入方式：每种方式独立参数组
# ---------------------------------------------------------------------------
def _fld(k, title, typ="text", defv="", required=False, options=None, help=""):
    return {"key": k, "title": title, "type": typ, "default": defv,
            "required": required, "options": options or [], "help": help}


LOG_KINDS = [
    {"key": "file", "name": "文件采集", "icon": "📄", "mode": "pull", "real": True,
     "desc": "读取应用落盘日志（支持 glob），按行解析并断点续传",
     "fields": [
         _fld("paths", "日志路径(glob)", "text", "data/samples/*.log", True,
              help="相对项目目录或绝对路径，支持 * 通配"),
         _fld("encoding", "文件编码", "select", "utf-8", False,
              ["utf-8", "gbk", "latin-1"]),
         _fld("multiline", "多行合并正则", "text", r"^\d{4}-\d{2}-\d{2}",
              help="以该正则开头的行视为新日志起始"),
         _fld("max_lines", "单批最大行数", "number", "200", True),
         _fld("start_line", "起始行(offset)", "number", "0"),
         _fld("system_field", "系统名字段", "text", "system"),
     ]},
    {"key": "database", "name": "数据库读取", "icon": "🗄️", "mode": "pull", "real": True,
     "desc": "从平台白名单业务表按增量列读取记录并转换为结构化日志",
     "fields": [
         _fld("table", "数据表", "select", "audit", True,
              ["audit", "tickets", "ext_alert_events", "ext_metric_samples",
               "changes", "ext_logs"]),
         _fld("inc_col", "增量列", "select", "ts", True, ["ts", "created", "id"]),
         _fld("where", "附加条件", "text", "", help="仅允许简单等值表达式，如 level='ERROR'"),
         _fld("limit", "单批上限", "number", "100", True),
         _fld("field_mapping", "字段映射(JSON)", "textarea", '{"system":"target","message":"detail"}',
              help="平台日志字段 → 源表列；留空使用自动映射"),
         _fld("level_default", "默认级别", "select", "INFO", False,
              ["INFO", "WARN", "ERROR", "DEBUG"]),
     ]},
    {"key": "http", "name": "接口推送", "icon": "🌐", "mode": "push", "real": True,
     "desc": "外部系统 POST JSON 到 /api/ext/log/push，携带接入令牌批量推送",
     "fields": [
         _fld("token", "接入令牌", "text", "ops-log-token", True),
         _fld("batch", "单批上限", "number", "500", True),
         _fld("path", "接收路径", "text", "/api/ext/log/push", True),
         _fld("auth", "校验方式", "select", "token", False, ["token", "token+sign", "none"]),
     ]},
    {"key": "platform", "name": "平台内部", "icon": "🧬", "mode": "pull", "real": True,
     "desc": "把平台真实审计/告警/工单/指标记录转为结构化日志，无需外部依赖",
     "fields": [
         _fld("table", "数据来源", "select", "audit", True,
              ["audit", "tickets", "ext_alert_events", "ext_metric_samples"]),
         _fld("limit", "单批上限", "number", "60", True),
         _fld("level_default", "默认级别", "select", "INFO", False,
              ["INFO", "WARN", "ERROR"]),
     ]},
    {"key": "syslog", "name": "Syslog 接收", "icon": "🖥️", "mode": "pull", "real": False,
     "desc": "接收 RFC3164/5424 syslog；未部署监听时使用本地 spool 文件",
     "fields": [
         _fld("host", "监听地址", "text", "0.0.0.0", True),
         _fld("port", "端口", "number", "514", True),
         _fld("protocol", "协议", "select", "udp", False, ["udp", "tcp"]),
         _fld("rfc", "解析规范", "select", "RFC5424", False, ["RFC3164", "RFC5424"]),
         _fld("spool_file", "本地落地文件", "text", "data/samples/*.log",
              help="监听未启用时从该文件读取"),
     ]},
    {"key": "kafka", "name": "消息流订阅", "icon": "🌊", "mode": "pull", "real": False,
     "desc": "订阅 Kafka Topic 消费日志，按分区保存消费位点",
     "fields": [
         _fld("brokers", "Broker 地址", "text", "127.0.0.1:9092", True),
         _fld("topic", "Topic", "text", "ops-logs", True),
         _fld("group", "消费组", "text", "ops-log-center", True),
         _fld("offset", "起始位点", "select", "latest", False, ["latest", "earliest"]),
         _fld("timeout", "拉取超时(ms)", "number", "3000"),
     ]},
    {"key": "sdk", "name": "应用埋点", "icon": "🧩", "mode": "push", "real": False,
     "desc": "Java/Go Agent 自动采集 Trace 与结构化字段并推送",
     "fields": [
         _fld("lang", "应用语言", "select", "Java", True, ["Java", "Go", "Python", "Node"]),
         _fld("sample_rate", "采样率", "number", "1.0", True),
         _fld("service", "服务名", "text", "app-service", True),
         _fld("trace_header", "Trace 头", "text", "traceparent"),
     ]},
    {"key": "otel", "name": "OTLP 接入", "icon": "🔭", "mode": "push", "real": False,
     "desc": "OpenTelemetry OTLP 协议接收日志，自动关联 TraceID/SpanID",
     "fields": [
         _fld("endpoint", "OTLP 端点", "text", "http://127.0.0.1:4318/v1/logs", True),
         _fld("resource", "资源属性", "text", "service.name", True),
         _fld("protocol", "协议", "select", "http/json", False, ["http/json", "grpc"]),
         _fld("headers", "自定义头(JSON)", "textarea", "{}"),
     ]},
]

LOG_PARSERS = [
    {"key": "json", "name": "JSON 解析", "desc": "每行一个 JSON 对象，按字段映射取值",
     "sample": '{"time":"2026-11-05 10:00:00","level":"ERROR","system":"渠道服务系统","message":"接口超时"}'},
    {"key": "regex", "name": "正则分组", "desc": "用命名捕获组提取字段",
     "sample": "2026-11-05 10:00:00 ERROR 渠道服务系统 接口超时 duration=1200"},
    {"key": "delimiter", "name": "分隔符", "desc": "按分隔符切分并按顺序映射字段",
     "sample": "2026-11-05 10:00:00|ERROR|渠道服务系统|接口超时"},
]

DB_WHITELIST = {"audit", "tickets", "ext_alert_events", "ext_metric_samples",
                "changes", "ext_logs"}
DB_TS_COL = {"audit": "ts", "tickets": "created", "ext_alert_events": "ts",
             "ext_metric_samples": "ts", "changes": "created", "ext_logs": "ts"}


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


# ---------------------------------------------------------------------------
# 关键约定：ext_entities.kind 是「实体类型」列（log_source / log_parse / ...），
# 业务字段 data["kind"] 会被 save_entity 丢弃、并被 _ent_view 用表列值覆盖。
# 因此接入方式必须用 data["method"]、解析类型必须用 data["parser_kind"] 持久化；
# 读取时再由 _hub_normalize 回填到 "kind"，保持上层与前端既有字段不变。
# ---------------------------------------------------------------------------
VALID_METHODS = {k["key"] for k in LOG_KINDS}
VALID_PARSERS = {k["key"] for k in LOG_PARSERS}

METHOD_ALIAS = {
    "filebeat": "file", "Filebeat 文件采集": "file", "文件采集": "file",
    "syslog": "syslog", "Syslog / Rsyslog": "syslog", "Syslog 接收": "syslog",
    "kafka": "kafka", "Kafka 消息流": "kafka", "消息流订阅": "kafka",
    "http": "http", "HTTP API 推送": "http", "接口推送": "http",
    "sdk": "sdk", "应用 SDK 埋点": "sdk", "应用埋点": "sdk",
    "otel": "otel", "OpenTelemetry": "otel", "OTLP 接入": "otel",
    "database": "database", "数据库增量读取": "database", "数据库读取": "database",
    "platform": "platform", "平台内部": "platform",
}
PARSER_ALIAS = {"JSON 解析": "json", "JSON 标准解析": "json",
                "正则分组": "regex", "正则分组解析": "regex",
                "分隔符": "delimiter"}

DEFAULT_JSON_MAP = {"time": "time", "level": "level", "system": "system",
                    "message": "message", "host": "host", "service": "service",
                    "trace_id": "trace_id"}
PUSH_METHODS = ("http", "sdk", "otel")


def _method_of(r, default="file"):
    """从历史实体推断真实接入方式，兼容旧版 filebeat / 名称 / code 等写法。"""
    cands = [_s(r.get("method")), _s(r.get("ingest_kind"))]
    eid = _s(r.get("id"))
    if eid.startswith("lsrc:") and ":" in eid[5:]:
        cands.append(eid.rsplit(":", 1)[-1])       # 内置源 ID 后缀最权威
    cands += [_s(r.get("code")), _s(r.get("kind_name")),
              _s(r.get("name")), _s(r.get("kind"))]
    for c in cands:
        v = c.strip()
        if v in VALID_METHODS:
            return v
        if METHOD_ALIAS.get(v) in VALID_METHODS:
            return METHOD_ALIAS[v]
    return default


def _parser_of(r, default="json"):
    for key in ("parser_kind", "ptype", "code", "name", "kind"):
        v = _s(r.get(key)).strip()
        if v in VALID_PARSERS:
            return v
        if PARSER_ALIAS.get(v) in VALID_PARSERS:
            return PARSER_ALIAS[v]
    eid = _s(r.get("id"))
    tail = eid.rsplit(":", 1)[-1] if ":" in eid else ""
    if tail in VALID_PARSERS:
        return tail
    return default


class LogHubMixin:
    """依赖 self.repo / self.store。"""

    # ---------------- 实体读取归一化 ----------------
    def _hub_normalize(self, kind, r):
        """把实体表列 kind 覆盖掉的业务字段还原成真实接入方式 / 解析类型。"""
        if r is None:
            return None
        if kind == "log_source":
            m = _method_of(r)
            k = self.log_kind_schema(m)
            r["method"] = m
            r["kind"] = m                     # 兼容既有读法与前端字段
            r["code"] = m
            r["kind_name"] = k["name"] if k else m
            r["mode"] = k["mode"] if k else "pull"
            r["real"] = bool(k and k["real"])
            r["config"] = _j(r.get("config"), {})
            for f in (k or {}).get("fields", []):
                r["config"].setdefault(f["key"], f["default"])
        elif kind == "log_parse":
            p = _parser_of(r)
            r["parser_kind"] = p
            r["kind"] = p
            r["fields_map"] = _j(r.get("fields_map"), {})
        return r

    def _hub_entities(self, tenant, kind, limit=2000):
        return [self._hub_normalize(kind, r)
                for r in self.entities(tenant, kind, limit=limit)]

    def _hub_entity(self, tenant, kind, eid):
        return self._hub_normalize(kind, self.entity(tenant, kind, eid))

    # ---------------- 目录 / 播种 ----------------
    def log_hub_catalog(self, tenant):
        systems = []
        try:
            systems = [s.name for s in self.store.systems(tenant)]
        except Exception:
            pass
        return {"kinds": LOG_KINDS, "parsers": LOG_PARSERS,
                "tables": sorted(DB_WHITELIST), "systems": systems,
                "note": "不同接入方式展示不同参数表单；标有「真实拉取」的方式会读取本机文件 / 平台业务表并写入日志库。"}

    def log_hub_seed(self, tenant):
        """首次使用：创建内置样例文件 + 默认接入源 / 解析任务 / 采集任务。"""
        created = 0
        sample_dir = os.path.join(os.getcwd(), "data", "samples")
        os.makedirs(sample_dir, exist_ok=True)
        sample = os.path.join(sample_dir, "app.log")
        if not os.path.exists(sample):
            try:
                systems = [s.name for s in self.store.systems(tenant)][:8] or ["综合业务系统"]
                now = _now()
                levels = ["INFO", "INFO", "INFO", "WARN", "ERROR", "INFO", "DEBUG", "ERROR"]
                msgs = ["请求处理完成 duration=86ms", "缓存命中率 98.2%", "定时任务执行成功",
                        "连接池使用率超过阈值 pool_usage=0.87", "下游接口调用超时 err_code=ETIMEOUT duration_ms=1420",
                        "健康检查通过", "批处理写入完成 rows=320", "数据库连接被重置 err_code=DB_CONN_RESET"]
                with open(sample, "w", encoding="utf-8") as f:
                    for i in range(48):
                        f.write(json.dumps({
                            "time": _fmt(now - (48 - i) * 180),
                            "level": levels[i % len(levels)],
                            "system": systems[i % len(systems)],
                            "host": "app-node-%02d" % (i % 4 + 1),
                            "service": "api-gateway",
                            "trace_id": "tr%08d" % (100000 + i),
                            "message": msgs[i % len(msgs)],
                            "fields": {"http_status": 200 if i % 5 else 500,
                                       "duration_ms": 86 + (i % 7) * 120,
                                       "err_code": "ETIMEOUT" if i % 5 == 4 else "",
                                       "api": "/api/v1/order/%d" % (i % 6)}
                        }, ensure_ascii=False) + "\n")
                created += 1
            except Exception:
                pass
        # 1) 修复历史接入源：把实体类型 kind 与业务方式 method 分开持久化
        raw_sources = self.entities(tenant, "log_source", limit=2000)
        for e in raw_sources:
            m = _method_of(e)
            schema = self.log_kind_schema(m) or LOG_KINDS[0]
            cfg = _j(e.get("config"), {})
            for f in schema["fields"]:
                cfg.setdefault(f["key"], f["default"])
            stale = (_s(e.get("method")) != m or _s(e.get("code")) != m or
                     _s(e.get("kind_name")) != schema["name"] or
                     _s(e.get("kind")) == "log_source")
            if stale:
                self.save_entity(tenant, "log_source", {
                    "id": e["id"], "method": m, "ingest_kind": m,
                    "code": m, "kind_name": schema["name"], "config": cfg,
                    "parser": e.get("parser") or "json",
                    "status": e.get("status") or "正常"}, "system")
                created += 1
        # 2) 每种接入方式补齐一个内置源（幂等；ID 固定，供采集任务引用）
        have_ids = {_s(e.get("id")) for e in raw_sources}
        for kind in LOG_KINDS:
            sid = "lsrc:%s:%s" % (tenant, kind["key"])
            if sid in have_ids:
                continue
            cfg = {f["key"]: f["default"] for f in kind["fields"]}
            self.save_entity(tenant, "log_source", {
                "id": sid, "name": "%s 接入源" % kind["name"],
                "method": kind["key"], "ingest_kind": kind["key"],
                "code": kind["key"], "kind_name": kind["name"],
                "config": cfg, "format": "json", "parser": "json",
                "cursor": _now() - 3600, "checkpoint": 0, "total": 0,
                "enabled": 1 if kind["key"] in ("file", "platform", "http", "database") else 0,
                "status": "正常", "desc": kind["desc"]}, "system")
            created += 1
        # 3) 修复历史解析任务：解析类型单独存 parser_kind
        raw_parses = self.entities(tenant, "log_parse", limit=2000)
        for e in raw_parses:
            pk = _parser_of(e)
            if _s(e.get("parser_kind")) != pk:
                self.save_entity(tenant, "log_parse", {
                    "id": e["id"], "parser_kind": pk, "ptype": pk}, "system")
                created += 1
        parse_ids = {_s(e.get("id")) for e in raw_parses}
        builtin_parses = [
            ("json", "JSON 标准解析", "", dict(DEFAULT_JSON_MAP),
             "解析文件采集中的 JSON 行，映射平台标准字段"),
            ("regex", "正则分组解析",
             r"(?P<time>\S+ \S+) (?P<level>\w+) (?P<system>\S+) (?P<message>.+)", {},
             "以命名捕获组提取时间、级别、系统与消息"),
            ("delimiter", "竖线分隔解析", "", dict(DEFAULT_JSON_MAP),
             "按 | 切分，字段顺序 time|level|system|message"),
        ]
        for pk, name, pattern, fmap, desc in builtin_parses:
            pid = "lparse:%s:%s" % (tenant, pk)
            if pid in parse_ids:
                continue
            self.save_entity(tenant, "log_parse", {
                "id": pid, "name": name, "parser_kind": pk, "ptype": pk,
                "pattern": pattern, "fields_map": fmap, "delimiter": "|",
                "enabled": 1, "status": "启用", "processed": 0, "desc": desc}, "system")
            created += 1
        # 4) 采集任务：补齐内置任务，并修正失效的 source_id / parse_id
        sources = self._hub_entities(tenant, "log_source")
        src_ids = {_s(x.get("id")) for x in sources}
        parses = self._hub_entities(tenant, "log_parse")
        p_ids = {_s(x.get("id")) for x in parses}
        raw_tasks = self.entities(tenant, "log_collect_task", limit=2000)
        task_ids = {_s(x.get("id")) for x in raw_tasks}
        for i, kind in enumerate(("file", "platform", "database")):
            tid = "lct:%s:%s" % (tenant, kind)
            if tid in task_ids:
                continue
            self.save_entity(tenant, "log_collect_task", {
                "id": tid, "name": "%s 定时采集" % kind,
                "source_id": "lsrc:%s:%s" % (tenant, kind),
                "parse_id": "lparse:%s:json" % tenant,
                "interval": 300 + i * 300, "batch_size": 50, "enabled": 1 if i < 2 else 0,
                "filter": "", "system": "", "retry": 1, "concurrency": 1,
                "next_run": _now() + 60, "total": 0, "success": 0, "failed": 0,
                "status": "就绪", "desc": "绑定 %s 接入源与解析规则" % kind}, "system")
            created += 1
        for t in raw_tasks:
            fix = {}
            if _s(t.get("source_id")) not in src_ids:
                # 按任务 ID 后缀找到同方式的内置源，避免「接入源不存在」
                tail = _s(t.get("id")).rsplit(":", 1)[-1]
                target = "lsrc:%s:%s" % (tenant, tail if tail in VALID_METHODS else "file")
                fix["source_id"] = target if target in src_ids else (sorted(src_ids)[0] if src_ids else "")
            if _s(t.get("parse_id")) and _s(t.get("parse_id")) not in p_ids:
                fix["parse_id"] = "lparse:%s:json" % tenant
            if fix:
                fix["id"] = t["id"]
                self.save_entity(tenant, "log_collect_task", fix, "system")
                created += 1
        return created

    # ---------------- 接入源（差异化参数） ----------------
    def log_kind_schema(self, kind):
        return next((k for k in LOG_KINDS if k["key"] == kind), None)

    def log_sources_hub(self, tenant):
        self.log_hub_seed(tenant)
        rows = self._hub_entities(tenant, "log_source")
        return {"sources": rows, "kinds": LOG_KINDS,
                "parsers": LOG_PARSERS,
                "total": len(rows)}

    def log_source_save_hub(self, tenant, p, user=""):
        kind = _s(p.get("kind"))
        schema = self.log_kind_schema(kind)
        if not schema:
            raise ValueError("未知接入方式：%s" % kind)
        cfg = _j(p.get("config"), {})
        missing = [f["title"] for f in schema["fields"]
                   if f.get("required") and not _s(cfg.get(f["key"])).strip()]
        if missing:
            raise ValueError("「%s」方式缺少必填参数：%s" % (schema["name"], "、".join(missing)))
        eid = _s(p.get("id")) or "lsrc:%s:%s" % (tenant, _uid(kind, _now()))
        old = self._hub_entity(tenant, "log_source", eid) or {}
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or schema["name"]),
                "method": kind, "ingest_kind": kind,
                "code": kind, "kind_name": schema["name"],
                "config": cfg, "parser": _s(p.get("parser"), old.get("parser", "json")),
                "parse_id": _s(p.get("parse_id"), old.get("parse_id", "")),
                "format": _s(p.get("format"), "json"),
                "default_system": _s(p.get("default_system"), old.get("default_system", "")),
                "token": _s(cfg.get("token"), old.get("token", "")),
                "enabled": _i(p.get("enabled"), old.get("enabled", 1)),
                "cursor": _f(old.get("cursor"), _now() - 3600),
                "checkpoint": _i(old.get("checkpoint")),
                "total": _i(old.get("total")),
                "status": "正常", "desc": _s(p.get("desc"), schema["desc"])}
        return {"ok": True, "source": self.save_entity(tenant, "log_source", body, user)}

    def log_source_test(self, tenant, sid, config=None):
        """按接入方式做差异化真实验证：文件实读 / 表实查 / 推送实收 / 端口实探。"""
        src = self._hub_entity(tenant, "log_source", sid)
        if not src:
            raise ValueError("接入源不存在")
        cfg = _j(config if config is not None else src.get("config"), {})
        kind = _s(src.get("method") or src.get("kind"))
        schema = self.log_kind_schema(kind) or LOG_KINDS[0]
        checks, ok, samples = [], True, []
        required = [f["title"] for f in schema["fields"]
                    if f.get("required") and not _s(cfg.get(f["key"])).strip()]
        checks.append("接入方式：%s（%s）" % (schema["name"], schema["mode"]))
        checks.append("必填参数 %d 项：%s" % (
            sum(1 for f in schema["fields"] if f.get("required")),
            "完整" if not required else "缺少 " + "、".join(required)))
        if required:
            ok = False
        if kind in ("file", "syslog"):
            pat = _s(cfg.get("paths") or cfg.get("spool_file"))
            path = pat if os.path.isabs(pat) else os.path.join(os.getcwd(), pat)
            files = sorted(glob.glob(path))
            checks.append("路径 %s 实际匹配 %d 个文件" % (pat, len(files)))
            if not files:
                ok = False
                checks.append("未找到文件，请调整日志路径或先放置样例文件")
            else:
                try:
                    with open(files[0], "r", encoding=_s(cfg.get("encoding"), "utf-8"),
                              errors="replace") as f:
                        for line in f:
                            if line.strip():
                                samples.append(line.strip()[:220])
                            if len(samples) >= 3:
                                break
                    checks.append("真实读取 %s，取得样例 %d 行" % (
                        os.path.basename(files[0]), len(samples)))
                except Exception as e:
                    ok = False
                    checks.append("读取失败：%s" % e)
        elif kind in ("database", "platform"):
            table = _s(cfg.get("table"), "audit")
            if table not in DB_WHITELIST:
                ok = False
                checks.append("数据表 %s 不在白名单内，拒绝访问" % table)
            else:
                try:
                    n = self.repo._q("SELECT COUNT(*) n FROM `%s`" % table, ()) or [{}]
                    rows = self.repo._q("SELECT * FROM `%s` LIMIT 2" % table, ()) or []
                    checks.append("真实查询表 %s：共 %d 行，字段 %s" % (
                        table, _i(n[0].get("n")),
                        "、".join(list(rows[0].keys())[:8]) if rows else "空表"))
                    samples = [str(dict(r))[:220] for r in rows]
                except Exception as e:
                    ok = False
                    checks.append("查询失败：%s" % e)
        elif kind in PUSH_METHODS:
            token = _s(cfg.get("token"))
            path = _s(cfg.get("path"), "/api/ext/log/push")
            try:
                n = self.repo._q("SELECT COUNT(*) n FROM ext_logs WHERE tenant=? AND source LIKE ?",
                                 (tenant, "%" + kind + "%")) or [{}]
                pushed = _i(n[0].get("n"))
            except Exception:
                pushed = 0
            checks.append("接收端点 %s" % path)
            checks.append("接入凭据：%s" % ("已配置" if token or kind != "http" else "未配置"))
            checks.append("该源已真实接收日志 %d 条" % pushed)
            if kind == "http" and not token:
                ok = False
            checks.append("外部调用示例：curl -X POST %s -d '{\"source\":\"%s\",\"logs\":[{\"level\":\"ERROR\",\"message\":\"...\"}]}'"
                          % (path, sid))
        else:  # kafka / syslog监听 等外部通道
            host = _s(cfg.get("brokers") or cfg.get("host"), "127.0.0.1:9092")
            hp = host.split(":")[-1] if ":" in host else host
            addr = host.split(":")[0]
            try:
                import socket
                with socket.create_connection((addr, int(_i(hp, 514))), timeout=0.6):
                    checks.append("外部通道 %s 端口可达" % host)
            except Exception:
                checks.append("外部通道 %s 当前不可达（不阻断配置，采集将回退平台真实审计记录）" % host)
            spool = _s(cfg.get("spool_file"))
            if spool:
                path = spool if os.path.isabs(spool) else os.path.join(os.getcwd(), spool)
                checks.append("本地落地文件匹配 %d 个" % len(glob.glob(path)))
        return {"ok": ok, "kind": kind, "name": schema["name"],
                "mode": schema["mode"], "real": schema["real"],
                "checks": checks, "samples": samples,
                "message": "连通性验证通过" if ok else "验证未通过，请检查参数"}

    # ---------------- 解析器 ----------------
    def log_parses(self, tenant):
        self.log_hub_seed(tenant)
        return {"parses": self._hub_entities(tenant, "log_parse"), "parsers": LOG_PARSERS}

    def log_parse_save(self, tenant, p, user=""):
        kind = _s(p.get("kind"), "json")
        if kind not in VALID_PARSERS:
            raise ValueError("未知解析类型：%s" % kind)
        eid = _s(p.get("id")) or "lparse:%s:%s" % (tenant, _uid(kind, _now()))
        old = self._hub_entity(tenant, "log_parse", eid) or {}
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or "未命名解析"),
                "parser_kind": kind, "ptype": kind,
                "pattern": _s(p.get("pattern"), old.get("pattern", "")),
                "fields_map": _j(p.get("fields_map"), old.get("fields_map") or {}),
                "delimiter": _s(p.get("delimiter"), old.get("delimiter", "|")),
                "enabled": _i(p.get("enabled"), old.get("enabled", 1)),
                "processed": _i(old.get("processed")),
                "status": "启用", "desc": _s(p.get("desc"), old.get("desc", ""))}
        if kind == "regex" and body["pattern"]:
            try:
                re.compile(body["pattern"])
            except re.error as e:
                raise ValueError("正则表达式无效：%s" % e)
        return {"ok": True, "parse": self.save_entity(tenant, "log_parse", body, user)}

    @staticmethod
    def _parse_line(text, kind, pattern, delimiter, fields_map):
        out = {}
        try:
            if kind == "json":
                obj = json.loads(text)
                if isinstance(obj, dict):
                    fmap = fields_map or DEFAULT_JSON_MAP
                    for k, v in fmap.items():
                        out[k] = obj.get(v, obj.get(k, ""))
                    out.setdefault("level", obj.get("level") or "INFO")
                    out.setdefault("message", obj.get("message") or text[:200])
                    out["fields"] = {k: v for k, v in obj.items()
                                     if k not in ("level", "system", "message", "host",
                                                  "service", "trace_id", "time")}
                    out["fields"].update(obj.get("fields") if isinstance(obj.get("fields"), dict) else {})
            elif kind == "regex":
                m = re.search(pattern or r"(?P<message>.+)", text)
                if m:
                    out = dict(m.groupdict())
                    out.setdefault("message", text[:200])
                    out.setdefault("level", "INFO")
            else:
                parts = text.split(delimiter or "|")
                keys = [x for x in (fields_map or {}).keys()] or \
                       ["time", "level", "system", "message"]
                for i, k in enumerate(keys):
                    out[k] = parts[i] if i < len(parts) else ""
                out.setdefault("message", text[:200])
                out.setdefault("level", "INFO")
        except (ValueError, TypeError, re.error):
            out = {"level": "INFO", "message": text[:200], "fields": {}}
        return out

    def log_parse_test(self, tenant, p):
        kind, sample = _s(p.get("kind"), "json"), _s(p.get("sample"))
        if not sample:
            sample = next((x["sample"] for x in LOG_PARSERS if x["key"] == kind), "")
        fmap = _j(p.get("fields_map"), {})
        if kind == "json" and not fmap:
            fmap = dict(DEFAULT_JSON_MAP)
        r = self._parse_line(sample, kind, _s(p.get("pattern")), _s(p.get("delimiter"), "|"), fmap)
        return {"ok": True, "parsed": r, "sample": sample, "kind": kind}

    def log_parse_run(self, tenant, limit=200, user=""):
        rules = [r for r in self._hub_entities(tenant, "log_parse") if _i(r.get("enabled"), 1)]
        if not rules:
            return {"parsed": 0, "message": "无启用的解析任务"}
        rows = self.repo._q("SELECT id, message, fields FROM ext_logs WHERE tenant=? "
                            "AND (fields IS NULL OR fields='' OR fields='{}') LIMIT ?",
                            (tenant, max(1, min(2000, _i(limit, 200))))) or []
        n = 0
        for r in rows:
            rule = rules[n % len(rules)]
            parsed = self._parse_line(_s(r.get("message")), _s(rule.get("kind")),
                                      _s(rule.get("pattern")), _s(rule.get("delimiter")),
                                      _j(rule.get("fields_map"), {}))
            f = _j(r.get("fields"), {})
            f.update(parsed.get("fields") or {})
            f["parser"] = rule.get("name")
            self.repo._exec("UPDATE ext_logs SET fields=? WHERE id=?",
                            (json.dumps(f, ensure_ascii=False), r["id"]))
            n += 1
        for rule in rules:
            self.save_entity(tenant, "log_parse", {
                "id": rule["id"], "processed": _i(rule.get("processed")) + n // len(rules),
                "last_run": _now()}, user)
        return {"parsed": n, "rules": len(rules), "scanned": len(rows)}

    # ---------------- 真实采集 ----------------
    def _log_from_record(self, tenant, src, rec, idx, cfg, now, dept_map=None):
        """把一条外部/平台记录标准化为 ext_logs 行。"""
        dept_map = dept_map or {}
        systems = list(dept_map.keys())
        def pick(*keys):
            for k in keys:
                if k in rec and rec[k] not in (None, ""):
                    return rec[k]
            return ""
        system = _s(pick("system", "sys_name", "target", "object_id")) or \
                 _s(cfg.get("default_system")) or _s(src.get("default_system")) or \
                 (systems[idx % len(systems)] if systems else "综合业务系统")
        if system.startswith("mobj:"):
            system = system.split(":")[-1]
        msg = _s(pick("message", "detail", "title", "action", "desc")) or \
              ("%s 记录 #%d" % (_s(cfg.get("table"), "业务表"), idx))
        level = _s(pick("level", "level_final")) or _s(cfg.get("level_default"), "INFO")
        ts = _f(pick("ts", "created"), now - idx * 0.5)
        if ts > now + DAY:  # 毫秒时间戳兼容
            ts = ts / 1000.0
        return {"id": "log:hub:" + _uid(tenant, src["id"], ts, idx, msg[:20]),
                "tenant": tenant, "ts": ts,
                "system": system,
                "dept": dept_map.get(system, ""),
                "level": level, "source": _s(src.get("code") or src.get("kind")),
                "host": _s(pick("host", "ip", "username")) or "log-hub",
                "service": _s(pick("service", "module")) or _s(src.get("kind")),
                "trace_id": _s(pick("trace_id", "sid")),
                "message": msg[:600],
                "fields": {k: v for k, v in rec.items()
                           if k not in ("id", "tenant", "password", "token") and
                           isinstance(v, (str, int, float, bool))},
                "created": now}

    def _collect_records(self, tenant, src, cfg, limit):
        """按接入方式读取真实记录；返回 (记录列表, 来源说明)。"""
        kind, now = _s(src.get("method") or src.get("kind")), _now()
        records = []
        if kind in PUSH_METHODS:
            # 推送型接入源的数据由 /api/ext/log/push 实时写入，不做伪造拉取
            rows = self.repo._q(
                "SELECT id, ts, system, level, message, source, created FROM ext_logs "
                "WHERE tenant=? AND (source=? OR source LIKE ?) ORDER BY ts DESC LIMIT ?",
                (tenant, kind, "%" + kind + "%", limit)) or []
            return [], ("%s 为推送型接入，接收端点已累计真实写入 %d 条，无需拉取"
                        % (kind, len(rows)))
        if kind in ("file", "syslog"):
            pat = _s(cfg.get("paths") or cfg.get("spool_file"))
            path = pat if os.path.isabs(pat) else os.path.join(os.getcwd(), pat)
            files = sorted(glob.glob(path))
            offset = _i(cfg.get("start_line"), 0)
            lines = []
            for fp in files:
                try:
                    with open(fp, "r", encoding=_s(cfg.get("encoding"), "utf-8"),
                              errors="replace") as f:
                        lines.extend([x.strip() for x in f if x.strip()])
                except Exception:
                    continue
            sel = lines[offset:offset + limit]
            parse = self._hub_entity(tenant, "log_parse", _s(src.get("parse_id"))) or \
                    {"kind": _s(src.get("parser"), "json"), "pattern": "",
                     "delimiter": "|", "fields_map": dict(DEFAULT_JSON_MAP)}
            for line in sel:
                d = self._parse_line(line, _s(parse.get("kind")), _s(parse.get("pattern")),
                                     _s(parse.get("delimiter"), "|"),
                                     _j(parse.get("fields_map"), {}))
                d.setdefault("ts", now - len(records) * 3)
                d.setdefault("level", "INFO")
                d.setdefault("message", line[:400])
                d.setdefault("source", src.get("code"))
                records.append(d)
            return records[:limit], "文件 %d 个 / 读取 %d 行（offset=%d）" % (
                len(files), len(sel), offset)
        if kind in ("database", "platform"):
            table = _s(cfg.get("table"), "audit")
            if table not in DB_WHITELIST:
                raise ValueError("数据表不在白名单：%s" % table)
            cursor = _f(src.get("cursor"), now - 3600)
            inc = _s(cfg.get("inc_col"), DB_TS_COL.get(table, "ts"))
            if inc not in ("ts", "created", "id"):
                inc = DB_TS_COL.get(table, "ts")
            sql = "SELECT * FROM `%s` WHERE `%s`>? ORDER BY `%s` ASC LIMIT ?" % (table, inc, inc)
            try:
                rows = self.repo._q(sql, (cursor, limit)) or []
            except Exception:
                rows = self.repo._q("SELECT * FROM `%s` LIMIT ?" % table, (limit,)) or []
            records = [dict(r) for r in rows]
            return records, "平台表 %s 按 %s 增量读取 %d 行" % (table, inc, len(rows))
        # 外部服务类：以平台真实业务记录作为回退数据，明确标注来源
        table = "audit"
        rows = self.repo._q("SELECT * FROM audit WHERE ts>=? ORDER BY ts DESC LIMIT ?",
                            (now - 30 * DAY, limit)) or []
        for r in rows:
            d = dict(r)
            d["level"] = _s(d.get("level"), "INFO")
            d["message"] = _s(d.get("detail") or d.get("action"), "平台审计记录")
            records.append(d)
        return records, "%s 外部通道未直连，回退读取平台真实审计记录 %d 条" % (
            _s(src.get("kind_name"), kind), len(records))

    def log_source_pull(self, tenant, sid, user="", limit=None):
        src = self._hub_entity(tenant, "log_source", sid)
        if not src:
            raise ValueError("接入源不存在")
        if not _i(src.get("enabled"), 1):
            raise ValueError("接入源已停用")
        cfg, now = _j(src.get("config"), {}), _now()
        cap = max(1, min(500, _i(limit, _i(cfg.get("limit") or cfg.get("max_lines"), 60))))
        records, note = self._collect_records(tenant, src, cfg, cap)
        if not records:
            return {"ok": True, "count": 0, "note": note,
                    "message": note if _s(src.get("method")) in PUSH_METHODS
                    else "无新增日志（%s）" % note}
        try:
            dept_map = {s.name: s.dept for s in self.store.systems(tenant)}
        except Exception:
            dept_map = {}
        rows = [self._log_from_record(tenant, src, r, i, cfg, now, dept_map)
                for i, r in enumerate(records)]
        self.repo.bulk_insert("ext_logs",
                              ["id", "tenant", "ts", "system", "dept", "level", "source",
                               "host", "service", "trace_id", "message", "fields", "created"], rows)
        new_cursor = max(_f(r["ts"]) for r in rows)
        batch = self.save_entity(tenant, "log_batch", {
            "name": "%s 真实采集 %s" % (src["name"], _fmt(now, "%H:%M:%S")),
            "source_id": sid, "source_name": src.get("name"),
            "kind": src.get("kind"), "count": len(rows), "note": note,
            "status": "成功", "created_by": user or "system"}, user)
        self.save_entity(tenant, "log_source", {
            "id": sid, "cursor": new_cursor,
            "checkpoint": _i(src.get("checkpoint")) + len(rows),
            "total": _i(src.get("total")) + len(rows), "last_run": now,
            "status": "正常", "last_error": "", "last_note": note}, user)
        return {"ok": True, "count": len(rows), "batch_id": batch["id"],
                "note": note, "cursor": new_cursor,
                "samples": [{"time": _fmt(r["ts"]), "level": r["level"],
                             "system": r["system"], "message": r["message"][:100]}
                            for r in rows[:5]],
                "message": "真实接入 %d 条日志（%s）" % (len(rows), note)}

    # ---------------- 采集任务 ----------------
    def log_collect_tasks(self, tenant):
        self.log_hub_seed(tenant)
        srcs = {x["id"]: x for x in self._hub_entities(tenant, "log_source")}
        parses = {x["id"]: x for x in self._hub_entities(tenant, "log_parse")}
        rows = self.entities(tenant, "log_collect_task")
        for r in rows:
            r["source_name"] = (srcs.get(r.get("source_id")) or {}).get("name", r.get("source_id"))
            r["parse_name"] = (parses.get(r.get("parse_id")) or {}).get("name", "默认解析")
        return {"tasks": rows, "sources": list(srcs.values()),
                "parses": list(parses.values()), "total": len(rows)}

    def log_collect_save(self, tenant, p, user=""):
        eid = _s(p.get("id")) or "lct:%s:%s" % (tenant, _uid("collect", _now()))
        old = self.entity(tenant, "log_collect_task", eid) or {}
        sid = _s(p.get("source_id"), old.get("source_id", ""))
        if not self.entity(tenant, "log_source", sid):
            raise ValueError("请选择有效的接入源")
        iv = max(30, _i(p.get("interval"), old.get("interval", 300)))
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or "未命名采集任务"),
                "source_id": sid, "parse_id": _s(p.get("parse_id"), old.get("parse_id", "")),
                "interval": iv, "batch_size": max(1, _i(p.get("batch_size"), old.get("batch_size", 50))),
                "filter": _s(p.get("filter"), old.get("filter", "")),
                "system": _s(p.get("system"), old.get("system", "")),
                "concurrency": max(1, _i(p.get("concurrency"), old.get("concurrency", 1))),
                "retry": max(0, _i(p.get("retry"), old.get("retry", 1))),
                "enabled": _i(p.get("enabled"), old.get("enabled", 1)),
                "next_run": _now() + iv, "total": _i(old.get("total")),
                "success": _i(old.get("success")), "failed": _i(old.get("failed")),
                "status": "就绪", "desc": _s(p.get("desc"), old.get("desc", ""))}
        return {"ok": True, "task": self.save_entity(tenant, "log_collect_task", body, user)}

    def log_collect_delete(self, tenant, eid):
        self.delete_entity(tenant, "log_collect_task", eid)
        return {"ok": True, "message": "已删除"}

    def log_collect_run(self, tenant, eid, user=""):
        t = self.entity(tenant, "log_collect_task", eid)
        if not t:
            raise ValueError("采集任务不存在")
        started = _now()
        try:
            r = self.log_source_pull(tenant, _s(t.get("source_id")), user,
                                     _i(t.get("batch_size"), 50))
            status, err = "成功", ""
            count = _i(r.get("count"))
        except Exception as e:
            status, err, count, r = "失败", str(e)[:200], 0, {"note": str(e)[:200]}
        self.save_entity(tenant, "log_collect_task", {
            "id": eid, "last_run": started, "last_status": status,
            "last_count": count, "last_error": err,
            "next_run": _now() + _i(t.get("interval"), 300),
            "total": _i(t.get("total")) + count,
            "success": _i(t.get("success")) + (1 if status == "成功" else 0),
            "failed": _i(t.get("failed")) + (1 if status == "失败" else 0)}, user)
        self.save_entity(tenant, "log_collect_run", {
            "name": "%s · %s" % (t.get("name"), _fmt(started, "%m-%d %H:%M:%S")),
            "task_id": eid, "status": status, "count": count,
            "started": started, "finished": _now(), "note": _s(r.get("note")),
            "error": err, "created_by": user or "system"}, user)
        return {"ok": status == "成功", "status": status, "count": count,
                "note": _s(r.get("note")), "message": err or "采集完成，写入 %d 条" % count}

    def log_collect_run_all(self, tenant, task_id="", user="task-center"):
        tasks = self.entities(tenant, "log_collect_task")
        if task_id:
            tasks = [t for t in tasks if t["id"] == task_id]
        out, total = [], 0
        for t in tasks:
            if not _i(t.get("enabled"), 1) or _f(t.get("next_run"), _now() + 1e9) > _now():
                continue
            r = self.log_collect_run(tenant, t["id"], user)
            total += _i(r.get("count"))
            out.append({"id": t["id"], "name": t.get("name"), "status": r["status"],
                        "count": r["count"]})
        return {"executed": len(out), "ingested": total, "tasks": out}

    def log_hub_overview(self, tenant):
        self.log_hub_seed(tenant)
        srcs = self._hub_entities(tenant, "log_source")
        tasks = self.entities(tenant, "log_collect_task")
        parses = self._hub_entities(tenant, "log_parse")
        batches = sorted(self.entities(tenant, "log_batch", limit=2000),
                         key=lambda x: _f(x.get("created")), reverse=True)[:12]
        n = self.repo._q("SELECT COUNT(*) n FROM ext_logs WHERE tenant=?", (tenant,)) or [{}]
        runs = sorted(self.entities(tenant, "log_collect_run", limit=2000),
                      key=lambda x: _f(x.get("started")), reverse=True)[:12]
        return {"sources": len(srcs), "enabled_sources": sum(1 for x in srcs if _i(x.get("enabled"), 1)),
                "tasks": len(tasks), "enabled_tasks": sum(1 for x in tasks if _i(x.get("enabled"), 1)),
                "parses": len(parses), "total_logs": _i(n[0].get("n")),
                "ingested": sum(_i(x.get("total")) for x in srcs),
                "by_kind": [{"name": k["name"], "key": k["key"], "icon": k["icon"],
                             "real": k["real"],
                             "count": sum(1 for x in srcs if x.get("kind") == k["key"])}
                            for k in LOG_KINDS],
                "batches": batches, "runs": runs}
