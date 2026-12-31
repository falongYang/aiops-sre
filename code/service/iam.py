# -*- coding: utf-8 -*-
"""IAM：多租户、用户、角色、PBKDF2 密码哈希、会话、通配符 RBAC、菜单目录。

身份、角色、租户、会话、操作审计均持久化到 Repository（SQLite / MySQL 双后端）。
"""
import hashlib
import os
import time
import json
import secrets

# ---------------------------------------------------------------------------
# 菜单目录：每个顶级模块含若干子菜单，子菜单绑定一个权限点
# 顺序即侧边栏展示顺序；SRE 可靠性工程为独立顶级模块，位于「监控大屏」之上
# ---------------------------------------------------------------------------
# 完整能力清单（含被合并的历史子菜单）：用于 /api/view 鉴权、别名重定向与页内分区。
# 精简后的实际侧栏见下方 MENU；此表不直接展示，但所有能力点必须保留。
MENU_FULL = [
    {"key": "workbench", "title": "工作台", "icon": "🏠", "sub": [
        {"key": "overview", "title": "运维总览", "perm": "workbench:view"},
    ]},
    {"key": "health", "title": "健康度管理", "icon": "💚", "sub": [
        {"key": "overview", "title": "健康总览", "perm": "health:overview"},
        {"key": "model", "title": "权重配置", "perm": "health:model"},
        {"key": "analysis", "title": "健康分析", "perm": "health:analysis"},
    ]},
    {"key": "task", "title": "任务中心", "icon": "⏱️", "sub": [
        {"key": "overview", "title": "任务总览", "perm": "task:overview"},
        {"key": "defs", "title": "任务配置", "perm": "task:defs"},
        {"key": "runs", "title": "运行记录", "perm": "task:runs"},
        {"key": "ingest", "title": "接入运行监控", "perm": "workbench:view"},
    ]},
    {"key": "alert", "title": "告警管理", "icon": "🔔", "sub": [
        {"key": "list", "title": "告警列表", "perm": "alert:list"},
        {"key": "console", "title": "告警处置台", "perm": "alert:list"},
        {"key": "rule", "title": "告警规则", "perm": "alert:rule"},
        {"key": "channel", "title": "通知渠道", "perm": "alert:channel"},
        {"key": "subscribe", "title": "告警订阅", "perm": "alert:subscribe"},
        {"key": "silence", "title": "静默维护", "perm": "alert:silence"},
        {"key": "stats", "title": "告警统计", "perm": "alert:stats"},
        {"key": "analysis", "title": "告警分析", "perm": "alert:analysis"},
        {"key": "archive", "title": "告警归档", "perm": "alert:archive"},
        {"key": "ticket", "title": "告警工单", "perm": "alert:ticket"},
        {"key": "ingest", "title": "告警接入配置", "perm": "alert:ingest"},
        {"key": "compress", "title": "告警压缩策略", "perm": "alert:compress"},
        {"key": "smart", "title": "智能聚类", "perm": "alert:smart"},
        {"key": "rca", "title": "根因链路", "perm": "alert:rca"},
    ]},
    {"key": "log", "title": "日志管理", "icon": "📜", "sub": [
        {"key": "search", "title": "日志检索", "perm": "log:search"},
        {"key": "query", "title": "结构化检索", "perm": "log:query"},
        {"key": "ingest", "title": "日志接入", "perm": "log:ingest"},
        {"key": "rules", "title": "日志告警规则", "perm": "log:rules"},
        {"key": "collect", "title": "采集任务", "perm": "log:collect"},
        {"key": "parse", "title": "解析任务", "perm": "log:parse"},
        {"key": "analysis", "title": "日志分析", "perm": "log:analysis"},
        {"key": "archive", "title": "日志归档", "perm": "log:archive"},
    ]},
        {"key": "metric", "title": "指标管理", "icon": "📈", "sub": [
            {"key": "overview", "title": "指标总览", "perm": "metric:overview"},
            {"key": "manage", "title": "指标目录", "perm": "metric:manage"},
            {"key": "trend", "title": "指标趋势", "perm": "metric:trend"},
            {"key": "board", "title": "指标看板", "perm": "metric:board"},
            {"key": "collect", "title": "采集管理", "perm": "metric:collect"},
            {"key": "config", "title": "指标配置", "perm": "metric:config"},
            {"key": "detail", "title": "指标详情", "perm": "metric:detail"},
            {"key": "catalog", "title": "指标体系建设", "perm": "metric:catalog"},
            {"key": "query", "title": "指标查询", "perm": "metric:query"},
        {"key": "analysis", "title": "指标分析", "perm": "metric:analysis"},
        {"key": "archive", "title": "指标归档", "perm": "metric:archive"},
    ]},
    {"key": "cmdb", "title": "CMDB 配置管理", "icon": "🗂️", "sub": [
        {"key": "assets", "title": "配置项台账", "perm": "cmdb:assets"},
        {"key": "models", "title": "模型管理", "perm": "cmdb:models"},
        {"key": "relations", "title": "关系管理", "perm": "cmdb:relations"},
        {"key": "topology", "title": "拓扑视图", "perm": "cmdb:topology"},
        {"key": "discovery", "title": "自动发现", "perm": "cmdb:discovery"},
        {"key": "ai", "title": "智能治理", "perm": "cmdb:ai"},
        {"key": "changes", "title": "变更记录", "perm": "cmdb:changes"},
        {"key": "appmap", "title": "应用地图", "perm": "cmdb:appmap"},
        {"key": "impact", "title": "影响面分析", "perm": "cmdb:impact"},
    ]},
    {"key": "itsm", "title": "ITSM 服务台", "icon": "🗂️", "sub": [
        {"key": "tickets", "title": "工单列表", "perm": "itsm:view"},
        {"key": "board", "title": "工单看板", "perm": "itsm:view"},
        {"key": "queues", "title": "队列与 SLA", "perm": "itsm:view"},
        {"key": "stats", "title": "服务统计", "perm": "itsm:view"},
    ]},
    {"key": "sre", "title": "SRE 可靠性工程", "icon": "🛡️", "sub": [
        {"key": "slo", "title": "SLO 预算", "perm": "sre:slo"},
        {"key": "reliability", "title": "可靠性指标", "perm": "sre:reliability"},
        {"key": "dora", "title": "交付效能", "perm": "sre:dora"},
        {"key": "incidents", "title": "事故管理", "perm": "sre:incidents"},
        {"key": "service", "title": "SRE 服务与策略", "perm": "sre:service"},
        {"key": "playbooks", "title": "自动化剧本", "perm": "sre:playbooks"},
        {"key": "records", "title": "执行记录", "perm": "sre:records"},
        {"key": "policies", "title": "燃尽告警策略", "perm": "sre:policies"},
        {"key": "oncall", "title": "值班排班", "perm": "sre:oncall"},
        {"key": "roster", "title": "值班排班表", "perm": "sre:oncall"},
        {"key": "postmortems", "title": "事故复盘", "perm": "sre:postmortems"},
        {"key": "deployments", "title": "部署与变更", "perm": "sre:deployments"},
        {"key": "config", "title": "算法参数", "perm": "sre:config"},
    ]},
    {"key": "telecom", "title": "电信增强", "icon": "📡", "sub": [
        {"key": "assurance", "title": "重保模式", "perm": "telecom:view"},
        {"key": "gov", "title": "告警治理", "perm": "telecom:view"},
        {"key": "ingest", "title": "数据接入", "perm": "telecom:view"},
        {"key": "security", "title": "安全合规", "perm": "telecom:view"},
    ]},
        {"key": "screen", "title": "监控大屏", "icon": "📺", "sub": [
            {"key": "overview", "title": "总体态势", "perm": "screen:overall"},
            {"key": "alertTop10", "title": "告警排行", "perm": "screen:alertTop10"},
            {"key": "deptHealth", "title": "部门健康", "perm": "screen:deptHealth"},
            {"key": "designer", "title": "大屏设计器", "perm": "screen:designer"},
            {"key": "templates", "title": "大屏模板库", "perm": "screen:designer"},
        ]},
    {"key": "report", "title": "报表中心", "icon": "📊", "sub": [
        {"key": "monthlyAlert", "title": "月度告警", "perm": "report:monthlyAlert"},
        {"key": "snaps", "title": "报告快照", "perm": "report:snaps"},
        {"key": "health", "title": "健康报告", "perm": "report:health"},
        {"key": "datasource", "title": "数据源管理", "perm": "report:datasource"},
        {"key": "dataview", "title": "数据视图", "perm": "report:dataview"},
        {"key": "viz", "title": "可视化设计", "perm": "report:viz"},
        {"key": "service", "title": "数据服务", "perm": "report:service"},
    ]},
    {"key": "pm", "title": "平台监控", "icon": "🛰️", "sub": [
        {"key": "overview", "title": "组件总览", "perm": "pm:overview"},
        {"key": "jobs", "title": "调度任务", "perm": "pm:jobs"},
        {"key": "resources", "title": "资源用量", "perm": "pm:resources"},
        {"key": "components", "title": "组件健康", "perm": "pm:components"},
        {"key": "dataflow", "title": "数据流监控", "perm": "pm:dataflow"},
        {"key": "logs", "title": "平台日志", "perm": "pm:logs"},
    ]},
    {"key": "config", "title": "配置中心", "icon": "🔧", "sub": [
        {"key": "objects", "title": "配置对象管理", "perm": "config:objects"},
        {"key": "general", "title": "基础配置", "perm": "config:general"},
        {"key": "dataflow", "title": "数据流配置", "perm": "config:dataflow"},
        {"key": "feature", "title": "功能开关", "perm": "config:feature"},
    ]},
    {"key": "sys", "title": "系统管理", "icon": "⚙️", "sub": [
        {"key": "console", "title": "系统总览", "perm": "sys:overview:view"},
        {"key": "users", "title": "用户管理", "perm": "sys:user:view"},
        {"key": "roles", "title": "角色管理", "perm": "sys:role:view"},
        {"key": "funcperm", "title": "功能权限", "perm": "sys:perm:view"},
        {"key": "dataperm", "title": "数据权限", "perm": "sys:data:view"},
        {"key": "orgs", "title": "机构管理", "perm": "sys:org:view"},
        {"key": "tenants", "title": "租户管理", "perm": "sys:tenant:view"},
        {"key": "config", "title": "系统参数", "perm": "sys:config:view"},
        {"key": "audit", "title": "操作审计", "perm": "sys:audit:view"},
        {"key": "shares", "title": "分享链接", "perm": "sys:share:view"},
        {"key": "sessions", "title": "在线会话", "perm": "sys:session:view"},
    ]},
    # 平台字典：原 SRE 术语字典升级为覆盖全平台模块的术语与算法释义中心
    {"key": "dict", "title": "平台字典", "icon": "📖", "sub": [
        {"key": "glossary", "title": "平台术语字典", "perm": "sre:glossary"},
    ]},
    # 平台帮助：接口清单、鉴权说明与接入指引（所有登录角色可见）
    {"key": "help", "title": "平台帮助", "icon": "❓", "sub": [
        {"key": "api", "title": "API 文档中心", "perm": "workbench:view"},
        {"key": "guide", "title": "数据接入指南", "perm": "workbench:view"},
    ]},
]

# ---------------------------------------------------------------------------
# 精简后的侧栏菜单：功能重复或可合并的子菜单收敛为一个入口，
# 被合并的能力通过入口页顶部的「本页分区」切换访问（merge 中为历史 module/sub）。
# 例：日志检索 / 结构化检索 → 一个「日志检索」入口 + 两个分区；
#     告警归档 / 日志归档 / 指标归档 → 配置中心下一个「归档策略」入口 + 三个分区。
# ---------------------------------------------------------------------------
MENU = [
    {"key": "workbench", "title": "工作台", "icon": "🏠", "sub": [
        {"key": "overview", "title": "运维总览", "perm": "workbench:view"},
    ]},
    {"key": "health", "title": "健康度管理", "icon": "💚", "sub": [
        {"key": "overview", "title": "健康总览", "perm": "health:overview",
         "merge": ["health/analysis"]},
        {"key": "model", "title": "权重配置", "perm": "health:model"},
    ]},
    {"key": "task", "title": "任务中心", "icon": "⏱️", "sub": [
        {"key": "overview", "title": "任务中心", "perm": "task:overview",
         "merge": ["task/defs", "task/runs"]},
        {"key": "ingest", "title": "接入工作台", "perm": "workbench:view",
         "merge": ["log/ingest", "log/collect", "log/parse", "metric/collect",
                   "metric/config", "alert/ingest"]},
    ]},
    {"key": "alert", "title": "告警管理", "icon": "🔔", "sub": [
        {"key": "console", "title": "告警处置台", "perm": "alert:list",
         "merge": ["alert/list"]},
        {"key": "rule", "title": "告警规则", "perm": "alert:rule"},
        {"key": "channel", "title": "通知与订阅", "perm": "alert:channel",
         "merge": ["alert/subscribe"]},
        {"key": "silence", "title": "静默维护", "perm": "alert:silence"},
        {"key": "analysis", "title": "告警分析", "perm": "alert:analysis",
         "merge": ["alert/stats"]},
        {"key": "ticket", "title": "告警工单", "perm": "alert:ticket"},
        {"key": "compress", "title": "告警压缩策略", "perm": "alert:compress"},
        {"key": "smart", "title": "告警智能分析", "perm": "alert:smart",
         "merge": ["alert/rca"]},
    ]},
    {"key": "log", "title": "日志管理", "icon": "📜", "sub": [
        {"key": "search", "title": "日志检索", "perm": "log:search",
         "merge": ["log/query"]},
        {"key": "rules", "title": "日志告警规则", "perm": "log:rules"},
        {"key": "analysis", "title": "日志智能分析", "perm": "log:analysis"},
    ]},
    {"key": "metric", "title": "指标管理", "icon": "📈", "sub": [
        {"key": "query", "title": "指标探索", "perm": "metric:query",
         "merge": ["metric/trend", "metric/detail", "metric/overview", "metric/board"]},
        {"key": "catalog", "title": "指标目录", "perm": "metric:catalog",
         "merge": ["metric/manage", "metric/config"]},
        {"key": "analysis", "title": "指标分析", "perm": "metric:analysis"},
    ]},
    {"key": "cmdb", "title": "CMDB 配置管理", "icon": "🗂️", "sub": [
        {"key": "assets", "title": "配置项台账", "perm": "cmdb:assets"},
        {"key": "models", "title": "模型与拓扑", "perm": "cmdb:models",
         "merge": ["cmdb/relations", "cmdb/topology", "cmdb/discovery", "cmdb/ai"]},
        {"key": "appmap", "title": "应用地图", "perm": "cmdb:appmap"},
        {"key": "impact", "title": "影响面分析", "perm": "cmdb:impact"},
        {"key": "changes", "title": "变更记录", "perm": "cmdb:changes"},
    ]},
    {"key": "itsm", "title": "ITSM 服务台", "icon": "🗂️", "sub": [
        {"key": "tickets", "title": "工单列表", "perm": "itsm:view"},
        {"key": "board", "title": "工单看板", "perm": "itsm:view"},
        {"key": "queues", "title": "队列与 SLA", "perm": "itsm:view"},
        {"key": "stats", "title": "服务统计", "perm": "itsm:view"},
    ]},
    {"key": "sre", "title": "SRE 可靠性工程", "icon": "🛡️", "sub": [
        {"key": "slo", "title": "SLO 预算", "perm": "sre:slo"},
        {"key": "reliability", "title": "可靠性指标", "perm": "sre:reliability"},
        {"key": "dora", "title": "交付效能", "perm": "sre:dora"},
        {"key": "incidents", "title": "事故与复盘", "perm": "sre:incidents",
         "merge": ["sre/postmortems"]},
        {"key": "service", "title": "SRE 服务与策略", "perm": "sre:service"},
        {"key": "playbooks", "title": "自动化与执行", "perm": "sre:playbooks",
         "merge": ["sre/records"]},
        {"key": "policies", "title": "燃尽告警策略", "perm": "sre:policies"},
        {"key": "oncall", "title": "值班排班", "perm": "sre:oncall",
         "merge": ["sre/roster"]},
        {"key": "deployments", "title": "部署与变更", "perm": "sre:deployments"},
    ]},
    {"key": "telecom", "title": "电信增强", "icon": "📡", "sub": [
        {"key": "assurance", "title": "重保模式", "perm": "telecom:view"},
        {"key": "gov", "title": "告警治理", "perm": "telecom:view"},
        {"key": "ingest", "title": "数据接入", "perm": "telecom:view"},
        {"key": "security", "title": "安全合规", "perm": "telecom:view"},
    ]},
    {"key": "screen", "title": "监控大屏", "icon": "📺", "sub": [
        {"key": "overview", "title": "态势大屏", "perm": "screen:overall",
         "merge": ["screen/alertTop10", "screen/deptHealth"]},
        {"key": "designer", "title": "大屏设计器", "perm": "screen:designer",
         "merge": ["screen/templates"]},
    ]},
    {"key": "report", "title": "报表中心", "icon": "📊", "sub": [
        {"key": "charts", "title": "汇总图表中心", "perm": "report:charts"},
        {"key": "monthlyAlert", "title": "月度告警", "perm": "report:monthlyAlert"},
        {"key": "health", "title": "健康报告", "perm": "report:health"},
        {"key": "snaps", "title": "报告快照", "perm": "report:snaps"},
        {"key": "datasource", "title": "报表资产", "perm": "report:datasource",
         "merge": ["report/dataview", "report/viz", "report/service"]},
    ]},
    {"key": "pm", "title": "平台监控", "icon": "🛰️", "sub": [
        {"key": "overview", "title": "组件总览", "perm": "pm:overview",
         "merge": ["pm/components"]},
        {"key": "jobs", "title": "调度任务", "perm": "pm:jobs"},
        {"key": "resources", "title": "资源用量", "perm": "pm:resources"},
        {"key": "dataflow", "title": "数据流监控", "perm": "pm:dataflow"},
        {"key": "logs", "title": "平台日志", "perm": "pm:logs"},
    ]},
    {"key": "config", "title": "配置中心", "icon": "🔧", "sub": [
        {"key": "objects", "title": "配置管理", "perm": "config:objects",
         "merge": ["config/general", "config/dataflow", "config/feature", "sre/config"]},
        {"key": "archive", "title": "归档策略", "perm": "config:objects",
         "merge": ["alert/archive", "log/archive", "metric/archive"]},
    ]},
    {"key": "sys", "title": "系统管理", "icon": "⚙️", "sub": [
        {"key": "console", "title": "系统总览", "perm": "sys:overview:view"},
        {"key": "users", "title": "用户与角色", "perm": "sys:user:view",
         "merge": ["sys/roles"]},
        {"key": "funcperm", "title": "权限管理", "perm": "sys:perm:view",
         "merge": ["sys/dataperm"]},
        {"key": "orgs", "title": "组织与租户", "perm": "sys:org:view",
         "merge": ["sys/tenants"]},
        {"key": "config", "title": "系统参数", "perm": "sys:config:view"},
        {"key": "audit", "title": "操作审计", "perm": "sys:audit:view"},
        {"key": "shares", "title": "分享链接", "perm": "sys:share:view"},
        {"key": "sessions", "title": "在线会话", "perm": "sys:session:view"},
    ]},
    {"key": "help", "title": "平台帮助", "icon": "❓", "sub": [
        {"key": "api", "title": "帮助与字典", "perm": "workbench:view",
         "merge": ["help/guide", "dict/glossary"]},
    ]},
]

# 派生表：全量能力点（鉴权用）、别名（旧链接/收藏重定向）、标题（面包屑）。
FULL_SUBS = {}
for _m in MENU_FULL:
    for _s in _m["sub"]:
        FULL_SUBS[(_m["key"], _s["key"])] = (_s["title"], _s["perm"])
for _m in MENU:
    for _s in _m["sub"]:
        FULL_SUBS.setdefault((_m["key"], _s["key"]), (_s["title"], _s["perm"]))

MENU_ALIASES = {}
MENU_SECTIONS = {}
for _m in MENU:
    for _s in _m["sub"]:
        _target = "%s/%s" % (_m["key"], _s["key"])
        _keys = [_target] + list(_s.get("merge") or [])
        MENU_SECTIONS[_target] = _keys
        for _k in _keys[1:]:
            MENU_ALIASES[_k] = _target

MENU_TITLES = {"%s/%s" % k: v[0] for k, v in FULL_SUBS.items()}
MENU_FLAT = {}
for (_mkey, _skey), (_title, _perm) in FULL_SUBS.items():
    MENU_FLAT.setdefault(_perm, (_mkey, _skey, _title))


def perm_for(module, sub):
    """返回任意（含被合并的）子菜单所需权限点，供 /api/view 接口鉴权。"""
    hit = FULL_SUBS.get((module, sub))
    return hit[1] if hit else None


def section_keys(module, sub, perms):
    """合并入口的可见分区：入口自身 + 被合并且当前角色有权访问的能力。"""
    keys = MENU_SECTIONS.get("%s/%s" % (module, sub)) or ["%s/%s" % (module, sub)]
    out = []
    for k in keys:
        mod, sb = k.split("/", 1)
        hit = FULL_SUBS.get((mod, sb))
        if hit and has_perm(perms, hit[1]):
            out.append({"module": mod, "sub": sb,
                        "title": MENU_TITLES.get(k, hit[0]),
                        "origin": k != "%s/%s" % (module, sub)})
    return out

# 角色权限定义
ROLE_PERMS = {
    "超级管理员": ["*"],
    "租户管理员": ["workbench:view", "alert:*", "log:*", "metric:*", "cmdb:*",
                 "screen:*", "report:*", "pm:*", "sys:*", "health:*", "task:*",
                 "config:*", "sre:*", "itsm:view", "itsm:manage", "telecom:view",
                 "ext:read", "ext:admin", "sre_identity:manage", "sre_catalog:read", "sre_catalog:manage"],
    "数据开发": ["workbench:view", "alert:*", "log:*", "metric:*", "cmdb:*",
               "screen:*", "report:*", "pm:*", "health:*", "task:*",
               "config:*", "sre:*", "itsm:view", "telecom:view", "ext:read", "ext:admin"],
    "运维值班员": ["workbench:view", "alert:list", "alert:stats", "alert:analysis", "alert:ticket",
                "alert:ingest", "alert:compress", "alert:smart", "alert:rca",
                "log:search", "log:query", "log:ingest", "log:rules",
                "metric:overview", "metric:collect", "metric:config", "metric:detail",
                "metric:catalog", "metric:query", "metric:analysis",
                "cmdb:assets", "cmdb:models", "cmdb:relations", "cmdb:topology",
                "cmdb:discovery", "cmdb:changes", "cmdb:impact", "screen:*",
                "report:monthlyAlert", "report:snaps", "report:charts", "report:datasource",
                "pm:overview", "health:*", "task:overview",
                "task:runs", "sre:*", "itsm:view", "itsm:manage", "telecom:view",
                "config:objects", "ext:read", "ext:admin"],
    "只读访客": ["workbench:view", "alert:list", "alert:rca", "log:search", "log:query",
              "metric:overview", "metric:catalog", "metric:query", "metric:analysis",
              "cmdb:assets", "cmdb:models", "cmdb:relations", "cmdb:topology",
              "cmdb:impact", "screen:*", "report:monthlyAlert", "report:snaps",
              "report:charts", "report:datasource", "health:overview",
              "task:overview", "task:runs", "sre:*", "itsm:view", "telecom:view",
              "config:objects", "ext:read"],
}


def pwd_hash(password: str, salt: bytes = None) -> str:
    if salt is None:
        salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100000)
    return salt.hex() + "$" + dk.hex()


def pwd_verify(password: str, stored: str) -> bool:
    try:
        salt_hex, dk_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        return pwd_hash(password, salt).split("$", 1)[1] == dk_hex
    except Exception:
        return False


def has_perm(perms, need: str) -> bool:
    for p in perms:
        if p == "*" or p == need:
            return True
        if p.endswith(":*"):
            prefix = p[:-2]
            if need == prefix or need.startswith(prefix + ":"):
                return True
    return False


class SessionStore:
    """会话存储：后端为 Repository（SQLite / MySQL 双后端）。"""

    def __init__(self, repo):
        self.repo = repo
        self.session_life = 3600 * 8

    def create(self, username, tenant):
        sid = secrets.token_hex(16)
        exp = time.time() + self.session_life
        self.repo.create_session(sid, username, tenant, exp)
        return sid

    def get(self, sid):
        r = self.repo.get_session(sid)
        if not r:
            return None
        if r["exp"] < time.time():
            self.repo.delete_session(sid)
            return None
        return {"user": r["username"], "tenant": r["tenant"], "exp": r["exp"]}

    def set_tenant(self, sid, tenant):
        s = self.get(sid)
        if s:
            self.repo.set_session_tenant(sid, tenant, time.time() + self.session_life)
        return s

    def delete(self, sid):
        self.repo.delete_session(sid)


class IAM:
    def __init__(self, repo):
        self.repo = repo
        self.session_life = 3600 * 8
        self._load()
        self.sessions = SessionStore(repo)

    def _load(self):
        # 租户
        trows = self.repo.list_tenants()
        if not trows:
            for tid, name in [("hq", "智能运维总部"), ("prov-a", "某省分公司"),
                              ("ext-b", "外部生态伙伴B")]:
                self.repo.save_tenant(tid, name)
            trows = self.repo.list_tenants()
        self.tenants = {r["id"]: r["name"] for r in trows}

        # 角色权限：内置角色随版本升级自动补齐新增权限点（不覆盖用户额外授予的权限）
        rrows = self.repo.list_roles()
        changed = False
        for name, perms in ROLE_PERMS.items():
            cur = next((r for r in rrows if r["name"] == name), None)
            if cur is None:
                self.repo.save_role(name, perms)
                changed = True
            else:
                old = json.loads(cur["perms"])
                merged = old + [p for p in perms if p not in old]
                if merged != old:
                    self.repo.save_role(name, merged)
                    changed = True
        if changed or not rrows:
            rrows = self.repo.list_roles()
        self.roles = {r["name"]: json.loads(r["perms"]) for r in rrows}

        # 用户
        urows = self.repo.list_users()
        if not urows:
            seed = [
                ("admin", "Admin@123", "*", ["超级管理员"]),
                ("ops_admin", "OpsAdmin@123", "hq", ["租户管理员"]),
                ("dev_zhang", "Dev@123", "hq", ["数据开发"]),
                ("operator_li", "Ops@123", "hq", ["运维值班员"]),
                ("viewer_wang", "View@123", "hq", ["只读访客"]),
            ]
            # 部署时可通过环境变量 OPS_ADMIN_PASSWORD 一次性覆盖初始超级管理员口令
            # （仅在首次无用户时生效；未设置则保留内置默认口令，便于离线演示）
            def _init_pwd(name, default):
                if name == "admin" and os.environ.get("OPS_ADMIN_PASSWORD"):
                    return os.environ["OPS_ADMIN_PASSWORD"]
                return default

            for uname, pwd, tenant, roles in seed:
                self.repo.save_user(uname, pwd_hash(_init_pwd(uname, pwd)), tenant, roles)
            urows = self.repo.list_users()
        self.users = {r["username"]: {"password": r["password"], "tenant": r["tenant"],
                                     "roles": json.loads(r["roles"])} for r in urows}

    def perms_of(self, username):
        u = self.users.get(username)
        if not u:
            return []
        perms = set()
        for role in u["roles"]:
            for p in self.roles.get(role, []):
                perms.add(p)
        return list(perms)

    def accessible_tenants(self, username):
        u = self.users.get(username)
        if not u:
            return []
        if u["tenant"] == "*":
            return list(self.tenants.keys())
        return [u["tenant"]]

    def login(self, username, password):
        u = self.users.get(username)
        if not u or not pwd_verify(password, u["password"]):
            return None
        # 超级管理员初始进入主租户 hq；其可访问租户列表仍包含所有租户（见 accessible_tenants）
        home = "hq" if u["tenant"] == "*" else u["tenant"]
        sid = self.sessions.create(username, home)
        return sid

    def visible_menu(self, username):
        perms = self.perms_of(username)
        out = []
        for m in MENU:
            subs = []
            for s in m["sub"]:
                if not has_perm(perms, s["perm"]):
                    continue
                item = {k: v for k, v in s.items() if k != "merge"}
                item["sections"] = section_keys(m["key"], s["key"], perms)
                subs.append(item)
            if subs:
                out.append({"key": m["key"], "title": m["title"],
                            "icon": m["icon"], "sub": subs})
        return out

    def check(self, username, perm):
        return has_perm(self.perms_of(username), perm)

    def audit(self, username, action, detail="", tenant="", module="",
               target="", ip="", level="info"):
        self.repo.add_audit(username, action, detail, tenant, module,
                            target, ip, level)

    # ---------------- 数据权限 ----------------
    def scope_rows(self, only_enabled=False):
        """读取全局数据权限对象（统一存放在 hq 租户，作用于所有租户）。"""
        try:
            rows = self.repo.cmdb_list("ext_entities", "hq",
                                       {"kind": "data_scope"}, 500)
        except Exception:
            try:
                rows = self.repo._q(
                    "SELECT * FROM ext_entities WHERE kind='data_scope'")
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
            x.update({k: v for k, v in r.items() if k != "data" and v is not None})
            x["enabled"] = int(x.get("enabled") or 0)
            for k in ("tenants", "depts", "systems"):
                v = x.get(k)
                if isinstance(v, str):
                    x[k] = [s.strip() for s in v.replace("，", ",").split(",") if s.strip()]
                elif not isinstance(v, list):
                    x[k] = []
            if only_enabled and not x["enabled"]:
                continue
            out.append(x)
        return out

    def data_scope_for(self, username, tenant=None):
        """解析某用户最终生效的数据范围：用户级 > 角色级 > 全部数据。"""
        u = self.users.get(username) or {}
        perms = self.perms_of(username)
        base = {"mode": "all", "label": "全部数据", "tenants": [], "depts": [],
                "systems": [], "row_limit": 0, "source": "默认规则",
                "subject": username, "subject_type": "user"}
        if "*" in perms:
            return dict(base, source="超级管理员（不受限）")
        rows = self.scope_rows(only_enabled=True)
        pick = next((r for r in rows if r.get("subject_type") == "user"
                     and r.get("subject") == username), None)
        if not pick:
            for role in u.get("roles", []):
                pick = next((r for r in rows if r.get("subject_type") == "role"
                             and r.get("subject") == role), None)
                if pick:
                    break
        if not pick:
            return base
        mode = pick.get("mode") or "all"
        depts, systems = pick.get("depts") or [], pick.get("systems") or []
        label = {"all": "全部数据", "tenant": "按租户", "dept": "按部门",
                 "system": "按系统"}.get(mode, "全部数据")
        if depts:
            label += "（%d 个部门）" % len(depts)
        elif systems:
            label += "（%d 套系统）" % len(systems)
        return {"mode": mode, "label": label,
                "tenants": pick.get("tenants") or [], "depts": depts,
                "systems": systems, "row_limit": int(pick.get("row_limit") or 0),
                "source": ("用户级" if pick.get("subject_type") == "user" else "角色级")
                          + "策略：" + str(pick.get("subject") or ""),
                "subject": pick.get("subject") or "",
                "subject_type": pick.get("subject_type") or ""}

    def scope_allows(self, scope, dept="", system="", tenant=""):
        """判断一条业务数据是否落在用户可见范围内。"""
        mode = (scope or {}).get("mode", "all")
        if mode == "all":
            return True
        if mode == "tenant":
            return not scope.get("tenants") or tenant in scope["tenants"]
        if mode == "dept":
            return not scope.get("depts") or dept in scope["depts"]
        if mode == "system":
            return not scope.get("systems") or system in scope["systems"]
        return True

    # ---------------- 门户上下文（与门户/工作台联动） ----------------
    def portal_context(self, username, tenant=None):
        u = self.users.get(username) or {}
        tenant = tenant or ("hq" if u.get("tenant") == "*" else u.get("tenant") or "hq")
        perms = self.perms_of(username)
        menu = self.visible_menu(username)
        scope = self.data_scope_for(username, tenant)
        # 常用快捷入口：优先工作台/告警/SRE/报表，且必须确实可见
        preferred = [("workbench", "overview"), ("health", "overview"),
                     ("task", "overview"), ("alert", "console"),
                     ("sre", "slo"), ("report", "charts"),
                     ("screen", "overview"), ("config", "objects")]
        quick = []
        for mod, sub in preferred:
            m = next((x for x in menu if x["key"] == mod), None)
            s = next((x for x in (m or {}).get("sub", []) if x["key"] == sub), None)
            if s:
                quick.append({"module": mod, "sub": sub, "title": s["title"],
                              "icon": m.get("icon", "")})
        return {
            "username": username,
            "tenant": tenant,
            "tenant_name": self.tenants.get(tenant, tenant),
            "roles": u.get("roles", []),
            "is_admin": "*" in perms,
            "perm_total": len(perms),
            "menu_modules": len(menu),
            "menu_subs": sum(len(m["sub"]) for m in menu),
            "scope": scope,
            "accessible_tenants": [{"id": t, "name": self.tenants.get(t, t)}
                                   for t in self.accessible_tenants(username)],
            "quick": quick,
            "note": "功能权限控制菜单与接口；数据权限控制可见的部门/系统数据范围。",
        }
