"""阶段38：合规与等保审计增强（只复核，不冒称真实等保测评）。

设计约束（与证据一致，不臆造）：
  * 所有事实回源阶段25 Lifecycle 写入的既有记录（audit_event / credential /
    archive / deletion_tombstone / deletion_request），经 Pilot.rows / get 按租户读取；
  * audit_chain 逐条复算 hash 与 prev_hash 链接，定位首个异常序号；
  * 删除不破坏必留证据：受保护类型不得被标记 deleted，删除请求须有墓碑，
    缺少证据一律 unknown / tampered，不伪称 compliant；
  * 凭证轮换只校验审计留痕（旧版本 revoked），不校验上游实际失效（由上游保证）；
  * 归档恢复只读比对清单指纹，不写回实体；
  * 结论：全项 intact/ok 才 compliant；任一 unknown → unknown；任一 tampered →
    non_compliant；compliance_conclusion 仅在证据完整时生成；
  * 确定性纯复核：无随机、无 sleep、无 DB 写、无网络/生产 I/O；
  * 跨租户隔离：所有读取带 session tenant；载荷 tenant/user 身份不采信；
  * 本模块不改共享接线文件；动作清单供 lead 中心化接线使用。
"""
from __future__ import annotations

import hashlib
import json

from service.sre_lifecycle import PROTECTED_KINDS, Lifecycle, _AUDIT_FIELDS, _digest
from service.sre_pilot import identifier, label

UNKNOWN = "unknown"
OK = "ok"
INTACT = "intact"
TAMPERED = "tampered"
NON_COMPLIANT = "non_compliant"
COMPLIANT = "compliant"
WRITE_PERM = "sre_source:configure"
READ_PERM = "sre_health:read"
MODULE = "sre_compliance"

LIMITATIONS = [
    "本模块只复核阶段25留痕，不执行任何真实等保测评或整改，也不写回任何实体",
    "仅覆盖本地 SQLite 夹具中可读取的审计链、删除墓碑、凭证轮换与归档清单记录",
    "凭证旧版本是否在上游真实失效由阶段05/13/25凭证源保证，本模块只校验留痕状态",
    "缺记录、缺字段或口径不符一律 unknown 或 tampered，不按合规推断",
]


class ComplianceError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


class ComplianceService:
    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform
        self.clock = clock if clock is not None else (lambda: __import__("time").time())
        self.lifecycle = Lifecycle(pilot)

    # ---------- 1. 审计哈希链逐条复算 ----------

    def verify_chain(self, tenant, scope):
        """逐条复算 hash 与链接，返回首个异常序号与复算条数。"""
        scope = label(scope or "lifecycle")
        rows = self.pilot.rows(tenant, "audit_event", None)
        events = sorted((r for r in rows if r.get("scope") == scope),
                        key=lambda r: (int(r.get("seq", 0)), r.get("created_at", 0)))
        head = self.pilot.get(tenant, "audit_chain_head", scope)
        expected_prev = "0" * 64
        first_bad = None
        for event in events:
            computed = _digest([event.get(k) for k in _AUDIT_FIELDS])
            if event.get("hash") != computed or event.get("prev_hash") != expected_prev:
                if first_bad is None:
                    first_bad = event.get("seq")
            expected_prev = event.get("hash")
        complete = not first_bad and (
            (head is None and not events) or
            (head is not None and head.get("seq") == (events[-1]["seq"] if events else 0)
             and head.get("hash") == expected_prev))
        if not events:
            status = UNKNOWN
        elif first_bad is not None or not complete:
            status = TAMPERED
        else:
            status = INTACT
        return {
            "status": status,
            "scope": scope,
            "checked_count": len(events),
            "first_bad_seq": first_bad,
            "complete": bool(complete),
            "tail_seq": events[-1]["seq"] if events else 0,
        }

    # ---------- 2. 删除不破坏必留证据 ----------

    def check_evidence(self, tenant, payload, now):
        """复核受保护类型未被删、删除请求有墓碑；缺失标 unknown。"""
        tombstones = self.pilot.rows(tenant, "deletion_tombstone", None)
        requests = self.pilot.rows(tenant, "deletion_request", None)
        missing = []
        if not tombstones:
            missing.append("deletion_tombstone")
        destroyed = []
        for kind in sorted(PROTECTED_KINDS):
            for row in self.pilot.rows(tenant, kind, None):
                if row.get("deleted") is True:
                    destroyed.append({"kind": kind, "id": row.get("id")})
        missing_tombstones = []
        tombstone_ids = {r.get("request_id") for r in tombstones}
        for request in requests:
            rid = request.get("request_id")
            if rid not in tombstone_ids:
                missing_tombstones.append({"request_id": rid,
                                           "kind": request.get("target_kind", request.get("kind"))})
        if destroyed:
            status = TAMPERED
        elif missing or missing_tombstones:
            status = UNKNOWN
        elif not tombstones:
            status = UNKNOWN
        else:
            status = OK
        return {
            "status": status,
            "protected_kinds": sorted(PROTECTED_KINDS),
            "tombstone_count": len(tombstones),
            "deletion_request_count": len(requests),
            "missing": missing,
            "destroyed": destroyed,
            "missing_tombstones": missing_tombstones,
        }

    # ---------- 3. 凭证轮换留痕 ----------

    def check_credentials(self, tenant, payload, now):
        """复核凭证轮换留痕：旧版本 revoked；缺登记/轮换标 unknown。"""
        records = self.pilot.rows(tenant, "credential", None)
        if not records:
            return {"status": UNKNOWN, "credentials": [], "issues": [],
                    "old_credentials_invalid": False,
                    "note": "无凭证登记记录，不推断轮换状态"}
        credentials = []
        issues = []
        old_invalid = True
        any_rotation = False
        for record in sorted(records, key=lambda r: str(r.get("credential_id", ""))):
            versions = record.get("versions") or {}
            active = record.get("active_version")
            revoked = [v for v, entry in versions.items()
                       if isinstance(entry, dict) and entry.get("status") == "revoked"]
            active_entries = [v for v, entry in versions.items()
                              if isinstance(entry, dict) and entry.get("status") == "active"]
            if revoked:
                any_rotation = True
            if versions and (active is None or str(active) not in versions):
                issues.append("credential_active_version_unknown")
            if versions and len(active_entries) != 1:
                issues.append("credential_active_version_ambiguous")
            for version, entry in versions.items():
                if not isinstance(entry, dict) or "status" not in entry:
                    issues.append("credential_version_missing_status")
            # 旧版本若仍 active，视为留痕被篡改。
            if active is not None:
                for version, entry in versions.items():
                    if (version != str(active) and isinstance(entry, dict)
                            and entry.get("status") == "active"):
                        issues.append("credential_old_version_still_active")
                        old_invalid = False
            credentials.append({
                "credential_id": record.get("credential_id"),
                "active_version": active,
                "versions": versions,
                "revoked_versions": sorted(revoked),
            })
        if issues:
            status = TAMPERED
        elif not any_rotation:
            status = UNKNOWN
        else:
            status = OK
        return {
            "status": status,
            "credentials": credentials,
            "issues": issues,
            "old_credentials_invalid": old_invalid and any_rotation,
        }

    # ---------- 4. 归档恢复只读比对 ----------

    def verify_restore(self, tenant, payload, now, user):
        """复用 Stage25 清单指纹，只读比对，不写回、不 apply。"""
        archive_id = identifier(payload.get("archive_id"))
        record = self.pilot.get(tenant, "archive", archive_id)
        if record is None:
            return {"status": UNKNOWN, "archive_id": archive_id,
                    "valid": False, "restored": []}
        expected = record.get("manifest")
        actual = _digest({"kind": record.get("target_kind"), "service": record.get("service"),
                          "from": record.get("window_from"), "to": record.get("window_to"),
                          "rows": [r.get("id") for r in record.get("rows", [])]})
        valid = expected == actual
        return {
            "status": OK if valid else TAMPERED,
            "archive_id": archive_id,
            "valid": valid,
            "expected": expected,
            "actual": actual,
            "row_count": record.get("row_count"),
            "restored": [],
        }

    # ---------- 5. 汇总结论 ----------

    def compliance_verify(self, tenant, payload, now, user):
        scope = label(payload.get("scope") or "lifecycle")
        chain = self.verify_chain(tenant, scope)
        evidence = self.check_evidence(tenant, payload, now)
        credentials = self.check_credentials(tenant, payload, now)
        archive_id = payload.get("archive_id")
        if archive_id is None:
            # 未提供显式归档 ID 时，仅在恰好存在一份归档时自动复算；
            # 多份或无归档一律 unknown，不猜测、不拼凑合规结论。
            archives = self.pilot.rows(tenant, "archive", None)
            if len(archives) == 1:
                archive_id = archives[0].get("archive_id") or archives[0].get("id")
        restore = (self.verify_restore(tenant, {"archive_id": archive_id}, now, user)
                   if archive_id is not None
                   else {"status": UNKNOWN, "archive_id": None,
                         "valid": False, "restored": [],
                         "note": "未提供 archive_id 且无可唯一确定的归档，归档恢复检查缺项"})
        checks = {
            "audit_chain": chain,
            "evidence_retention": evidence,
            "credential_rotation": credentials,
            "archive_restore": restore,
        }
        statuses = [c["status"] for c in checks.values()]
        if TAMPERED in statuses:
            overall = NON_COMPLIANT
        elif UNKNOWN in statuses:
            overall = UNKNOWN
        else:
            overall = COMPLIANT
        result = {
            "status": overall,
            "tenant": tenant,
            "actor": user,
            "scope": scope,
            "checks": checks,
            "chain_status": chain["status"],
            "first_bad_seq": chain["first_bad_seq"],
            "checked_count": chain["checked_count"],
            "evidence_status": evidence["status"],
            "credential_status": credentials["status"],
            "archive_status": restore["status"],
            "compliance_conclusion": (None if overall != COMPLIANT else
                                      "本地留痕完整性、保留、轮换与归档四项均通过复核"),
            "limitations": LIMITATIONS,
            "ts": now,
        }
        return result

    # ---------- 6. 分发与审计 ----------

    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise ComplianceError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise ComplianceError("unknown_action", "未知合规操作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise ComplianceError("permission_denied", "缺少 IAM，拒绝合规请求", 403)
        when = self.clock() if now is None else now
        if action in WRITE_ACTIONS:
            if method != "POST":
                raise ComplianceError("invalid_method", action + " 需要 POST")
            if not iam.check(user, WRITE_PERM):
                raise ComplianceError("permission_denied", "无合规复核权限", 403)
            payload["user"] = user  # 载荷身份不采信，服务端会话身份覆盖
        else:
            if method != "GET":
                raise ComplianceError("invalid_method", action + " 需要 GET")
            if not (iam.check(user, READ_PERM) or iam.check(user, "sre:*")):
                raise ComplianceError("permission_denied", "无合规报告读取权限", 403)
        if action == "compliance_verify":
            result = self.compliance_verify(tenant, payload, when, user)
            if iam is not None and hasattr(iam, "audit"):
                iam.audit(user, action,
                          detail=json.dumps({"action": action, "scope": payload.get("scope"),
                                             "status": result["status"]},
                                            ensure_ascii=False, sort_keys=True),
                          tenant=tenant, module=MODULE, target=result.get("scope", ""))
            return result
        if action == "compliance_report":
            result = self.compliance_verify(tenant, payload, when, user)
            return {"status": result["status"], "tenant": tenant, "report": result,
                    "limitations": LIMITATIONS, "ts": when}
        raise ComplianceError("unknown_action", "未知合规操作", 404)


# 供测试与未来中心化接线使用的稳定动作清单（本模块不改共享文件）。
ACTIONS = ("compliance_verify", "compliance_report")
WRITE_ACTIONS = ("compliance_verify",)
READ_ACTIONS = ("compliance_report",)
