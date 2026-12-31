# -*- coding: utf-8 -*-
"""视图构造器：将统一数据底座 sysState 渲染为通用的 TableView JSON。

TableView 契约：
  {
    "title", "desc",
    "summary": [ {"label","value","trend","sub","drill":DrillSpec} ],
    "charts": [ {"type":"bar|pie|line","title","labels":[],"values":[],"colors":[]} ],
    "columns":[ {"key","title","type":"text|num|status|bar|level"} ],
    "rows":   [ {key:value, ...} ]
  }
DrillSpec（T2 统一下钻契约）：
  {"module": 目标模块, "sub": 目标子菜单, "params": {k: 筛选上下文}}
  - summary 卡的 drill 由本文件显式声明（精确语义）；未声明的卡在 build()
    出口统一兜底到本模块明细子菜单，保证每张概览卡可点且目标由后端下发。
  - 表格行钻取沿用视图级 "drill": {"key","module","sub","param"} 声明。
前端按此契约通用渲染，新增模块只需新增一个 builder。
"""
import json
import time
import logging

from . import data as D
from . import dataflow as DF

logger = logging.getLogger(__name__)

GREEN = "#009B4D"
PALETTE = ["#009B4D", "#2EB872", "#7FD1A6", "#4A90D9", "#FF9F40",
           "#E84C3D", "#F2C94C", "#9B59B6", "#1ABC9C", "#34495E"]

METRIC_LABEL_FALLBACK = {"alerts": "告警数", "health": "健康度(%)", "metrics": "指标数"}


# ---- T2 统一下钻契约 ----
def _drill(module, sub, **params):
    """DrillSpec 构造：{module, sub, params}；空值参数自动剔除。"""
    d = {"module": module, "sub": sub}
    p = {k: v for k, v in params.items() if v not in (None, "")}
    if p:
        d["params"] = p
    return d


# summary 卡兜底下钻：模块内明细子菜单优先级（后端契约化，替代前端猜测）
_DRILL_PREFER = ["detail", "list", "analysis", "console", "board", "manage",
                 "records", "runs", "search", "overview"]


# ---- ClickHouse 真实数据源（惰性、短超时、带熔断降级）----
_CH_CLIENT = None
_CH_DOWN_UNTIL = 0.0          # 熔断截止时间戳；此前直接降级，不再等待 CH 超时
_CH_BREAKER_SEC = 30          # 一次失败后熔断 30s，之后自动重试（保证可自愈）
_CH_TIMEOUT = 4               # 单次 CH 查询 socket 超时（秒）；健康时查询均为毫秒级


def _ch_client():
    """返回复用的 ClickHouse HTTP 客户端；熔断期内或不可用时返回 None。"""
    global _CH_CLIENT
    if time.time() < _CH_DOWN_UNTIL:
        return None
    if _CH_CLIENT is None:
        try:
            _CH_CLIENT = DF._ClickHouseClient(
                host="127.0.0.1", port=8123,
                user="default", password="", database="ops",
                timeout=_CH_TIMEOUT)
        except Exception as e:
            logger.warning("ClickHouse 客户端初始化失败: %s", e)
            return None  # 不缓存失败，下次请求自动重试
    return _CH_CLIENT


def _ch_down():
    """标记 CH 短暂不可用，进入熔断窗口（到期自动重试，绝不永久降级）。"""
    global _CH_DOWN_UNTIL
    _CH_DOWN_UNTIL = time.time() + _CH_BREAKER_SEC
    logger.warning("ClickHouse 查询失败，进入 %ss 熔断降级窗口", _CH_BREAKER_SEC)


def _ch_conn_error(e):
    """判断是否为连接/超时类故障。仅此类才熔断；SQL 或数据类型错误不熔断，
    避免某个视图的代码问题连带把其他 CH 视图一起短路降级。"""
    import socket
    import urllib.error
    if isinstance(e, (TimeoutError, socket.timeout, ConnectionError, OSError,
                      urllib.error.URLError)):
        return True
    m = str(e).lower()
    return any(k in m for k in ("timed out", "timeout", "connection refused",
                                "connection reset", "name or service not known",
                                "network is unreachable", "bad file descriptor"))


def _health_level(hp):
    """根据健康度百分比(0-100)返回状态文字。"""
    if hp >= 90:
        return "正常"
    if hp >= 75:
        return "预警"
    if hp >= 60:
        return "告警"
    return "离线"


def _rng(tenant_id, key):
    return D.RNG(f"view-{tenant_id}-{key}")


def _status_color(s):
    return {"正常": GREEN, "预警": "#FF9F40", "告警": "#E84C3D",
            "离线": "#95A5A6"}.get(s, "#95A5A6")


def _level_color(l):
    return {"紧急": "#E84C3D", "严重": "#E67E22", "一般": "#F2C94C",
            "提示": "#4A90D9"}.get(l, "#95A5A6")


def _fmt_ts(ts):
    if not ts:
        return "-"
    import time as _t
    return _t.strftime("%Y-%m-%d %H:%M:%S", _t.localtime(float(ts)))


def _qval(params, name, default=""):
    """从 parse_qs 结果中取值（值为列表）。"""
    v = params.get(name)
    if isinstance(v, (list, tuple)):
        return v[0] if v else default
    return v if v is not None else default


def _qstr(s):
    """把字符串转成 ClickHouse 单引号字符串字面量（转义反斜杠与单引号）。"""
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


CMDB_CONSOLE_SUBS = {"models", "relations", "topology", "discovery", "ai"}
CMDB_CONSOLE_TITLES = {"models": "模型管理", "relations": "关系管理",
                       "topology": "拓扑视图", "discovery": "自动发现",
                       "ai": "智能治理"}

# 统一控制台子菜单：由 /ops-console 承载交互式功能，不走 TableView 契约
OPS_CONSOLE_SUBS = {
    ("alert", "ingest"): "alert-sources",
    ("alert", "compress"): "alert-compress",
    ("alert", "smart"): "alert-smart",
    ("alert", "rca"): "alert-rca",
    ("log", "query"): "log-query",
    ("log", "ingest"): "log-ingest",
    ("log", "rules"): "log-rules",
    ("log", "collect"): "log-tasks",
    ("log", "parse"): "log-parse",
    ("log", "archive"): "archive-policy",
    ("alert", "archive"): "archive-policy",
    ("metric", "archive"): "archive-policy",
    ("report", "datasource"): "report-datasource",
    ("report", "dataview"): "report-dataview",
    ("report", "viz"): "report-viz",
    ("report", "service"): "report-service",
    ("task", "overview"): "task-center",
    ("task", "defs"): "task-center",
    ("task", "runs"): "task-center",
    ("metric", "catalog"): "metric-catalog",
    ("metric", "query"): "metric-query",
    ("metric", "analysis"): "metric-analysis",
    ("cmdb", "impact"): "cmdb-impact",
    ("sys", "orgs"): "sys-orgs",
    ("sys", "config"): "sys-settings",
    ("sys", "console"): "sys-console",
    ("sys", "users"): "sys-users",
    ("sys", "roles"): "sys-roles",
    ("sys", "funcperm"): "sys-funcperm",
    ("sys", "dataperm"): "sys-dataperm",
    ("sys", "tenants"): "sys-tenants",
    ("sys", "audit"): "sys-audit",
    ("sys", "sessions"): "sys-sessions",
    # SRE 可靠性工程：系统级独立主菜单，统一由运维控制台承载
    ("sre", "slo"): "sre-slo",
    ("sre", "reliability"): "sre-reliability",
    ("sre", "dora"): "sre-dora",
    ("sre", "incidents"): "sre-incidents",
    ("sre", "playbooks"): "auto-playbooks",
    ("sre", "records"): "auto-records",
    ("sre", "glossary"): "sre-glossary",
    ("sre", "policies"): "sre-policies",
    ("sre", "oncall"): "sre-oncall",
    ("sre", "postmortems"): "sre-postmortems",
    ("sre", "deployments"): "sre-deployments",
    ("sre", "config"): "sre-config",
    ("sre", "service"): "sre-service",
    # ITSM 服务台：独立页面，由运维控制台内嵌 itsm-console
    ("itsm", "tickets"): "itsm-tickets",
    ("itsm", "board"): "itsm-board",
    ("itsm", "queues"): "itsm-queues",
    ("itsm", "stats"): "itsm-stats",
    # 电信增强（R6）：门户顶级模块 → 运维控制台内嵌 telecom-console 四分区
    ("telecom", "assurance"): "telecom-assurance",
    ("telecom", "gov"): "telecom-gov",
    ("telecom", "ingest"): "telecom-ingest",
    ("telecom", "security"): "telecom-security",
    ("config", "objects"): "config-center",
    # 三类归档原为三个独立菜单，合并到配置中心「归档策略」一个入口（cat 区分数据类别）
    ("config", "archive"): "archive-policy",
}
OPS_CONSOLE_TITLES = {
    "alert-sources": "告警接入配置", "alert-compress": "告警压缩策略",
    "alert-smart": "智能升降级与聚类", "alert-rca": "智能根因与传播链路",
    "log-query": "结构化日志检索", "log-sources": "日志接入与增量",
    "log-ingest": "日志接入配置", "log-tasks": "采集任务", "log-parse": "解析任务",
    "archive-policy": "生命周期归档", "log-rules": "日志告警规则",
    "report-datasource": "数据源管理", "report-dataview": "数据视图",
    "report-viz": "可视化设计", "report-service": "数据服务",
    "task-center": "任务中心", "metric-catalog": "指标体系建设",
    "metric-query": "指标查询", "metric-analysis": "指标分析",
    "cmdb-impact": "变更影响面分析", "sys-orgs": "机构管理",
    "sys-settings": "系统参数", "sys-console": "系统总览",
    "sys-users": "用户管理", "sys-roles": "角色管理",
    "sys-funcperm": "功能权限", "sys-dataperm": "数据权限",
    "sys-tenants": "租户管理", "sys-audit": "操作审计",
    "sys-sessions": "在线会话",
    "sre-slo": "SLO / 错误预算", "sre-reliability": "可靠性指标",
    "sre-dora": "DORA 交付效能", "sre-incidents": "事故管理",
    "auto-playbooks": "自动化剧本", "auto-records": "执行记录",
    "sre-glossary": "平台术语字典", "sre-policies": "燃尽告警策略",
    "sre-oncall": "值班排班", "sre-postmortems": "事故复盘",
    "sre-deployments": "部署与变更", "sre-config": "SRE 算法参数",
    "sre-service": "SRE 服务与策略",
    "itsm-tickets": "ITSM 工单列表", "itsm-board": "ITSM 工单看板",
    "itsm-queues": "ITSM 队列与 SLA", "itsm-stats": "ITSM 服务统计",
    "telecom-assurance": "重保模式", "telecom-gov": "告警治理",
    "telecom-ingest": "数据接入", "telecom-security": "安全合规",
    "config-center": "配置对象管理",
}

# V2 独立能力页：由门户以 iframe 承载，具备完整交互（检索/趋势/接入配置）
# 放在 build() 最前面判定，优先于旧的 ops-console 与 TableView 契约。
FRAME_VIEWS = {
    ("dict", "glossary"): ("/glossary", "平台术语字典"),
    ("sre", "glossary"): ("/glossary", "平台术语字典"),
    ("log", "search"): ("/log-explorer", "日志检索"),
    ("log", "analysis"): ("/log-ai", "日志智能分析"),
    ("log", "query"): ("/log-explorer?mode=structured", "结构化检索"),
    ("log", "ingest"): ("/ingest-studio?kind=log", "日志接入"),
    ("log", "rules"): ("/log-explorer?tab=rules", "日志告警规则"),
    ("alert", "ingest"): ("/ingest-studio?kind=alert", "告警接入"),
    ("metric", "collect"): ("/ingest-studio?kind=metric", "指标接入"),
    ("metric", "detail"): ("/metric-explorer", "指标明细"),
    ("metric", "trend"): ("/metric-explorer", "指标趋势"),
    ("metric", "query"): ("/metric-explorer", "指标查询"),
    # V3：接入调度监控 / 告警处置台 / 平台帮助
    ("task", "ingest"): ("/ingest-studio?tab=monitor", "接入运行监控"),
    ("alert", "console"): ("/alert-console", "告警处置台"),
    ("help", "api"): ("/api-docs", "API 文档中心"),
    ("help", "guide"): ("/api-docs?tab=guide", "数据接入指南"),
}

# 用户要求精简的「部门维度 / 原始告警 TOP10」冗余柱状图。
# 统一在视图出口过滤，趋势/饼图/表格与月报 Word 文档不受影响。
CHART_BLOCKLIST = (
    "TOP10 系统原始告警数", "TOP10原始告警数",
    "各部门指标数", "各部门告警分布", "部门活跃告警", "各部门接入率",
    "各部门指标", "部门指标数",
)


def _strip_charts(v):
    if isinstance(v, dict) and isinstance(v.get("charts"), list):
        v["charts"] = [c for c in v["charts"]
                       if not any(b in str(c.get("title") or "")
                                  for b in CHART_BLOCKLIST)]
    return v


# ---------------------------------------------------------------------------
# 汇总图表中心：各业务模块的柱状图 / 饼图 / 折线汇总图统一在此聚合展示。
# 业务模块自身不再渲染 charts（见 build() 出口），但底层 builder 保留完整数据，
# 因此这里直接调用 v_* 取原始图表，报表页按主题分组呈现，不丢失任何统计口径。
# ---------------------------------------------------------------------------
REPORT_CHART_SOURCES = [
    ("告警主题", [("alert", "list"), ("alert", "stats"), ("alert", "analysis")]),
    ("日志主题", [("log", "search"), ("log", "analysis")]),
    ("指标主题", [("metric", "overview"), ("metric", "trend"),
                ("report", "systemAccess")]),
    ("配置与资产", [("cmdb", "assets"), ("cmdb", "appmap")]),
    ("健康与月报", [("report", "monthlyAlert"), ("report", "health")]),
    ("平台监控", [("pm", "overview")]),
]


# ---------------------------------------------------------------------------
# 分析 / 报表视图统一契约（与工作台一致的绿白视觉，由 web/analytics.js 渲染）
# 这些视图仍返回 TableView 结构，build() 会附加 type / insights / formulas /
# scope / generated 等富信息；前端不识别时会自动回退到通用渲染。
# ---------------------------------------------------------------------------
AN_FORMULAS_COMMON = [
    {"term": "占比", "desc": "单项数值 ÷ 同组数值合计 × 100%，用于衡量结构分布。"},
    {"term": "环比", "desc": "(本期值 − 上期值) ÷ 上期值 × 100%；正值为上升，负值为下降。"},
    {"term": "TOP N", "desc": "按目标指标降序排序后取前 N 条，用于聚焦主要矛盾。"},
    {"term": "健康度", "desc": "由可用性、告警压力与处置效率加权得到，80% 以下判定为需关注。"},
]

ANALYSIS_VIEWS = {
    ("alert", "analysis"): {"badge": "实时分析", "group": "告警管理",
        "source": "规则引擎 · ClickHouse 时序库 · 工单状态机",
        "formulas": [
            {"term": "告警级别分布", "desc": "按紧急/严重/一般分组计数，反映告警严重程度结构。"},
            {"term": "工单处置率", "desc": "状态为已关闭或已恢复的工单数 ÷ 工单总数 × 100%。"},
            {"term": "小时趋势", "desc": "按 toHour(ts) 聚合告警事件数，定位日内洪峰时段。"},
        ]},
    ("alert", "stats"): {"badge": "统计分析", "group": "告警管理",
        "source": "规则引擎 · 告警事件表", "formulas": [
            {"term": "告警收敛", "desc": "压缩后事件簇数 ÷ 原始告警数，越低说明去重效果越好。"},
        ]},
    ("log", "analysis"): {"badge": "智能分析", "group": "日志管理",
        "source": "日志湖 · 异常模式识别", "formulas": [
            {"term": "异常模式", "desc": "对错误日志做模板聚类，统计同类模板命中次数。"},
            {"term": "命中数", "desc": "同一异常模式在统计窗口内的日志条数之和。"},
        ]},
    ("report", "monthlyAlert"): {"badge": "月度报表", "group": "报表中心",
        "source": "引擎快照 · 工单快照 · 数据湖",
        "formulas": [
            {"term": "月度告警", "desc": "统计月内触发的告警事件；近 6 月趋势中本月为实测，其余为基线。"},
            {"term": "处置率", "desc": "已处置工单 ÷ 工单总数 × 100%。"},
        ]},
    ("report", "health"): {"badge": "健康报表", "group": "报表中心",
        "source": "指标时序 · 系统健康评分", "formulas": [
            {"term": "平均健康度", "desc": "各系统健康度算术平均；健康度低于 78% 建议立即排查。"},
        ]},
}


def _an_num(v):
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip().replace(",", "").replace("%", "")
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def _an_insights(view):
    """从已有图表/表格派生可解释结论，避免分析页只有图表没有结论。"""
    charts = view.get("charts") or []
    tables = view.get("tables") or []
    if not tables and view.get("columns") and view.get("rows"):
        tables = [{"title": view.get("title", ""), "columns": view["columns"],
                   "rows": view["rows"]}]
    out = []
    for ch in charts:
        vals = [_an_num(x) for x in (ch.get("values") or [])]
        labs = ch.get("labels") or []
        if ch.get("type") == "bar" and vals and labs:
            i = max(range(len(vals)), key=lambda j: vals[j])
            total = sum(vals) or 1
            out.append({"level": "warn" if vals[i] / total > 0.3 else "info",
                        "title": "结构集中度",
                        "text": "%s 中「%s」最高，为 %g，占合计 %.1f%%" % (
                            ch.get("title", "分布"), labs[i], vals[i], vals[i] / total * 100),
                        "evidence": "最大值 ÷ 合计 = %g ÷ %g" % (vals[i], total)})
            break
    for ch in charts:
        vals = [_an_num(x) for x in (ch.get("values") or [])]
        if ch.get("type") == "line" and len(vals) >= 2:
            half = max(1, len(vals) // 2)
            a = sum(vals[:half]) / half
            b = sum(vals[half:]) / (len(vals) - half)
            rate = (b - a) / a * 100 if a else 0
            out.append({"level": "good" if rate <= 0 else "warn",
                        "title": "趋势变化",
                        "text": "%s 后半段均值较前半段%s %.1f%%" % (
                            ch.get("title", "趋势"), "上升" if rate > 0 else "下降", abs(rate)),
                        "evidence": "(后半段均值 − 前半段均值) ÷ 前半段均值 × 100%"})
            break
    for ch in charts:
        vals = [_an_num(x) for x in (ch.get("values") or [])]
        labs = ch.get("labels") or []
        if ch.get("type") == "pie" and vals and labs:
            total = sum(vals) or 1
            pairs = sorted(zip(vals, labs), reverse=True)[:3]
            cr3 = sum(p[0] for p in pairs) / total * 100
            out.append({"level": "warn" if cr3 >= 80 else "info",
                        "title": "CR3 集中度",
                        "text": "前三项 %s 合计占 %.1f%%" % (
                            "、".join(str(p[1]) for p in pairs), cr3),
                        "evidence": "前三名数值之和 ÷ 全部数值之和 × 100%"})
            break
    for tb in tables:
        cols = tb.get("columns") or []
        hc = next((c for c in cols if c.get("key") == "health" or
                   c.get("key") == "rate"), None)
        if not hc:
            continue
        rows = tb.get("rows") or []
        low = []
        for r in rows:
            x = _an_num(r.get(hc["key"]))
            if x <= 1.5:
                x *= 100
            if 0 < x < 80:
                low.append(r)
        if low:
            out.append({"level": "warn", "title": "需关注对象",
                        "text": "%d 项%s低于 80%%，建议优先排查" % (len(low), hc.get("title", "指标")),
                        "evidence": "逐行判断 %s < 80%% 后计数" % hc.get("title", "指标")})
        break
    for s in (view.get("summary") or [])[:4]:
        if s.get("sub") and _an_num(s.get("value")) > 0:
            out.append({"level": "info", "title": s.get("label", "核心指标"),
                        "text": "%s %s，%s" % (s.get("label", ""), s.get("value", ""),
                                            s.get("sub", "")),
                        "evidence": "来自本页概要指标卡"})
            break
    return out[:5]


class ViewFactory:
    def __init__(self, store: D.DataStore, iam, engine=None, tickets=None, lake=None,
                 notify=None, repo=None, dataflow=None, cmdb=None, ext=None):
        self.store = store
        self.iam = iam
        self.engine = engine
        self.tickets = tickets
        self.lake = lake
        self.notify = notify
        self.repo = repo
        self.dataflow = dataflow
        self.cmdb = cmdb
        self.ext = ext

    # ----- 路由 -----
    def build(self, username, tenant_id, module, sub, params=None):
        self._params = params or {}
        # 报表中心「汇总图表中心」：全站汇总图表统一入口
        if (module, sub) == ("report", "charts"):
            return {"type": "report-charts", "title": "汇总图表中心",
                    "desc": "各业务模块的柱状图、饼图、排行与趋势汇总图已集中到本页，"
                            "业务模块仅保留指标卡、明细表格与时序详情曲线。",
                    "generated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())}
        # V2 独立能力页：平台术语字典 / 日志检索 / 指标趋势 / 接入工作台
        frame = FRAME_VIEWS.get((module, sub))
        if frame:
            import urllib.parse as _up
            url, title = frame
            sys_name = _qval(self._params, "sys", "")
            if sys_name:
                url += ("&" if "?" in url else "?") + "sys=" + _up.quote(sys_name)
            return {"type": "frame", "src": url, "title": title}
        # 健康度：专属富视图（全系统总览 / 权重配置 / 健康分析 + 逐系统下钻）
        if module == "health":
            return {"type": "health", "focus": sub,
                    "title": {"overview": "业务系统健康总览", "model": "健康度权重配置",
                              "analysis": "健康度分析"}.get(sub, "健康度管理"),
                    "system": _qval(self._params, "system", ""),
                    "days": _qval(self._params, "days", "14")}
        # 控制台型子菜单没有对应 TableView builder，需先于 _empty 判定
        if module == "cmdb" and sub in CMDB_CONSOLE_SUBS:
            return {"type": "cmdb", "focus": sub,
                    "title": CMDB_CONSOLE_TITLES.get(sub, "CMDB"),
                    "ci": _qval(self._params, "ci", ""),
                    "tab": _qval(self._params, "tab", "")}
        focus = OPS_CONSOLE_SUBS.get((module, sub))
        if focus:
            # 部分控制台页按子菜单切换内置分区（任务中心 / 归档策略按数据类别）
            cat = _qval(self._params, "cat", "")
            if not cat:
                if module == "task":
                    cat = {"overview": "overview", "defs": "defs", "runs": "runs"}.get(sub, "overview")
                elif sub == "archive":
                    cat = {"log": "log", "alert": "alert", "metric": "metric"}.get(module, "log")
            return {"type": "sre" if module == "sre" else "ops", "focus": focus,
                    "title": OPS_CONSOLE_TITLES.get(focus, "运维控制台"),
                    "tab": _qval(self._params, "tab", ""), "cat": cat,
                    "ci": _qval(self._params, "ci", "")}
        key = f"{module}/{sub}"
        fn = getattr(self, f"v_{module}_{sub}", None)
        if fn is None:
            return self._empty(module, sub)
        if module == "screen":
            return {"type": "screen", "focus": sub, "title": "监控大屏"}
        try:
            v = fn(username, tenant_id, key)
            if (module, sub) in ANALYSIS_VIEWS:
                v = self._analysis_view(v, username, tenant_id, module, sub)
            # 行级操作补全（声明式清单，见 service/row_actions.py）
            from service.row_actions import apply as _row_actions
            v = _row_actions(module, sub, v)
            # summary 卡下钻补全（T2）：显式 drill 优先，未声明的卡兜底到本模块明细子菜单
            v = self._apply_summary_drills(module, v)
            # 业务模块不再展示汇总类图表，统一由报表中心承载；
            # 分析页的洞察已在 _analysis_view 中基于原始图表生成，不受影响。
            if module != "report":
                v["charts"] = []
                v["charts_moved"] = True
            return v
        except Exception as e:  # 容错，任意视图异常不至于 500
            return {"title": f"{module}/{sub}", "desc": "视图生成异常",
                    "summary": [], "charts": [], "columns": [], "rows": [],
                    "error": str(e)}

    def _apply_summary_drills(self, module, v):
        """summary 卡下钻补全（T2）。

        显式声明的 drill 优先（精确语义 + 筛选上下文；"drill": None 表示
        显式不可下钻，不会被兜底覆盖）；未声明的卡统一兜底到本模块明细
        子菜单（按 _DRILL_PREFER 优先级在侧栏入口中查找，找不到则保持
        不可点），保证下钻目标由后端契约下发，前端不再依赖命名猜测。
        """
        summary = v.get("summary")
        if not isinstance(summary, list) or not summary:
            return v
        try:
            from service.iam import MENU
            subs = next((m["sub"] for m in MENU if m.get("key") == module), None) or []
            fallback = next((p for p in _DRILL_PREFER
                             if any(s.get("key") == p for s in subs)), None)
            for c in summary:
                if not isinstance(c, dict):
                    continue
                if "drill" not in c and fallback:
                    c["drill"] = {"module": module, "sub": fallback}
        except Exception:
            pass  # MENU 不可用时保持原样（前端仍有 pickDetailSub 兜底）
        return v

    def report_chart_groups(self, username, tenant_id):
        """聚合各业务模块底层视图的汇总图表，供报表中心统一渲染。"""
        from service.iam import MENU_TITLES
        self._params = {}
        groups, total = [], 0
        for gname, sources in REPORT_CHART_SOURCES:
            charts, seen = [], set()
            for mod, sub in sources:
                fn = getattr(self, "v_%s_%s" % (mod, sub), None)
                if fn is None:
                    continue
                try:
                    v = fn(username, tenant_id, "%s/%s" % (mod, sub)) or {}
                except Exception:
                    continue
                src_title = MENU_TITLES.get("%s/%s" % (mod, sub),
                                            "%s / %s" % (mod, sub))
                for ch in (v.get("charts") or []):
                    if not isinstance(ch, dict):
                        continue
                    ck = (str(ch.get("title") or ""), str(ch.get("type") or ""))
                    if ck in seen or not ck[0]:
                        continue
                    seen.add(ck)
                    c = dict(ch)
                    c["source"] = src_title
                    c["source_view"] = "%s/%s" % (mod, sub)
                    c["group"] = gname
                    charts.append(c)
            if charts:
                groups.append({"title": gname, "charts": charts})
                total += len(charts)
        return {"groups": groups, "total": total,
                "generated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())}

    def _analysis_view(self, v, username, tenant, module, sub):
        """为分析与报表视图附加统一视觉契约所需的结构化信息。"""
        meta = ANALYSIS_VIEWS[(module, sub)]
        v["type"] = "analysis"
        v["badge"] = meta["badge"]
        v["group"] = meta["group"]
        v["source"] = meta["source"]
        v["generated"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        v["formulas"] = AN_FORMULAS_COMMON + meta.get("formulas", [])
        v["insights"] = _an_insights(v)
        try:
            v["scope"] = self.iam.data_scope_for(username, tenant).get("label", "全部数据")
        except Exception:
            v["scope"] = "全部数据"
        v["charts"] = v.get("charts") or []
        if not v.get("tables") and v.get("columns") and v.get("rows"):
            v["tables"] = [{"title": "明细数据", "columns": v["columns"], "rows": v["rows"]}]
        return v

    def _empty(self, module, sub):
        return {"title": f"{module}/{sub}", "desc": "暂未实现",
                "summary": [], "charts": [], "columns": [], "rows": []}

    # ----- 工作台（v2：全模块聚合 + 运行分析，由专属前端视图渲染） -----
    def v_workbench_overview(self, u, t, k):
        if self.ext:
            try:
                v = self.ext.workbench_v2(t, username=u)
                v["title"] = "智能运维工作台"
                return v
            except Exception as e:  # 聚合异常时回退到精简总览，工作台不白屏
                logger.exception("工作台聚合降级: %s", e)
        st = self.store.stats(t)
        dept = self.store.dept_summary(t)
        return {
            "type": "workbench-lite", "title": "运维总览",
            "desc": f"租户【{self.iam.tenants.get(t, t)}】整体态势（聚合服务降级）",
            "summary": [
                {"label": "接入系统", "value": str(st["systems"]), "trend": "100%", "sub": "已完成接入", "drill": _drill("cmdb", "assets")},
                {"label": "纳管指标", "value": f"{st['metrics']:,}", "trend": "↑", "sub": "累计接入", "drill": _drill("metric", "catalog")},
                {"label": "活跃告警", "value": str(st["alerts"]), "trend": "实时", "sub": "当前告警总数", "drill": _drill("alert", "console")},
                {"label": "异常系统", "value": str(st["abnormal"]), "trend": "需关注", "sub": "预警/告警/离线", "drill": _drill("health", "overview")},
            ],
            "charts": [
                {"type": "bar", "title": "各部门告警分布",
                 "labels": [d["dept"] for d in dept],
                 "values": [d["alerts"] for d in dept], "colors": [GREEN] * 5},
            ],
            "columns": [
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "systems", "title": "系统数", "type": "num"},
                {"key": "alerts", "title": "告警数", "type": "num"},
                {"key": "metrics", "title": "指标数", "type": "num"},
                {"key": "health", "title": "平均健康度", "type": "bar"},
            ],
            "rows": dept,
        }

    def _status_dist(self, t):
        ss = self.store.systems(t)
        d = {"正常": 0, "预警": 0, "告警": 0, "离线": 0}
        for s in ss:
            d[s.status] = d.get(s.status, 0) + 1
        return [d["正常"], d["预警"], d["告警"], d["离线"]]

    # ----- 告警管理（由真实规则引擎 / 工单流转驱动）-----
    def v_alert_list(self, u, t, k):
        self.engine.evaluate(t)
        alerts = self.engine.active_alerts(t)
        rows = []
        for a in alerts[:50]:
            rows.append({
                "id": a["id"], "system": a["system"], "dept": a["dept"],
                "rule": a["rule_name"], "metric": a["metric"],
                "value": a["value"], "level": a["level"], "status": a["status"],
                "ticket": a["ticket_id"] or "",
                "__actions": [{
                    "label": "建单", "method": "POST",
                    "api": "/api/ticket/create_from_alert",
                    "body": {"alert_id": a["id"], "tenant": t},
                    "color": "green",
                }] if not a["ticket_id"] else [],
            })
        st = self.engine.stats(t)
        by_level = st.get("by_level", {})
        top = sorted(self.store.systems(t), key=lambda s: s.alerts, reverse=True)[:10]
        return {
            "title": "告警列表（引擎实时求值）", "desc": f"租户【{self.iam.tenants.get(t, t)}】由规则引擎生成的活跃告警",
            "summary": [
                {"label": "活跃告警", "value": str(st["total"]), "trend": "实时", "sub": "引擎求值", "drill": _drill("alert", "console")},
                {"label": "紧急", "value": str(by_level.get("紧急", 0)), "trend": "关注", "sub": "", "drill": _drill("alert", "console", level="紧急")},
                {"label": "严重", "value": str(by_level.get("严重", 0)), "trend": "", "sub": "", "drill": _drill("alert", "console", level="严重")},
                {"label": "一般", "value": str(by_level.get("一般", 0)), "trend": "", "sub": "", "drill": _drill("alert", "console", level="一般")},
                {"label": "生效规则", "value": str(st["rules"]), "trend": "", "sub": "", "drill": _drill("alert", "rule")},
            ],
            "charts": [{"type": "bar", "title": "TOP10 系统原始告警数",
                        "labels": [s.name for s in top],
                        "values": [s.alerts for s in top],
                        "colors": [PALETTE[i % len(PALETTE)] for i in range(10)]}],
            "columns": [
                {"key": "id", "title": "告警ID", "type": "text"},
                {"key": "system", "title": "系统", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "rule", "title": "触发规则", "type": "text"},
                {"key": "value", "title": "实测值", "type": "num"},
                {"key": "level", "title": "级别", "type": "level"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
        }

    def v_alert_rule(self, u, t, k):
        rules = self.engine.list_rules()
        depts = [d["dept"] for d in self.store.dept_summary(t)] + ["all"]
        metric_opts = [{"value": m, "label": l} for m, l in METRIC_LABEL_FALLBACK.items()]
        rows = []
        for r in rules:
            rows.append({
                "name": r["name"], "target": r["target"], "metric": METRIC_LABEL_FALLBACK.get(r["metric"], r["metric"]),
                "threshold": f"{r['op']} {r['threshold']}{'%' if r['metric']=='health' else ''}",
                "level": r["level"], "enabled": "启用" if r["enabled"] else "停用",
                "__actions": [
                    {"label": "编辑", "color": "green", "method": "POST",
                     "api": "/api/engine/rule/update",
                     "body": {"id": r["id"]},
                     "target": "form",
                     "form": [
                         {"name": "id", "type": "hidden", "value": r["id"]},
                         {"name": "name", "label": "规则名称", "type": "text", "value": r["name"], "required": True},
                         {"name": "target", "label": "适用对象", "type": "select", "value": r["target"],
                          "options": depts},
                         {"name": "metric", "label": "指标", "type": "select", "value": r["metric"],
                          "options": [o["value"] for o in metric_opts]},
                         {"name": "op", "label": "运算符", "type": "select", "value": r["op"],
                          "options": [">", ">=", "<", "<=", "==", "!="]},
                         {"name": "threshold", "label": "阈值", "type": "number", "value": r["threshold"]},
                         {"name": "level", "label": "级别", "type": "select", "value": r["level"],
                          "options": ["紧急", "严重", "一般", "提示"]},
                         {"name": "enabled", "label": "启用", "type": "select", "value": "启用" if r["enabled"] else "停用",
                          "options": ["启用", "停用"]},
                     ]},
                    {"label": "停用" if r["enabled"] else "启用", "method": "POST",
                     "api": "/api/engine/rule/toggle",
                     "body": {"id": r["id"], "enabled": not r["enabled"]},
                     "color": "green" if not r["enabled"] else "amber"},
                    {"label": "删除", "method": "POST", "api": "/api/engine/rule/delete",
                     "body": {"id": r["id"]}, "color": "amber", "confirm": "确认删除该规则？"},
                ],
            })
        enabled = sum(1 for r in rules if r["enabled"])
        new_form = [
            {"name": "name", "label": "规则名称", "type": "text", "required": True},
            {"name": "target", "label": "适用对象", "type": "select", "value": "all", "options": depts},
            {"name": "metric", "label": "指标", "type": "select", "value": "alerts",
             "options": [o["value"] for o in metric_opts]},
            {"name": "op", "label": "运算符", "type": "select", "value": ">", "options": [">", ">=", "<", "<=", "==", "!="]},
            {"name": "threshold", "label": "阈值", "type": "number", "value": 100},
            {"name": "level", "label": "级别", "type": "select", "value": "一般", "options": ["紧急", "严重", "一般", "提示"]},
        ]
        return {
            "title": "告警规则（引擎规则库）", "desc": "规则引擎对 sysState 指标实时求值；支持新建 / 编辑 / 启停 / 删除",
            "summary": [
                {"label": "规则总数", "value": str(len(rules)), "trend": "", "sub": "", "drill": _drill("alert", "console")},
                {"label": "启用", "value": str(enabled), "trend": "", "sub": "", "drill": None},
                {"label": "停用", "value": str(len(rules) - enabled), "trend": "", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "name", "title": "规则名称", "type": "text"},
                {"key": "target", "title": "适用对象", "type": "text"},
                {"key": "metric", "title": "指标", "type": "text"},
                {"key": "threshold", "title": "阈值", "type": "text"},
                {"key": "level", "title": "级别", "type": "level"},
                {"key": "enabled", "title": "状态", "type": "status"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
            "actions": [{"label": "新建规则", "kind": "primary", "target": "form",
                         "api": "/api/engine/rule", "method": "POST", "form": new_form}],
        }

    def v_alert_subscribe(self, u, t, k):
        rules = self.engine.list_rules()
        channels = self.notify.list_channels()
        subs = self.notify.list_subs()
        notifs = self.notify.list_notifications(t, 12)

        rule_opts = [{"value": r["id"], "label": r["name"]} for r in rules]
        rule_opts.insert(0, {"value": "", "label": "全部规则"})
        chan_opts = [{"value": c["id"], "label": "%s（%s）" % (c["name"], c["ctype"])} for c in channels]
        level_opts = ["all", "紧急", "严重", "一般", "提示"]
        freq_opts = ["实时", "每5分钟", "每30分钟", "每日汇总"]

        rows = []
        for s in subs:
            rows.append({
                "name": s["name"], "rule": s.get("rule_name") or "全部规则",
                "channel": s.get("channel_name") or "-", "receiver": s.get("receiver", "-"),
                "level_filter": s.get("level_filter", "all"),
                "freq": s.get("freq", "实时"), "enabled": "启用" if s.get("enabled") else "停用",
                "__actions": [
                    {"label": "编辑", "color": "green", "method": "POST",
                     "api": "/api/notify/sub", "body": {"id": s["id"]}, "target": "form",
                     "form": [
                         {"name": "id", "type": "hidden", "value": s["id"]},
                         {"name": "name", "label": "订阅名称", "type": "text", "value": s["name"], "required": True},
                         {"name": "rule_id", "label": "关联规则", "type": "select", "value": s.get("rule_id", ""), "options": [o["value"] for o in rule_opts]},
                         {"name": "channel_id", "label": "通知渠道", "type": "select", "value": s.get("channel_id", ""), "options": [o["value"] for o in chan_opts]},
                         {"name": "receiver", "label": "接收人", "type": "text", "value": s.get("receiver", ""), "required": True},
                         {"name": "level_filter", "label": "级别过滤", "type": "select", "value": s.get("level_filter", "all"), "options": level_opts},
                         {"name": "freq", "label": "频率", "type": "select", "value": s.get("freq", "实时"), "options": freq_opts},
                         {"name": "enabled", "label": "启用", "type": "select", "value": "启用" if s.get("enabled") else "停用", "options": ["启用", "停用"]},
                     ]},
                    {"label": "停用" if s.get("enabled") else "启用", "color": "green" if not s.get("enabled") else "amber",
                     "method": "POST", "api": "/api/notify/sub/toggle",
                     "body": {"id": s["id"], "enabled": not s.get("enabled")}},
                    {"label": "删除", "color": "amber", "method": "POST", "api": "/api/notify/sub/delete",
                     "body": {"id": s["id"]}, "confirm": "确认删除该订阅？"},
                ],
            })

        new_form = [
            {"name": "name", "label": "订阅名称", "type": "text", "required": True},
            {"name": "rule_id", "label": "关联规则", "type": "select", "value": "", "options": [o["value"] for o in rule_opts]},
            {"name": "channel_id", "label": "通知渠道", "type": "select", "value": chan_opts[0]["value"] if chan_opts else "", "options": [o["value"] for o in chan_opts]},
            {"name": "receiver", "label": "接收人", "type": "text", "required": True},
            {"name": "level_filter", "label": "级别过滤", "type": "select", "value": "all", "options": level_opts},
            {"name": "freq", "label": "频率", "type": "select", "value": "实时", "options": freq_opts},
        ]

        notif_rows = []
        for n in notifs:
            notif_rows.append({
                "ts": time.strftime("%Y-%m-%d %H:%M", time.localtime(n["ts"])),
                "level": n.get("level", ""), "system": n.get("system", ""),
                "channel": n.get("channel", ""), "receiver": n.get("receiver", ""),
                "rule": n.get("rule", ""),
            })

        return {
            "title": "告警订阅（通知策略）", "desc": "将告警按规则/级别分发给指定渠道与接收人；订阅命中后实时生成通知记录",
            "summary": [
                {"label": "订阅策略", "value": str(len(subs)), "trend": "", "sub": "", "drill": None},
                {"label": "通知渠道", "value": str(len(channels)), "trend": "", "sub": "邮件/短信/企微/钉钉", "drill": _drill("alert", "channel")},
                {"label": "已发通知", "value": str(len(self.notify.list_notifications(t))), "trend": "累计", "sub": "本租户", "drill": None},
            ],
            "tables": [
                {"title": "告警订阅策略", "columns": [
                    {"key": "name", "title": "订阅名称", "type": "text"},
                    {"key": "rule", "title": "关联规则", "type": "text"},
                    {"key": "channel", "title": "渠道", "type": "text"},
                    {"key": "receiver", "title": "接收人", "type": "text"},
                    {"key": "level_filter", "title": "级别过滤", "type": "text"},
                    {"key": "freq", "title": "频率", "type": "text"},
                    {"key": "enabled", "title": "状态", "type": "status"},
                    {"key": "__action", "title": "操作", "type": "action"},
                ], "rows": rows},
                {"title": "最近通知记录", "columns": [
                    {"key": "ts", "title": "时间", "type": "text"},
                    {"key": "level", "title": "级别", "type": "level"},
                    {"key": "system", "title": "系统", "type": "text"},
                    {"key": "channel", "title": "渠道", "type": "text"},
                    {"key": "receiver", "title": "接收人", "type": "text"},
                    {"key": "rule", "title": "触发规则", "type": "text"},
                ], "rows": notif_rows},
            ],
            "actions": [{"label": "新建订阅", "kind": "primary", "target": "form",
                         "api": "/api/notify/sub", "method": "POST", "form": new_form}],
        }

    def v_alert_channel(self, u, t, k):
        channels = self.notify.list_channels()
        rows = []
        for c in channels:
            cfg = c.get("config", {}) or {}
            # config 可能是 JSON 字符串（不同持久化后端返回形态不同），需兼容
            if isinstance(cfg, dict):
                cfg_str = "、".join("%s=%s" % (kk, vv) for kk, vv in cfg.items()) if cfg else "（未配置）"
            else:
                cfg_str = str(cfg) if cfg else "（未配置）"
            rows.append({
                "name": c["name"], "ctype": c["ctype"], "cfg": cfg_str,
                "enabled": "启用" if c.get("enabled") else "停用",
                "__actions": [
                    {"label": "测试", "color": "green", "method": "POST",
                     "api": "/api/notify/channel/test", "body": {"id": c["id"]}},
                    {"label": "停用" if c.get("enabled") else "启用", "color": "green" if not c.get("enabled") else "amber",
                     "method": "POST", "api": "/api/notify/channel/toggle",
                     "body": {"id": c["id"], "enabled": not c.get("enabled")}},
                    {"label": "删除", "color": "amber", "method": "POST", "api": "/api/notify/channel/delete",
                     "body": {"id": c["id"]}, "confirm": "确认删除该渠道？会同步移除引用它的订阅"},
                ],
            })
        new_form = [
            {"name": "name", "label": "渠道名称", "type": "text", "required": True},
            {"name": "ctype", "label": "渠道类型", "type": "select", "value": "邮件", "options": ["邮件", "短信", "钉钉", "企业微信"]},
            {"name": "config", "label": "配置(JSON)", "type": "textarea",
             "value": '{"server":"smtp.example.com","from":"ops@example.com"}'},
        ]
        return {
            "title": "通知渠道配置", "desc": "告警分发渠道（邮件/短信/钉钉/企业微信）；支持连通性测试与启停",
            "summary": [
                {"label": "渠道总数", "value": str(len(channels)), "trend": "", "sub": "", "drill": None},
                {"label": "启用", "value": str(sum(1 for c in channels if c.get("enabled"))), "trend": "", "sub": "", "drill": None},
                {"label": "停用", "value": str(sum(1 for c in channels if not c.get("enabled"))), "trend": "", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "name", "title": "渠道名称", "type": "text"},
                {"key": "ctype", "title": "类型", "type": "text"},
                {"key": "cfg", "title": "配置", "type": "text"},
                {"key": "enabled", "title": "状态", "type": "status"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
            "actions": [{"label": "新建渠道", "kind": "primary", "target": "form",
                         "api": "/api/notify/channel", "method": "POST", "form": new_form}],
        }

    def v_alert_silence(self, u, t, k):
        silences = self.engine.list_silences()
        now = time.time()
        sys_names = [s.name for s in self.store.systems(t)]
        depts = [d["dept"] for d in self.store.dept_summary(t)]
        rows = []
        for s in silences:
            active = s.get("start_ts", 0) <= now <= s.get("end_ts", 0)
            start = time.strftime("%m-%d %H:%M", time.localtime(s.get("start_ts", now)))
            end = time.strftime("%m-%d %H:%M", time.localtime(s.get("end_ts", now)))
            scope = {"all": "全局", "dept": "部门:%s" % s.get("scope_value", ""),
                     "system": "系统:%s" % s.get("scope_value", "")}.get(s.get("scope_type", "all"), "全局")
            rows.append({
                "name": s["name"], "scope": scope, "level": s.get("level_filter", "all"),
                "window": "%s ~ %s" % (start, end), "status": "生效中" if active else "未生效",
                "reason": s.get("reason", ""),
                "__actions": [{"label": "删除", "color": "amber", "method": "POST",
                               "api": "/api/alert/silence/delete", "body": {"id": s["id"]},
                               "confirm": "确认删除该静默窗口？"}],
            })
        new_form = [
            {"name": "name", "label": "静默名称", "type": "text", "required": True},
            {"name": "scope_type", "label": "作用域", "type": "select", "value": "system", "options": ["all", "dept", "system"]},
            {"name": "scope_value", "label": "作用对象(全局留空/部门名/系统名)", "type": "text", "value": sys_names[0] if sys_names else ""},
            {"name": "level_filter", "label": "级别过滤", "type": "select", "value": "all", "options": ["all", "紧急", "严重", "一般", "提示"]},
            {"name": "window_minutes", "label": "持续时长(分钟)", "type": "number", "value": 60},
            {"name": "reason", "label": "原因", "type": "text", "value": "计划内维护"},
        ]
        return {
            "title": "静默/维护窗口", "desc": "在指定时间窗内对系统/部门/全局抑制告警，避免误报与维护噪声；引擎求值实时生效",
            "summary": [
                {"label": "静默窗口", "value": str(len(silences)), "trend": "", "sub": "", "drill": None},
                {"label": "当前生效", "value": str(sum(1 for s in silences
                              if s.get("start_ts", 0) <= now <= s.get("end_ts", 0))), "trend": "", "sub": "", "drill": _drill("alert", "console")},
                {"label": "被抑制告警", "value": str(self.engine.silenced_count), "trend": "最近求值", "sub": "", "drill": _drill("alert", "console")},
            ],
            "columns": [
                {"key": "name", "title": "名称", "type": "text"},
                {"key": "scope", "title": "作用域", "type": "text"},
                {"key": "level", "title": "级别", "type": "text"},
                {"key": "window", "title": "时间窗", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "reason", "title": "原因", "type": "text"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
            "actions": [{"label": "新建静默窗口", "kind": "primary", "target": "form",
                         "api": "/api/alert/silence", "method": "POST", "form": new_form}],
        }

    def v_alert_stats(self, u, t, k):
        self.engine.evaluate(t)
        st = self.engine.stats(t)
        by_level = st.get("by_level", {})
        dept = self.store.dept_summary(t)
        # 引擎活跃告警的部门分布
        alerts = self.engine.active_alerts(t)
        dept_alert = {}
        for a in alerts:
            dept_alert[a["dept"]] = dept_alert.get(a["dept"], 0) + 1
        rows = [{"dept": d["dept"], "systems": d["systems"],
                 "active_alerts": dept_alert.get(d["dept"], 0),
                 "health": d["health"]} for d in dept]
        return {
            "title": "告警统计（引擎）", "desc": "告警级别与部门维度统计（来自规则引擎）",
            "summary": [
                {"label": "活跃告警", "value": str(st["total"]), "trend": "实时", "sub": "", "drill": _drill("alert", "console")},
                {"label": "紧急", "value": str(by_level.get("紧急", 0)), "trend": "关注", "sub": "", "drill": _drill("alert", "console", level="紧急")},
                {"label": "严重", "value": str(by_level.get("严重", 0)), "trend": "", "sub": "", "drill": _drill("alert", "console", level="严重")},
                {"label": "一般", "value": str(by_level.get("一般", 0)), "trend": "", "sub": "", "drill": _drill("alert", "console", level="一般")},
            ],
            "charts": [
                {"type": "pie", "title": "告警级别分布", "labels": ["紧急", "严重", "一般"],
                 "values": [by_level.get("紧急", 0), by_level.get("严重", 0), by_level.get("一般", 0)],
                 "colors": ["#E84C3D", "#E67E22", "#F2C94C"]},
                {"type": "bar", "title": "部门活跃告警", "labels": [d["dept"] for d in dept],
                 "values": [dept_alert.get(d["dept"], 0) for d in dept], "colors": [GREEN] * 5},
            ],
            "columns": [
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "systems", "title": "系统数", "type": "num"},
                {"key": "active_alerts", "title": "活跃告警", "type": "num"},
                {"key": "health", "title": "平均健康度", "type": "bar"},
            ],
            "rows": rows,
        }

    def v_alert_analysis(self, u, t, k):
        """告警分析：基于真实数据的多维告警可视化（TOP10 / 状态 / 级别 / 趋势 / 部门）。"""
        self.engine.evaluate(t)
        st = self.engine.stats(t)
        by_level = st.get("by_level", {})
        top = self.store.top10_by_alerts(t)            # [SysState] 按告警数降序
        dept = self.store.dept_summary(t)
        ss = self.store.systems(t)
        abnormal = sum(1 for s in ss if s.status in ("预警", "告警", "离线"))
        # 工单处置率
        tks = self.tickets.list(t) if self.tickets else []
        resolved = sum(1 for x in tks if x.get("status") in ("已关闭", "已恢复"))
        resolve_rate = round(resolved / len(tks) * 100, 1) if tks else 0.0

        # 今日告警趋势（ClickHouse 真实小时聚合，失败降级为引擎总量单点）
        hours, a_vals = [], []
        try:
            ch = _ch_client()
            if ch:
                rows = ch.query(
                    "SELECT toHour(toDateTime(ts / 1000)) AS hh, count() "
                    "FROM ops.alerts GROUP BY hh ORDER BY hh").result_rows
                for hh, c in rows:
                    hours.append(f"{int(hh):02d}:00")
                    a_vals.append(int(c))
        except Exception as e:
            logger.warning("告警分析-趋势查询失败: %s", e)
            if _ch_conn_error(e):
                _ch_down()
        if len(hours) < 2:
            # 主库回退：取近 24h 告警事件时间戳，在 Python 内按小时聚合（SQLite/MySQL 通用）
            buckets = [0] * 24
            now_ts = time.time()
            try:
                rows = self.repo._q(
                    "SELECT ts FROM ext_alert_events WHERE tenant=? AND ts>=? "
                    "ORDER BY ts DESC LIMIT 5000", (t, now_ts - 24 * 3600)) or []
                for r in rows:
                    idx = int((now_ts - float(r.get("ts") or 0)) // 3600)
                    if 0 <= idx < 24:
                        buckets[23 - idx] += 1
            except Exception as e:
                logger.warning("告警分析-主库趋势降级: %s", e)
            if sum(buckets) > 0:
                hours = ["%02d:00" % ((time.localtime(now_ts).tm_hour - 23 + i) % 24)
                         for i in range(24)]
                a_vals = buckets
            else:
                hours, a_vals = ["%02d:00" % h for h in range(24)], [0] * 24
                a_vals[-1] = int(_an_num(st.get("total")))

        status_dist = self._status_dist(t)

        return {
            "title": "告警分析", "desc": "基于真实引擎 / 数据底座的多维告警可视化（TOP10 · 状态 · 级别 · 趋势 · 部门）",
            "summary": [
                {"label": "活跃告警", "value": str(st["total"]), "trend": "实时", "sub": "引擎触发", "drill": _drill("alert", "console")},
                {"label": "紧急/严重/一般", "value": "%d/%d/%d" % (
                    by_level.get("紧急", 0), by_level.get("严重", 0), by_level.get("一般", 0)),
                 "trend": "级别分布", "sub": "", "drill": _drill("alert", "console")},
                {"label": "告警系统数", "value": str(abnormal), "trend": "需关注", "sub": "预警/告警/离线", "drill": _drill("health", "overview")},
                {"label": "工单处置率", "value": "%.1f%%" % resolve_rate,
                 "trend": "%d/%d" % (resolved, len(tks)), "sub": "已处置/总数", "drill": _drill("alert", "ticket")},
            ],
            "charts": [
                {"type": "bar", "title": "TOP10 业务系统告警数",
                 "labels": [s.name for s in top], "values": [s.alerts for s in top],
                 "colors": [PALETTE[i % len(PALETTE)] for i in range(len(top))]},
                {"type": "pie", "title": "系统状态分布",
                 "labels": ["正常", "预警", "告警", "离线"], "values": status_dist,
                 "colors": [GREEN, "#FF9F40", "#E84C3D", "#95A5A6"]},
                {"type": "pie", "title": "告警级别分布",
                 "labels": ["紧急", "严重", "一般"],
                 "values": [by_level.get("紧急", 0), by_level.get("严重", 0), by_level.get("一般", 0)],
                 "colors": ["#E84C3D", "#E67E22", "#F2C94C"]},
                {"type": "line", "title": "今日告警趋势（按小时）", "labels": hours, "values": a_vals,
                 "colors": ["#E84C3D"]},
            ],
            "tables": [
                {"title": "告警 TOP10 业务系统", "columns": [
                    {"key": "rank", "title": "排名", "type": "num"},
                    {"key": "system", "title": "业务系统", "type": "text"},
                    {"key": "dept", "title": "归属部门", "type": "text"},
                    {"key": "alerts", "title": "告警数", "type": "num"},
                    {"key": "metrics", "title": "指标数", "type": "num"},
                    {"key": "status", "title": "状态", "type": "status"},
                    {"key": "health", "title": "健康度", "type": "bar"},
                ], "rows": [{"rank": i, "system": s.name, "dept": s.dept,
                             "alerts": s.alerts, "metrics": s.metrics,
                             "status": s.status, "health": s.health} for i, s in enumerate(top, 1)]},
                {"title": "各部门告警与处置", "columns": [
                    {"key": "dept", "title": "部门", "type": "text"},
                    {"key": "systems", "title": "系统数", "type": "num"},
                    {"key": "alerts", "title": "告警数", "type": "num"},
                    {"key": "metrics", "title": "指标数", "type": "num"},
                    {"key": "health", "title": "平均健康度", "type": "bar"},
                ], "rows": dept},
            ],
        }

    def v_alert_ticket(self, u, t, k):
        import time as _t
        tickets = self.tickets.list(t)
        rows = []
        for tk in tickets:
            created = tk.get("created")
            if isinstance(created, (int, float)):
                created = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(created))
            rows.append({
                "id": tk["id"], "title": tk["title"], "system": tk["system"],
                "level": tk["level"], "owner": tk["owner"], "status": tk["status"],
                "created": created,
                "__actions": [{
                    "label": nxt, "method": "POST", "api": "/api/ticket/transition",
                    "body": {"id": tk["id"], "to": nxt, "by": u}, "color": "green",
                } for nxt in tk.get("next", [])],
            })
        return {
            "title": "告警工单（流转状态机）", "desc": "受控状态迁移：待处理→处理中→已恢复→已关闭",
            "summary": [
                {"label": "工单总数", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "待处理", "value": str(sum(1 for r in rows if r["status"] == "待处理")), "trend": "", "sub": "", "drill": None},
                {"label": "处理中", "value": str(sum(1 for r in rows if r["status"] == "处理中")), "trend": "", "sub": "", "drill": None},
                {"label": "已关闭", "value": str(sum(1 for r in rows if r["status"] == "已关闭")), "trend": "", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "id", "title": "工单号", "type": "text"},
                {"key": "title", "title": "标题", "type": "text"},
                {"key": "system", "title": "系统", "type": "text"},
                {"key": "level", "title": "级别", "type": "level"},
                {"key": "owner", "title": "负责人", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "created", "title": "创建时间", "type": "text"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
        }

    # ----- 日志管理 -----
    def v_log_search(self, u, t, k):
        """日志检索：读取 ext_logs 真实日志，支持 q/level/system 参数与结构化字段。"""
        if not self.ext:
            return self._empty("log", "search")
        q = _qval(self._params, "q", "")
        level = _qval(self._params, "level", "")
        system = _qval(self._params, "system", "")
        res = self.ext.log_query(t, {"q": q, "level": level, "system": system, "limit": 60})
        st = self.ext.log_stats(t)
        rows = []
        for r in res["rows"]:
            f = r.get("fields") or {}
            rows.append({
                "time": r["time"], "system": r["system"], "level": r["level"],
                "msg": r["message"][:160], "host": r["host"],
                "service": r["service"], "trace_id": r["trace_id"],
                "http_status": f.get("http_status", ""),
                "duration_ms": f.get("duration_ms", ""),
                "err_code": f.get("err_code", ""),
                "api": f.get("api", ""),
            })
        by_level = res["facets"].get("level") or []
        labels = [x["value"] for x in by_level] or ["INFO", "WARN", "ERROR", "DEBUG"]
        values = [x["count"] for x in by_level] or [0, 0, 0, 0]
        hist = res["histogram"][-12:]
        return {
            "title": "日志检索（真实日志）",
            "desc": "来自日志中心 ext_logs 的真实接入数据；支持结构化查询语法 "
                    "level:ERROR / http_status>=500 / err_code:ETIMEOUT / 超时",
            "summary": [
                {"label": "日志总量", "value": f"{st['total']:,}", "trend": "近24h", "sub": "真实落库", "drill": _drill("log", "analysis")},
                {"label": "命中结果", "value": str(res["total"]), "trend": q or "全部", "sub": "当前查询", "drill": None},
                {"label": "ERROR/FATAL", "value": str(st["errors"]), "trend": "关注", "sub": "需治理", "drill": _drill("log", "search", level="ERROR")},
                {"label": "活跃采集源", "value": str(st["active_sources"]), "trend": "", "sub": f"共 {st['sources']} 个", "drill": _drill("task", "ingest")},
                {"label": "增量批次", "value": str(st["batches"]), "trend": "", "sub": f"累计 {st['ingested']} 条", "drill": _drill("task", "ingest")},
            ],
            "charts": [
                {"type": "pie", "title": "日志级别占比", "labels": labels,
                 "values": values, "colors": [GREEN, "#FF9F40", "#E84C3D", "#4A90D9", "#9B59B6"]},
                {"type": "bar", "title": "日志量时间分布（含 ERROR）",
                 "labels": [x["time"] for x in hist],
                 "values": [x["total"] for x in hist], "colors": [GREEN] * len(hist)},
            ],
            "columns": [
                {"key": "time", "title": "时间", "type": "text"},
                {"key": "system", "title": "系统", "type": "text"},
                {"key": "level", "title": "级别", "type": "level"},
                {"key": "msg", "title": "内容", "type": "text"},
                {"key": "host", "title": "主机", "type": "text"},
                {"key": "http_status", "title": "状态码", "type": "num"},
                {"key": "duration_ms", "title": "耗时(ms)", "type": "num"},
                {"key": "err_code", "title": "错误码", "type": "text"},
                {"key": "api", "title": "接口", "type": "text"},
                {"key": "trace_id", "title": "TraceID", "type": "text"},
            ],
            "rows": rows,
        }

    def v_log_collect(self, u, t, k):
        rng = _rng(t, k)
        rows = []
        for i in range(10):
            rows.append({
                "name": f"采集任务-{i+1:02d}",
                "source": rng.pick(["/var/log/app", "Kafka-topic", "Syslog", "容器stdout"]),
                "type": rng.pick(["文件", "消息队列", "Syslog", "容器"]),
                "freq": rng.pick(["实时", "10s", "1m"]),
                "status": rng.pick(["正常", "正常", "异常"]),
                "rate": f"{rng.range(100,9000)}/s",
            })
        return {
            "title": "采集配置", "desc": "日志采集任务配置",
            "summary": [
                {"label": "采集任务", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "正常", "value": str(sum(1 for r in rows if r["status"] == "正常")), "trend": "", "sub": "", "drill": None},
                {"label": "异常", "value": str(sum(1 for r in rows if r["status"] == "异常")), "trend": "关注", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "name", "title": "任务", "type": "text"},
                {"key": "source", "title": "数据源", "type": "text"},
                {"key": "type", "title": "类型", "type": "text"},
                {"key": "freq", "title": "频率", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "rate", "title": "速率", "type": "text"},
            ],
            "rows": rows,
        }

    def v_log_analysis(self, u, t, k):
        """日志分析：基于 ext_logs 真实日志的级别 / 系统 / 时段 / 异常模式多维分析。"""
        scope = {}
        try:
            scope = self.iam.data_scope_for(u, t)
        except Exception:
            pass
        raw = []
        try:
            raw = self.repo._q(
                "SELECT ts, `system`, dept, `level`, message FROM ext_logs "
                "WHERE tenant=? ORDER BY ts DESC LIMIT 3000", (t,)) or []
        except Exception as e:
            logger.warning("日志分析查询降级: %s", e)
        if scope and hasattr(self.iam, "scope_allows"):
            raw = [r for r in raw if self.iam.scope_allows(
                scope, dept=r.get("dept") or "", system=r.get("system") or "", tenant=t)]
        by_level, by_sys, by_hour, patterns = {}, {}, {}, {}
        for r in raw:
            lv = str(r.get("level") or "UNKNOWN")
            sysname = str(r.get("system") or "-")
            by_level[lv] = by_level.get(lv, 0) + 1
            by_sys[sysname] = by_sys.get(sysname, 0) + 1
            try:
                hh = time.strftime("%H", time.localtime(float(r.get("ts") or 0)))
            except Exception:
                hh = "00"
            by_hour[hh] = by_hour.get(hh, 0) + 1
            if lv in ("ERROR", "FATAL"):
                msg = str(r.get("message") or "")
                # 异常模式模板：去掉数字/ID/耗时，提取稳定的错误短语
                import re as _re
                tpl = _re.sub(r"\d+(\.\d+)?(ms|s)?", "<N>", msg)
                tpl = _re.sub(r"[0-9a-fA-F]{8,}", "<ID>", tpl)
                tpl = (tpl or "未知异常")[:38]
                patterns[tpl] = patterns.get(tpl, 0) + 1
        errors = by_level.get("ERROR", 0) + by_level.get("FATAL", 0)
        total = len(raw) or 1
        level_order = ["FATAL", "ERROR", "WARN", "INFO", "DEBUG"]
        levels = [x for x in level_order if by_level.get(x)] + \
                 [x for x in by_level if x not in level_order]
        top_sys = sorted(by_sys.items(), key=lambda kv: -kv[1])[:10]
        hours = sorted(by_hour.keys())
        top_pat = sorted(patterns.items(), key=lambda kv: -kv[1])[:12]
        rows = [{
            "rank": i, "pattern": p, "hits": n,
            "share": round(n / max(1, errors) * 100, 1),
            "level": "ERROR" if n >= 5 else "WARN",
            "conclusion": "建议立即排查" if n >= max(10, errors * 0.2) else
                          ("建议配置告警规则" if n >= 3 else "属正常波动"),
        } for i, (p, n) in enumerate(top_pat, 1)]
        return {
            "title": "日志分析",
            "desc": "基于真实日志库的级别结构、系统分布、时段热力与异常模式聚类（按当前数据权限过滤）",
            "summary": [
                {"label": "样本日志", "value": f"{len(raw):,}", "trend": "近 3000 条", "sub": "真实日志库", "drill": _drill("log", "search")},
                {"label": "错误日志", "value": f"{errors:,}", "trend": "需关注" if errors else "正常",
                 "sub": "%.1f%% 错误率" % (errors / total * 100), "drill": _drill("log", "search", level="ERROR")},
                {"label": "涉及系统", "value": str(len(by_sys)), "trend": "覆盖", "sub": "系统维度", "drill": _drill("log", "search")},
                {"label": "异常模式", "value": str(len(patterns)), "trend": "聚类", "sub": "模板去重后", "drill": _drill("log", "search")},
            ],
            "charts": [
                {"type": "pie", "title": "日志级别分布", "labels": levels,
                 "values": [by_level[x] for x in levels],
                 "colors": ["#E84C3D", "#FF9F40", "#F2C94C", GREEN, "#4A90D9", "#95A5A6"]},
                {"type": "bar", "title": "TOP10 系统日志量", "labels": [x[0] for x in top_sys],
                 "values": [x[1] for x in top_sys], "colors": [GREEN] * 10},
                {"type": "line", "title": "24 小时日志量分布", "labels": [h + ":00" for h in hours],
                 "values": [by_hour[h] for h in hours], "colors": [GREEN]},
            ],
            "tables": [
                {"title": "异常模式聚类 TOP12", "columns": [
                    {"key": "rank", "title": "排名", "type": "num"},
                    {"key": "pattern", "title": "异常模式模板", "type": "text"},
                    {"key": "hits", "title": "命中数", "type": "num"},
                    {"key": "share", "title": "占错误比(%)", "type": "num"},
                    {"key": "level", "title": "级别", "type": "level"},
                    {"key": "conclusion", "title": "处置建议", "type": "text"},
                ], "rows": rows},
                {"title": "系统日志量明细", "columns": [
                    {"key": "system", "title": "业务系统", "type": "text"},
                    {"key": "logs", "title": "日志量", "type": "num"},
                    {"key": "share", "title": "占比(%)", "type": "num"},
                ], "rows": [{"system": s, "logs": n, "share": round(n / total * 100, 1)}
                            for s, n in top_sys]},
            ],
        }

    def v_log_archive(self, u, t, k):
        rng = _rng(t, k)
        rows = []
        for i in range(8):
            rows.append({
                "batch": f"ARCH-202610{i+1}",
                "range": f"2026-10-{i+1:02d}~10-{i+2:02d}",
                "system": rng.pick(self.store.systems(t)).name,
                "size": f"{rng.range(1,50)}.{rng.range(0,9)}GB",
                "keep": rng.pick(["90天", "180天", "永久"]),
            })
        return {
            "title": "日志归档", "desc": "历史日志归档与留存策略",
            "summary": [
                {"label": "归档批次", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "占用存储", "value": f"{rng.range(50,400)}GB", "trend": "", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "batch", "title": "批次", "type": "text"},
                {"key": "range", "title": "时间范围", "type": "text"},
                {"key": "system", "title": "系统", "type": "text"},
                {"key": "size", "title": "大小", "type": "text"},
                {"key": "keep", "title": "保留期", "type": "text"},
            ],
            "rows": rows,
        }

    # ----- 指标管理 -----
    def v_metric_overview(self, u, t, k):
        dept = self.store.dept_summary(t)
        ss = self.store.systems(t)
        abnormal_metrics = sum(s.metrics for s in ss if s.status in ("告警", "离线"))
        return {
            "title": "指标总览", "desc": "纳管指标与采集健康度（数据底座真实值）",
            "summary": [
                {"label": "纳管指标", "value": f"{self.store.total_metrics(t):,}", "trend": "↑", "sub": "累计接入", "drill": _drill("metric", "catalog")},
                {"label": "今日采集", "value": f"{self.store.total_metrics(t)//30:,}", "trend": "日", "sub": "估算", "drill": _drill("task", "ingest")},
                {"label": "异常指标", "value": f"{abnormal_metrics:,}", "trend": "关注", "sub": "异常系统持有", "drill": _drill("metric", "catalog")},
                {"label": "采集覆盖率", "value": "100%", "trend": "", "sub": "全量接入", "drill": _drill("task", "ingest")},
            ],
            "charts": [{"type": "bar", "title": "各部门指标数", "labels": [d["dept"] for d in dept],
                        "values": [d["metrics"] for d in dept], "colors": [GREEN] * 5}],
            "columns": [
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "metrics", "title": "指标数", "type": "num"},
                {"key": "systems", "title": "系统数", "type": "num"},
                {"key": "health", "title": "平均健康度", "type": "bar"},
            ],
            "rows": dept,
        }

    def v_metric_manage(self, u, t, k):
        """指标目录：按系统维度的真实指标元数据中心（ClickHouse 实时聚合）。"""
        rows = []
        try:
            ch = _ch_client()
            if ch:
                data = ch.query("""SELECT m.system, m.dept, count() AS mcnt,
                        round(avg(m.health) * 100, 1) AS hp,
                        round(avg(m.value), 1) AS v,
                        a.al AS alarms
                    FROM ops.metrics m
                    LEFT JOIN (SELECT system, count() AS al FROM ops.alerts GROUP BY system) a
                           ON m.system = a.system
                    GROUP BY m.system, m.dept, a.al
                    ORDER BY mcnt DESC""").result_rows
                for system, dept, mcnt, hp, v, alarms in data:
                    hp = float(hp)
                    rows.append({
                        "system": system,
                        "dept": dept,
                        "metrics": int(mcnt),
                        "value": float(v),
                        "alarms": int(alarms or 0),
                        "health_pct": f"{hp:.1f}%",
                        "status": _health_level(hp),
                    })
        except Exception as e:
            logger.warning("指标目录查询失败，降级到 store: %s", e)
            if _ch_conn_error(e):
                _ch_down()
        if not rows:
            # 降级：使用数据底座 store 真实系统列表
            for s in self.store.systems(t):
                rows.append({
                    "system": s.name, "dept": s.dept, "metrics": s.metrics,
                    "value": 0.0, "alarms": s.alerts,
                    "health_pct": f"{round(s.health*100,1)}%",
                    "status": _health_level(s.health * 100),
                })
        total = sum(r["metrics"] for r in rows)
        return {
            "title": "指标目录", "desc": "按系统维度的真实指标元数据中心（数据底座 ClickHouse 实时聚合）",
            "summary": [
                {"label": "指标总数", "value": f"{total:,}", "trend": "", "sub": "实时聚合", "drill": _drill("metric", "catalog")},
                {"label": "归属系统", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "异常系统", "value": str(sum(1 for r in rows if r["status"] in ("告警", "离线"))),
                 "trend": "关注", "sub": "健康度<75%", "drill": _drill("health", "overview")},
            ],
            "columns": [
                {"key": "system", "title": "归属系统", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "metrics", "title": "指标数", "type": "num"},
                {"key": "value", "title": "平均量值", "type": "num"},
                {"key": "alarms", "title": "关联告警", "type": "num"},
                {"key": "health_pct", "title": "健康度", "type": "bar"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
            "drill": {"key": "system", "module": "metric", "sub": "detail", "param": "sys"},
        }

    def v_metric_trend(self, u, t, k):
        """指标趋势：今日按小时真实趋势（ClickHouse 实时聚合）。"""
        hours, m_vals, h_vals, a_vals = [], [], [], []
        try:
            ch = _ch_client()
            if ch:
                mrows = ch.query("""SELECT toHour(toDateTime(ts / 1000)) AS hh,
                        count() AS m, round(avg(health) * 100, 2) AS hp
                    FROM ops.metrics GROUP BY hh ORDER BY hh""").result_rows
                arows = {int(hh): int(c) for hh, c in ch.query(
                    """SELECT toHour(toDateTime(ts / 1000)) AS hh, count()
                       FROM ops.alerts GROUP BY hh ORDER BY hh""").result_rows}
                for hh, m, hp in mrows:
                    hours.append(f"{int(hh):02d}:00")
                    m_vals.append(int(m))
                    h_vals.append(float(hp))
                    a_vals.append(int(arows.get(int(hh), 0)))
        except Exception as e:
            logger.warning("指标趋势查询失败: %s", e)
            if _ch_conn_error(e):
                _ch_down()
        if not hours:
            # 降级：单点真实值
            cur = self.store.stats(t)
            cur_health = round(cur.get("health", 0) * 100, 2)
            hours, m_vals, h_vals, a_vals = (
                ["当前"], [cur.get("metrics", 0)], [cur_health], [cur.get("alerts", 0)])
        return {
            "title": "指标趋势", "desc": "今日按小时真实趋势（数据底座 ClickHouse 实时聚合）",
            "summary": [
                {"label": "今日指标采集", "value": f"{sum(m_vals):,}", "trend": "累计", "sub": "", "drill": None},
                {"label": "今日告警量", "value": f"{sum(a_vals):,}", "trend": "累计", "sub": "", "drill": _drill("alert", "analysis")},
                {"label": "最新健康度", "value": f"{h_vals[-1]:.1f}%", "trend": "", "sub": "", "drill": _drill("health", "overview")},
            ],
            "charts": [
                {"type": "line", "title": "指标采集量趋势（按小时）", "labels": hours, "values": m_vals, "colors": [GREEN]},
                {"type": "line", "title": "平均健康度趋势（按小时）", "labels": hours, "values": h_vals, "colors": ["#4A90D9"]},
                {"type": "line", "title": "告警量趋势（按小时）", "labels": hours, "values": a_vals, "colors": ["#E84C3D"]},
            ],
            "columns": [
                {"key": "h", "title": "时段", "type": "text"},
                {"key": "m", "title": "指标采集量", "type": "num"},
                {"key": "h_pct", "title": "平均健康度(%)", "type": "num"},
                {"key": "a", "title": "告警量", "type": "num"},
            ],
            "rows": [{"h": h, "m": mv, "h_pct": hp, "a": av}
                     for h, mv, hp, av in zip(hours, m_vals, h_vals, a_vals)],
        }

    def v_metric_board(self, u, t, k):
        """指标看板：核心系统关键指标看板（健康度/量值/告警均来自真实数据）。"""
        rows = []
        try:
            ch = _ch_client()
            if ch:
                data = ch.query("""SELECT m.system, m.dept, count() AS mcnt,
                        round(avg(m.health) * 100, 1) AS hp,
                        round(avg(m.value), 1) AS v,
                        a.al AS alarms
                    FROM ops.metrics m
                    LEFT JOIN (SELECT system, count() AS al FROM ops.alerts GROUP BY system) a
                           ON m.system = a.system
                    GROUP BY m.system, m.dept, a.al
                    ORDER BY hp ASC""").result_rows
                for system, dept, mcnt, hp, v, alarms in data:
                    hp = float(hp)
                    rows.append({
                        "system": system,
                        "dept": dept,
                        "health": round(hp / 100, 3),
                        "health_pct": f"{hp:.1f}%",
                        "pressure": f"{round((1 - hp / 100) * 100, 1)}%",
                        "value": f"{float(v):.0f}",
                        "alarms": int(alarms or 0),
                        "metrics": int(mcnt),
                        "status": _health_level(hp),
                    })
        except Exception as e:
            logger.warning("指标看板查询失败，降级到 store: %s", e)
            if _ch_conn_error(e):
                _ch_down()
        if not rows:
            for s in sorted(self.store.systems(t), key=lambda s: s.health)[:12]:
                hp = round(s.health * 100, 1)
                rows.append({
                    "system": s.name, "dept": s.dept, "health": round(s.health, 3),
                    "health_pct": f"{hp:.1f}%", "pressure": f"{round((1-s.health)*100,1)}%",
                    "value": "0", "alarms": s.alerts, "metrics": s.metrics,
                    "status": _health_level(hp),
                })
        over = sum(1 for r in rows if r["status"] in ("告警", "离线", "预警"))
        return {
            "title": "指标看板", "desc": "核心系统关键指标看板（健康度/量值/告警均来自真实数据）",
            "summary": [
                {"label": "看板系统", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "需关注", "value": str(over), "trend": "关注", "sub": "健康度<90%", "drill": _drill("health", "overview")},
                {"label": "告警总数", "value": f"{sum(r['alarms'] for r in rows):,}", "trend": "", "sub": "", "drill": _drill("alert", "console")},
            ],
            "columns": [
                {"key": "system", "title": "系统", "type": "text"},
                {"key": "health", "title": "健康度", "type": "bar"},
                {"key": "health_pct", "title": "健康度%", "type": "text"},
                {"key": "pressure", "title": "压力指数", "type": "text"},
                {"key": "value", "title": "平均量值", "type": "text"},
                {"key": "alarms", "title": "告警数", "type": "num"},
                {"key": "metrics", "title": "指标数", "type": "num"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
            "drill": {"key": "system", "module": "metric", "sub": "detail", "param": "sys"},
        }

    # ----- 指标采集管理 -----
    def v_metric_collect(self, u, t, k):
        """指标采集管理：采集任务的启停、编辑与新增（任务持久化于 repo，按租户隔离）。"""
        repo = self.repo
        tenant = t
        existed = repo.list_collect_tasks(tenant) if repo else []
        # 首次进入时，按 store 中的系统自动播种采集任务（真实系统 + 派生采集参数）
        if not existed and repo is not None:
            sources = ["Prometheus", "JMX", "Agent", "Exporter", "日志"]
            status_map = {"正常": "采集中", "预警": "采集中", "告警": "异常", "离线": "暂停"}
            now = time.time()
            for i, s in enumerate(self.store.systems(t)):
                src = sources[i % len(sources)]
                st = status_map.get(s.status, "采集中")
                repo.save_collect_task({
                    "id": "ct-%s-%d" % (tenant, i),
                    "tenant": tenant,
                    "name": "%s采集任务" % s.name,
                    "sys_name": s.name,
                    "source": src,
                    "target": "http://agent-%02d:9100/metrics" % (i % 50 + 1),
                    "interval": 60,
                    "status": st,
                    "last_time": now - (i % 12) * 60,
                    "metrics_count": s.metrics,
                    "owner": s.owner,
                    "created": now,
                })
            existed = repo.list_collect_tasks(tenant)

        # 让真实采集器的「暂停系统」集合与任务表保持一致（含首次自动播种后的初始化）
        rt = {}
        detail = {}
        if self.dataflow:
            self.dataflow.sync_collect_tasks(tenant)
            rt = self.dataflow.collect_runtime(tenant)
            detail = self.dataflow.collect_detail(tenant)

        rows = []
        sc, sp, sa = 0, 0, 0
        for c in existed:
            st = c.get("status", "采集中")
            if st == "采集中":
                sc += 1
            elif st == "暂停":
                sp += 1
            else:
                sa += 1
            sys_name = c.get("sys_name", "")
            d = detail.get(sys_name, {})
            iv = int(c.get("interval", 60) or 60)
            last = d.get("last") or c.get("last_time") or 0
            last_str = "从未" if not last else time.strftime("%H:%M:%S", time.localtime(last))
            if d.get("paused"):
                sched = "已暂停"
            elif d:
                sched = "%ds · %s" % (
                    d.get("interval", iv),
                    ("%ds后到期" % d["due_in"]) if d.get("due_in") else "已到期")
            else:
                sched = "%ds · 待调度" % iv
            rows.append({
                "name": c.get("name", ""),
                "sys_name": sys_name,
                "source": c.get("source", ""),
                "target": c.get("target", ""),
                "interval": iv,
                "status": st,
                "last_time": last_str,
                "sched": sched,
                "collect_count": d.get("count", 0),
                "metrics_count": c.get("metrics_count", 0),
                "__actions": [
                    {"label": "启停", "color": "amber", "method": "POST",
                     "api": "/api/collect_task/toggle", "body": {"id": c["id"]}},
                    {"label": "编辑", "color": "green", "method": "POST",
                     "api": "/api/collect_task", "body": {"id": c["id"]}, "target": "form",
                     "form": [
                         {"name": "id", "type": "hidden", "value": c["id"]},
                         {"name": "name", "label": "任务名", "type": "text", "value": c.get("name", "")},
                         {"name": "sys_name", "label": "归属系统", "type": "text", "value": c.get("sys_name", "")},
                         {"name": "source", "label": "采集源", "type": "select",
                          "options": ["Prometheus", "JMX", "Agent", "Exporter", "日志"], "value": c.get("source", "")},
                         {"name": "target", "label": "采集目标(地址)", "type": "text", "value": c.get("target", "")},
                         {"name": "interval", "label": "采集间隔(秒)", "type": "number", "value": c.get("interval", 60)},
                         {"name": "status", "label": "状态", "type": "select",
                          "options": ["采集中", "暂停", "异常"], "value": st},
                     ]},
                    {"label": "删除", "color": "amber", "method": "POST",
                     "api": "/api/collect_task/delete", "body": {"id": c["id"]},
                     "confirm": "确认删除该采集任务？"},
                ],
            })
        return {
            "title": "指标采集管理",
            "desc": ("纳管各系统的指标采集任务：启停与采集间隔实时下发到采集器，"
                     "暂停/异常系统不产生事件，未到自身间隔的系统本轮延后；"
                     "「立即采集一次」为强制采集，忽略间隔"),
            "summary": [
                {"label": "采集任务", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "采集中", "value": str(sc), "trend": "正常", "sub": "", "drill": None},
                {"label": "已暂停", "value": str(sp), "trend": "", "sub": "", "drill": None},
                {"label": "异常", "value": str(sa), "trend": "", "sub": "需排查", "drill": None},
                {"label": "覆盖系统", "value": str(len({r["sys_name"] for r in rows})), "trend": "", "sub": "", "drill": None},
                {"label": "采集器联动", "value": "已启用" if rt.get("running") else "未运行",
                 "trend": "实时" if rt.get("linked") else "离线", "sub": "启停实时下发", "drill": None},
                {"label": "采集器暂停系统", "value": str(rt.get("paused_count", 0)),
                 "trend": "", "sub": "不再产生事件", "drill": None},
                {"label": "最近跳过", "value": str(rt.get("last_skipped", 0)),
                 "trend": "", "sub": "暂停/异常", "drill": None},
                {"label": "调度粒度", "value": "%ss" % rt.get("tick_seconds", 2),
                 "trend": "真实生效" if rt.get("linked") else "离线", "sub": "按任务间隔", "drill": None},
                {"label": "独立调度系统", "value": str(rt.get("interval_tasks", 0)),
                 "trend": "", "sub": "同系统多任务合并", "drill": None},
                {"label": "上轮延后", "value": str(rt.get("last_deferred", 0)),
                 "trend": "", "sub": "未到间隔", "drill": None},
                {"label": "累计调度采集", "value": str(rt.get("scheduled_collects", 0)),
                 "trend": "%s 轮" % rt.get("rounds", 0), "sub": "本次启动", "drill": None},
            ],
            "columns": [
                {"key": "name", "title": "任务名", "type": "text"},
                {"key": "sys_name", "title": "归属系统", "type": "text"},
                {"key": "source", "title": "采集源", "type": "text"},
                {"key": "target", "title": "采集目标", "type": "text"},
                {"key": "interval", "title": "间隔(秒)", "type": "num"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "last_time", "title": "最近采集", "type": "text"},
                {"key": "sched", "title": "实际调度(间隔/到期)", "type": "text"},
                {"key": "collect_count", "title": "累计采集", "type": "num"},
                {"key": "metrics_count", "title": "指标数", "type": "num"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
            "actions": [
                {"label": "▶ 立即采集一次", "api": "/api/collect_task/run", "method": "POST",
                 "kind": "ghost", "body": {}},
                {"label": "间隔统一 30s", "api": "/api/collect_task/interval", "method": "POST",
                 "kind": "ghost", "body": {"interval": 30},
                 "confirm": "把所有采集任务的间隔改为 30 秒并立即下发采集器？"},
                {"label": "间隔统一 60s", "api": "/api/collect_task/interval", "method": "POST",
                 "kind": "ghost", "body": {"interval": 60},
                 "confirm": "把所有采集任务的间隔改为 60 秒并立即下发采集器？"},
                {"label": "新增采集任务", "api": "/api/collect_task", "method": "POST",
                 "target": "form", "kind": "primary", "form": [
                     {"name": "name", "label": "任务名", "type": "text", "required": True},
                     {"name": "sys_name", "label": "归属系统", "type": "text", "required": True},
                     {"name": "source", "label": "采集源", "type": "select",
                      "options": ["Prometheus", "JMX", "Agent", "Exporter", "日志"], "value": "Prometheus"},
                     {"name": "target", "label": "采集目标(地址)", "type": "text", "value": "127.0.0.1:9100"},
                     {"name": "interval", "label": "采集间隔(秒)", "type": "number", "value": 60},
                     {"name": "status", "label": "状态", "type": "select",
                      "options": ["采集中", "暂停", "异常"], "value": "采集中"},
                 ]},
            ],
        }

    def v_metric_config(self, u, t, k):
        """指标配置：采集与治理相关参数（复用配置中心，可在线编辑）。"""
        rows = self._config_rows("metric")
        return {
            "title": "指标配置",
            "desc": "指标采集与治理相关参数（采集间隔、保留周期、健康度阈值、自动发现等）",
            "summary": [{"label": "配置项", "value": str(len(rows)), "trend": "", "sub": "", "drill": None}],
            "columns": [
                {"key": "key", "title": "配置键", "type": "text"},
                {"key": "desc", "title": "说明", "type": "text"},
                {"key": "value", "title": "值", "type": "text"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
        }

    def v_metric_detail(self, u, t, k):
        """指标钻取详情：单套系统的指标清单、健康度、采集状态与近期告警（真实数据 + 降级）。
        未指定 sys 时返回系统索引（可点击钻取到具体系统）。"""
        sys_name = _qval(self._params, "sys", "").strip()
        ss = self.store.systems(t)
        if not sys_name:
            rows = [{"name": s.name, "dept": s.dept,
                     "health_pct": "%.1f%%" % (s.health * 100),
                     "status": s.status, "metrics": s.metrics, "alerts": s.alerts}
                    for s in sorted(ss, key=lambda x: x.health)]
            return {
                "title": "指标详情", "desc": "选择一套系统查看其指标清单、健康度与近期告警",
                "drill": {"key": "name", "module": "metric", "sub": "detail", "param": "sys"},
                "summary": [
                    {"label": "系统总数", "value": str(len(ss)), "drill": _drill("cmdb", "assets")},
                    {"label": "健康度最低", "value": "%.1f%%" % (min(s.health for s in ss) * 100), "drill": _drill("health", "overview")},
                    {"label": "指标总数", "value": str(sum(s.metrics for s in ss)), "drill": _drill("metric", "catalog")},
                ],
                "columns": [
                    {"key": "name", "title": "系统", "type": "text"},
                    {"key": "dept", "title": "部门", "type": "text"},
                    {"key": "health_pct", "title": "健康度", "type": "text"},
                    {"key": "status", "title": "状态", "type": "text"},
                    {"key": "metrics", "title": "纳管指标", "type": "number"},
                    {"key": "alerts", "title": "告警", "type": "number"},
                ],
                "rows": rows,
            }
        sys_obj = next((s for s in ss if s.name == sys_name), None)
        if not sys_obj:
            return {"title": "指标详情", "desc": "未找到系统：%s" % sys_name,
                    "summary": [], "columns": [], "rows": []}

        # 采集任务状态（真实 store 任务表）
        collect = None
        try:
            tasks = self.repo.list_collect_tasks(t) if self.repo else []
            collect = next((x for x in tasks if x.get("sys_name") == sys_name), None)
        except Exception:
            collect = None

        # ---- ClickHouse 真实聚合（单 try 短路 + 全局熔断降级）----
        # 三条查询放在同一 try 中：任一失败立即跳出，避免 CH 不可达时 3 次超时叠加。
        metrics_rows, trend_rows, recent_alerts, hourly_rows = [], [], [], []
        ch = _ch_client()
        if ch:
            lit = _qstr(sys_name)
            try:
                res = ch.query(
                    "SELECT metric, avg(value), avg(health)*100, count() "
                    "FROM ops.metrics WHERE system=" + lit +
                    " GROUP BY metric ORDER BY count() DESC")
                for metric, avg_val, avg_hp, cnt in res.result_rows:
                    avg_val = float(avg_val)
                    avg_hp = float(avg_hp)
                    metrics_rows.append({
                        "metric": METRIC_LABEL_FALLBACK.get(metric, metric),
                        "avg_value": round(avg_val, 2),
                        "health_pct": round(avg_hp, 1),
                        "count": int(cnt),
                        "status": _health_level(avg_hp),
                    })
                # 一次查询同时产出趋势曲线数据 + 逐小时采集明细（零额外 CH 开销）
                res = ch.query(
                    "SELECT toHour(toDateTime(ts/1000)) AS hh, count(), "
                    "round(avg(value), 1), round(avg(health)*100, 1) "
                    "FROM ops.metrics WHERE system=" + lit + " GROUP BY hh ORDER BY hh")
                for hh, c, av, ahp in res.result_rows:
                    trend_rows.append({"h": int(hh), "m": int(c)})
                    hourly_rows.append({
                        "hour": "%02d:00" % int(hh), "count": int(c),
                        "avg_value": float(av), "health_pct": float(ahp),
                    })
                res = ch.query(
                    "SELECT ts, level, message FROM ops.alerts "
                    "WHERE system=" + lit + " ORDER BY ts DESC LIMIT 20")
                for ts, level, msg in res.result_rows:
                    recent_alerts.append({
                        "time": _fmt_ts(float(ts) / 1000), "level": level, "message": msg})
            except Exception as e:
                logger.warning("指标详情-CH 查询失败，走降级: %s", e)
                metrics_rows, trend_rows, recent_alerts, hourly_rows = [], [], [], []  # 保持一致，全部降级
                if _ch_conn_error(e):
                    _ch_down()

        # 降级：CH 不可用时用 store 派生（保证页面不空）
        if not metrics_rows:
            r = D.RNG(sys_name + "#metrics")
            metrics_rows = [
                {"metric": "CPU使用率", "avg_value": round(r.flt()*100, 1),
                 "health_pct": round(sys_obj.health*100, 1), "count": r.range(50, 400),
                 "status": sys_obj.status},
                {"metric": "内存使用率", "avg_value": round(r.flt()*100, 1),
                 "health_pct": round(sys_obj.health*100, 1), "count": r.range(50, 400),
                 "status": sys_obj.status},
                {"metric": "磁盘使用率", "avg_value": round(r.flt()*100, 1),
                 "health_pct": round(sys_obj.health*100, 1), "count": r.range(50, 400),
                 "status": sys_obj.status},
                {"metric": "接口成功率", "avg_value": round(80 + r.flt()*19, 1),
                 "health_pct": round(sys_obj.health*100, 1), "count": r.range(50, 400),
                 "status": sys_obj.status},
            ]
        if not trend_rows:
            trend_rows = [{"h": i, "m": D.RNG(sys_name + str(i)).range(10, 500)} for i in range(24)]
        if not hourly_rows:
            hourly_rows = [
                {"hour": "%02d:00" % r["h"], "count": r["m"],
                 "avg_value": round(sys_obj.value if hasattr(sys_obj, "value") else 0, 1),
                 "health_pct": round(sys_obj.health * 100, 1)}
                for r in trend_rows]
        if not recent_alerts:
            recent_alerts = [{"time": "-", "level": "一般",
                              "message": "（该系统近期无告警记录）"}]

        collect_status = collect.get("status") if collect else "未配置"
        collect_src = collect.get("source") if collect else "-"
        collect_int = collect.get("interval") if collect else "-"

        return {
            "title": "指标详情 · %s" % sys_name,
            "desc": "%s / %s · 负责人 %s" % (sys_obj.dept, sys_obj.status, sys_obj.owner),
            "summary": [
                {"label": "部门", "value": sys_obj.dept, "drill": None},
                {"label": "健康度", "value": "%.1f%%" % (sys_obj.health * 100), "drill": None},
                {"label": "状态", "value": sys_obj.status, "drill": None},
                {"label": "纳管指标数", "value": str(sys_obj.metrics), "drill": None},
                {"label": "活跃告警", "value": str(sys_obj.alerts), "drill": _drill("alert", "console")},
                {"label": "采集状态", "value": collect_status, "drill": None},
                {"label": "采集源", "value": collect_src, "drill": None},
                {"label": "采集间隔", "value": ("%ss" % collect_int) if isinstance(collect_int, int) else str(collect_int), "drill": None},
            ],
            "charts": [{
                "type": "line", "title": "%s 今日指标采集量趋势" % sys_name,
                "labels": ["%02d:00" % r["h"] for r in trend_rows],
                "values": [r["m"] for r in trend_rows],
                "colors": [GREEN],
            }],
            "tables": [
                {
                    "title": "指标清单（按采集量排序）",
                    "columns": [
                        {"key": "metric", "title": "指标", "type": "text"},
                        {"key": "avg_value", "title": "均值", "type": "number"},
                        {"key": "health_pct", "title": "健康度(%)", "type": "number"},
                        {"key": "count", "title": "采集次数", "type": "number"},
                        {"key": "status", "title": "状态", "type": "text"},
                    ],
                    "rows": metrics_rows,
                },
                {
                    "title": "今日逐小时采集明细",
                    "columns": [
                        {"key": "hour", "title": "时段", "type": "text"},
                        {"key": "count", "title": "采集次数", "type": "number"},
                        {"key": "avg_value", "title": "平均量值", "type": "number"},
                        {"key": "health_pct", "title": "平均健康度(%)", "type": "number"},
                    ],
                    "rows": hourly_rows,
                },
                {
                    "title": "近期告警（最近20条）",
                    "columns": [
                        {"key": "time", "title": "时间", "type": "text"},
                        {"key": "level", "title": "级别", "type": "text"},
                        {"key": "message", "title": "内容", "type": "text"},
                    ],
                    "rows": recent_alerts,
                },
            ],
            "actions": [
                {"label": "返回指标看板", "api": "/api/view?module=metric&sub=board",
                 "method": "GET", "target": "view", "kind": "ghost"},
            ],
        }

    def v_screen_designer(self, u, t, k):
        return {"type": "screen", "focus": "designer", "title": "大屏设计器"}

    def v_screen_templates(self, u, t, k):
        return {"type": "screen", "focus": "templates", "title": "大屏模板库"}

    # 监控大屏三个既有 focus 的薄包装视图（数据由 dashboard.html 直接拉取真实接口）
    def v_screen_overall(self, u, t, k):
        return {"type": "screen", "focus": "overall", "title": "总体态势"}

    def v_screen_alertTop10(self, u, t, k):
        return {"type": "screen", "focus": "alertTop10", "title": "告警TOP10"}

    def v_screen_deptHealth(self, u, t, k):
        return {"type": "screen", "focus": "deptHealth", "title": "部门健康"}

    # 菜单「总体态势」指向 screen/overview，但历史 handler 仅 v_screen_overall(focus=overall)；
    # 此处补齐 overview，使其复用 /dashboard?focus=overall，消除「暂未实现」空视图。
    def v_screen_overview(self, u, t, k):
        return {"type": "screen", "focus": "overall", "title": "总体态势"}

    # ----- SRE / 值班排班表 -----
    def v_sre_roster(self, u, t, k):
        """值班排班表：按 oncall_schedule 实体轮转规则推算当前与未来 N 天主/备值班人。

        轮转公式与 sre_oncall_current 保持一致：
            idx = floor((now - anchor_ts) / (rotation_days*86400)) mod 成员数
        主值班 = members[idx]，备值班 = members[(idx+1) mod N]。
        """
        if not self.ext:
            return self._empty("sre", "roster")
        now = time.time()
        seq_days = 7
        scheds = [s for s in self.ext.entities(t, "oncall_schedule") if s.get("enabled")]
        rows, people = [], set()
        for s in scheds:
            members = s.get("members") or []
            if isinstance(members, str):
                try:
                    members = json.loads(members)
                except (TypeError, ValueError):
                    members = [x.strip() for x in members.split(",") if x.strip()]
            if not isinstance(members, list) or not members:
                continue
            for m in members:
                people.add(m)
            days = max(1, int(s.get("rotation_days") or 7))
            anchor = float(s.get("anchor_ts") or now)
            elapsed = max(0.0, now - anchor)
            idx = int(elapsed // (days * 86400)) % len(members)
            primary = members[idx]
            backup = members[(idx + 1) % len(members)]
            # 未来 seq_days 天主值班序列（同日多次出现时取当日代表班次）
            seq = []
            for d in range(seq_days):
                ts = now + d * 86400
                el = max(0.0, ts - anchor)
                seq.append(members[int(el // (days * 86400)) % len(members)])
            rows.append({
                "id": s.get("id"),
                "name": s.get("name") or "未命名排班组",
                "role": s.get("role") or "-",
                "members": len(members),
                "primary": primary,
                "backup": backup,
                "cycle": f"{days}天",
                "channel": s.get("channel") or "-",
                "seq": " → ".join(seq),
                "__actions": [
                    {"label": "删除", "api": "/api/ext/entity/delete", "method": "POST",
                     "body": {"kind": "oncall_schedule", "id": s.get("id")},
                     "confirm": "确认删除该值班排班组？删除后不可恢复", "color": "red"},
                    {"label": "复制ID", "target": "copy", "value": s.get("id")},
                ],
            })
        today_p = next((r["primary"] for r in rows if r["role"] == "主值班"),
                       rows[0]["primary"] if rows else "-")
        today_b = next((r["backup"] for r in rows if r["role"] == "备值班"),
                       rows[0]["backup"] if rows else "-")
        return {
            "title": "值班排班表",
            "desc": "基于 oncall_schedule 实体（成员/轮换周期/轮转起点）实时推算当前与未来值班人，与值班协同、管理台同源。",
            "summary": [
                {"label": "排班组数", "value": len(rows), "unit": "组", "drill": None},
                {"label": "值班总人数", "value": len(people), "unit": "人", "drill": None},
                {"label": "今日主值班", "value": today_p, "drill": None},
                {"label": "今日备值班", "value": today_b, "drill": None},
            ],
            "columns": [
                {"key": "name", "title": "轮值组"},
                {"key": "role", "title": "角色"},
                {"key": "members", "title": "成员数"},
                {"key": "primary", "title": "当前主值班", "type": "status"},
                {"key": "backup", "title": "当前备值班"},
                {"key": "cycle", "title": "轮换周期"},
                {"key": "channel", "title": "通知渠道"},
                {"key": "seq", "title": "未来%d天主值班" % seq_days, "type": "seq"},
            ],
            "rows": rows,
            "actions": [
                {"label": "新建排班组", "kind": "primary", "target": "form",
                 "api": "/api/ext/entity", "method": "POST",
                 "body": {"kind": "oncall_schedule", "enabled": True},
                 "form": [
                     {"name": "name", "label": "轮值组名称", "required": True},
                     {"name": "role", "label": "角色", "type": "select",
                      "options": ["主值班", "备值班", "专项保障"]},
                     {"name": "members", "label": "成员(逗号分隔)", "required": True,
                      "hint": "如 张三,李四,王五"},
                     {"name": "rotation_days", "label": "轮换周期(天)", "type": "number", "value": 7},
                     {"name": "shift_hours", "label": "班次时长(小时)", "type": "number", "value": 24},
                     {"name": "channel", "label": "通知渠道", "value": "企业微信"},
                 ]},
            ],
        }

    # ----- CMDB -----
    def _v_cmdb_assets_legacy(self, u, t, k):
        ss = self.store.systems(t)
        rows = []
        for s in ss:
            r = D.RNG(s.name + "#ip")
            addr = "10.20.%d.%d" % (r.intn(32), r.intn(254) + 1)
            rows.append({
                "name": s.name,
                "dept": s.dept,
                "addr": addr,
                "owner": s.owner,
                "metrics": s.metrics,
                "alerts": s.alerts,
                "status": s.status,
                "health": s.health,
                "health_pct": f"{round(s.health*100,1)}%",
            })
        offline = sum(1 for s in ss if s.status == "离线")
        abnormal = sum(1 for s in ss if s.status in ("告警", "离线"))
        return {
            "title": "资产台账", "desc": "纳管系统资产清单（IP确定性派生，指标/告警/健康度真实）",
            "summary": [
                {"label": "资产总数", "value": str(len(ss)), "trend": "", "sub": ""},
                {"label": "在线", "value": str(len(ss) - offline), "trend": "", "sub": ""},
                {"label": "离线", "value": str(offline), "trend": "关注", "sub": "", "drill": _drill("health", "overview")},
                {"label": "异常", "value": str(abnormal), "trend": "关注", "sub": "告警/离线", "drill": _drill("alert", "console")},
            ],
            "columns": [
                {"key": "name", "title": "系统", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "addr", "title": "IP/地址", "type": "text"},
                {"key": "owner", "title": "负责人", "type": "text"},
                {"key": "metrics", "title": "指标数", "type": "num"},
                {"key": "alerts", "title": "告警数", "type": "num"},
                {"key": "health", "title": "健康度", "type": "bar"},
                {"key": "health_pct", "title": "健康度%", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
        }

    def v_cmdb_topology(self, u, t, k):
        ss = self.store.systems(t)
        names = [s.name for s in ss]
        r = D.RNG("topo-" + t)
        rels = ["调用", "依赖", "数据同步", "消息"]
        rows = []
        n = min(20, len(ss))
        for i in range(n):
            a = names[i % len(names)]
            b = names[(i * 7 + 3) % len(names)]
            if b == a:
                b = names[(i * 7 + 4) % len(names)]
            sa = next((x for x in ss if x.name == a), None)
            sb = next((x for x in ss if x.name == b), None)
            rel = rels[r.intn(len(rels))]
            traffic = r.range(1, 999)
            status = "拥塞" if (sa and sa.status in ("告警", "离线")) or (sb and sb.status in ("告警", "离线")) else "正常"
            rows.append({"src": a, "dst": b, "rel": rel, "traffic": f"{traffic} req/s", "status": status})
        congested = sum(1 for x in rows if x["status"] == "拥塞")
        return {
            "title": "拓扑关系", "desc": "系统间调用与依赖拓扑（真实系统确定性配对）",
            "summary": [
                {"label": "节点数", "value": str(len(ss)), "trend": "", "sub": "", "drill": _drill("cmdb", "assets")},
                {"label": "关系数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "拥塞", "value": str(congested), "trend": "关注", "sub": ""},
            ],
            "columns": [
                {"key": "src", "title": "源节点", "type": "text"},
                {"key": "dst", "title": "目标节点", "type": "text"},
                {"key": "rel", "title": "关系", "type": "text"},
                {"key": "traffic", "title": "流量", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
        }

    def v_cmdb_changes(self, u, t, k):
        ss = self.store.systems(t)
        names = [s.name for s in ss]
        rows = []
        try:
            recs = self.repo.list_changes() if self.repo else []
        except Exception:
            recs = []
        if not recs:
            # 首次无记录时，基于真实系统确定性生成演示变更单
            r = D.RNG("changes-" + t)
            ctypes = ["发布", "配置变更", "扩容", "补丁"]
            applicants = ["张开发", "李运维", "王只读"]
            for i in range(10):
                sysn = names[r.intn(len(names))]
                rows.append({
                    "id": "CHG-2026%04d" % (1000 + i),
                    "system": sysn,
                    "type": ctypes[r.intn(len(ctypes))],
                    "applicant": applicants[r.intn(len(applicants))],
                    "time": "2026-%02d-%02d" % (r.range(1, 10), r.range(1, 28)),
                    "status": ["已完成", "审批中", "已回滚"][r.intn(3)],
                })
        else:
            for c in recs:
                rows.append({
                    "id": c.get("id"),
                    "system": c.get("sys_name", "-"),
                    "type": c.get("ctype", "-"),
                    "applicant": c.get("applicant", "-"),
                    "time": time.strftime("%Y-%m-%d", time.localtime(c.get("created", time.time()))),
                    "status": c.get("status", "-"),
                    "__actions": [{
                        "label": "删除", "method": "POST", "color": "red",
                        "api": "/api/cmdb/change/delete", "body": {"id": c.get("id")},
                    }],
                })
        pending = sum(1 for x in rows if x["status"] == "审批中")
        rolled = sum(1 for x in rows if x["status"] == "已回滚")
        new_form = [
            {"name": "sys_name", "label": "关联系统", "type": "text", "required": True, "placeholder": "如：统一门户"},
            {"name": "ctype", "label": "变更类型", "type": "select", "options": ["发布", "配置变更", "扩容", "补丁"]},
            {"name": "applicant", "label": "申请人", "type": "text"},
            {"name": "reason", "label": "变更说明", "type": "textarea"},
        ]
        return {
            "title": "变更记录", "desc": "配置与发布变更审计（持久化，支持新建/删除）",
            "summary": [
                {"label": "变更单", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "审批中", "value": str(pending), "trend": "", "sub": "", "drill": None},
                {"label": "已回滚", "value": str(rolled), "trend": "关注", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "id", "title": "变更单号", "type": "text"},
                {"key": "system", "title": "系统", "type": "text"},
                {"key": "type", "title": "类型", "type": "text"},
                {"key": "applicant", "title": "申请人", "type": "text"},
                {"key": "time", "title": "时间", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
            "actions": [{"label": "新建变更单", "kind": "primary", "target": "form",
                         "api": "/api/cmdb/change", "method": "POST", "form": new_form}],
        }

    def _v_cmdb_appmap_legacy(self, u, t, k):
        ss = sorted(self.store.systems(t), key=lambda s: s.health)
        rows = []
        for s in ss[:12]:
            r = D.RNG(s.name + "#app")
            up = r.range(0, 8)
            down = r.range(0, 12)
            sla = round(max(95.0, min(99.99, s.health * 100 + r.flt() * 0.5)), 2)
            calls = round((s.alerts + 1) * (10 + r.flt() * 90), 1)
            rows.append({
                "app": s.name,
                "dept": s.dept,
                "up": up,
                "down": down,
                "calls": f"{calls:.1f}万/日",
                "sla": f"{sla:.2f}%",
            })
        avg_sla = round(sum(float(x["sla"][:-1]) for x in rows) / len(rows), 2) if rows else 0
        return {
            "title": "应用地图", "desc": "应用上下游依赖与 SLA（基于真实系统健康度派生）",
            "summary": [
                {"label": "应用数", "value": str(len(rows)), "trend": "", "sub": "TOP健康最差"},
                {"label": "平均SLA", "value": f"{avg_sla:.2f}%", "trend": "", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "app", "title": "应用", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "up", "title": "上游依赖", "type": "num"},
                {"key": "down", "title": "下游调用", "type": "num"},
                {"key": "calls", "title": "调用量", "type": "text"},
                {"key": "sla", "title": "SLA", "type": "text"},
            ],
            "rows": rows,
        }

    # ----- CMDB 真实数据视图（模型驱动，替换早期示意数据）-----
    def v_cmdb_assets(self, u, t, k):
        svc = self.cmdb
        if not svc:
            return self._v_cmdb_assets_legacy(u, t, k)
        p = getattr(self, "_params", {}) or {}
        f_model, f_q = _qval(p, "model", ""), _qval(p, "q", "")
        f_status, f_source = _qval(p, "status", ""), _qval(p, "source", "")
        ov = svc.overview(t)
        cis = svc.cis(t, f_model, f_q, f_status, f_source)
        models = svc.models(t)
        model_opts = [{"value": m["model_key"], "label": m["name"]} for m in models]
        rows = []
        for c in cis[:400]:
            a = c.get("attrs") or {}
            tags = c.get("tags") or {}
            tag_str = "、".join("%s:%s" % (x, y) for x, y in list(tags.items())[:4]) \
                if isinstance(tags, dict) else str(tags)
            rows.append({
                "name": c["name"], "model_name": c.get("model_name", c["model_key"]),
                "dept": a.get("dept", "-"), "owner": a.get("owner", "-"),
                "ip": a.get("ip", "-"), "tags": tag_str or "未打标",
                "status": c.get("status") or "正常", "source": c.get("source") or "-",
                "health": c.get("health", 1.0),
                "__actions": [
                    {"label": "编辑", "target": "form", "api": "/api/cmdb/ci",
                     "method": "POST", "body": {"id": c["id"]},
                     "form": [
                         {"name": "name", "label": "名称", "value": c["name"], "required": True},
                         {"name": "model_key", "label": "CI 模型", "type": "select",
                          "options": model_opts, "value": c["model_key"]},
                         {"name": "dept", "label": "部门", "value": a.get("dept", "")},
                         {"name": "owner", "label": "负责人", "value": a.get("owner", "")},
                         {"name": "ip", "label": "IP/地址", "value": a.get("ip", "")},
                         {"name": "status", "label": "状态", "type": "select",
                          "options": ["正常", "预警", "告警", "离线"],
                          "value": c.get("status") or "正常"}]},
                    {"label": "打标签", "target": "form", "api": "/api/cmdb/ci/tags",
                     "method": "POST", "body": {"id": c["id"]},
                     "form": [{"name": "tag_key", "label": "标签键", "value": "业务域"},
                              {"name": "tag_value", "label": "标签值", "required": True}]},
                    {"label": "删除", "api": "/api/cmdb/ci/delete", "method": "POST",
                     "color": "red", "body": {"id": c["id"]},
                     "confirm": "确认删除配置项「%s」？其关联关系也会一并删除。" % c["name"]},
                ]})
        src = ov.get("by_source") or {}
        return {
            "title": "配置项台账",
            "desc": "模型驱动的 CMDB 配置项（真实系统派生 + 自动发现 + 人工录入），点击名称可跳转到拓扑并聚焦",
            "summary": [
                {"label": "配置项", "value": str(ov["cis"]), "trend": "", "sub": "当前租户", "drill": _drill("cmdb", "assets")},
                {"label": "CI 模型", "value": str(ov["models"]), "trend": "", "sub": "可自定义", "drill": _drill("cmdb", "models")},
                {"label": "关系实例", "value": str(ov["rels"]), "trend": "", "sub": "%d 种关系" % ov["rel_types"], "drill": _drill("cmdb", "models")},
                {"label": "自动发现", "value": str(src.get("discovery", 0)), "trend": "", "sub": "来源可追溯", "drill": None},
                {"label": "人工录入", "value": str(src.get("manual", 0)), "trend": "", "sub": "人工对接", "drill": None},
                {"label": "异常 CI", "value": str(sum((ov.get("by_status") or {}).get(x, 0)
                                                   for x in ("预警", "告警", "离线"))),
                 "trend": "关注", "sub": "预警/告警/离线", "drill": _drill("alert", "console")},
            ],
            "charts": [
                {"type": "bar", "title": "各模型配置项分布",
                 "labels": [x["name"] for x in ov["by_model"][:8]],
                 "values": [x["count"] for x in ov["by_model"][:8]],
                 "colors": [x["color"] for x in ov["by_model"][:8]]},
                {"type": "pie", "title": "配置项来源",
                 "labels": list(src.keys()) or ["-"], "values": list(src.values()) or [1],
                 "colors": [GREEN, "#4A90D9", "#FF9F40", "#9B59B6", "#95A5A6"]},
            ],
            "columns": [
                {"key": "name", "title": "配置项", "type": "text"},
                {"key": "model_name", "title": "CI 模型", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "owner", "title": "负责人", "type": "text"},
                {"key": "ip", "title": "IP/地址", "type": "text"},
                {"key": "tags", "title": "标签", "type": "text"},
                {"key": "health", "title": "健康度", "type": "bar"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "source", "title": "来源", "type": "text"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
            "drill": {"key": "name", "module": "cmdb", "sub": "topology", "param": "ci"},
            "actions": [
                {"label": "＋ 新建配置项", "kind": "primary", "target": "form",
                 "api": "/api/cmdb/ci", "method": "POST",
                 "form": [{"name": "name", "label": "配置项名称", "required": True},
                          {"name": "model_key", "label": "CI 模型", "type": "select",
                           "options": model_opts},
                          {"name": "dept", "label": "部门"},
                          {"name": "owner", "label": "负责人"},
                          {"name": "ip", "label": "IP/地址"},
                          {"name": "status", "label": "状态", "type": "select",
                           "options": ["正常", "预警", "告警", "离线"]}]},
                {"label": "批量导入 CSV", "target": "form", "api": "/api/cmdb/import",
                 "method": "POST", "form": [
                     {"name": "csv", "label": "CSV（表头：name,model_key,dept,owner,ip,status）",
                      "type": "textarea"}]},
                {"label": "导出 CMDB JSON", "target": "download",
                 "api": "/api/cmdb/export?type=all", "filename": "cmdb_export.json"},
                {"label": "打开管理控制台", "target": "open",
                 "api": "/cmdb-console?tab=models"},
            ],
        }

    def v_cmdb_appmap(self, u, t, k):
        svc = self.cmdb
        if not svc:
            return self._v_cmdb_appmap_legacy(u, t, k)
        rels = svc.rels(t)
        cis = {c["id"]: c for c in svc.cis(t)}
        biz = [c for c in cis.values() if c["model_key"] == "biz_system"]
        up, down, dep = {}, {}, {}
        for r in rels:
            if r["rel_key"] == "calls":
                down[r["src_id"]] = down.get(r["src_id"], 0) + 1
                up[r["dst_id"]] = up.get(r["dst_id"], 0) + 1
            elif r["rel_key"] == "depends_on":
                dep[r["src_id"]] = dep.get(r["src_id"], 0) + 1
        rows = []
        for c in biz:
            h = float(c.get("health") or 1.0)
            rows.append({
                "app": c["name"], "dept": (c.get("attrs") or {}).get("dept", "-"),
                "up": up.get(c["id"], 0), "down": down.get(c["id"], 0),
                "deps": dep.get(c["id"], 0),
                "sla": "%.2f%%" % (h * 100), "health": h,
                "status": c.get("status") or "正常",
            })
        rows.sort(key=lambda x: -(x["up"] + x["down"] + x["deps"]))
        rows = rows[:20]
        avg = round(sum(float(x["sla"][:-1]) for x in rows) / len(rows), 2) if rows else 0
        return {
            "title": "应用地图",
            "desc": "基于 CMDB 真实关系实例统计的系统上下游调用与资源依赖（替代示意数据）",
            "summary": [
                {"label": "业务系统", "value": str(len(biz)), "trend": "", "sub": "纳管系统", "drill": None},
                {"label": "调用关系", "value": str(sum(1 for r in rels if r["rel_key"] == "calls")),
                 "trend": "", "sub": "系统间调用", "drill": None},
                {"label": "资源依赖", "value": str(sum(1 for r in rels if r["rel_key"] == "depends_on")),
                 "trend": "", "sub": "DB/中间件", "drill": None},
                {"label": "平均SLA", "value": "%.2f%%" % avg, "trend": "", "sub": "TOP20 应用", "drill": None},
            ],
            "charts": [{"type": "bar", "title": "依赖与调用最多的 TOP10 应用",
                        "labels": [x["app"] for x in rows[:10]],
                        "values": [x["up"] + x["down"] + x["deps"] for x in rows[:10]],
                        "colors": [GREEN] * 10}],
            "columns": [
                {"key": "app", "title": "应用系统", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "up", "title": "上游调用方", "type": "num"},
                {"key": "down", "title": "下游调用", "type": "num"},
                {"key": "deps", "title": "资源依赖", "type": "num"},
                {"key": "sla", "title": "SLA", "type": "text"},
                {"key": "health", "title": "健康度", "type": "bar"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
            "drill": {"key": "app", "module": "cmdb", "sub": "topology", "param": "ci"},
        }

    # ----- 报表中心 -----
    def v_report_monthlyAlert(self, u, t, k):
        from . import reporting as R
        rp = R.MonthlyReport(self.store, self.engine, self.tickets, self.lake, self.iam)
        rep = rp.build(t)
        kpi = rep["kpi"]
        by_level = kpi["byLevel"]
        level_str = " · ".join("%s %d" % (lv, by_level.get(lv, 0))
                               for lv in ("紧急", "严重", "一般") if by_level.get(lv))
        trend = rep["trend"]
        months = [x["month"] for x in trend]
        vals = [x["alerts"] for x in trend]
        dept = rep["byDept"]
        top = rep["top10"]
        return {
            "title": "月度告警汇报", "desc": "基于真实引擎 / 工单快照的月度汇总，支持一键导出（HTML/可转Word）",
            "summary": [
                {"label": "本月告警总数", "value": f"{kpi['totalAlerts']:,}", "trend": "累计", "sub": "全系统告警量", "drill": _drill("alert", "analysis")},
                {"label": "活跃告警", "value": str(kpi["activeAlerts"]), "trend": "引擎触发", "sub": level_str or "-", "drill": _drill("alert", "console")},
                {"label": "工单/已处置", "value": f"{kpi['totalTickets']}/{kpi['resolvedTickets']}", "trend": "↓", "sub": "处置率 %.1f%%" % kpi["resolveRate"], "drill": _drill("alert", "ticket")},
                {"label": "平均健康度", "value": "%.1f%%" % (kpi["avgHealth"] * 100), "trend": "系统均值", "sub": "%d 套系统" % kpi["systems"], "drill": _drill("health", "overview")},
            ],
            "charts": [
                {"type": "line", "title": "近6月告警趋势（本月真实·其余演示）", "labels": months, "values": vals, "colors": [GREEN]},
                {"type": "pie", "title": "部门告警占比", "labels": [d["dept"] for d in dept],
                 "values": [d["alerts"] for d in dept], "colors": PALETTE[:5]},
            ],
            "columns": [
                {"key": "rank", "title": "排名", "type": "num"},
                {"key": "system", "title": "业务系统", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "alerts", "title": "告警数", "type": "num"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "health", "title": "健康度", "type": "bar"},
            ],
            "rows": [{"rank": x["rank"], "system": x["system"], "dept": x["dept"],
                      "alerts": x["alerts"], "status": x["status"], "health": x["health"]} for x in top],
            "actions": [
                {"label": "导出月度告警汇报(HTML)", "api": "/api/report/monthly/export",
                 "method": "GET", "target": "download", "kind": "ghost",
                 "filename": "月度告警汇报_%s.html" % rep["meta"]["month"]},
                {"label": "下载Word(.docx)", "api": "/api/report/monthly/export?fmt=docx",
                 "method": "GET", "target": "download", "kind": "primary",
                 "filename": "月度告警汇报_%s.docx" % rep["meta"]["month"]},
                {"label": "在线预览", "api": "/api/report/monthly/export",
                 "method": "GET", "target": "open", "kind": "ghost"},
            ],
        }

    def v_report_systemAccess(self, u, t, k):
        rng = _rng(t, k)
        dept = self.store.dept_summary(t)
        rows = []
        total_plan = self.store.stats(t)["systems"]
        done = total_plan
        for d in dept:
            plan = max(1, round(d["systems"] * rng.range(90, 110) / 100))
            acc = d["systems"]
            rate = f"{round(acc / plan * 100)}%"
            rows.append({"dept": d["dept"], "plan": plan, "access": acc,
                         "rate": rate, "status": "已达标" if acc >= plan else "进行中"})
        return {
            "title": "系统接入进度", "desc": "各部门系统接入完成情况",
            "summary": [
                {"label": "计划系统", "value": str(sum(r["plan"] for r in rows)), "trend": "", "sub": "", "drill": _drill("cmdb", "assets")},
                {"label": "已接入", "value": str(sum(r["access"] for r in rows)), "trend": "", "sub": "", "drill": _drill("cmdb", "assets")},
                {"label": "接入率", "value": "100%", "trend": "", "sub": ""},
                {"label": "剩余", "value": str(sum(r["plan"] - r["access"] for r in rows)), "trend": "", "sub": ""},
            ],
            "charts": [{"type": "bar", "title": "各部门接入率", "labels": [r["dept"] for r in rows],
                        "values": [int(r["rate"][:-1]) for r in rows], "colors": [GREEN] * 5}],
            "columns": [
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "plan", "title": "计划", "type": "num"},
                {"key": "access", "title": "已接入", "type": "num"},
                {"key": "rate", "title": "接入率", "type": "bar"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
        }

    def v_report_health(self, u, t, k):
        all_sys = self.store.systems(t)
        ss = sorted(all_sys, key=lambda s: s.health)[:18]
        rows = []
        for s in ss:
            advice = "正常运行" if s.health > 0.9 else ("关注容量" if s.health > 0.78 else "立即排查")
            rows.append({"name": s.name, "dept": s.dept, "health": s.health,
                         "status": s.status, "advice": advice})
        buckets = [("≥95%", 0), ("90-95%", 0), ("80-90%", 0), ("<80%", 0)]
        for s in all_sys:
            h = s.health if s.health <= 1.5 else s.health / 100
            i = 0 if h >= 0.95 else 1 if h >= 0.9 else 2 if h >= 0.8 else 3
            b = list(buckets[i]); b[1] += 1; buckets[i] = tuple(b)
        return {
            "title": "健康报告", "desc": "系统健康度评估与处置建议",
            "charts": [
                {"type": "pie", "title": "健康度分级分布", "labels": [b[0] for b in buckets],
                 "values": [b[1] for b in buckets],
                 "colors": [GREEN, "#2EB872", "#FF9F40", "#E84C3D"]},
                {"type": "bar", "title": "健康度最低 10 套系统",
                 "labels": [r["name"] for r in rows[:10]],
                 "values": [round(r["health"] * 100 if r["health"] <= 1.5 else r["health"], 1)
                            for r in rows[:10]],
                 "colors": ["#E84C3D"] * 10},
            ],
            "summary": [
                {"label": "健康系统", "value": str(sum(1 for s in self.store.systems(t) if s.status == "正常")), "trend": "", "sub": "", "drill": _drill("health", "overview")},
                {"label": "预警", "value": str(sum(1 for s in self.store.systems(t) if s.status == "预警")), "trend": "关注", "sub": "", "drill": _drill("health", "overview")},
                {"label": "告警", "value": str(sum(1 for s in self.store.systems(t) if s.status == "告警")), "trend": "关注", "sub": "", "drill": _drill("health", "overview")},
                {"label": "离线", "value": str(sum(1 for s in self.store.systems(t) if s.status == "离线")), "trend": "关注", "sub": "", "drill": _drill("health", "overview")},
                {"label": "平均健康度", "value": f"{sum(s.health for s in self.store.systems(t))/max(1,len(self.store.systems(t))):.2%}", "trend": "", "sub": "", "drill": _drill("health", "overview")},
            ],
            "columns": [
                {"key": "name", "title": "系统", "type": "text"},
                {"key": "dept", "title": "部门", "type": "text"},
                {"key": "health", "title": "健康度", "type": "bar"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "advice", "title": "处置建议", "type": "text"},
            ],
            "rows": rows,
        }

    # ----- 平台监控（监控平台自身）-----
    def _pm_health(self):
        if self.dataflow is not None:
            try:
                return self.dataflow.health()
            except Exception:
                pass
        return []

    def v_pm_overview(self, u, t, k):
        comps = self._pm_health()
        healthy = sum(1 for c in comps if c["status"] == "健康")
        degraded = sum(1 for c in comps if c["status"] != "健康")
        avg_health = (sum(c["health"] for c in comps) / len(comps)) if comps else 1.0
        summary = [
            {"label": "组件总数", "value": str(len(comps)), "trend": "", "sub": ""},
            {"label": "健康", "value": str(healthy), "trend": "", "sub": ""},
            {"label": "异常/降级", "value": str(degraded), "trend": "关注" if degraded else "", "sub": ""},
            {"label": "平台健康度", "value": "%.1f%%" % (avg_health * 100), "trend": "", "sub": "综合评分"},
        ]
        if self.dataflow is not None:
            snap = self.dataflow.snapshot()
            summary.append({"label": "数据流", "value": "运行中" if snap.get("running") else "未启用",
                            "trend": "", "sub": "Kafka→CH→Iceberg"})
        rows = [{"comp": c["name"], "type": c["type"], "status": c["status"],
                 "health": "%.1f%%" % (c["health"] * 100), "detail": c.get("detail", "")}
                for c in comps]
        return {
            "title": "平台组件总览", "desc": "智能运维平台自身组件健康（实时探测 Kafka/ClickHouse/Iceberg/主库）",
            "summary": summary,
            "charts": [
                {"type": "pie", "title": "组件健康分布",
                 "labels": ["健康", "降级", "异常", "未启用"],
                 "values": [healthy,
                            sum(1 for c in comps if c["status"] == "降级"),
                            sum(1 for c in comps if c["status"] == "异常"),
                            sum(1 for c in comps if c["status"] == "未启用")],
                 "colors": [GREEN, "#FF9F40", "#E84C3D", "#95A5A6"]},
            ],
            "columns": [
                {"key": "comp", "title": "组件", "type": "text"},
                {"key": "type", "title": "类型", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "health", "title": "健康度", "type": "bar"},
                {"key": "detail", "title": "详情", "type": "text"},
            ],
            "rows": rows,
        }

    def v_pm_jobs(self, u, t, k):
        rng = _rng(t, k)
        rows = []
        for i in range(10):
            rows.append({
                "job": f"调度任务-{i+1:02d}",
                "type": rng.pick(["指标采集", "报表生成", "数据清洗", "拓扑刷新"]),
                "cron": rng.pick(["0 */1 * * *", "0 2 * * *", "*/5 * * * *", "0 0 * * 1"]),
                "last": f"2026-11-01 {rng.range(0,23):02d}:{rng.range(0,59):02d}",
                "status": rng.pick(["成功", "成功", "失败", "运行中"]),
                "cost": f"{rng.range(1, 60)}s",
            })
        return {
            "title": "调度任务", "desc": "平台内部定时任务",
            "summary": [
                {"label": "任务数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "成功率", "value": f"{round(sum(1 for r in rows if r['status']=='成功')/len(rows)*100)}%", "trend": "", "sub": ""},
                {"label": "失败", "value": str(sum(1 for r in rows if r["status"] == "失败")), "trend": "关注", "sub": ""},
            ],
            "columns": [
                {"key": "job", "title": "任务", "type": "text"},
                {"key": "type", "title": "类型", "type": "text"},
                {"key": "cron", "title": "调度", "type": "text"},
                {"key": "last", "title": "上次执行", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "cost", "title": "耗时", "type": "text"},
            ],
            "rows": rows,
        }

    def v_pm_resources(self, u, t, k):
        rng = _rng(t, k)
        res = ["CPU", "内存", "磁盘", "网络带宽", "连接数"]
        rows = []
        for r in res:
            total = rng.choice([256, 512, 1024, 2048, 10000]) if False else rng.range(100, 2048)
            used = int(total * rng.range(30, 90) / 100)
            rows.append({"res": r, "total": f"{total}", "used": f"{used}",
                         "rate": f"{round(used/total*100)}%", "trend": rng.pick(["↑", "↓", "→"])})
        return {
            "title": "资源用量", "desc": "平台基础设施资源占用",
            "summary": [
                {"label": "CPU使用率", "value": "62%", "trend": "↑", "sub": ""},
                {"label": "内存使用率", "value": "71%", "trend": "↑", "sub": ""},
                {"label": "磁盘使用率", "value": "48%", "trend": "→", "sub": ""},
            ],
            "columns": [
                {"key": "res", "title": "资源", "type": "text"},
                {"key": "total", "title": "总量", "type": "text"},
                {"key": "used", "title": "已用", "type": "text"},
                {"key": "rate", "title": "使用率", "type": "bar"},
                {"key": "trend", "title": "趋势", "type": "text"},
            ],
            "rows": rows,
        }

    def v_pm_components(self, u, t, k):
        comps = self._pm_health()
        rows = [{"comp": c["name"], "type": c["type"], "status": c["status"],
                 "health": "%.1f%%" % (c["health"] * 100),
                 "last": _fmt_ts(c.get("last_check", 0))} for c in comps]
        return {
            "title": "组件健康", "desc": "平台组件实例级健康实时探测",
            "summary": [
                {"label": "组件数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "健康", "value": str(sum(1 for r in rows if r["status"] == "健康")), "trend": "", "sub": ""},
                {"label": "异常/降级", "value": str(sum(1 for r in rows if r["status"] != "健康")), "trend": "关注", "sub": ""},
            ],
            "columns": [
                {"key": "comp", "title": "组件", "type": "text"},
                {"key": "type", "title": "类型", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "health", "title": "健康度", "type": "bar"},
                {"key": "last", "title": "最近探测", "type": "text"},
            ],
            "rows": rows,
        }

    def v_pm_dataflow(self, u, t, k):
        snap = self.dataflow.snapshot() if self.dataflow else {}
        comps = self._pm_health() if self.dataflow else []
        pipe = next((c for c in comps if c["name"] == "数据流管道"), None)
        rows = [
            {"metric": "数据流状态", "value": "运行中" if snap.get("running") else "未启用", "status": "正常"},
            {"metric": "累计采集(→Kafka)", "value": str(snap.get("kafka_produced", 0)), "status": "正常"},
            {"metric": "Kafka 消费", "value": str(snap.get("kafka_consumed", 0)), "status": "正常"},
            {"metric": "ClickHouse 指标行", "value": str(snap.get("ch_metrics_rows", 0)), "status": "正常"},
            {"metric": "ClickHouse 告警行", "value": str(snap.get("ch_alerts_rows", 0)), "status": "正常"},
            {"metric": "Iceberg 湖仓行", "value": str(snap.get("iceberg_metrics_rows", 0)), "status": "正常"},
            {"metric": "累计错误", "value": str(snap.get("errors", 0)), "status": "正常"},
            {"metric": "最近采集", "value": _fmt_ts(snap.get("last_collect_ts", 0)), "status": "正常"},
            {"metric": "最近落库(CH)", "value": _fmt_ts(snap.get("last_ch_ts", 0)), "status": "正常"},
            {"metric": "最近快照(Iceberg)", "value": _fmt_ts(snap.get("last_iceberg_ts", 0)), "status": "正常"},
        ]
        return {
            "title": "数据流监控", "desc": "实时数据流管道指标：采集→Kafka→ClickHouse→Iceberg",
            "summary": [
                {"label": "管道状态", "value": pipe["status"] if pipe else "未启用", "trend": "", "sub": ""},
                {"label": "写入ClickHouse", "value": str(snap.get("ch_metrics_rows", 0)), "trend": "", "sub": "指标行"},
                {"label": "写入Iceberg", "value": str(snap.get("iceberg_metrics_rows", 0)), "trend": "", "sub": "湖仓行"},
            ],
            "columns": [
                {"key": "metric", "title": "指标", "type": "text"},
                {"key": "value", "title": "数值", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
        }

    def v_pm_logs(self, u, t, k):
        rng = _rng(t, k)
        rows = []
        for i in range(12):
            rows.append({
                "time": f"2026-11-01 {rng.range(0,23):02d}:{rng.range(0,59):02d}:{rng.range(0,59):02d}",
                "comp": rng.pick(["采集Agent", "告警引擎", "存储层", "门户服务", "认证服务"]),
                "level": rng.pick(["INFO", "WARN", "ERROR"]),
                "msg": rng.pick(["心跳正常", "GC耗时偏高", "连接重建", "缓存刷新完成", "线程池扩容"]),
            })
        return {
            "title": "平台日志", "desc": "平台自身运行日志",
            "summary": [
                {"label": "日志条数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "ERROR", "value": str(sum(1 for r in rows if r["level"] == "ERROR")), "trend": "关注", "sub": ""},
            ],
            "columns": [
                {"key": "time", "title": "时间", "type": "text"},
                {"key": "comp", "title": "组件", "type": "text"},
                {"key": "level", "title": "级别", "type": "level"},
                {"key": "msg", "title": "信息", "type": "text"},
            ],
            "rows": rows,
        }

    # ----- 系统管理 -----
    def v_sys_users(self, u, t, k):
        rng = _rng(t, k)
        base = [
            {"user": "admin", "name": "超级管理员", "role": "超级管理员", "tenant": "全部租户", "status": "启用"},
            {"user": "ops_admin", "name": "运维管理员", "role": "租户管理员", "tenant": "智能运维总部", "status": "启用"},
            {"user": "dev_zhang", "name": "张开发", "role": "数据开发", "tenant": "智能运维总部", "status": "启用"},
            {"user": "operator_li", "name": "李运维", "role": "运维值班员", "tenant": "智能运维总部", "status": "启用"},
            {"user": "viewer_wang", "name": "王只读", "role": "只读访客", "tenant": "智能运维总部", "status": "启用"},
        ]
        rows = []
        for i, b in enumerate(base):
            rows.append({**b, "last": f"2026-{rng.range(10,11):02d}-{rng.range(1,30):02d} {rng.range(8,20):02d}:{rng.range(0,59):02d}"})
        return {
            "title": "用户管理", "desc": "平台用户与角色绑定",
            "summary": [
                {"label": "用户数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "启用", "value": str(sum(1 for r in rows if r["status"] == "启用")), "trend": "", "sub": ""},
                {"label": "角色数", "value": "5", "trend": "", "sub": ""},
            ],
            "columns": [
                {"key": "user", "title": "账号", "type": "text"},
                {"key": "name", "title": "姓名", "type": "text"},
                {"key": "role", "title": "角色", "type": "text"},
                {"key": "tenant", "title": "主租户", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "last", "title": "最近登录", "type": "text"},
            ],
            "rows": rows,
        }

    def v_sys_tenants(self, u, t, k):
        rows = []
        for tid, name in self.iam.tenants.items():
            rows.append({
                "id": tid,
                "name": name,
                "systems": len(self.store.systems(tid)),
                "metrics": self.store.total_metrics(tid),
                "status": "启用",
            })
        return {
            "title": "租户管理", "desc": "多租户隔离与配额",
            "summary": [
                {"label": "租户数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "系统总数", "value": str(sum(r["systems"] for r in rows)), "trend": "", "sub": ""},
                {"label": "指标总数", "value": f"{sum(r['metrics'] for r in rows):,}", "trend": "", "sub": ""},
            ],
            "columns": [
                {"key": "id", "title": "租户ID", "type": "text"},
                {"key": "name", "title": "名称", "type": "text"},
                {"key": "systems", "title": "系统数", "type": "num"},
                {"key": "metrics", "title": "指标数", "type": "num"},
                {"key": "status", "title": "状态", "type": "status"},
            ],
            "rows": rows,
        }

    def v_sys_roles(self, u, t, k):
        rows = []
        for role, perms in self.iam.ROLE_PERMS.items():
            users = sum(1 for un, ud in self.iam.users.items() if role in ud["roles"])
            rows.append({"role": role, "perms": len(perms), "users": users,
                         "desc": "通配权限" if "*" in perms else "模块级权限"})
        return {
            "title": "角色权限", "desc": "RBAC 角色与权限点",
            "summary": [
                {"label": "角色数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "权限点", "value": str(sum(r["perms"] for r in rows)), "trend": "", "sub": "含通配"},
            ],
            "columns": [
                {"key": "role", "title": "角色", "type": "text"},
                {"key": "perms", "title": "权限数", "type": "num"},
                {"key": "users", "title": "用户数", "type": "num"},
                {"key": "desc", "title": "说明", "type": "text"},
            ],
            "rows": rows,
        }

    # ----- 配置中心 -----
    def _config_rows(self, grp):
        repo = self.repo
        if repo is None:
            return []
        rows = []
        for c in repo.list_configs(grp):
            val = c.get("value", "")
            if c.get("secret"):
                val = "******" if val else "(空)"
            rows.append({
                "grp": c.get("grp", ""),
                "key": c.get("key", ""),
                "value": val,
                "type": c.get("val_type", "text"),
                "desc": c.get("desc", ""),
                "__actions": [
                    {"label": "编辑", "color": "green", "method": "POST",
                     "api": "/api/config",
                     "body": {"grp": c.get("grp"), "key": c.get("key")},
                     "target": "form",
                     "form": [
                         {"name": "grp", "type": "hidden", "value": c.get("grp")},
                         {"name": "key", "type": "hidden", "value": c.get("key")},
                         {"name": "value", "label": c.get("desc") or c.get("key"),
                          "type": "text", "value": ("" if c.get("secret") else c.get("value", ""))},
                     ]},
                ],
            })
        return rows

    def v_config_general(self, u, t, k):
        rows = self._config_rows("general")
        return {
            "title": "基础配置", "desc": "平台基础参数（名称、默认租户、会话、主题）",
            "summary": [{"label": "配置项", "value": str(len(rows)), "trend": "", "sub": "", "drill": None}],
            "columns": [
                {"key": "key", "title": "配置项", "type": "text"},
                {"key": "desc", "title": "说明", "type": "text"},
                {"key": "value", "title": "值", "type": "text"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
        }

    def v_config_dataflow(self, u, t, k):
        rows = self._config_rows("dataflow")
        return {
            "title": "数据流配置", "desc": "Kafka / ClickHouse / Iceberg 连接与采集参数",
            "summary": [
                {"label": "配置项", "value": str(len(rows)), "trend": "", "sub": "", "drill": None},
                {"label": "数据流", "value": "已启用" if self.dataflow and self.dataflow.stats.get("enabled") else "未启用",
                 "trend": "", "sub": "", "drill": None},
            ],
            "columns": [
                {"key": "key", "title": "配置项", "type": "text"},
                {"key": "desc", "title": "说明", "type": "text"},
                {"key": "value", "title": "值", "type": "text"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
        }

    def v_config_feature(self, u, t, k):
        rows = self._config_rows("feature")
        return {
            "title": "功能开关", "desc": "模块级功能启用 / 停用",
            "summary": [{"label": "开关项", "value": str(len(rows)), "trend": "", "sub": "", "drill": None}],
            "columns": [
                {"key": "key", "title": "功能", "type": "text"},
                {"key": "desc", "title": "说明", "type": "text"},
                {"key": "value", "title": "状态", "type": "status"},
                {"key": "__action", "title": "操作", "type": "action"},
            ],
            "rows": rows,
        }

    def v_sys_audit(self, u, t, k):
        import time as _t
        rows = []
        # 读取 Repository 中真实持久化的审计记录（含模块/对象/IP/级别）
        repo = self.repo
        if repo is not None:
            for a in repo.list_audit(300):
                ts = a.get("ts")
                ts = _t.strftime("%Y-%m-%d %H:%M:%S", _t.localtime(float(ts))) if ts else ""
                lvl = a.get("level") or "info"
                rows.append({
                    "time": ts,
                    "user": a.get("username", ""),
                    "action": a.get("action", ""),
                    "module": a.get("module", "") or "-",
                    "object": a.get("detail", ""),
                    "ip": a.get("ip", "") or "-",
                    "level": lvl,
                    "result": "成功",
                })
        if not rows:
            rows = [{"time": "-", "user": "-", "action": "-", "module": "-",
                     "object": "暂无审计记录", "ip": "-", "level": "info", "result": "-"}]
        return {
            "title": "操作审计", "desc": "关键操作审计日志（来自持久化审计表，含模块/IP/级别）",
            "summary": [
                {"label": "审计条数", "value": str(len(rows)), "trend": "", "sub": ""},
                {"label": "本次会话", "value": u, "trend": "", "sub": ""},
            ],
            "columns": [
                {"key": "time", "title": "时间", "type": "text"},
                {"key": "user", "title": "用户", "type": "text"},
                {"key": "action", "title": "操作", "type": "text"},
                {"key": "module", "title": "模块", "type": "text"},
                {"key": "object", "title": "对象", "type": "text"},
                {"key": "ip", "title": "来源IP", "type": "text"},
                {"key": "level", "title": "级别", "type": "level"},
                {"key": "result", "title": "结果", "type": "status"},
            ],
            "rows": rows,
        }

    def v_report_snaps(self, u, t, k):
        """报告快照：月度告警概览的定时快照历史，支持手动生成与下载。"""
        import time as _t
        snaps = _ent_rows(self.repo, t, "report_snap", 200)
        snaps.sort(key=lambda x: -float(x.get("ts") or 0))
        rows = []
        for s in snaps:
            ts = s.get("ts")
            ts_s = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(float(ts))) if ts else "-"
            kpi = s.get("kpi") or {}
            top = s.get("top10") or []
            rows.append({
                "month": s.get("month") or "-",
                "alerts": f"{int(kpi.get('totalAlerts') or 0):,}",
                "active": kpi.get("activeAlerts", 0),
                "resolve": "%.1f%%" % (kpi.get("resolveRate") or 0.0),
                "health": "%.1f%%" % ((kpi.get("avgHealth") or 0) * 100),
                "top1": (top[0].get("system") + "（%d 条）" % top[0].get("alerts", 0))
                        if top else "-",
                "revisions": s.get("revisions") or 1,
                "by": s.get("by") or "-",
                "time": ts_s,
                "__actions": [
                    {"label": "下载 JSON", "api": "/api/report/snap/export?id=%s&fmt=json"
                     % s.get("id"), "method": "GET", "target": "download",
                     "filename": "月度告警快照_%s.json" % s.get("month")},
                    {"label": "下载 CSV", "api": "/api/report/snap/export?id=%s&fmt=csv"
                     % s.get("id"), "method": "GET", "target": "download",
                     "filename": "月度告警快照_%s.csv" % s.get("month")},
                ],
            })
        if not rows:
            rows = [{"month": "-", "alerts": "-", "active": "-", "resolve": "-",
                     "health": "-", "top1": "暂无快照，点击上方按钮生成",
                     "revisions": "-", "by": "-", "time": "-", "__actions": []}]
        return {
            "title": "报告快照", "desc": "月度告警概览的定时快照与手动存档：每月 1 日自动生成，"
                                        "生成后站内信通知订阅用户，支持 JSON / CSV 下载",
            "summary": [
                {"label": "快照份数", "value": str(len(rows)), "trend": "按月存档", "sub": "同月覆盖计数", "drill": None},
                {"label": "最近快照", "value": rows[0].get("month", "-"), "trend": rows[0].get("time", ""),
                 "sub": "by %s" % rows[0].get("by", "-"), "drill": None},
            ],
            "columns": [
                {"key": "month", "title": "月份", "type": "text"},
                {"key": "alerts", "title": "告警总数", "type": "num"},
                {"key": "active", "title": "活跃告警", "type": "num"},
                {"key": "resolve", "title": "处置率", "type": "text"},
                {"key": "health", "title": "平均健康度", "type": "text"},
                {"key": "top1", "title": "告警最多系统", "type": "text"},
                {"key": "revisions", "title": "版本", "type": "num"},
                {"key": "by", "title": "生成人", "type": "text"},
                {"key": "time", "title": "生成时间", "type": "text"},
                {"key": "ops", "title": "操作", "type": "text"},
            ],
            "rows": rows,
            "actions": [
                {"label": "生成本月快照", "api": "/api/ext/v4/report/snap/create",
                 "method": "POST", "kind": "primary", "body": {},
                 "confirm": "基于当前真实数据生成本月告警概览快照？"},
                {"label": "刷新", "api": "", "method": "GET", "kind": "ghost", "refresh": True},
            ],
        }

    def v_sys_shares(self, u, t, k):
        """分享链接管理：平台内生成的只读分享令牌，可吊销、可过期。"""
        import time as _t
        shares = _ent_rows(self.repo, t, "share_link", 300)
        shares.sort(key=lambda x: -float(x.get("ts") or 0))
        now = time.time()
        rows = []
        for s in shares:
            exp = float(s.get("expires") or 0)
            revoked = int(s.get("revoked") or 0)
            status = "已吊销" if revoked else ("已过期" if exp and exp < now else "有效")
            exp_s = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(exp)) if exp else "永久"
            token = s.get("token") or ""
            rows.append({
                "url": "/share-view.html?token=%s" % token,
                "module": "%s / %s" % (s.get("module"), s.get("sub")),
                "title": s.get("title") or "-",
                "by": s.get("by") or "-",
                "created": _t.strftime("%Y-%m-%d %H:%M", _t.localtime(float(s.get("ts") or now))),
                "expires": exp_s,
                "status": status,
                "__actions": ([{"label": "吊销", "api": "/api/ext/v4/share/revoke",
                                "method": "POST", "body": {"token": token},
                                "confirm": "确认吊销该分享链接？外部访问将立即失效"}]
                              if status == "有效" else []),
            })
        if not rows:
            rows = [{"url": "-", "module": "-", "title": "暂无分享链接（顶栏「分享」按钮可生成）",
                     "by": "-", "created": "-", "expires": "-", "status": "-",
                     "__actions": []}]
        valid = sum(1 for s in shares if not int(s.get("revoked") or 0)
                    and (not float(s.get("expires") or 0) or float(s.get("expires")) > now))
        return {
            "title": "分享链接", "desc": "平台内生成的免登录只读分享链接：令牌鉴权、可过期、可吊销，"
                                        "吊销后外部访问立即失效",
            "summary": [
                {"label": "分享总数", "value": str(len(rows)), "trend": "", "sub": "当前租户"},
                {"label": "有效链接", "value": str(valid), "trend": "", "sub": "未吊销且未过期"},
            ],
            "columns": [
                {"key": "url", "title": "分享链接", "type": "text"},
                {"key": "module", "title": "视图", "type": "text"},
                {"key": "title", "title": "标题", "type": "text"},
                {"key": "by", "title": "创建人", "type": "text"},
                {"key": "created", "title": "创建时间", "type": "text"},
                {"key": "expires", "title": "过期时间", "type": "text"},
                {"key": "status", "title": "状态", "type": "status"},
                {"key": "ops", "title": "操作", "type": "text"},
            ],
            "rows": rows,
        }

def _rng_aux(seed):
    return D.RNG(seed)


def _ent_rows(repo, tenant, kind, limit=300):
    """直接读通用实体表并合并 data JSON（视图层轻量使用，避免依赖扩展服务）。"""
    if repo is None:
        return []
    try:
        rows = repo.cmdb_list("ext_entities", tenant, {"kind": kind}, limit)
    except Exception:
        return []
    out = []
    for r in rows or []:
        d = r.get("data") or {}
        if isinstance(d, str):
            try:
                d = json.loads(d)
            except Exception:
                d = {}
        if not isinstance(d, dict):
            d = {}
        x = dict(d)
        x.update({k: v for k, v in r.items() if k not in ("data",) and v is not None})
        out.append(x)
    return out
