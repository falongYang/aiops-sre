"""阶段40-A：平台自检（配置 / 依赖 / 权限 / 数据完整性）。

设计边界（与证据一致，不臆造）：
  * 只读检查真实本地状态：时钟、环境变量（只记 set/unset，不记值）、
    仓库连通性、可导入模块、IAM 权限闸门、Pilot 记录可读性；
  * 数据完整性复用阶段25 Lifecycle.verify_chain 与阶段38
    ComplianceService.compliance_verify，不重造验证逻辑；
  * 缺数据/缺字段一律 unknown，篡改/异常 failed，不把缺项粉饰成健康；
  * 自检默认只读，auto_remediate=False，修复建议仅作引用，不执行任何外部动作；
  * 载荷 tenant/user 不采信：租户取会话 tenant，身份取会话 user；
  * 确定性：固定时钟、无随机、无 sleep、无网络/生产 I/O；结果可重复复算；
  * 不改共享接线文件；动作清单供 lead 中心化接线。
"""
from __future__ import annotations

import importlib
import json
import os

WRITE_PERM = "sre_source:configure"
READ_PERM = "sre_health:read"
MODULE = "sre_selfcheck"
PROBE_USER = "__selfcheck_probe__"

ENV_KEYS = (
    "OPS_SRE_WEBHOOK_URL",
    "OPS_SRE_EXEC_TARGETS",
    "OPS_SRE_CHAOS_TARGETS",
    "OPS_SRE_FAULT_TARGETS",
)
PORT_ENV_KEYS = ("OPS_SRE_HTTP_PORT", "OPS_SRE_WEB_PORT")

MODULE_PATHS = {
    "iam": "service.iam",
    "lifecycle": "service.sre_lifecycle",
    "compliance": "service.sre_compliance",
    "pilot": "service.sre_pilot",
}

LIMITATIONS = [
    "自检只覆盖本地 SQLite 夹具与进程内可观测状态，不代表真实生产环境配置",
    "环境变量只记录是否设置，不记录值，也不验证外部依赖上游是否真实可用",
    "审计链与合规复核直接复用阶段25/38的验证入口，自检不重算也不改写任何记录",
    "自检为只读诊断，auto_remediate=False，不替代任何写授权或整改流程",
]


class SelfCheckError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


class SelfCheckService:
    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform if platform is not None else getattr(pilot, "platform", None)
        self.clock = clock if clock is not None else (
            lambda: __import__("time").time())

    # ---------- 单项检查 ----------

    def check_config(self, tenant, payload, when):
        evidence = {}
        details = []
        status = "ok"
        try:
            evidence["clock"] = {"now": self.clock()}
        except Exception as exc:
            evidence["clock"] = {"error": str(exc)}
            details.append("clock: %s" % exc)
            status = "failed"
        evidence["environment"] = {
            key: ("set" if os.environ.get(key) else "unset") for key in ENV_KEYS
        }
        evidence["ports"] = {
            key: ("set" if os.environ.get(key) else "unset") for key in PORT_ENV_KEYS
        }
        return {"name": "config", "status": status, "evidence": evidence,
                "source": "service.sre_selfcheck.check_config", "details": details}

    def check_dependencies(self, tenant, payload, when):
        evidence = {}
        details = []
        status = "ok"
        probe = getattr(self.platform, "repo", None)
        try:
            probe._q("SELECT 1 AS ok")
            evidence["repo_probe"] = "ok"
        except Exception as exc:
            evidence["repo_probe"] = "error: %s" % exc
            details.append("repo: %s" % exc)
            status = "failed"
        modules = {}
        for name, path in MODULE_PATHS.items():
            try:
                importlib.import_module(path)
                modules[name] = "available"
            except Exception as exc:
                modules[name] = "error: %s" % exc
                details.append("module %s: %s" % (name, exc))
                status = "failed"
        evidence["modules"] = modules
        return {"name": "dependencies", "status": status, "evidence": evidence,
                "source": "service.sre_selfcheck.check_dependencies", "details": details}

    def check_permissions(self, tenant, payload, when, user):
        iam = getattr(self.platform, "iam", None)
        details = []
        status = "ok"
        readable = False
        write_allowed = False
        probe_write_allowed = False
        try:
            readable = bool(iam.check(user, READ_PERM) or iam.check(user, "sre:*"))
            write_allowed = bool(iam.check(user, WRITE_PERM))
            probe_write_allowed = bool(iam.check(PROBE_USER, WRITE_PERM))
        except Exception as exc:
            details.append("iam: %s" % exc)
            status = "failed"
        if probe_write_allowed:
            status = "failed"
            details.append("probe_user_write_allowed: 未授权探针用户被判为可写，写权限闸门失效")
        if not readable:
            status = "failed"
            details.append("readable: 当前身份无法通过读权限闸门")
        evidence = {
            "readable": readable,
            "write_allowed": write_allowed,
            "probe_user": PROBE_USER,
            "probe_user_write_allowed": probe_write_allowed,
            "write_permission": WRITE_PERM,
            "read_permission": READ_PERM,
        }
        return {"name": "permissions", "status": status, "evidence": evidence,
                "source": "service.sre_selfcheck.check_permissions", "details": details}

    def check_data_integrity(self, tenant, payload, when, user):
        from service.sre_lifecycle import Lifecycle
        from service.sre_compliance import ComplianceService

        evidence = {}
        details = []
        status = "ok"
        try:
            rows = self.pilot.rows(tenant, "service", None)
            evidence["pilot_rows"] = {"ok": True, "count": len(rows)}
        except Exception as exc:
            evidence["pilot_rows"] = {"ok": False, "error": str(exc)}
            details.append("pilot_rows: %s" % exc)
            status = "failed"

        chain = {}
        try:
            chain = Lifecycle(self.pilot).verify_chain(tenant, "lifecycle")
            evidence["audit_chain"] = chain
            if chain.get("issues"):
                status = "failed"
                details.append("audit_chain: %s" % json.dumps(
                    chain["issues"], ensure_ascii=False, sort_keys=True))
        except Exception as exc:
            evidence["audit_chain"] = {"error": str(exc)}
            details.append("audit_chain: %s" % exc)
            status = "failed"

        try:
            compliance = ComplianceService(
                self.pilot, platform=self.platform, clock=self.clock
            ).compliance_verify(tenant, payload, when, user)
            evidence["compliance"] = compliance
            compliance_status = compliance.get("status")
            if compliance_status == "non_compliant":
                status = "failed"
                details.append("compliance: non_compliant")
            elif compliance_status == "unknown":
                if status != "failed":
                    status = "unknown"
                details.append("compliance: unknown（缺项不按合规推断）")
        except Exception as exc:
            evidence["compliance"] = {"error": str(exc)}
            details.append("compliance: %s" % exc)
            status = "failed"

        return {"name": "data_integrity", "status": status, "evidence": evidence,
                "source": ("service.sre_selfcheck.check_data_integrity;"
                           "service.sre_lifecycle.verify_chain;"
                           "service.sre_compliance.compliance_verify"),
                "details": details}

    # ---------- 汇总 ----------

    def run(self, tenant, user, when, payload):
        checks = []
        for name in ("config", "dependencies", "permissions", "data_integrity"):
            method = getattr(self, "check_" + name)
            try:
                if name in ("permissions", "data_integrity"):
                    item = method(tenant, payload, when, user)
                else:
                    item = method(tenant, payload, when)
            except Exception as exc:
                item = {"name": name, "status": "failed", "evidence": {},
                        "source": "service.sre_selfcheck.check_" + name,
                        "details": ["%s: %s" % (name, exc)]}
            checks.append(item)
        statuses = [c["status"] for c in checks]
        if "failed" in statuses:
            overall = "failed"
        elif "unknown" in statuses:
            overall = "unknown"
        else:
            overall = "ok"
        return {
            "tenant": tenant,
            "actor": user,
            "ts": when,
            "checks": checks,
            "overall_status": overall,
            "auto_remediate": False,
            "health_conclusion": ("配置、依赖、权限与数据完整性四项均通过自检"
                                  if overall == "ok" else None),
            "limitations": LIMITATIONS,
        }

    # ---------- 分发 ----------

    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise SelfCheckError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise SelfCheckError("unknown_action", "未知自检操作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise SelfCheckError("permission_denied", "缺少 IAM，拒绝自检请求", 403)
        when = self.clock() if now is None else now
        if action in WRITE_ACTIONS:
            if method != "POST":
                raise SelfCheckError("invalid_method", action + " 需要 POST")
            if not iam.check(user, WRITE_PERM):
                raise SelfCheckError("permission_denied", "无平台自检执行权限", 403)
            payload["user"] = user  # 载荷身份不采信，服务端会话身份覆盖
        else:
            if method != "GET":
                raise SelfCheckError("invalid_method", action + " 需要 GET")
            if not (iam.check(user, READ_PERM) or iam.check(user, "sre:*")):
                raise SelfCheckError("permission_denied", "无平台自检报告读取权限", 403)
        result = self.run(tenant, user, when, payload)
        if action == "selfcheck_run":
            iam.audit(user, action,
                      detail=json.dumps({"action": action,
                                         "overall_status": result["overall_status"]},
                                        ensure_ascii=False, sort_keys=True),
                      tenant=tenant, module=MODULE, target="platform")
            return result
        if action == "selfcheck_report":
            # 报告与执行共用同一结果结构；仅动作权限与审计副作用不同（只读、不审计）。
            return result
        raise SelfCheckError("unknown_action", "未知自检操作", 404)


ACTIONS = ("selfcheck_run", "selfcheck_report")
WRITE_ACTIONS = ("selfcheck_run",)
READ_ACTIONS = ("selfcheck_report",)
