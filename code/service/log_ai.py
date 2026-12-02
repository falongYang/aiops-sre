# -*- coding: utf-8 -*-
"""日志智能分析：大模型 + 算法（异常检测 / 模板聚类 / 智能摘要 / 自然语言问答）。

设计要点：
  1. 数据来源：ext_logs 真实日志库；
  2. 数据权限：复用 iam.data_scope_for / scope_allows 做部门/系统/租户级过滤；
  3. 大模型：service.llm.LLMEngine（OpenAI 兼容 /chat/completions），未配置、
     超时、返回非法 JSON 时统一抛 LLMError；
  4. 健壮性：所有 LLM 调用均 try/except 降级到本地规则引擎（离线可用），
     保证无大模型依赖也能产出可解释结论。
"""
import re
import time
import json
from collections import defaultdict


# 噪声模板关键词（健康检查 / 心跳 / 探活 / 指标抓取等，一般不急于告警）
NOISE_HINTS = (
    "heartbeat", "health check", "keepalive", "keep-alive", "ping",
    "scrape", "metrics scrape", "prometheus", "grafana", "gc pause",
    "connection pool", "reconnected", "心跳", "探活", "健康检查", "keep alive",
)
# 需要重点关注的错误关键词
ATTENTION_HINTS = (
    "timeout", "timed out", "exception", "error", "failed", "refused",
    "denied", "deadlock", "oom", "out of memory", "unavailable", "cannot",
    "could not", "panic", "fatal", "超时", "异常", "失败", "拒绝", "死锁",
    "内存溢出", "不可用",
)

# 数字 / ID / 字符串 / 路径 / UUID 归一化，用于模板指纹聚类
_RE_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_RE_IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b")
_RE_QUOTED = re.compile(r"[\"'][^\"']{1,60}[\"']")
_RE_PATH = re.compile(r"(?:/[\w.\-]+){2,}")
_RE_HEX = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_RE_NUM = re.compile(r"\d+(?:\.\d+)?(?:ms|s|us|ns|m|h|d|%)?", re.I)


def _norm_template(msg):
    """将日志消息归一化为稳定的模板指纹（高基数变量 → 占位符）。"""
    s = msg or ""
    s = _RE_UUID.sub("<UID>", s)
    s = _RE_IP.sub("<IP>", s)
    s = _RE_QUOTED.sub("<STR>", s)
    s = _RE_PATH.sub("<PATH>", s)
    s = _RE_HEX.sub("<ID>", s)
    s = _RE_NUM.sub("<N>", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s[:120]


def _pearson(x, y):
    """皮尔逊相关系数；样本不足或任一方无方差返回 None。"""
    n = len(x)
    if n < 3:
        return None
    mx = sum(x) / n
    my = sum(y) / n
    cov = sum((x[k] - mx) * (y[k] - my) for k in range(n))
    vx = sum((x[k] - mx) ** 2 for k in range(n))
    vy = sum((y[k] - my) ** 2 for k in range(n))
    if vx < 1e-9 or vy < 1e-9:
        return None
    return cov / ((vx * vy) ** 0.5)


def _tpl_to_regex(tpl):
    """将模板指纹还原为可用于告警匹配的正则（占位符→通配）。"""
    rx = tpl
    rx = rx.replace("<UID>", r"[0-9a-fA-F-]{8,}")
    rx = rx.replace("<IP>", r"\\d{1,3}(\\.\\d{1,3}){3}(:\\d+)?")
    rx = rx.replace("<PATH>", r"[\\w./-]+")
    rx = rx.replace("<STR>", r".+?")
    rx = rx.replace("<ID>", r"[0-9a-fA-F]+")
    rx = rx.replace("<N>", r"\\d+")
    return rx


def _tpl_keywords(tpl):
    """提取模板中稳定的关键词（剔除占位符与常见停用词），用于关键词匹配规则。"""
    tokens = re.findall(r"[A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_\-]+", tpl)
    stop = {"timeout", "error", "failed", "request", "connection", "refused",
            "db", "host", "trace", "after", "took", "table", "retry", "path",
            "ok", "seq", "metrics", "scrape", "heartbeat", "get", "post"}
    kws = [t for t in tokens if t.lower() not in stop]
    return kws[:6]


def _tpl_name(tpl):
    """取前两个稳定词作为规则名。"""
    words = re.findall(r"[A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_\-]+", tpl)[:2]
    name = "_".join(words) or "rule"
    return name[:24]


class LogAIMixin:
    # ===================== 取数（含数据权限过滤） =====================
    def _log_ai_fetch(self, tenant, user, hours=24, system="", level="", limit=3000):
        since = time.time() - float(hours) * 3600
        sql = ("SELECT ts, `system`, dept, `level`, message, source "
               "FROM ext_logs WHERE tenant=? AND ts>=?")
        params = [tenant, since]
        if system:
            sql += " AND `system` LIKE ?"
            params.append("%" + system + "%")
        if level:
            sql += " AND `level`=?"
            params.append(level)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(int(min(3000, max(50, int(limit)))))
        try:
            rows = self.repo._q(sql, tuple(params)) or []
        except Exception:
            rows = []
        scope = {}
        try:
            scope = self.iam.data_scope_for(user, tenant)
        except Exception:
            scope = {"mode": "all"}
        if scope.get("mode") != "all" and hasattr(self.iam, "scope_allows"):
            rows = [r for r in rows if self.iam.scope_allows(
                scope, dept=r.get("dept") or "", system=r.get("system") or "",
                tenant=tenant)]
        return rows

    # ===================== 异常检测：滑动窗口 z-score =====================
    def log_ai_anomaly(self, tenant, user, hours=24, system="", level="",
                       window=12, z=2.5):
        rows = self._log_ai_fetch(tenant, user, hours, system, level, 3000)
        if not rows:
            return {"ok": True, "series": [], "anomalies": [], "total": 0,
                    "note": "采样窗口内无日志数据"}
        span = float(hours) * 3600
        interval = max(60, int(span / 120.0))
        buckets = {}
        for r in rows:
            try:
                b = int(float(r.get("ts") or 0) // interval) * interval
            except Exception:
                b = 0
            if b not in buckets:
                buckets[b] = {"ts": b, "total": 0, "error": 0, "warn": 0}
            buckets[b]["total"] += 1
            lv = str(r.get("level") or "").upper()
            if lv in ("ERROR", "FATAL"):
                buckets[b]["error"] += 1
            elif lv == "WARN":
                buckets[b]["warn"] += 1
        series = sorted(buckets.values(), key=lambda x: x["ts"])
        errs = [x["error"] for x in series]
        n = len(errs)
        w = max(3, min(int(window), n - 1))
        anomalies = []
        for i in range(n):
            lo = max(0, i - w)
            hist = errs[lo:i]
            if len(hist) < 3:
                continue
            mean = sum(hist) / len(hist)
            var = sum((x - mean) ** 2 for x in hist) / len(hist)
            std = var ** 0.5
            if std < 1e-6:
                continue
            zi = (errs[i] - mean) / std
            if zi >= z and errs[i] > mean:
                sev = "高" if zi >= 4 else ("中" if zi >= 3 else "低")
                anomalies.append({
                    "ts": series[i]["ts"],
                    "time": time.strftime("%m-%d %H:%M", time.localtime(series[i]["ts"])),
                    "value": errs[i], "expected": round(mean, 1),
                    "z": round(zi, 2), "severity": sev,
                    "total": series[i]["total"], "warn": series[i]["warn"],
                })
        return {"ok": True, "interval": interval, "window": w,
                "total": len(rows), "buckets": len(series),
                "series": series, "anomalies": anomalies}

    # ===================== 模板聚类 + 噪声识别 =====================
    def log_ai_cluster(self, tenant, user, hours=24, system="", level="", limit=3000):
        rows = self._log_ai_fetch(tenant, user, hours, system, level, limit)
        groups = defaultdict(lambda: {"count": 0, "sample": "", "levels": defaultdict(int)})
        by_upper = level and str(level).upper() or None
        for r in rows:
            lv = str(r.get("level") or "UNKNOWN").upper()
            if by_upper and lv != by_upper:
                continue
            tpl = _norm_template(r.get("message") or "")
            if not tpl:
                continue
            g = groups[tpl]
            g["count"] += 1
            g["levels"][lv] += 1
            if not g["sample"]:
                g["sample"] = (r.get("message") or "")[:160]
        items = []
        total = sum(g["count"] for g in groups.values()) or 1
        for tpl, g in groups.items():
            lc = dict(g["levels"])
            low = tpl.lower()
            is_noise = any(h in low for h in NOISE_HINTS) or lc.get("INFO", 0) == g["count"]
            is_attn = any(h in low for h in ATTENTION_HINTS) or (
                lc.get("ERROR", 0) + lc.get("FATAL", 0) > 0)
            items.append({
                "template": tpl, "count": g["count"],
                "share": round(g["count"] / total * 100, 1),
                "sample": g["sample"], "levels": lc,
                "noise": bool(is_noise), "focus": bool(is_attn and not is_noise),
            })
        items.sort(key=lambda x: -x["count"])
        top = items[:20]
        noise_n = sum(1 for x in items if x["noise"])
        focus_n = sum(1 for x in items if x["focus"])
        return {"ok": True, "total": len(rows), "templates": len(items),
                "noise_templates": noise_n, "focus_templates": focus_n,
                "items": top}

    # ===================== 统计上下文（供摘要/问答复用） =====================
    def _log_ai_stats(self, tenant, user, hours, system, level):
        rows = self._log_ai_fetch(tenant, user, hours, system, level, 3000)
        total = len(rows)
        by_level = defaultdict(int)
        by_sys = defaultdict(int)
        err_tpl = defaultdict(int)
        for r in rows:
            lv = str(r.get("level") or "UNKNOWN").upper()
            by_level[lv] += 1
            by_sys[str(r.get("system") or "-")] += 1
            if lv in ("ERROR", "FATAL"):
                err_tpl[_norm_template(r.get("message") or "")] += 1
        errors = by_level.get("ERROR", 0) + by_level.get("FATAL", 0)
        top_sys = sorted(by_sys.items(), key=lambda kv: -kv[1])[:5]
        top_err = sorted(err_tpl.items(), key=lambda kv: -kv[1])[:5]
        return {"total": total, "errors": errors,
                "error_rate": round(errors / total * 100, 1) if total else 0,
                "by_level": dict(by_level),
                "top_systems": [{"system": s, "count": n} for s, n in top_sys],
                "top_errors": [{"template": t, "count": n} for t, n in top_err if t]}

    # ===================== 智能摘要（LLM + 规则降级） =====================
    def log_ai_summary(self, tenant, user, hours=24, system="", level="", limit=3000):
        st = self._log_ai_stats(tenant, user, hours, system, level)
        anom = self.log_ai_anomaly(tenant, user, hours, system, level)
        n_anom = len(anom.get("anomalies") or [])
        prompt_ctx = json.dumps({
            "统计窗口": "%d 小时" % hours,
            "日志总量": st["total"], "错误数": st["errors"],
            "错误率": st["error_rate"], "级别分布": st["by_level"],
            "Top系统": [x["system"] for x in st["top_systems"]],
            "Top错误模式": [x["template"] for x in st["top_errors"]],
            "异常时段数": n_anom,
        }, ensure_ascii=False)
        system_prompt = (
            "你是一名资深运维日志分析专家。根据下方日志统计上下文，"
            "用中文输出 JSON：{root_cause: 最可能的根因(≤80字), "
            "key_findings: [3-5条关键发现], risk_level: 高/中/低, "
            "suggestions: [3-5条处置建议], summary: 一句话总结(≤60字)}。\n"
            "上下文：\n" + prompt_ctx)
        try:
            data, meta = self.llm.chat_json(
                system_prompt, "请基于上下文给出分析结论。", timeout=25)
            data = data or {}
            return {"ok": True, "engine": "llm", "model": meta.get("model"),
                    "stats": st, "anomalies": n_anom,
                    "root_cause": data.get("root_cause", ""),
                    "key_findings": data.get("key_findings", []) or [],
                    "risk_level": data.get("risk_level", "中"),
                    "suggestions": data.get("suggestions", []) or [],
                    "summary": data.get("summary", "")}
        except Exception:
            # 规则降级：离线可用
            risk = "高" if (st["error_rate"] >= 10 or n_anom > 0) else (
                "中" if st["error_rate"] >= 3 else "低")
            findings = []
            if st["top_errors"]:
                findings.append("错误高度集中于模式【%s】命中 %d 次"
                                % (st["top_errors"][0]["template"],
                                   st["top_errors"][0]["count"]))
            if st["top_systems"]:
                findings.append("报错量最高系统【%s】共 %d 条"
                                % (st["top_systems"][0]["system"],
                                   st["top_systems"][0]["count"]))
            if n_anom:
                findings.append("检测到 %d 个错误突增时段，建议优先排查对应异常时间窗" % n_anom)
            if st["error_rate"] == 0:
                findings.append("统计窗口内未出现 ERROR/FATAL，系统运行平稳")
            suggestions = [
                "针对最高频错误模式配置告警规则，触发阈值建议 ≥ 5 次/窗口",
                "对报错 Top3 系统进行根因排查与容量评估",
            ]
            if n_anom:
                suggestions.insert(0, "优先核查异常时段前后的发布/变更记录")
            return {"ok": True, "engine": "rules",
                    "stats": st, "anomalies": n_anom,
                    "root_cause": (st["top_errors"][0]["template"]
                                   if st["top_errors"] else "未识别到明显错误根因"),
                    "key_findings": findings, "risk_level": risk,
                    "suggestions": suggestions,
                    "summary": "%d 小时内日志 %d 条，错误率 %.1f%%，风险等级 %s"
                               % (hours, st["total"], st["error_rate"], risk)}

    # ===================== 自然语言问答（LLM + 关键词降级） =====================
    def log_ai_ask(self, tenant, user, question, hours=24, system="", level=""):
        q = (question or "").strip()
        if not q:
            return {"ok": False, "error": "请输入问题"}
        st = self._log_ai_stats(tenant, user, hours, system, level)
        anom = self.log_ai_anomaly(tenant, user, hours, system, level)
        ctx = json.dumps({
            "统计窗口": "%d 小时" % hours, "日志总量": st["total"],
            "错误率": st["error_rate"], "级别分布": st["by_level"],
            "Top系统": st["top_systems"], "Top错误模式": st["top_errors"],
            "异常时段数": len(anom.get("anomalies") or []),
        }, ensure_ascii=False)[:1500]
        system_prompt = (
            "你是日志分析助手。仅依据【日志上下文】回答用户问题，"
            "不编造上下文之外信息。输出 JSON："
            "{answer: 中文回答(≤120字), evidence: [支撑要点1-3条], "
            "confidence: high/medium/low}。\n日志上下文：\n" + ctx +
            "\n用户问题：" + q)
        try:
            data, meta = self.llm.chat_json(system_prompt, q, timeout=25)
            data = data or {}
            return {"ok": True, "engine": "llm", "model": meta.get("model"),
                    "question": q, "answer": data.get("answer", ""),
                    "evidence": data.get("evidence", []) or [],
                    "confidence": data.get("confidence", "medium")}
        except Exception:
            # 离线降级：先尝试基于统计上下文回答常见分析问题，再退到关键词检索
            rows = self._log_ai_fetch(tenant, user, hours, system, level, 3000)
            ql = q.lower()
            ans, ev, conf = None, [], "low"
            if any(k in q for k in ("最多", "top", "排名", "最高")) and ("系统" in q or "业务" in q):
                top = st["top_systems"][:3]
                if top:
                    ans = "按日志量排序，排名靠前的系统为：" + "；".join(
                        "%s（%d 条）" % (x["system"], x["count"]) for x in top) + "。"
                    conf = "medium"
            elif "超时" in q:
                to = [e for e in st["top_errors"]
                      if ("超时" in e["template"] or "timeout" in e["template"].lower())]
                if to:
                    ans = "检测到超时相关错误模式 %d 类，最高频为【%s】（命中 %d 次）。" % (
                        len(to), to[0]["template"], to[0]["count"])
                    conf = "medium"
            elif any(k in q for k in ("错误率", "占比", "比例", "error rate")):
                ans = "统计窗口内日志 %d 条，错误 %d 条，错误率 %.1f%%。" % (
                    st["total"], st["errors"], st["error_rate"])
                conf = "medium"
            elif any(k in q for k in ("异常", "突增", "波动")):
                n_anom = len(anom.get("anomalies") or [])
                ans = ("本次检测到 %d 个错误突增时段，建议优先排查对应时间窗的发布与变更。" % n_anom) \
                    if n_anom else "未检测到明显错误突增时段。"
                conf = "medium"
            if ans is None:
                hits = []
                for r in rows:
                    msg = str(r.get("message") or "")
                    if ql in msg.lower() or ql in str(r.get("system") or "").lower():
                        hits.append(r)
                if hits:
                    ans = "在日志中检索到 %d 条与「%s」相关记录，已列出代表性样本。" % (len(hits), q)
                    ev = ["[%s] %s" % (str(r.get("system") or "-"),
                                       (r.get("message") or "")[:120]) for r in hits[:5]]
                    conf = "medium"
                else:
                    ans = ("日志中未发现与「%s」直接匹配的记录。当前窗口共 %d 条日志，"
                           "错误率 %.1f%%；可尝试更换关键词或扩大时间范围。"
                           % (q, st["total"], st["error_rate"]))
                    ev = []
            else:
                ev = ["高频错误：【%s】命中 %d 次" % (e["template"], e["count"])
                      for e in st["top_errors"][:3]]
            return {"ok": True, "engine": "rules", "question": q,
                    "answer": ans, "evidence": ev, "confidence": conf,
                    "matched": len(ev)}

    # ===================== 多维概览（态势感知） =====================
    def log_ai_overview(self, tenant, user, hours=24, system="", level=""):
        rows = self._log_ai_fetch(tenant, user, hours, system, level, 3000)
        total = len(rows)
        by_level = defaultdict(int)
        by_sys = defaultdict(int)
        err_by_sys = defaultdict(int)
        for r in rows:
            lv = str(r.get("level") or "UNKNOWN").upper()
            by_level[lv] += 1
            s = str(r.get("system") or "-")
            by_sys[s] += 1
            if lv in ("ERROR", "FATAL"):
                err_by_sys[s] += 1
        errors = by_level.get("ERROR", 0) + by_level.get("FATAL", 0)
        warns = by_level.get("WARN", 0)
        top_sys = sorted(by_sys.items(), key=lambda kv: -kv[1])[:8]
        top_err_sys = sorted(err_by_sys.items(), key=lambda kv: -kv[1])[:8]
        return {"ok": True, "total": total, "errors": errors, "warns": warns,
                "error_rate": round(errors / total * 100, 1) if total else 0,
                "systems": len(by_sys),
                "by_level": dict(by_level),
                "top_systems": [{"system": s, "count": n} for s, n in top_sys],
                "top_error_systems": [{"system": s, "count": n}
                                      for s, n in top_err_sys if n > 0]}

    # ===================== 跨系统错误关联分析 =====================
    def log_ai_correlate(self, tenant, user, hours=24, system="", level="",
                         min_corr=0.4):
        """对各系统错误量做时间桶对齐，计算两两皮尔逊相关，输出强关联系统对。"""
        rows = self._log_ai_fetch(tenant, user, hours, system, level, 3000)
        span = float(hours) * 3600
        interval = max(60, int(span / 120.0))
        buds = {}
        sys_set = set()
        for r in rows:
            lv = str(r.get("level") or "").upper()
            if lv not in ("ERROR", "FATAL"):
                continue
            try:
                b = int(float(r.get("ts") or 0) // interval) * interval
            except Exception:
                continue
            s = str(r.get("system") or "-")
            sys_set.add(s)
            buds.setdefault(b, {}).setdefault(s, 0)
            buds[b][s] += 1
        systems = sorted(sys_set)
        if len(systems) < 2:
            return {"ok": True, "pairs": [],
                    "note": "错误涉及的系统不足 2 个，无法做关联分析"}
        all_b = sorted(buds.keys())
        series = {s: [buds[b].get(s, 0) for b in all_b] for s in systems}
        pairs = []
        for i in range(len(systems)):
            for j in range(i + 1, len(systems)):
                r = _pearson(series[systems[i]], series[systems[j]])
                if r is None:
                    continue
                if r >= min_corr:
                    co = sum(1 for x, y in zip(series[systems[i]], series[systems[j]])
                             if x > 0 and y > 0)
                    pairs.append({"a": systems[i], "b": systems[j],
                                  "corr": round(r, 2), "co_occur": co})
        pairs.sort(key=lambda x: -abs(x["corr"]))
        return {"ok": True, "interval": interval, "buckets": len(all_b),
                "systems": len(systems), "pairs": pairs[:20]}

    # ===================== 监控规则建议（聚类 → 告警规则） =====================
    def log_ai_rule_suggest(self, tenant, user, hours=24, system="", level="",
                            limit=8):
        """从重点关注模板生成可复制的监控告警规则（正则 / 关键词 / 级别 / 严重度）。"""
        clu = self.log_ai_cluster(tenant, user, hours, system, level)
        focus = [x for x in clu["items"] if x["focus"]][:limit]
        rules = []
        for x in focus:
            tpl = x["template"]
            lv = dict(x["levels"])
            err = lv.get("ERROR", 0) + lv.get("FATAL", 0)
            sev = "高" if err >= max(3, x["count"] * 0.3) else "中"
            rules.append({
                "name": _tpl_name(tpl),
                "template": tpl,
                "keywords": _tpl_keywords(tpl),
                "regex": _tpl_to_regex(tpl),
                "severity": sev,
                "count": x["count"],
                "level": "ERROR" if err > 0 else "WARN",
                "sample": x["sample"],
            })
        return {"ok": True, "rules": rules, "total": len(rules)}

    # ===================== 样本下钻（异常/聚类 → 原始日志） =====================
    def log_ai_samples(self, tenant, user, hours=24, system="", level="",
                       ts=None, span=600, template=None, kind="raw", limit=50,
                       systems=None):
        """下钻：返回某异常时段 / 某聚类模板 / 某组系统背后的原始日志样本及分布。

        systems: 逗号分隔的系统列表（用于跨系统关联下钻，按精确成员过滤）。
        """
        rows = self._log_ai_fetch(tenant, user, hours, system, level, 3000)
        subset = rows
        if systems:
            sl = [s.strip() for s in str(systems).split(",") if s.strip()]
            if sl:
                subset = [r for r in subset
                          if str(r.get("system") or "-") in sl]
        if kind == "anomaly" and ts is not None:
            try:
                t0 = float(ts); t1 = t0 + float(span)
                subset = [r for r in rows
                          if t0 <= float(r.get("ts") or 0) < t1]
            except Exception:
                subset = rows
        elif kind == "cluster" and template:
            subset = [r for r in rows
                      if _norm_template(r.get("message") or "") == template]
        subset = subset[:int(max(1, min(200, int(limit))))]
        by_sys, by_level = defaultdict(int), defaultdict(int)
        for r in subset:
            by_sys[str(r.get("system") or "-")] += 1
            by_level[str(r.get("level") or "UNKNOWN").upper()] += 1
        return {"ok": True, "kind": kind, "count": len(subset),
                "samples": [{
                    "ts": r.get("ts"), "system": r.get("system"),
                    "dept": r.get("dept"), "level": r.get("level"),
                    "message": r.get("message"), "source": r.get("source")
                } for r in subset],
                "by_system": dict(by_sys), "by_level": dict(by_level)}
