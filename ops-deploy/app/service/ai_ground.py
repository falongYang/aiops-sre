# -*- coding: utf-8 -*-
"""AI 助手精度层：时间窗口解析 / 意图评分 / 实体解析 / 事实卡提示词。

纯函数、零外部依赖，便于单测。设计目标是把「用户到底在问什么、问的是哪段时间、
答案里的数字能不能被核验」这三件事显式化，避免：
  - 关键词首命中导致的意图误判（如英文 ci 命中 efficiency）；
  - 口径混用（窗口增量与存量快照混在一句「近 24 小时」里）；
  - 采样 LIMIT 截断后仍宣称「共 N 条」；
  - 大模型在没有平台数据时凭空推算数值。
"""
import re
import time
from datetime import datetime, timedelta

# ---------------------------------------------------------------- 时间窗口
_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn2int(s):
    s = (s or "").strip()
    if s.isdigit():
        return int(s)
    if not s:
        return 0
    if s.startswith("十"):
        return 10 + _CN_DIGIT.get(s[1:], 0)
    if "十" in s:
        a, b = s.split("十", 1)
        return _CN_DIGIT.get(a, 1) * 10 + _CN_DIGIT.get(b, 0)
    return _CN_DIGIT.get(s, 0)


def _day(ts, days=0):
    d = datetime.fromtimestamp(float(ts)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (d + timedelta(days=days)).timestamp()


def _month_start(ts, months=0):
    d = datetime.fromtimestamp(float(ts)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    y, m = d.year, d.month + months
    while m <= 0:
        m += 12
        y -= 1
    while m > 12:
        m -= 12
        y += 1
    return d.replace(year=y, month=m).timestamp()


def _stamp(ts, full=False):
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M" if full else "%m-%d %H:%M")


def parse_window(question, now=None, intent=""):
    """把自然语言时间解析成明确的起止时间戳。

    返回 {start, end, hours, label, explicit, rule}；explicit=False 表示用了默认窗口，
    答案里必须标注「默认」，不得伪装成用户指定的时间范围。
    """
    now = float(now or time.time())
    q = str(question or "")
    end, start, rule, explicit = now, None, "", True

    # 1) 明确的单日：2026-11-03 / 11月3日 / 11/03
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", q) or \
        re.search(r"(?<!\d)(\d{1,2})月(\d{1,2})日", q)
    if m:
        try:
            g = m.groups()
            y = int(g[0]) if len(g) == 3 else datetime.fromtimestamp(now).year
            mo, da = (int(g[1]), int(g[2])) if len(g) == 3 else (int(g[0]), int(g[1]))
            s = datetime(y, mo, da).timestamp()
            start, end, rule = s, min(now, s + 86400), "指定日期"
        except (ValueError, TypeError, OverflowError):
            start = None

    # 2) 近 / 最近 / 过去 N 小时|天|周
    if start is None:
        m = re.search(r"(?:近|最近|过去|前)\s*(\d{1,3}|[一二三四五六七八九十两]+)\s*"
                      r"(小时|钟头|天|日|周|个?月|h|d|w)", q, re.I)
        if m:
            n = max(1, min(365, _cn2int(m.group(1))))
            unit = m.group(2).lower()
            sec = (3600 if unit in ("小时", "钟头", "h") else
                   86400 if unit in ("天", "日", "d") else
                   604800 if unit in ("周", "w") else 2592000)
            start, rule = now - n * sec, "近 %d %s" % (n, m.group(2))

    # 3) 相对日历词（先长后短，避免「上个月」被「本月」抢先；「上周」先于「本周」）
    day_based = False
    if start is None:
        if re.search(r"上周|上个周|上一周", q):
            this_mon = _day(now) - (datetime.fromtimestamp(now).weekday() * 86400)
            start, end, rule, day_based = this_mon - 7 * 86400, this_mon, "上周", True
        elif re.search(r"上月|上个月|上一月", q):
            start, end, rule = _month_start(now, -1), _month_start(now), "上月"
        elif re.search(r"本月|这个月|当月|月度|月报|月总结", q):
            start, rule = _month_start(now), "本月至今"
        elif re.search(r"本周|这周|当周|周报|周总结", q):
            start, rule, day_based = (
                _day(now) - datetime.fromtimestamp(now).weekday() * 86400,
                "本周至今", True)
        elif re.search(r"昨天|昨日|前一日", q):
            start, end, rule, day_based = _day(now, -1), _day(now), "昨天", True
        elif re.search(r"前天", q):
            start, end, rule, day_based = _day(now, -2), _day(now, -1), "前天", True
        elif re.search(r"今天|今日|当日|本日|当天", q):
            start, rule, day_based = _day(now), "今天至今", True

        # 「昨天 22 点」这类日内起点；「到现在 / 至今 / 以来」把闭合窗口延到当前
        if start is not None:
            hm = re.search(r"(\d{1,2})\s*[点时:：]", q) if day_based else None
            if hm and re.search(r"昨天|昨日|前天|今天|今日|昨天以来", q):
                try:
                    hh = max(0, min(23, int(hm.group(1))))
                    start = start + hh * 3600
                    rule += " %02d:00 起" % hh
                except (ValueError, TypeError):
                    pass
            if re.search(r"至今|到现在|至目前|以来|截至现在|截止现在|延续至今", q):
                end, rule = now, rule + " → 当前"

    # 4) 场景默认：月报按本月、值班交接按当班 24 小时、其余 24 小时
    if start is None:
        explicit = False
        if intent == "report":
            start, rule = _month_start(now), "默认：本月至今（月报口径）"
        else:
            start, rule = now - 86400, "默认：近 24 小时"

    start = max(0.0, min(float(start), now))
    end = max(start, min(float(end), now))
    label = "%s ~ %s · %s" % (_stamp(start, True), _stamp(end), rule)
    return {"start": start, "end": end, "hours": round((end - start) / 3600, 2),
            "label": label, "explicit": explicit, "rule": rule}


# ---------------------------------------------------------------- 意图评分
# (词, 权重)。ASCII 词按单词边界匹配，避免 ci 命中 efficiency、log 命中 catalog。
INTENT_SPEC = {
    "alert": [("告警", 3), ("报警", 3), ("故障", 2), ("根因", 3), ("收敛", 2),
              ("误报", 2), ("静默", 2), ("告警事件", 2), ("事件单", 1),
              ("alert", 2), ("incident", 2)],
    "log": [("日志", 3), ("报错", 2), ("堆栈", 3), ("异常模式", 2), ("错误率", 2),
            ("日志模板", 2), ("高频错误", 2), ("error", 2), ("exception", 2),
            ("stack", 1), ("log", 1)],
    "metric": [("指标", 3), ("时序", 3), ("采样", 2), ("突增", 3), ("突降", 3),
               ("趋势", 2), ("监控点", 2), ("归因", 2), ("metric", 2), ("timeseries", 2)],
    "health": [("健康度", 3), ("健康分", 3), ("健康", 2), ("可用率", 3), ("达标", 2),
               ("评分", 2), ("短板", 2), ("slo", 3), ("sla", 2)],
    "cmdb": [("cmdb", 3), ("配置项", 3), ("资产台账", 2), ("拓扑", 2), ("依赖关系", 2),
             ("依赖链路", 2), ("ci", 1), ("资产", 1)],
    "report": [("月报", 4), ("月度汇报", 4), ("汇报提纲", 4), ("周报", 3),
               ("汇报", 2), ("报告", 2), ("总结", 2), ("提纲", 3), ("统计口径", 2)],
    "ticket": [("工单", 3), ("待办", 3), ("闭环", 2), ("交接", 3), ("未处理", 2),
               ("值班", 2), ("ticket", 2)],
}

TEMPLATE_HINT = {
    "alert_rca": "alert", "log_digest": "log", "health_review": "health",
    "metric_attribution": "metric", "monthly_report": "report",
    "cmdb_review": "cmdb", "shift_handover": "ticket", "change_risk": "overview",
}

INTENT_CN = {"alert": "告警态势与根因", "log": "日志异常分析", "metric": "指标与采样",
             "health": "系统健康度", "cmdb": "CMDB 配置项", "report": "汇报提纲",
             "ticket": "工单与值班交接", "overview": "平台态势速览"}

_VIEW_HINT = (("日志", "log"), ("告警", "alert"), ("指标", "metric"),
              ("健康", "health"), ("配置", "cmdb"), ("工单", "ticket"))


def _hit(word, low):
    if word.isascii():
        return bool(re.search(r"(?<![a-z0-9_])" + re.escape(word.lower()) +
                              r"(?![a-z0-9_])", low))
    return word in low


def score_intent(question, template_id="", view=""):
    """加权评分，返回 {key, confidence, level, ambiguous, matched, alternatives}。

    模板是「弱先验」而非硬覆盖：用户选了月报模板但明确问「本周日志错误率」时，
    以问题为准，避免上一版那种模板压过问题导致的答非所问。
    """
    q = str(question or "")
    low = q.lower()
    scores, matched = {}, {}
    for key, words in INTENT_SPEC.items():
        sc, ms = 0, []
        for word, weight in words:
            if _hit(word, low):
                sc += weight
                ms.append(word)
        if sc:
            scores[key] = sc
            matched[key] = ms
    view = str(view or "")
    for word, key in _VIEW_HINT:
        if word in view:
            scores[key] = scores.get(key, 0) + 1
    hint = TEMPLATE_HINT.get(str(template_id or ""), "")
    if hint and hint != "overview":
        scores[hint] = scores.get(hint, 0) + 5

    ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
    if not ranked:
        key = hint if hint and hint != "overview" else "overview"
        return {"key": key, "confidence": 0.35 if key != "overview" else 0.3,
                "level": "低", "ambiguous": False, "matched": [],
                "alternatives": [], "source": "模板" if hint else "默认",
                "label": INTENT_CN.get(key, key)}

    top, second = ranked[0][1], (ranked[1][1] if len(ranked) > 1 else 0)
    key = ranked[0][0]
    conf = top / (top + second) if second else 1.0
    if top < 4:
        conf *= 0.75  # 只有弱信号时不高估把握
    conf = round(min(0.98, conf), 2)
    ambiguous = bool(second and top - second <= 1)
    return {"key": key, "confidence": conf,
            "level": "高" if conf >= 0.8 else ("中" if conf >= 0.55 else "低"),
            "ambiguous": ambiguous, "matched": matched.get(key, []),
            "alternatives": [{"key": k, "label": INTENT_CN.get(k, k), "score": s}
                             for k, s in ranked[1:3]],
            "source": "问题 + 模板" if hint else "问题",
            "label": INTENT_CN.get(key, key)}


# ---------------------------------------------------------------- 实体解析
_GENERIC_SYS = ("本系统", "该系统", "监控系统", "监控平台", "业务系统", "各系统",
                "所有系统", "全部系统", "平台", "系统", "运维平台", "当前系统",
                "智能运维", "数据平台", "应用系统", "子系统")


def resolve_system(question, systems):
    """从问题里定位系统在册实体，支持简称（去「系统/平台/服务」后缀）。

    status: hit（唯一命中）/ ambiguous（多个等长候选）/ none（未提及）/ unknown
            （提到了疑似系统名但台账里查无此项，必须提示而不是静默用全局数据）。
    """
    q = str(question or "")
    names = [str((s or {}).get("name") or "").strip() for s in (systems or [])]
    names = [n for n in names if n]
    cands = []
    for n in names:
        aliases = {n}
        short = re.sub(r"(系统|平台|服务|应用|中心|子系统)$", "", n)
        if len(short) >= 3:
            aliases.add(short)
        bare = re.sub(r"[（(].*?[)）]", "", n).strip()
        if len(bare) >= 3:
            aliases.add(bare)
        for a in aliases:
            if a and a in q:
                cands.append({"name": n, "alias": a, "len": len(a)})
    cands.sort(key=lambda c: (-c["len"], c["name"]))
    best = [c for c in cands if cands and c["len"] == cands[0]["len"]]
    uniq = sorted({c["name"] for c in best})

    if len(uniq) == 1:
        return {"focus": uniq[0], "status": "hit", "alias": cands[0]["alias"],
                "candidates": uniq, "unknown": []}
    if len(uniq) > 1:
        return {"focus": uniq[0], "status": "ambiguous", "alias": cands[0]["alias"],
                "candidates": uniq[:5], "unknown": []}

    unknown = []
    # 先剥离时间短语，避免「近 3 天核心交易系统」被截成「天核心交易系统」这种伪系统名
    cleaned = re.sub(r"(?:近|最近|过去|前)?\s*\d+\s*(?:天|日|周|个?月|小时|分钟|h|d)", " ", q)
    cleaned = re.sub(r"(?:本周|上周|本月|上月|今天|昨日|昨天|前天|今日|当天|至今|以来)",
                     " ", cleaned)
    for m in re.finditer(r"([\u4e00-\u9fa5A-Za-z0-9]{2,14})(系统|平台)", cleaned):
        token = (m.group(1) + m.group(2)).strip()
        if token in names or token in _GENERIC_SYS or len(token) < 4:
            continue
        if token not in unknown:
            unknown.append(token)
    return {"focus": "", "status": "unknown" if unknown else "none", "alias": "",
            "candidates": [n for n in names if n in q][:5], "unknown": unknown[:3]}


# ---------------------------------------------------------------- 数值口径
_LEVEL_MAP = {"critical": "严重", "fatal": "严重", "error": "错误",
              "warning": "警告", "warn": "警告", "info": "提示",
              "紧急": "严重", "致命": "严重"}


def norm_level(v):
    s = str(v or "未知").strip()
    return _LEVEL_MAP.get(s.lower(), s) or "未知"


def pct_str(num, den, digits=1):
    """零样本时返回「—（无样本）」，而不是误导性的 0.0%。"""
    if not den:
        return "—（无样本）"
    return ("%." + str(digits) + "f%%") % (num * 100.0 / den)


def strip_answer_noise(text):
    """多轮历史里剥掉引擎头与免责尾注，避免旧口径数字污染新一轮推理。"""
    s = str(text or "")
    lines = []
    for line in s.split("\n"):
        st = line.strip()
        if st.startswith("> 引擎：") or st.startswith("> ⚠️") or \
           st.startswith("> 已结合") or st.startswith("> 上下文：") or \
           st.startswith("> 数据口径") or st.startswith("> 意图理解") or \
           st.startswith("*说明：以上为基于平台真实数据") or st.startswith("---"):
            continue
        lines.append(line)
    return "\n".join(lines).strip()[:6000]


# ---------------------------------------------------------------- 事实卡提示词
GROUNDING_RULES = """【数据使用铁律】
1. 只能引用下方【平台事实卡】中明确给出的数字、名称与时间；禁止编造、外推、估算事实卡未给出的数值。
2. 引用数字时保持与事实卡一致的数值、单位与口径，不得把「窗口内增量」说成「当前总量」，反之亦然。
3. 事实卡标注「采样截断」时，必须说明统计基于最近 N 条样本，而非窗口全量。
4. 零样本或事实卡缺失的指标，写「数据不足，无法判断」，不要写 0% 或凭常识补数。
5. 结论与建议分开：事实性陈述必须可回溯到事实卡；推断、根因假设、处置建议须标注为「建议/推测」，不得表述为已发生事实。
6. 若用户问题与事实卡的意图识别或数据窗口不符，先用一句话说明你的理解，再给出最相关部分。
7. 不声称已执行删除、发布、变更、归档等动作；涉及这些只给建议。
"""

STRICT_RULES = """【严格模式】本次只做数据陈述：若事实卡不足以完整回答问题，直接列出「数据不足」及需要补充的数据项，
不要补充通用运维经验、不要给泛化建议、不要使用事实卡之外的任何数字。
"""


def evidence_prompt(ev, strict=False):
    """把结构化事实卡渲染成大模型可直接引用的紧凑文本。"""
    w, it, en = ev["window"], ev["intent"], ev["entity"]
    sc = ev["scope"]
    src = ev["sources"]
    out = ["【平台事实卡 · 由服务端按当前登录用户权限实时查询，不得改写】", ""]
    out.append("- 数据窗口：%s%s" % (w["label"], "" if w["explicit"] else "（用户未指定时间，采用默认窗口）"))
    out.append("- 权限范围：%s" % (sc.get("label") or "全部数据"))
    out.append("- 意图识别：%s（置信度 %s，%s）" % (it["label"], it["confidence"], it["level"]))
    if it.get("ambiguous"):
        out.append("  · 意图存在歧义，备选：%s" % "、".join(
            a["label"] for a in it.get("alternatives", [])))
    if en.get("focus"):
        out.append("- 聚焦系统：%s（识别方式：%s）" % (en["focus"], en["alias"]))
    if en.get("unknown"):
        out.append("- ⚠ 问题中提到但台账查无此项：%s；以下为全量数据，回答时须提示用户核对系统名" %
                   "、".join(en["unknown"]))
    out.append("- 生成时刻：%s" % _stamp(time.time(), True))
    out.append("")
    out.append("| 数据源 | 口径 | 数值 | 备注 |")
    out.append("| --- | --- | --- | --- |")
    for label, kind, value, note in src["table"]:
        out.append("| %s | %s | %s | %s |" % (label, kind, value, note or "-"))
    out.append("")
    for k, block in (src.get("detail") or {}).items():
        if not block:
            continue
        out.append("**%s**" % k)
        for line in block:
            out.append("- " + line)
        out.append("")
    if src.get("samples"):
        out.append("**窗口内明细样本（节选）**")
        for line in src["samples"]:
            out.append("- " + line)
        out.append("")
    out.append("【事实卡结束】")
    return "\n".join(out), GROUNDING_RULES + (STRICT_RULES if strict else "")
