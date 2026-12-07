"""Stage 34 — 知识库与 Runbook 智能推荐。

设计约束（全部可追溯，不臆造事实）：
  * 推荐只从已登记 runbook（阶段19，Pilot.runbooks）与历史复盘
    （阶段15，pilot_postmortem ext_entities）检索；引用优先，不生成新事实。
  * 相似度算法确定性、可复算、可解释：服务匹配 + 中文/英文词元匹配，
    固定权重，排序 tie-break 用 (kind, id)；禁用随机 / 睡眠 / 外部模型。
  * 无匹配返回空列表 + status="unknown"；缺数据 None/空，不给出零分臆造。
  * 推荐只引用不执行：后续动作仅给出阶段19 dry_run 的 API 引用提示，
    不自动执行、不产生外部副作用。
  * 每条推荐带可追溯 evidence（runbook id/version/fingerprint 或
    复盘 id/tenant）+ similarity breakdown。
  * 跨租户隔离：以会话 tenant 为准，忽略载荷中的 tenant 伪造字段。
  * 每次写入：request_id 幂等 + expected_version CAS + 历史 + actor + ts；
    iam 为 None 时 fail-closed 403。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading

# 相似度权重（固定、可复算、可解释）：服务匹配 + 词元匹配，上限各 1。
SERVICE_WEIGHT = 0.4
TERM_WEIGHT = 0.6
SIMILARITY_CRITERIA = {
    "service_weight": SERVICE_WEIGHT,
    "term_weight": TERM_WEIGHT,
    "formula": "total=service*0.4 + term*0.6; term=matched/min(len(query_terms),len(source_terms))",
    "tie_break": ["similarity.total DESC", "evidence.kind ASC", "evidence.id ASC"],
    "deterministic": True,
    "external_model": False,
}

UNKNOWN = "unknown"
MISSING = "missing"
K_POSTMORTEM = "postmortem"
K_FEEDBACK = "knowledge_feedback"

WRITE_ACTIONS = ("knowledge_feedback",)
READ_ACTIONS = ("knowledge_recommend", "knowledge_sources")
ACTIONS = WRITE_ACTIONS + READ_ACTIONS

_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")
_RUNBOOK_ID = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
# 中文词按单字/二字组切分，英文/数字按词切分；长度下限过滤噪声。
_TOKEN = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,4}")


class KnowledgeError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise KnowledgeError("invalid_" + field, "%s 必须为 1–80 个字母、数字或 ._:-" % field)
    return value


def _term_id(value, field):
    if not isinstance(value, str) or not _RUNBOOK_ID.fullmatch(value):
        raise KnowledgeError("invalid_" + field, "%s 不合法" % field)
    return value


def _text(value, limit=240):
    if value is None:
        return None
    if not isinstance(value, str):
        raise KnowledgeError("invalid_text", "文本必须为字符串")
    return value.strip()[:limit] or None


def _tokens(text):
    """确定性词元化：英文词 + 中文 2/3/4 字滑窗。"""
    if not isinstance(text, str):
        return frozenset()
    tokens = set()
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


def _fingerprint(action, tenant, payload):
    body = {k: v for k, v in payload.items()
            if k not in ("expected_version", "request_id")}
    raw = json.dumps({"action": action, "tenant": tenant, "body": body},
                     sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


class KnowledgeService:
    """知识库推荐服务：仅检索已登记来源，引用优先。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock
        self.lock = threading.RLock()

    # ---------- 内部 ----------
    def _get(self, tenant, kind, external):
        row = self.pilot.get(tenant, kind, external)
        if row and row.get("tenant") != tenant:
            return None
        return row

    def _rows(self, tenant, kind):
        return [row for row in self.pilot.rows(tenant, kind)
                if row.get("tenant") == tenant]

    def _permission(self, user, action):
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise KnowledgeError("permission_denied", "权限系统不可用", 403)
        perms = iam.perms_of(user)
        needed = "sre_source:configure" if action in WRITE_ACTIONS else "sre_health:read"
        if action in WRITE_ACTIONS:
            if "*" not in perms and needed not in perms:
                raise KnowledgeError("permission_denied", "无知识库写入权限", 403)
        else:
            # viewer 持 sre:*，但 IAM 前缀匹配不覆盖 sre_health:read；显式放行。
            if "*" not in perms and needed not in perms and "sre:*" not in perms \
                    and "sre:read" not in perms:
                raise KnowledgeError("permission_denied", "无知识库读取权限", 403)

    # ---------- 来源检索 ----------
    def _runbook_sources(self, tenant):
        books = getattr(self.pilot, "runbooks", None)
        if books is None:
            return []
        try:
            rows = books.list(tenant)
        except Exception:
            return []
        out = []
        for book in rows:
            text_parts = [book.get("id") or "", book.get("name") or "",
                          book.get("description") or ""]
            for step in book.get("steps") or []:
                if isinstance(step, dict):
                    text_parts.append(step.get("description") or "")
            out.append({
                "evidence": {
                    "kind": "runbook", "id": book["id"],
                    "version": book["version"],
                    "fingerprint": book.get("fingerprint"),
                    "tenant": tenant,
                    "reference": "runbook:%s@%s" % (book["id"], book["version"]),
                },
                "service": next((t for t in book.get("allowed_targets") or []
                                 if isinstance(t, str)), None),
                "terms": _tokens(" ".join(text_parts)),
                "title": book.get("name") or book["id"],
                "detail": book.get("description") or None,
            })
        return out

    def _postmortem_sources(self, tenant):
        out = []
        for row in self._rows(tenant, K_POSTMORTEM):
            fields = row.get("fields") or {}
            phrases = []
            for key in ("root_cause", "impact", "improvement", "recovery"):
                value = fields.get(key)
                if isinstance(value, dict) and value.get("status") == "recorded":
                    phrases.append(value.get("value") or "")
            service = row.get("service")
            out.append({
                "evidence": {
                    "kind": "postmortem", "id": row.get("ref") or row.get("id"),
                    "tenant": tenant, "version": row.get("version"),
                    "reference": "postmortem:%s" % (row.get("ref") or row.get("id")),
                },
                "service": service if isinstance(service, str) else None,
                "terms": _tokens(" ".join(phrases)),
                "title": (row.get("name") or
                          (fields.get("impact") or {}).get("value") or
                          row.get("incident_ref") or row.get("ref") or "复盘"),
                "detail": (fields.get("root_cause") or {}).get("value"),
            })
        return out

    # ---------- 相似度 ----------
    @staticmethod
    def _score(query_terms, query_service, source):
        service = 1.0 if (query_service and source["service"] == query_service) else 0.0
        source_terms = source["terms"]
        matched = sorted(query_terms & source_terms)
        denom = min(len(query_terms), len(source_terms))
        term = len(matched) / denom if denom else 0.0
        term = round(term, 6)
        total = round(service * SERVICE_WEIGHT + term * TERM_WEIGHT, 6)
        return {"total": total, "service": service, "term": term,
                "matched_terms": matched}, total

    def _recommend(self, tenant, payload):
        query_service = _text(payload.get("service"), 80)
        reason = _text(payload.get("reason"), 240) or ""
        query_terms = _tokens(reason)
        limit = payload.get("limit", 10)
        if limit in (None, ""):
            limit = 10
        if isinstance(limit, str):
            try:
                limit = int(limit)
            except ValueError:
                raise KnowledgeError("invalid_limit", "limit 必须在 1–50 区间")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise KnowledgeError("invalid_limit", "limit 必须在 1–50 区间")

        sources = self._runbook_sources(tenant) + self._postmortem_sources(tenant)
        scored = []
        for source in sources:
            breakdown, total = self._score(query_terms, query_service, source)
            if total <= 0:
                continue
            evidence = dict(source["evidence"])
            rec = {
                "type": evidence["kind"],
                "title": source["title"],
                "detail": source["detail"],
                "service": source["service"],
                "evidence": evidence,
                "similarity": breakdown,
                "reference_only": True,
                "executed": False,
                "follow_up": None,
            }
            if evidence["kind"] == "runbook":
                rec["follow_up"] = {
                    "action": "runbook_dry_run",
                    "book": evidence["id"],
                    "version": evidence["version"],
                    "api": "/api/ext/sre/pilot/runbook_dry_run",
                    "execution_mode": "dry_run",
                    "external_writes": False,
                    "executed": False,
                }
            scored.append((rec, total))

        scored.sort(key=lambda pair: (-pair[1], pair[0]["evidence"]["kind"],
                                      pair[0]["evidence"]["id"]))
        recommendations = [rec for rec, _ in scored[:limit]]
        result = {
            "status": "recorded" if recommendations else UNKNOWN,
            "source": "ext_entities" if recommendations else MISSING,
            "tenant": tenant,
            "service": query_service,
            "reason": reason or None,
            "criteria": SIMILARITY_CRITERIA,
            "recommendations": recommendations,
            "top_score": recommendations[0]["similarity"]["total"]
                         if recommendations else None,
            "count": len(recommendations),
            "as_of": self.clock(),
        }
        return result

    def _sources(self, tenant):
        books = self._runbook_sources(tenant)
        posts = self._postmortem_sources(tenant)
        return {
            "status": "recorded" if (books or posts) else UNKNOWN,
            "source": "ext_entities" if (books or posts) else MISSING,
            "tenant": tenant,
            "runbooks": len(books),
            "postmortems": len(posts),
            "as_of": self.clock(),
        }

    # ---------- 反馈写入 ----------
    def _feedback(self, tenant, payload, user):
        ref = _ident(payload.get("ref"), "ref")
        useful = payload.get("useful")
        if not isinstance(useful, bool):
            raise KnowledgeError("invalid_useful", "useful 必须为布尔值")
        request_id = _ident(payload.get("request_id"), "request_id")
        external = tenant + ":" + ref
        now = self.clock()
        with self.lock:
            previous = self._get(tenant, K_FEEDBACK, external)
            replay_request = payload.get("request_id")
            if previous and previous.get("request_id") == replay_request:
                if previous.get("request_fingerprint") != _fingerprint(
                        "knowledge_feedback", tenant, payload):
                    raise KnowledgeError("idempotency_conflict", "相同 request_id 的请求内容不同", 409)
                return previous
            version = int(previous.get("version") or 0) + 1 if previous else 1
            expected = payload.get("expected_version")
            if expected is not None and previous and int(expected) != int(previous.get("version", 1)):
                raise KnowledgeError("version_conflict", "记录已更新，请刷新后重试", 409,
                                     {"current_version": previous.get("version", 1)})
            history = list((previous or {}).get("history") or [])
            history.append({"action": "knowledge_feedback", "ts": now,
                            "actor": user, "details": {"version": version}})
            record = dict(previous or {})
            record.update({"ref": ref, "useful": useful, "version": version,
                           "actor": user, "ts": now, "request_id": request_id,
                           "request_fingerprint": _fingerprint(
                               "knowledge_feedback", tenant, payload),
                           "history": history, "code": ref})
            with self.platform.repo.transaction():
                self.pilot.put(tenant, K_FEEDBACK, external, record, user)
                iam = getattr(self.platform, "iam", None)
                if iam and hasattr(iam, "audit"):
                    iam.audit(user, "knowledge_feedback", "", tenant=tenant,
                              module="sre_knowledge", target=external)
            return self._get(tenant, K_FEEDBACK, external) or record

    # ---------- 分派 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise KnowledgeError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise KnowledgeError("unknown_action", "未知动作", 404)
        # 会话 tenant 权威：忽略载荷中的 tenant 伪造字段。
        payload["tenant"] = tenant
        # 写动作以会话 user 覆盖载荷身份，不采信伪造 user。
        if action in WRITE_ACTIONS:
            payload["user"] = user
        self._permission(user, action)
        if action == "knowledge_recommend":
            return self._recommend(tenant, payload)
        if action == "knowledge_sources":
            return self._sources(tenant)
        if action == "knowledge_feedback":
            return self._feedback(tenant, payload, user)
        raise KnowledgeError("unknown_action", "未知动作", 404)
