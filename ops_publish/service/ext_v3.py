# -*- coding: utf-8 -*-
"""平台 V3 能力层：接入调度 / 告警 360 / 全局检索 / API 文档。

与 V2 的关系：
  V2 解决「能配置、能手工推送、能检索」，V3 解决「能自动运行、能处置、能找到」。
  V3 不新增数据表，全部复用 V2 的真实数据表与通用实体表 ext_entities：
    ext_alert_events / ext_logs / ext_metric_samples 为真实业务数据；
    ingest_run / alert_state / alert_action 为运行与处置轨迹。
以 Mixin 方式混入 PlatformService，路由统一挂 /api/ext/v3/*。
"""
import json
import math
import re
import time
import urllib.error
import urllib.request

from service.ext_core import _fmt, _now
from service.ext_v2 import (_v2_id, _num, _clamp, QUERY_TEMPLATES,
                            V2_KINDS, V2_KIND_NAMES)

SCHEDULE_MIN = 60          # 后台 tick 有效粒度为 60s，故最小间隔 60s
SCHEDULE_MAX = 86400
PULL_TIMEOUT = 2           # 真实源拉取超时，失败立即降级为内置仿真源

ALERT_STATUS = {
    "new": "待处理", "ack": "已认领", "assigned": "已指派",
    "resolved": "已恢复", "closed": "已关闭", "silenced": "已静默",
}

# 轻量根因启发式：不调用大模型，保证详情页毫秒级响应
RCA_RULES = [
    (("超时", "timeout", "ETIMEOUT", "时延", "latency"),
     "下游依赖响应变慢或连接池耗尽", "检查依赖服务 P95 时延、连接池与线程池队列，必要时扩容或熔断"),
    (("成功率", "失败率", "5xx", "HTTP 500", "error_rate"),
     "接口异常或上游流量突增导致错误率抬升", "对照发布记录与错误日志，核对限流阈值与实例健康状态"),
    (("磁盘", "disk", "内存", "memory", "CPU"),
     "资源水位触顶", "核查主机资源趋势与近期变更，清理或扩容后观察 30 分钟"),
    (("连接", "conn", "数据库", "jdbc", "DB"),
     "数据库连接或网络链路异常", "检查连接池使用率、慢 SQL 与网络丢包"),
    (("同步", "延迟", "lag", "kafka", "积压"),
     "数据链路消费滞后", "检查消费组 lag、分区数与下游写入速率"),
]

V3_TERMS = [
    ("SLI", "服务质量指标，衡量用户实际体验的可量化信号"),
    ("SLO", "服务质量目标，SLI 在统计窗口内应达成的目标值"),
    ("错误预算", "允许不可用的额度，等于 1 − SLO，用于平衡稳定性与迭代速度"),
    ("MTTR", "平均恢复时长，从告警触发到服务恢复的平均耗时"),
    ("告警收敛", "把同源告警合并为簇，降低噪声与重复派单"),
    ("告警静默", "在维护窗口内按系统/部门/级别抑制告警求值"),
    ("根因分析", "结合拓扑、日志、指标与变更记录推断故障源头"),
    ("降采样", "在长时窗趋势中按粒度聚合采样点，避免图表过载"),
    ("错误码", "结构化日志中的 err_code 字段，可用于精确检索与规则匹配"),
    ("接入令牌", "外部系统推送数据时用于鉴权的 token，随接入配置生成"),
    ("调度间隔", "接入配置按周期真实拉取数据的时间间隔，最小 60 秒"),
    ("仿真降级", "真实源不可达时改用内置仿真数据，并在运行历史中标注"),
    ("数据归档", "历史告警/日志/指标移入归档层，查询侧逻辑层屏蔽"),
    ("健康度", "由可用性、告警压力与处置效率加权得到的综合评分"),
    ("CMDB", "配置管理数据库，维护系统、实例与依赖拓扑"),
    ("工单流转", "待处理→处理中→已恢复→已关闭的受控状态机"),
]

# 平台接口清单（帮助中心与 API 文档中心的数据源）
API_DOCS = [
    {"group": "认证与会话", "desc": "所有业务接口均基于 Cookie 会话 sid", "items": [
        {"method": "POST", "path": "/api/login", "desc": "账号登录，建立 sid 会话",
         "auth": "无需登录", "params": "username, password",
         "example": {"username": "admin", "password": "Admin@123"}},
        {"method": "GET", "path": "/api/me", "desc": "当前用户、租户、菜单、权限点 caps",
         "auth": "已登录", "params": "—", "example": None},
        {"method": "POST", "path": "/api/logout", "desc": "退出登录",
         "auth": "已登录", "params": "—", "example": None},
    ]},
    {"group": "视图与门户", "desc": "统一 TableView / frame 契约", "items": [
        {"method": "GET", "path": "/api/view?module=alert&sub=list", "desc": "按菜单取视图定义",
         "auth": "已登录", "params": "module, sub", "example": None},
        {"method": "GET", "path": "/api/health", "desc": "服务存活探针",
         "auth": "无需登录", "params": "—", "example": None},
        {"method": "GET", "path": "/api/export?kind=alert&fmt=csv", "desc": "统一导出告警/日志/指标",
         "auth": "ext:read", "params": "kind=alert|log|metric, fmt=csv|json, hours, level, system",
         "example": None},
    ]},
    {"group": "V2 数据接入", "desc": "按接入方式动态参数与真实入库", "items": [
        {"method": "GET", "path": "/api/ext/v2/ingest/catalog?kind=metric",
         "desc": "接入方式目录及专属参数 schema", "auth": "ext:read",
         "params": "kind=alert|log|metric", "example": None},
        {"method": "GET", "path": "/api/ext/v2/ingest/configs", "desc": "已保存的接入配置",
         "auth": "ext:read", "params": "kind（可选）", "example": None},
        {"method": "POST", "path": "/api/ext/v2/ingest/save", "desc": "保存/更新接入配置",
         "auth": "ext:admin", "params": "kind, method, name, config{}, enabled",
         "example": {"kind": "metric", "method": "http_api", "name": "交易指标接入",
                     "config": {"token": "m-token", "path": "/api/ext/v2/ingest/push"}}},
        {"method": "POST", "path": "/api/ext/v2/ingest/test", "desc": "按 schema 校验参数",
         "auth": "ext:admin", "params": "kind, method, config{}", "example": None},
        {"method": "POST", "path": "/api/ext/v2/ingest/push",
         "desc": "真实数据入库（支持外部令牌无会话推送）", "auth": "会话 或 config_id+token",
         "params": "config_id, rows[] 或 demo=1, token",
         "example": {"config_id": "ing-xxx", "demo": 1}},
        {"method": "POST", "path": "/api/ext/v2/ingest/delete", "desc": "删除接入配置",
         "auth": "ext:admin", "params": "id", "example": None},
    ]},
    {"group": "V2 检索与规则", "desc": "ELK 风格检索、灵活日志告警规则、指标趋势", "items": [
        {"method": "GET", "path": "/api/ext/v2/log/search?q=level:ERROR",
         "desc": "结构化/原始双模式日志检索，返回 facets 与高亮",
         "auth": "ext:read", "params": "q, mode, hours, conditions[], limit, page",
         "example": None},
        {"method": "POST", "path": "/api/ext/v2/log/saved/save", "desc": "保存常用查询",
         "auth": "ext:admin", "params": "name, q, mode", "example": None},
        {"method": "GET", "path": "/api/ext/v2/log/rules", "desc": "规则列表与字段/运算符元数据",
         "auth": "ext:read", "params": "—", "example": None},
        {"method": "POST", "path": "/api/ext/v2/log/rules/save", "desc": "保存灵活日志告警规则",
         "auth": "ext:admin", "params": "name, conditions[], logic, window_min, threshold, group_by, level, cooldown_min",
         "example": {"name": "超时突增", "conditions": [{"field": "err_code", "op": "eq", "value": "ETIMEOUT"}],
                     "logic": "all", "window_min": 60, "threshold": 3, "level": "严重"}},
        {"method": "POST", "path": "/api/ext/v2/log/rules/eval", "desc": "对近 N 小时日志手工求值",
         "auth": "ext:admin", "params": "hours", "example": {"hours": 1}},
        {"method": "GET", "path": "/api/ext/v2/metric/series?hours=24",
         "desc": "多序列指标趋势与采样点", "auth": "ext:read",
         "params": "hours, object, metric, limit_series, granularity", "example": None},
    ]},
    {"group": "V3 接入调度", "desc": "周期真实接入、运行历史与成功率", "items": [
        {"method": "GET", "path": "/api/ext/v3/ingest/monitor", "desc": "接入运行监控总览",
         "auth": "ext:read", "params": "hours（默认 24）", "example": None},
        {"method": "GET", "path": "/api/ext/v3/ingest/runs", "desc": "运行历史（可过滤）",
         "auth": "ext:read", "params": "config_id, status, trigger, limit, page", "example": None},
        {"method": "POST", "path": "/api/ext/v3/ingest/schedule", "desc": "设置调度开关与间隔",
         "auth": "ext:admin", "params": "id, enabled, interval",
         "example": {"id": "ing-xxx", "enabled": 1, "interval": 300}},
        {"method": "POST", "path": "/api/ext/v3/ingest/run", "desc": "立即执行一次真实接入",
         "auth": "ext:admin", "params": "id, source=real|sim",
         "example": {"id": "ing-xxx"}},
        {"method": "POST", "path": "/api/ext/v3/ingest/toggle", "desc": "启用/停用接入配置",
         "auth": "ext:admin", "params": "id, enabled", "example": {"id": "ing-xxx", "enabled": 0}},
        {"method": "POST", "path": "/api/ext/v3/ingest/tick", "desc": "立即检查并执行到期调度",
         "auth": "ext:admin", "params": "force=1 时忽略到期时间，执行全部启用配置",
         "example": {"force": 1}},
    ]},
    {"group": "V3 告警处置", "desc": "告警 360 详情与处置闭环", "items": [
        {"method": "GET", "path": "/api/ext/v3/alert/list?hours=24", "desc": "告警列表含处置状态",
         "auth": "ext:read", "params": "hours, level, system, status, q", "example": None},
        {"method": "GET", "path": "/api/ext/v3/alert/detail?id=xxx", "desc": "告警 360 聚合详情",
         "auth": "ext:read", "params": "id", "example": None},
        {"method": "POST", "path": "/api/ext/v3/alert/action", "desc": "认领/指派/恢复/关闭/静默/转工单",
         "auth": "ext:admin", "params": "id, action, assignee, minutes, note",
         "example": {"id": "ale-xxx", "action": "claim", "note": "我已接手"}},
    ]},
    {"group": "V3 检索与文档", "desc": "跨模块命令面板与接口清单", "items": [
        {"method": "GET", "path": "/api/ext/v3/search?q=超时", "desc": "聚合菜单/系统/指标/术语/查询模板",
         "auth": "ext:read", "params": "q", "example": None},
        {"method": "GET", "path": "/api/ext/v3/api-docs", "desc": "平台接口清单与 curl 示例",
         "auth": "ext:read", "params": "—", "example": None},
        {"method": "GET", "path": "/api/ext/v3/overview", "desc": "V3 能力统计",
         "auth": "ext:read", "params": "—", "example": None},
    ]},
]


def _v3_json(v, d=None):
    if isinstance(v, dict):
        return v
    if isinstance(v, str):
        try:
            r = json.loads(v)
            return r if isinstance(r, dict) else (d if d is not None else {})
        except (ValueError, TypeError):
            pass
    return d if d is not None else {}


def _v3_url(cfg):
    """从差异化参数中挑出可作为真实拉取地址的 URL。"""
    prefer = ("scrape_url", "api_url", "url", "endpoint", "base_url",
              "webhook_url", "broker_url", "host_path", "target_url")
    for k in prefer:
        v = str(cfg.get(k) or "").strip()
        if re.match(r"^https?://", v, re.I):
            return v
    for k, v in cfg.items():
        s = str(v or "").strip()
        if re.search(r"url|endpoint|dsn", str(k), re.I) and re.match(r"^https?://", s, re.I):
            return s
    return ""


class V3Mixin(object):
    """平台 V3 能力（需由 PlatformService 提供 repo / entities / save_entity 等）。"""

    # ==================== 一、真实接入调度 ====================
    def _v3_sim_rows(self, kind, method, now, seq):
        """仿真源：按接入域生成带时间波动的数据，保证调度可持续观测。"""
        w = math.sin(seq / 3.0)
        sys_names = ["渠道服务系统", "履约业务系统", "结算管理系统", "客户中心系统"]
        sname = sys_names[seq % len(sys_names)]
        if kind == "alert":
            return [
                {"system": sname, "level": "严重" if seq % 5 == 0 else "一般",
                 "title": "周期巡检：接口成功率波动", "value": round(94 + w * 4, 2),
                 "message": "调度接入 %s 自动采集（seq=%d）" % (method, seq),
                 "labels": {"source": method, "schedule": "v3", "seq": seq}},
                {"system": sys_names[(seq + 1) % len(sys_names)], "level": "提示",
                 "title": "周期巡检：时延基线", "value": round(620 + w * 180, 1),
                 "message": "调度接入 %s 自动采集基线" % method,
                 "labels": {"source": method, "schedule": "v3"}},
            ]
        if kind == "log":
            lvl = ["INFO", "INFO", "WARN", "ERROR"][seq % 4]
            return [
                {"system": sname, "level": lvl, "service": "scheduled-job",
                 "host": "app-node-%02d" % (seq % 4 + 1),
                 "message": "周期采集任务执行完成 duration=%dms" % int(220 + w * 160),
                 "fields": {"duration_ms": int(220 + w * 160), "http_status": 200,
                            "biz_type": "schedule", "err_code": "ETIMEOUT" if lvl == "ERROR" else ""}},
                {"system": sname, "level": "INFO", "service": "scheduled-job",
                 "host": "app-node-01", "message": "心跳检查正常",
                 "fields": {"duration_ms": 42, "http_status": 200, "biz_type": "heartbeat"}},
                {"system": sname, "level": "WARN", "service": "scheduled-job",
                 "host": "app-node-02", "message": "连接池使用率偏高",
                 "fields": {"db_conn": int(72 + w * 12), "biz_type": "schedule"}},
            ]
        return [
            {"object_id": "obj-sched-01", "metric_key": "txn_latency_p95",
             "value": round(680 + w * 140, 2)},
            {"object_id": "obj-sched-01", "metric_key": "txn_success_rate",
             "value": round(98.2 + w * 1.1, 2)},
            {"object_id": "obj-sched-02", "metric_key": "cpu_usage",
             "value": round(55 + w * 18, 2)},
            {"object_id": "obj-sched-02", "metric_key": "db_conn_active",
             "value": round(64 + w * 14, 2)},
        ]

    def _v3_pull_rows(self, kind, method, cfg, now, seq, force=""):
        """真实优先：按配置地址拉取并解析；不可达时明确降级为仿真源。

        返回 (rows, source, note)。source ∈ real | sim。
        """
        url = _v3_url(cfg)
        if force == "sim" or not url:
            return (self._v3_sim_rows(kind, method, now, seq), "sim",
                    "未配置可拉取地址，使用内置仿真源" if not url else "手动指定仿真源")
        # 避免拉取平台自身造成递归
        if re.search(r":(8080|8099)(/|$)", url):
            return (self._v3_sim_rows(kind, method, now, seq), "sim",
                    "地址指向平台自身，已跳过以避免递归调用")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "OpsPlatform-V3/1.0"})
            with urllib.request.urlopen(req, timeout=PULL_TIMEOUT) as resp:
                body = resp.read(256 * 1024).decode("utf-8", "ignore")
            rows = self._v3_parse_body(kind, method, body, now)
            if not rows:
                raise ValueError("响应中未解析出有效数据行")
            return rows, "real", "真实源 %s" % url
        except Exception as e:
            return (self._v3_sim_rows(kind, method, now, seq), "sim",
                    "真实源不可达（%s），已降级" % str(e)[:90])

    @staticmethod
    def _v3_parse_body(kind, method, body, now):
        """解析 Prometheus 文本 / JSON / 逐行文本三类上游响应。"""
        out = []
        if kind == "metric" and ("prometheus" in str(method) or "# HELP" in body):
            for line in body.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                m = re.match(r"^([a-zA-Z_:][\w:]*)\{?[^}]*\}?\s+([-+]?[\d.eE]+)$", line)
                if m:
                    out.append({"object_id": "pull-target", "metric_key": m.group(1),
                                "value": _num(m.group(2), 0), "ts": now})
            return out[:100]
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, list):
            cand = [x for x in data if isinstance(x, dict)]
        elif isinstance(data, dict):
            cand = [data]
            for k in ("data", "rows", "items", "alerts", "events", "result"):
                if isinstance(data.get(k), list):
                    cand = [x for x in data[k] if isinstance(x, dict)]
                    break
        else:
            cand = []
        if cand:
            for x in cand[:100]:
                r = dict(x)
                if kind == "metric":
                    r.setdefault("object_id", "pull-target")
                    r.setdefault("metric_key", r.get("name") or r.get("metric") or "pull_metric")
                    r.setdefault("value", r.get("value") or 0)
                elif kind == "alert":
                    r.setdefault("system", r.get("system") or "外部系统")
                    r.setdefault("level", r.get("level") or "一般")
                    r.setdefault("title", r.get("title") or r.get("message") or "外部告警")
                else:
                    r.setdefault("message", r.get("message") or r.get("msg") or "外部日志")
                    r.setdefault("level", r.get("level") or "INFO")
                out.append(r)
            return out
        for line in body.splitlines()[:100]:
            line = line.strip()
            if not line:
                continue
            if kind == "metric":
                out.append({"object_id": "pull-target", "metric_key": "line_count", "value": 1})
            elif kind == "alert":
                out.append({"system": "外部系统", "level": "一般", "title": line[:80],
                            "message": line[:200]})
            else:
                out.append({"system": "外部系统", "level": "INFO", "message": line[:200]})
        return out

    def v3_schedule_save(self, tenant, p, user=""):
        cid = str(p.get("id") or p.get("config_id") or "").strip()
        cfg = self.entity(tenant, "ingest_config", cid)
        if not cfg:
            raise ValueError("接入配置不存在")
        on = 1 if p.get("enabled", 1) else 0
        iv = _clamp(p.get("interval"), SCHEDULE_MIN, SCHEDULE_MAX, 300)
        now = _now()
        e = self.save_entity(tenant, "ingest_config", {
            "id": cid, "schedule_enabled": on, "schedule_interval": iv,
            "schedule_mode": str(p.get("mode") or "pull"),
            "next_run": now + iv if on else 0,
            "schedule_updated": now,
        }, user)
        return {"ok": True, "config": e,
                "message": "调度已%s，间隔 %d 秒" % ("启用" if on else "停用", iv)}

    def v3_ingest_toggle(self, tenant, p, user=""):
        cid = str(p.get("id") or "").strip()
        cfg = self.entity(tenant, "ingest_config", cid)
        if not cfg:
            raise ValueError("接入配置不存在")
        on = 1 if p.get("enabled", 1) else 0
        self.save_entity(tenant, "ingest_config", {
            "id": cid, "enabled": on, "status": "正常" if on else "停用",
            "next_run": (_now() + _num(cfg.get("schedule_interval"), 300)) if on else 0,
        }, user)
        # 底层接入源同步启停
        try:
            kind = cfg.get("domain")
            sk = "alert_source" if kind == "alert" else ("log_source" if kind == "log" else None)
            if sk and cfg.get("source_id"):
                self.save_entity(tenant, sk, {"id": cfg["source_id"], "enabled": on}, user)
        except Exception:
            pass
        return {"ok": True, "enabled": on, "message": "接入配置已%s" % ("启用" if on else "停用")}

    def v3_ingest_run_once(self, tenant, cid, trigger="manual", user="", force=""):
        """执行一次真实接入并写入运行轨迹；失败不抛出，便于后台 tick 继续。"""
        cfg = self.entity(tenant, "ingest_config", cid)
        if not cfg:
            return {"ok": False, "error": "接入配置不存在"}
        t0 = _now()
        kind = cfg.get("domain") or ""
        method = cfg.get("method") or ""
        seq = int(_num(cfg.get("run_count"), 0)) + 1
        status, accepted, err, source, note = "成功", 0, "", "sim", ""
        try:
            if not cfg.get("enabled"):
                raise ValueError("接入配置已停用")
            rows, source, note = self._v3_pull_rows(
                kind, method, _v3_json(cfg.get("config")), t0, seq, force)
            res = self.v2_ingest_push(tenant, {"config_id": cid, "rows": rows}, user)
            accepted = int(res.get("accepted") or 0)
        except Exception as e:
            status, err = "失败", str(e)[:200]
        dur = round(max(0.001, _now() - t0), 3)
        run = {
            "id": _v2_id("run"), "config_id": cid,
            "config_name": cfg.get("name") or cid, "domain": kind, "method": method,
            "trigger": trigger, "started": t0, "duration": dur, "status": status,
            "accepted": accepted, "source": source, "note": note or err,
            "error": err, "created": t0,
        }
        try:
            self.save_entity(tenant, "ingest_run", run, user)
        except Exception:
            pass
        iv = _clamp(cfg.get("schedule_interval"), SCHEDULE_MIN, SCHEDULE_MAX, 300)
        try:
            self.save_entity(tenant, "ingest_config", {
                "id": cid, "run_count": seq,
                "fail_count": int(_num(cfg.get("fail_count"), 0)) + (1 if status == "失败" else 0),
                "last_run": t0, "last_status": status, "last_error": err,
                "last_source": source, "next_run": t0 + iv,
                "status": "正常" if status == "成功" else "异常",
            }, user)
        except Exception:
            pass
        self._v3_trim_runs(tenant)
        return {"ok": status == "成功", "run": run, "accepted": accepted,
                "source": source, "note": note or err,
                "message": ("%s接入 %d 条（%s）" % (V2_KIND_NAMES.get(kind, ""), accepted, source))
                if status == "成功" else "接入失败：" + err}

    def _v3_trim_runs(self, tenant, keep=400):
        """运行历史只保留最近 keep 条，避免通用实体表无限增长。"""
        try:
            runs = self.entities(tenant, "ingest_run", limit=2000)
            if len(runs) <= keep:
                return
            runs.sort(key=lambda x: _num(x.get("started"), 0), reverse=True)
            for r in runs[keep:]:
                self.delete_entity(tenant, "ingest_run", r["id"])
        except Exception:
            pass

    def v3_ingest_tick(self, tenant, force=False):
        """调度接入：后台周期调用执行到期配置；force=1 时立即检查全部启用配置。

        force 用于「立即执行一次全量调度检查」按钮，等价于把到期时间提前，
        仍然逐条走真实拉取 / 降级 / 入库 / 运行历史的完整链路。
        """
        now, scanned, fired, failed = _now(), 0, 0, 0
        for cfg in self.entities(tenant, "ingest_config", limit=500):
            if not cfg.get("enabled") or not cfg.get("schedule_enabled"):
                continue
            scanned += 1
            if not force and _num(cfg.get("next_run"), 0) > now:
                continue
            r = self.v3_ingest_run_once(tenant, cfg["id"], "scheduler", "system")
            fired += 1
            if not r.get("ok"):
                failed += 1
        return {"scanned": scanned, "fired": fired, "failed": failed}

    def v3_ingest_runs(self, tenant, o):
        rows = self.entities(tenant, "ingest_run", limit=2000)
        cid = str(o.get("config_id") or "").strip()
        status = str(o.get("status") or "").strip()
        trigger = str(o.get("trigger") or "").strip()
        if cid:
            rows = [r for r in rows if r.get("config_id") == cid]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        if trigger:
            rows = [r for r in rows if r.get("trigger") == trigger]
        rows.sort(key=lambda x: _num(x.get("started"), 0), reverse=True)
        total = len(rows)
        page = _clamp(o.get("page"), 1, 10000, 1)
        limit = _clamp(o.get("limit"), 1, 200, 20)
        out = []
        for r in rows[(page - 1) * limit: page * limit]:
            d = dict(r)
            d["time"] = _fmt(_num(r.get("started"), 0))
            out.append(d)
        return {"rows": out, "total": total, "page": page, "limit": limit}

    def v3_ingest_monitor(self, tenant, o):
        hours = _clamp(o.get("hours"), 1, 720, 24)
        since = _now() - hours * 3600
        cfgs = self.entities(tenant, "ingest_config", limit=500)
        runs = [r for r in self.entities(tenant, "ingest_run", limit=2000)
                if _num(r.get("started"), 0) >= since]
        runs.sort(key=lambda x: _num(x.get("started"), 0), reverse=True)
        ok = [r for r in runs if r.get("status") == "成功"]
        per = {}
        for r in runs:
            c = per.setdefault(r.get("config_id"), {"runs": 0, "success": 0,
                                                    "rows": 0, "last": None})
            c["runs"] += 1
            c["success"] += 1 if r.get("status") == "成功" else 0
            c["rows"] += int(_num(r.get("accepted"), 0))
            if c["last"] is None:
                c["last"] = r
        configs = []
        for c in cfgs:
            s = per.get(c["id"], {})
            last = s.get("last") or {}
            configs.append({
                "id": c["id"], "name": c.get("name"), "domain": c.get("domain"),
                "method": c.get("method"), "enabled": int(c.get("enabled") or 0),
                "schedule_enabled": int(c.get("schedule_enabled") or 0),
                "interval": int(_num(c.get("schedule_interval"), 300)),
                "next_run": _num(c.get("next_run"), 0),
                "next_time": _fmt(_num(c.get("next_run"), 0)) if c.get("next_run") else "—",
                "last_run": _num(c.get("last_run"), 0),
                "last_time": _fmt(_num(c.get("last_run"), 0)) if c.get("last_run") else "—",
                "last_status": c.get("last_status") or "未运行",
                "last_source": c.get("last_source") or "—",
                "last_error": c.get("last_error") or "",
                "run_count": int(_num(c.get("run_count"), 0)),
                "fail_count": int(_num(c.get("fail_count"), 0)),
                "total": int(_num(c.get("total"), 0)),
                "runs": s.get("runs", 0), "rows": s.get("rows", 0),
                "success_rate": round(s.get("success", 0) / s["runs"] * 100, 1)
                if s.get("runs") else 100.0,
            })
        configs.sort(key=lambda x: (x["schedule_enabled"], x["last_run"]), reverse=True)
        # 近 12 个时间桶的运行数 / 入库行数
        buckets = []
        span = hours * 3600 / 12.0
        now = _now()
        for i in range(12):
            t0 = now - (12 - i) * span
            t1 = t0 + span
            b = [r for r in runs if t0 <= _num(r.get("started"), 0) < t1]
            buckets.append({"label": _fmt(t0, "%H:%M"), "runs": len(b),
                            "rows": sum(int(_num(x.get("accepted"), 0)) for x in b),
                            "failed": sum(1 for x in b if x.get("status") == "失败")})
        recent = []
        for r in runs[:30]:
            d = dict(r)
            d["time"] = _fmt(_num(r.get("started"), 0))
            recent.append(d)
        return {
            "hours": hours,
            "kpis": [
                {"label": "接入配置", "value": len(cfgs), "sub": "全部接入域"},
                {"label": "启用调度", "value": sum(1 for c in configs if c["schedule_enabled"]),
                 "sub": "周期自动接入"},
                {"label": "运行次数", "value": len(runs), "sub": "近 %d 小时" % hours},
                {"label": "成功率", "value": "%.1f%%" % (len(ok) / len(runs) * 100 if runs else 100.0),
                 "sub": "%d 次失败" % (len(runs) - len(ok))},
                {"label": "入库数据量", "value": sum(int(_num(r.get("accepted"), 0)) for r in runs),
                 "sub": "条真实数据"},
                {"label": "平均耗时", "value": "%.3fs" % (sum(_num(r.get("duration"), 0)
                                                          for r in runs) / len(runs) if runs else 0),
                 "sub": "单次接入"},
            ],
            "configs": configs, "trend": buckets, "recent": recent,
            "sources": {"real": sum(1 for r in runs if r.get("source") == "real"),
                        "sim": sum(1 for r in runs if r.get("source") == "sim")},
        }

    # ==================== 二、告警 360 与处置闭环 ====================
    def _v3_alert_states(self, tenant):
        out = {}
        for e in self.entities(tenant, "alert_state", limit=5000):
            out[str(e.get("alert_id") or "")] = e
        return out

    def _v3_alert_actions(self, tenant, aid=""):
        rows = self.entities(tenant, "alert_action", limit=5000)
        if aid:
            rows = [r for r in rows if r.get("alert_id") == aid]
        rows.sort(key=lambda x: _num(x.get("ts"), 0))
        return rows

    def v3_alert_list(self, tenant, o):
        hours = _clamp(o.get("hours"), 1, 720, 24)
        now = _now()
        rows = self.alert_events(tenant, {"since": now - hours * 3600, "until": now})
        states = self._v3_alert_states(tenant)
        q = str(o.get("q") or "").strip().lower()
        status = str(o.get("status") or "").strip()
        out = []
        for a in rows:
            st = states.get(str(a.get("id")), {})
            cur = st.get("status") or "new"
            d = {
                "id": a.get("id"), "ts": a.get("ts"), "time": a.get("time"),
                "system": a.get("system") or "", "dept": a.get("dept") or "",
                "level": a.get("level") or "一般", "title": a.get("title") or "",
                "message": a.get("message") or "", "state": a.get("state") or "活跃",
                "source": a.get("source") or "", "value": a.get("value"),
                "status": cur, "status_name": ALERT_STATUS.get(cur, cur),
                "owner": st.get("owner") or "", "assignee": st.get("assignee") or "",
                "ticket_id": st.get("ticket_id") or "",
            }
            if str(o.get("level") or "") and d["level"] != o["level"]:
                continue
            if str(o.get("system") or "") and o["system"] not in d["system"]:
                continue
            if status and cur != status:
                continue
            if q and q not in ("%s %s %s %s" % (d["title"], d["message"],
                                                d["system"], d["level"])).lower():
                continue
            out.append(d)
        out.sort(key=lambda x: _num(x.get("ts"), 0), reverse=True)
        limit = _clamp(o.get("limit"), 1, 1000, 100)
        page = _clamp(o.get("page"), 1, 10000, 1)
        systems = sorted({x["system"] for x in out if x["system"]})
        levels = sorted({x["level"] for x in out if x["level"]})
        return {"rows": out[(page - 1) * limit: page * limit], "total": len(out),
                "page": page, "limit": limit, "systems": systems, "levels": levels,
                "statuses": [{"key": k, "name": v} for k, v in ALERT_STATUS.items()]}

    def v3_alert_detail(self, tenant, o):
        aid = str(o.get("id") or "").strip()
        if not aid:
            raise ValueError("缺少告警 id")
        r = self.repo._q("SELECT * FROM ext_alert_events WHERE tenant=? AND id=? LIMIT 1",
                         (tenant, aid))
        if not r:
            return {"ok": False, "error": "告警不存在或已归档"}
        a = dict(r[0])
        a["labels"] = _v3_json(a.get("labels"))
        a["time"] = _fmt(_num(a.get("ts"), 0))
        st = self.entity(tenant, "alert_state", "as-" + aid) or {}
        acts = self._v3_alert_actions(tenant, aid)
        ts = _num(a.get("ts"), _now())
        system = str(a.get("system") or "")
        # 关联日志：同系统 ±30 分钟
        logs = []
        try:
            for x in self._log_rows(tenant, ts - 1800, ts + 1800):
                if system and system not in str(x.get("system") or ""):
                    continue
                logs.append({"time": _fmt(_num(x.get("ts"), 0)),
                             "level": x.get("level"), "service": x.get("service"),
                             "message": x.get("message")})
                if len(logs) >= 8:
                    break
        except Exception:
            pass
        # 关联指标：近 6 小时同系统采样点，按 metric_key 聚合为序列
        series = []
        try:
            mr = self.repo._q(
                "SELECT ts, metric_key, `value` FROM ext_metric_samples "
                "WHERE tenant=? AND ts>=? AND ts<=? ORDER BY ts ASC LIMIT 600",
                (tenant, ts - 6 * 3600, ts + 1800))
            by = {}
            for x in mr:
                k = str(x.get("metric_key") or "metric")
                by.setdefault(k, []).append({"ts": _num(x.get("ts"), 0),
                                            "value": _num(x.get("value"), 0)})
            for k, pts in list(by.items())[:6]:
                series.append({"name": k, "points": pts[-80:]})
        except Exception:
            pass
        # 相似告警
        similar = []
        try:
            for x in self.alert_events(tenant, {"since": ts - 7 * 86400,
                                                "until": ts + 60, "system": system}):
                if str(x.get("id")) == aid:
                    continue
                similar.append({"id": x.get("id"), "time": x.get("time"),
                                "level": x.get("level"), "title": x.get("title")})
                if len(similar) >= 6:
                    break
        except Exception:
            pass
        # 根因启发式
        text = "%s %s" % (a.get("title") or "", a.get("message") or "")
        causes = []
        for keys, cause, advice in RCA_RULES:
            if any(k.lower() in text.lower() for k in keys):
                causes.append({"cause": cause, "advice": advice})
        if not causes:
            causes.append({"cause": "暂未匹配到已知故障模式",
                           "advice": "结合关联日志与指标趋势人工研判，或在根因分析页发起大模型分析"})
        # 时间线
        timeline = [{"time": a["time"], "type": "告警触发", "text": a.get("title") or "告警产生",
                     "by": a.get("source") or "接入源"}]
        for x in acts:
            timeline.append({"time": _fmt(_num(x.get("ts"), 0)),
                             "type": x.get("action_name") or x.get("action"),
                             "text": x.get("note") or "", "by": x.get("user") or ""})
        tickets = []
        try:
            tickets = [t for t in self.tickets.list(tenant)
                       if str(t.get("alert_id") or "") == aid]
        except Exception:
            pass
        silences = []
        try:
            now = _now()
            for s in self.engine.list_silences():
                if _num(s.get("end_ts"), 0) >= now and (
                        s.get("scope_type") == "all" or s.get("scope_value") == system):
                    silences.append({"name": s.get("name"), "end": _fmt(_num(s.get("end_ts"), 0))})
        except Exception:
            pass
        return {"ok": True, "alert": a,
                "state": {"status": st.get("status") or "new",
                          "status_name": ALERT_STATUS.get(st.get("status") or "new", "待处理"),
                          "owner": st.get("owner") or "", "assignee": st.get("assignee") or "",
                          "ticket_id": st.get("ticket_id") or "",
                          "silence_until": _num(st.get("silence_until"), 0)},
                "logs": logs, "series": series, "similar": similar,
                "causes": causes, "timeline": timeline, "actions": acts,
                "tickets": tickets, "silences": silences}

    def v3_alert_action(self, tenant, p, user=""):
        aid = str(p.get("id") or "").strip()
        action = str(p.get("action") or "").strip()
        # `system` 是 MySQL 8 保留字，必须加反引号（SQLite 同样兼容反引号）
        found = self.repo._q(
            "SELECT `system` FROM ext_alert_events WHERE tenant=? AND id=? LIMIT 1",
            (tenant, aid))
        if not found:
            raise ValueError("告警不存在")
        alert_system = str(dict(found[0]).get("system") or "")
        allowed = ("claim", "assign", "resolve", "close", "reopen", "silence", "ticket", "note")
        if action not in allowed:
            raise ValueError("不支持的处置动作：%s" % action)
        old = self.entity(tenant, "alert_state", "as-" + aid) or {}
        cur = old.get("status") or "new"
        note = str(p.get("note") or "").strip()
        now = _now()
        patch = {"id": "as-" + aid, "alert_id": aid, "updated": now}
        extra = ""
        if action == "claim":
            patch.update({"status": "ack", "owner": user or "当前用户"})
            extra = "已由 %s 认领" % (user or "当前用户")
        elif action == "assign":
            who = str(p.get("assignee") or "").strip()
            if not who:
                raise ValueError("指派需提供 assignee")
            patch.update({"status": "assigned", "assignee": who,
                          "owner": old.get("owner") or user})
            extra = "已指派给 %s" % who
        elif action == "resolve":
            patch.update({"status": "resolved"})
            extra = "已标记恢复"
        elif action == "close":
            patch.update({"status": "closed"})
            extra = "已关闭"
        elif action == "reopen":
            patch.update({"status": "new", "owner": "", "assignee": ""})
            extra = "已重新打开"
        elif action == "silence":
            minutes = _clamp(p.get("minutes"), 1, 10080, 60)
            sid = _v2_id("sil")
            s = {"id": sid, "name": "告警 %s 快捷静默" % aid[:12],
                 "scope_type": "system", "scope_value": alert_system,
                 "level_filter": "all", "start_ts": now, "end_ts": now + minutes * 60,
                 "created_by": user or "system"}
            try:
                self.engine.add_silence(s)
            except Exception as e:
                raise ValueError("静默下发失败：%s" % str(e)[:120])
            patch.update({"status": "silenced", "silence_until": s["end_ts"],
                          "silence_id": sid})
            extra = "已静默 %d 分钟" % minutes
        elif action == "ticket":
            ev = self.repo._q("SELECT * FROM ext_alert_events WHERE tenant=? AND id=? LIMIT 1",
                              (tenant, aid))
            a = dict(ev[0]) if ev else {}
            tid = ""
            code = priority = ""
            itsm = getattr(self, "itsm", None)
            if itsm is not None:
                try:
                    result = itsm.from_alert(tenant, user or "system", {
                        "alert_id": aid,
                        "title": "告警处置：" + str(a.get("title") or aid)[:60],
                        "level": str(a.get("level") or "一般"),
                        "system": str(a.get("system") or "-"),
                        "impact_scope": str(a.get("system") or "告警影响面"),
                        "description": str(a.get("message") or ""),
                        "ci_id": a.get("ci_id") or "",
                    })
                    tid = result.get("ticket_id") or ""
                    code = result.get("code") or ""
                    priority = result.get("priority") or ""
                    if not tid:
                        raise ValueError("ITSM 未返回工单")
                except Exception:
                    # ITSM 不可用时保留旧工单路径，保证告警处置不中断
                    tid, code, priority = "", "", ""
            if tid:
                extra = "已生成 ITSM 工单 %s（%s / %s）" % (tid, code, priority)
            else:
                tk = self.tickets.create(tenant, "告警处置：" + str(a.get("title") or aid)[:60],
                                         str(a.get("system") or ""), str(a.get("level") or "一般"),
                                         user or "admin", aid)
                tid = tk.get("id") if isinstance(tk, dict) else getattr(tk, "id", "")
                extra = "已生成工单 %s" % tid
            patch.update({"status": "assigned", "ticket_id": tid})
        else:
            extra = "已添加备注"
        state = self.save_entity(tenant, "alert_state", patch, user)
        act = self.save_entity(tenant, "alert_action", {
            "id": _v2_id("act"), "alert_id": aid, "action": action,
            "action_name": {"claim": "认领", "assign": "指派", "resolve": "恢复",
                            "close": "关闭", "reopen": "重开", "silence": "静默",
                            "ticket": "转工单", "note": "备注"}.get(action, action),
            "from_status": cur, "to_status": patch.get("status", cur),
            "note": note or extra, "user": user or "", "ts": now, "created": now,
        }, user)
        # 处置动作入审计：谁在何时对哪条告警做了什么（V4 审计增强）
        if self.iam:
            self.iam.audit(user or "system", "alert_action",
                           "%s %s → %s %s" % (aid[:24], cur,
                                              patch.get("status", cur),
                                              (note or extra))[:160],
                           tenant=tenant, module="alert", target=aid[:40])
        return {"ok": True, "state": state, "action": act, "message": extra}

    # ==================== 三、全局命令面板检索 ====================
    def v3_search(self, tenant, o):
        q = str(o.get("q") or "").strip().lower()
        if not q:
            return {"q": "", "groups": [], "total": 0}
        groups = []

        def add(name, icon, items):
            if items:
                groups.append({"name": name, "icon": icon, "items": items[:6],
                               "total": len(items)})

        # 菜单
        menus = []
        try:
            from service.iam import MENU
            for m in MENU:
                for s in m.get("sub", []):
                    txt = "%s %s %s" % (m.get("title", ""), s.get("title", ""), s.get("key", ""))
                    if q in txt.lower():
                        menus.append({"title": s.get("title"), "sub": m.get("title"),
                                      "icon": m.get("icon") or "▦", "kind": "menu",
                                      "url": "#%s/%s" % (m.get("key"), s.get("key")),
                                      "module": m.get("key"), "sub_key": s.get("key")})
        except Exception:
            pass
        add("功能菜单", "▦", menus)
        # 系统
        systems = []
        try:
            for s in self.store.systems(tenant):
                name = getattr(s, "name", None) or str(s)
                if q in str(name).lower():
                    systems.append({"title": name, "sub": getattr(s, "dept", "") or "业务系统",
                                    "icon": "◉", "kind": "system",
                                    "url": "/metric-explorer?sys=" + str(name),
                                    "system": name})
        except Exception:
            pass
        add("业务系统", "◉", systems)
        # 指标
        metrics = []
        try:
            for m in self.entities(tenant, "metric_def", limit=500):
                txt = "%s %s" % (m.get("name", ""), m.get("key", ""))
                if q in txt.lower():
                    metrics.append({"title": m.get("name") or m.get("key"),
                                    "sub": m.get("key") or "指标定义", "icon": "📈",
                                    "kind": "metric",
                                    "url": "/metric-explorer?metric=" + str(m.get("key") or "")})
        except Exception:
            pass
        add("指标定义", "📈", metrics)
        # 日志查询模板
        tpl = [{"title": x["name"], "sub": x["q"], "icon": "🔍", "kind": "query",
                "url": "/log-explorer?q=" + x["q"], "q": x["q"]}
               for x in QUERY_TEMPLATES if q in (x["name"] + x["q"] + x["desc"]).lower()]
        add("日志查询", "🔍", tpl)
        # 术语
        terms = [{"title": k, "sub": v, "icon": "📖", "kind": "term",
                  "url": "/glossary?q=" + k}
                 for k, v in V3_TERMS if q in (k + v).lower()]
        add("平台术语", "📖", terms)
        # 接入配置
        cfgs = [{"title": c.get("name"), "sub": "%s · %s" % (c.get("domain"), c.get("method")),
                 "icon": "🔌", "kind": "ingest", "url": "/ingest-studio?kind=" + str(c.get("domain")),
                 "config_id": c.get("id")}
                for c in self.entities(tenant, "ingest_config", limit=200)
                if q in ("%s %s %s" % (c.get("name", ""), c.get("domain", ""),
                                       c.get("method", ""))).lower()]
        add("接入配置", "🔌", cfgs)
        return {"q": q, "groups": groups,
                "total": sum(g["total"] for g in groups)}

    # ==================== 四、API 文档 ====================
    def v3_api_docs(self, tenant, o=None):
        items = [it for g in API_DOCS for it in g["items"]]
        return {"groups": API_DOCS, "total": len(items),
                "base": "http://<host>:8080",
                "auth_note": "业务接口使用登录后的 Cookie 会话 sid；"
                             "外部数据推送可用 config_id + token 免会话鉴权。",
                "read_perm": "ext:read", "write_perm": "ext:admin"}

    def v3_overview(self, tenant):
        return {"ok": True,
                "runs": len(self.entities(tenant, "ingest_run", limit=2000)),
                "scheduled": sum(1 for c in self.entities(tenant, "ingest_config", limit=500)
                                 if c.get("schedule_enabled")),
                "alert_states": len(self.entities(tenant, "alert_state", limit=2000)),
                "alert_actions": len(self.entities(tenant, "alert_action", limit=2000)),
                "api_count": sum(len(g["items"]) for g in API_DOCS),
                "terms": len(V3_TERMS)}

    # ==================== 五、路由分派 ====================
    def v3_api_get(self, path, qs, session):
        if not path.startswith("/api/ext/v3/"):
            return None
        t = session["tenant"]
        o = {k: (v[0] if isinstance(v, list) and v else v) for k, v in (qs or {}).items()}
        o["user"] = session.get("user", "")
        if path == "/api/ext/v3/ingest/monitor":
            return 200, self.v3_ingest_monitor(t, o)
        if path == "/api/ext/v3/ingest/runs":
            return 200, self.v3_ingest_runs(t, o)
        if path == "/api/ext/v3/alert/list":
            return 200, self.v3_alert_list(t, o)
        if path == "/api/ext/v3/alert/detail":
            return 200, self.v3_alert_detail(t, o)
        if path == "/api/ext/v3/search":
            return 200, self.v3_search(t, o)
        if path == "/api/ext/v3/api-docs":
            return 200, self.v3_api_docs(t, o)
        if path == "/api/ext/v3/overview":
            return 200, self.v3_overview(t)
        return 404, {"error": "未知 V3 接口: %s" % path}

    def v3_api_post(self, path, p, session):
        if not path.startswith("/api/ext/v3/"):
            return None
        t, u = session["tenant"], session["user"]
        p = p or {}
        if path == "/api/ext/v3/ingest/schedule":
            return 200, self.v3_schedule_save(t, p, u)
        if path == "/api/ext/v3/ingest/toggle":
            return 200, self.v3_ingest_toggle(t, p, u)
        if path == "/api/ext/v3/ingest/run":
            cid = str(p.get("id") or p.get("config_id") or "").strip()
            return 200, self.v3_ingest_run_once(t, cid, "manual", u,
                                               str(p.get("source") or ""))
        if path == "/api/ext/v3/ingest/tick":
            return 200, self.v3_ingest_tick(t, bool(p.get("force")))
        if path == "/api/ext/v3/alert/action":
            return 200, self.v3_alert_action(t, p, u)
        return 404, {"error": "未知 V3 接口: %s" % path}
