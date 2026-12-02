# -*- coding: utf-8 -*-
"""平台扩展·系统治理层：功能权限矩阵、数据权限、会话、审计统计与门户联动。

设计要点
--------
1. 功能权限与数据权限分离：功能权限 = 菜单/接口权限点（存 roles 表，由 IAM 生效）；
   数据权限 = 可见的租户/部门/系统范围（存 ext_entities kind=data_scope，由 IAM
   ``data_scope_for`` 解析并作用于工作台与业务视图）。
2. 所有配置写入后即时生效，不需要重启；写操作统一审计留痕。
3. ``portal_context`` 是门户（侧边栏、顶栏、工作台）与系统管理之间的联动契约，
   前端只消费这一个接口即可拿到权限画像、数据范围与快捷入口。
"""
import time

from service import iam as IAM_MOD
from service.ext_core import _now, _uid

SCOPE_MODES = [
    {"value": "all", "label": "全部数据", "desc": "不做限制，可查看当前租户下全部数据"},
    {"value": "tenant", "label": "按租户", "desc": "仅可查看指定租户的数据"},
    {"value": "dept", "label": "按部门", "desc": "仅可查看指定部门的系统、告警与指标"},
    {"value": "system", "label": "按系统", "desc": "仅可查看指定业务系统的数据"},
]

EXTRA_PERMS = [
    {"perm": "ext:read", "title": "扩展功能只读", "desc": "读取 /api/ext/* 扩展接口"},
    {"perm": "ext:admin", "title": "扩展功能编辑", "desc": "调用扩展写接口（配置、SRE、CMDB）"},
    {"perm": "cmdb:admin", "title": "CMDB 编辑", "desc": "配置项与关系的增删改"},
    {"perm": "notify:view", "title": "通知查看", "desc": "查看通知渠道与订阅"},
    {"perm": "notify:manage", "title": "通知管理", "desc": "维护通知渠道与订阅"},
    {"perm": "ticket:view", "title": "工单查看", "desc": "查看告警工单"},
    {"perm": "ticket:manage", "title": "工单管理", "desc": "流转与处置工单"},
    {"perm": "ai:view", "title": "智能分析查看", "desc": "查看根因与智能分析结果"},
    {"perm": "ai:manage", "title": "智能分析配置", "desc": "配置大模型与智能策略"},
    {"perm": "workbench:view", "title": "工作台访问", "desc": "进入统一工作台"},
]

WRITE_HINTS = ("admin", "manage", "save", "edit", "delete", "write", "config",
               "rule", "source", "collect", "designer", "settings")


def _perm_kind(perm):
    p = str(perm).lower()
    return "写" if any(h in p for h in WRITE_HINTS) else "读"


class AdminMixin:
    """依赖 self.repo / self.iam / self.store / self.entities / self.save_entity。"""

    # ---------------- 功能权限 ----------------
    def func_catalog(self):
        out = []
        for m in IAM_MOD.MENU:
            out.append({
                "module": m["key"], "module_title": m["title"], "icon": m.get("icon", ""),
                "perms": [{"perm": s["perm"], "title": s["title"],
                           "desc": "%s · %s" % (m["title"], s["title"]),
                           "kind": _perm_kind(s["perm"])} for s in m["sub"]],
            })
        out.append({"module": "ext", "module_title": "扩展能力", "icon": "🧩",
                    "perms": [dict(x, kind=_perm_kind(x["perm"])) for x in EXTRA_PERMS]})
        return out

    def func_permissions(self):
        catalog = self.func_catalog()
        roles = self.roles("hq") if hasattr(self, "roles") else []
        role_rows = []
        for r in roles:
            ps = set(r.get("perms") or [])
            checked = {}
            for g in catalog:
                for p in g["perms"]:
                    checked[p["perm"]] = IAM_MOD.has_perm(list(ps), p["perm"])
            role_rows.append({"name": r["name"], "perms": r.get("perms") or [],
                              "perm_count": r.get("perm_count", len(ps)),
                              "users": r.get("users", 0), "builtin": r.get("builtin", False),
                              "checked": checked})
        total = sum(len(g["perms"]) for g in catalog)
        return {"catalog": catalog, "roles": role_rows, "total_perms": total,
                "groups": len(catalog),
                "note": "功能权限决定侧边栏菜单可见性与接口鉴权；勾选保存后立即生效，无需重启。"}

    def save_func_permissions(self, p, user=""):
        items = p.get("items")
        if not items:
            items = [{"name": p.get("name") or p.get("role"),
                      "perms": p.get("perms") or []}]
        saved = []
        for it in items:
            name = str(it.get("name") or it.get("role") or "").strip()
            if not name:
                continue
            perms = it.get("perms") or []
            if isinstance(perms, str):
                perms = [x.strip() for x in perms.replace("，", ",").split(",") if x.strip()]
            self.save_role("hq", {"name": name, "perms": perms}, user)
            saved.append({"name": name, "perms": len(perms)})
        return {"ok": True, "saved": saved,
                "message": "已保存 %d 个角色的功能权限" % len(saved)}

    # ---------------- 数据权限 ----------------
    def _scope_options(self, tenant):
        depts, systems = [], []
        try:
            depts = [d["dept"] for d in self.store.dept_summary(tenant)]
        except Exception:
            pass
        try:
            systems = sorted({s.name for s in self.store.systems(tenant)})
        except Exception:
            pass
        return {"modes": SCOPE_MODES, "depts": depts, "systems": systems,
                "tenants": [{"id": k, "name": v} for k, v in self.iam.tenants.items()],
                "roles": sorted((self.iam.roles or {}).keys()),
                "users": sorted((self.iam.users or {}).keys())}

    def data_scopes(self, tenant="hq"):
        rows = self.iam.scope_rows()
        for r in rows:
            r["mode_label"] = next((m["label"] for m in SCOPE_MODES
                                   if m["value"] == (r.get("mode") or "all")), "全部数据")
            r["targets"] = ("、".join(r.get("depts") or r.get("systems") or
                                      r.get("tenants") or [])) or "不限"
            r["preview"] = self._scope_preview(r, tenant)
        return {"scopes": rows, "options": self._scope_options(tenant),
                "effective": self.iam.data_scope_for("admin", tenant),
                "note": "数据权限按「用户级 > 角色级 > 默认全部」生效；超级管理员不受限。"}

    def _scope_preview(self, scope, tenant):
        """估算该策略可见的系统数、部门数与告警占比，供配置时直观校验。"""
        try:
            systems = self.store.systems(tenant)
        except Exception:
            systems = []
        depts = self.store.dept_summary(tenant) if hasattr(self.store, "dept_summary") else []
        mode = scope.get("mode") or "all"
        ok = [s for s in systems if self.iam.scope_allows(
            scope, dept=getattr(s, "dept", ""), system=getattr(s, "name", ""), tenant=tenant)]
        visible_depts = sorted({getattr(s, "dept", "") for s in ok if getattr(s, "dept", "")})
        total_alerts = sum(d.get("alerts", 0) for d in depts) or 1
        vis_alerts = sum(d.get("alerts", 0) for d in depts
                         if not visible_depts or d.get("dept") in visible_depts)
        return {"systems": len(ok), "systems_total": len(systems),
                "depts": len(visible_depts), "depts_total": len(depts),
                "alert_pct": round(vis_alerts / total_alerts * 100, 1)}

    def save_data_scope(self, p, user=""):
        stype = str(p.get("subject_type") or "role").strip()
        subject = str(p.get("subject") or "").strip()
        mode = str(p.get("mode") or "all").strip()
        if stype not in ("role", "user"):
            raise ValueError("授权对象类型只能是角色或用户")
        if not subject:
            raise ValueError("请选择授权对象")
        if mode not in [m["value"] for m in SCOPE_MODES]:
            raise ValueError("未知的数据范围模式")
        if stype == "role" and subject not in (self.iam.roles or {}):
            raise ValueError("角色不存在：%s" % subject)
        if stype == "user" and subject not in (self.iam.users or {}):
            raise ValueError("用户不存在：%s" % subject)

        def aslist(v):
            if isinstance(v, str):
                return [x.strip() for x in v.replace("，", ",").split(",") if x.strip()]
            return [str(x) for x in (v or []) if str(x).strip()]

        eid = str(p.get("id") or "") or ("dscope:%s:%s" % (stype, subject))
        payload = {
            "id": eid,
            "name": p.get("name") or ("%s · %s" % (subject,
                     next((m["label"] for m in SCOPE_MODES if m["value"] == mode), ""))),
            "subject_type": stype, "subject": subject, "mode": mode,
            "tenants": aslist(p.get("tenants")), "depts": aslist(p.get("depts")),
            "systems": aslist(p.get("systems")),
            "row_limit": int(p.get("row_limit") or 0),
            "enabled": int(bool(p.get("enabled", 1))),
            "note": str(p.get("note") or ""),
            "updated_by": user, "updated": _now(),
        }
        self.save_entity("hq", "data_scope", payload, user)
        self.iam.audit(user, "sys_data_scope_save", subject, module="sys",
                       target=eid)
        return {"ok": True, "id": eid, "message": "数据权限已保存并即时生效"}

    def delete_data_scope(self, p, user=""):
        eid = str(p.get("id") or "")
        if not eid:
            raise ValueError("缺少 id")
        self.delete_entity("hq", "data_scope", eid)
        self.iam.audit(user, "sys_data_scope_delete", eid, module="sys", target=eid)
        return {"ok": True, "message": "数据权限已删除"}

    def toggle_data_scope(self, p, user=""):
        eid = str(p.get("id") or "")
        row = self.entity("hq", "data_scope", eid)
        if not row:
            raise ValueError("数据权限不存在")
        self.save_entity("hq", "data_scope", {"id": eid,
                         "enabled": 0 if int(row.get("enabled") or 0) else 1}, user)
        return {"ok": True, "message": "已切换启用状态"}

    # ---------------- 会话 ----------------
    def admin_sessions(self, user=""):
        now = time.time()
        try:
            rows = self.repo._q("SELECT sid,username,tenant,exp FROM sessions ORDER BY exp DESC")
        except Exception:
            rows = []
        out = []
        for r in rows or []:
            out.append({"sid": str(r.get("sid") or "")[:10] + "…",
                        "full_sid": r.get("sid"), "username": r.get("username"),
                        "tenant": r.get("tenant"),
                        "tenant_name": self.iam.tenants.get(r.get("tenant"), r.get("tenant")),
                        "exp": _fmt(r.get("exp") or 0),
                        "left_min": max(0, int((float(r.get("exp") or 0) - now) / 60)),
                        "status": "有效" if float(r.get("exp") or 0) > now else "已过期",
                        "current": r.get("username") == user})
        return {"sessions": out, "total": len(out),
                "active": sum(1 for x in out if x["status"] == "有效")}

    def kick_session(self, p, user=""):
        sid = str(p.get("sid") or "")
        if not sid:
            raise ValueError("缺少会话标识")
        if sid == p.get("current_sid"):
            raise ValueError("不能踢出当前登录会话")
        self.iam.sessions.delete(sid)
        self.iam.audit(user, "sys_session_kick", sid[:10], module="sys", target=sid[:10])
        return {"ok": True, "message": "会话已下线"}

    # ---------------- 审计统计 ----------------
    def audit_stats(self, tenant="", limit=300):
        try:
            rows = self.repo.list_audit(limit=1000) or []
        except Exception:
            rows = []
        by_module, by_user, by_day = {}, {}, {}
        for r in rows:
            m = r.get("module") or "other"
            u = r.get("username") or "system"
            by_module[m] = by_module.get(m, 0) + 1
            by_user[u] = by_user.get(u, 0) + 1
            ts = float(r.get("ts") or 0)
            day = time.strftime("%m-%d", time.localtime(ts)) if ts else "-"
            by_day[day] = by_day.get(day, 0) + 1
        return {"total": len(rows),
                "by_module": [{"name": k, "value": v} for k, v in
                              sorted(by_module.items(), key=lambda kv: -kv[1])[:8]],
                "by_user": [{"name": k, "value": v} for k, v in
                            sorted(by_user.items(), key=lambda kv: -kv[1])[:8]],
                "by_day": [{"name": k, "value": v} for k, v in
                           sorted(by_day.items())[-14:]],
                "recent": [{"time": _fmt(r.get("ts") or 0),
                            "username": r.get("username") or "system",
                            "action": r.get("action") or "",
                            "module": r.get("module") or "",
                            "target": r.get("target") or "",
                            "detail": str(r.get("detail") or "")[:90]} for r in rows[:limit]]}

    # ---------------- 门户联动 ----------------
    def portal_context(self, user, tenant=None):
        ctx = self.iam.portal_context(user, tenant)
        try:
            ctx["audit_total"] = len(self.repo._q("SELECT 1 FROM audit"))
        except Exception:
            ctx["audit_total"] = 0
        ctx["generated"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        return ctx

    def admin_overview(self, tenant, user=""):
        ov = self.sys_overview(tenant)
        ctx = self.iam.portal_context(user, tenant)
        scopes = self.iam.scope_rows()
        ss = self.admin_sessions(user)
        return {
            "overview": ov, "portal": ctx,
            "stat": {
                "users": ov.get("users", 0), "roles": ov.get("roles", 0),
                "tenants": ov.get("tenants", 0), "orgs": ov.get("orgs", 0),
                "settings": ov.get("settings", 0), "audits": ov.get("audits", 0),
                "sessions": ss["active"], "scopes": len(scopes),
                "perms": ov.get("perms", 0),
            },
            "scope_enabled": sum(1 for x in scopes if x.get("enabled")),
            "checked": [
                {"name": "功能权限", "detail": "可见 %d 个主菜单 / %d 个子菜单" %
                 (ctx["menu_modules"], ctx["menu_subs"]), "status": "已联动"},
                {"name": "数据权限", "detail": ctx["scope"]["label"],
                 "status": "已联动" if ctx["scope"]["mode"] != "all" else "默认全量"},
                {"name": "租户切换", "detail": "可访问 %d 个租户" % len(ctx["accessible_tenants"]),
                 "status": "已联动"},
                {"name": "操作审计", "detail": "累计 %d 条留痕" % ov.get("audits", 0),
                 "status": "已联动"},
            ],
            "note": "本页数据均来自 IAM、会话表与审计表；修改用户/角色/权限后门户侧即时生效。",
        }


def _fmt(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return "-"
