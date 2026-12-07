"""阶段24：SRE 周期报告、历史快照、可追溯导出与导出权限。

设计要点：
- 所有持久化通过 pilot.get/put/rows -> ext_entities（kind "pilot_report_snapshot"），
  不新建表、不在构造函数里做任何外部 I/O。
- 历史月份绝不补造：目标月无记录时所有指标 value=None、status=empty/unknown。
- 快照冻结：规范化（canonical）字节 + sha256 digest；导出复用同一份字节，
  因此同一快照任意次导出都是逐字节一致且 digest 相同。
- 导出前对整个载荷递归脱敏；敏感键 / Bearer / srec. / eyJ(JWT) 一律替换为 "[已脱敏]"。
- 每个指标都带 evidence（ref 引用）与统计口径（denominator/denominator_value/
  denominator_window/window），可追踪。
"""
from __future__ import annotations

import base64
import contextlib
import datetime as _dt
import hashlib
import json
import re
import threading

from service.sre_catalog import CatalogError

DAY = 86400.0
WEEK = 7 * DAY

_KIND_SNAPSHOT = "report_snapshot"          # 落库为 pilot_report_snapshot
_EXPORT_PERM = "sre_report:export"
_DIGEST_ALG = "sha256"
_REDACTED = "[已脱敏]"
_VOLATILE = ("generated_at", "sha256", "digest", "digest_valid", "canonical_base64")

SENSITIVE_KEYS = re.compile(
    r"(password|passwd|secret|token|credential|api[_-]?key|authorization|"
    r"cookie|private[_-]?key|access[_-]?key|signature|bearer|srec)",
    re.I,
)
SENSITIVE_VALUE = re.compile(r"(?:Bearer\s+|srec\.|eyJ[A-Za-z0-9_-]{10,})", re.I)
SENSITIVE_PARAM = re.compile(
    r"(?i)(password|passwd|secret|token|credential|api[_-]?key|access[_-]?key|signature)=[^&\s]+"
)


class ReportError(CatalogError):
    """与 DeliveryError 同形状的领域异常。

    继承 CatalogError（它本身是 ValueError 子类），使现有 HTTP 分发器能按
    exc.status / exc.code / exc.details 正确回传 403/404/409 等状态码。
    """

    def __init__(self, code, message, status=400, details=None):
        super().__init__(code, message, status, details)


def _redact_string(value):
    if SENSITIVE_VALUE.search(value):
        return _REDACTED
    return SENSITIVE_PARAM.sub(
        lambda m: m.group(0).split("=", 1)[0] + "=" + _REDACTED, value
    )


def redact(value, depth=0):
    """递归脱敏整个载荷；与 sre_diagnostics.redact() 同源口径。"""
    if depth > 24:
        return _REDACTED
    if isinstance(value, dict):
        return {
            k: _REDACTED if SENSITIVE_KEYS.search(str(k)) else redact(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v, depth + 1) for v in value]
    if isinstance(value, str):
        return _redact_string(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return _REDACTED


def _canonical_bytes(payload):
    """稳定序列化：排序键、无空格、UTF-8、无 volatile 字段。"""
    clean = {k: v for k, v in payload.items() if k not in _VOLATILE}
    return json.dumps(
        clean, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _month_window(year, month):
    start = _dt.datetime(year, month, 1, tzinfo=_dt.timezone.utc).timestamp()
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    end = _dt.datetime(ny, nm, 1, tzinfo=_dt.timezone.utc).timestamp()
    return {
        "start": start,
        "end": end,
        "label": "%04d-%02d" % (year, month),
        "year": year,
        "month": month,
    }


def _in_window(row, window):
    ts = row.get("created")
    if ts is None:
        return False
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return False
    return window["start"] <= ts < window["end"]


def _evidence(row, kind):
    """证据引用：ref 优先，回退 code/id；附带记录快照供导出脱敏校验。"""
    ref = row.get("ref") or row.get("code") or row.get("id") or ""
    record = {
        k: v
        for k, v in row.items()
        if k not in ("tenant", "kind") and not k.startswith("_")
    }
    return {"ref": ref, "source_kind": kind, "record": record}


def _metric(window, source_kind, value=None, status="unknown", source=None,
            denominator=None, denominator_value=None, details=None, evidence=None):
    return {
        "value": value,
        "status": status,
        "source": source or source_kind,
        "source_kind": source_kind,
        "window": dict(window),
        "denominator": denominator,
        "denominator_value": denominator_value,
        "denominator_window": dict(window),
        "details": details or {},
        "evidence": evidence or [],
    }


def _missing_metric(window, source_kind):
    return _metric(
        window, source_kind, value=None, status="unknown", source="missing",
        denominator="无源记录，不产出数值",
    )


class ReportService:
    """SRE 报告服务；所有读写入口经 handle()。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or getattr(pilot, "platform", None)
        self.clock = clock or getattr(pilot, "clock", None) or (lambda: 0.0)
        self.lock = threading.RLock()

    # ---------- 通用工具 ----------

    def _now(self):
        return float(self.clock())

    def _audit(self, user, action, tenant, target, detail=""):
        iam = getattr(self.platform, "iam", None) if self.platform else None
        if iam and hasattr(iam, "audit"):
            iam.audit(
                user, action, detail, tenant=tenant, module="sre_report", target=target
            )

    def _fingerprint(self, action, tenant, payload):
        body = {
            k: v
            for k, v in payload.items()
            if k not in ("expected_version", "request_id")
        }
        raw = json.dumps(
            {"action": action, "tenant": tenant, "body": body},
            sort_keys=True, ensure_ascii=False, default=str,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _replay(self, row, payload, action, tenant):
        rid = payload.get("request_id")
        if not row or not rid or row.get("request_id") != rid:
            return None
        actual = self._fingerprint(action, tenant, payload)
        expected = row.get("request_fingerprint")
        if expected is not None and expected != actual:
            raise ReportError(
                "idempotency_conflict",
                "相同 request_id 的载荷与首次请求不一致",
                409, {"expected_fingerprint": expected},
            )
        return row

    def _cas(self, row, payload):
        if "expected_version" not in payload:
            return
        current = (row or {}).get("version", 0)
        if payload["expected_version"] != current:
            raise ReportError(
                "version_conflict", "记录已更新，请刷新后重试", 409,
                {"current_version": current},
            )

    def _history(self, row, action, now, actor, details=None):
        entries = list((row or {}).get("history") or [])
        entries.append({
            "action": action, "ts": now, "actor": actor, "details": details or {},
        })
        return entries

    def _ensure_tenant(self, row, tenant, code="not_found"):
        if row is None:
            raise ReportError(code, "对象不存在", 404)
        if row.get("tenant") != tenant:
            raise ReportError(code, "对象不存在", 404)
        return row

    def _rows(self, tenant, kind):
        return self.pilot.rows(tenant, kind) or []

    @contextlib.contextmanager
    def _write_tx(self):
        repo = getattr(self.platform, "repo", None) if self.platform else None
        if repo is not None and hasattr(repo, "transaction"):
            with repo.transaction():
                yield
        else:
            yield

    # ---------- 报告生成 ----------

    def _parse_period(self, payload):
        year = payload.get("year")
        month = payload.get("month")
        period = payload.get("period")
        if (year is None or month is None) and isinstance(period, str):
            m = re.match(r"^(\d{4})-(\d{2})$", period.strip())
            if m:
                year, month = int(m.group(1)), int(m.group(2))
        try:
            year, month = int(year), int(month)
        except (TypeError, ValueError):
            raise ReportError("bad_period", "period 必须为 year/month 或 YYYY-MM", 400)
        if year < 1900 or year > 2200 or month < 1 or month > 12:
            raise ReportError("bad_period", "year/month 超出有效范围", 400)
        return year, month

    def _build_report(self, tenant, year, month, service=None):
        window = _month_window(year, month)
        service_filter = service or None
        label = window["label"]

        def pick(kind, include_actions=False):
            rows = []
            for row in self._rows(tenant, kind):
                if not _in_window(row, window):
                    continue
                if service_filter and row.get("service") not in (None, service_filter):
                    continue
                rows.append(row)
            return rows

        incidents = pick("incident")
        slo_policies = pick("pilot_slo_policy")
        deliveries = pick("pilot_ci_delivery")
        remediation_rows = pick("pilot_remediation_action")
        toil_entries = pick("pilot_toil_entry")
        toil_automations = pick("pilot_toil_automation")

        # 事件内的整改动作也计入整改口径（阶段15/17 的真实落库位置）。
        inner_actions = []
        for inc in incidents:
            for act in inc.get("actions") or []:
                if isinstance(act, dict):
                    inner_actions.append(act)

        total_records = sum(len(x) for x in (
            incidents, slo_policies, deliveries, remediation_rows,
            toil_entries, toil_automations,
        ))

        metrics = {}

        # 事件：按 state / severity 分组。
        if incidents:
            by_state, by_severity = {}, {}
            for row in incidents:
                by_state[row.get("state") or "unknown"] = by_state.get(
                    row.get("state") or "unknown", 0) + 1
                by_severity[row.get("severity") or "unknown"] = by_severity.get(
                    row.get("severity") or "unknown", 0) + 1
            metrics["incidents"] = _metric(
                window, "incident", value=len(incidents), status="ok",
                denominator="目标月内 incident 记录条数",
                denominator_value=len(incidents),
                details={"by_state": by_state, "by_severity": by_severity},
                evidence=[_evidence(r, "incident") for r in incidents],
            )
        else:
            metrics["incidents"] = _missing_metric(window, "incident")

        # SLO / 预算：只统计真实存在的策略记录，不推算达标率。
        if slo_policies:
            targets = [p.get("target") for p in slo_policies if p.get("target") is not None]
            metrics["slo_budget"] = _metric(
                window, "pilot_slo_policy", value=len(slo_policies), status="ok",
                denominator="目标月内 SLO 策略条数（非达标率）",
                denominator_value=len(slo_policies),
                details={"targets": targets},
                evidence=[_evidence(r, "pilot_slo_policy") for r in slo_policies],
            )
        else:
            metrics["slo_budget"] = _missing_metric(window, "pilot_slo_policy")

        # 交付：部署次数与变更失败率，显式记录分母。
        if deliveries:
            deployments = len(deliveries)
            failed = sum(
                1 for r in deliveries
                if str(r.get("status") or r.get("result") or "").lower()
                in ("failed", "failure", "error")
            )
            rate = (failed / deployments) if deployments else None
            metrics["delivery"] = _metric(
                window, "pilot_ci_delivery", value=rate, status="ok",
                denominator="变更失败数 / 部署次数（目标月内 ci_event）",
                denominator_value=deployments,
                details={"deployments": deployments, "failed": failed},
                evidence=[_evidence(r, "pilot_ci_delivery") for r in deliveries],
            )
        else:
            metrics["delivery"] = _missing_metric(window, "pilot_ci_delivery")

        # 整改：done / overdue，分母为该月整改动作总数。
        all_actions = remediation_rows + inner_actions
        if all_actions:
            now = self._now()
            done = sum(1 for a in all_actions if a.get("completed_at") is not None)
            overdue = 0
            for a in all_actions:
                if a.get("completed_at") is not None:
                    continue
                due = a.get("due")
                if due is None:
                    continue
                try:
                    if float(due) < now:
                        overdue += 1
                except (TypeError, ValueError):
                    pass
            metrics["remediation"] = _metric(
                window, "pilot_remediation_action", value=done, status="ok",
                denominator="已完成数 / 整改动作总数（目标月内）",
                denominator_value=len(all_actions),
                details={"done": done, "overdue": overdue, "total": len(all_actions)},
                evidence=[_evidence(r, "pilot_remediation_action") for r in remediation_rows],
            )
        else:
            metrics["remediation"] = _missing_metric(window, "pilot_remediation_action")

        # 苦力活：有源则聚合，无源则 unknown。
        toil_rows = toil_entries + toil_automations
        if toil_rows:
            metrics["toil"] = _metric(
                window, "pilot_toil_entry", value=len(toil_rows), status="ok",
                denominator="目标月内 toil 条目 + 自动化条目数",
                denominator_value=len(toil_rows),
                evidence=[_evidence(r, "pilot_toil_entry") for r in toil_rows],
            )
        else:
            metrics["toil"] = _missing_metric(window, "pilot_toil_entry")

        if total_records == 0:
            status = "empty"
            for metric in metrics.values():
                metric["value"] = None
                metric["status"] = "empty"
                metric["source"] = "missing"
        else:
            status = "ok"

        report_id = "report:%s:%s" % (label, service_filter or "all")
        report = {
            "report_id": report_id,
            "tenant": tenant,
            "period": label,
            "year": year,
            "month": month,
            "service": service_filter,
            "window": window,
            "status": status,
            "record_count": total_records,
            "metrics": metrics,
            "generated_at": self._now(),
        }
        return report

    # ---------- 快照 ----------

    def _snapshot_bytes(self, report):
        clean = {k: v for k, v in report.items() if k not in _VOLATILE}
        return _canonical_bytes(redact(clean))

    def _get_snapshot(self, tenant, snapshot_id):
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            raise ReportError("missing_snapshot_id", "snapshot_id 必填", 400)
        row = self.pilot.get(tenant, _KIND_SNAPSHOT, snapshot_id)
        return self._ensure_tenant(row, tenant, "snapshot_not_found")

    # ---------- handle ----------

    def handle(self, method, action, tenant, user, payload, **kwargs):
        if not isinstance(payload, dict):
            raise ReportError("bad_payload", "payload 必须为对象", 400)

        if action == "report_generate":
            report = self._build_report(
                tenant, *self._parse_period(payload), payload.get("service")
            )
            self._audit(user, "report_generate", tenant, report["report_id"])
            return report

        if action == "report_snapshot_save":
            report = payload.get("report")
            if report is None and payload.get("report_id"):
                rid = str(payload["report_id"])
                m = re.match(r"^report:(\d{4})-(\d{2}):(.+)$", rid)
                if not m:
                    raise ReportError("bad_report_id", "无法从 report_id 还原周期", 400)
                report = self._build_report(
                    tenant, int(m.group(1)), int(m.group(2)),
                    None if m.group(3) == "all" else m.group(3),
                )
            if not isinstance(report, dict):
                raise ReportError("missing_report", "report 或 report_id 必填", 400)
            snapshot_id = payload.get("snapshot_id") or "snap:%s:%s" % (
                report.get("report_id", "unknown"),
                self._fingerprint("report_snapshot_save", tenant, payload)[:12],
            )
            canonical = self._snapshot_bytes(report)
            digest = _digest(canonical)
            with self.lock, self._write_tx():
                existing = self.pilot.get(tenant, _KIND_SNAPSHOT, snapshot_id)
                replayed = self._replay(existing, payload, "report_snapshot_save", tenant)
                if replayed:
                    return self._snapshot_view(replayed)
                self._cas(existing, payload)
                now = self._now()
                record = {
                    "snapshot_id": snapshot_id,
                    "report_id": report.get("report_id"),
                    "period": report.get("period"),
                    "report": redact({k: v for k, v in report.items() if k not in _VOLATILE}),
                    "canonical_base64": base64.b64encode(canonical).decode("ascii"),
                    "digest": digest,
                    "digest_algorithm": _DIGEST_ALG,
                    "byte_count": len(canonical),
                    "version": (existing or {}).get("version", 0) + 1,
                    "request_id": payload.get("request_id"),
                    "request_fingerprint": self._fingerprint(
                        "report_snapshot_save", tenant, payload),
                    "history": self._history(
                        existing, "report_snapshot_save", now, user,
                        {"digest": digest},
                    ),
                    "created_at": (existing or {}).get("created_at", now),
                    "updated_at": now,
                    "actor": user,
                }
                self.pilot.put(tenant, _KIND_SNAPSHOT, snapshot_id, record, user)
                self._audit(user, "report_snapshot_save", tenant, snapshot_id)
                return self._snapshot_view(record)

        if action == "report_snapshot_get":
            row = self._get_snapshot(tenant, payload.get("snapshot_id"))
            view = self._snapshot_view(row)
            try:
                stored = base64.b64decode(row.get("canonical_base64") or "")
            except Exception:
                stored = b""
            view["digest_valid"] = bool(stored) and _digest(stored) == row.get("digest")
            self._audit(user, "report_snapshot_get", tenant, row.get("snapshot_id"))
            return view

        if action == "report_export":
            if not self.platform or not getattr(self.platform, "iam", None):
                raise ReportError("permission_denied", "需要 %s 权限" % _EXPORT_PERM, 403)
            iam = self.platform.iam
            if not iam.check(user, _EXPORT_PERM):
                raise ReportError(
                    "permission_denied", "需要 %s 权限" % _EXPORT_PERM, 403,
                    {"permission": _EXPORT_PERM},
                )
            row = self._get_snapshot(tenant, payload.get("snapshot_id"))
            # 对整个载荷再次递归脱敏（幂等），规范化序列化后必须与快照 digest 一致。
            report = redact(row.get("report") or {})
            fresh = _canonical_bytes(report)
            digest = _digest(fresh)
            if digest != row.get("digest"):
                raise ReportError(
                    "digest_mismatch", "快照内容与摘要不一致，拒绝导出", 500,
                    {"expected": row.get("digest"), "actual": digest},
                )
            stored = base64.b64decode(row.get("canonical_base64") or "")
            if fresh != stored:
                # 以冻结字节为准，保证与 digest 逐字节一致。
                fresh = stored
            self._audit(user, "report_export", tenant, row.get("snapshot_id"))
            return {
                "snapshot_id": row.get("snapshot_id"),
                "digest": row.get("digest"),
                "bytes_base64": base64.b64encode(fresh).decode("ascii"),
                "byte_count": len(fresh),
            }

        if action == "report_snapshots_list":
            items = []
            for row in self._rows(tenant, _KIND_SNAPSHOT):
                items.append({
                    "snapshot_id": row.get("snapshot_id"),
                    "report_id": row.get("report_id"),
                    "period": row.get("period"),
                    "digest": row.get("digest"),
                    "digest_algorithm": row.get("digest_algorithm"),
                    "byte_count": row.get("byte_count"),
                    "version": row.get("version"),
                    "created_at": row.get("created_at"),
                    "updated_at": row.get("updated_at"),
                    "actor": row.get("actor"),
                })
            items.sort(key=lambda x: ((x.get("created_at") or 0), x.get("snapshot_id") or ""))
            return {"snapshots": items, "total": len(items)}

        raise ReportError("unknown_action", "未知操作: %s" % action, 400)

    def _snapshot_view(self, row):
        return {
            "snapshot_id": row.get("snapshot_id"),
            "report_id": row.get("report_id"),
            "period": row.get("period"),
            "report": row.get("report"),
            "digest": row.get("digest"),
            "digest_algorithm": row.get("digest_algorithm"),
            "byte_count": row.get("byte_count"),
            "canonical_base64": row.get("canonical_base64"),
            "version": row.get("version"),
            "request_id": row.get("request_id"),
            "history": row.get("history"),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "actor": row.get("actor"),
        }
