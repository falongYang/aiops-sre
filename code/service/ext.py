# -*- coding: utf-8 -*-
"""平台扩展服务统一入口：组合核心/告警智能/系统管理三个能力层，并对外提供 API 分派。

/api/ext/* 的所有读操作需要 ext:read，写操作需要 ext:admin；
外部系统推送（alert/push、log/push）走独立令牌鉴权，见 api.py。
"""
import json
import time

from service.ext_core import CoreMixin, LOG_INGEST_KINDS, ALERT_INGEST_KINDS, \
    METRIC_DEFS, LOG_LEVELS, LEVELS, _fmt, _now
from service.ext_alert import AlertMixin
from service.ext_sysadmin import SysMixin
from service.ext_sre import SREMixin
from service.sre_pilot import PREFIX as SRE_PILOT_PREFIX, Pilot
from service.config_center import ConfigCenterMixin
from service.workbench import WorkbenchMixin
from service.admin_ext import AdminMixin
from service.health_engine import HealthMixin
from service.task_center import TaskCenterMixin
from service.archive_hub import ArchiveMixin
from service.log_hub import LogHubMixin
from service.log_ai import LogAIMixin
from service.report_hub import ReportHubMixin
from service.screen_3d import Screen3DMixin
from service.ext_v2 import V2Mixin
from service.ext_v3 import V3Mixin
from service.ext_v4 import V4Mixin
from service.llm import LLMEngine
from service.ai_hub import AIHubMixin
from service.notify import NotifyService
from service.ticket import TicketWorkflow


def _q(qs, key, default=""):
    v = qs.get(key)
    if isinstance(v, list):
        v = v[0] if v else default
    return v if v not in (None, "") else default


def _num(v, default=0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


class PlatformService(CoreMixin, AlertMixin, SysMixin, SREMixin, ConfigCenterMixin,
                      WorkbenchMixin, AdminMixin, HealthMixin, TaskCenterMixin,
                      ArchiveMixin, LogHubMixin, LogAIMixin, ReportHubMixin, V2Mixin,
                      V3Mixin, V4Mixin, Screen3DMixin, AIHubMixin):
    def __init__(self, repo, store, cmdb=None, engine=None, iam=None,
                 dataflow=None, llm=None):
        self.repo = repo
        self.store = store
        self.cmdb = cmdb
        self.engine = engine
        self.iam = iam
        self.dataflow = dataflow
        self.llm = llm or LLMEngine(repo)
        self.notify = NotifyService(repo)
        self.tickets = TicketWorkflow(repo)
        self.last_tick = 0
        self.sre_pilot = Pilot(self)
        # R4：ITSM 服务台与 SRE 可靠性扩展。局部导入避免与 Mixin 形成循环依赖。
        from service.itsm import ItsmService
        from service.sre_ext import SREExtService
        self.itsm = ItsmService(repo, iam=iam, platform=self)
        self.sre_ext = SREExtService(platform=self)
        self.itsm.ensure()
        self.sre_ext.ensure()
        # R6：电信契合缺口补齐——重保/告警治理/数据接入/安全合规四服务。
        # 命名即跨服务探测协议：alertgov/ingest 经 platform.assurance、
        # platform.alertgov、platform.ingest 动态探测，勿改名。
        from service.assurance import AssuranceService
        from service.alertgov import AlertGovService
        from service.ingest_ext import IngestService
        from service.security_ext import SecurityService
        self.assurance = AssuranceService(repo, iam=iam, platform=self)
        self.alertgov = AlertGovService(repo, iam=iam, platform=self)
        self.ingest = IngestService(repo, iam=iam, platform=self)
        self.security = SecurityService(repo, iam=iam, platform=self)
        for _svc in (self.assurance, self.alertgov, self.ingest, self.security):
            _svc.ensure()

    # ==================== 后台周期任务 ====================
    def tick(self, force=False):
        """由 server 后台线程周期调用：日志告警规则求值 + 可选自动增量接入。"""
        now = _now()
        if not force and now - self.last_tick < 60:
            return None
        self.last_tick = now
        out = {}
        for tenant in (self.store.tenant_systems or {"hq": None}):
            try:
                out[tenant] = self.run_log_rules(tenant, "system")
            except Exception as e:
                out[tenant] = {"error": str(e)[:120]}
        auto = self.repo.get_config("ext_auto_ingest") or {}
        if str(auto.get("value") or "0") in ("1", "true", "on"):
            for tenant in (self.store.tenant_systems or {"hq": None}):
                try:
                    srcs = [s for s in self.entities(tenant, "log_source") if s.get("enabled")]
                    if srcs:
                        self.log_ingest(tenant, srcs[0]["id"], 5, "system")
                except Exception:
                    pass
        # 统一任务中心调度（到期任务自动执行，失败不影响主循环）
        for tenant in (self.store.tenant_systems or {"hq": None}):
            try:
                out.setdefault(tenant, {})["tasks"] = self.task_tick(tenant)
            except Exception as e:
                out.setdefault(tenant, {})["tasks"] = {"error": str(e)[:120]}
        # V3 接入调度：按配置间隔周期真实接入，失败隔离在单租户内
        for tenant in (self.store.tenant_systems or {"hq": None}):
            try:
                out.setdefault(tenant, {})["ingest"] = self.v3_ingest_tick(tenant)
            except Exception as e:
                out.setdefault(tenant, {})["ingest"] = {"error": str(e)[:120]}
        # V4 协同触达：告警站内信扇出 + 月报定时快照
        for tenant in (self.store.tenant_systems or {"hq": None}):
            try:
                out.setdefault(tenant, {})["v4"] = self.v4_tick(tenant)
            except Exception as e:
                out.setdefault(tenant, {})["v4"] = {"error": str(e)[:120]}
        for tenant in self.repo.list_tenants():
            tid = tenant["id"]
            self.sre_pilot.tick(tid)
            self.sre_pilot.notifications.drain(tid, self.sre_pilot.clock(), 'sre-scheduler')
            # R4：SLA/自动关闭与多级升级调度；单租户失败不影响主循环
            try:
                out.setdefault(tid, {})["itsm"] = self.itsm.tick(tid)
            except Exception as e:
                out.setdefault(tid, {})["itsm"] = {"error": str(e)[:120]}
            try:
                out.setdefault(tid, {})["sre_ext"] = self.sre_ext.tick(tid)
            except Exception as e:
                out.setdefault(tid, {})["sre_ext"] = {"error": str(e)[:120]}
            # R6：重保状态流转（draft→active→closed）与治理统计聚合
            for _name, _svc in (("assurance", self.assurance),
                                ("alertgov", self.alertgov)):
                try:
                    out.setdefault(tid, {})[_name] = _svc.tick(tid)
                except Exception as e:
                    out.setdefault(tid, {})[_name] = {"error": str(e)[:120]}
        return out

    # ==================== AI 配置 ====================
    def ai_config(self, tenant):
        return self.llm.config()

    def ai_save_config(self, payload):
        return self.llm.save_config(payload or {})

    def ai_test(self):
        if not (self.llm and self.llm.available()):
            return {"ok": False, "msg": "未配置大模型端点或密钥"}
        try:
            parsed, meta = self.llm.chat_json(
                "你是监控系统助手，请确认链路连通。", json.dumps({"ping": True}))
            return {"ok": True, "msg": "连通成功（%s，耗时 %ss）" % (
                meta.get("model"), meta.get("elapsed")), "meta": meta}
        except Exception as e:
            return {"ok": False, "msg": "连通失败: %s" % str(e)[:160]}

    # ==================== 通知路由 ====================
    def notify_channels(self, tenant):
        return {"channels": self.notify.list_channels()}

    def notify_add_channel(self, p, user=""):
        cid = p.get("id")
        if cid and cid in self.notify.channels:
            self.notify.update_channel(cid, {k: p[k] for k in
                ("name", "ctype", "enabled", "config") if k in p})
            return {"ok": True, "channel": self.notify.channels.get(cid)}
        ch = self.notify.add_channel(
            p.get("name") or "未命名渠道", p.get("ctype", "邮件"),
            p.get("config") or {}, bool(p.get("enabled", True)))
        return {"ok": True, "channel": ch}

    def notify_delete_channel(self, p, user=""):
        return {"ok": self.notify.delete_channel(p.get("id"))}

    def notify_test_channel(self, p):
        return self.notify.test_channel(p.get("id"))

    def notify_subs(self, tenant):
        return {"subs": self.notify.list_subs(),
                "channels": self.notify.list_channels()}

    def notify_add_sub(self, p, user=""):
        sid = p.get("id")
        fields = ("name", "rule_id", "rule_name", "channel_id", "receiver",
                  "level_filter", "enabled", "freq")
        if sid and sid in self.notify.subs:
            self.notify.update_sub(sid, {k: p[k] for k in fields if k in p})
            return {"ok": True, "sub": self.notify.subs.get(sid)}
        s = self.notify.add_sub(
            p.get("name") or "订阅策略", p.get("rule_id", ""), p.get("rule_name", ""),
            p.get("channel_id", ""), p.get("receiver", ""),
            p.get("level_filter", "all"), bool(p.get("enabled", True)),
            p.get("freq", "实时"))
        return {"ok": True, "sub": s}

    def notify_delete_sub(self, p, user=""):
        return {"ok": self.notify.delete_sub(p.get("id"))}

    def notify_toggle_sub(self, p, user=""):
        return {"ok": self.notify.toggle_sub(p.get("id"), bool(p.get("enabled")))}

    def notify_notifications(self, tenant):
        return {"notifications": self.notify.list_notifications(tenant, 200)}

    def notify_dispatch(self, tenant, user=""):
        alerts = self.alert_events(tenant, {"since": _now() - 3600, "state": "firing"})
        made = self.notify.on_alert(tenant, alerts)
        return {"ok": True, "matched_alerts": len(alerts), "notifications": made,
                "message": "已对 %d 条活跃告警执行订阅匹配，生成 %d 条通知记录" % (
                    len(alerts), made)}

    # ==================== 工单 ====================
    def ticket_list(self, tenant):
        return {"tickets": self.tickets.list(tenant)}

    def ticket_create(self, tenant, p, user=""):
        t = self.tickets.create(
            tenant, p.get("title") or "未命名工单", p.get("system") or "-",
            p.get("level") or "一般", p.get("owner") or user or "系统",
            p.get("alert_id"))
        if self.iam:
            self.iam.audit(user, "ticket_create", "id=%s" % t.id, module="ticket")
        return {"ok": True, "ticket": t.to_dict()}

    def ticket_transition(self, tenant, p, user=""):
        ok, msg = self.tickets.transition(p.get("id"), p.get("to"), user)
        if not ok:
            raise ValueError(msg)
        t = self.tickets.tickets.get(p.get("id"))
        return {"ok": True, "ticket": t.to_dict() if t else {}}

    def ticket_from_alert(self, tenant, p, user=""):
        t = self.tickets.create(
            tenant, p.get("title") or "告警处置工单", p.get("system") or "-",
            p.get("level") or "严重", user or "系统", p.get("alert_id"))
        if self.iam:
            self.iam.audit(user, "ticket_from_alert", "id=%s" % t.id, module="ticket")
        return {"ok": True, "ticket": t.to_dict()}

    # ==================== R4 工作台聚合 ====================
    def itsm_workbench_block(self, tenant, user=""):
        """ITSM 工作台块：我的待办 / 队列积压 / SLA 风险 / 今日关闭。"""
        empty = {"my_todo": 0, "queue_backlog": 0, "sla_risk": 0,
                 "closed_today": 0, "todo_items": []}
        itsm = getattr(self, "itsm", None)
        if itsm is None:
            return empty
        try:
            who = user or "system"
            meta = itsm.meta(tenant, who)
            mine = itsm.my(tenant, who)
            stats = itsm.stats(tenant, who)
            queues = itsm.queues(tenant, who)
            today = str(meta.get("now") or "")[:10]
            closed_today = 0
            if today:
                rows = self.repo._q(
                    "SELECT closed_at FROM itsm_tickets WHERE tenant=? AND status='closed'",
                    (tenant,))
                closed_today = sum(1 for row in rows
                                   if str(row.get("closed_at") or "").startswith(today))
            todo_items = [{
                "id": item.get("id"), "code": item.get("code"),
                "title": item.get("title"), "priority": item.get("priority"),
                "sla": ((item.get("sla") or {}).get("resolve") or {}).get("state"),
                "url": "/itsm-console?tab=tickets&ticket=%s&solo=ITSM" % (
                    item.get("id") or ""),
            } for item in (mine.get("todo") or [])[:5]]
            return {
                "my_todo": int((mine.get("counts") or {}).get("todo") or 0),
                "queue_backlog": sum(int(q.get("open_count") or 0) for q in queues),
                "sla_risk": int(stats.get("overdue") or 0),
                "closed_today": closed_today,
                "todo_items": todo_items,
            }
        except Exception:
            return empty

    def sre_workbench_block(self, tenant):
        """SRE 工作台块：P1 事故 / 待确认升级 / SLO 风险。"""
        empty = {"p1_incidents": 0, "pending_escalations": 0, "slo_risks": 0,
                 "p1_items": [], "escalation_items": [], "slo_items": []}
        ext = getattr(self, "sre_ext", None)
        if ext is None:
            return empty
        try:
            data = ext.workbench_cards(tenant)
            summary = data.get("summary") or {}
            return {
                "p1_incidents": int(summary.get("p1_incidents") or 0),
                "pending_escalations": int(summary.get("pending_escalations") or 0),
                "slo_risks": int(summary.get("slo_risks") or 0),
                "p1_items": list(data.get("p1_incidents") or [])[:5],
                "escalation_items": list(data.get("pending_escalations") or [])[:5],
                "slo_items": list(data.get("slo_risks") or [])[:5],
            }
        except Exception:
            return empty

    # ==================== 统一工作台 ====================
    def workbench(self, tenant, user=""):
        logs = self.log_stats(tenant)
        mt = self.metric_tree(tenant)
        events = self.alert_events(tenant, {"since": _now() - 24 * 3600})
        clusters = self.clusters(tenant)
        pending_clusters = [c for c in clusters if (c.get("state") or "待处理") in ("待处理", "", None)]
        impact = self.impact_reports(tenant, 30)
        pending_impact = [r for r in impact if r.get("level") in ("高风险", "中风险")]
        alert_srcs = self.entities(tenant, "alert_source")
        disabled_srcs = [s for s in alert_srcs if not s.get("enabled")]
        subs = self.notify.list_subs()
        enabled_subs = [s for s in subs if s.get("enabled")]
        tickets = self.tickets.list(tenant)
        open_tickets = [t for t in tickets if t.get("status") in ("待处理", "处理中")]
        lv = self.level_suggest(tenant)
        top_sys = sorted(lv["items"], key=lambda x: -x["events"])[:8]
        audits = self.audits(tenant, 10)
        # SRE 概览
        self.sre_seed(tenant)
        slos = self.sre_slos(tenant)["slos"]
        breached = [s for s in slos if s.get("status") in ("预算耗尽", "高风险")]
        rel = self.sre_reliability(tenant, 30)
        inc = self.sre_incidents(tenant, {"status": "处理中"})
        auto_runs = self.sre_auto_records(tenant, 20)
        todos = [
            {"name": "待处理工单", "count": len(open_tickets), "link": "ticket-list"},
            {"name": "高/中风险影响面报告待确认", "count": len(pending_impact), "link": "cmdb-impact"},
            {"name": "待处理告警簇", "count": len(pending_clusters), "link": "alert-smart"},
            {"name": "未配置通知订阅", "count": max(0, 1 - len(enabled_subs)), "link": "notify-subs"},
            {"name": "未启用告警源", "count": len(disabled_srcs), "link": "alert-sources"},
            {"name": "SLO 风险待关注", "count": len(breached), "link": "sre-slo"},
            {"name": "处理中事故", "count": len(inc.get("incidents", [])), "link": "sre-incidents"},
        ]
        return {
            "cards": {
                "logs": {"total": logs.get("total"), "errors": logs.get("errors"),
                         "sources": logs.get("sources")},
                "metrics": mt.get("stats"),
                "alerts": {"events": len(events), "clusters": len(clusters),
                           "sources": len(alert_srcs)},
                "cmdb": {"cis": len(self.cmdb.cis(tenant)) if self.cmdb else 0,
                         "rels": len(self.cmdb.rels(tenant)) if self.cmdb else 0},
                "tickets": {"open": len(open_tickets), "total": len(tickets)},
                "notify": {"channels": len(self.notify.list_channels()),
                           "subs": len(enabled_subs)},
                "sre": {"slos": len(slos), "breached": len(breached),
                        "mttr_min": rel.get("mttr_min"), "open_incidents": len(inc.get("incidents", [])),
                        "auto_runs": len(auto_runs.get("records", []))},
            },
            "todos": todos,
            "top_systems": top_sys,
            "recent_activity": audits,
            "ai_status": "已接入" if (self.llm and self.llm.available()) else "离线降级",
            "capabilities": self.overview(tenant)["capabilities"],
            "itsm": self.itsm_workbench_block(tenant, user),
            "sre": self.sre_workbench_block(tenant),
        }

    def workbench_v2(self, tenant, days=None, force=False, username=None):
        """在既有工作台聚合上追加 ITSM 与 SRE 扩展卡片，不改原契约。"""
        data = super().workbench_v2(tenant, days=days, force=force,
                                    username=username)
        if isinstance(data, dict):
            data["itsm"] = self.itsm_workbench_block(tenant, username or "")
            data["sre"] = self.sre_workbench_block(tenant)
        return data

    # ==================== 概览 ====================
    def overview(self, tenant):
        log = self.log_stats(tenant)
        mt = self.metric_tree(tenant)
        alerts = self.alert_events(tenant, {"since": _now() - 24 * 3600})
        clusters = self.clusters(tenant, kind=None)
        return {
            "logs": log, "metrics": mt["stats"],
            "alerts": {"events": len(alerts),
                       "sources": len(self.entities(tenant, "alert_source")),
                       "policies": len(self.entities(tenant, "compress_policy")),
                       "clusters": len(clusters),
                       "rca_reports": len(self.rca_reports(tenant, limit=200))},
            "cmdb": {"cis": len(self.cmdb.cis(tenant)) if self.cmdb else 0,
                     "rels": len(self.cmdb.rels(tenant)) if self.cmdb else 0,
                     "impact_reports": len(self.impact_reports(tenant, limit=200))},
            "sys": self.sys_overview(tenant),
            "capabilities": [
                {"name": "变更影响面分析", "status": "可用"},
                {"name": "告警根因定位", "status": "可用"},
                {"name": "拓扑大屏组件", "status": "可用"},
                {"name": "告警接入/压缩/升降级/聚类", "status": "可用"},
                {"name": "日志检索/接入/规则", "status": "可用"},
                {"name": "指标体系/查询/分析", "status": "可用"},
                {"name": "机构/用户/角色/租户", "status": "可用"},
                {"name": "大模型增强", "status": "已接入" if self.llm.available() else "离线降级"},
                {"name": "SLI/SLO/错误预算", "status": "可用"},
                {"name": "可靠性与 DORA 指标", "status": "可用"},
                {"name": "自动化剧本与自愈", "status": "可用"},
                {"name": "事故管理", "status": "可用"},
            ]}

    # ==================== R4 分派辅助 ====================
    @staticmethod
    def _query_payload(qs):
        out = {}
        for key, value in dict(qs or {}).items():
            out[key] = value[0] if isinstance(value, (list, tuple)) and value else value
        return out

    def _itsm_dispatch(self, method, path, payload, tenant, user):
        from service.itsm import ItsmError
        action = path.split("?", 1)[0][len("/api/ext/itsm/"):].strip("/")
        try:
            return 200, self.itsm.handle(method, action, tenant, user, payload)
        except ItsmError as exc:
            return exc.status, {"error": str(exc), "code": exc.code}

    def _sre_route(self, path):
        route = path[len("/api/ext/sre/"):].split("?", 1)[0].strip("/")
        return route

    # ==================== GET ====================
    def api_get(self, path, qs, session):
        tenant, user = session["tenant"], session["user"]
        g = lambda k, d="": _q(qs, k, d)
        if path.startswith("/api/ext/itsm/"):
            return self._itsm_dispatch("GET", path, self._query_payload(qs),
                                       tenant, user)
        # R6：电信契合四服务 GET 分派（path 形如 /api/ext/assurance/plans）
        for _prefix, _svc in (("/api/ext/assurance/", self.assurance),
                              ("/api/ext/alertgov/", self.alertgov),
                              ("/api/ext/ingest/", self.ingest),
                              ("/api/ext/security/", self.security)):
            if path.startswith(_prefix):
                return _svc.api_get(tenant, path, self._query_payload(qs))
        if path.startswith("/api/ext/sre/"):
            from service.sre_ext import GET_ROUTES
            if self._sre_route(path) in GET_ROUTES:
                return self.sre_ext.api_get(tenant, path, self._query_payload(qs))
        if path.startswith(SRE_PILOT_PREFIX):
            # Stage 31-39: forward only non-empty extra keys so a blank query
            # param never reaches a strict identifier/int validator (missing
            # means default/unknown, never an invented value). "sli" moved out
            # of the base dict for the same reason.
            extra = {k: g(k) for k in (
                "sli", "kind", "cost", "bucket_seconds", "forecast_days",
                "capacity", "unit_cost_per_request", "window", "z_threshold",
                "slope_threshold", "ref", "useful", "scenario_id",
                "federation_id", "endpoint", "api_version", "endpoint_path",
                "api_method", "credential_ref", "template_id", "question") if g(k) != ""}
            return 200, self.sre_pilot.handle("GET", path[len(SRE_PILOT_PREFIX):], tenant,
                                              user, {"service": g("service"), "month": g("month"),
                                                     "source": g("source"), "from": g("from"), "to": g("to"),
                                                     **{k:g(k) for k in ("lifecycle","owner","environment","label_key","label_value","limit","cursor","include_archived", "window_mode","days","timezone","as_of","history","request_id","expected_version","reason","month","step_seconds","fingerprint","provider","delivery_id","book","run_id","version","scope","credential_id","permit_id","window_days","snapshot_id","report_id","category","plan_id","experiment_id")}, **extra})

        # 报表中心「汇总图表中心」：聚合各业务模块的原始汇总图表
        if path == "/api/ext/report/charts":
            factory = getattr(self, "factory", None)
            if factory is None:
                return 503, {"error": "视图工厂未启用"}
            return 200, factory.report_chart_groups(user, tenant)

        # V2（接入 / 检索 / 规则 / 趋势 / 导出）与 V3（调度 / 告警处置 / 检索 / 文档）
        # 能力层优先分派，路径前缀互不重叠，旧 /api/ext/* 路由完全不动。
        v2 = self.v2_api_get(path, qs, session)
        if v2 is not None:
            return v2
        v3 = self.v3_api_get(path, qs, session)
        if v3 is not None:
            return v3
        v4 = self.v4_api_get(path, qs, session)
        if v4 is not None:
            return v4

        if path == "/api/ext/overview":
            return 200, {"overview": self.overview(tenant)}
        if path == "/api/ext/catalog":
            return 200, {"log_ingest_kinds": LOG_INGEST_KINDS,
                         "alert_ingest_kinds": ALERT_INGEST_KINDS,
                         "log_levels": list(LOG_LEVELS), "alert_levels": list(LEVELS),
                         "metric_domains": sorted({d[2] for d in METRIC_DEFS}),
                         "change_types": ["配置变更", "版本升级", "服务重启", "下线迁移",
                                          "扩容", "数据库变更"]}
        # 统一下钻映射（T2）：module/sub → 侧栏入口（合并子键重定向）+ 标题。
        # 前端 DrillSpec 导航时以本表为准，不再依赖命名猜测（pickDetailSub 退役）。
        if path == "/api/ext/catalog/drillmap":
            from service.iam import MENU_SECTIONS, MENU_TITLES, MENU_ALIASES
            entries = {}
            for target, keys in MENU_SECTIONS.items():
                for k in keys:
                    entries[k] = {"target": target,
                                  "title": MENU_TITLES.get(k, target)}
            return 200, {"entries": entries, "aliases": MENU_ALIASES,
                         "titles": MENU_TITLES}
        # ---------- 告警 ----------
        if path == "/api/ext/alert/sources":
            return 200, {"sources": self.alert_sources(tenant), "kinds": ALERT_INGEST_KINDS}
        if path == "/api/ext/alert/events":
            ev = self.alert_events(tenant, {"since": g("since") or 0, "until": g("until") or 0,
                                            "system": g("system"), "level": g("level"),
                                            "state": g("state")})
            return 200, {"events": ev[:int(_num(g("limit"), 300))], "total": len(ev)}
        if path == "/api/ext/alert/policies":
            return 200, {"policies": self.entities(tenant, "compress_policy"),
                         "algorithms": [
                             {"key": "dedup", "name": "指纹去重", "desc": "相同指纹合并"},
                             {"key": "time_window", "name": "时间窗口聚合", "desc": "时间桶聚合"},
                             {"key": "similarity", "name": "语义相似收敛", "desc": "Jaccard 相似度"},
                             {"key": "topology", "name": "拓扑根因收敛", "desc": "沿 CMDB 依赖收敛"}]}
        if path == "/api/ext/alert/clusters":
            return 200, {"clusters": self.clusters(tenant, g("kind") or None)[:200]}
        if path == "/api/ext/alert/levels":
            return 200, self.level_suggest(tenant)
        if path == "/api/ext/alert/rca":
            return 200, self.rca(tenant, target=g("target"), alert_id=g("alert_id"),
                                 text=g("text"), use_llm=g("llm", "1") != "0", user=user)
        if path == "/api/ext/alert/rca/reports":
            return 200, {"reports": self.rca_reports(tenant, int(_num(g("limit"), 30)))}
        # ---------- 影响面 / 拓扑 ----------
        if path == "/api/ext/impact":
            rep = self.impact_analysis(tenant, ci_name=g("ci"), ci_id=g("ci_id"),
                                       change_type=g("change_type", "版本升级"),
                                       depth=int(_num(g("depth"), 2)), user=user)
            return 200, {"report": rep}
        if path == "/api/ext/impact/reports":
            return 200, {"reports": self.impact_reports(tenant, int(_num(g("limit"), 30)))}
        if path == "/api/ext/topology":
            return 200, {"topology": self.topo_component(tenant, {
                "mode": g("mode", "global"), "ci": g("ci"), "dept": g("dept"),
                "depth": g("depth", "1"), "model": g("model")})}
        # ---------- 日志 ----------
        if path == "/api/ext/log/query":
            res = self.log_query(tenant, {
                "q": g("q") or g("query"), "level": g("level"), "system": g("system"),
                "source": g("source"), "since": _num(g("since"), 0),
                "until": _num(g("until"), 0), "limit": g("limit", "100"),
                "offset": g("offset", "0")})
            return 200, res
        if path == "/api/ext/log/stats":
            return 200, {"stats": self.log_stats(tenant)}
        if path == "/api/ext/log/sources":
            return 200, {"sources": self.entities(tenant, "log_source"),
                         "kinds": LOG_INGEST_KINDS}
        if path == "/api/ext/log/batches":
            rows = self.entities(tenant, "log_batch", limit=500)
            rows.sort(key=lambda x: -(x.get("created") or 0))
            return 200, {"batches": rows[:int(_num(g("limit"), 50))]}
        if path == "/api/ext/log/rules":
            return 200, {"rules": self.entities(tenant, "log_rule")}
        # ---------- 指标 ----------
        if path == "/api/ext/metric/tree":
            return 200, self.metric_tree(tenant)
        if path == "/api/ext/metric/objects":
            return 200, {"objects": self.metric_objects(
                tenant, g("kind"), g("q"), int(_num(g("limit"), 500)))}
        if path == "/api/ext/metric/query":
            return 200, self.metric_query(tenant, {
                "object_id": g("object_id"), "metric_key": g("metric_key"),
                "hours": int(_num(g("hours"), 24))})
        if path == "/api/ext/metric/analysis":
            return 200, self.metric_analysis(tenant, g("mode", "overview"), {
                "object_id": g("object_id"), "metric_key": g("metric_key"),
                "metric_a": g("metric_a"), "metric_b": g("metric_b"),
                "hours": int(_num(g("hours"), 24)),
                "limit": int(_num(g("limit"), 20))})
        # ---------- 系统管理 ----------
        if path == "/api/ext/sys/overview":
            return 200, {"overview": self.sys_overview(tenant)}
        if path == "/api/ext/sys/orgs":
            return 200, {"orgs": self.orgs(tenant), "tree": self.org_tree(tenant)}
        if path == "/api/ext/sys/users":
            return 200, {"users": self.users(tenant, user)}
        if path == "/api/ext/sys/roles":
            return 200, {"roles": self.roles(tenant), "catalog": self.permission_catalog()}
        if path == "/api/ext/sys/tenants":
            return 200, {"tenants": self.tenants(tenant)}
        if path == "/api/ext/sys/settings":
            return 200, {"settings": self.settings(tenant, g("grp", "sys")),
                         "all": self.repo.list_configs()}
        if path == "/api/ext/sys/audits":
            return 200, {"audits": self.audits(tenant, int(_num(g("limit"), 200)),
                                               g("module"), g("q"))}
        # ---------- 系统治理：功能权限 / 数据权限 / 会话 / 审计统计 ----------
        if path == "/api/ext/sys/admin/overview":
            return 200, self.admin_overview(tenant, user)
        if path == "/api/ext/sys/func_permissions":
            return 200, self.func_permissions()
        if path == "/api/ext/sys/data_scopes":
            return 200, self.data_scopes(tenant)
        if path == "/api/ext/sys/sessions":
            return 200, self.admin_sessions(user)
        if path == "/api/ext/sys/audit_stats":
            return 200, self.audit_stats(tenant)
        if path == "/api/ext/portal/context":
            return 200, self.portal_context(user, tenant)
        # ---------- AI 配置 / 工作台 ----------
        if path == "/api/ext/ai/config":
            return 200, {"config": self.ai_config(tenant),
                         "available": bool(self.llm and self.llm.available())}
        # ---- AI 助手：状态 / 模板 / 调用用量 ----
        if path == "/api/ext/ai/status":
            return 200, self.ai_status()
        if path == "/api/ext/ai/templates":
            return 200, self.ai_templates()
        if path == "/api/ext/ai/usage":
            return 200, self.ai_usage(tenant, days=int(_num(g("days"), 7) or 7),
                                      limit=int(_num(g("limit"), 20) or 20))
        if path == "/api/ext/workbench":
            return 200, {"workbench": self.workbench(tenant, user)}
        if path == "/api/ext/workbench/v2":
            return 200, self.workbench_v2(tenant, days=int(_num(g("days"), 14)),
                                          force=g("force") == "1", username=user)
        # ---------- SRE / 自动化 ----------
        if path == "/api/ext/sre/slos":
            return 200, self.sre_slos(tenant)
        if path == "/api/ext/sre/slo":
            sid = g("id") or g("slo_id")
            if not sid:
                raise ValueError("缺少 id")
            return 200, self.sre_error_budget(tenant, sid)
        if path == "/api/ext/sre/error_budget":
            return 200, self.sre_error_budget(tenant, g("id") or g("slo_id"))
        if path == "/api/ext/sre/burn":
            return 200, self.sre_burn(tenant)
        if path == "/api/ext/sre/reliability":
            return 200, {"reliability": self.sre_reliability(tenant, int(_num(g("window"), 30)))}
        if path == "/api/ext/sre/dora":
            return 200, {"dora": self.sre_dora(tenant, int(_num(g("window"), 90)))}
        if path == "/api/ext/sre/incidents":
            return 200, self.sre_incidents(tenant, {"status": g("status"),
                                                   "severity": g("severity"), "service": g("service")})
        if path == "/api/ext/sre/playbooks":
            return 200, self.sre_playbooks(tenant)
        if path == "/api/ext/sre/auto_records":
            return 200, self.sre_auto_records(tenant, int(_num(g("limit"), 50)))
        if path == "/api/ext/sre/params":
            return 200, {"params": self.sre_params(tenant)}
        if path == "/api/ext/sre/oncall/current":
            return 200, {"oncall": self.sre_oncall_current(tenant)}
        if path == "/api/ext/sre/postmortem/stats":
            return 200, {"stats": self.sre_postmortem_stats(tenant)}
        if path == "/api/ext/sre/policy/alerts":
            return 200, {"alerts": self.sre_policy_alerts(tenant,
                                                          int(_num(g("limit"), 50)))}
        # ---------- 统一配置中心 ----------
        if path == "/api/ext/config/catalog":
            return 200, self.config_catalog()
        if path == "/api/ext/config/list":
            return 200, self.config_list(tenant, g("kind"), g("q"),
                                         int(_num(g("limit"), 500)))
        # T3.3：版本历史 / 模板 / 导入导出
        if path == "/api/ext/config/versions":
            return 200, {"versions": self.config_versions(tenant, g("kind"), g("id"))}
        if path == "/api/ext/config/diff":
            return 200, self.config_diff(tenant, g("kind"), g("id"), g("a"), g("b"))
        if path == "/api/ext/config/templates":
            return 200, {"templates": self.config_templates(tenant, g("kind"))}
        if path == "/api/ext/config/export":
            kinds = [g("kind")] if g("kind") else None
            return 200, self.config_export(tenant, kinds)
        # ---------- 通知 ----------
        if path == "/api/ext/notify/channels":
            return 200, self.notify_channels(tenant)
        if path == "/api/ext/notify/subs":
            return 200, self.notify_subs(tenant)
        if path == "/api/ext/notify/notifications":
            return 200, self.notify_notifications(tenant)
        # ---------- 工单 ----------
        if path == "/api/ext/ticket/list":
            return 200, self.ticket_list(tenant)
        # ---------- 通用实体 ----------
        if path == "/api/ext/entities":
            return 200, {"entities": self.entities(tenant, g("kind"), int(_num(g("limit"), 500)))}
        # ---------- 多层健康度 ----------
        if path == "/api/ext/health/config":
            return 200, self.health_config(tenant)
        if path == "/api/ext/health/systems":
            return 200, self.health_systems(tenant, user, g("q"), g("dept"), g("grade"),
                                            int(_num(g("days"), 14)))
        if path == "/api/ext/health/detail":
            if not g("system"):
                raise ValueError("缺少 system 参数")
            return 200, self.health_detail(tenant, g("system"), int(_num(g("days"), 14)))
        # ---------- 统一任务中心 ----------
        if path == "/api/ext/task/catalog":
            return 200, self.task_catalog(tenant)
        if path == "/api/ext/task/list":
            return 200, self.task_list(tenant, g("category"), g("q"), g("status"))
        if path == "/api/ext/task/runs":
            return 200, self.task_runs(tenant, g("task_id"), g("category"),
                                       g("status"), int(_num(g("limit"), 200)))
        if path == "/api/ext/task/run/detail":
            return 200, self.task_run_detail(tenant, g("id"))
        if path == "/api/ext/task/stats":
            return 200, self.task_stats(tenant, user)
        # ---------- 生命周期归档 ----------
        if path == "/api/ext/archive/datasets":
            return 200, self.archive_datasets(tenant)
        if path == "/api/ext/archive/policies":
            return 200, self.archive_policies(tenant)
        if path == "/api/ext/archive/preview":
            return 200, self.archive_preview(tenant, g("id"))
        if path == "/api/ext/archive/stats":
            return 200, self.archive_stats(tenant)
        if path == "/api/ext/archive/query":
            return 200, self.archive_query(tenant, g("category", "log"), {
                "since": _num(g("since"), 0), "until": _num(g("until"), 0),
                "system": g("system"), "level": g("level"), "q": g("q"),
                "limit": int(_num(g("limit"), 200))}, shield=g("shield") != "0")
        if path == "/api/ext/archive/batches":
            return 200, self.archive_batches(tenant, int(_num(g("limit"), 50)))
        # ---------- 日志接入中心 ----------
        if path == "/api/ext/log/hub/catalog":
            return 200, self.log_hub_catalog(tenant)
        if path == "/api/ext/log/hub/overview":
            return 200, self.log_hub_overview(tenant)
        if path == "/api/ext/log/hub/sources":
            return 200, self.log_sources_hub(tenant)
        if path == "/api/ext/log/hub/tasks":
            return 200, self.log_collect_tasks(tenant)
        if path == "/api/ext/log/hub/parses":
            return 200, self.log_parses(tenant)
        # ---------- 日志智能分析（大模型 + 算法） ----------
        if path == "/api/ext/log/ai/anomaly":
            return 200, self.log_ai_anomaly(
                tenant, user, _num(g("hours"), 24), g("system"), g("level"),
                int(_num(g("window"), 12)), z=_num(g("z"), 2.5))
        if path == "/api/ext/log/ai/cluster":
            return 200, self.log_ai_cluster(
                tenant, user, _num(g("hours"), 24), g("system"), g("level"))
        if path == "/api/ext/log/ai/summary":
            return 200, self.log_ai_summary(
                tenant, user, _num(g("hours"), 24), g("system"), g("level"))
        if path == "/api/ext/log/ai/ask":
            return 200, self.log_ai_ask(
                tenant, user, g("q") or g("question"),
                _num(g("hours"), 24), g("system"), g("level"))
        if path == "/api/ext/log/ai/samples":
            return 200, self.log_ai_samples(
                tenant, user, _num(g("hours"), 24), g("system"), g("level"),
                ts=(float(g("ts")) if g("ts") not in (None, "") else None),
                span=_num(g("span"), 600), template=g("template"),
                kind=g("kind") or "raw", limit=_num(g("limit"), 60),
                systems=g("systems"))
        if path == "/api/ext/log/ai/overview":
            return 200, self.log_ai_overview(
                tenant, user, _num(g("hours"), 24), g("system"), g("level"))
        if path == "/api/ext/log/ai/correlate":
            return 200, self.log_ai_correlate(
                tenant, user, _num(g("hours"), 24), g("system"), g("level"),
                min_corr=_num(g("min_corr"), 0.4))
        if path == "/api/ext/log/ai/rules":
            return 200, self.log_ai_rule_suggest(
                tenant, user, _num(g("hours"), 24), g("system"), g("level"),
                limit=_num(g("limit"), 8))
        # ---------- 报表中心 ----------
        if path == "/api/ext/report/catalog":
            return 200, self.report_catalog(tenant)
        if path == "/api/ext/report/list":
            return 200, self.report_list(tenant, g("kind", "ds_source"))
        if path == "/api/ext/report/view/preview":
            return 200, self.report_view_preview(tenant, g("id"), int(_num(g("limit"), 100)))
        if path == "/api/ext/report/chart/preview":
            return 200, self.report_chart_preview(tenant, g("id"))
        if path == "/api/ext/report/service/call":
            return 200, self.report_service_call(tenant, g("code"),
                                                 {"limit": int(_num(g("limit"), 100))}, user)
        if path == "/api/ext/report/overview":
            return 200, self.report_hub_overview(tenant)
        # ---------- 大屏 3D 数据集（ECharts-GL 驱动，真实数据） ----------
        if path.startswith("/api/ext/screen/3d/"):
            key = path[len("/api/ext/screen/3d/"):].strip("/")
            if key == "multi":
                return 200, self.screen3d_multi(
                    tenant, _num(g("hours"), 24),
                    system=g("system") or None, dept=g("dept") or None,
                    level=g("level") or None, metric_key=g("metric_key") or None)
            if key == "alert_heat":
                return 200, self.screen3d_alert_heat(
                    tenant, _num(g("hours"), 24),
                    system=g("system") or None, dept=g("dept") or None,
                    top=_num(g("top"), 15))
            if key == "alert_level_cube":
                return 200, self.screen3d_alert_level_cube(
                    tenant, _num(g("hours"), 24),
                    dept=g("dept") or None, level=g("level") or None)
            if key == "metric_scatter":
                return 200, self.screen3d_metric_scatter(
                    tenant, _num(g("hours"), 24),
                    metric_key=g("metric_key") or None, top=_num(g("top"), 200))
            if key == "flyline":
                return 200, self.screen3d_flyline(tenant)
            return 404, {"error": "未知 3D 接口: %s" % key}
        return 404, {"error": "未知扩展接口: %s" % path}

    # ==================== POST ====================
    def api_post(self, path, p, session):
        tenant, user = session["tenant"], session["user"]
        p = p or {}
        if path.startswith(SRE_PILOT_PREFIX):
            return 200, self.sre_pilot.handle("POST", path[len(SRE_PILOT_PREFIX):], tenant, user, p)
        if path.startswith("/api/ext/itsm/"):
            return self._itsm_dispatch("POST", path, p, tenant, user)
        # R6：电信契合四服务 POST 分派（/api/ext/ingest/channel/test 等）
        # 注意：assurance.api_post 签名为 (tenant, path, payload, user)，其余为
        # (tenant, user, path, body)——集成时已逐一核对，勿统一"优化"。
        if path.startswith("/api/ext/assurance/"):
            return self.assurance.api_post(tenant, path, p, user)
        for _prefix, _svc in (("/api/ext/alertgov/", self.alertgov),
                              ("/api/ext/ingest/", self.ingest),
                              ("/api/ext/security/", self.security)):
            if path.startswith(_prefix):
                return _svc.api_post(tenant, user, path, p)
        if path.startswith("/api/ext/sre/"):
            from service.sre_ext import POST_ROUTES
            if self._sre_route(path) in POST_ROUTES:
                return self.sre_ext.api_post(tenant, user, path, p)
        if path in ("/api/ext/entity", "/api/ext/entity/delete"):
            if str(p.get("kind", "")).strip().startswith("pilot_") or str(p.get("id", "")).strip().startswith("pilot-"):
                raise ValueError("请使用 SRE 专用 API")

        # V2 / V3 能力层优先分派
        v2 = self.v2_api_post(path, p, session)
        if v2 is not None:
            return v2
        v3 = self.v3_api_post(path, p, session)
        if v3 is not None:
            return v3
        v4 = self.v4_api_post(path, p, session)
        if v4 is not None:
            return v4

        # 通用实体保存/删除（控制台表单统一走这里）
        if path == "/api/ext/entity":
            kind = str(p.get("kind") or "").strip()
            if not kind:
                raise ValueError("缺少 kind")
            return 200, {"ok": True, "entity": self.save_entity(tenant, kind, p, user)}
        if path == "/api/ext/entity/delete":
            ok = self.delete_entity(tenant, str(p.get("kind") or ""), p.get("id"))
            return (200, {"ok": ok}) if ok else (404, {"error": "对象不存在"})
        # ---------- 告警 ----------
        if path == "/api/ext/alert/source/test":
            return 200, self.test_alert_source(tenant, p.get("id"))
        if path == "/api/ext/alert/push":
            return 200, self.alert_push(tenant, p.get("source") or p.get("source_code"),
                                        p.get("token"), p.get("events") or p.get("alerts"), user)
        if path == "/api/ext/alert/compress":
            return 200, self.compress(tenant, p.get("policy_id") or p.get("id"), user)
        if path == "/api/ext/alert/cluster":
            return 200, self.cluster_alerts(tenant, p.get("by") or "system", user)
        if path == "/api/ext/alert/level/apply":
            return 200, self.level_apply(tenant, p.get("items"), user)
        if path == "/api/ext/alert/rca":
            return 200, self.rca(tenant, target=p.get("target") or "",
                                 alert_id=p.get("alert_id") or "",
                                 text=p.get("text") or "",
                                 use_llm=p.get("use_llm", True), user=user)
        # ---------- 影响面 ----------
        if path == "/api/ext/impact":
            return 200, {"report": self.impact_analysis(
                tenant, ci_name=p.get("ci") or "", ci_id=p.get("ci_id") or "",
                change_type=p.get("change_type") or "版本升级",
                depth=int(_num(p.get("depth"), 2)), user=user)}
        # ---------- 日志 ----------
        if path == "/api/ext/log/push":
            sid = p.get("source_id") or p.get("source")
            if not sid:
                srcs = self._hub_entities(tenant, "log_source")
                hit = next((s for s in srcs if s.get("method") == "http" and s.get("enabled")),
                           None) or next((s for s in srcs if s.get("enabled")), None)
                sid = (hit or {}).get("id")
            return 200, self.log_ingest(tenant, sid, user=user,
                                        payloads=p.get("logs") or p.get("events"))
        if path == "/api/ext/log/ingest":
            return 200, self.log_ingest(tenant, p.get("source_id") or p.get("id"),
                                        p.get("count") or 20, user,
                                        p.get("logs"))
        if path == "/api/ext/log/rules/run":
            return 200, self.run_log_rules(tenant, user)
        # ---------- AI ----------
        if path == "/api/ext/ai/config":
            return 200, {"config": self.ai_save_config(p)}
        if path == "/api/ext/ai/test":
            return 200, self.ai_test()
        # ---- AI 助手：对话 / 自检 / 模板管理 / 用量 ----
        if path == "/api/ext/ai/chat":
            return 200, self.ai_chat(tenant, user, p)
        if path == "/api/ext/ai/selftest":
            return 200, self.ai_selftest(tenant, user)
        if path == "/api/ext/ai/template/save":
            return 200, self.ai_template_save(p, user)
        if path == "/api/ext/ai/template/delete":
            return 200, self.ai_template_delete(p)
        if path == "/api/ext/ai/usage/clear":
            return 200, self.ai_usage_clear(tenant)
        # ---------- 通知 ----------
        if path == "/api/ext/notify/channel":
            return 200, self.notify_add_channel(p, user)
        if path == "/api/ext/notify/channel/delete":
            return 200, self.notify_delete_channel(p, user)
        if path == "/api/ext/notify/channel/test":
            return 200, self.notify_test_channel(p)
        if path == "/api/ext/notify/sub":
            return 200, self.notify_add_sub(p, user)
        if path == "/api/ext/notify/sub/delete":
            return 200, self.notify_delete_sub(p, user)
        if path == "/api/ext/notify/sub/toggle":
            return 200, self.notify_toggle_sub(p, user)
        if path == "/api/ext/notify/dispatch":
            return 200, self.notify_dispatch(tenant, user)
        # ---------- 工单 ----------
        if path == "/api/ext/ticket/create":
            return 200, self.ticket_create(tenant, p, user)
        if path == "/api/ext/ticket/transition":
            return 200, self.ticket_transition(tenant, p, user)
        if path == "/api/ext/ticket/from_alert":
            return 200, self.ticket_from_alert(tenant, p, user)
        # ---------- SRE / 自动化 ----------
        if path == "/api/ext/sre/slo":
            return 200, self.sre_slo_save(tenant, p, user)
        if path == "/api/ext/sre/slo/delete":
            return 200, self.sre_slo_delete(tenant, p.get("id") or p.get("slo_id"))
        if path == "/api/ext/sre/incident":
            return 200, self.sre_incident_save(tenant, p, user)
        if path == "/api/ext/sre/incident/transition":
            return 200, self.sre_incident_transition(tenant, p, user)
        if path == "/api/ext/sre/incident/delete":
            return 200, {"ok": self.delete_entity(tenant, "incident", p.get("id"))}
        if path == "/api/ext/sre/playbook":
            return 200, self.sre_playbook_save(tenant, p, user)
        if path == "/api/ext/sre/playbook/delete":
            return 200, self.sre_playbook_delete(tenant, p.get("id"))
        if path == "/api/ext/sre/auto/run":
            return 200, self.sre_auto_run(tenant, p, user)
        if path == "/api/ext/sre/policy/evaluate":
            return 200, self.sre_policy_evaluate(tenant, user)
        # ---------- 统一配置中心 ----------
        if path == "/api/ext/config/save":
            return 200, self.config_save(tenant, p.get("kind"),
                                         p.get("item") or {}, user)
        if path == "/api/ext/config/delete":
            return 200, self.config_delete(tenant, p.get("kind"), p.get("id"))
        if path == "/api/ext/config/toggle":
            return 200, self.config_toggle(tenant, p.get("kind"), p.get("id"), user)
        # T3.3：版本回滚 / 模板 / 导入
        if path == "/api/ext/config/rollback":
            return 200, self.config_rollback(tenant, p.get("kind"),
                                             p.get("version") or p.get("id"), user)
        if path == "/api/ext/config/import":
            return 200, self.config_import(tenant, p, user)
        if path == "/api/ext/config/template/save":
            return 200, self.config_save_template(tenant, p.get("kind"), p.get("name"),
                                                  p.get("item") or {}, user)
        if path == "/api/ext/config/template/delete":
            return 200, self.config_delete_template(tenant, p.get("kind"), p.get("name"))
        # ---------- 系统管理 ----------
        if path == "/api/ext/sys/user":
            return 200, self.save_user(tenant, p, user)
        if path == "/api/ext/sys/user/delete":
            return 200, self.delete_user(tenant, p.get("username") or p.get("id"), user)
        if path == "/api/ext/sys/user/reset":
            return 200, self.reset_password(tenant, p.get("username") or p.get("id"),
                                            p.get("password") or "", user)
        if path == "/api/ext/sys/role":
            return 200, self.save_role(tenant, p, user)
        if path == "/api/ext/sys/role/delete":
            return 200, self.delete_role(tenant, p.get("name") or p.get("id"), user)
        if path == "/api/ext/sys/tenant":
            return 200, self.save_tenant(tenant, p, user)
        if path == "/api/ext/sys/tenant/delete":
            return 200, self.delete_tenant(tenant, p.get("id"), user)
        if path == "/api/ext/sys/org/delete":
            return 200, self.delete_org(tenant, p.get("id"))
        if path == "/api/ext/sys/settings":
            return 200, self.save_settings(tenant, p.get("items"), user)
        # ---------- 系统治理写接口 ----------
        if path == "/api/ext/sys/func_permissions/save":
            return 200, self.save_func_permissions(p, user)
        if path == "/api/ext/sys/data_scope/save":
            return 200, self.save_data_scope(p, user)
        if path == "/api/ext/sys/data_scope/delete":
            return 200, self.delete_data_scope(p, user)
        if path == "/api/ext/sys/data_scope/toggle":
            return 200, self.toggle_data_scope(p, user)
        if path == "/api/ext/sys/session/kick":
            return 200, self.kick_session(p, user)
        if path == "/api/ext/bootstrap":
            return 200, {"ok": True, "seed": self.bootstrap([tenant])}
        if path == "/api/ext/tick":
            return 200, {"ok": True, "result": self.tick(force=True)}
        # ---------- 多层健康度配置 ----------
        if path == "/api/ext/health/layer/save":
            return 200, self.health_save_layer(tenant, p, user)
        if path == "/api/ext/health/indicator/save":
            return 200, self.health_save_indicator(tenant, p, user)
        if path == "/api/ext/health/global/save":
            return 200, self.health_save_global(tenant, p, user)
        if path == "/api/ext/health/delete":
            return 200, self.health_delete(tenant, str(p.get("kind") or ""), str(p.get("id") or ""))
        if path == "/api/ext/health/toggle":
            return 200, self.health_toggle(tenant, str(p.get("kind") or ""),
                                            str(p.get("id") or ""), p.get("enabled"))
        # ---------- 统一任务中心 ----------
        if path == "/api/ext/task/save":
            return 200, self.task_save(tenant, p, user)
        if path == "/api/ext/task/delete":
            return 200, self.task_delete(tenant, str(p.get("id") or ""))
        if path == "/api/ext/task/toggle":
            return 200, self.task_toggle(tenant, str(p.get("id") or ""), p.get("enabled"))
        if path == "/api/ext/task/run":
            return 200, self.task_run_now(tenant, str(p.get("id") or ""), user,
                                          str(p.get("trigger") or "手动触发"))
        if path == "/api/ext/task/retry":
            return 200, self.task_retry(tenant, str(p.get("id") or ""), user)
        if path == "/api/ext/task/tick":
            return 200, self.task_tick(tenant)
        # ---------- 生命周期归档 ----------
        if path == "/api/ext/archive/policy/save":
            return 200, self.archive_save_policy(tenant, p, user)
        if path == "/api/ext/archive/policy/delete":
            return 200, self.archive_delete_policy(tenant, str(p.get("id") or ""))
        if path == "/api/ext/archive/policy/toggle":
            return 200, self.archive_toggle_policy(tenant, str(p.get("id") or ""), p.get("enabled"))
        if path == "/api/ext/archive/run":
            return 200, self.archive_run(tenant, p.get("id"), bool(p.get("dry_run")),
                                         user, int(_num(p.get("limit"), 5000)))
        if path == "/api/ext/archive/restore":
            return 200, self.archive_restore(tenant, str(p.get("category") or ""),
                                             str(p.get("id") or ""))
        # ---------- 日志接入中心 ----------
        if path == "/api/ext/log/hub/source/save":
            return 200, self.log_source_save_hub(tenant, p, user)
        if path == "/api/ext/log/hub/source/test":
            return 200, self.log_source_test(tenant, str(p.get("id") or ""), p.get("config"))
        if path == "/api/ext/log/hub/source/pull":
            return 200, self.log_source_pull(tenant, str(p.get("id") or ""), user,
                                             int(_num(p.get("limit"), 0)) or None)
        if path == "/api/ext/log/hub/parse/save":
            return 200, self.log_parse_save(tenant, p, user)
        if path == "/api/ext/log/hub/parse/test":
            return 200, self.log_parse_test(tenant, p)
        if path == "/api/ext/log/hub/parse/run":
            return 200, self.log_parse_run(tenant, int(_num(p.get("limit"), 200)), user)
        if path == "/api/ext/log/hub/task/save":
            return 200, self.log_collect_save(tenant, p, user)
        if path == "/api/ext/log/hub/task/delete":
            return 200, self.log_collect_delete(tenant, str(p.get("id") or ""))
        if path == "/api/ext/log/hub/task/run":
            return 200, self.log_collect_run(tenant, str(p.get("id") or ""), user)
        # ---------- 报表中心 ----------
        if path == "/api/ext/report/save":
            return 200, self.report_save(tenant, str(p.get("kind") or ""), p, user)
        if path == "/api/ext/report/delete":
            return 200, self.report_delete(tenant, str(p.get("kind") or ""),
                                           str(p.get("id") or ""), user)
        if path == "/api/ext/report/toggle":
            return 200, self.report_toggle(tenant, str(p.get("kind") or ""),
                                           str(p.get("id") or ""), p.get("enabled"), user)
        if path == "/api/ext/report/ds/test":
            return 200, self.report_ds_test(tenant, str(p.get("id") or ""))
        if path == "/api/ext/report/view/preview":
            return 200, self.report_view_preview(tenant, str(p.get("id") or ""),
                                                 int(_num(p.get("limit"), 100)))
        if path == "/api/ext/report/chart/preview":
            return 200, self.report_chart_preview(tenant, str(p.get("id") or ""))
        if path == "/api/ext/report/service/call":
            return 200, self.report_service_call(tenant, str(p.get("code") or ""), p, user)
        return 404, {"error": "未知扩展接口: %s" % path}
