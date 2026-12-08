"""阶段33：变更风险智能评分（只评估、不执行）。

设计约束（与证据一致，不臆造）：
  * 四个评分因子全部回源既有实体记录（目录服务拓扑、阶段17 ci_delivery、
    阶段15 remediation_action、阶段24 report_snapshot），经 Pilot.rows 按租户读取。
  * 缺因子一律 status="unknown"、value=None，且**不计入**评分（不按 0 处理）；
    全部缺因子时 score=None / status="unknown"。
  * 评分是确定性纯计算：无随机、无 sleep、无 DB 写、无网络/生产 I/O。
  * 评分不是准入结论：准入仍由阶段16 release gate 决定，结果中显式给出
    action="analysis_only" 与 admission_gate="stage16_release_gate"。
  * 跨租户隔离：所有读取都带 session tenant；载荷中的 tenant/user 身份不采信。
"""
from __future__ import annotations

import re

from service.sre_pilot import delivery_metrics

UNKNOWN = "unknown"
OK = "ok"
MISSING = "missing"
DAY = 86400.0
SCORE_VERSION = "1"
METHOD = "weighted_sum_v1"
ADMISSION_GATE = "stage16_release_gate"

# 因子定义：权重是评分口径的一部分，与归一化规则一同由 risk_explain 输出。
FACTORS = (
    {"key": "dependency_topology", "label": "依赖拓扑", "weight": 0.25,
     "source": "pilot_service", "normalization": "min(1, 直接依赖数 / 10)"},
    {"key": "delivery_failure_rate", "label": "历史交付失败率", "weight": 0.35,
     "source": "pilot_ci_delivery", "normalization": "阶段17 change_failure_rate / 100"},
    {"key": "pending_remediation", "label": "待整改项", "weight": 0.25,
     "source": "pilot_remediation_action", "normalization": "min(1, 未完成整改数 / 5)"},
    {"key": "snapshot_evidence", "label": "快照证据", "weight": 0.15,
     "source": "pilot_report_snapshot",
     "normalization": "有 digest 快照=0.0；仅有无 digest 快照=0.5；无快照=unknown"},
)
WEIGHTS = {f["key"]: f["weight"] for f in FACTORS}
BY_KEY = {f["key"]: f for f in FACTORS}
_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")

LIMITATIONS = [
    "评分仅评估不执行：不触发发布、不修改任何实体、不代替阶段16 release gate 准入结论",
    "四个因子只读取本地 SQLite 夹具中的既有记录；记录本身缺失或口径不符时标 unknown，不按 0 计",
    "评分是确定性加权口径，不是模型预测或真实生产风险测量；同输入同分数",
    "快照证据与健康/完整性证据的真实性由上游负责，本模块只引用其记录 id 与 digest",
]


class ChangeRiskError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise ChangeRiskError("invalid_" + field,
                              "%s 必须为 1–80 个字母、数字或 ._:-" % field)
    return value


def _days(payload):
    raw = payload.get("days", 30)
    if raw == "":  # ext.api_get 对未提供的 GET 参数填默认空串
        raw = 30
    if isinstance(raw, str):
        # GET 查询串参数均为字符串；只接受纯数字字符串，避免 "30abc" 被静默放行。
        if not re.fullmatch(r"\d+(?:\.\d+)?", raw):
            raise ChangeRiskError("invalid_days", "days 必须在 (0, 366] 区间")
        raw = float(raw)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 < raw <= 366:
        raise ChangeRiskError("invalid_days", "days 必须在 (0, 366] 区间")
    return float(raw)


def _limit(payload):
    raw = payload.get("limit", 50)
    if raw == "":
        raw = 50
    if isinstance(raw, str):
        if not re.fullmatch(r"\d+", raw):
            raise ChangeRiskError("invalid_limit", "limit 必须为 1–200 的整数")
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= 200:
        raise ChangeRiskError("invalid_limit", "limit 必须为 1–200 的整数")
    return raw


def _factor(key, value, status, evidence, method, risk=None, note=None):
    spec = BY_KEY[key]
    out = {
        "key": key,
        "label": spec["label"],
        "value": value,
        "status": status,
        "source": spec["source"] if status == OK else MISSING,
        "source_kind": spec["source"],
        "weight": spec["weight"],
        "normalization": spec["normalization"],
        "evidence": sorted(evidence, key=lambda e: str(e.get("ref", ""))),
        "method": method,
        "risk": risk,
    }
    if note:
        out["note"] = note
    if status != OK:
        out["note"] = note or "缺少可追溯记录，因子不计入评分（不按 0 处理）"
    return out


def _unknown_factor(key, note=None):
    return _factor(key, None, UNKNOWN, [], "no_record", None, note)


def _grade(score):
    if score is None:
        return UNKNOWN
    if score < 34:
        return "low"
    if score < 67:
        return "medium"
    return "high"


class ChangeRiskService:
    """发布前风险评分：四个因子全部回源既有记录，纯评估、无副作用。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or pilot.platform
        self.clock = clock or pilot.clock

    # ---------- 因子采集（只读） ----------
    def _topology(self, tenant, service):
        rows = self.pilot.rows(tenant, "service")
        matches = [r for r in rows if r.get("code") == service]
        matches.sort(key=lambda r: str(r.get("id", "")))
        if not matches:
            return _unknown_factor("dependency_topology",
                                   "pilot_service 无该服务目录记录")
        deps = matches[0].get("dependencies") or []
        if not isinstance(deps, list):
            deps = []
        count = len(deps)
        return _factor(
            "dependency_topology", {"dependency_count": count}, OK,
            [{"ref": r.get("id"), "code": r.get("code"),
              "catalog_revision": r.get("catalog_revision")} for r in matches[:20]],
            "pilot.rows(tenant,'service').dependencies",
            min(1.0, count / 10.0),
        )

    def _delivery(self, tenant, service, now, days):
        rows = self.pilot.rows(tenant, "ci_delivery", service,
                               since=now - days * DAY, until=now + 1)
        deployments = [r for r in rows if r.get("event_type") == "deployment"]
        if not deployments:
            return _unknown_factor("delivery_failure_rate",
                                   "窗口内无 pilot_ci_delivery 部署事件")
        metrics = delivery_metrics(deployments, days)
        rate = metrics.get("change_failure_rate")
        if rate is None:
            return _unknown_factor("delivery_failure_rate",
                                   "阶段17 口径无法计算失败率")
        return _factor(
            "delivery_failure_rate",
            {"change_failure_rate": round(float(rate), 6),
             "deployments": metrics["deployments"], "failed": metrics["failed"]},
            OK,
            [{"ref": r.get("id"), "fingerprint": r.get("fingerprint"),
              "event_id": r.get("event_id"), "failed": r.get("failed")}
             for r in deployments[:20]],
            "stage17_delivery.delivery_metrics.change_failure_rate",
            min(1.0, max(0.0, float(rate) / 100.0)),
        )

    def _remediation(self, tenant):
        rows = self.pilot.rows(tenant, "remediation_action")
        if not rows:
            return _unknown_factor("pending_remediation",
                                   "无 pilot_remediation_action 记录")
        pending = [r for r in rows if r.get("status") != "done"]
        return _factor(
            "pending_remediation",
            {"pending": len(pending), "total": len(rows)}, OK,
            [{"ref": r.get("id"), "action_id": r.get("action_id"),
              "status": r.get("status", UNKNOWN)} for r in pending[:20]],
            "pilot.rows(tenant,'remediation_action').status!=done",
            min(1.0, len(pending) / 5.0),
        )

    def _snapshots(self, tenant):
        rows = self.pilot.rows(tenant, "report_snapshot")
        if not rows:
            return _unknown_factor("snapshot_evidence",
                                   "无 pilot_report_snapshot 记录")
        digested = [r for r in rows if r.get("digest")]
        risk = 0.0 if digested else 0.5
        return _factor(
            "snapshot_evidence",
            {"snapshots": len(rows), "with_digest": len(digested)}, OK,
            [{"ref": r.get("id"), "snapshot_id": r.get("snapshot_id"),
              "digest": r.get("digest")} for r in rows[:20]],
            "pilot.rows(tenant,'report_snapshot').digest",
            risk,
        )

    # ---------- 评分（纯计算） ----------
    def evaluate(self, tenant, service, payload, now):
        days = _days(payload)
        factors = [
            self._topology(tenant, service),
            self._delivery(tenant, service, now, days),
            self._remediation(tenant),
            self._snapshots(tenant),
        ]
        available = [f for f in factors if f["status"] == OK]
        if not available:
            score, status = None, UNKNOWN
            included, excluded = [], [f["key"] for f in factors]
        else:
            total_weight = sum(WEIGHTS[f["key"]] for f in available)
            weighted = sum(WEIGHTS[f["key"]] * f["risk"] for f in available)
            score = int(round(100.0 * weighted / total_weight))
            status = "scored"
            included = [f["key"] for f in available]
            excluded = [f["key"] for f in factors if f["status"] != OK]
        return {
            "status": status,
            "service": service,
            "score": score,
            "grade": _grade(score),
            "method": METHOD,
            "version": SCORE_VERSION,
            "action": "analysis_only",
            "admission_gate": ADMISSION_GATE,
            "admission_decision": None,
            "note": "评分只评估不执行；准入结论仍由阶段16 release gate 决定",
            "window_days": days,
            "factors": factors,
            "included_factors": included,
            "excluded_factors": excluded,
            "limitations": LIMITATIONS,
            "ts": now,
        }

    def risk_score(self, tenant, payload, now, user=None):
        service = _ident(payload.get("service"), "service")
        result = self.evaluate(tenant, service, payload, now)
        result["actor"] = payload.get("user")
        return result

    def risk_explain(self, tenant, payload, now):
        service = _ident(payload.get("service"), "service")
        result = self.evaluate(tenant, service, payload, now)
        return {
            "status": "ok",
            "service": service,
            "formula": {
                "method": METHOD,
                "version": SCORE_VERSION,
                "score": "round(100 * Σ(weight_i * risk_i) / Σ(weight_i))，仅对 status=ok 的因子求和",
                "missing_policy": "status=unknown 的因子 value=None 且不计入分子/分母，不按 0 处理",
                "no_factor_policy": "全部因子 unknown 时 score=None / status=unknown",
                "factors": [
                    {"key": f["key"], "label": f["label"], "weight": f["weight"],
                     "normalization": f["normalization"], "source": f["source"]}
                    for f in FACTORS
                ],
            },
            "factors": result["factors"],
            "included_factors": result["included_factors"],
            "excluded_factors": result["excluded_factors"],
            "score": result["score"],
            "admission_gate": ADMISSION_GATE,
            "admission_decision": None,
            "note": result["note"],
            "limitations": LIMITATIONS,
            "ts": now,
        }

    def risk_report(self, tenant, payload, now):
        limit = _limit(payload)
        rows = self.pilot.rows(tenant, "service")
        services = sorted({r.get("code") for r in rows
                           if isinstance(r.get("code"), str) and _IDENT.fullmatch(r["code"])})
        wanted = payload.get("service")
        if wanted not in (None, ""):  # ext.api_get 对未提供的 GET 参数填默认空串
            service = _ident(wanted, "service")
            services = [service] if service in services else []
        items = [self.evaluate(tenant, service, payload, now)
                 for service in services[:limit]]
        scored = sum(1 for item in items if item["status"] == "scored")
        return {
            "status": "ok",
            "tenant": tenant,
            "service_count": len(services),
            "counts": {"scored": scored, "unknown": len(items) - scored},
            "items": [{"service": item["service"], "score": item["score"],
                       "grade": item["grade"], "status": item["status"],
                       "included_factors": item["included_factors"],
                       "excluded_factors": item["excluded_factors"]}
                      for item in items],
            "admission_gate": ADMISSION_GATE,
            "admission_decision": None,
            "limitations": LIMITATIONS,
            "ts": now,
        }

    # ---------- 分发 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise ChangeRiskError("invalid_method", "不支持的 HTTP 方法")
        if action not in ("risk_score", "risk_explain", "risk_report"):
            raise ChangeRiskError("unknown_action", "未知风险评分动作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise ChangeRiskError("permission_denied", "缺少 IAM，拒绝风险评分请求", 403)
        if action == "risk_score":
            if method != "POST":
                raise ChangeRiskError("invalid_method", "risk_score 需要 POST")
            if not iam.check(user, "sre_source:configure"):
                raise ChangeRiskError("permission_denied", "无风险评分评估权限", 403)
            payload["user"] = user  # 载荷身份不采信，服务端会话身份覆盖
        else:
            if method != "GET":
                raise ChangeRiskError("invalid_method", action + " 需要 GET")
            # sre:* 是只读访客实际持有的宽泛 SRE 通配；IAM 前缀规则下它不匹配
            # sre_health:read，因此显式放行。
            if not (iam.check(user, "sre_health:read") or iam.check(user, "sre:*")):
                raise ChangeRiskError("permission_denied", "无风险评分读取权限", 403)
        when = self.clock() if now is None else now
        if action == "risk_score":
            return self.risk_score(tenant, payload, when, user=user)
        if action == "risk_explain":
            return self.risk_explain(tenant, payload, when)
        return self.risk_report(tenant, payload, when)


# 供测试与未来中心化接线使用的稳定动作清单（本模块不改共享文件）。
ACTIONS = ("risk_score", "risk_explain", "risk_report")
WRITE_ACTIONS = ("risk_score",)
READ_ACTIONS = ("risk_explain", "risk_report")
