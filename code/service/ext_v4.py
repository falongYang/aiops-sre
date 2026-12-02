# -*- coding: utf-8 -*-
"""平台 V4 能力层：站内信触达 / 值班协同 / 报告快照 / 只读分享。

与 V3 的关系：
  V3 解决「能自动运行、能处置、能找到」，V4 解决「能触达、能协同、能沉淀」：
    - 站内信：告警 / 报告事件按订阅扇出到人，顶栏铃铛红点 + 已读管理；
    - 值班协同：复用 SRE 排班计算当前值班人，告警指派推荐 + 交接班留言；
    - 报告快照：月度告警概览定时快照、历史管理与下载，生成后站内信通知；
    - 只读分享：为任意视图生成带令牌的免登录只读链接，可吊销、可过期。

不新增数据表：消息 / 订阅 / 快照 / 分享全部落通用实体表 ext_entities；
游标与调度状态落 configs。以 Mixin 方式混入 PlatformService，路由 /api/ext/v4/*。
"""
import csv
import io
import json
import random
import time

from service.ext_core import _now, _fmt

LEVEL_RANK = {"紧急": 3, "严重": 2, "一般": 1, "提示": 0}
SUB_TYPES = ("alert", "report", "system")
SHARE_TTL_DEFAULT = 72 * 3600   # 分享链接默认 72 小时
FANOUT_MAX = 120                # 单次扇出处理的告警上限，防积压风暴

_MSG_KIND = "inbox_msg"
_SUB_KIND = "inbox_sub"
_SNAP_KIND = "report_snap"
_SHARE_KIND = "share_link"
_HANDOVER_KIND = "oncall_handover"


def _rank(level):
    return LEVEL_RANK.get(str(level or "").strip(), 0)


def _j(v, default=None):
    if isinstance(v, (list, dict, tuple)) or v is None:
        return v if v is not None else default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


class V4Mixin:
    # ==================== 站内信 ====================
    def _msg_put(self, tenant, mid, name, data):
        """幂等写一条站内信（同 id 覆盖）。"""
        data = dict(data)
        data.setdefault("ts", _now())
        data.setdefault("read", 0)
        self.save_entity(tenant, _MSG_KIND,
                         {"id": mid, "name": name, "enabled": 1, **data})

    def _sub_view(self, tenant, user):
        s = self.entity(tenant, _SUB_KIND, "inbox_sub:%s:%s" % (tenant, user))
        if not s:
            return {"user": user, "min_level": "一般", "systems": [],
                    "types": ["alert", "report"], "enabled": 1}
        s["systems"] = _j(s.get("systems"), []) or []
        s["types"] = _j(s.get("types"), ["alert", "report"]) or ["alert", "report"]
        return s

    def _fanout_targets(self, tenant, etype, system, level):
        """按订阅 + 当值值班人解析一事件的收件人集合。"""
        targets = {}
        if etype == "alert":
            need = _rank(level)
            for s in self.entities(tenant, _SUB_KIND):
                if not s.get("enabled"):
                    continue
                if etype not in (_j(s.get("types"), []) or []):
                    continue
                if need < _rank(s.get("min_level") or "一般"):
                    continue
                systems = _j(s.get("systems"), []) or []
                if systems and system not in systems:
                    continue
                u = str(s.get("user") or "").strip()
                if u:
                    targets[u] = "订阅"
            # 紧急/严重：当值主值班人兜底（未订阅也触达）
            if need >= 2:
                try:
                    oc = self.sre_oncall_current(tenant)
                except Exception:
                    oc = {}
                p = (oc or {}).get("primary") or {}
                who = str(p.get("current") or "").strip()
                if who:
                    targets.setdefault(who, "当值主值班")
        return targets

    def v4_alert_fanout(self, tenant, force=False):
        """增量扇出：把上次游标之后新产生的告警按订阅写成站内信。"""
        cur_key = "v4_alert_cursor:%s" % tenant
        row = self.repo.get_config(cur_key)
        try:
            since = float((row or {}).get("value") or 0)
        except (TypeError, ValueError):
            since = 0
        if since <= 0:
            since = _now() - 600
        try:
            rows = self.repo._q(
                "SELECT id, ts, level, system, title, message FROM ext_alert_events "
                "WHERE tenant=? AND ts>? ORDER BY ts LIMIT %d" % FANOUT_MAX,
                (tenant, since))
        except Exception:
            rows = []
        made = 0
        max_ts = since
        for r in rows or []:
            ts = float(r.get("ts") or 0)
            max_ts = max(max_ts, ts)
            targets = self._fanout_targets(tenant, "alert",
                                           str(r.get("system") or ""),
                                           str(r.get("level") or ""))
            for u, via in targets.items():
                mid = "inb-al-%s-%s" % (r.get("id"), u)
                self._msg_put(tenant, mid,
                              "告警：%s" % (r.get("title") or r.get("id")),
                              {"to_user": u, "type": "alert", "via": via,
                               "level": r.get("level") or "提示",
                               "system": r.get("system") or "",
                               "title": r.get("title") or "",
                               "body": (r.get("message") or "")[:300],
                               "ref": {"module": "alert", "sub": "console",
                                       "params": {"id": r.get("id")}}})
                made += 1
        if rows:
            self.repo.set_config("v4", cur_key, str(max_ts))
        return {"new_alerts": len(rows or []), "messages": made, "since": since}

    def v4_inbox(self, tenant, o):
        u = str(o.get("user") or "").strip()
        rows = []
        for m in self.entities(tenant, _MSG_KIND, limit=1000):
            if str(m.get("to_user") or "") != u:
                continue
            rows.append(m)
        mtype = str(o.get("type") or "").strip()
        read = str(o.get("read") or "").strip()
        q = str(o.get("q") or "").strip().lower()
        out = []
        for m in rows:
            if mtype and m.get("type") != mtype:
                continue
            if read in ("0", "1") and int(m.get("read") or 0) != int(read):
                continue
            if q and q not in json.dumps(
                    {k: m.get(k) for k in ("title", "body", "system", "level")},
                    ensure_ascii=False).lower():
                continue
            m = dict(m)
            try:
                m["time"] = _fmt(float(m.get("ts") or 0))
            except (TypeError, ValueError):
                m["time"] = ""
            out.append(m)
        out.sort(key=lambda x: -float(x.get("ts") or 0))
        limit = int(o.get("limit") or 100)
        unread = sum(1 for m in rows if not int(m.get("read") or 0))
        return {"rows": out[:limit], "total": len(out), "unread": unread,
                "types": list(SUB_TYPES)}

    def v4_bell(self, tenant, o):
        """顶栏铃铛轻量接口：未读数 + 最近 8 条。"""
        r = self.v4_inbox(tenant, {"user": o.get("user"), "limit": 8})
        return {"unread": r["unread"], "top": r["rows"]}

    def v4_inbox_read(self, tenant, p, user):
        mid = str(p.get("id") or "").strip()
        if not mid:
            raise ValueError("缺少消息 id")
        m = self.entity(tenant, _MSG_KIND, mid)
        if not m or str(m.get("to_user") or "") != user:
            raise ValueError("消息不存在或无权操作")
        self.save_entity(tenant, _MSG_KIND,
                         {"id": mid, "name": m.get("name") or mid, "read": 1})
        return {"ok": True}

    def v4_inbox_read_all(self, tenant, p, user):
        n = 0
        for m in self.entities(tenant, _MSG_KIND, limit=1000):
            if str(m.get("to_user") or "") == user and not int(m.get("read") or 0):
                self.save_entity(tenant, _MSG_KIND,
                                 {"id": m["id"], "name": m.get("name") or m["id"],
                                  "read": 1})
                n += 1
        return {"ok": True, "read": n}

    def v4_sub_save(self, tenant, p, user):
        """保存当前用户的站内信订阅（级别下限 / 系统过滤 / 类型）。"""
        sub = self._sub_view(tenant, user)
        lv = str(p.get("min_level") or "").strip()
        if lv and lv not in LEVEL_RANK:
            raise ValueError("级别只能是 紧急/严重/一般/提示")
        systems = p.get("systems")
        if isinstance(systems, str):
            systems = [x.strip() for x in systems.replace("，", ",").split(",") if x.strip()]
        types = p.get("types") or sub.get("types")
        if isinstance(types, str):
            types = [x.strip() for x in types.replace("，", ",").split(",") if x.strip()]
        bad = [x for x in (types or []) if x not in SUB_TYPES]
        if bad:
            raise ValueError("未知订阅类型: %s" % ",".join(bad))
        data = {"user": user, "min_level": lv or sub.get("min_level") or "一般",
                "systems": systems if systems is not None else sub.get("systems") or [],
                "types": types, "enabled": 1}
        self.save_entity(tenant, _SUB_KIND,
                         {"id": "inbox_sub:%s:%s" % (tenant, user),
                          "name": "站内信订阅：%s" % user, **data})
        if self.iam:
            self.iam.audit(user, "v4_sub_save", "min_level=%s systems=%s" %
                           (data["min_level"], len(data["systems"])), module="inbox")
        return {"ok": True, "sub": data}

    def v4_sub_get(self, tenant, o):
        return {"sub": self._sub_view(tenant, str(o.get("user") or ""))}

    # ==================== 值班协同 ====================
    def v4_oncall_now(self, tenant):
        """当前值班 + 最近交接班留言（供告警 360 / 门户首页复用）。"""
        oc = self.sre_oncall_current(tenant)
        notes = [h for h in self.entities(tenant, _HANDOVER_KIND, limit=50)]
        notes.sort(key=lambda x: -float(x.get("ts") or 0))
        return {"oncall": {"primary": (oc or {}).get("primary"),
                           "backup": (oc or {}).get("backup"),
                           "now": (oc or {}).get("now")},
                "handovers": notes[:10]}

    def v4_handover(self, tenant, p, user):
        """交接班留言：留言存档 + 站内信提醒下一班。"""
        note = str(p.get("note") or "").strip()
        if not note:
            raise ValueError("交接班内容不能为空")
        try:
            oc = self.sre_oncall_current(tenant)
        except Exception:
            oc = {}
        primary = ((oc or {}).get("primary") or {})
        nxt = str(primary.get("next") or "").strip()
        hid = "ho-%d" % int(_now() * 1000)
        rec = {"id": hid, "name": "交接班 %s" % _fmt(_now()), "by": user,
               "from": primary.get("current") or user, "next": nxt,
               "note": note[:500], "ts": _now(), "enabled": 1}
        self.save_entity(tenant, _HANDOVER_KIND, rec)
        if nxt:
            self._msg_put(tenant, "inb-ho-%s" % hid,
                          "交接班提醒：%s → %s" % (user, nxt),
                          {"to_user": nxt, "type": "system", "via": "交接班",
                           "level": "提示", "title": "交接班提醒",
                           "body": "%s 留言：%s" % (user, note[:200]),
                           "ref": {"module": "sre", "sub": "oncall"}})
        # 发起人自己也存一份，便于回查交接记录
        if user and user != nxt:
            self._msg_put(tenant, "inb-ho-%s-from" % hid,
                          "交接班留言已发送：%s → %s" % (user, nxt or "下一班"),
                          {"to_user": user, "type": "system", "via": "交接班",
                           "level": "提示", "title": "交接班留言已发送",
                           "body": note[:200],
                           "ref": {"module": "sre", "sub": "oncall"}})
        if self.iam:
            self.iam.audit(user, "v4_handover", note[:120], module="sre")
        return {"ok": True, "next": nxt}

    # ==================== 报告快照 ====================
    def v4_report_snaps(self, tenant, o):
        rows = [s for s in self.entities(tenant, _SNAP_KIND, limit=200)]
        rows.sort(key=lambda x: -float(x.get("ts") or 0))
        return {"rows": rows, "total": len(rows)}

    def v4_report_snap_create(self, tenant, p, user=""):
        from service import reporting as R
        rp = R.MonthlyReport(self.store, self.engine,
                             getattr(self, "tickets", None),
                             getattr(self, "lake", None), self.iam)
        rep = rp.build(tenant)
        month = rep.get("meta", {}).get("month") or time.strftime("%Y-%m")
        sid = "report_snap:%s" % month
        old = self.entity(tenant, _SNAP_KIND, sid) or {}
        rec = {"id": sid, "name": "月度告警快照 %s" % month,
               "month": month, "kpi": rep.get("kpi", {}),
               "top10": rep.get("top10", []), "trend": rep.get("trend", []),
               "byDept": rep.get("byDept", []), "meta": rep.get("meta", {}),
               "ts": _now(), "by": user, "revisions": int(old.get("revisions") or 0) + 1,
               "enabled": 1}
        self.save_entity(tenant, _SNAP_KIND, rec)
        # 订阅了 report 类型的人收站内信
        for s in self.entities(tenant, _SUB_KIND):
            if not s.get("enabled"):
                continue
            if "report" not in (_j(s.get("types"), []) or []):
                continue
            u = str(s.get("user") or "").strip()
            if not u:
                continue
            self._msg_put(tenant, "inb-rp-%s-%s" % (month, u),
                          "月度报告快照已生成：%s" % month,
                          {"to_user": u, "type": "report", "via": "报告订阅",
                           "level": "提示", "title": "月度报告快照 %s" % month,
                           "body": "告警 %d 条，处置率 %.1f%%，可在报表中心下载。" %
                                   (rep.get("kpi", {}).get("totalAlerts", 0),
                                    rep.get("kpi", {}).get("resolveRate", 0.0)),
                           "ref": {"module": "report", "sub": "snaps"}})
        if self.iam:
            self.iam.audit(user or "system", "v4_report_snap",
                           "month=%s" % month, module="report")
        return {"ok": True, "id": sid, "month": month,
                "revisions": rec["revisions"]}

    def v4_report_snap_export(self, tenant, sid, fmt="json"):
        """快照导出：json 为完整快照，csv 为 TOP10 明细。返回 (content, filename, mime)。"""
        snap = self.entity(tenant, _SNAP_KIND, str(sid or "").strip())
        if not snap:
            raise ValueError("快照不存在")
        month = snap.get("month") or "snap"
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["排名", "业务系统", "部门", "告警数", "状态", "健康度"])
            for x in snap.get("top10") or []:
                w.writerow([x.get("rank"), x.get("system"), x.get("dept"),
                            x.get("alerts"), x.get("status"), x.get("health")])
            return (buf.getvalue().encode("utf-8-sig"),
                    "月度告警快照_%s.csv" % month, "text/csv; charset=utf-8")
        body = {k: snap.get(k) for k in ("month", "kpi", "top10", "trend",
                                         "byDept", "meta", "ts", "by")}
        return (json.dumps(body, ensure_ascii=False, indent=1).encode("utf-8"),
                "月度告警快照_%s.json" % month,
                "application/json; charset=utf-8")

    def v4_report_tick(self, tenant):
        """每月 1 日 08~09 时段自动生成当月快照（幂等：按月游标）。"""
        lt = time.localtime()
        if not (lt.tm_mday == 1 and 8 <= lt.tm_hour < 10):
            return {"skipped": "非自动窗口"}
        cur = self.repo.get_config("v4_report_last:%s" % tenant)
        cur_m = (cur or {}).get("value") or ""
        this_m = time.strftime("%Y-%m")
        if cur_m == this_m:
            return {"skipped": "本月已生成"}
        r = self.v4_report_snap_create(tenant, {}, "system")
        self.repo.set_config("v4", "v4_report_last:%s" % tenant, this_m)
        return {"created": r.get("id")}

    # ==================== 只读分享 ====================
    def _share_row(self, tenant, s):
        return {k: s.get(k) for k in ("token", "module", "sub", "title",
                                      "by", "ts", "expires", "revoked")}

    def v4_share_create(self, tenant, p, user):
        module = str(p.get("module") or "").strip()
        sub = str(p.get("sub") or "").strip()
        if not module or not sub:
            raise ValueError("缺少 module / sub")
        if not self.iam or not self.iam.check(user, "ext:admin"):
            raise ValueError("无分享权限（需 ext:admin）")
        ttl = max(0, int(p.get("ttl_hours") if p.get("ttl_hours") is not None
                         else 72)) * 3600
        token = "%s%s" % (time.strftime("%y%m%d%H%M"),
                          "".join(random.choice("abcdefghjkmnpqrstuvwxyz23456789")
                                  for _ in range(8)))
        rec = {"id": "share:%s" % token, "name": "分享 %s/%s" % (module, sub),
               "token": token, "module": module, "sub": sub,
               "title": str(p.get("title") or "%s / %s" % (module, sub)),
               "tenant": tenant, "by": user, "ts": _now(),
               "expires": (_now() + ttl) if ttl > 0 else 0,
               "revoked": 0, "enabled": 1}
        self.save_entity(tenant, _SHARE_KIND, rec)
        if self.iam:
            self.iam.audit(user, "v4_share_create", "%s/%s token=%s" %
                           (module, sub, token), module="share")
        return {"ok": True, "token": token,
                "url": "/share-view.html?token=%s" % token,
                "expires": rec["expires"]}

    def v4_share_list(self, tenant, o):
        rows = [self._share_row(tenant, s)
                for s in self.entities(tenant, _SHARE_KIND, limit=300)]
        rows.sort(key=lambda x: -float(x.get("ts") or 0))
        return {"rows": rows, "total": len(rows)}

    def v4_share_revoke(self, tenant, p, user):
        token = str(p.get("token") or "").strip()
        if not token:
            raise ValueError("缺少 token")
        s = self.entity(tenant, _SHARE_KIND, "share:%s" % token)
        if not s:
            raise ValueError("分享不存在")
        self.save_entity(tenant, _SHARE_KIND,
                         {"id": "share:%s" % token,
                          "name": s.get("name") or token, "revoked": 1})
        if self.iam:
            self.iam.audit(user, "v4_share_revoke", token, module="share")
        return {"ok": True}

    def v4_share_resolve(self, token):
        """免登录解析分享令牌：校验有效性并返回分享元信息（视图由 api.py 的 factory 构建）。"""
        token = str(token or "").strip()
        if not token:
            raise ValueError("缺少 token")
        r = self.repo.cmdb_get("ext_entities", "share:%s" % token)
        if not r:
            return {"ok": False, "error": "分享不存在或已删除"}
        data = _j(r.get("data"), {}) or {}
        rec = dict(data)
        rec.update({k: v for k, v in r.items()
                    if k not in ("data",) and v is not None})
        if int(rec.get("revoked") or 0):
            return {"ok": False, "error": "分享已被吊销"}
        exp = float(rec.get("expires") or 0)
        if exp and exp < _now():
            return {"ok": False, "error": "分享已过期"}
        return {"ok": True, "token": token,
                "title": rec.get("title") or "%s / %s" % (rec.get("module"), rec.get("sub")),
                "module": str(rec.get("module")), "sub": str(rec.get("sub")),
                "tenant": str(rec.get("tenant") or "hq"), "by": rec.get("by"),
                "created": _fmt(float(rec.get("ts") or 0))}

    # ==================== 后台 tick 与 API 分派 ====================
    def v4_tick(self, tenant):
        out = {}
        try:
            out["fanout"] = self.v4_alert_fanout(tenant)
        except Exception as e:
            out["fanout"] = {"error": str(e)[:120]}
        try:
            out["report"] = self.v4_report_tick(tenant)
        except Exception as e:
            out["report"] = {"error": str(e)[:120]}
        return out

    def v4_api_get(self, path, qs, session):
        if not path.startswith("/api/ext/v4/"):
            return None
        t = session["tenant"]
        o = {k: (v[0] if isinstance(v, list) and v else v) for k, v in (qs or {}).items()}
        o["user"] = session.get("user", "")
        if path == "/api/ext/v4/inbox":
            return 200, self.v4_inbox(t, o)
        if path == "/api/ext/v4/bell":
            return 200, self.v4_bell(t, o)
        if path == "/api/ext/v4/sub":
            return 200, self.v4_sub_get(t, o)
        if path == "/api/ext/v4/oncall/now":
            return 200, self.v4_oncall_now(t)
        if path == "/api/ext/v4/report/snaps":
            return 200, self.v4_report_snaps(t, o)
        if path == "/api/ext/v4/share/list":
            return 200, self.v4_share_list(t, o)
        return 404, {"error": "未知 V4 接口: %s" % path}

    def v4_api_post(self, path, p, session):
        if not path.startswith("/api/ext/v4/"):
            return None
        t, u = session["tenant"], session["user"]
        p = p or {}
        p.setdefault("user", u)
        if path == "/api/ext/v4/inbox/read":
            return 200, self.v4_inbox_read(t, p, u)
        if path == "/api/ext/v4/inbox/read_all":
            return 200, self.v4_inbox_read_all(t, p, u)
        if path == "/api/ext/v4/inbox/fanout":
            return 200, self.v4_alert_fanout(t, bool(p.get("force")))
        if path == "/api/ext/v4/sub/save":
            return 200, self.v4_sub_save(t, p, u)
        if path == "/api/ext/v4/oncall/handover":
            return 200, self.v4_handover(t, p, u)
        if path == "/api/ext/v4/report/snap/create":
            return 200, self.v4_report_snap_create(t, p, u)
        if path == "/api/ext/v4/share/create":
            return 200, self.v4_share_create(t, p, u)
        if path == "/api/ext/v4/share/revoke":
            return 200, self.v4_share_revoke(t, p, u)
        return 404, {"error": "未知 V4 接口: %s" % path}
