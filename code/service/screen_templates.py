# -*- coding: utf-8 -*-
"""大屏模板库：内置场景化看板，支持一键克隆成租户自己的草稿看板。

面板 source 必须与 web/screen-common.js 的 SOURCES 保持一致；
span: 1=1/3 宽, 2=2/3 宽, 3=全宽（12 列网格）。
link=True 的钻取面板从看板联动状态取系统；params.sys 作为初始/回退系统。
"""
import copy

LINK_TOKEN = "$link"


def _p(source, span=1, title=None, link=False, sys="", pos=None, params=None):
    d = {"source": source, "span": span}
    if title:
        d["title"] = title
    if link:
        d["link"] = True
    pp = {}
    if link or sys:
        pp["sys"] = LINK_TOKEN if link else sys
    if params:
        pp.update(params)
    if pp:
        d["params"] = pp
    # 自由排版坐标（仅 layout=free 的看板使用，单位 px）
    if pos:
        d["pos"] = {"x": pos[0], "y": pos[1], "w": pos[2], "h": pos[3]}
    return d


TEMPLATES = [
    {
        "key": "ops_overview",
        "name": "运维总览大屏",
        "group": "综合",
        "desc": "值班室主屏：核心 KPI + 部门告警 + 系统状态 + 告警 TOP10 + 指标趋势",
        "icon": "🖥",
        "needs_sys": False,
        "panels": [
            _p("workbench_kpi", 3),
            _p("workbench_dept_alerts", 2),
            _p("workbench_status_pie", 1),
            _p("alert_analysis_top10", 2),
            _p("metric_trend_collect", 1),
            _p("alert_analysis_top10_table", 3),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "alert_wall",
        "name": "告警指挥大屏",
        "group": "告警",
        "desc": "告警专题墙：TOP10、级别分布、今日趋势、TOP10 明细、部门处置与原始告警",
        "icon": "🚨",
        "needs_sys": False,
        "panels": [
            _p("alert_analysis_top10", 2),
            _p("alert_analysis_level", 1),
            _p("alert_analysis_trend", 3),
            _p("alert_analysis_top10_table", 2),
            _p("alert_analysis_dept", 1),
            _p("alert_list_table", 3),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "metric_health",
        "name": "指标健康大屏",
        "group": "指标",
        "desc": "指标专题：采集量/健康度/告警量三条趋势 + 指标目录、指标看板与逐小时明细",
        "icon": "📈",
        "needs_sys": False,
        "panels": [
            _p("metric_trend_collect", 2),
            _p("metric_trend_health", 1),
            _p("metric_trend_alarm", 3),
            _p("metric_manage_table", 2),
            _p("metric_board_table", 1),
            _p("metric_trend_table", 3),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "single_system",
        "name": "单系统钻取大屏（联动）",
        "group": "联动",
        "desc": "点击左侧指标目录中的任一系统，右侧 5 个钻取面板同步切换该系统",
        "icon": "🔗",
        "needs_sys": True,
        "panels": [
            _p("metric_manage_table", 2, "指标目录（点击系统行联动）"),
            _p("metric_detail_kpi", 1, link=True),
            _p("metric_detail_trend", 1, link=True),
            _p("metric_detail_metrics", 1, link=True),
            _p("metric_detail_hourly", 2, link=True),
            _p("metric_detail_alerts", 1, link=True),
        ],
        "linkage": {"enabled": True, "defaultSys": ""},
    },
    {
        "key": "duty_watch",
        "name": "值班监控大屏",
        "group": "综合",
        "desc": "值班视角：核心 KPI + 实时告警列表 + 采集任务状态 + 告警趋势与状态分布",
        "icon": "🕒",
        "needs_sys": False,
        "panels": [
            _p("workbench_kpi", 3),
            _p("alert_list_table", 2),
            _p("metric_collect_table", 1),
            _p("alert_analysis_trend", 2),
            _p("workbench_status_pie", 1),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "linked_board",
        "name": "健康度联动大屏",
        "group": "联动",
        "desc": "从指标看板点选系统，联动展示单系统 KPI、采集趋势、指标清单与近期告警",
        "icon": "🎯",
        "needs_sys": True,
        "panels": [
            _p("metric_board_table", 2, "指标看板（点击系统行联动）"),
            _p("metric_detail_kpi", 1, link=True),
            _p("metric_detail_trend", 3, link=True),
            _p("metric_detail_metrics", 2, link=True),
            _p("metric_detail_alerts", 1, link=True),
        ],
        "linkage": {"enabled": True, "defaultSys": ""},
    },
    {
        "key": "cmdb_topology",
        "name": "CMDB 拓扑指挥大屏",
        "group": "拓扑",
        "desc": "全局分层拓扑 + 单系统依赖拓扑 + 变更影响面，点击左侧指标目录可动态切换系统",
        "icon": "🕸",
        "needs_sys": True,
        "panels": [
            _p("cmdb_topo_global", 3, "全局配置分层拓扑"),
            _p("metric_manage_table", 1, "系统清单（点击联动）"),
            _p("cmdb_topo_focus", 1, link=True),
            _p("cmdb_topo_impact", 1, link=True),
            _p("alert_list_table", 3, "实时告警"),
        ],
        "linkage": {"enabled": True, "defaultSys": ""},
    },
    {
        "key": "impact_wall",
        "name": "变更影响面大屏",
        "group": "拓扑",
        "desc": "变更评审专用：影响面着色拓扑 + 指标看板联动 + 告警与采集状态",
        "icon": "🧭",
        "needs_sys": True,
        "panels": [
            _p("workbench_kpi", 3),
            _p("metric_board_table", 1, "指标看板（点击联动）"),
            _p("cmdb_topo_impact", 2, link=True),
            _p("cmdb_topo_focus", 2, link=True),
            _p("alert_list_chart", 1),
        ],
        "linkage": {"enabled": True, "defaultSys": ""},
    },
    # ---------------- 炫酷驾驶舱（开箱即用 · 自由排版） ----------------
    {
        "key": "command_cockpit",
        "name": "全域指挥驾驶舱",
        "group": "驾驶舱",
        "desc": "深空科技风主屏：霓虹 KPI + 环形仪表 + 告警光带榜 + 迷你趋势 + 状态灯矩阵 + 实时告警，自由排版布局",
        "icon": "🛰️",
        "needs_sys": False,
        "layout": "free",
        "canvas": {"w": 1600, "h": 1000},
        "panels": [
            _p("cockpit_kpi", 3, "全域核心指标", pos=(14, 14, 1572, 150)),
            _p("cockpit_rank", 1, "告警 TOP 榜", pos=(14, 178, 510, 300)),
            _p("alert_analysis_trend", 1, "今日告警趋势", pos=(538, 178, 510, 300)),
            _p("cockpit_gauge", 1, "核心指标仪表", pos=(1062, 178, 524, 300)),
            _p("cockpit_spark", 2, "指标采集趋势", pos=(14, 492, 770, 230)),
            _p("cockpit_lights", 2, "系统状态灯矩阵", pos=(798, 492, 788, 230)),
            _p("alert_list_table", 3, "实时告警流", pos=(14, 736, 1572, 240)),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "neon_alert_wall",
        "name": "霓虹告警指挥墙",
        "group": "驾驶舱",
        "desc": "告警专题炫酷墙：霓虹数字 + 光带排行 + 环形仪表 + 状态灯 + 趋势与明细，自动排版即开即用",
        "icon": "🌃",
        "needs_sys": False,
        "panels": [
            _p("cockpit_kpi", 3, "告警态势总览"),
            _p("cockpit_rank", 1, "告警 TOP 榜"),
            _p("cockpit_gauge", 1, "指标仪表"),
            _p("cockpit_lights", 1, "状态灯矩阵"),
            _p("alert_analysis_trend", 2, "今日告警趋势"),
            _p("alert_analysis_top10_table", 1, "TOP10 明细"),
            _p("alert_list_table", 3, "实时告警流"),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "sre_war_room",
        "name": "SRE 作战室",
        "group": "驾驶舱",
        "desc": "稳定性作战室：分层拓扑 + 采集趋势 + 指标目录联动 + 状态灯 + 告警 TOP10 + 实时告警，自由排版大画布",
        "icon": "🎛️",
        "needs_sys": False,
        "layout": "free",
        "canvas": {"w": 1600, "h": 1140},
        "panels": [
            _p("cockpit_kpi", 3, "稳定性核心指标", pos=(14, 14, 1572, 150)),
            _p("cmdb_topo_global", 2, "全局配置分层拓扑", pos=(14, 178, 770, 340)),
            _p("cockpit_spark", 2, "指标采集趋势", pos=(798, 178, 788, 340)),
            _p("metric_manage_table", 1, "指标目录（点击系统联动）", pos=(14, 532, 510, 340)),
            _p("cockpit_lights", 1, "系统状态灯矩阵", pos=(538, 532, 510, 340)),
            _p("alert_analysis_top10", 1, "告警 TOP10", pos=(1062, 532, 524, 340)),
            _p("alert_list_table", 3, "实时告警流", pos=(14, 886, 1572, 220)),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    # ---------------- 整屏式大屏（iframe 承载完整独立大屏页） ----------------
    {
        "key": "bizops_ops_cockpit",
        "name": "企业智能运维监控大屏",
        "group": "驾驶舱",
        "desc": "中国企业智能运维监控大屏：核心 KPI + 全国节点实时流量地图（2D/3D 飞线）+ 告警趋势/级别/TOP10 + 部门指标 + 智能巡检 + 容灾备份 + 运维态势，整屏自由排版",
        "icon": "📡",
        "needs_sys": False,
        "layout": "free",
        "canvas": {"w": 1920, "h": 1080},
        "panels": [
            _p("bizops_ops", 3, "企业智能运维监控大屏", pos=(0, 0, 1920, 1080)),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    # ---------------- 3D 大屏（ECharts-GL 真实数据 · 自由排版） ----------------
    {
        "key": "s3d_alert_command",
        "name": "三维告警指挥驾驶舱",
        "group": "3D 大屏",
        "desc": "ECharts-GL 三维告警驾驶舱：核心指标 + 告警热力（系统×时段）+ 告警级别立方体（部门×级别）+ 全国飞线地图 + 告警 TOP10，自由排版大画布",
        "icon": "🧊",
        "needs_sys": False,
        "layout": "free",
        "canvas": {"w": 1600, "h": 1000},
        "panels": [
            _p("cockpit_kpi", 3, "核心指标", pos=(14, 14, 1572, 130)),
            _p("s3d_alert_heat", 1, "三维告警热力（系统×时段）", pos=(14, 158, 770, 390), params={"hours": 24}),
            _p("s3d_alert_level_cube", 1, "告警级别立方体（部门×级别）", pos=(798, 158, 788, 390), params={"hours": 24}),
            _p("s3d_flyline", 1, "全国节点实时流量（3D 飞线）", pos=(14, 562, 770, 420)),
            _p("echart_alert_top10", 1, "告警 TOP10（ECharts）", pos=(798, 562, 788, 420)),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "s3d_flyline_screen",
        "name": "全国飞线 3D 大屏",
        "group": "3D 大屏",
        "desc": "以全国飞线 3D 地图为主视觉的监控大屏：核心指标 + 3D 飞线地图 + 告警级别分布 + 告警趋势 + 告警 TOP10，自由排版整屏",
        "icon": "🌐",
        "needs_sys": False,
        "layout": "free",
        "canvas": {"w": 1920, "h": 1080},
        "panels": [
            _p("cockpit_kpi", 3, "核心指标", pos=(14, 14, 1892, 130)),
            _p("s3d_flyline", 2, "全国节点实时流量（3D 飞线）", pos=(14, 158, 1180, 908)),
            _p("echart_alert_level", 1, "告警级别分布（ECharts）", pos=(1210, 158, 696, 290)),
            _p("echart_alert_trend", 1, "今日告警趋势（ECharts）", pos=(1210, 472, 696, 290)),
            _p("echart_alert_top10", 1, "告警 TOP10（ECharts）", pos=(1210, 776, 696, 290)),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    {
        "key": "s3d_metric_cube",
        "name": "指标立方体 3D 大屏",
        "group": "3D 大屏",
        "desc": "指标维度可视化专题：核心指标 + 指标三维散点（均值/峰值/样本）+ 告警级别立方体 + 指标采集趋势 + 告警 TOP10，自由排版大画布",
        "icon": "📦",
        "needs_sys": False,
        "layout": "free",
        "canvas": {"w": 1600, "h": 1000},
        "panels": [
            _p("cockpit_kpi", 3, "核心指标", pos=(14, 14, 1572, 130)),
            _p("s3d_metric_scatter", 1, "指标三维散点（均值/峰值/样本）", pos=(14, 158, 770, 390), params={"hours": 24}),
            _p("s3d_alert_level_cube", 1, "告警级别立方体（部门×级别）", pos=(798, 158, 788, 390), params={"hours": 24}),
            _p("echart_metric_trend", 1, "指标采集趋势（ECharts）", pos=(14, 562, 770, 420)),
            _p("echart_alert_top10", 1, "告警 TOP10（ECharts）", pos=(798, 562, 788, 420)),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
    # ---------------- 2D+3D 综合（自动排版，演示设计器「兼备 2D 与 3D」能力） ----------------
    {
        "key": "s3d_combo_dashboard",
        "name": "2D+3D 综合监控大屏",
        "group": "综合",
        "desc": "同时融合 2D·ECharts 高质量图表与 3D·ECharts-GL 三维组件：核心指标 + 告警TOP10/级别/趋势/指标趋势（2D）+ 全国飞线/告警热力/级别立方体（3D），自动排版 12 列网格，即开即用",
        "icon": "🧊",
        "needs_sys": False,
        "layout": "auto",
        "canvas": {"w": 1600, "h": 1000},
        "panels": [
            _p("cockpit_kpi", 3, "核心指标"),
            _p("echart_alert_top10", 1, "告警 TOP10（2D·ECharts）"),
            _p("echart_alert_level", 1, "告警级别分布（2D·ECharts）"),
            _p("echart_alert_trend", 1, "今日告警趋势（2D·ECharts）"),
            _p("s3d_flyline", 3, "全国节点实时流量（3D 飞线）"),
            _p("s3d_alert_heat", 2, "三维告警热力（系统×时段·3D）", params={"hours": 24}),
            _p("s3d_alert_level_cube", 1, "告警级别立方体（部门×级别·3D）", params={"hours": 24}),
            _p("echart_metric_trend", 3, "指标采集趋势（2D·ECharts）"),
        ],
        "linkage": {"enabled": False, "defaultSys": ""},
    },
]


def list_templates():
    """模板摘要（列表页用，不含完整 panels）。"""
    return [{
        "key": t["key"], "name": t["name"], "group": t["group"],
        "desc": t["desc"], "icon": t["icon"],
        "needs_sys": bool(t.get("needs_sys")),
        "linked": bool((t.get("linkage") or {}).get("enabled")),
        "layout": t.get("layout", "auto"),
        "panel_count": len(t["panels"]),
        "preview": [p["source"] for p in t["panels"]],
    } for t in TEMPLATES]


def get_template(key):
    for t in TEMPLATES:
        if t["key"] == key:
            return copy.deepcopy(t)
    return None


def clone_definition(key, default_sys=""):
    """生成可持久化的 definition（对象格式：{panels, linkage}）。

    联动面板的 $link 占位符替换成用户选择的初始系统；link 标记保留，
    运行时由 ScreenCommon 的联动状态覆盖。
    """
    t = get_template(key)
    if not t:
        return None
    panels = []
    for p in t["panels"]:
        q = copy.deepcopy(p)
        q.setdefault("title", "")
        q.setdefault("params", {})
        if q["params"].get("sys") == LINK_TOKEN:
            q["params"]["sys"] = default_sys or ""
        panels.append(q)
    linkage = dict(t.get("linkage") or {"enabled": False, "defaultSys": ""})
    linkage["defaultSys"] = default_sys or linkage.get("defaultSys", "")
    out = {"panels": panels, "linkage": linkage}
    # 自由排版模板把布局模式、画布尺寸与每个面板的坐标一并带出，
    # 经 api._norm_definition 规范化后持久化，克隆完成即可直接拖拽调整。
    if t.get("layout") == "free":
        out["layout"] = "free"
        out["canvas"] = dict(t.get("canvas") or {"w": 1600, "h": 900})
    return out
