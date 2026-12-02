# -*- coding: utf-8 -*-
"""平台扩展·系统管理层：机构树、用户、角色权限、租户、系统参数与审计。

所有变更同时写入 Repository 与 IAM 内存态，保证下一次请求即时生效；
内置账号/角色/租户受删除保护，防止把平台锁死。
"""
import json
import time

from service.ext_core import _fmt, _now, _uid
from service import iam as IAM_MOD

DEFAULT_SETTINGS = [
    ("sys_site_name", "智能运维监控平台", "text", "平台名称"),
    ("sys_session_minutes", "480", "int", "会话有效期（分钟）"),
    ("sys_pwd_min_length", "8", "int", "密码最小长度"),
    ("sys_pwd_complexity", "1", "bool", "启用密码复杂度校验"),
    ("sys_login_max_retry", "5", "int", "登录失败锁定阈值"),
    ("sys_mfa_enabled", "0", "bool", "启用双因素认证"),
    ("sys_audit_retention_days", "180", "int", "审计日志保留天数"),
    ("sys_default_language", "zh-CN", "text", "默认语言"),
    ("sys_alert_auto_assign", "1", "bool", "告警自动派单"),
    ("sys_data_masking", "1", "bool", "敏感字段脱敏"),
]

SEED_ORGS = [
    ("智能运维集团", "", "ORG-001", "总部", "集团总部"),
    ("应用平台部", "ORG-001", "ORG-002", "一级部门", "业务应用研发与运维"),
    ("数据平台部", "ORG-001", "ORG-003", "一级部门", "数据平台与数据治理"),
    ("运营管理部", "ORG-001", "ORG-004", "一级部门", "管理类应用"),
    ("基础平台部", "ORG-001", "ORG-005", "一级部门", "基础资源与中间件"),
    ("智能运维中心", "ORG-001", "ORG-006", "一级部门", "监控平台建设"),
    ("应用运维组", "ORG-002", "ORG-007", "二级班组", "应用值班"),
    ("数据运维组", "ORG-003", "ORG-008", "二级班组", "数据链路值班"),
    ("平台运维组", "ORG-005", "ORG-009", "二级班组", "主机与网络"),
]


class SysMixin:
    """依赖 self.repo / self.iam / self.store。"""

    def _audit(self, user, action, detail="", module="sys", target="", **kw):
        if self.iam:
            self.iam.audit(user, action, detail, module=module, target=target, **kw)

    # ==================== 机构 ====================
    def _seed_orgs(self, tenant):
        if self.entities(tenant, "org", limit=1):
            return 0
        for name, parent, code, level, desc in SEED_ORGS:
            self.save_entity(tenant, "org", {
                "id": "org:%s:%s" % (tenant, code), "name": name, "code": code,
                "parent": parent, "parent_name": next(
                    (x[0] for x in SEED_ORGS if x[2] == parent), ""),
                "level_name": level, "desc": desc,
                "leader": "", "phone": "", "sort": int(code[-3:]),
                "status": "启用", "enabled": 1}, "system")
        return len(SEED_ORGS)

    def orgs(self, tenant):
        rows = self.entities(tenant, "org")
        users = self.user_profiles(tenant)
        for r in rows:
            r["users"] = sum(1 for u in users if u.get("org") == r.get("code"))
            r["children"] = sum(1 for x in rows if x.get("parent") == r.get("code"))
        rows.sort(key=lambda x: (x.get("sort") or 0))
        return rows

    def org_tree(self, tenant):
        rows = self.orgs(tenant)
        by_code = {r["code"]: dict(r, children=[]) for r in rows}
        roots = []
        for r in rows:
            node = by_code[r["code"]]
            p = by_code.get(r.get("parent"))
            (p["children"] if p else roots).append(node)
        return roots

    def delete_org(self, tenant, oid):
        org = self.entity(tenant, "org", oid)
        if not org:
            raise ValueError("机构不存在")
        if any(x.get("parent") == org.get("code") for x in self.entities(tenant, "org")):
            raise ValueError("存在下级机构，请先删除下级")
        if any(u.get("org") == org.get("code") for u in self.user_profiles(tenant)):
            raise ValueError("机构下仍有用户，请先调整用户归属")
        self.delete_entity(tenant, "org", oid)
        return {"ok": True}

    # ==================== 用户 ====================
    def user_profiles(self, tenant):
        return self.entities(tenant, "user_ext", limit=2000)

    def users(self, tenant, operator=""):
        prof = {p.get("username"): p for p in self.user_profiles(tenant)}
        out = []
        for uname, u in (self.iam.users or {}).items():
            if operator and not self.iam.check(operator, "sys:user:*"):
                if u["tenant"] != "*" and u["tenant"] != tenant:
                    continue
            p = prof.get(uname) or {}
            out.append({"id": uname, "username": uname, "tenant": u["tenant"],
                        "tenant_name": self.iam.tenants.get(u["tenant"], u["tenant"]),
                        "roles": u["roles"], "role_names": ", ".join(u["roles"]),
                        "org": p.get("org") or "", "org_name": p.get("org_name") or "",
                        "phone": p.get("phone") or "", "email": p.get("email") or "",
                        "status": p.get("status") or "启用",
                        "enabled": int(p.get("enabled", 1)),
                        "note": p.get("note") or "",
                        "last_login": p.get("last_login") or "",
                        "created": p.get("created") or 0})
        out.sort(key=lambda x: x["username"])
        return out

    def save_user(self, tenant, p, user=""):
        uname = str(p.get("username") or p.get("id") or "").strip()
        if not uname:
            raise ValueError("用户名不能为空")
        old = (self.iam.users or {}).get(uname)
        if old and not p.get("id") and "password" not in p:
            raise ValueError("用户已存在")
        roles = p.get("roles") or (old or {}).get("roles") or ["只读访客"]
        if isinstance(roles, str):
            roles = [x.strip() for x in roles.replace("，", ",").split(",") if x.strip()]
        for r in roles:
            if r not in self.iam.roles:
                raise ValueError("角色不存在: %s" % r)
        pwd = p.get("password")
        if pwd:
            if len(str(pwd)) < 6:
                raise ValueError("密码长度至少 6 位")
            pwd_hash = IAM_MOD.pwd_hash(str(pwd))
        elif old:
            pwd_hash = old["password"]
        else:
            pwd_hash = IAM_MOD.pwd_hash("Ops@123")
        utenant = p.get("tenant") or (old or {}).get("tenant") or tenant
        self.repo.save_user(uname, pwd_hash, utenant, roles)
        self.iam.users[uname] = {"password": pwd_hash, "tenant": utenant, "roles": roles}
        prof = next((x for x in self.user_profiles(tenant) if x.get("username") == uname), None)
        org_code = p.get("org") or (prof or {}).get("org") or ""
        org_name = p.get("org_name") or next(
            (o["name"] for o in self.entities(tenant, "org") if o.get("code") == org_code), "")
        self.save_entity(tenant, "user_ext", {
            "id": (prof or {}).get("id") or "uext:%s:%s" % (tenant, uname),
            "name": uname, "username": uname, "org": org_code, "org_name": org_name,
            "phone": p.get("phone", (prof or {}).get("phone", "")),
            "email": p.get("email", (prof or {}).get("email", "")),
            "status": p.get("status") or (prof or {}).get("status") or "启用",
            "enabled": int(bool(p.get("enabled", (prof or {}).get("enabled", 1)))),
            "note": p.get("note", (prof or {}).get("note", "")),
            "last_login": (prof or {}).get("last_login", ""),
            "created_by": (prof or {}).get("created_by") or user}, user)
        self._audit(user, "sys_user_save", uname, module="sys", target=uname)
        return {"ok": True, "username": uname, "message": "用户 %s 已保存" % uname}

    def delete_user(self, tenant, uname, user=""):
        if uname in ("admin", user):
            raise ValueError("不能删除内置超管或当前登录用户")
        if uname not in self.iam.users:
            raise ValueError("用户不存在")
        self.repo._exec("DELETE FROM users WHERE username=?", (uname,))
        self.iam.users.pop(uname, None)
        for p in self.user_profiles(tenant):
            if p.get("username") == uname:
                self.repo.cmdb_delete("ext_entities", p["id"])
        self._audit(user, "sys_user_delete", uname, module="sys", target=uname)
        return {"ok": True, "message": "用户 %s 已删除" % uname}

    def reset_password(self, tenant, uname, password="", user=""):
        u = self.iam.users.get(uname)
        if not u:
            raise ValueError("用户不存在")
        pwd = password or "Ops@123"
        h = IAM_MOD.pwd_hash(pwd)
        self.repo.save_user(uname, h, u["tenant"], u["roles"])
        self.iam.users[uname]["password"] = h
        self._audit(user, "sys_user_reset_pwd", uname, module="sys", target=uname)
        return {"ok": True, "username": uname,
                "message": "密码已重置为 %s" % (password or "Ops@123")}

    # ==================== 角色 ====================
    def permission_catalog(self):
        out = []
        for m in IAM_MOD.MENU:
            out.append({"module": m["key"], "module_title": m["title"],
                        "perms": [{"perm": s["perm"], "title": s["title"]} for s in m["sub"]]})
        out.append({"module": "ext", "module_title": "扩展能力", "perms": [
            {"perm": "ext:read", "title": "扩展功能只读"},
            {"perm": "ext:admin", "title": "扩展功能编辑"},
            {"perm": "cmdb:admin", "title": "CMDB 编辑"}]})
        return out

    def roles(self, tenant):
        users = self.iam.users or {}
        out = []
        for name, perms in (self.iam.roles or {}).items():
            out.append({"id": name, "name": name, "perms": perms,
                        "perm_count": len(perms), "users": sum(
                            1 for u in users.values() if name in u["roles"]),
                        "builtin": name in IAM_MOD.ROLE_PERMS,
                        "desc": "内置角色" if name in IAM_MOD.ROLE_PERMS else "自定义角色"})
        out.sort(key=lambda x: (not x["builtin"], x["name"]))
        return out

    def save_role(self, tenant, p, user=""):
        name = str(p.get("name") or p.get("id") or "").strip()
        if not name:
            raise ValueError("角色名称不能为空")
        if name == "超级管理员":
            raise ValueError("超级管理员为内置角色，不可修改")
        perms = p.get("perms") or self.iam.roles.get(name) or []
        if isinstance(perms, str):
            perms = [x.strip() for x in perms.replace("，", ",").split(",") if x.strip()]
        valid = {s["perm"] for m in IAM_MOD.MENU for s in m["sub"]} | {
            "ext:read", "ext:admin", "cmdb:admin",
            "notify:view", "notify:manage", "ticket:view", "ticket:manage",
            "ai:view", "ai:manage", "workbench:view"}
        bad = [x for x in perms if x not in valid and not x.endswith(":*") and x != "*"]
        if bad:
            raise ValueError("未知权限点: %s" % ", ".join(bad[:3]))
        self.repo.save_role(name, perms)
        self.iam.roles[name] = perms
        self._audit(user, "sys_role_save", name, module="sys", target=name)
        return {"ok": True, "name": name, "perms": perms}

    def delete_role(self, tenant, name, user=""):
        if name in IAM_MOD.ROLE_PERMS:
            raise ValueError("内置角色不可删除")
        used = [u for u, x in (self.iam.users or {}).items() if name in x["roles"]]
        if used:
            raise ValueError("角色仍被用户使用: %s" % ", ".join(used[:3]))
        self.repo._exec("DELETE FROM roles WHERE name=?", (name,))
        self.iam.roles.pop(name, None)
        self._audit(user, "sys_role_delete", name, module="sys", target=name)
        return {"ok": True}

    # ==================== 租户 ====================
    def tenants(self, tenant):
        users = self.iam.users or {}
        out = []
        for tid, name in (self.iam.tenants or {}).items():
            n_sys = 0
            try:
                n_sys = len(self.store.systems(tid))
            except Exception:
                pass
            out.append({"id": tid, "name": name, "systems": n_sys,
                        "users": sum(1 for u in users.values() if u["tenant"] == tid),
                        "status": "启用", "enabled": 1,
                        "builtin": tid in ("hq", "prov-a", "ext-b")})
        return out

    def save_tenant(self, tenant, p, user=""):
        tid = str(p.get("id") or p.get("code") or "").strip()
        name = str(p.get("name") or "").strip()
        if not tid or not name:
            raise ValueError("租户编码与名称不能为空")
        self.repo.save_tenant(tid, name)
        self.iam.tenants[tid] = name
        self._audit(user, "sys_tenant_save", tid, module="sys", target=tid)
        return {"ok": True, "id": tid, "name": name}

    def delete_tenant(self, tenant, tid, user=""):
        if tid == "hq":
            raise ValueError("总部租户不可删除")
        used = [u for u, x in (self.iam.users or {}).items() if x["tenant"] == tid]
        if used:
            raise ValueError("租户下仍有 %d 个用户" % len(used))
        self.repo._exec("DELETE FROM tenants WHERE id=?", (tid,))
        self.iam.tenants.pop(tid, None)
        self._audit(user, "sys_tenant_delete", tid, module="sys", target=tid)
        return {"ok": True}

    # ==================== 参数 / 审计 ====================
    def _seed_settings(self, tenant):
        n = 0
        for key, val, typ, desc in DEFAULT_SETTINGS:
            if not self.repo.get_config(key):
                self.repo.set_config("sys", key, val, typ, 0, desc)
                n += 1
        return n

    def settings(self, tenant, grp="sys"):
        rows = self.repo.list_configs(grp)
        return [{"key": r["key"], "value": r["value"], "val_type": r["val_type"],
                 "desc": r["desc"], "grp": r["grp"], "updated": r.get("updated"),
                 "secret": r.get("secret")} for r in rows]

    def save_settings(self, tenant, items, user=""):
        n = 0
        for it in (items or []):
            key = str(it.get("key") or "")
            if not key or not key.startswith("sys_"):
                continue
            self.repo.set_config("sys", key, it.get("value", ""),
                                 it.get("val_type") or "text", 0,
                                 it.get("desc") or "")
            n += 1
        self._audit(user, "sys_settings_save", "updated=%d" % n, module="sys")
        return {"ok": True, "updated": n}

    def audits(self, tenant, limit=200, module="", q=""):
        rows = self.repo.list_audit(limit=1000, module=module or None)
        out = []
        for r in rows:
            d = dict(r)
            d["time"] = _fmt(d.get("ts") or 0)
            if q and q not in str(d.get("username")) + str(d.get("action")) + str(d.get("detail")):
                continue
            out.append(d)
        return out[:limit]

    def sys_overview(self, tenant):
        iam = self.iam
        return {"users": len(((iam.users if iam else None) or {})),
                "roles": len(((iam.roles if iam else None) or {})),
                "tenants": len(((iam.tenants if iam else None) or {})),
                "orgs": len(self.entities(tenant, "org")),
                "settings": len(self.settings(tenant)),
                "audits": len(self.repo._q("SELECT 1 FROM audit")),
                "sessions": len(self.repo._q("SELECT 1 FROM sessions")),
                "perms": len(self.permission_catalog())}
