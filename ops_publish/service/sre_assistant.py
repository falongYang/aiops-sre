"""Stage 40-B — 智能运维助手（二期收口）。

设计约束（全部可追溯，不臆造事实）：
  * 只读：全部动作均为 READ_ACTIONS，WRITE_ACTIONS 为空；不执行修复/审批/写。
  * 只基于已登记事实与证据引用作答：事实来源限于 pilot.rows 中的真实记录
    （service/incident/postmortem/remediation_action/report_snapshot），
    以及 pilot 上已挂的只读子服务（如 knowledge）；不查外部模型/网络。
  * 每条结论（fact）附 evidence {ref, source, tenant, ...}；无证据 → answer=None、
    evidence=[]、status="unknown"，不拼凑、不猜测、不生成新事实。
  * 确定性：同一问题、同一上下文、同一数据 → 同一答案；无随机/睡眠/外部 I/O；
    词元化与匹配固定、排序 tie-break 固定。
  * 跨租户隔离：以会话 tenant 为准，忽略 payload 里的 tenant/user 伪造字段；
    每条检索行额外校验 row.tenant == tenant。
  * iam=None → fail-closed 403；读权限 sre_health:read 或 sre:*（viewer 持有
    sre:*，IAM 前缀规则不匹配 sre_health:read，故显式放行）。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading

UNKNOWN = "unknown"
RECORDED = "recorded"

# 名词元：英文/数字词 + 中文 2/3/4 字滑窗。与阶段34知识库口径一致。
_TOKEN = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,4}")

# 允许的事实来源（kind -> 显示名 + 取值字段）。只从白名单检索。
_SOURCES = {
    "service": ("服务登记", ("code", "name", "description", "owner")),
    "incident": ("事故记录", ("ref", "summary", "service", "severity", "state")),
    "postmortem": ("复盘", ("ref", "incident_ref", "service")),
    "remediation_action": ("整改项", ("action_id", "action", "owner", "status")),
    "report_snapshot": ("报告快照", ("snapshot_id", "report_id", "period")),
}

# 每个来源的检索优先级（确定性 tie-break：score DESC, priority ASC, ref ASC）。
_PRIORITY = {name: index for index, name in enumerate(_SOURCES)}

READ_ACTIONS = ("assistant_ask", "assistant_sources")
WRITE_ACTIONS = ()
ACTIONS = READ_ACTIONS + WRITE_ACTIONS


class AssistantError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _text(value, field, limit=240):
    if not isinstance(value, str) or not value.strip():
        raise AssistantError("invalid_" + field, "%s 必须为非空字符串" % field)
    return value.strip()[:limit]


def _tokens(text):
    tokens = set()
    if not isinstance(text, str):
        return frozenset(tokens)
    for match in _TOKEN.finditer(text.lower()):
        value = match.group(0)
        if re.match(r"[A-Za-z0-9_]", value):
            if len(value) >= 2:
                tokens.add(value)
        else:
            for size in (2, 3, 4):
                for index in range(len(value) - size + 1):
                    tokens.add(value[index:index + size])
    return frozenset(tokens)


class AssistantService:
    """只读助手：检索已登记事实，引用作答，不臆造、不执行。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = threading.RLock()

    # ---------- 内部 ----------
    def _permission(self, user):
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise AssistantError("permission_denied", "权限系统不可用，拒绝助手请求", 403)
        perms = iam.perms_of(user)
        if "*" not in perms and "sre_health:read" not in perms \
                and "sre:*" not in perms and "sre:read" not in perms:
            raise AssistantError("permission_denied", "无助手读取权限", 403)

    def _rows(self, tenant, kind):
        out = []
        for row in self.pilot.rows(tenant, kind):
            # 服务端二次校验：任何行 tenant 不匹配一律丢弃。
            if row.get("tenant") == tenant:
                out.append(row)
        return out

    @staticmethod
    def _value(row, field):
        value = row.get(field)
        if isinstance(value, dict):
            value = value.get("value")
        return value if isinstance(value, str) else None

    @staticmethod
    def _field_text(row, fields):
        parts = []
        for name in fields:
            value = row.get(name)
            if isinstance(value, dict):
                if value.get("status") == "recorded":
                    parts.append(value.get("value") or "")
            elif isinstance(value, str):
                parts.append(value)
        return " ".join(parts)

    def _collect(self, tenant, query_terms, service, scope):
        """从白名单来源检索，每个命中一条 fact，附完整 evidence。"""
        facts = []
        for kind, (label, fields) in _SOURCES.items():
            if scope is not None and kind != scope:
                continue
            for row in self._rows(tenant, kind):
                row_service = row.get("service") or row.get("code")
                if service is not None and row_service != service:
                    continue
                text = self._field_text(row, fields)
                # 复盘字段里 status=recorded 的 value 也要纳入检索。
                if kind == "postmortem":
                    for name in ("root_cause", "impact", "improvement", "recovery"):
                        field = (row.get("fields") or {}).get(name)
                        if isinstance(field, dict) and field.get("status") == "recorded":
                            text += " " + (field.get("value") or "")
                source_terms = _tokens(text)
                matched = sorted(query_terms & source_terms)
                denom = min(len(query_terms), len(source_terms))
                score = round(len(matched) / denom, 6) if denom else 0.0
                if score <= 0:
                    continue
                ref = (row.get("ref") or row.get("snapshot_id") or
                       row.get("action_id") or row.get("code") or row.get("id"))
                evidence = {
                    "ref": str(ref) if ref is not None else None,
                    "source": kind,
                    "label": label,
                    "tenant": tenant,
                    "row_id": row.get("id"),
                    "version": row.get("version"),
                }
                if evidence["ref"] is None:
                    continue
                fact = {
                    "statement": text.strip()[:240],
                    "label": label,
                    "source_kind": kind,
                    "service": row_service,
                    "matched_terms": matched,
                    "relevance": score,
                    "evidence": evidence,
                    "reference_only": True,
                    "executed": False,
                }
                facts.append((fact, score, _PRIORITY.get(kind, 99), str(evidence["ref"])))

        facts.sort(key=lambda item: (-item[1], item[2], item[3]))
        return facts[:50]

    def _knowledge_facts(self, tenant, query_terms, service, scope):
        """阶段34知识库：复用其确定性推荐，包装为带 evidence 的 fact。"""
        if scope not in (None, "knowledge"):
            return []
        knowledge = getattr(self.pilot, "knowledge", None)
        if knowledge is None:
            return []
        try:
            result = knowledge.handle("POST", "knowledge_recommend", tenant,
                                      "assistant", {"service": service,
                                                    "reason": " ".join(sorted(query_terms))})
        except Exception:
            return []
        facts = []
        for rec in result.get("recommendations") or []:
            ev = rec.get("evidence") or {}
            if ev.get("tenant") != tenant:
                continue
            sim = rec.get("similarity") or {}
            facts.append(({
                "statement": (rec.get("title") or "") + "：" + (rec.get("detail") or ""),
                "label": "知识库推荐",
                "source_kind": "knowledge",
                "service": service,
                "matched_terms": sim.get("matched_terms") or [],
                "relevance": sim.get("total"),
                "evidence": {
                    "ref": ev.get("reference") or ev.get("id"),
                    "source": "knowledge",
                    "label": ev.get("kind"),
                    "tenant": tenant,
                    "version": ev.get("version"),
                    "fingerprint": ev.get("fingerprint"),
                },
                "reference_only": True,
                "executed": False,
                "follow_up": rec.get("follow_up"),
            }, sim.get("total") or 0.0, _PRIORITY.get("knowledge", 98),
                str(ev.get("reference") or ev.get("id"))))
        return facts

    def _ask(self, tenant, payload):
        question = _text(payload.get("question"), "question")
        service = payload.get("service")
        if service is not None and (not isinstance(service, str) or not service):
            raise AssistantError("invalid_service", "service 必须为非空字符串")
        scope = payload.get("scope")
        if scope is not None and scope not in set(_SOURCES) | {"knowledge"}:
            raise AssistantError("invalid_scope", "scope 不在允许列表")
        query_terms = _tokens(question)
        if not query_terms:
            return self._unknown(tenant, question, service, scope)

        facts = self._collect(tenant, query_terms, service, scope)
        facts.extend(self._knowledge_facts(tenant, query_terms, service, scope))
        facts.sort(key=lambda item: (-item[1], item[2], item[3]))
        ordered = [item[0] for item in facts[:20]]
        if not ordered:
            return self._unknown(tenant, question, service, scope)

        # 答案由已登记事实的 statement 顺序拼接，逐条引用 evidence，不新增措辞。
        lines = []
        for fact in ordered:
            ev = fact["evidence"]
            lines.append("%s｜%s｜证据:%s@%s" % (
                fact["label"], fact["statement"],
                ev["source"], ev["ref"]))
        answer = "\n".join(lines)
        digest = hashlib.sha256(answer.encode()).hexdigest()
        return {
            "status": RECORDED,
            "source": "ext_entities",
            "tenant": tenant,
            "question": question,
            "service": service,
            "scope": scope,
            "answer": answer,
            "facts": ordered,
            "evidence": [fact["evidence"] for fact in ordered],
            "count": len(ordered),
            "answer_digest": digest,
            "as_of": self.clock(),
            "mode": "retrieve_only",
            "follow_up": {
                "description": "只读引用：如需执行任何操作，请走对应模块的显式授权流程",
                "executed": False,
                "external_writes": False,
            },
        }

    def _unknown(self, tenant, question, service, scope):
        return {
            "status": UNKNOWN,
            "source": "missing",
            "tenant": tenant,
            "question": question,
            "service": service,
            "scope": scope,
            "answer": None,
            "facts": [],
            "evidence": [],
            "count": None,
            "answer_digest": None,
            "as_of": self.clock(),
            "mode": "retrieve_only",
            "follow_up": {
                "description": "无证据不作答；不生成新事实、不调用外部模型",
                "executed": False,
                "external_writes": False,
            },
        }

    def _sources(self, tenant):
        counts = {kind: len(self._rows(tenant, kind)) for kind in _SOURCES}
        have = sum(counts.values())
        knowledge = getattr(self.pilot, "knowledge", None)
        if knowledge is not None:
            try:
                summary = knowledge.handle("POST", "knowledge_sources",
                                           tenant, "assistant", {})
                counts["knowledge"] = summary.get("runbooks", 0) + summary.get("postmortems", 0)
                have += counts["knowledge"]
            except Exception:
                counts["knowledge"] = 0
        return {
            "status": RECORDED if have else UNKNOWN,
            "source": "ext_entities" if have else "missing",
            "tenant": tenant,
            "sources": counts,
            "as_of": self.clock(),
        }

    # ---------- 分派 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise AssistantError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise AssistantError("unknown_action", "未知助手动作", 404)
        if action in WRITE_ACTIONS:
            raise AssistantError("forbidden", "助手不提供任何写操作", 403)
        # 会话 tenant 权威：载荷里的 tenant/user 伪造字段一律忽略。
        payload["tenant"] = tenant
        self._permission(user)
        if action == "assistant_ask":
            return self._ask(tenant, payload)
        if action == "assistant_sources":
            return self._sources(tenant)
        raise AssistantError("unknown_action", "未知助手动作", 404)
