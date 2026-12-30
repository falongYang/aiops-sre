# -*- coding: utf-8 -*-
"""HTTP API 层：路由分发、会话鉴权、RBAC 拦截、静态资源、兼容旧指标接口。"""
import json
import os
import re
import time
import urllib.parse
import http.cookies
from http.server import BaseHTTPRequestHandler

from service import screen_schema as SS
from service import screen_templates as ST

APP = None  # 由 server.py 启动时注入：{"store","iam","factory","web_dir"}
_START_TS = time.time()  # R6 探活端点：进程启动时刻（/healthz uptime）


def _send_json(handler, code, obj):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _send_file(handler, path, ctype):
    try:
        with open(path, "rb") as f:
            body = f.read()
    except Exception:
        _send_json(handler, 404, {"error": "not found"})
        return
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _send_download(handler, body, filename, ctype):
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(body)))
    # Content-Disposition 头只允许 latin-1：中文文件名走 RFC 5987 filename*，
    # 并提供 ASCII 兜底，避免 UnicodeEncodeError 打断连接
    try:
        fn = str(filename or "download")
        fn.encode("latin-1")
        disp = 'attachment; filename="%s"' % fn
    except UnicodeEncodeError:
        from urllib.parse import quote as _q
        fn = str(filename or "download")
        ascii_fb = fn.encode("ascii", "ignore").decode() or "download"
        disp = ("attachment; filename=\"%s\"; filename*=UTF-8''%s"
                % (ascii_fb, _q(fn)))
    handler.send_header("Content-Disposition", disp)
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _flat_qs(qs):
    """把 parse_qs 的 {k:[v]} 压平为 {k:v}，供导出/检索参数复用。"""
    return {k: (v[0] if isinstance(v, list) and v else v) for k, v in (qs or {}).items()}


CTYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


def _clamp_num(v, lo, hi, default):
    """把自由布局坐标夹在合理范围内，避免脏数据撑破画布。"""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return float(default)
    if n != n:  # NaN
        return float(default)
    return max(lo, min(hi, n))


def _norm_definition(defn):
    """统一大屏 definition 为 {panels, linkage, layout, canvas}；兼容旧版「数组」格式。

    layout: auto=12 列自动网格 / free=自由拖拽绝对定位（低代码设计器）。
    panel.pos: 自由模式下的 {x,y,w,h}（像素），仅自由模式持久化。
    """
    if isinstance(defn, list):
        panels, linkage, layout, canvas = defn, {}, "auto", {}
    elif isinstance(defn, dict):
        panels = defn.get("panels") or []
        linkage = defn.get("linkage") or {}
        layout = "free" if defn.get("layout") == "free" else "auto"
        canvas = defn.get("canvas") or {}
    else:
        panels, linkage, layout, canvas = [], {}, "auto", {}
    out = []
    for p in panels:
        if not isinstance(p, dict) or not p.get("source"):
            continue
        try:
            span = int(p.get("span") or 1)
        except (TypeError, ValueError):
            span = 1
        item = {
            "source": p["source"], "title": p.get("title") or "",
            "span": max(1, min(3, span)), "params": p.get("params") or {},
            "link": bool(p.get("link")),
        }
        pos = p.get("pos")
        if isinstance(pos, dict):
            item["pos"] = {
                "x": round(_clamp_num(pos.get("x"), 0, 8000, 0), 1),
                "y": round(_clamp_num(pos.get("y"), 0, 8000, 0), 1),
                "w": round(_clamp_num(pos.get("w"), 160, 8000, 340), 1),
                "h": round(_clamp_num(pos.get("h"), 120, 8000, 220), 1),
            }
        out.append(item)
    return {
        "panels": out,
        "linkage": {"enabled": bool(linkage.get("enabled")),
                    "defaultSys": linkage.get("defaultSys") or ""},
        "layout": layout,
        "canvas": {"w": round(_clamp_num(canvas.get("w"), 800, 8000, 1600), 1),
                   "h": round(_clamp_num(canvas.get("h"), 400, 8000, 900), 1)},
    }


# 平台权限点是「模块:菜单」语义（如 cmdb:assets / metric:catalog 都是查看菜单），
# 因此不能用「非 view 后缀即写权限」来推断。这里显式列出写类权限点；
# ext:admin 是种子角色中区分「可写角色」与「只读访客」的统一标志。
_WRITE_HINT_SUFFIX = (":admin", ":write", ":manage", ":config", ":create", ":add",
                      ":update", ":edit", ":delete", ":remove", ":save", ":publish",
                      ":ingest", ":collect", ":parse", ":rules", ":rule", ":model",
                      ":designer", ":defs", ":silence", ":channel", ":subscribe",
                      ":compress", ":smart", ":ticket", ":discovery", ":changes",
                      ":archive")
_ADMIN_PERMS = (":admin", ":manage", ":config", ":write", ":delete", ":remove",
                ":designer", ":defs", ":rule", ":super")


def _perm_caps(perms):
    """把 RBAC 权限点折算成前端可用的增删改查能力位（接口侧 IAM.check 仍是最终防线）。

    只读访客拥有 22 个查看类菜单权限但不含任何写类权限点，故 create/update/delete 均为 False。
    """
    ps = [str(p) for p in (perms or [])]
    if "*" in ps:
        return {"read": True, "create": True, "update": True, "delete": True,
                "export": True, "admin": True}
    writer = "ext:admin" in ps or any(p.endswith(_WRITE_HINT_SUFFIX) for p in ps)
    return {
        "read": bool(ps),
        "create": writer,
        "update": writer,
        "delete": writer or any(p.endswith(_ADMIN_PERMS) for p in ps),
        "export": bool(ps),
        "admin": False,
    }


def _definition_of(row):
    """读取看板行中的 definition（JSON 字符串 / v1 数组或对象 / v2）。

    读取宽容：统一经 screen_schema.normalize 迁移到 v2，但不写回数据库；
    首次保存时才升级存储，避免批量改写历史看板。
    """
    d = row.get("definition") if row else None
    if isinstance(d, str):
        try:
            d = json.loads(d)
        except (TypeError, ValueError):
            d = []
    return SS.normalize(d)


# 大屏读权限：设计优先 screen:view；iam.py 现有菜单种子（screen 模块）只有
# screen:overall / alertTop10 / deptHealth / designer，没有 screen:view。
_SCREEN_READ_PERMS = ("screen:view", "screen:overall", "screen:alertTop10",
                      "screen:deptHealth", "screen:designer")


def _screen_view_allowed(user):
    """只读大屏访问：screen:view 未登记时仅要求已登录，登记后自动收紧。

    当前 iam.py 的 MENU / ROLE_PERMS 均无 screen:view；若直接 check 会让
    只读角色 403。任一角色显式登记该能力点后，按它 + 既有 screen:* 分支判定。
    """
    iam = APP["iam"]
    roles = getattr(iam, "roles", {}) or {}
    registered = any("screen:view" in (perms or []) for perms in roles.values())
    if not registered:
        return True
    if iam.check(user, "screen:view"):
        return True
    return any(iam.check(user, perm) for perm in _SCREEN_READ_PERMS[1:])


# 旧版 CMDB 端点保持原样，由 do_GET/do_POST 中的既有分支处理
_CMDB_LEGACY = ("/api/cmdb/changes", "/api/cmdb/change", "/api/cmdb/change/delete")


def _cmdb_dispatch(handler, method, path, qs, payload):
    """CMDB 统一分派：读操作需 cmdb:assets，写操作需 cmdb:admin。"""
    s = _require_auth(handler)
    if not s:
        return _send_json(handler, 401, {"error": "未登录"})
    if not APP["iam"].check(s["user"], "cmdb:assets"):
        return _send_json(handler, 403, {"error": "无 CMDB 访问权限"})
    svc = APP.get("cmdb")
    if not svc:
        return _send_json(handler, 503, {"error": "CMDB 服务未启用"})
    try:
        if method == "GET":
            code, obj = svc.api_get(path, qs, s)
        else:
            if not APP["iam"].check(s["user"], "cmdb:admin"):
                return _send_json(handler, 403, {"error": "无 CMDB 编辑权限（需 cmdb:admin）"})
            code, obj = svc.api_post(path, payload, s)
            APP["iam"].audit(s["user"], "cmdb:" + path.rsplit("/", 1)[-1],
                             path, module="cmdb", target=str(
                                 payload.get("id") or payload.get("name") or ""))
        return _send_json(handler, code, obj)
    except ValueError as e:
        return _send_json(handler, 400, {"error": str(e)})
    except Exception as e:
        logger = __import__("logging").getLogger(__name__)
        logger.warning("CMDB API 异常 %s: %s", path, e)
        return _send_json(handler, 500, {"error": "CMDB 处理失败: %s" % str(e)[:160]})


# AI 助手的「对话 / 自检」属于读性质的推理请求，只读账号也应可用；
# 模板管理与用量清空仍是写操作，保持 ext:admin。
_AI_READ_LIKE = ("/api/ext/ai/chat", "/api/ext/ai/selftest",
                 "/api/ext/sre/severity/classify", "/api/ext/sre/escalation/preview",
                 "/api/ext/sre/pilot/sli_preview",
                 "/api/ext/sre/pilot/slo_policy_preview", "/api/ext/sre/pilot/burn_policy_simulate",
                 "/api/ext/sre/pilot/burn_policy_diff", "/api/ext/sre/pilot/alert_noise_preview",
                 "/api/ext/sre/pilot/diagnostic_package",
                 "/api/ext/sre/pilot/runbook_precheck", "/api/ext/sre/pilot/runbook_dry_run",
                 "/api/ext/sre/pilot/approval_plan", "/api/ext/sre/pilot/capacity_analysis",
                 "/api/ext/sre/pilot/release_gate_policy", "/api/ext/sre/pilot/release_gate_policies",
                 "/api/ext/sre/pilot/release_gate_evaluate", "/api/ext/sre/pilot/release_permit_check",
                 "/api/ext/sre/pilot/release_exemption", "/api/ext/sre/pilot/release_audit",
                 "/api/ext/sre/pilot/audit_chain", "/api/ext/sre/pilot/credential_check",
                 "/api/ext/sre/pilot/archive_restore",
                 "/api/ext/sre/pilot/toil_entry_list", "/api/ext/sre/pilot/toil_automation_list",
                 "/api/ext/sre/pilot/toil_summary", "/api/ext/sre/pilot/toil_snapshot",
                 "/api/ext/sre/pilot/report_generate", "/api/ext/sre/pilot/report_snapshot_get",
                 "/api/ext/sre/pilot/report_snapshots_list",
                 "/api/ext/sre/pilot/drill_report", "/api/ext/sre/pilot/drill_plan_get",
                 "/api/ext/sre/pilot/fault_report", "/api/ext/sre/pilot/perf_index_plan",
                 "/api/ext/sre/pilot/perf_measure", "/api/ext/sre/pilot/perf_report",
                 "/api/ext/sre/pilot/risk_explain", "/api/ext/sre/pilot/risk_report",
                 # Stage 31/32/34/36 — read/analysis actions (POST or GET stay read).
                 "/api/ext/sre/pilot/quota_policy_get", "/api/ext/sre/pilot/quota_policy_list",
                 "/api/ext/sre/pilot/quota_usage", "/api/ext/sre/pilot/anomaly_report",
                 "/api/ext/sre/pilot/knowledge_recommend", "/api/ext/sre/pilot/knowledge_sources",
                 "/api/ext/sre/pilot/chaos_report",
                 # Stage 35 — capacity/cost reads.
                 "/api/ext/sre/pilot/capacity_cost_view", "/api/ext/sre/pilot/capacity_cost_explain",
                 "/api/ext/sre/pilot/capacity_cost_report",
                 # Stage 37/38/39 — read/verify actions.
                 "/api/ext/sre/pilot/federation_members", "/api/ext/sre/pilot/federation_view",
                 "/api/ext/sre/pilot/compliance_report",
                 "/api/ext/sre/pilot/openapi_catalog", "/api/ext/sre/pilot/openapi_explain",
                 "/api/ext/sre/pilot/openapi_receipt_check", "/api/ext/sre/pilot/openapi_credential_check",
                 "/api/ext/sre/pilot/openapi_authorized_write",
                 "/api/ext/sre/pilot/assistant_ask", "/api/ext/sre/pilot/assistant_sources",
                 "/api/ext/sre/pilot/selfcheck_report")


def _collector_dispatch(handler,method,path,qs,payload):
    """A machine credential is an exclusive principal, never a Cookie fallback.

    Only requests carrying a *real* collector credential (Bearer srec.<id>.<secret>)
    are handled here.  Generic Authorization headers (e.g. injected by a reverse
    proxy / share gateway) and ordinary session cookies must fall through to the
    regular auth path, so the portal and health checks keep working behind such
    gateways and session-based RBAC still yields its usual 401/403 responses.
    """
    authorization=handler.headers.get("Authorization", "")
    # Pages and static assets are public; a gateway-injected Authorization header
    # must never block the portal, its HTML pages or /static/* resources.
    if not path.startswith("/api/"):
        return False
    if not re.match(r'^Bearer\s+srec\.', authorization, re.I):
        # Reverse proxies / share gateways (e.g. CloudStudio) inject a JWT
        # `Authorization: Bearer eyJ...` header on every forwarded request.
        # That is transport-level identity, not an application principal, so it
        # must be ignored here and fall through to the ordinary session auth.
        if re.match(r'^Bearer\s+eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.', authorization, re.I):
            return False
        # Otherwise a Bearer is an exclusive principal: it must not silently
        # fall back to a session Cookie.  An unrecognised Bearer is rejected
        # outright (collector credentials are the only accepted Bearer kind).
        if authorization:
            _send_json(handler,401,{"error":"无效或已撤销的采集凭证"})
            return True
        return False
    from service.sre_collectors import CollectorError
    from service.sre_catalog import CatalogError
    service=APP.get("ext")
    if service is None:
        _send_json(handler,503,{"error":"采集服务未启用"})
        return True
    try:
        collectors=service.sre_pilot.collectors
        context=collectors.authenticate(authorization)
        if method == "GET":
            values={}
            for key,items in qs.items():
                if len(items) != 1:
                    raise ValueError("采集查询参数不能重复")
                values[key]=items[0]
        else:
            values=payload
        result=collectors.perform(context,method,path,values)
        if method == "POST":
            APP["iam"].audit(context["actor"],"collector:"+path.rsplit("/",1)[-1],
                             "采集接口",tenant=context["tenant"],module="sre")
        _send_json(handler,200,result)
    except CollectorError as exc:
        _send_json(handler,exc.status,{"error":str(exc)})
    except CatalogError as exc:
        _send_json(handler,exc.status,{"error":str(exc),"code":exc.code,"details":exc.details})
    except ValueError as exc:
        _send_json(handler,400,{"error":str(exc)})
    except Exception:
        # Neither the Authorization value nor underlying payload is logged.
        __import__("logging").getLogger(__name__).warning("采集请求处理失败")
        _send_json(handler,500,{"error":"采集服务处理失败"})
    return True


_SRE_ACCESS = {
    ("GET","slo_policies"):"sre_health:read",
    ("GET","slo_policy_history"):"sre_health:read",
    ("GET","slo_policy_preview"):"sre_health:read",
    ("POST","slo_policy"):"sre_source:configure",
    ("POST","slo_policy_preview"):"sre_health:read",
    ("GET","services"):"sre_catalog:read",
    ("GET","service_catalog"):"sre_catalog:read",
    ("GET","service_detail"):"sre_catalog:read",
    ("GET","service_revisions"):"sre_catalog:read",
    ("POST","service_update"):"sre_catalog:manage",
    ("POST","observation_control"):"sre_source:configure",
    ("POST","observation_backfill"):"sre_source:configure",
    ("GET","observation_tasks"):"sre_health:read",
    ("POST","observation_sources"):"sre_source:configure",
    ("GET","observation_sources"):"sre_source:configure",
    ("POST","observation_collect"):"sre_source:collect",
    ("POST","sample"):"sre_sample:write",
    ("GET","observation_health"):"sre_health:read",
    ("POST","diagnostic_package"):"sre_health:read",
    # Stage 19/20 — runbooks are inert data; precheck/dry-run are side-effect free.
    ("POST","runbook_register"):"sre_source:configure",
    ("GET","runbook_list"):"sre_health:read",
    ("GET","runbook_get"):"sre_health:read",
    ("POST","runbook_precheck"):"sre_health:read",
    ("POST","runbook_dry_run"):"sre_health:read",
    ("POST","approval_plan"):"sre_health:read",
    ("POST","automation_execute"):"sre_source:configure",
    ("GET","automation_run"):"sre_health:read",
    ("POST","capacity_analysis"):"sre_health:read",
    # Stage 15 — postmortem & remediation: reads health, writes need configure.
    ("POST","postmortem_template_save"):"sre_source:configure",
    ("GET","postmortem_template_get"):"sre_health:read",
    ("GET","postmortem_template_list"):"sre_health:read",
    ("POST","postmortem_create"):"sre_source:configure",
    ("GET","postmortem_get"):"sre_health:read",
    ("POST","postmortem_update"):"sre_source:configure",
    ("POST","postmortem_submit"):"sre_source:configure",
    ("POST","action_add"):"sre_source:configure",
    ("GET","action_get"):"sre_health:read",
    ("GET","action_list"):"sre_health:read",
    ("POST","action_update"):"sre_source:configure",
    ("POST","action_complete"):"sre_source:configure",
    ("POST","action_followup"):"sre_source:configure",
    ("GET","overdue_actions"):"sre_health:read",
    ("POST","duplicate_link"):"sre_source:configure",
    ("GET","duplicates"):"sre_health:read",
    ("GET","review_summary"):"sre_health:read",
    # Stage 17 — delivery: fine-grained perm is enforced inside DeliveryService;
    # ext gate here is the coarse outer layer.
    ("POST","delivery_ingest"):"sre_source:configure",
    ("GET","delivery_metrics"):"sre_health:read",
    # Stage 16 — release gate: evaluation reads, publication/permit/exemption writes.
    ("POST","release_gate_policy"):"sre_source:configure",
    ("GET","release_gate_policy"):"sre_health:read",
    ("GET","release_gate_policies"):"sre_health:read",
    ("POST","release_gate_evaluate"):"sre_health:read",
    ("POST","release_permit"):"sre_source:configure",
    ("POST","release_permit_check"):"sre_health:read",
    ("POST","release_exemption"):"sre_source:configure",
    ("GET","release_exemption"):"sre_health:read",
    ("GET","release_audit"):"sre_health:read",
    # Stage 25 — lifecycle: audit/archive/credential reads, mutations write.
    ("GET","audit_chain"):"sre_health:read",
    ("POST","archive"):"sre_source:configure",
    ("POST","archive_restore"):"sre_health:read",
    ("POST","deletion_request"):"sre_source:configure",
    ("POST","credential_register"):"sre_source:configure",
    ("POST","credential_rotate"):"sre_source:configure",
    ("POST","credential_check"):"sre_health:read",
    ("GET","credential_check"):"sre_health:read",
    # Stage 22 — toil: writes need sre_source:configure; reads health.
    ("POST","toil_entry_add"):"sre_source:configure",
    ("GET","toil_entry_list"):"sre_health:read",
    ("POST","toil_automation_add"):"sre_source:configure",
    ("GET","toil_automation_list"):"sre_health:read",
    ("GET","toil_summary"):"sre_health:read",
    ("POST","toil_snapshot"):"sre_source:configure",
    # Stage 24 — report snapshots.
    ("POST","report_generate"):"sre_health:read",
    ("POST","report_snapshot_save"):"sre_source:configure",
    ("GET","report_snapshot_get"):"sre_health:read",
    ("POST","report_export"):"sre_health:read",
    ("GET","report_snapshots_list"):"sre_health:read",
    # Stage 27 — deployment-recovery drill: plan/record/snapshot/verify writes,
    # plan_get/report are reads. All are local recorders; no real host I/O.
    ("POST","drill_plan"):"sre_source:configure",
    ("GET","drill_plan_get"):"sre_health:read",
    ("POST","drill_record"):"sre_source:configure",
    ("POST","drill_snapshot"):"sre_source:configure",
    ("POST","drill_verify"):"sre_source:configure",
    ("GET","drill_report"):"sre_health:read",
    ("POST","drill_report"):"sre_health:read",
    # Stage 29 — fault injection/rollback recorder + deterministic simulator.
    # Writes need configure; report is a read. Production targets need explicit
    # OPS_SRE_FAULT_TARGETS config, otherwise status=external_blocker (no fake success).
    ("POST","fault_inject"):"sre_source:configure",
    ("POST","fault_simulate"):"sre_source:configure",
    ("POST","fault_compare"):"sre_source:configure",
    ("POST","fault_rollback"):"sre_source:configure",
    ("GET","fault_report"):"sre_health:read",
    ("POST","fault_report"):"sre_health:read",
    # Stage 26 — performance & concurrency: index_plan/report are reads;
    # indexes_apply/cas_probe mutate local state (need configure). perf_measure
    # is evaluation-only over caller samples (no real load test).
    ("GET","perf_index_plan"):"sre_health:read",
    ("POST","perf_indexes_apply"):"sre_source:configure",
    ("POST","perf_measure"):"sre_health:read",
    ("POST","perf_report"):"sre_health:read",
    ("POST","perf_cas_probe"):"sre_source:configure",
    # Stage 33 — change-risk scoring: score is evaluation-only compute over
    # existing pilot data (no writes/external I/O), read actions are observations.
    ("POST","risk_score"):"sre_source:configure",
    ("GET","risk_explain"):"sre_health:read",
    ("GET","risk_report"):"sre_health:read",
    # Stage 31 — quota & rate limit.
    ("POST","quota_policy_set"):"sre_source:configure",
    ("POST","quota_check"):"sre_source:configure",
    ("GET","quota_policy_get"):"sre_health:read",
    ("GET","quota_policy_list"):"sre_health:read",
    ("GET","quota_usage"):"sre_health:read",
    # Stage 32 — anomaly detection (detect/trend are evaluate-only reads).
    ("POST","anomaly_detect"):"sre_health:read",
    ("POST","anomaly_trend"):"sre_health:read",
    ("GET","anomaly_report"):"sre_health:read",
    ("POST","anomaly_report"):"sre_health:read",
    # Stage 34 — knowledge recommendation.
    ("POST","knowledge_recommend"):"sre_health:read",
    ("GET","knowledge_recommend"):"sre_health:read",
    ("GET","knowledge_sources"):"sre_health:read",
    ("POST","knowledge_feedback"):"sre_source:configure",
    # Stage 36 — chaos engineering.
    ("POST","chaos_template"):"sre_source:configure",
    ("POST","chaos_approve"):"sre_source:configure",
    ("POST","chaos_execute"):"sre_source:configure",
    ("GET","chaos_report"):"sre_health:read",
    # Stage 35 — capacity/cost view (read-only what-if).
    ("GET","capacity_cost_view"):"sre_health:read",
    ("GET","capacity_cost_explain"):"sre_health:read",
    ("GET","capacity_cost_report"):"sre_health:read",
    ("POST","capacity_cost_scenario"):"sre_source:configure",
    # Stage 37 — federation view (register/revoke write, members/view read).
    ("POST","federation_register"):"sre_source:configure",
    ("POST","federation_revoke"):"sre_source:configure",
    ("GET","federation_members"):"sre_health:read",
    ("GET","federation_view"):"sre_health:read",
    # Stage 38 — compliance verify (write/audit) & report (read).
    ("POST","compliance_verify"):"sre_source:configure",
    ("GET","compliance_report"):"sre_health:read",
    # Stage 39 — open API registry; reads default, writes require explicit grant.
    ("POST","openapi_endpoint_register"):"sre_source:configure",
    ("GET","openapi_catalog"):"sre_health:read",
    ("GET","openapi_explain"):"sre_health:read",
    ("POST","openapi_webhook_subscribe"):"sre_source:configure",
    ("GET","openapi_receipt_check"):"sre_health:read",
    ("POST","openapi_credential_rotate"):"sre_source:configure",
    ("GET","openapi_credential_check"):"sre_health:read",
    ("POST","openapi_credential_revoke"):"sre_source:configure",
    ("GET","openapi_authorized_write"):"sre_health:read",
    # Stage 40-B — assistant is read-only, evaluation over registered facts.
    ("POST","assistant_ask"):"sre_health:read",
    ("GET","assistant_ask"):"sre_health:read",
    ("GET","assistant_sources"):"sre_health:read",
    # Stage 40-A — selfcheck_run writes an audit record; report is read-only.
    ("POST","selfcheck_run"):"sre_source:configure",
    ("GET","selfcheck_report"):"sre_health:read",
}


def _notification_receipt(handler,parsed):
    """A signature is the only principal on this bounded, strictly parsed route."""
    from service.sre_catalog import CatalogError
    service=APP.get('ext')
    if not service:return _send_json(handler,503,{'error':'通知服务未启用'})
    try:
        if handler.headers.get('Transfer-Encoding') or parsed.query:raise CatalogError('receipt_schema_invalid','回执请求无效',400)
        length=int(handler.headers.get('Content-Length','0'))
        if not 0<length<=4096:
            handler.close_connection=True
            raise CatalogError('receipt_size_invalid','回执大小无效',413 if length>4096 else 400)
        raw=handler.rfile.read(length)
        if handler.headers.get('Authorization'):raise CatalogError('receipt_signature_required','回执必须签名',401)
        result=service.sre_pilot.notifications.receive(raw,handler.headers.get('X-SRE-Signature',''),service.sre_pilot.clock())
        if not result['replayed'] and APP.get('iam'):
            APP['iam'].audit('provider:'+result['provider_id'],'sre_notification_receipt','签名回执已验证',
                             tenant=result['tenant'],module='sre',target=result['receipt_id'])
        return _send_json(handler,200,result)
    except CatalogError as exc:return _send_json(handler,exc.status,{'error':str(exc),'code':exc.code})
    except (ValueError,TypeError):return _send_json(handler,400,{'error':'回执请求无效','code':'receipt_schema_invalid'})
    except Exception:
        __import__('logging').getLogger(__name__).warning('通知回执处理失败')
        return _send_json(handler,500,{'error':'通知回执处理失败'})


def _ext_dispatch(handler, method, path, qs, payload):
    """平台扩展统一分派：读需 ext:read，写需 ext:admin。"""
    s = _require_auth(handler)
    if not s:
        return _send_json(handler, 401, {"error": "未登录"})
    svc = APP.get("ext")
    if not svc:
        return _send_json(handler, 503, {"error": "扩展服务未启用"})
    need = "ext:read" if (method == "GET" or path in _AI_READ_LIKE) else "ext:admin"
    action=path[len("/api/ext/sre/pilot/"):] if path.startswith("/api/ext/sre/pilot/") else None
    fine=_SRE_ACCESS.get((method,action))
    from service.sre_catalog import CatalogError
    identity_action=action in ("collector_identities","collector_activate","collector_revoke")
    notification_key_action=action in ('notification_key_activate','notification_key_rotate','notification_key_revoke')
    exclusive=("sre_identity:manage" if identity_action else 'sre_notify:manage' if notification_key_action else
               "sre_catalog:manage" if action=="service_archive" else None)
    permitted=(APP["iam"].check(s["user"],exclusive) if exclusive else
               APP["iam"].check(s["user"],need) or bool(fine and APP["iam"].check(s["user"],fine)))
    if not permitted:
        if exclusive:need=exclusive
        return _send_json(handler, 403, {"error": "无权限：%s" % need})
    # 系统管理接口单独校验，避免值班员因拥有 ext:admin 而越权改用户/角色/租户
    if path.startswith("/api/ext/sys/") and not APP["iam"].check(s["user"], "sys:user:view"):
        return _send_json(handler, 403, {"error": "无系统管理权限"})
    try:
        if method == "GET":
            code, obj = svc.api_get(path, qs, s)
            if fine == "sre_health:read" and not APP["iam"].check(s["user"],"ext:read"):
                obj=svc.sre_pilot.collectors.health_projection(obj)
        else:
            code, obj = svc.api_post(path, payload, s)
            if action not in ("sli_preview","slo_policy_preview","burn_policy_simulate","burn_policy_diff","alert_noise_preview","diagnostic_package","runbook_precheck","runbook_dry_run","approval_plan","capacity_analysis","risk_score","anomaly_detect","anomaly_trend","anomaly_report","knowledge_recommend","knowledge_sources","capacity_cost_view","capacity_cost_explain","capacity_cost_report","federation_members","federation_view","compliance_report","openapi_catalog","openapi_explain","openapi_receipt_check","openapi_credential_check","openapi_authorized_write","assistant_ask","assistant_sources","selfcheck_run") and not (
                    action in ("service_archive","sli_target","slo_policy","burn_policy","burn_evaluate",
                               "alert_event","maintenance_window","maintenance_cancel","notification_provider",
                               "notification_key_activate","notification_key_rotate","notification_key_revoke",
                               "release_gate_policy","release_permit","release_exemption",
                               "archive","credential_rotate","deletion_request") and obj.get('replayed')):
                APP["iam"].audit(s["user"], "ext:" + path.rsplit("/", 1)[-1],
                                 path[:120], module="ext",
                                 target=str(payload.get("id") or payload.get("name") or "")[:80])
        return _send_json(handler, code, obj)
    except CatalogError as exc:
        return _send_json(handler,exc.status,{"error":str(exc),"code":exc.code,"details":exc.details})
    except ValueError as e:
        return _send_json(handler, 400, {"error": str(e)})
    except Exception as e:
        if action and action.startswith('notification_'):
            __import__('logging').getLogger(__name__).warning('通知管理处理失败')
            return _send_json(handler,500,{'error':'通知服务处理失败'})
        __import__("logging").getLogger(__name__).warning(
            "扩展 API 异常 %s: %s", path, e)
        return _send_json(handler, 500, {"error": "扩展服务处理失败: %s" % str(e)[:200]})


def _ext_public_push(handler, path, payload):
    """外部告警/日志/指标推送：以接入源令牌鉴权，无需平台会话（多方式集成入口）。"""
    svc = APP.get("ext")
    if not svc:
        return _send_json(handler, 503, {"error": "扩展服务未启用"})
    # V2 接入工作台：按配置 ID + 令牌鉴权，复用同一 Mixin 真实入库
    if path == "/api/ext/v2/ingest/push":
        cid = str(payload.get("config_id") or payload.get("id") or "").strip()
        token = str(payload.get("token") or "").strip()
        if not cid:
            return _send_json(handler, 401, {"error": "缺少 config_id"})
        match = None
        for tenant in APP["iam"].tenants:
            cfg = svc.entity(tenant, "ingest_config", cid)
            if not cfg or not cfg.get("enabled"):
                continue
            want = str(cfg.get("token") or "")
            if want and want != token:
                continue
            match = (tenant, cfg)
            break
        if not match:
            return _send_json(handler, 401, {"error": "接入配置不存在、已停用或令牌无效"})
        try:
            code, obj = svc.v2_api_post(
                "/api/ext/v2/ingest/push", payload,
                {"user": "integration", "tenant": match[0]})
            return _send_json(handler, code, obj)
        except ValueError as e:
            return _send_json(handler, 400, {"error": str(e)})
        except Exception as e:
            return _send_json(handler, 500, {"error": "推送失败: %s" % str(e)[:160]})
    token = str(payload.get("token") or "")
    wanted = payload.get("source") or payload.get("source_id") or ""
    kind = "alert_source" if "alert" in path else "log_source"
    match = None
    for tenant in APP["iam"].tenants:
        for src in svc.entities(tenant, kind):
            if not src.get("enabled"):
                continue
            if wanted and wanted not in (src.get("code"), src.get("id"), src.get("name")):
                continue
            if token and str(src.get("token") or "") == token:
                match = (tenant, src)
                break
            if not token and "http" in (src.get("code") or src.get("kind") or ""):
                match = (tenant, src)
        if match:
            break
    if not match:
        return _send_json(handler, 401, {"error": "接入令牌无效或接入源不存在"})
    tenant, src = match
    session = {"user": "integration", "tenant": tenant}
    try:
        if kind == "alert_source":
            code, obj = svc.api_post("/api/ext/alert/push", dict(
                payload, source=src.get("code")), session)
        else:
            code, obj = svc.api_post("/api/ext/log/push", dict(
                payload, source_id=src.get("id")), session)
        return _send_json(handler, code, obj)
    except ValueError as e:
        return _send_json(handler, 400, {"error": str(e)})
    except Exception as e:
        return _send_json(handler, 500, {"error": "推送失败: %s" % str(e)[:160]})


def _get_cookie(handler, name):
    c = handler.headers.get("Cookie")
    if not c:
        return None
    sc = http.cookies.SimpleCookie()
    try:
        sc.load(c)
    except Exception:
        return None
    m = sc.get(name)
    return m.value if m else None


def _require_auth(handler):
    sid = _get_cookie(handler, "sid")
    if not sid:
        return None
    s = APP["iam"].sessions.get(sid)
    if not s:
        return None
    return s


def _current_user(handler):
    s = _require_auth(handler)
    return s["user"] if s else "system"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # 静默日志

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            return b""
        return self.rfile.read(length)

    # ---------------- GET ----------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path == "/api/health":
            return _send_json(self, 200, {"status": "ok"})
        # R6 探活端点：liveness 免依赖；readiness 探测数据库连通（均免登录）
        if path == "/healthz":
            return _send_json(self, 200, {"ok": True,
                                          "uptime": round(time.time() - _START_TS, 1)})
        if path == "/readyz":
            try:
                APP["repo"]._q("SELECT 1")
                db_ok = True
            except Exception:
                db_ok = False
            return _send_json(self, 200 if db_ok else 503,
                              {"ok": db_ok, "db": "up" if db_ok else "down"})
        if _collector_dispatch(self,"GET",path,qs,{}):
            return

        # 静态资源
        if path in ("/", "/index.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "portal.html"), CTYPES[".html"])
        if path in ("/dashboard", "/dashboard.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "dashboard.html"), CTYPES[".html"])
        if path in ("/screen-builder", "/screen-builder.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "screen-builder.html"), CTYPES[".html"])
        if path in ("/dashboard-view", "/dashboard-view.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "dashboard-view.html"), CTYPES[".html"])
        # 大屏全屏展示端（R5 新入口；文件由渲染组提供）
        if path in ("/screen-view", "/screen-view.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "screen-view.html"), CTYPES[".html"])
        if path in ("/cmdb-console", "/cmdb-console.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "cmdb-console.html"), CTYPES[".html"])
        if path in ("/ops-console", "/ops-console.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "ops-console.html"), CTYPES[".html"])
        # R4 独立能力页：ITSM 服务台 / SRE 服务与策略
        if path in ("/itsm-console", "/itsm-console.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "itsm-console.html"),
                              CTYPES[".html"])
        if path in ("/sre-console", "/sre-console.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "sre-console.html"),
                              CTYPES[".html"])
        # R6 电信增强工作台：重保/告警治理/数据接入/安全合规四合一
        if path in ("/telecom-console", "/telecom-console.html"):
            return _send_file(self, os.path.join(APP["web_dir"], "telecom-console.html"),
                              CTYPES[".html"])
        # 独立能力页：V2 术语字典 / 日志检索 / 指标趋势 / 接入工作台，
        # V3 告警处置台 / API 文档中心
        v2_pages = {
            "/glossary": "glossary.html", "/log-explorer": "log-explorer.html",
            "/log-ai": "log-ai.html",
            "/metric-explorer": "metric-explorer.html", "/ingest-studio": "ingest-studio.html",
            "/alert-console": "alert-console.html", "/api-docs": "api-docs.html",
            "/share-view": "share-view.html", "/share-view.html": "share-view.html",
        }
        if path in v2_pages or path + ".html" in v2_pages:
            fname = v2_pages.get(path) or v2_pages[path + ".html"]
            return _send_file(self, os.path.join(APP["web_dir"], fname), CTYPES[".html"])
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            fpath = os.path.join(APP["web_dir"], rel)
            ext = os.path.splitext(rel)[1]
            if os.path.isfile(fpath) and ext in CTYPES:
                return _send_file(self, fpath, CTYPES[ext])
            return _send_json(self, 404, {"error": "not found"})

        if path == "/api/health":
            return _send_json(self, 200, {"status": "ok"})

        # ---- 用户界面偏好（登录即可读写本人，主题色 / 明暗 / 布局个性化）----
        if path == "/api/prefs":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            try:
                rows = APP["repo"].list_user_prefs(s["user"])
            except Exception:
                rows = []
            prefs = {}
            for r in rows:
                try:
                    prefs[r["key"]] = json.loads(r["value"])
                except Exception:
                    prefs[r["key"]] = r["value"]
            return _send_json(self, 200, {"prefs": prefs})

        # ---- V4 站内信（登录即可，无需 ext:read/admin）----
        svc4 = APP.get("ext")
        if path == "/api/inbox/bell" and svc4:
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            return _send_json(self, 200, svc4.v4_bell(s["tenant"], {"user": s["user"]}))
        if path == "/api/inbox/list" and svc4:
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            o = _flat_qs(qs)
            o["user"] = s["user"]
            return _send_json(self, 200, svc4.v4_inbox(s["tenant"], o))
        if path == "/api/inbox/sub" and svc4:
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            return _send_json(self, 200, svc4.v4_sub_get(s["tenant"], {"user": s["user"]}))

        # ---- V4 只读分享：免登录解析令牌并返回创建者视角的只读视图 ----
        if path.startswith("/api/share/") and svc4:
            token = path[len("/api/share/"):].strip("/")
            try:
                r = svc4.v4_share_resolve(token)
                if not r.get("ok"):
                    return _send_json(self, 404, r)
                view = APP["factory"].build(r["by"] or "admin", r["tenant"],
                                            r["module"], r["sub"])
                # 只读分享：剥离操作按钮与行级动作，避免绕过权限
                view.pop("actions", None)
                for tb in [view] + (view.get("tables") or []):
                    if isinstance(tb, dict):
                        for row in (tb.get("rows") or []):
                            if isinstance(row, dict):
                                row.pop("__actions", None)
                r["view"] = view
                return _send_json(self, 200, r)
            except ValueError as e:
                return _send_json(self, 400, {"ok": False, "error": str(e)})
            except Exception as e:
                return _send_json(self, 500, {"ok": False,
                                              "error": "分享解析失败: %s" % str(e)[:160]})

        # ---- V4 报告快照下载（登录 + ext:read）----
        if path == "/api/report/snap/export" and svc4:
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "ext:read"):
                return _send_json(self, 403, {"error": "无导出权限"})
            o = _flat_qs(qs)
            fmt = "csv" if str(o.get("fmt") or "").lower() == "csv" else "json"
            try:
                content, name, mime = svc4.v4_report_snap_export(
                    s["tenant"], str(o.get("id") or ""), fmt)
            except ValueError as e:
                return _send_json(self, 400, {"error": str(e)})
            except Exception as e:
                return _send_json(self, 500, {"error": "导出失败: %s" % str(e)[:160]})
            return _send_download(self, content, name, mime)

        # ---- 统一数据导出（告警 / 指标 / 日志）----
        if path == "/api/export":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "ext:read"):
                return _send_json(self, 403, {"error": "无导出权限"})
            svc = APP.get("ext")
            if not svc:
                return _send_json(self, 503, {"error": "扩展服务未启用"})
            o = _flat_qs(qs)
            kind = str(o.get("kind") or "alert").strip()
            fmt = "json" if str(o.get("fmt") or "csv").lower() == "json" else "csv"
            if kind not in ("alert", "log", "metric"):
                return _send_json(self, 400, {"error": "导出类型只能是 alert / log / metric"})
            try:
                cols, rows = svc.v2_export(s["tenant"], kind, o)
                body = svc.v2_serialize(cols, rows, fmt)
            except ValueError as e:
                return _send_json(self, 400, {"error": str(e)})
            except Exception as e:
                return _send_json(self, 500, {"error": "导出失败: %s" % str(e)[:160]})
            name = "ops_%s_%s.%s" % (kind, time.strftime("%Y%m%d_%H%M%S"), fmt)
            ctype = ("application/json; charset=utf-8" if fmt == "json"
                     else "text/csv; charset=utf-8")
            return _send_download(self, body, name, ctype)

        # ---- 平台扩展统一入口 ----
        if path.startswith("/api/ext/"):
            return _ext_dispatch(self, "GET", path, qs, {})

        if path == "/api/me":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            uname = s["user"]
            try:
                ctx = APP["iam"].portal_context(uname, s["tenant"])
            except Exception:
                ctx = {"scope": {"label": "全部数据", "mode": "all"}, "quick": [],
                       "is_admin": False, "perm_total": 0, "menu_modules": 0,
                       "menu_subs": 0}
            # 下发实际权限点，供前端对表格「增/删/改/查」操作做按钮级显隐控制。
            # 超管为 ["*"]；接口侧的 IAM.check 仍是最终防线，前端仅做体验层收敛。
            try:
                perms = sorted(str(x) for x in APP["iam"].perms_of(uname))
            except Exception:
                perms = ["*"] if ctx.get("is_admin") else []
            return _send_json(self, 200, {
                "username": uname,
                "tenant": s["tenant"],
                "tenantName": APP["iam"].tenants.get(s["tenant"], s["tenant"]),
                "tenants": [{"id": t, "name": n} for t, n in APP["iam"].tenants.items()
                            if t in APP["iam"].accessible_tenants(uname)],
                "menu": APP["iam"].visible_menu(uname),
                "menu_aliases": __import__("service.iam", fromlist=["MENU_ALIASES"]).MENU_ALIASES,
                "menu_titles": __import__("service.iam", fromlist=["MENU_TITLES"]).MENU_TITLES,
                "roles": APP["iam"].users[uname]["roles"],
                "scope": ctx.get("scope", {}),
                "quick": ctx.get("quick", []),
                "is_admin": ctx.get("is_admin", False),
                "perms": perms,
                "caps": _perm_caps(perms),
                "perm_total": ctx.get("perm_total", 0),
                "menu_modules": ctx.get("menu_modules", 0),
                "menu_subs": ctx.get("menu_subs", 0),
            })

        if path == "/api/view":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            module = (qs.get("module") or [""])[0]
            sub = (qs.get("sub") or [""])[0]
            perm = _perm_of(module, sub)
            if perm and not APP["iam"].check(s["user"], perm):
                return _send_json(self, 403, {"error": "无权限访问该模块", "perm": perm})
            tenant = s["tenant"]
            view = APP["factory"].build(s["user"], tenant, module, sub, params=qs)
            return _send_json(self, 200, view)

        if path == "/api/report/monthly":
            from service import reporting as _rp
            if not APP.get("engine") or not APP.get("tickets"):
                return _send_json(self, 503, {"error": "未启用"})
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            month = (qs.get("month") or [""])[0]
            rep = _rp.MonthlyReport(APP["store"], APP["engine"], APP["tickets"],
                                    APP["lake"], APP["iam"]).build(s["tenant"], month or None)
            return _send_json(self, 200, rep)

        if path == "/api/report/monthly/export":
            from service import reporting as _rp
            if not APP.get("engine") or not APP.get("tickets"):
                return _send_json(self, 503, {"error": "未启用"})
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            month = (qs.get("month") or [""])[0]
            fmt = (qs.get("fmt") or ["html"])[0]
            rp = _rp.MonthlyReport(APP["store"], APP["engine"], APP["tickets"],
                                   APP["lake"], APP["iam"])
            rep = rp.build(s["tenant"], month or None)
            if fmt == "docx":
                body = rp.to_docx(rep)
                self.send_response(200)
                self.send_header("Content-Type",
                                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition",
                                 'attachment; filename="monthly_report_%s.docx"' % rep["meta"]["month"])
                self.end_headers()
                self.wfile.write(body)
                return
            doc = rp.to_html(rep)
            body = doc.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition",
                             'inline; filename="monthly_report_%s.html"' % rep["meta"]["month"])
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/engine/rules":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            return _send_json(self, 200, {"rules": APP["engine"].list_rules()})

        if path == "/api/engine/alerts":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            tenant = _require_auth(self)["tenant"]
            APP["engine"].evaluate(tenant)
            return _send_json(self, 200, {"alerts": APP["engine"].active_alerts(tenant)})

        if path == "/api/lake/info":
            if not APP.get("lake"):
                return _send_json(self, 503, {"error": "湖仓未启用"})
            tenant = _require_auth(self)["tenant"]
            return _send_json(self, 200, APP["lake"].info(tenant))

        if path == "/api/notify/channels":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            return _send_json(self, 200, {"channels": APP["notify"].list_channels()})

        if path == "/api/notify/subs":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            return _send_json(self, 200, {"subs": APP["notify"].list_subs()})

        if path == "/api/alert/silences":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            return _send_json(self, 200, {"silences": APP["engine"].list_silences()})

        # ---- CMDB 配置管理统一入口 ----
        if path.startswith("/api/cmdb/") and path not in _CMDB_LEGACY:
            return _cmdb_dispatch(self, "GET", path, qs, {})

        if path == "/api/cmdb/changes":
            try:
                rows = APP["repo"].list_changes()
            except Exception:
                rows = []
            return _send_json(self, 200, {"changes": rows})

        # ---- 配置中心 ----
        if path == "/api/config":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            grp = (qs.get("grp") or [""])[0]
            if grp:
                cfg = APP["repo"].list_configs(grp)
            else:
                cfg = APP["repo"].list_configs()
            out = [dict(c) for c in cfg]
            for c in out:
                if c.get("secret"):
                    c["value"] = "******" if c.get("value") else ""
            return _send_json(self, 200, {"configs": out})

        # ---- 指标采集任务 ----
        if path in ("/api/collect_tasks", "/api/collect_task/status"):
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "metric:collect"):
                return _send_json(self, 403, {"error": "无权限"})
            if path == "/api/collect_task/status":
                df = APP.get("dataflow")
                rt = df.collect_runtime(s["tenant"]) if df else {
                    "running": False, "enabled": False, "paused_count": 0,
                    "paused_systems": [], "last_skipped": 0,
                    "last_collect_ts": 0, "kafka_produced": 0}
                rt["linked"] = bool(df)
                if (qs.get("detail") or [""])[0] in ("1", "true", "yes"):
                    rt["detail"] = df.collect_detail(s["tenant"]) if df else {}
                return _send_json(self, 200, rt)
            tasks = APP["repo"].list_collect_tasks(s["tenant"])
            return _send_json(self, 200, {"tasks": [dict(t) for t in tasks]})

        # ---- 大屏数据源目录（设计器属性面板） ----
        if path == "/api/screen/sources":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not _screen_view_allowed(s["user"]):
                return _send_json(self, 403, {"error": "无权限"})
            return _send_json(self, 200, SS.catalog())

        # ---- 大屏模板库 ----
        if path == "/api/screen_templates" or path.startswith("/api/screen_templates/"):
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "screen:designer"):
                return _send_json(self, 403, {"error": "无权限"})
            if path == "/api/screen_templates":
                return _send_json(self, 200, {"templates": ST.list_templates()})
            key = path[len("/api/screen_templates/"):].strip("/")
            tpl = ST.get_template(key)
            if not tpl:
                return _send_json(self, 404, {"error": "模板不存在"})
            return _send_json(self, 200, {"template": tpl})

        # ---- 大屏看板 ----
        if path == "/api/dashboards" or path.startswith("/api/dashboards/"):
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not _screen_view_allowed(s["user"]):
                return _send_json(self, 403, {"error": "无权限"})
            if path == "/api/dashboards":
                status = (qs.get("status") or [""])[0]
                ds = APP["repo"].list_dashboards(s["tenant"], status or None)
                out = []
                for d in ds:
                    definition = _definition_of(d)
                    out.append({"id": d["id"], "name": d["name"], "status": d["status"],
                                "definition": definition, "linkage": definition["linkage"],
                                "created_by": d.get("created_by"),
                                "created": d.get("created"), "updated": d.get("updated")})
                return _send_json(self, 200, {"dashboards": out})
            did = path[len("/api/dashboards/"):]
            d = APP["repo"].get_dashboard(did)
            if not d or d.get("tenant") != s["tenant"]:
                return _send_json(self, 404, {"error": "看板不存在"})
            definition = _definition_of(d)
            return _send_json(self, 200, {"dashboard": {"id": d["id"], "name": d["name"],
                "status": d["status"], "definition": definition,
                "linkage": definition["linkage"], "created_by": d.get("created_by"),
                "created": d.get("created"), "updated": d.get("updated")}})

        # ---- 审计 ----
        if path == "/api/audit":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            action = (qs.get("action") or [""])[0]
            module = (qs.get("module") or [""])[0]
            limit = int((qs.get("limit") or ["300"])[0])
            try:
                rows = APP["repo"].list_audit(limit, action or None, module or None)
            except Exception:
                rows = []
            return _send_json(self, 200, {"audit": rows})

        # ---- 自监控 ----
        if path == "/api/sysmon":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            dfm = APP.get("dataflow")
            health = dfm.health() if dfm else []
            snap = dfm.snapshot() if dfm else {}
            return _send_json(self, 200, {"health": health, "stats": snap,
                                          "enabled": bool(snap.get("enabled"))})

        if path == "/api/v1/metrics/alert_top10":
            apikey = (qs.get("apikey") or [""])[0]
            if apikey != "demo-key":
                return _send_json(self, 401, {"error": "invalid apikey"})
            tenant = (qs.get("tenant") or ["hq"])[0]
            top = APP["store"].top10_by_alerts(tenant)
            return _send_json(self, 200, {
                "tenant": tenant,
                "data": [{"name": s.name, "dept": s.dept, "alerts": s.alerts} for s in top],
            })

        return _send_json(self, 404, {"error": "not found"})

    # ---------------- POST ----------------
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path=='/api/ext/sre/notifications/receipt':return _notification_receipt(self,parsed)
        body = self._read_body()
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            payload = {}
        if _collector_dispatch(self,"POST",path,{},payload):
            return

        if path == "/api/login":
            uname = payload.get("username", "")
            pwd = payload.get("password", "")
            sid = APP["iam"].login(uname, pwd)
            if not sid:
                # 登录失败入审计（V4 审计增强：含来源 IP）
                try:
                    APP["iam"].audit(uname or "-", "login_failed", "用户名或密码错误",
                                     ip=self.client_address[0], level="warn")
                except Exception:
                    pass
                return _send_json(self, 401, {"error": "用户名或密码错误"})
            sc = http.cookies.SimpleCookie()
            sc["sid"] = sid
            sc["sid"]["path"] = "/"
            sc["sid"]["httponly"] = "1"
            sc["sid"]["max-age"] = str(APP["iam"].sessions.session_life)
            self.send_response(200)
            self.send_header("Set-Cookie", sc.output(header="").strip())
            self.send_header("Content-Type", "application/json; charset=utf-8")
            body2 = json.dumps({"ok": True, "username": uname}).encode("utf-8")
            self.send_header("Content-Length", str(len(body2)))
            self.end_headers()
            self.wfile.write(body2)
            APP["iam"].audit(uname, "login", "登录成功")
            return

        # ---- V4 站内信写操作（登录即可，无需 ext:admin）----
        svc4 = APP.get("ext")
        if path in ("/api/inbox/read", "/api/inbox/read-all", "/api/inbox/sub/save") and svc4:
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            try:
                if path == "/api/inbox/read":
                    r = svc4.v4_inbox_read(s["tenant"], payload or {}, s["user"])
                elif path == "/api/inbox/read-all":
                    r = svc4.v4_inbox_read_all(s["tenant"], payload or {}, s["user"])
                else:
                    r = svc4.v4_sub_save(s["tenant"], payload or {}, s["user"])
            except ValueError as e:
                return _send_json(self, 400, {"error": str(e)})
            except Exception as e:
                return _send_json(self, 500, {"error": "处理失败: %s" % str(e)[:160]})
            return _send_json(self, 200, r)

        # ---- 外部系统告警 / 日志推送（令牌鉴权，无需登录）----
        if path in ("/api/ext/alert/push", "/api/ext/log/push",
                    "/api/ext/v2/ingest/push") and not _require_auth(self):
            return _ext_public_push(self, path, payload)

        if path == "/api/logout":
            sid = _get_cookie(self, "sid")
            if sid:
                APP["iam"].sessions.delete(sid)
            return _send_json(self, 200, {"ok": True})

        if path == "/api/tenant/switch":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            tid = payload.get("tenant", "")
            if tid not in APP["iam"].accessible_tenants(s["user"]):
                return _send_json(self, 403, {"error": "无权切换到该租户"})
            sid = _get_cookie(self, "sid")
            APP["iam"].sessions.set_tenant(sid, tid)
            APP["iam"].audit(s["user"], "tenant_switch", tid)
            return _send_json(self, 200, {"ok": True, "tenant": tid})

        # ---- 用户界面偏好保存（登录即可，只允许写本人）----
        if path == "/api/prefs":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            items = payload.get("prefs")
            if not isinstance(items, dict):
                return _send_json(self, 400, {"error": "prefs 必须是键值对象"})
            if len(items) > 64:
                return _send_json(self, 400, {"error": "一次最多保存 64 个偏好项"})
            try:
                for k, v in items.items():
                    k = str(k)[:64]
                    if not re.match(r"^[A-Za-z0-9_\-]{1,64}$", k):
                        raise ValueError("非法偏好键: %s" % k[:32])
                    raw = json.dumps(v, ensure_ascii=False)
                    if len(raw) > 4096:
                        raise ValueError("偏好值过大（上限 4KB）")
                    APP["repo"].save_user_pref(s["user"], k, raw)
            except ValueError as e:
                return _send_json(self, 400, {"error": str(e)})
            except Exception as e:
                return _send_json(self, 500, {"error": "偏好保存失败: %s" % str(e)[:120]})
            APP["iam"].audit(s["user"], "prefs_save", "保存 %d 项界面偏好" % len(items))
            return _send_json(self, 200, {"ok": True, "count": len(items)})

        # ---- 规则引擎 ----
        if path == "/api/engine/rule":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            r = APP["engine"].add_rule(__import__("service.engine", fromlist=["Rule"]).Rule(
                __import__("uuid").uuid4().hex[:8],
                payload.get("name", "新规则"),
                payload.get("target", "all"),
                payload.get("metric", "alerts"),
                payload.get("op", ">"),
                float(payload.get("threshold", 0)),
                payload.get("level", "一般"),
            ))
            APP["iam"].audit(_current_user(self), "rule_add", r.id)
            return _send_json(self, 200, {"ok": True, "rule": r.to_dict()})

        if path == "/api/engine/rule/toggle":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            ok = APP["engine"].set_enabled(payload.get("id"), bool(payload.get("enabled")))
            APP["iam"].audit(_current_user(self), "rule_toggle", "%s=%s" % (payload.get("id"), payload.get("enabled")))
            return _send_json(self, 200, {"ok": ok})

        if path == "/api/engine/rule/delete":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            ok = APP["engine"].delete_rule(payload.get("id"))
            APP["iam"].audit(_current_user(self), "rule_delete", payload.get("id"))
            return _send_json(self, 200, {"ok": ok})

        if path == "/api/engine/rule/update":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            rid = payload.get("id")
            fields = {}
            for c in ("name", "target", "metric", "op", "threshold", "level", "enabled", "action"):
                if c in payload and payload[c] not in (None, ""):
                    if c == "threshold":
                        try:
                            fields[c] = float(payload[c])
                        except (TypeError, ValueError):
                            pass
                    elif c == "enabled":
                        fields[c] = bool(payload[c])
                    else:
                        fields[c] = payload[c]
            ok = APP["engine"].update_rule(rid, fields)
            APP["iam"].audit(_current_user(self), "rule_update", rid)
            return _send_json(self, 200, {"ok": ok})

        # ---- 工单流转 ----
        if path == "/api/ticket/create":
            if not APP.get("tickets"):
                return _send_json(self, 503, {"error": "工单未启用"})
            s = _require_auth(self)
            tk = APP["tickets"].create(s["tenant"], payload.get("title", "未命名工单"),
                                      payload.get("system", "-"), payload.get("level", "一般"),
                                      payload.get("owner", s["user"]))
            APP["iam"].audit(s["user"], "ticket_create", tk.id)
            return _send_json(self, 200, {"ok": True, "ticket": tk.to_dict()})

        if path == "/api/ticket/create_from_alert":
            if not APP.get("tickets") or not APP.get("engine"):
                return _send_json(self, 503, {"error": "未启用"})
            s = _require_auth(self)
            alert_id = payload.get("alert_id")
            tenant = payload.get("tenant") or s["tenant"]
            alert = None
            for a in APP["engine"].alerts.values():
                if a.id == alert_id and a.tenant == tenant:
                    alert = a
            if not alert:
                return _send_json(self, 404, {"error": "告警不存在"})
            tk = APP["tickets"].create(tenant, f"{alert.system} {alert.rule_name}",
                                       alert.system, alert.level, "运维组", alert.id)
            APP["engine"].bind_ticket(alert.id, tk.id)
            APP["iam"].audit(s["user"], "ticket_from_alert", tk.id)
            return _send_json(self, 200, {"ok": True, "ticket": tk.to_dict()})

        if path == "/api/ticket/transition":
            if not APP.get("tickets"):
                return _send_json(self, 503, {"error": "工单未启用"})
            ok, msg = APP["tickets"].transition(payload.get("id"), payload.get("to"), payload.get("by"))
            if ok:
                APP["iam"].audit(_current_user(self), "ticket_transition",
                                 "%s->%s" % (payload.get("id"), payload.get("to")))
            return _send_json(self, 200 if ok else 400, {"ok": ok, "msg": msg})

        # ---- 通知渠道 ----
        if path == "/api/notify/channels":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            return _send_json(self, 200, {"channels": APP["notify"].list_channels()})

        if path == "/api/notify/channel":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            cfg = payload.get("config")
            if isinstance(cfg, str):
                try:
                    cfg = json.loads(cfg) if cfg.strip() else {}
                except Exception:
                    cfg = {}
            ch = APP["notify"].add_channel(payload.get("name", "新渠道"),
                                          payload.get("ctype", "邮件"), cfg or {}, True)
            APP["iam"].audit(_current_user(self), "channel_add", ch["id"])
            return _send_json(self, 200, {"ok": True, "channel": ch})

        if path == "/api/notify/channel/delete":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            ok = APP["notify"].delete_channel(payload.get("id"))
            APP["iam"].audit(_current_user(self), "channel_delete", payload.get("id"))
            return _send_json(self, 200, {"ok": ok})

        if path == "/api/notify/channel/toggle":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            ok = APP["notify"].update_channel(payload.get("id"), {"enabled": bool(payload.get("enabled"))})
            APP["iam"].audit(_current_user(self), "channel_toggle", "%s=%s" % (payload.get("id"), payload.get("enabled")))
            return _send_json(self, 200, {"ok": ok})

        if path == "/api/notify/channel/test":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            res = APP["notify"].test_channel(payload.get("id"))
            APP["iam"].audit(_current_user(self), "channel_test", payload.get("id"))
            return _send_json(self, 200, res)

        # ---- 告警订阅 / 通知策略 ----
        if path == "/api/notify/subs":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            return _send_json(self, 200, {"subs": APP["notify"].list_subs()})

        if path == "/api/notify/sub":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            rid = payload.get("rule_id")
            rname = ""
            if rid:
                for r in APP["engine"].list_rules():
                    if r["id"] == rid:
                        rname = r["name"]
                        break
            s = APP["notify"].add_sub(payload.get("name", "新订阅"), rid, rname,
                                      payload.get("channel_id"), payload.get("receiver", "-"),
                                      payload.get("level_filter", "all"), True,
                                      payload.get("freq", "实时"))
            APP["iam"].audit(_current_user(self), "sub_add", s["id"])
            return _send_json(self, 200, {"ok": True, "sub": s})

        if path == "/api/notify/sub/delete":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            ok = APP["notify"].delete_sub(payload.get("id"))
            APP["iam"].audit(_current_user(self), "sub_delete", payload.get("id"))
            return _send_json(self, 200, {"ok": ok})

        if path == "/api/notify/sub/toggle":
            if not APP.get("notify"):
                return _send_json(self, 503, {"error": "未启用"})
            ok = APP["notify"].toggle_sub(payload.get("id"), bool(payload.get("enabled")))
            APP["iam"].audit(_current_user(self), "sub_toggle", "%s=%s" % (payload.get("id"), payload.get("enabled")))
            return _send_json(self, 200, {"ok": ok})

        # ---- 静默 / 维护窗口 ----
        if path == "/api/alert/silences":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            return _send_json(self, 200, {"silences": APP["engine"].list_silences()})

        if path == "/api/alert/silence":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            import time as _tm
            s = APP["engine"].add_silence({
                "id": __import__("uuid").uuid4().hex[:8],
                "name": payload.get("name", "静默窗口"),
                "scope_type": payload.get("scope_type", "all"),
                "scope_value": payload.get("scope_value", "all"),
                "level_filter": payload.get("level_filter", "all"),
                "start_ts": _tm.time(),
                "end_ts": _tm.time() + float(payload.get("window_minutes", 60)) * 60,
                "reason": payload.get("reason", ""),
                "created_by": _current_user(self),
                "created": _tm.time(),
            })
            APP["iam"].audit(_current_user(self), "silence_add", s["id"])
            return _send_json(self, 200, {"ok": True, "silence": s})

        if path == "/api/alert/silence/delete":
            if not APP.get("engine"):
                return _send_json(self, 503, {"error": "引擎未启用"})
            ok = APP["engine"].remove_silence(payload.get("id"))
            APP["iam"].audit(_current_user(self), "silence_delete", payload.get("id"))
            return _send_json(self, 200, {"ok": ok})

        # ---- 平台扩展统一入口 ----
        if path.startswith("/api/ext/"):
            return _ext_dispatch(self, "POST", path, {}, payload)

        # ---- CMDB 配置管理统一入口 ----
        if path.startswith("/api/cmdb/") and path not in _CMDB_LEGACY:
            return _cmdb_dispatch(self, "POST", path, {}, payload)

        if path == "/api/cmdb/change":
            import uuid as _uuid
            import time as _tm
            c = {
                "id": _uuid.uuid4().hex[:10],
                "sys_name": payload.get("sys_name", ""),
                "ctype": payload.get("ctype", "配置变更"),
                "applicant": payload.get("applicant") or _current_user(self),
                "reason": payload.get("reason", ""),
                "status": "审批中",
                "created": _tm.time(),
            }
            APP["repo"].save_change(c)
            APP["iam"].audit(_current_user(self), "change_add", c["id"])
            return _send_json(self, 200, {"ok": True, "change": c})

        if path == "/api/cmdb/change/delete":
            APP["repo"].delete_change(payload.get("id"))
            APP["iam"].audit(_current_user(self), "change_delete", payload.get("id"))
            return _send_json(self, 200, {"ok": True})

        # ---- 数据湖 ----
        if path == "/api/lake/snapshot":
            if not APP.get("lake"):
                return _send_json(self, 503, {"error": "湖仓未启用"})
            tenant = payload.get("tenant") or _require_auth(self)["tenant"]
            gold = APP["lake"].snapshot(tenant)
            return _send_json(self, 200, {"ok": True, "gold": gold})

        # ---- 配置中心：更新配置项 ----
        if path == "/api/config":
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "config:general"):
                return _send_json(self, 403, {"error": "无权限"})
            grp = payload.get("grp", "")
            key = payload.get("key", "")
            value = payload.get("value", "")
            if not key:
                return _send_json(self, 400, {"error": "缺少 key"})
            existing = APP["repo"].get_config(key)
            if not existing:
                return _send_json(self, 404, {"error": "配置项不存在"})
            val_type = existing.get("val_type", "text")
            secret = existing.get("secret", 0)
            desc = existing.get("desc", "")
            if secret and (value is None or value == ""):
                value = existing.get("value", "")
            APP["repo"].set_config(grp or existing.get("grp", ""), key, value,
                                  val_type, secret, desc)
            APP["iam"].audit(s["user"], "config_update",
                             "%s=%s" % (key, ("******" if secret else value)),
                             module="config")
            if APP.get("dataflow"):
                APP["dataflow"].reload_cfg()
            return _send_json(self, 200, {"ok": True})

        # ---- 指标采集任务 ----
        if path == "/api/collect_task" or path in ("/api/collect_task/toggle",
                                                   "/api/collect_task/delete",
                                                   "/api/collect_task/run",
                                                   "/api/collect_task/interval"):
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "metric:collect"):
                return _send_json(self, 403, {"error": "无权限"})
            repo = APP["repo"]
            df = APP.get("dataflow")

            # 立即采集一次：让启停设置在真实采集器上立即生效并可观测
            if path == "/api/collect_task/run":
                if not df:
                    return _send_json(self, 200, {"ok": False, "error": "数据流模块未启用"})
                df.sync_collect_tasks(s["tenant"])
                # 手动「立即采集」忽略各任务的间隔限制，保证按钮所见即所得
                produced = df.collect_once(s["tenant"], force=True)
                skipped = df.stats.get("last_skipped", 0)
                rt = df.collect_runtime(s["tenant"])
                APP["iam"].audit(s["user"], "collect_task_run",
                                 "produced=%d skipped=%d force=1" % (produced, skipped),
                                 module="metric")
                hint = "" if produced else "（未产生事件：请确认 Kafka 已就绪，或是否所有任务均已暂停）"
                message = ("本次强制采集产生 %d 条事件，跳过 %d 个暂停/异常系统；"
                           "后台按任务间隔调度（粒度 %ss，上轮延后 %s 个系统）%s") % (
                    produced, skipped, rt.get("tick_seconds", 2),
                    rt.get("last_deferred", 0), hint)
                return _send_json(self, 200, {
                    "ok": True, "produced": produced, "skipped": skipped,
                    "paused_count": rt["paused_count"], "forced": True,
                    "tick_seconds": rt.get("tick_seconds", 2),
                    "last_deferred": rt.get("last_deferred", 0),
                    "hint": hint, "message": message})

            if path == "/api/collect_task/interval":
                # 批量调整采集间隔：数据库与采集器调度表一起更新，缩短间隔立即生效
                try:
                    iv = max(1, min(3600, int(payload.get("interval") or 60)))
                except (TypeError, ValueError):
                    iv = 60
                names = payload.get("sys_names") or []
                targets = [x for x in repo.list_collect_tasks(s["tenant"])
                           if not names or x.get("sys_name") in names]
                for x in targets:
                    repo.update_collect_task(x["id"], {"interval": iv})
                if df:
                    df.sync_collect_tasks(s["tenant"])
                APP["iam"].audit(s["user"], "collect_task_interval",
                                 "interval=%s updated=%d" % (iv, len(targets)), module="metric")
                return _send_json(self, 200, {
                    "ok": True, "interval": iv, "updated": len(targets),
                    "message": "已把 %d 个采集任务的间隔设为 %d 秒并下发采集器" % (len(targets), iv)})

            if path == "/api/collect_task/toggle":
                tid = payload.get("id", "")
                task = next((x for x in repo.list_collect_tasks(s["tenant"]) if x["id"] == tid), None)
                if not task:
                    return _send_json(self, 404, {"error": "采集任务不存在"})
                new_status = "暂停" if task.get("status") == "采集中" else "采集中"
                repo.update_collect_task(tid, {"status": new_status})
                # 实时下发到采集器（不再只是改数据库字段）
                if df:
                    df.set_collect_enabled(task.get("sys_name", ""),
                                           new_status == "采集中", s["tenant"])
                APP["iam"].audit(s["user"], "collect_task_toggle", "%s->%s" % (tid, new_status), module="metric")
                return _send_json(self, 200, {"ok": True, "status": new_status,
                                              "linked": bool(df)})
            if path == "/api/collect_task/delete":
                tid = payload.get("id", "")
                repo.delete_collect_task(tid)
                if df:
                    df.sync_collect_tasks(s["tenant"])
                APP["iam"].audit(s["user"], "collect_task_delete", tid, module="metric")
                return _send_json(self, 200, {"ok": True})
            # 新建 / 更新
            tid = payload.get("id")
            if tid:
                repo.update_collect_task(tid, payload)
            else:
                tid = "ct-%s-%d" % (s["tenant"], int(time.time()))
                repo.save_collect_task({
                    "id": tid, "tenant": s["tenant"], "name": payload.get("name", ""),
                    "sys_name": payload.get("sys_name", ""), "source": payload.get("source", "Prometheus"),
                    "target": payload.get("target", ""), "interval": int(payload.get("interval", 60) or 60),
                    "status": payload.get("status", "采集中"), "last_time": 0,
                    "metrics_count": int(payload.get("metrics_count", 0) or 0),
                    "owner": s["user"], "created": time.time()})
            if df:
                df.sync_collect_tasks(s["tenant"])
            APP["iam"].audit(s["user"], "collect_task_save", tid, module="metric")
            return _send_json(self, 200, {"ok": True, "id": tid})

        # ---- 大屏模板一键克隆 ----
        if path.startswith("/api/screen_templates/") and path.endswith("/clone"):
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "screen:designer"):
                return _send_json(self, 403, {"error": "无权限"})
            key = path[len("/api/screen_templates/"):-len("/clone")].strip("/")
            tpl = ST.get_template(key)
            if not tpl:
                return _send_json(self, 404, {"error": "模板不存在"})
            sys_name = (payload.get("sys") or "").strip()
            raw_definition = ST.clone_definition(key, sys_name)
            definition, errors = SS.normalize_and_validate(raw_definition)
            if errors:
                return _send_json(self, 400, {"error": "模板 definition 不合法",
                                              "details": errors})
            name = (payload.get("name") or "").strip() or (tpl["name"] + " 副本")
            did = "db-%s-%d" % (s["tenant"], int(time.time() * 1000))
            APP["repo"].save_dashboard({
                "id": did, "tenant": s["tenant"], "name": name, "status": "draft",
                "definition": definition,
                "created_by": s["user"], "created": time.time()})
            APP["iam"].audit(s["user"], "dashboard_clone",
                             "%s from %s sys=%s" % (did, key, sys_name), module="screen")
            comp_count = sum(len(pg["components"]) for pg in definition["pages"])
            return _send_json(self, 200, {
                "ok": True, "id": did, "name": name,
                "message": "已从模板「%s」克隆 %d 个面板" % (tpl["name"], comp_count)})

        # ---- 大屏看板 ----
        if path == "/api/dashboards" or path.startswith("/api/dashboards/"):
            s = _require_auth(self)
            if not s:
                return _send_json(self, 401, {"error": "未登录"})
            if not APP["iam"].check(s["user"], "screen:designer"):
                return _send_json(self, 403, {"error": "无权限"})
            repo = APP["repo"]
            if path == "/api/dashboards":
                raw_def = payload.get("definition")
                definition, errors = SS.normalize_and_validate(
                    raw_def if raw_def is not None else [])
                if errors:
                    return _send_json(self, 400, {"error": "definition 不合法",
                                                  "details": errors})
                did = "db-%s-%d" % (s["tenant"], int(time.time()))
                repo.save_dashboard({"id": did, "tenant": s["tenant"],
                                     "name": payload.get("name") or "未命名看板",
                                     "status": "draft",
                                     "definition": definition,
                                     "created_by": s["user"], "created": time.time()})
                APP["iam"].audit(s["user"], "dashboard_create", did, module="screen")
                return _send_json(self, 200, {"ok": True, "id": did})
            did = path[len("/api/dashboards/"):]
            if did.endswith("/clone"):
                src_id = did[:-len("/clone")]
                src = repo.get_dashboard(src_id)
                if not src or src.get("tenant") != s["tenant"]:
                    return _send_json(self, 404, {"error": "看板不存在"})
                definition, errors = SS.normalize_and_validate(_definition_of(src))
                if errors:
                    return _send_json(self, 400, {"error": "看板 definition 不合法",
                                                  "details": errors})
                name = (payload.get("name") or "").strip() or (
                    (src.get("name") or "未命名看板") + " 副本")
                new_id = "db-%s-%d" % (s["tenant"], int(time.time() * 1000))
                repo.save_dashboard({
                    "id": new_id, "tenant": s["tenant"], "name": name,
                    "status": "draft", "definition": definition,
                    "created_by": s["user"], "created": time.time()})
                APP["iam"].audit(s["user"], "dashboard_clone",
                                 "%s from %s" % (new_id, src_id), module="screen")
                return _send_json(self, 200, {"ok": True, "id": new_id,
                                              "name": name})
            if did.endswith("/publish"):
                repo.set_dashboard_status(did[:-8], "published")
                APP["iam"].audit(s["user"], "dashboard_publish", did[:-8], module="screen")
                return _send_json(self, 200, {"ok": True})
            if did.endswith("/unpublish"):
                repo.set_dashboard_status(did[:-10], "draft")
                APP["iam"].audit(s["user"], "dashboard_unpublish", did[:-10], module="screen")
                return _send_json(self, 200, {"ok": True})
            if did.endswith("/delete"):
                repo.delete_dashboard(did[:-7])
                APP["iam"].audit(s["user"], "dashboard_delete", did[:-7], module="screen")
                return _send_json(self, 200, {"ok": True})
            # 更新（name / definition）
            d = repo.get_dashboard(did)
            if not d or d.get("tenant") != s["tenant"]:
                return _send_json(self, 404, {"error": "看板不存在"})
            # 只带 name 时保留原有面板与联动配置，避免误清空
            if "definition" in payload:
                new_def, errors = SS.normalize_and_validate(payload["definition"])
                if errors:
                    return _send_json(self, 400, {"error": "definition 不合法",
                                                  "details": errors})
            else:
                new_def = _definition_of(d)
            repo.save_dashboard({"id": did, "tenant": s["tenant"],
                                 "name": payload.get("name", d.get("name", "未命名看板")),
                                 "status": d.get("status", "draft"),
                                 "definition": new_def,
                                 "created_by": d.get("created_by", ""),
                                 "created": d.get("created", time.time())})
            return _send_json(self, 200, {"ok": True})

        return _send_json(self, 404, {"error": "not found"})


def _perm_of(module, sub):
    # 合并后的菜单只保留入口，但通过「本页分区」仍可访问历史子菜单；
    # 鉴权查全量能力表，避免被合并的能力点变成无鉴权可访问。
    from service import iam as _iam
    return _iam.perm_for(module, sub)
