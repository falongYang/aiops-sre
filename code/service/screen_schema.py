# -*- coding: utf-8 -*-
"""大屏 Schema v2：迁移、归一化、校验与数据源目录。

契约见 docs/bigscreen-r5-design.md 第三节 / 第七节：
- v1 {panels,layout,canvas} / 面板数组 → v2 单页组件树；
- 读取宽容（缺省补齐、坐标夹取、id 去重），写入严格（未知 type/source 400）；
- 本模块只做纯函数计算，不读写文件 / 数据库，仅依赖标准库。
"""
import copy
import math
import re

VERSION = 2
DEFAULT_SIZE = {"w": 1920, "h": 1080}
MAX_PAGES = 20
MAX_COMPONENTS = 200
MIN_COMPONENT_W = 40
MIN_COMPONENT_H = 32
MAX_REFRESH_SEC = 3600
DEFAULT_PAGE_REFRESH = 15
LINK_TOKEN = "$link"

# v1 自动网格换算参数：margin 24 / gutter 16 / 行高 260（设计第三节）
GRID_COLS = 12
GRID_MARGIN = 24
GRID_GUTTER = 16
GRID_ROW_H = 260
FREE_CANVAS = {"w": 1600, "h": 900}

DEFAULT_THEME = {
    "bg": "#0e1b16", "panel": "#16302a", "text": "#e8f3ee",
    "muted": "#8fb3a6", "accent": "#2AB381", "border": "#23463c",
}
STYLE_DEFAULTS = {
    "title": "", "showTitle": True, "bg": "", "color": "", "accent": "",
    "radius": 8, "opacity": 1, "fontSize": 14, "padding": 12,
}

# 18 核心 + 4 扩展 + 3 兼容（chart/echart2d/echart3d 只服务历史数据）
TYPE_WHITELIST = (
    "metric-card", "line", "area", "bar", "hbar", "pie", "donut", "table",
    "scroll-list", "text", "clock", "date", "progress", "liquid", "heatmap",
    "image", "iframe", "divider",
    "rank", "sparkline", "lights", "topo",
    "chart", "echart2d", "echart3d",
)
TYPE_SET = frozenset(TYPE_WHITELIST)

# v1 source.kind → v2 type（设计第三节第 6 条）
_KIND_TO_TYPE = {
    "summary": "metric-card", "bigkpi": "metric-card", "chart": "chart",
    "table": "table", "topo": "topo", "frame": "iframe", "gauge": "progress",
    "rank": "rank", "spark": "sparkline", "lights": "lights",
    "echart2d": "echart2d", "echart3d": "echart3d",
}

_DRILL_RE = re.compile(r"^[A-Za-z0-9_.\-/]+$")

_SYS_PARAM = {"type": "string", "title": "系统", "dynamicEnum": "systems"}
_HOURS_PARAM = {"type": "integer", "title": "时间范围(小时)",
                "enum": [6, 12, 24, 48], "default": 24}
_DEPTH_PARAM = {"type": "integer", "title": "拓扑深度",
                "minimum": 1, "maximum": 5, "default": 1}
_METRIC_PARAM = {"type": "string", "title": "指标"}
_DEPT_PARAM = {"type": "string", "title": "部门"}
_LEVEL_PARAM = {"type": "string", "title": "告警级别"}


def _src(key, title, group, kind, needs_sys=False, params=None, refresh=30):
    return {
        "key": key, "title": title, "group": group, "kind": kind,
        "needsSys": bool(needs_sys),
        "paramSchema": copy.deepcopy(params or {}),
        "refreshSec": int(refresh),
    }


# 40 条数据源与 web/screen-common.js SOURCES（40 个 key）逐一对应；
# s3d_* 另外对应 /api/ext/screen/3d/{alert_heat,alert_level_cube,metric_scatter,flyline}。
SOURCE_CATALOG = [
    # 告警分析
    _src("alert_analysis_top10", "告警TOP10业务系统", "告警", "chart"),
    _src("alert_analysis_status", "系统状态分布", "告警", "chart"),
    _src("alert_analysis_level", "告警级别分布", "告警", "chart"),
    _src("alert_analysis_trend", "今日告警趋势", "告警", "chart"),
    _src("alert_analysis_top10_table", "告警TOP10明细", "告警", "table", refresh=60),
    _src("alert_analysis_dept", "各部门告警与处置", "告警", "table", refresh=60),
    # 指标趋势
    _src("metric_trend_collect", "指标采集量趋势", "指标", "chart"),
    _src("metric_trend_health", "平均健康度趋势", "指标", "chart"),
    _src("metric_trend_alarm", "告警量趋势", "指标", "chart"),
    _src("metric_trend_table", "今日逐小时指标", "指标", "table", refresh=60),
    # 工作台
    _src("workbench_kpi", "核心KPI", "总览", "summary"),
    _src("workbench_dept_alerts", "各部门告警分布", "总览", "chart"),
    _src("workbench_status_pie", "总览·系统状态分布", "总览", "chart"),
    # 明细表
    _src("metric_manage_table", "指标目录", "明细", "table", refresh=60),
    _src("metric_board_table", "指标看板", "明细", "table", refresh=60),
    _src("metric_collect_table", "采集任务", "明细", "table", refresh=60),
    _src("alert_list_table", "告警列表", "明细", "table", refresh=60),
    _src("alert_list_chart", "告警 TOP10 分布", "明细", "chart"),
    # 指标钻取详情（需 sys）
    _src("metric_detail_kpi", "单系统指标KPI", "钻取", "summary",
         needs_sys=True, params={"sys": _SYS_PARAM}),
    _src("metric_detail_trend", "单系统采集趋势", "钻取", "chart",
         needs_sys=True, params={"sys": _SYS_PARAM}),
    _src("metric_detail_metrics", "单系统指标清单", "钻取", "table",
         needs_sys=True, params={"sys": _SYS_PARAM}, refresh=60),
    _src("metric_detail_hourly", "单系统逐小时明细", "钻取", "table",
         needs_sys=True, params={"sys": _SYS_PARAM}, refresh=60),
    _src("metric_detail_alerts", "单系统近期告警", "钻取", "table",
         needs_sys=True, params={"sys": _SYS_PARAM}, refresh=60),
    # CMDB 拓扑（/api/ext/topology）
    _src("cmdb_topo_global", "全局分层拓扑", "拓扑", "topo",
         params={"depth": _DEPTH_PARAM}, refresh=60),
    _src("cmdb_topo_focus", "单系统依赖拓扑", "拓扑", "topo",
         needs_sys=True, params={"sys": _SYS_PARAM, "depth": _DEPTH_PARAM},
         refresh=60),
    _src("cmdb_topo_impact", "变更影响面拓扑", "拓扑", "topo",
         needs_sys=True, params={"sys": _SYS_PARAM, "depth": _DEPTH_PARAM},
         refresh=60),
    # 驾驶舱炫酷组件（复用 /api/view）
    _src("cockpit_kpi", "核心指标·霓虹数字", "驾驶舱", "bigkpi"),
    _src("cockpit_gauge", "健康度环形仪表", "驾驶舱", "gauge"),
    _src("cockpit_rank", "告警 TOP 榜·光带", "驾驶舱", "rank"),
    _src("cockpit_spark", "采集量迷你趋势", "驾驶舱", "spark"),
    _src("cockpit_lights", "系统状态灯矩阵", "驾驶舱", "lights"),
    _src("bizops_ops", "企业智能运维监控大屏", "驾驶舱", "frame", refresh=0),
    # 2D ECharts
    _src("echart_alert_top10", "告警TOP10·ECharts", "2D·ECharts", "echart2d"),
    _src("echart_alert_level", "告警级别分布·ECharts", "2D·ECharts", "echart2d"),
    _src("echart_alert_trend", "今日告警趋势·ECharts", "2D·ECharts", "echart2d"),
    _src("echart_metric_trend", "指标采集趋势·ECharts", "2D·ECharts", "echart2d"),
    # 3D ECharts-GL（/api/ext/screen/3d/*）
    _src("s3d_alert_heat", "三维告警热力", "3D 大屏", "echart3d",
         params={"hours": _HOURS_PARAM, "system": _SYS_PARAM,
                 "dept": _DEPT_PARAM}, refresh=60),
    _src("s3d_alert_level_cube", "告警级别立方体", "3D 大屏", "echart3d",
         params={"hours": _HOURS_PARAM, "dept": _DEPT_PARAM,
                 "level": _LEVEL_PARAM}, refresh=60),
    _src("s3d_metric_scatter", "指标三维散点", "3D 大屏", "echart3d",
         params={"hours": _HOURS_PARAM, "metric_key": _METRIC_PARAM},
         refresh=60),
    _src("s3d_flyline", "全国飞线地图(3D)", "3D 大屏", "echart3d", refresh=60),
]

SOURCE_KEYS = frozenset(s["key"] for s in SOURCE_CATALOG)
SOURCE_BY_KEY = {s["key"]: s for s in SOURCE_CATALOG}


def catalog():
    """数据源目录响应体：{version:2, sources:[...]}（返回副本，防调用方篡改常量）。"""
    return {"version": VERSION, "sources": copy.deepcopy(SOURCE_CATALOG)}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _finite(v):
    """转有限浮点数；非法 / NaN / ±Inf 返回 None。"""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def _clamp_num(v, lo, hi, default):
    n = _finite(v)
    if n is None:
        return float(default)
    return max(lo, min(hi, n))


def _as_bool(v):
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _as_dict(v):
    return v if isinstance(v, dict) else {}


def _as_list(v):
    return v if isinstance(v, list) else []


def _unique_id(v, fallback, used):
    base = v.strip() if isinstance(v, str) else ""
    if not base:
        base = fallback
    cand, n = base, 2
    while cand in used:
        cand = "%s-%d" % (base, n)
        n += 1
    used.add(cand)
    return cand


def _norm_drill(d):
    """drill 只允许内部 module/sub；非法结构降级为 None。"""
    if not isinstance(d, dict):
        return None
    module, sub = d.get("module"), d.get("sub")
    if not isinstance(module, str) or not module.strip():
        return None
    if not isinstance(sub, str) or not sub.strip():
        return None
    module, sub = module.strip(), sub.strip()
    if not _DRILL_RE.match(module) or not _DRILL_RE.match(sub):
        return None
    params = d.get("params")
    return {"module": module, "sub": sub,
            "params": copy.deepcopy(params) if isinstance(params, dict) else {}}


def _panel_span(p):
    try:
        span = int(p.get("span") or 1)
    except (TypeError, ValueError):
        span = 1
    return max(1, min(3, span))


# ---------------------------------------------------------------------------
# v1 → v2 迁移
# ---------------------------------------------------------------------------
def _looks_v2(raw):
    return (isinstance(raw, dict)
            and (raw.get("version") == VERSION or isinstance(raw.get("pages"), list)))


def _norm_canvas(c):
    """自由画布尺寸：缺省 1600×900；非法值兜底；倒置（竖屏）自动转横屏。"""
    d = _as_dict(c)
    w = _clamp_num(d.get("w"), 320, 8000, FREE_CANVAS["w"])
    h = _clamp_num(d.get("h"), 240, 8000, FREE_CANVAS["h"])
    if w < h:
        w, h = h, w
    return w, h


def _round8(v):
    return int(round(v / 8.0) * 8)


def _flow_positions(spans, size):
    """12 列流式网格：span s 占 4s 列，margin 24、gutter 16、行高 260。"""
    margin = GRID_MARGIN
    content_w = max(320.0, float(size["w"]) - 2 * margin)
    col_w = (content_w - (GRID_COLS - 1) * GRID_GUTTER) / GRID_COLS
    if col_w <= 0:
        col_w = max(1.0, content_w / GRID_COLS)
    out, row, col = [], 0, 0
    for span in spans:
        cols = max(1, min(3, int(span))) * 4
        if col + cols > GRID_COLS:
            row += 1
            col = 0
        x = margin + col * (col_w + GRID_GUTTER)
        y = margin + row * (GRID_ROW_H + GRID_GUTTER)
        w = cols * col_w + (cols - 1) * GRID_GUTTER
        out.append({"x": int(round(x)), "y": int(round(y)),
                    "w": int(round(w)), "h": GRID_ROW_H})
        col += cols
        if col >= GRID_COLS:
            row += 1
            col = 0
    return out


def _free_position(pos, canvas_size, size, fallback):
    """free 布局：旧画布坐标等比缩放到 1920×1080 并四舍五入到 8px。"""
    if not isinstance(pos, dict):
        return dict(fallback)
    cw, ch = canvas_size
    sx, sy = size["w"] / cw, size["h"] / ch

    def pick(key, fb, positive=False):
        n = _finite(pos.get(key))
        if n is None or (positive and n <= 0):
            return int(fb)
        return _round8(n * (sx if key in ("x", "w") else sy))

    return {"x": pick("x", fallback["x"]), "y": pick("y", fallback["y"]),
            "w": pick("w", fallback["w"], positive=True),
            "h": pick("h", fallback["h"], positive=True)}


def _warn(warn_out, msg):
    if isinstance(warn_out, list):
        warn_out.append(msg)


def _migrate_panel(p, index, layout, canvas_size, size, fallback, warn_out):
    if not isinstance(p, dict):
        _warn(warn_out, "panel[%d] 不是对象，已丢弃" % index)
        return None
    source = p.get("source")
    if not isinstance(source, str) or not source.strip():
        _warn(warn_out, "panel[%d] 缺少 source，已丢弃" % index)
        return None
    source = source.strip()
    cat = SOURCE_BY_KEY.get(source)
    if not cat:
        _warn(warn_out, "panel[%d] 未知 source=%s，已丢弃" % (index, source))
        return None
    ctype = _KIND_TO_TYPE.get(cat.get("kind"))
    if not ctype:
        _warn(warn_out, "panel[%d] source=%s 无法推断组件类型，已丢弃" % (index, source))
        return None

    params = copy.deepcopy(p.get("params")) if isinstance(p.get("params"), dict) else {}
    link = _as_bool(p.get("link"))
    if params.get("sys") == LINK_TOKEN:
        params["sys"] = ""
        link = True
    title = p.get("title")
    if not isinstance(title, str) or not title:
        title = cat.get("title") or ""

    props = {}
    transform = {"sort": "none", "limit": 0}
    max_rows = _finite(p.get("maxRows"))
    if max_rows is not None and max_rows > 0:
        props["maxRows"] = int(max_rows)
        transform["limit"] = int(max_rows)

    if layout == "free":
        pos = _free_position(p.get("pos"), canvas_size, size, fallback)
    else:
        pos = dict(fallback)

    return {
        "id": p.get("id"), "type": ctype,
        "x": pos["x"], "y": pos["y"], "w": pos["w"], "h": pos["h"],
        "z": index + 1, "locked": False, "hidden": False,
        "style": {"title": title, "showTitle": True},
        "props": props,
        "data": {"source": source, "params": params, "transform": transform,
                 "static": None},
        "link": link, "drill": p.get("drill"),
    }


def _migrate_v1(raw, warn_out=None):
    if isinstance(raw, list):
        panels, linkage, layout, canvas = raw, {}, "auto", None
    elif isinstance(raw, dict):
        panels = _as_list(raw.get("panels"))
        linkage = raw.get("linkage")
        layout = "free" if raw.get("layout") == "free" else "auto"
        canvas = raw.get("canvas")
    else:
        panels, linkage, layout, canvas = [], {}, "auto", None

    size = dict(DEFAULT_SIZE)
    canvas_size = _norm_canvas(canvas)
    spans = [_panel_span(p) if isinstance(p, dict) else 1 for p in panels]
    flow = _flow_positions(spans, size)

    components = []
    for i, p in enumerate(panels):
        comp = _migrate_panel(p, i, layout, canvas_size, size, flow[i], warn_out)
        if comp is not None:
            components.append(comp)

    return {
        "version": VERSION, "name": "",
        "size": size, "theme": copy.deepcopy(DEFAULT_THEME),
        "linkage": copy.deepcopy(linkage) if isinstance(linkage, dict) else {},
        "pages": [{"id": "p1", "name": "主页", "refreshSec": DEFAULT_PAGE_REFRESH,
                   "components": components}],
    }


# ---------------------------------------------------------------------------
# v2 归一化
# ---------------------------------------------------------------------------
def _norm_size(s):
    d = _as_dict(s)
    w = _clamp_num(d.get("w"), 320, 7680, DEFAULT_SIZE["w"])
    h = _clamp_num(d.get("h"), 240, 4320, DEFAULT_SIZE["h"])
    return {"w": int(round(w)), "h": int(round(h))}


def _norm_linkage(linkage):
    d = _as_dict(linkage)
    out = copy.deepcopy(d)
    out["enabled"] = _as_bool(d.get("enabled"))
    ds = d.get("defaultSys")
    out["defaultSys"] = ds.strip() if isinstance(ds, str) else ""
    return out


def _norm_component(c, index, size, used_ids):
    c = _as_dict(c)
    ctype = c.get("type")
    ctype = ctype.strip() if isinstance(ctype, str) else ""
    cid = _unique_id(c.get("id"), "c%d" % (index + 1), used_ids)

    w = int(round(_clamp_num(c.get("w"), MIN_COMPONENT_W, size["w"], 300)))
    h = int(round(_clamp_num(c.get("h"), MIN_COMPONENT_H, size["h"], 160)))
    x = int(round(_clamp_num(c.get("x"), 0, max(0, size["w"] - w), 0)))
    y = int(round(_clamp_num(c.get("y"), 0, max(0, size["h"] - h), 0)))
    z = int(round(_clamp_num(c.get("z"), 0, 99999, index + 1)))

    style = dict(STYLE_DEFAULTS)
    if isinstance(c.get("style"), dict):
        style.update(copy.deepcopy(c["style"]))
    if not style.get("title") and isinstance(c.get("title"), str):
        style["title"] = c["title"]
    style["showTitle"] = _as_bool(style.get("showTitle", True))

    props = copy.deepcopy(c["props"]) if isinstance(c.get("props"), dict) else {}

    data = copy.deepcopy(c["data"]) if isinstance(c.get("data"), dict) else {}
    if data.get("source") is None:
        data["source"] = ""
    data["params"] = (copy.deepcopy(data["params"])
                      if isinstance(data.get("params"), dict) else {})
    transform = data.get("transform")
    tr = {"sort": "none", "limit": 0}
    if isinstance(transform, dict):
        tr.update(copy.deepcopy(transform))
    if tr.get("sort") not in ("none", "asc", "desc"):
        tr["sort"] = "none"
    tr["limit"] = int(_clamp_num(tr.get("limit"), 0, 10000, 0))
    if "filter" in tr and not isinstance(tr["filter"], dict):
        tr.pop("filter")
    data["transform"] = tr
    data.setdefault("static", None)
    if "refreshSec" in data:
        data["refreshSec"] = int(_clamp_num(data.get("refreshSec"),
                                            0, MAX_REFRESH_SEC, 0))

    return {
        "id": cid, "type": ctype, "x": x, "y": y, "w": w, "h": h, "z": z,
        "locked": _as_bool(c.get("locked")), "hidden": _as_bool(c.get("hidden")),
        "style": style, "props": props, "data": data,
        "link": _as_bool(c.get("link")), "drill": _norm_drill(c.get("drill")),
    }


def _normalize_v2(raw):
    d = _as_dict(raw)
    size = _norm_size(d.get("size"))
    theme = copy.deepcopy(DEFAULT_THEME)
    if isinstance(d.get("theme"), dict):
        theme.update(copy.deepcopy(d["theme"]))

    pages = []
    used_page_ids = set()
    used_comp_ids = set()
    page_list = d.get("pages")
    if not isinstance(page_list, list):
        page_list = []
    for pi, raw_page in enumerate(page_list):
        page = _as_dict(raw_page)
        pid = _unique_id(page.get("id"), "p%d" % (pi + 1), used_page_ids)
        name = page.get("name")
        if not isinstance(name, str) or not name.strip():
            name = "主页" if pi == 0 else "页面%d" % (pi + 1)
        refresh = int(_clamp_num(page.get("refreshSec"), 0, MAX_REFRESH_SEC,
                                 DEFAULT_PAGE_REFRESH))
        comp_list = page.get("components")
        if not isinstance(comp_list, list):
            comp_list = []
        components = [_norm_component(c, ci, size, used_comp_ids)
                      for ci, c in enumerate(comp_list)]
        pages.append({"id": pid, "name": name.strip(), "refreshSec": refresh,
                      "components": components})

    name = d.get("name")
    return {
        "version": VERSION,
        "name": name.strip() if isinstance(name, str) else "",
        "size": size, "theme": theme,
        "linkage": _norm_linkage(d.get("linkage")),
        "pages": pages,
    }


def migrate(raw, warn_out=None):
    """任意历史 definition → v2；已是 v2 时等价于 normalize（幂等）。

    warn_out 传入 list 时，迁移中丢弃的非法面板会追加中文告警（纯内存，无 IO）。
    """
    if _looks_v2(raw):
        return _normalize_v2(raw)
    return _normalize_v2(_migrate_v1(raw, warn_out))


def normalize(raw):
    """宽容读取：v1 自动迁移，v2 补默认值、夹取坐标/尺寸/refresh、去重 id、布尔化。"""
    return migrate(raw)


# ---------------------------------------------------------------------------
# 校验（严格，供写路径 / 测试直接调用）
# ---------------------------------------------------------------------------
def _is_num(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)))


def validate(v2):
    """校验 v2 形状，返回 [{path,msg}]；空列表表示通过。"""
    errors = []
    if not isinstance(v2, dict):
        return [{"path": "$", "msg": "definition 必须是对象"}]

    if v2.get("version") != VERSION:
        errors.append({"path": "version", "msg": "version 必须为 2"})

    size = v2.get("size")
    if not isinstance(size, dict):
        errors.append({"path": "size", "msg": "size 必须是对象"})
    else:
        for key in ("w", "h"):
            if not _is_num(size.get(key)) or size.get(key) <= 0:
                errors.append({"path": "size." + key,
                               "msg": "size.%s 必须是正有限数字" % key})

    pages = v2.get("pages")
    if not isinstance(pages, list):
        errors.append({"path": "pages", "msg": "pages 必须是数组"})
        return errors
    if not pages:
        errors.append({"path": "pages", "msg": "pages 至少需要 1 页"})
    if len(pages) > MAX_PAGES:
        errors.append({"path": "pages",
                       "msg": "pages 不能超过 %d 页" % MAX_PAGES})

    for pi, page in enumerate(pages):
        base = "pages[%d]" % pi
        if not isinstance(page, dict):
            errors.append({"path": base, "msg": "page 必须是对象"})
            continue
        if "refreshSec" in page:
            rs = page.get("refreshSec")
            if not _is_num(rs) or rs < 0 or rs > MAX_REFRESH_SEC:
                errors.append({"path": base + ".refreshSec",
                               "msg": "refreshSec 必须是 0-%d 的数字" % MAX_REFRESH_SEC})
        comps = page.get("components")
        if not isinstance(comps, list):
            errors.append({"path": base + ".components",
                           "msg": "components 必须是数组"})
            continue
        if len(comps) > MAX_COMPONENTS:
            errors.append({"path": base + ".components",
                           "msg": "单页组件不能超过 %d 个" % MAX_COMPONENTS})
        for ci, comp in enumerate(comps):
            cb = "%s.components[%d]" % (base, ci)
            if not isinstance(comp, dict):
                errors.append({"path": cb, "msg": "component 必须是对象"})
                continue
            if comp.get("type") not in TYPE_SET:
                errors.append({"path": cb + ".type",
                               "msg": "type 不在白名单：%s" % comp.get("type")})
            for key in ("x", "y", "w", "h", "z"):
                if not _is_num(comp.get(key)):
                    errors.append({"path": cb + "." + key,
                                   "msg": "%s 必须是有限数字" % key})
            if _is_num(comp.get("w")) and comp["w"] < MIN_COMPONENT_W:
                errors.append({"path": cb + ".w",
                               "msg": "w 不能小于 %d" % MIN_COMPONENT_W})
            if _is_num(comp.get("h")) and comp["h"] < MIN_COMPONENT_H:
                errors.append({"path": cb + ".h",
                               "msg": "h 不能小于 %d" % MIN_COMPONENT_H})

            style, props, data = (comp.get("style"), comp.get("props"),
                                  comp.get("data"))
            for key, value in (("style", style), ("props", props), ("data", data)):
                if not isinstance(value, dict):
                    errors.append({"path": cb + "." + key,
                                   "msg": "%s 必须是对象" % key})
            if isinstance(data, dict):
                if "refreshSec" in data:
                    rs = data.get("refreshSec")
                    if not _is_num(rs) or rs < 0 or rs > MAX_REFRESH_SEC:
                        errors.append({"path": cb + ".data.refreshSec",
                                       "msg": "refreshSec 必须是 0-%d 的数字"
                                              % MAX_REFRESH_SEC})
                source = data.get("source")
                if source not in (None, ""):
                    if not isinstance(source, str) or source not in SOURCE_KEYS:
                        errors.append({"path": cb + ".data.source",
                                       "msg": "data.source 不在数据源目录：%s" % source})
    return errors


def normalize_and_validate(raw):
    """写路径：先归一化再校验，返回 (v2, errors)；errors 非空时由调用方 400。"""
    v2 = normalize(raw)
    return v2, validate(v2)
