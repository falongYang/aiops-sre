"""
数据治理层 · 安全中心桩 (security_center.py)
=============================================

角色: E006 测试/治理专家 ｜ WP-05
对应: 《详细设计》7.4 安全中心 + 10 安全合规
      RBAC + ABAC(行/列级) / 字段级脱敏(手机号/账号) / 全量审计

能力(占位, 仅标准库, 可离线演示):
  - RBAC: 角色 -> 权限；用户 -> 角色。鉴权 check(permission)。
  - ABAC: 基于用户属性(dept/clearance) + 资源属性 的附加判定。
  - 脱敏: mask_phone / mask_account 字段级掩码示例。
  - 审计: 所有敏感操作 append 到审计日志 (AuditLog)。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from models import AuditLog, Role, User


# ---------------------------------------------------------------------------
# 1. 字段级脱敏函数 (示例: 手机号 / 账号)
# ---------------------------------------------------------------------------

def mask_phone(value: str) -> str:
    """手机号脱敏: 保留前 3 后 4，中间 *。如 13812345678 -> 138****5678。"""
    s = str(value)
    if re.fullmatch(r"1\d{10}", s):
        return s[:3] + "****" + s[-4:]
    return s  # 非手机号原样返回(真实环境应报错/拒绝)


def mask_account(value: str) -> str:
    """账号脱敏: 邮箱保留首字符与域名；普通账号保留首 1 位 + ****。"""
    s = str(value)
    if "@" in s:
        name, domain = s.split("@", 1)
        head = name[0] if name else "*"
        return f"{head}***@{domain}"
    if len(s) <= 1:
        return "*"
    return s[0] + "***" + (s[-1] if len(s) > 2 else "")


# ---------------------------------------------------------------------------
# 2. 安全中心
# ---------------------------------------------------------------------------

class SecurityCenter:
    """RBAC + ABAC + 脱敏 + 审计 的占位实现。"""

    def __init__(self) -> None:
        self.roles: dict[str, Role] = {}
        self.users: dict[str, User] = {}
        self.audit: list[AuditLog] = []

    # -- RBAC -------------------------------------------------------------

    def add_role(self, role: Role) -> None:
        self.roles[role.name] = role

    def add_user(self, user: User) -> None:
        self.users[user.name] = user

    def _has_permission(self, user: User, perm: str) -> bool:
        for rname in user.roles:
            role = self.roles.get(rname)
            if role and perm in role.permissions:
                return True
        return False

    # -- ABAC -------------------------------------------------------------

    def abac_check(self, user: User, resource: dict, perm: str) -> bool:
        """
        ABAC 附加判定: 在 RBAC 通过基础上，校验属性策略。
        示例策略: resource 含 'min_clearance' 时，用户 clearance 必须 >= 该级别。
        返回 True 表示允许。
        """
        if "min_clearance" in resource:
            user_clr = user.attributes.get("clearance", 0)
            if user_clr < resource["min_clearance"]:
                return False
        if "dept" in resource:
            if user.attributes.get("dept") != resource["dept"]:
                return False
        return True

    def authorize(self, username: str, perm: str, resource: Optional[dict] = None) -> bool:
        """综合鉴权: RBAC 命中 且 (无 ABAC 策略 或 ABAC 通过)。"""
        user = self.users.get(username)
        if user is None:
            self._audit(username, perm, str(resource), "deny", "未知用户")
            return False
        rbac_ok = self._has_permission(user, perm)
        abac_ok = self.abac_check(user, resource or {}, perm) if resource else True
        allowed = rbac_ok and abac_ok
        self._audit(username, perm, str(resource),
                    "allow" if allowed else "deny",
                    f"rbac={rbac_ok} abac={abac_ok}")
        return allowed

    # -- 脱敏入口 ---------------------------------------------------------

    def mask_field(self, kind: str, value: str) -> str:
        """按字段敏感类型脱敏。kind ∈ {phone, account}。"""
        fn = {"phone": mask_phone, "account": mask_account}.get(kind)
        if fn is None:
            return value
        self._audit("system", f"mask:{kind}", str(value), "allow", "字段脱敏")
        return fn(value)

    # -- 审计 -------------------------------------------------------------

    def _audit(self, actor: str, action: str, target: str, result: str, detail: str) -> None:
        self.audit.append(AuditLog(
            ts=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            actor=actor, action=action, target=target,
            result=result, detail=detail,
        ))

    def audit_logs(self) -> list[AuditLog]:
        return self.audit
