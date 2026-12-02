# -*- coding: utf-8 -*-
"""表格 / 列表行级操作补全层（零侵入）。

views.py 的 47 个视图里，原先只有 12 个声明了 ``__actions``，且其中若干
视图没有 ``type:"action"`` 的操作列导致按钮根本不渲染。本模块用一份
**声明式清单** 统一补全：

* ``SPECS[(module, sub)]`` 给出该视图每行应追加的操作；
* ``{field}`` 占位符在渲染时按当前行数据替换；
* 视图若已有 ``__actions`` 则**追加**（不覆盖原有能力）；
* 若视图有行级动作但没有操作列，自动补一列 ``操作``。

前端 app.js 负责执行：POST / form / download / open / goto / copy 六种 target。
这样新增视图动作只需在 SPECS 里加一条，不必改 47 个视图函数。
"""
import copy

_ON_WORDS = ("启用", "开启", "有效", "运行中", "正常", "在线", "true", "1", "yes", "on")


def _is_on(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v or "").strip().lower() in _ON_WORDS


def _fill(x, row):
    """递归把字符串里的 {field} 换成行数据。"""
    if isinstance(x, str):
        out = x
        for k, v in row.items():
            if "{" + k + "}" in out:
                out = out.replace("{" + k + "}", "" if v is None else str(v))
        # 未解析的占位符置空，避免把 {xx} 直接提交给后端
        import re
        return re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*\}", "", out)
    if isinstance(x, dict):
        return {k: _fill(v, row) for k, v in x.items()}
    if isinstance(x, list):
        return [_fill(v, row) for v in x]
    return x


def _visible(spec, row):
    w = spec.get("when")
    if not w:
        return True
    cur = row.get(w.get("field"))
    if "eq" in w and str(cur) != str(w["eq"]):
        return False
    if "ne" in w and str(cur) == str(w["ne"]):
        return False
    if "in" in w and str(cur) not in [str(x) for x in w["in"]]:
        return False
    if "not_in" in w and str(cur) in [str(x) for x in w["not_in"]]:
        return False
    return True


def _materialize(spec, row):
    a = copy.deepcopy({k: v for k, v in spec.items()
                       if k not in ("when", "toggle", "label_on", "label_off")})
    # 启停类：按当前行的开关字段反相，文案随状态切换
    tf = spec.get("toggle")
    if tf:
        cur = _is_on(row.get(tf))
        a["label"] = spec.get("label_on" if cur else "label_off") or a.get("label")
        body = dict(a.get("body") or {})
        body["enabled"] = not cur
        a["body"] = body
    a = _fill(a, row)
    a.setdefault("method", "POST")
    a.setdefault("color", "green")
    return a


def _goto(label, module, sub, params=None, color="green"):
    return {"label": label, "target": "goto", "goto": [module, sub],
            "params": params or {}, "color": color}


def _copy(label, field, color="green"):
    return {"label": label, "target": "copy", "copy": "{%s}" % field,
            "color": color}


def _post(label, api, body, confirm=None, color="green", form=None, target=None):
    a = {"label": label, "api": api, "method": "POST", "body": body, "color": color}
    if confirm:
        a["confirm"] = confirm
    if form is not None:
        a["target"] = "form"
        a["form"] = form
    elif target:
        a["target"] = target
    return a


# ---------------------------------------------------------------------------
# 声明式清单：按 (module, sub) 补全行级操作
# ---------------------------------------------------------------------------
SPECS = {
    # ===== 告警管理 =====
    ("alert", "list"): [
        _goto("处置", "alert", "console", {"id": "{id}"}),
        _goto("根因", "alert", "rca", {"system": "{system}"}),
        _copy("复制ID", "id"),
        _post("静默", "/api/alert/silence",
              {"scope_type": "system", "scope_value": "{system}",
               "window_minutes": 30, "reason": "由告警列表一键静默"},
              form=[{"name": "scope_type", "type": "hidden", "value": "system"},
                    {"name": "scope_value", "label": "静默范围", "value": "{system}"},
                    {"name": "window_minutes", "label": "时长（分钟）",
                     "type": "number", "value": 30},
                    {"name": "reason", "label": "原因", "value": "列表一键静默"}],
              color="amber"),
    ],
    ("alert", "rule"): [
        _goto("关联告警", "alert", "list"),
        _copy("复制ID", "id"),
        {"label": "启停", "api": "/api/engine/rule/toggle", "method": "POST",
         "body": {"id": "{id}"}, "toggle": "enabled",
         "label_on": "停用", "label_off": "启用", "color": "amber"},
        _post("删除", "/api/engine/rule/delete", {"id": "{id}"},
              "确认删除该告警规则？删除后不可恢复", color="red"),
    ],
    ("alert", "channel"): [
        _post("测试", "/api/notify/channel/test", {"id": "{id}"}),
        _copy("复制ID", "id"),
        {"label": "启停", "api": "/api/notify/channel/toggle", "method": "POST",
         "body": {"id": "{id}"}, "toggle": "enabled",
         "label_on": "停用", "label_off": "启用", "color": "amber"},
        _post("删除", "/api/notify/channel/delete", {"id": "{id}"},
              "确认删除该通知渠道？", color="red"),
    ],
    ("alert", "subscribe"): [
        _goto("告警列表", "alert", "list"),
        _copy("复制ID", "id"),
        {"label": "启停", "api": "/api/notify/sub/toggle", "method": "POST",
         "body": {"id": "{id}"}, "toggle": "enabled",
         "label_on": "停用", "label_off": "启用", "color": "amber"},
        _post("删除", "/api/notify/sub/delete", {"id": "{id}"},
              "确认删除该订阅？", color="red"),
    ],
    ("alert", "silence"): [
        _goto("告警列表", "alert", "list"),
        _copy("复制ID", "id"),
        _post("解除", "/api/alert/silence/delete", {"id": "{id}"},
              "确认解除该静默规则？", color="red"),
    ],
    ("alert", "ticket"): [
        _post("流转", "/api/ticket/transition", {"id": "{id}"},
              form=[{"name": "id", "type": "hidden", "value": "{id}"},
                    {"name": "to", "label": "目标状态", "type": "select",
                     "options": ["处理中", "已恢复", "已关闭"]}]),
        _goto("关联告警", "alert", "list"),
        _copy("复制单号", "id"),
    ],

    # ===== 指标管理 =====
    ("metric", "overview"): [
        _goto("指标目录", "metric", "manage"),
        _goto("指标看板", "metric", "board"),
    ],
    ("metric", "manage"): [
        _goto("详情", "metric", "detail", {"system": "{system}"}),
        _goto("趋势", "metric", "trend", {"system": "{system}"}),
        _copy("复制系统名", "system"),
    ],
    ("metric", "board"): [
        _goto("详情", "metric", "detail", {"system": "{system}"}),
        _goto("告警", "alert", "list", {"system": "{system}"}),
    ],
    ("metric", "config"): [_copy("复制键", "key")],

    # ===== CMDB =====
    ("cmdb", "assets"): [
        _goto("拓扑", "cmdb", "topology", {"ci": "{name}"}),
        _goto("影响面", "cmdb", "impact", {"ci": "{name}"}),
        _copy("复制IP", "ip"),
    ],
    ("cmdb", "changes"): [
        _goto("影响面", "cmdb", "impact", {"ci": "{system}"}),
        _post("删除", "/api/cmdb/change/delete", {"id": "{id}"},
              "确认删除该变更记录？", color="red"),
    ],
    ("cmdb", "topology"): [
        _goto("影响面", "cmdb", "impact", {"ci": "{src}"}),
        _copy("复制节点", "src"),
    ],
    ("cmdb", "appmap"): [
        _goto("影响面", "cmdb", "impact", {"ci": "{app}"}),
        _goto("健康度", "health", "analysis", {"system": "{app}"}),
    ],

    # ===== 报表中心 =====
    ("report", "snaps"): [
        _post("重新生成", "/api/ext/v4/report/snap/create", {},
              "基于当前数据重新生成本月快照？同月快照将被覆盖", color="amber"),
    ],
    ("sys", "shares"): [
        {"label": "打开", "target": "open", "api": "{url}", "color": "green",
         "when": {"field": "status", "eq": "有效"}},
        _copy("复制链接", "url"),
    ],

    # ===== 平台管理 / 数据平台 =====
    ("pm", "jobs"): [
        _goto("运行记录", "task", "runs"),
        _copy("复制任务名", "job"),
    ],
    ("pm", "overview"): [_goto("任务总览", "task", "overview")],
    ("pm", "resources"): [_goto("配置项台账", "cmdb", "assets")],
    ("pm", "components"): [_goto("数据源", "report", "datasource")],
    ("pm", "dataflow"): [_goto("接入运行监控", "task", "ingest")],
    ("pm", "logs"): [_goto("日志检索", "log", "search")],

    # ===== 配置中心 =====
    ("config", "general"): [_copy("复制键", "key")],
    ("config", "dataflow"): [_copy("复制键", "key")],
    ("config", "feature"): [_copy("复制键", "key")],
}


def apply(module, sub, view):
    """给视图的所有表格补行级操作与操作列；返回同一 view（就地修改）。"""
    if not isinstance(view, dict):
        return view
    specs = SPECS.get((module, sub))
    tbs = []
    if isinstance(view.get("tables"), list) and view["tables"]:
        tbs = view["tables"]
    elif isinstance(view.get("rows"), list):
        tbs = [view]
    for tb in tbs:
        if not isinstance(tb, dict) or not isinstance(tb.get("rows"), list):
            continue
        rows = tb["rows"]
        for row in rows:
            if not isinstance(row, dict):
                continue
            acts = list(row.get("__actions") or [])
            for sp in (specs or []):
                if not _visible(sp, row):
                    continue
                # 同一 label 只出现一次，避免与视图内置动作重复
                a = _materialize(sp, row)
                if any(str(x.get("label")) == str(a.get("label")) for x in acts):
                    continue
                acts.append(a)
            if acts:
                row["__actions"] = acts
        # 有动作却没有操作列 → 自动补列（原视图遗漏的常见情况）
        # 规则：① 任意行带动作；或 ② 该视图在 SPECS 中且本身已有其它列（仅给完全空
        # 表强加孤立「操作」列反而难看，故要求 at least 一列已存在）。
        cols = tb.get("columns")
        has_other_cols = isinstance(cols, list) and len(cols) > 0
        if isinstance(cols, list) and (any(r.get("__actions") for r in rows
                                           if isinstance(r, dict))
                                       or (specs and has_other_cols)):
            if not any(c.get("type") == "action" for c in cols
                       if isinstance(c, dict)):
                # 有些视图声明了「操作」列却忘了把 type 设为 action（按钮永不渲染），
                # 这里直接就地升级，避免追加一列造成两个「操作」表头。
                placeholder = next((c for c in cols if isinstance(c, dict)
                                    and c.get("title") == "操作"), None)
                if placeholder is not None:
                    placeholder["type"] = "action"
                else:
                    cols.append({"key": "__action", "title": "操作", "type": "action"})
    return view
