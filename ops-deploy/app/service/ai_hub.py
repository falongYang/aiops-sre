# -*- coding: utf-8 -*-
"""AI 助手能力层：多轮对话 / 提示词模板资产 / 调用审计与可观测性。

设计要点：
  1. 大模型可用时走 OpenAI 兼容多轮对话；未配置 / 超时 / 报错统一降级到
     「本地语义分析」——基于平台真实业务数据（告警、日志、指标、CMDB、
     健康度、工单）生成结构化回答，离线同样可用且绝不编造；
  2. 每次调用（含自检、降级）都写入 ai_call_log，形成用量与降级率看板；
  3. 提示词按运维场景内置模板 + 用户自定义模板（存配置中心），支持
     {{question}} / {{context}} / {{data}} / {{view}} 变量插值；
  4. 数据权限复用 iam.data_scope_for / scope_allows，与其他 AI 能力一致。
"""
import json
import re
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime

from service import ai_ground as AG

DEFAULT_SYSTEM = (
    "你是「智能运维监控平台」的 AI 运维助手，服务对象是值班运维与部门负责人。"
    "回答要求：① 用简体中文，结构化 Markdown（小标题、要点、必要时表格）；"
    "② 结论必须基于提供的平台数据，数据不足时明确说明，不要编造数值或事件；"
    "③ 给出可执行的处置建议与优先级；④ 不输出与运维无关的闲聊；"
    "⑤ 涉及删除、发布、变更等动作只给建议，不声称已执行。")

# 内置运维提示词模板（variables 由前端展示为可填写字段）
BUILTIN_PROMPTS = [
    {"id": "alert_rca", "name": "告警根因分析", "icon": "🔔", "category": "告警",
     "desc": "结合告警上下文定位可能根因，输出排查路径与处置优先级",
     "system": DEFAULT_SYSTEM + " 你是资深 SRE，擅长告警收敛与根因定位。",
     "template": "请分析以下告警问题，给出根因假设（按可能性排序）、验证方法与处置步骤。\n\n"
                 "【问题】{{question}}\n\n【当前视图】{{view}}\n"
                 "【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
    {"id": "log_digest", "name": "日志异常摘要", "icon": "📜", "category": "日志",
     "desc": "归纳错误日志模式、高频模板与可疑时间窗",
     "system": DEFAULT_SYSTEM + " 你擅长从海量日志中提炼稳定模式与噪声。",
     "template": "请对下列日志相关问题做异常摘要：区分噪声与需关注错误，列出高频模式和时间聚集点。\n\n"
                 "【问题】{{question}}\n\n【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
    {"id": "health_review", "name": "系统健康评估", "icon": "💚", "category": "健康度",
     "desc": "解读健康度评分、指出短板系统与改进项",
     "system": DEFAULT_SYSTEM + " 你熟悉多层加权健康度模型与 SLO 口径。",
     "template": "请评估当前系统健康度，指出低分系统的共性问题，给出 3 条按收益排序的改进建议。\n\n"
                 "【问题】{{question}}\n\n【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
    {"id": "metric_attribution", "name": "指标异常归因", "icon": "📈", "category": "指标",
     "desc": "对指标突增突降做维度归因与影响面判断",
     "system": DEFAULT_SYSTEM + " 你擅长时序指标异常归因与影响面分析。",
     "template": "请对指标异常做归因：列出可能维度、影响系统、验证数据与回滚/缓解建议。\n\n"
                 "【问题】{{question}}\n\n【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
    {"id": "change_risk", "name": "变更风险评估", "icon": "🚀", "category": "变更",
     "desc": "评估发布/配置变更的风险窗口与回滚预案",
     "system": DEFAULT_SYSTEM + " 你是变更评审专家，关注影响面、灰度与回滚。",
     "template": "请评估本次变更的风险等级、影响系统、建议窗口、观察指标与回滚预案。\n\n"
                 "【问题】{{question}}\n\n【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
    {"id": "monthly_report", "name": "月度告警汇报提纲", "icon": "📊", "category": "汇报",
     "desc": "按部门/系统汇总告警态势，生成可直接用于月报的提纲",
     "system": DEFAULT_SYSTEM + " 你擅长写面向管理部门的月度运维汇报，口径严谨、结论先行。",
     "template": "请根据数据生成月度告警汇报提纲：总体态势 → 部门/系统分布 → 重点问题 → 整改建议 → 下月计划。\n\n"
                 "【问题】{{question}}\n\n【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
    {"id": "cmdb_review", "name": "CMDB 关系梳理", "icon": "🗂️", "category": "CMDB",
     "desc": "梳理配置项依赖链路与单点风险",
     "system": DEFAULT_SYSTEM + " 你熟悉配置项元模型与依赖关系治理。",
     "template": "请梳理配置项依赖关系，指出单点、缺失归属与数据质量问题，给出补全优先级。\n\n"
                 "【问题】{{question}}\n\n【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
    {"id": "shift_handover", "name": "值班交接摘要", "icon": "⏱️", "category": "值班",
     "desc": "汇总本班未闭环告警、待办与交接注意事项",
     "system": DEFAULT_SYSTEM + " 你负责生成清晰、无歧义的值班交接摘要。",
     "template": "请生成本班交接摘要：未闭环事项、风险提示、下一班优先动作。\n\n"
                 "【问题】{{question}}\n\n【上下文】{{context}}\n\n【附带数据】\n{{data}}",
     "builtin": True},
]

# 模板 → 意图的弱先验、意图加权评分、时间窗口与系统实体解析
# 统一由 service.ai_ground 提供，避免关键词首命中与英文子串误判（如 ci/efficiency）。
TEMPLATE_INTENT = AG.TEMPLATE_HINT


def _fmt_ts(ts):
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%m-%d %H:%M")
    except Exception:
        return "-"


class AIHubMixin:
    # 进程内熔断状态：连续失败后短时间内不再空等上游，直接走离线分析
    _breaker = {"fails": 0, "open_until": 0.0, "last_error": ""}

    def _breaker_state(self):
        b = self._breaker
        return {"open": time.time() < b["open_until"],
                "fails": b["fails"],
                "cooldown_left": max(0, int(b["open_until"] - time.time())),
                "last_error": b["last_error"]}

    # ==================== 提示词模板 ====================
    def _custom_prompts(self):
        out = []
        try:
            rows = self.repo.list_configs("ai_prompt") or []
        except Exception:
            rows = []
        for r in rows:
            try:
                obj = json.loads(r.get("value") or "{}")
                if isinstance(obj, dict) and obj.get("name"):
                    obj["builtin"] = False
                    obj["id"] = obj.get("id") or str(r.get("key") or "")
                    out.append(obj)
            except Exception:
                continue
        return out

    def ai_templates(self):
        items = [dict(p) for p in BUILTIN_PROMPTS] + self._custom_prompts()
        return {"templates": items, "total": len(items),
                "builtin": len(BUILTIN_PROMPTS),
                "variables": ["question", "context", "data", "view"]}

    def ai_template_save(self, p, user=""):
        name = str(p.get("name") or "").strip()[:40]
        system = str(p.get("system") or DEFAULT_SYSTEM).strip()[:2000]
        template = str(p.get("template") or "").strip()[:3000]
        if not name or not template:
            raise ValueError("模板名称与内容不能为空")
        tid = str(p.get("id") or "").strip()[:48] or ("custom_" + uuid.uuid4().hex[:8])
        obj = {"id": tid, "name": name, "icon": str(p.get("icon") or "✦")[:4],
               "category": str(p.get("category") or "自定义")[:16],
               "desc": str(p.get("desc") or "")[:120], "system": system,
               "template": template, "builtin": False, "updated_by": user}
        self.repo.set_config("ai_prompt", tid, json.dumps(obj, ensure_ascii=False),
                             "text", 0, "AI 助手自定义提示词模板")
        return {"ok": True, "template": obj}

    def ai_template_delete(self, p):
        tid = str(p.get("id") or "").strip()
        if not tid or tid in [x["id"] for x in BUILTIN_PROMPTS]:
            raise ValueError("内置模板不可删除")
        self.repo._exec("DELETE FROM configs WHERE id=?", ("ai_prompt:" + tid,))
        return {"ok": True}

    def _render_prompt(self, tpl, variables):
        s = tpl.get("template") or ""

        def sub(m):
            key = m.group(1).strip()
            return str(variables.get(key) or ("（未提供 %s）" % key))

        return re.sub(r"\{\{\s*([a-zA-Z_]+)\s*\}\}", sub, s)

    # ==================== 调用审计 ====================
    def _ai_log(self, tenant, user, scene, engine, model, status, elapsed,
                prompt_chars, answer_chars, total_tokens=None, error=""):
        try:
            self.repo._exec(
                "INSERT INTO ai_call_log(id,ts,tenant,username,scene,engine,model,"
                "status,elapsed,prompt_chars,answer_chars,total_tokens,error) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex[:16], time.time(), tenant, user, scene,
                 engine, model, status, round(float(elapsed), 3),
                 int(prompt_chars), int(answer_chars),
                 int(total_tokens or 0), str(error or "")[:300]))
        except Exception:
            pass  # 审计失败不影响主流程

    # ==================== 数据权限 ====================
    def _ai_scope(self, user, tenant):
        try:
            return self.iam.data_scope_for(user, tenant)
        except Exception:
            return {"mode": "all"}

    def _ai_allowed(self, scope, dept="", system="", tenant=""):
        if scope.get("mode") == "all" or not hasattr(self.iam, "scope_allows"):
            return True
        try:
            return bool(self.iam.scope_allows(scope, dept=dept or "",
                                              system=system or "", tenant=tenant))
        except Exception:
            return True

    # ==================== 事实卡：统一取数口径 ====================
    _AI_ROW_LIMIT = 20000

    def _ai_count(self, table, tenant, w, ts_col="ts"):
        """窗口内真实总行数（不经过 LIMIT），用于区分「全量统计」与「采样统计」。"""
        try:
            rows = self.repo._q(
                "SELECT COUNT(*) AS n FROM %s WHERE tenant=? AND %s>=? AND %s<=?"
                % (table, ts_col, ts_col),
                (tenant, w["start"], w["end"])) or []
            return int((rows[0] or {}).get("n") or 0)
        except Exception:
            return 0

    def _ai_window_rows(self, table, tenant, w, cols="*"):
        try:
            rows = self.repo._q(
                "SELECT %s FROM %s WHERE tenant=? AND ts>=? AND ts<=? "
                "ORDER BY ts DESC LIMIT %d"
                % (cols, table, int(self._AI_ROW_LIMIT)),
                (tenant, w["start"], w["end"])) or []
        except Exception:
            rows = []
        total = self._ai_count(table, tenant, w)
        return rows, total, total > self._AI_ROW_LIMIT

    def _ai_evidence(self, tenant, user, question, view="", template_id="",
                     intent_override="", now=None):
        """按用户权限与解析出的时间窗口构建统一事实卡。

        所有答案（本地 / 大模型）共用这一份事实，保证口径一致、数字可核验：
          - 告警/日志/指标样本：窗口内增量，权限过滤后统计；
          - 在册系统 / 配置项 / 待办工单：当前存量快照，单独标注，不混入窗口；
          - 窗口内行数超过采样上限时显式截断提示，绝不把样本数说成全量。
        """
        q = str(question or "")
        it = dict(AG.score_intent(q, template_id, view))
        if intent_override in (list(AG.INTENT_SPEC) + ["overview"]):
            it.update({"key": intent_override, "confidence": 1.0, "level": "高",
                       "ambiguous": False, "source": "用户修正",
                       "label": AG.INTENT_CN.get(intent_override, intent_override)})
        w = AG.parse_window(q, now=now, intent=it["key"])
        scope = self._ai_scope(user, tenant)
        scope_label = ("全部数据" if scope.get("mode") == "all"
                       else str(scope.get("label") or ("受限范围：%s" % scope.get("mode"))))
        allow = lambda d, s: self._ai_allowed(scope, d, s, tenant)

        systems = []
        try:
            systems = [s.to_dict() for s in (self.store.systems(tenant) or [])]
        except Exception:
            systems = []
        visible_systems = [s for s in systems
                           if allow(s.get("dept", ""), s.get("name", ""))]
        en = AG.resolve_system(q, visible_systems)
        dept_of = {str(s.get("name") or ""): str(s.get("dept") or "") for s in systems}
        focus = en.get("focus") or ""

        def filtered(rows, key_sys="system", key_dept="dept"):
            out = [r for r in rows if allow(r.get(key_dept), r.get(key_sys))]
            if focus:
                out = [r for r in out if focus in str(r.get(key_sys) or "")]
            return out

        alert_rows, alert_total, alert_trunc = self._ai_window_rows(
            "ext_alert_events", tenant, w,
            "ts,`system`,dept,`level`,title,message,state")
        log_rows, log_total, log_trunc = self._ai_window_rows(
            "ext_logs", tenant, w, "ts,`system`,dept,`level`,message")
        alerts = filtered(alert_rows)
        logs = filtered(log_rows)
        truncated = []
        if alert_trunc:
            truncated.append("告警事件：窗口内 %d 条，超出采样上限 %d，以下基于最近 %d 条样本" %
                             (alert_total, self._AI_ROW_LIMIT, len(alert_rows)))
        if log_trunc:
            truncated.append("日志采样：窗口内 %d 条，超出采样上限 %d，以下基于最近 %d 条样本" %
                             (log_total, self._AI_ROW_LIMIT, len(log_rows)))

        lv = Counter(AG.norm_level(r.get("level")) for r in alerts)
        bysys = Counter(str(r.get("system") or "未知") for r in alerts)
        errs = [r for r in logs
                if str(r.get("level") or "").upper() in ("ERROR", "FATAL")]
        rate_txt = AG.pct_str(len(errs), len(logs))

        try:
            mrows = self.repo._q(
                "SELECT COUNT(*) AS n, COUNT(DISTINCT metric_key) AS k "
                "FROM ext_metric_samples WHERE tenant=? AND ts>=? AND ts<=?",
                (tenant, w["start"], w["end"])) or [{}]
            mstat = mrows[0] or {}
        except Exception:
            mstat = {"n": 0, "k": 0}

        try:
            cis = self.repo.cmdb_list("cmdb_cis", tenant=tenant, limit=2000) or []
        except Exception:
            cis = []
        abnormal = [c for c in cis
                    if str(c.get("status") or "") in ("异常", "离线", "停用")]

        try:
            tickets = [t for t in (self.repo.list_tickets(tenant) or [])
                       if allow(dept_of.get(str(t.get("sys_name") or ""), ""),
                                t.get("sys_name") or "")]
        except Exception:
            tickets = []
        open_tickets = [t for t in tickets
                        if str(t.get("status")) not in ("已关闭", "已完成", "closed")]
        new_tickets = [t for t in tickets
                       if w["start"] <= float(t.get("created") or 0) <= w["end"]]

        asof = datetime.fromtimestamp(now or time.time()).strftime("%Y-%m-%d %H:%M")
        win_short = w["rule"]
        note_alert = ("采样截断：窗口内 %d 条，统计取最近 %d 条" % (alert_total, len(alert_rows))
                      if alert_trunc else "窗口全量（权限：%s）" % scope_label)
        note_log = ("采样截断：窗口内 %d 条，统计取最近 %d 条" % (log_total, len(log_rows))
                    if log_trunc else "窗口全量（权限：%s）" % scope_label)
        table = [
            ["告警事件", "窗口内增量", "%d 条" % len(alerts), note_alert],
            ["日志采样", "窗口内增量", "%d 条（ERROR/FATAL %d 条，错误率 %s）" %
             (len(logs), len(errs), rate_txt), note_log],
            ["指标样本", "窗口内增量", "%s 条 / %s 个指标键" %
             (mstat.get("n", 0), mstat.get("k", 0)),
             "按租户+窗口统计；该表无系统级权限字段，未做系统过滤"],
            ["在册系统", "当前存量快照", "%d 套" % len(visible_systems),
             "截至 %s；非窗口增量" % asof],
            ["配置项", "当前存量快照", "%d 个（异常/离线 %d 个）" %
             (len(cis), len(abnormal)), "截至 %s；无系统级权限字段" % asof],
            ["待办工单", "当前存量快照", "%d 单" % len(open_tickets),
             "窗口内新建 %d 单（存量口径）" % len(new_tickets)],
        ]
        detail = {
            "告警级别分布": ["%s %d 条" % (k, v) for k, v in lv.most_common(5)] or ["无告警"],
            "告警 TOP 系统": ["%s %d 条" % (k, v) for k, v in bysys.most_common(5)] or ["无告警"],
            "高频告警标题": ["%s × %d" % (k[:48], v) for k, v in
                          Counter(str(r.get("title") or "-") for r in alerts).most_common(5)],
            "日志高频错误模式": ["%s × %d" % (k, v) for k, v in
                           Counter(re.sub(r"\d+", "<N>", str(r.get("message") or ""))[:48]
                                   for r in errs).most_common(5)],
            "健康分较低系统": ["%s %.1f 分（%s）" %
                         (s.get("name"), float(s.get("health") or 0) * 100,
                          s.get("dept") or "-")
                         for s in sorted(visible_systems,
                                         key=lambda x: float(x.get("health") or 0))[:5]],
        }
        samples = ["`%s` %s · %s" % (_fmt_ts(r.get("ts")),
                                     str(r.get("system") or "-"),
                                     str(r.get("message") or "")[:80].replace("\n", " "))
                   for r in errs[:3]]
        if en.get("unknown"):
            truncated.append("问题提到 %s，但系统台账无此项；未做系统聚焦，以下为全量数据" %
                             "、".join(en["unknown"]))
        if en.get("status") == "ambiguous":
            truncated.append("系统名存在多个匹配（%s），已按最长匹配取 %s" %
                             ("、".join(en["candidates"]), focus))

        ev = {
            "window": w, "intent": it, "entity": en,
            "scope": {"mode": scope.get("mode"), "label": scope_label},
            "sources": {"table": table, "detail": detail, "samples": samples,
                        "truncated": truncated, "asof": asof},
            "data": {"alerts": alerts, "logs": logs, "cis": cis, "tickets": tickets,
                     "open_tickets": open_tickets, "new_tickets": new_tickets,
                     "systems": visible_systems, "mstat": mstat, "abnormal": abnormal,
                     "lv": lv, "bysys": bysys, "errs": errs, "rate_txt": rate_txt,
                     "alert_total": alert_total, "log_total": log_total,
                     "alert_count": len(alerts), "log_count": len(logs),
                     "focus": focus, "win_short": win_short},
        }
        return ev

    def _grounding(self, ev):
        """给前端的精度元信息（不把整份事实卡回传，避免体积与越权细节）。"""
        it, w, en, src = ev["intent"], ev["window"], ev["entity"], ev["sources"]
        return {"intent": it["key"], "intent_label": it["label"],
                "confidence": it["confidence"], "confidence_level": it["level"],
                "source": it.get("source", ""), "ambiguous": it["ambiguous"],
                "matched": it.get("matched", []),
                "alternatives": it.get("alternatives", []),
                "window_label": w["label"], "window_explicit": w["explicit"],
                "window_rule": w["rule"],
                "focus": en.get("focus", ""), "entity_status": en.get("status", ""),
                "unknown": en.get("unknown", []),
                "scope": ev["scope"]["label"],
                "sources": [{"name": r[0], "kind": r[1], "value": r[2], "note": r[3]}
                            for r in src["table"]],
                "truncated": src["truncated"], "asof": src["asof"]}

    def _ai_evidence_prompt(self, ev, strict=False):
        return AG.evidence_prompt(ev, strict)

    def _local_answer(self, ev, context="", data="", fallback_reason=""):
        """离线答案渲染器：所有数字均取自统一事实卡，不再各自取数。"""
        d = ev["data"]
        alerts, logs, cis, tickets = d["alerts"], d["logs"], d["cis"], d["tickets"]
        mstat, systems = d["mstat"], d["systems"]
        focus, scope = d["focus"], ev["scope"]
        lv, bysys, errs = d["lv"], d["bysys"], d["errs"]
        rate_txt = d["rate_txt"]
        err_rate = (len(errs) / len(logs) * 100) if logs else 0
        alert_count, log_count = d["alert_count"], d["log_count"]
        w, it, en = ev["window"], ev["intent"], ev["entity"]
        period, intent, hours = d["win_short"], it["key"], w["hours"]
        # 事实卡已完成权限过滤，此处保留 allow 仅为兼容下方既有分支写法
        allow = lambda dept, sysname: True

        head = "> 引擎：**本地语义分析（离线可用）** · 数据窗口：**%s**\n" % w["label"]
        head += ("> 意图理解：**%s**（置信度 %s / %s，依据：%s） · 权限：**%s**%s\n"
                 % (it["label"], it["confidence"], it["level"],
                    it.get("source", ""), scope["label"],
                    " · 聚焦系统：**%s**" % focus if focus else ""))
        head += ("> 数据口径：告警 %d 条、日志 %d 条、指标样本 %s 条为**窗口内增量**；"
                 "在册系统 %d 套、配置项 %d 个、待办工单 %d 单为**当前存量快照**（截至 %s）。\n"
                 % (alert_count, log_count, mstat.get("n", 0), len(systems),
                    len(cis), len(d["open_tickets"]), ev["sources"]["asof"]))
        for t in ev["sources"]["truncated"]:
            head += "> ⚠️ %s\n" % t
        if not w["explicit"]:
            head += ("> 提示：问题未指定时间范围，按**默认窗口（%s）**统计；"
                     "可说「近 3 天」「上周」「本月」精确限定。\n"
                     % period.replace("默认：", ""))
        if it["ambiguous"]:
            alts = "、".join(a["label"] for a in it.get("alternatives", []))
            head += "> 🤔 意图存在多解（备选：%s）；如理解有误，可在下方点「换个理解」。\n" % alts
        if fallback_reason:
            head += "> ⚠️ 大模型调用未成功（%s），已自动降级，以下结论基于平台真实数据。\n" % fallback_reason[:80]
        if data.strip():
            head += "> 已结合当前视图附带的表格数据（%d 字符）。\n" % len(data)
        if context.strip():
            head += "> 上下文：%s\n" % context.strip()[:100].replace("\n", " ")

        out = [head.rstrip(), ""]

        src_note = ("数据来源：ext_alert_events / ext_logs / ext_metric_samples（窗口内增量）；"
                    "系统台账、cmdb_cis、tickets（当前存量快照）。")
        no_alert = not alert_count
        no_log = not log_count

        if intent == "alert":
            out.append("### 告警态势（窗口内增量）")
            out.append("- 告警事件 **%d** 条，覆盖 **%d** 个系统；级别分布：%s。" % (
                alert_count, len(bysys),
                "、".join("%s %d" % (k, v) for k, v in lv.most_common(5)) or "数据不足（窗口内无告警）"))
            if bysys:
                out.append("- 告警集中在：%s。" % "、".join(
                    "%s（%d）" % (k, v) for k, v in bysys.most_common(5)))
                out.append("")
                out.append("| 高频告警标题 | 次数 | 最近时间 |")
                out.append("| --- | --- | --- |")
                tc = Counter(str(r.get("title") or "-") for r in alerts)
                seen = {}
                for r in alerts:
                    seen.setdefault(str(r.get("title") or "-"), r.get("ts"))
                for title, n in tc.most_common(5):
                    out.append("| %s | %d | %s |" % (
                        title.replace("|", "\\|")[:40], n, _fmt_ts(seen.get(title))))
            out.append("")
            out.append("**建议 / 推测（非事实结论）**")
            out.append("1. 优先处理 %s，核对是否同一根因（可用告警收敛视图按 fingerprint 聚合）。" %
                       (bysys.most_common(1)[0][0] if bysys else "高等级告警"))
            out.append("2. 对 %d 条严重告警确认静默与通知策略是否生效，避免告警疲劳。" %
                       sum(v for k, v in lv.items() if k in ("严重", "紧急")))
            out.append("3. 结合同窗日志错误率（%s）判断是否为同一时段故障链。" % rate_txt)

        elif intent == "log":
            out.append("### 日志异常摘要（窗口内增量）")
            out.append("- 采样日志 **%d** 条，其中 ERROR/FATAL **%d** 条（错误率 **%s**）。" %
                       (log_count, len(errs), rate_txt))
            if errs:
                out.append("")
                out.append("| 高频错误模式（数字归一化，前 40 字） | 次数 |")
                out.append("| --- | --- |")
                norm = lambda m: re.sub(r"\d+", "<N>", str(m or ""))[:40]
                ec = Counter(norm(r.get("message")) for r in errs)
                for msg, n in ec.most_common(5):
                    out.append("| %s | %d |" % (msg.replace("|", "\\|"), n))
                out.append("")
                out.append("最近错误样本：")
                for r in errs[:3]:
                    out.append("- `%s` %s · %s" % (
                        _fmt_ts(r.get("ts")), str(r.get("system") or "-"),
                        str(r.get("message") or "")[:90].replace("\n", " ")))
            else:
                out.append("")
                out.append("窗口内无可核验的错误日志样本，错误率不作推断。")
            out.append("")
            out.append("**建议**：%s可用「日志智能分析」做模板聚类与异常检测，把高频噪声转为抑制规则。" %
                       ("错误率偏高（%s），" % rate_txt if err_rate > 10 else
                        ("错误率 %s，" % rate_txt if not no_log else "样本不足，")))

        elif intent == "health":
            ranked = sorted(systems, key=lambda x: float(x.get("health") or 0))
            avg = ("%.1f" % (sum(float(x.get("health") or 0) for x in ranked)
                             / len(ranked) * 100)
                   if ranked else "—（无在册系统）")
            out.append("### 系统健康度（当前存量快照，百分制）")
            out.append("- 纳入评估系统 **%d** 套，平均健康分 **%s / 100**；在册指标接入总数 **%s**。" % (
                len(ranked), avg, sum(int(x.get("metrics") or 0) for x in ranked)))
            if ranked:
                out.append("")
                out.append("| 健康分较低的系统 | 分值（满分 100） | 部门 | 状态 |")
                out.append("| --- | --- | --- | --- |")
                for x in ranked[:6]:
                    out.append("| %s | %.1f | %s | %s |" % (
                        x.get("name"), float(x.get("health") or 0) * 100,
                        x.get("dept") or "-", x.get("status") or "-"))
            out.append("")
            out.append("**建议**：优先补齐低分系统的核心指标与告警覆盖，再复核健康度权重配置是否与部门口径一致。")

        elif intent == "metric":
            out.append("### 指标与采样（窗口内增量）")
            out.append("- 指标样本 **%s** 条，覆盖 **%s** 个指标键（%s）。" % (
                mstat.get("n", 0), mstat.get("k", 0), w["label"]))
            out.append("- 同窗关联告警 %d 条、错误日志 %d 条（错误率 %s）。" % (
                alert_count, len(errs), rate_txt))
            out.append("")
            out.append("**说明**：指标样本表按租户+窗口统计，未做系统级权限下推；"
                       "同窗告警/日志已按权限过滤，跨源对比时请注意口径差异。")
            out.append("**建议**：在「指标趋势」中按系统与指标键下钻，结合同窗告警时间点验证是否为指标驱动的告警。")

        elif intent == "cmdb":
            out.append("### CMDB 配置项概览（当前存量快照）")
            out.append("- 配置项 **%d** 个；按模型分布：%s。" % (
                len(cis), "、".join("%s %d" % (k, v) for k, v in
                                   Counter(str(c.get("model_key") or "-") for c in cis).most_common(6))
                or "数据不足"))
            out.append("- 异常/离线状态配置项 **%d** 个（截至 %s）。" %
                       (len(d["abnormal"]), ev["sources"]["asof"]))
            out.append("")
            out.append("**建议**：先补全异常配置项的责任人和依赖关系，再用「智能治理」从架构文档自动发现缺失 CI。")

        elif intent in ("report", "ticket"):
            title = "月度告警汇报提纲" if intent == "report" else "值班待办与交接"
            out.append("### " + title)
            out.append("**一、总体态势**（%s）：告警 %d 条、日志 %d 条（错误率 %s）；"
                       "当前未闭环工单 %d 单（存量），窗口内新建 %d 单（含已关闭，故两者不相等）。" % (
                           w["label"], alert_count, log_count, rate_txt,
                           len(d["open_tickets"]), len(d["new_tickets"])))
            out.append("")
            out.append("**二、部门 / 系统分布**（窗口内告警）")
            dep = Counter(str(r.get("dept") or "-") for r in alerts)
            out.append("- 部门：%s" % ("、".join("%s %d" % (k, v) for k, v in dep.most_common(6)) or "窗口内无告警"))
            out.append("- 系统 TOP5：%s" % ("、".join("%s(%d)" % (k, v) for k, v in bysys.most_common(5)) or "窗口内无告警"))
            out.append("")
            out.append("**三、重点问题**：%s。" % (
                "、".join(k for k, _ in bysys.most_common(2)) + " 告警集中，建议专项复盘" if bysys else "窗口内无突出集中点"))
            out.append("")
            out.append("**四、整改建议（推测）**：收敛重复告警、复核通知覆盖率、补齐低分系统指标。")
            out.append("")
            out.append("**五、下月计划**：按部门跟踪接入完成率与告警闭环时长。")

        else:
            out.append("### 平台态势速览")
            out.append("| 维度 | 数值 | 口径 |")
            out.append("| --- | --- | --- |")
            out.append("| 告警事件 | %d 条 | 窗口内增量 |" % alert_count)
            out.append("| 日志采样 | %d 条（错误率 %s） | 窗口内增量 |" % (log_count, rate_txt))
            out.append("| 指标样本 | %s 条 / %s 个指标键 | 窗口内增量 |" %
                       (mstat.get("n", 0), mstat.get("k", 0)))
            out.append("| 在册系统 | %d 套 | 当前存量快照 |" % len(systems))
            out.append("| 配置项 | %d 个 | 当前存量快照 |" % len(cis))
            out.append("| 待办工单 | %d 单 | 当前存量快照 |" % len(d["open_tickets"]))
            out.append("")
            out.append("可以试着问：**「近 3 天核心交易系统的告警根因」**、"
                       "**「上周日志错误率」**、**「本月告警汇报提纲」**、"
                       "**「哪些系统健康分偏低」**。")

        out.append("")
        out.append("---")
        out.append("*可核验性：以上数值与顶部事实卡一致（%s）*  " % src_note)
        out.append("*说明：本地语义分析基于平台真实数据；配置大模型端点与密钥后，"
                   "同一份事实卡会注入模型做跨源推理，结论仍受引用约束。*")
        return "\n".join(out)

    # ==================== 多轮对话 ====================
    def _verify_numbers(self, answer, ev):
        """保守的引用核验：找出回答里带数量单位、但事实卡中不存在的较大数值。

        只做提示、不改答案，避免误报污染模型输出；小序号/建议条数/年份一律忽略。
        """
        allowed = set()
        for row in ev["sources"]["table"]:
            allowed.update(re.findall(r"\d+(?:\.\d+)?", str(row[2])))
            allowed.update(re.findall(r"\d+(?:\.\d+)?", str(row[3])))
        for lines in (ev["sources"]["detail"] or {}).values():
            for line in lines:
                allowed.update(re.findall(r"\d+(?:\.\d+)?", str(line)))
        for line in ev["sources"]["truncated"]:
            allowed.update(re.findall(r"\d+(?:\.\d+)?", str(line)))
        suspicious = []
        text = str(answer or "")
        for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(条|个|套|单|%|次|台|项)", text):
            v, unit = m.group(1), m.group(2)
            tail = text[m.end():m.end() + 4]
            if any(w in tail for w in ("建议", "步骤", "维度", "方面", "优先", "可能", "假设")):
                continue
            try:
                num = float(v)
            except ValueError:
                continue
            if num <= 5 or 1900 <= num <= 2100:
                continue
            if v in allowed:
                continue
            if any(v == x or x.startswith(v + ".") or v.startswith(x + ".")
                   for x in allowed):
                continue
            token = v + unit
            if token not in suspicious:
                suspicious.append(token)
        return suspicious[:6]

    def ai_chat(self, tenant, user, p):
        q = str(p.get("question") or "").strip()[:4000]
        if not q:
            raise ValueError("问题不能为空")
        context = str(p.get("context") or "")[:4000]
        data = str(p.get("data") or "")[:8000]
        view = str(p.get("view") or "")[:120]
        tid = str(p.get("template_id") or "").strip()[:48]
        strict = bool(p.get("strict"))
        override = str(p.get("intent_override") or "").strip()[:32]
        scene = tid or "chat"

        # ① 先取数：本地与大模型共用同一份事实卡，口径一致、数字可核验
        ev = self._ai_evidence(tenant, user, q, view=view, template_id=tid,
                               intent_override=override)
        grounding = self._grounding(ev)
        facts, rules = self._ai_evidence_prompt(ev, strict)

        tpl = next((x for x in (BUILTIN_PROMPTS + self._custom_prompts())
                    if x.get("id") == tid), None)
        variables = {"question": q, "view": view or "（未指定）",
                     "context": context or "（无额外上下文）",
                     "data": data or "（未附带视图表格；平台实时数据见【平台事实卡】）"}
        system = (tpl or {}).get("system") or DEFAULT_SYSTEM
        if tpl:
            user_text = self._render_prompt(tpl, variables)
        else:
            user_text = q
            if context.strip():
                user_text += "\n\n【当前视图上下文】\n" + context
            if data.strip():
                user_text += "\n\n【附带表格数据（CSV，仅作补充，以事实卡为准）】\n" + data
        user_text += ("\n\n（请依据系统提示中的【平台事实卡】回答；"
                      "事实卡不足时明确写「数据不足」。）")

        # ② 多轮历史净化：剥离引擎头/免责尾注，按字符预算从近到远保留；
        #    并规定历史数字与本次事实卡冲突时以本次为准，避免旧口径串味
        cleaned = []
        for m in (p.get("history") or [])[-12:]:
            if not (isinstance(m, dict) and m.get("content")):
                continue
            role = "assistant" if m.get("role") == "assistant" else "user"
            txt = AG.strip_answer_noise(str(m["content"])[:4000])
            if txt:
                cleaned.append({"role": role, "content": txt})
        history, budget = [], 12000
        for m in reversed(cleaned):
            budget -= len(m["content"])
            if budget < 0:
                break
            history.append(m)
        history.reverse()

        full_system = (system + "\n\n" + rules +
                       "\n\n- 多轮对话：若历史回答中的数字与本次事实卡不一致，一律以本次事实卡为准。\n\n" +
                       facts)
        messages = [{"role": "system", "content": full_system}] + history + [
            {"role": "user", "content": user_text}]

        t0 = time.time()
        engine, status, model, error, tokens = "rules", "offline", "", "", None
        b = self._breaker
        if time.time() < b["open_until"]:
            status, error = "circuit_open", b["last_error"]
            answer = self._local_answer(
                ev, context, data,
                fallback_reason="上游连续失败已临时熔断，本次跳过调用")
        elif self.llm and self.llm.available():
            try:
                answer, meta = self.llm.chat_text(
                    messages, temperature=(0 if strict else p.get("temperature")),
                    max_tokens=p.get("max_tokens"))
                engine, status = "llm", "success"
                model = meta.get("model") or ""
                tokens = meta.get("total_tokens")
                b.update({"fails": 0, "open_until": 0.0, "last_error": ""})
            except Exception as e:
                error = str(e)[:180]
                engine, status = "rules", "fallback"
                b["fails"] = min(99, b["fails"] + 1)
                if b["fails"] >= 2:
                    b["open_until"] = time.time() + 300
                b["last_error"] = error
                answer = self._local_answer(ev, context, data, fallback_reason=error)
        else:
            answer = self._local_answer(ev, context, data)

        # ③ 引用核验：只提示、不改写答案
        try:
            grounding["unverified_numbers"] = self._verify_numbers(answer, ev)
            grounding["verified"] = not grounding["unverified_numbers"]
        except Exception:
            grounding["unverified_numbers"] = []
            grounding["verified"] = True

        elapsed = round(time.time() - t0, 3)
        self._ai_log(tenant, user, scene, engine, model, status, elapsed,
                     len(full_system) + len(user_text), len(answer), tokens, error)
        return {"ok": True, "answer": answer, "engine": engine, "status": status,
                "model": model, "scene": scene, "elapsed": elapsed,
                "total_tokens": tokens, "error": error,
                "template": (tpl or {}).get("name") or "自由问答",
                "grounding": grounding, "strict": strict,
                "breaker": self._breaker_state()}

    # ==================== 自检 / 用量 ====================
    def ai_selftest(self, tenant, user):
        t0 = time.time()
        result = self.llm.probe() if self.llm else {"ok": False, "msg": "大模型接入层未启用"}
        result["checked_at"] = _fmt_ts(time.time())
        # 自检是强制真实调用：成功即解除熔断，失败保留诊断供前端展示
        if result.get("ok"):
            self._breaker.update({"fails": 0, "open_until": 0.0, "last_error": ""})
        result["breaker"] = self._breaker_state()
        self._ai_log(tenant, user, "selftest",
                     "llm" if result.get("ok") else "rules",
                     result.get("model") or "",
                     "success" if result.get("ok") else
                     ("offline" if result.get("error_type") == "not_configured" else "error"),
                     time.time() - t0, 0, 0, result.get("total_tokens"),
                     "" if result.get("ok") else str(result.get("detail") or result.get("msg") or ""))
        return {"ok": True, "probe": result}

    def ai_status(self):
        c = self.llm.config() if self.llm else {}
        return {"ok": True, "configured": bool(c.get("endpoint") and c.get("api_key")),
                "available": self.llm.available() if self.llm else False,
                "provider": c.get("provider") or "rules", "model": c.get("model") or "",
                "engine": "llm" if (self.llm and self.llm.available()) else "rules",
                "templates": len(BUILTIN_PROMPTS) + len(self._custom_prompts()),
                "breaker": self._breaker_state()}

    def ai_usage(self, tenant, days=7, limit=20):
        since = time.time() - max(1, min(int(days), 90)) * 86400
        try:
            rows = self.repo._q(
                "SELECT * FROM ai_call_log WHERE ts>=? ORDER BY ts DESC LIMIT 5000",
                (since,)) or []
        except Exception:
            rows = []
        if tenant:
            rows = [r for r in rows if str(r.get("tenant") or "") == tenant]
        total = len(rows)
        status = Counter(str(r.get("status") or "-") for r in rows)
        engines = Counter(str(r.get("engine") or "-") for r in rows)
        models = Counter(str(r.get("model") or "-") for r in rows if r.get("model"))
        scenes = Counter(str(r.get("scene") or "chat") for r in rows)
        byday = defaultdict(lambda: {"total": 0, "success": 0, "fallback": 0})
        for r in rows:
            d = datetime.fromtimestamp(float(r.get("ts") or 0)).strftime("%m-%d")
            byday[d]["total"] += 1
            if r.get("status") == "success":
                byday[d]["success"] += 1
            if r.get("status") == "fallback":
                byday[d]["fallback"] += 1
        elapsed = [float(r.get("elapsed") or 0) for r in rows]
        tokens = sum(int(r.get("total_tokens") or 0) for r in rows)
        recent = [{"ts": _fmt_ts(r.get("ts")), "scene": r.get("scene"),
                   "engine": r.get("engine"), "model": r.get("model") or "-",
                   "status": r.get("status"), "elapsed": r.get("elapsed"),
                   "tokens": r.get("total_tokens") or 0,
                   "error": str(r.get("error") or "")[:60]}
                  for r in rows[:max(1, min(int(limit), 100))]]
        return {"ok": True, "days": days, "total": total,
                "success": status.get("success", 0),
                "fallback": status.get("fallback", 0),
                "offline": status.get("offline", 0),
                "circuit_open": status.get("circuit_open", 0),
                "error": status.get("error", 0),
                "success_rate": round(status.get("success", 0) / total * 100, 1) if total else 0,
                "avg_elapsed": round(sum(elapsed) / len(elapsed), 3) if elapsed else 0,
                "total_tokens": tokens,
                "by_engine": dict(engines), "by_model": dict(models.most_common(6)),
                "by_scene": dict(scenes.most_common(8)),
                "by_day": [{"day": k, **v} for k, v in sorted(byday.items())],
                "recent": recent}

    def ai_usage_clear(self, tenant):
        self.repo._exec("DELETE FROM ai_call_log WHERE tenant=?", (tenant,))
        return {"ok": True}
