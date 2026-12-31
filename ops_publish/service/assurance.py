# -*- coding: utf-8 -*-
"""R6 重保模式（电信重大活动保障）：计划报备 / 状态流转 / 告警升档 / 战报。

- 表由 ``AssuranceService.ensure()`` 幂等创建，SQLite / MySQL 双兼容；
- ``tick()`` 驱动 draft → active → closed 状态流转（集成层定时调用）；
- ``annotate()`` 由告警治理管道调用：命中活跃重保时按等级升档并打标；
- 告警数据来源全部经 platform 动态探测（``alertgov.recent_alerts`` 或
  ``platform.repo`` 的 ``ext_alert_events`` 表），本模块不 import alertgov，
  也不修改 ``db.py`` / ``ext.py`` / ``api.py``，由集成层注册与分派。
"""

import json
import threading
import time
import uuid

from service import common

LEVELS = ("特级", "一级", "二级")
SEVS = ("SEV1", "SEV2", "SEV3", "SEV4")

_LEVEL_RANK = {"特级": 1, "一级": 2, "二级": 3}
_SEV_RANK = {"SEV1": 1, "SEV2": 2, "SEV3": 3, "SEV4": 4}
_RANK_SEV = {1: "SEV1", 2: "SEV2", 3: "SEV3", 4: "SEV4"}
_BASELINE_DAYS = 7
_ROUTE_PREFIX = "api/ext/assurance/"
_ACTION_NAMES = {"active": "activated", "closed": "closed"}


class AssuranceError(ValueError):
    """带 HTTP 语义的重保业务异常。"""

    def __init__(self, message, status=400, code="assurance_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _j(value, default):
    # R7：保留本地实现——_decode 的 report 解析传 default=None 依赖原样返回
    # None（统一版会归一为 {}，把 API 的 report: null 变 {}，外部行为不等价）。
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    if value is None:
        return default
    return value


# R7：统一工具层——原本地 _js/_fmt_ts 实现收敛至 service.common
# （_js 调用点单参等价；_fmt_ts 唯一调用点 :320 传 float，行为等价）。
_js = common.jdumps
_fmt_ts = common.fmt_ts


def sev_boost(level, sev):
    """重保升档矩阵：级别 × 告警级别 → (升档后级别, 是否实际升档)。

    - 特级：SEV4→SEV3、SEV3→SEV2、SEV2→SEV1、SEV1 封顶（不再升档）；
    - 一级：仅 SEV2→SEV1；
    - 二级：不升档只标记。
    """
    sev = str(sev or "").strip().upper()
    rank = _SEV_RANK.get(sev)
    if rank is None:
        return sev, False
    if level == "特级":
        new_rank = max(1, rank - 1)
    elif level == "一级":
        if sev != "SEV2":
            return sev, False
        new_rank = 1
    else:
        return sev, False
    new_sev = _RANK_SEV[new_rank]
    return new_sev, (new_sev != sev)


_PLAN_COLS = (
    "id", "tenant", "name", "level", "start_ts", "end_ts", "systems",
    "status", "owner", "baseline", "report", "created", "updated",
)
_LOG_COLS = ("id", "assurance_id", "tenant", "ts", "actor", "action", "detail")

_DDL = (
    """CREATE TABLE IF NOT EXISTS assurances(
        id VARCHAR(64) NOT NULL, tenant VARCHAR(64) NOT NULL,
        name VARCHAR(160) NOT NULL, level VARCHAR(16) NOT NULL,
        start_ts REAL NOT NULL DEFAULT 0, end_ts REAL NOT NULL DEFAULT 0,
        systems TEXT, status VARCHAR(16) NOT NULL DEFAULT 'draft',
        owner VARCHAR(80) NOT NULL DEFAULT '', baseline TEXT, report TEXT,
        created REAL NOT NULL DEFAULT 0, updated REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (tenant, id))""",
    """CREATE TABLE IF NOT EXISTS assurance_logs(
        id VARCHAR(64) NOT NULL, assurance_id VARCHAR(64) NOT NULL,
        tenant VARCHAR(64) NOT NULL, ts REAL NOT NULL DEFAULT 0,
        actor VARCHAR(80) NOT NULL DEFAULT '', action VARCHAR(48) NOT NULL DEFAULT '',
        detail TEXT,
        PRIMARY KEY (tenant, id))""",
)

_INDEX_SQLITE = (
    "CREATE INDEX IF NOT EXISTS idx_assurances_status "
    "ON assurances(tenant,status,updated)",
    "CREATE INDEX IF NOT EXISTS idx_assurance_logs_plan "
    "ON assurance_logs(tenant,assurance_id,ts)",
)

_INDEX_MYSQL = (
    ("idx_assurances_status", "assurances", ("tenant", "status", "updated")),
    ("idx_assurance_logs_plan", "assurance_logs", ("tenant", "assurance_id", "ts")),
)


class AssuranceService:
    """重保模式服务：保障计划、状态流转、告警升档与战报。"""

    def __init__(self, repo=None, iam=None, platform=None, clock=None):
        self.repo = repo if repo is not None else getattr(platform, "repo", None)
        self.platform = platform
        self.iam = iam if iam is not None else getattr(platform, "iam", None)
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._ensured = False
        self.ensure()

    # ---------------------------------------------------------------- 建表
    def ensure(self):
        """幂等创建重保表（SQLite / MySQL 双兼容 DDL）。"""
        with self._lock:
            if self._ensured:
                return self
            repo = self.repo
            if repo is None:
                return self
            sqlite = bool(getattr(repo, "_is_sqlite", True))
            suffix = "" if sqlite else " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            for sql in _DDL:
                repo._exec(sql + suffix)
            if sqlite:
                for sql in _INDEX_SQLITE:
                    repo._exec(sql)
            else:
                for name, table, cols in _INDEX_MYSQL:
                    try:
                        repo._exec("CREATE INDEX %s ON %s(%s)" % (
                            name, table, ",".join("`%s`" % c for c in cols)))
                    except Exception:
                        pass
            self._ensured = True
        return self

    # ---------------------------------------------------------------- 基础读写
    def _now(self):
        return float(self.clock())

    def _decode(self, row):
        plan = dict(row)
        systems = _j(plan.get("systems"), [])
        plan["systems"] = [str(s) for s in systems] if isinstance(systems, list) else []
        baseline = _j(plan.get("baseline"), {})
        plan["baseline"] = baseline if isinstance(baseline, dict) else {}
        report = _j(plan.get("report"), None)
        plan["report"] = report if isinstance(report, dict) else None
        for col in ("start_ts", "end_ts", "created", "updated"):
            try:
                plan[col] = float(plan.get(col) or 0)
            except (TypeError, ValueError):
                plan[col] = 0.0
        return plan

    def _with_window(self, plan, now):
        plan["in_window"] = bool(plan["start_ts"] <= now <= plan["end_ts"])
        return plan

    def _get(self, tenant, pid):
        rows = self.repo._q(
            "SELECT * FROM assurances WHERE tenant=? AND id=?",
            (tenant, str(pid or "")))
        return self._decode(rows[0]) if rows else None

    def _save(self, plan):
        values = []
        for col in _PLAN_COLS:
            value = plan.get(col)
            if col in ("systems", "baseline", "report"):
                value = _js(value) if value is not None else None
            elif value is None:
                value = ""
            values.append(value)
        self.repo._upsert("assurances", list(_PLAN_COLS), tuple(values))

    def _logs(self, tenant, pid):
        rows = self.repo._q(
            "SELECT * FROM assurance_logs WHERE tenant=? AND assurance_id=? "
            "ORDER BY ts, id", (tenant, str(pid or "")))
        return [dict(r) for r in rows]

    def _add_log_row(self, tenant, pid, ts, actor, action, detail):
        log = {
            "id": "al-" + uuid.uuid4().hex[:16],
            "assurance_id": str(pid or ""),
            "tenant": tenant,
            "ts": float(ts),
            "actor": str(actor or "system")[:80],
            "action": str(action or "")[:48],
            "detail": str(detail or ""),
        }
        self.repo._upsert("assurance_logs", list(_LOG_COLS),
                          tuple(log[c] for c in _LOG_COLS))
        return log

    def _audit(self, user, action, detail, tenant, target=""):
        if not self.iam:
            return
        try:
            self.iam.audit(str(user or "system"), action, detail,
                           tenant=tenant, module="assurance",
                           target=str(target or "")[:80])
        except TypeError:
            try:
                self.iam.audit(str(user or "system"), action, detail)
            except Exception:
                pass
        except Exception:
            pass

    # ---------------------------------------------------------------- 告警数据源
    def _fetch_alerts(self, tenant, start_ts, end_ts):
        """告警数据来源动态探测：platform.alertgov.recent_alerts 优先，
        否则查 platform.repo 的 ext_alert_events 表（ts 闭区间）。

        无数据源或查询失败返回 None（调用方按空统计处理，不阻塞业务）。
        """
        gov = getattr(self.platform, "alertgov", None)
        fetch = getattr(gov, "recent_alerts", None)
        if callable(fetch):
            rows = fetch(tenant, float(start_ts), float(end_ts))
            if isinstance(rows, (list, tuple)):
                return [r for r in rows if isinstance(r, dict)]
            return []
        repo = getattr(self.platform, "repo", None) or self.repo
        if repo is None:
            return None
        try:
            return repo._q(
                "SELECT * FROM ext_alert_events WHERE tenant=? AND ts BETWEEN ? AND ?",
                (tenant, float(start_ts), float(end_ts)))
        except Exception:
            return None

    def _compute_baseline(self, tenant, start_ts):
        """取重保开始前 7 天日均告警量；取不到返回 {}（不阻塞创建）。"""
        begin = float(start_ts) - _BASELINE_DAYS * 86400.0
        alerts = self._fetch_alerts(tenant, begin, float(start_ts))
        if alerts is None:
            return {}
        total = len(alerts)
        return {
            "window_days": _BASELINE_DAYS,
            "alerts_total": total,
            "daily_avg": round(total / float(_BASELINE_DAYS), 2),
        }

    # ---------------------------------------------------------------- 计划
    def _gen_id(self, tenant, now):
        """生成计划 id：as-{tenant}-{ts}；同秒冲突时追加短随机后缀。"""
        base = "as-%s-%d" % (tenant, int(now))
        pid = base
        while self._get(tenant, pid) is not None:
            pid = "%s-%s" % (base, uuid.uuid4().hex[:4])
        return pid

    def create_plan(self, tenant, payload, user):
        """创建重保计划（保障前报备）：校验 → 生成 id → 基线快照 → draft。"""
        if not isinstance(payload, dict):
            raise AssuranceError("请求体必须为 JSON 对象", 400, "invalid_payload")
        with self._lock:
            self.ensure()
            name = str(payload.get("name") or "").strip()
            if not name:
                raise AssuranceError("重保名称不能为空", 400, "missing_name")
            level = str(payload.get("level") or "").strip()
            if level not in LEVELS:
                raise AssuranceError(
                    "重保级别无效: %s（须为 特级/一级/二级）" % level,
                    400, "invalid_level")
            try:
                start_ts = float(payload.get("start_ts"))
                end_ts = float(payload.get("end_ts"))
            except (TypeError, ValueError):
                raise AssuranceError(
                    "开始/结束时间必须为数字时间戳", 400, "invalid_ts")
            if start_ts <= 0:
                raise AssuranceError("开始时间必须大于 0", 400, "invalid_start_ts")
            if end_ts <= start_ts:
                raise AssuranceError(
                    "结束时间必须晚于开始时间", 400, "invalid_time_window")
            systems = payload.get("systems")
            if not isinstance(systems, (list, tuple)):
                raise AssuranceError("保障系统列表必须为数组", 400, "invalid_systems")
            systems = [str(s).strip() for s in systems if str(s or "").strip()]
            owner = str(payload.get("owner") or "").strip()
            now = self._now()
            pid = self._gen_id(tenant, now)
            baseline = self._compute_baseline(tenant, start_ts)
            plan = {
                "id": pid, "tenant": tenant, "name": name[:160], "level": level,
                "start_ts": start_ts, "end_ts": end_ts, "systems": systems,
                "status": "draft", "owner": owner[:80], "baseline": baseline,
                "report": None, "created": now, "updated": now,
            }
            self._save(plan)
            self._add_log_row(tenant, pid, now, user or "system", "created",
                              "创建重保计划（%s，%s → %s）" % (
                                  level, _fmt_ts(start_ts), _fmt_ts(end_ts)))
            self._audit(user, "assurance.create",
                        "创建重保计划 %s" % name, tenant, pid)
            return plan

    def list_plans(self, tenant, status=None):
        """重保计划列表（按 updated 倒序），每条附 in_window 布尔。"""
        self.ensure()
        now = self._now()
        rows = self.repo._q(
            "SELECT * FROM assurances WHERE tenant=? "
            "ORDER BY updated DESC, id DESC", (tenant,))
        out = []
        for row in rows:
            plan = self._decode(row)
            if status and plan.get("status") != status:
                continue
            out.append(self._with_window(plan, now))
        return out

    def get_plan(self, tenant, pid):
        """重保计划详情 + 日志时间线；未找到返回 None。"""
        self.ensure()
        plan = self._get(tenant, pid)
        if plan is None:
            return None
        now = self._now()
        return {"plan": self._with_window(plan, now),
                "logs": self._logs(tenant, pid)}

    def active(self, tenant, now=None):
        """当前活跃重保计划（时间窗内等级最高者；无则 None）。"""
        self.ensure()
        now = float(now) if now is not None else self._now()
        rows = self.repo._q(
            "SELECT * FROM assurances WHERE tenant=? AND status='active'",
            (tenant,))
        best = None
        for row in rows:
            plan = self._decode(row)
            if not (plan["start_ts"] <= now <= plan["end_ts"]):
                continue
            if best is None or (_LEVEL_RANK.get(plan["level"], 9)
                                < _LEVEL_RANK.get(best["level"], 9)):
                best = plan
        return best

    # ---------------------------------------------------------------- 状态流转
    def _transition(self, tenant, plan, status, now, actor, detail):
        plan["status"] = status
        plan["updated"] = float(now)
        self._save(plan)
        self._add_log_row(tenant, plan["id"], now, actor,
                          _ACTION_NAMES.get(status, status), detail)

    def tick(self, tenant, now=None):
        """状态流转：draft 且到点 → active；active 且窗口结束 → 自动 close
        （生成战报）。返回状态变更数；幂等，单计划异常相互隔离。"""
        with self._lock:
            self.ensure()
            now = float(now) if now is not None else self._now()
            rows = self.repo._q(
                "SELECT * FROM assurances WHERE tenant=?", (tenant,))
            changed = 0
            for row in rows:
                try:
                    plan = self._decode(row)
                    if plan.get("status") not in ("draft", "active"):
                        continue
                    if plan["status"] == "draft" and now >= plan["start_ts"]:
                        self._transition(tenant, plan, "active", now, "system",
                                         "重保窗口开始，计划自动激活")
                        changed += 1
                    if plan["status"] == "active" and now > plan["end_ts"]:
                        self.close(tenant, plan["id"], "system", now=now)
                        changed += 1
                except Exception:
                    continue
            return changed

    # ---------------------------------------------------------------- 战报
    def _build_report(self, tenant, plan, now):
        """重保战报：窗口内告警统计 + 升档计数 + 基线对比 + 日志时间线。"""
        start_ts = float(plan.get("start_ts") or 0)
        end_ts = float(plan.get("end_ts") or 0)
        alerts = self._fetch_alerts(tenant, start_ts, end_ts) or []
        by_sev = {"SEV1": 0, "SEV2": 0, "SEV3": 0, "SEV4": 0}
        boosted = 0
        for alert in alerts:
            sev = str(alert.get("sev") or alert.get("level") or "").strip().upper()
            if sev in by_sev:
                by_sev[sev] += 1
            mark = alert.get("assurance")
            if mark is True or (isinstance(mark, dict) and mark.get("boosted")):
                boosted += 1
        logs = self._logs(tenant, plan["id"])
        timeline = [{
            "ts": float(l.get("ts") or 0),
            "actor": str(l.get("actor") or ""),
            "action": str(l.get("action") or ""),
            "detail": str(l.get("detail") or ""),
        } for l in logs]
        baseline = plan.get("baseline") or {}
        try:
            baseline_avg = float(baseline.get("daily_avg") or 0)
        except (TypeError, ValueError):
            baseline_avg = 0.0
        window_days = max((end_ts - start_ts) / 86400.0, 1.0 / 86400.0)
        daily_avg = len(alerts) / window_days
        vs_pct = (round((daily_avg - baseline_avg) / baseline_avg * 100.0, 1)
                  if baseline_avg > 0 else 0)
        return {
            "closed_at": float(now),
            "owner": str(plan.get("owner") or ""),
            "level": str(plan.get("level") or ""),
            "alerts_total": len(alerts),
            "by_sev": by_sev,
            "boosted": boosted,
            "logs": len(timeline),
            "baseline_daily_avg": round(baseline_avg, 2),
            "vs_baseline_pct": vs_pct,
            "timeline": timeline,
        }

    def close(self, tenant, pid, user, now=None):
        """生成战报并关闭重保计划；已关闭时幂等返回现有战报。"""
        with self._lock:
            self.ensure()
            plan = self._get(tenant, pid)
            if plan is None:
                raise AssuranceError("重保计划不存在", 404, "plan_not_found")
            if plan.get("status") == "closed" and plan.get("report"):
                return {"plan": self._with_window(plan, self._now()),
                        "report": plan["report"]}
            now = float(now) if now is not None else self._now()
            actor = str(user or "system")
            detail = ("重保窗口结束，自动关闭并生成战报" if actor == "system"
                      else "手动关闭重保并生成战报")
            # 先落 closed 日志再生成战报，保证战报时间线包含关单动作
            self._add_log_row(tenant, pid, now, actor, "closed", detail)
            report = self._build_report(tenant, plan, now)
            plan["status"] = "closed"
            plan["updated"] = now
            plan["report"] = report
            self._save(plan)
            self._audit(actor, "assurance.close",
                        "关闭重保计划 %s" % plan.get("name", ""), tenant, pid)
            return {"plan": self._with_window(plan, self._now()),
                    "report": report}

    # ---------------------------------------------------------------- 标注
    def _hit_plan(self, tenant, alert, now):
        """查命中的活跃计划：时间窗内 + 系统匹配（systems 空=全部），
        多个命中取等级最高。"""
        rows = self.repo._q(
            "SELECT * FROM assurances WHERE tenant=? AND status='active'",
            (tenant,))
        system = str(alert.get("system") or alert.get("sys") or "").strip()
        best = None
        for row in rows:
            plan = self._decode(row)
            if not (plan["start_ts"] <= now <= plan["end_ts"]):
                continue
            systems = plan.get("systems") or []
            if systems and system not in systems:
                continue
            if best is None or (_LEVEL_RANK.get(plan["level"], 9)
                                < _LEVEL_RANK.get(best["level"], 9)):
                best = plan
        return best

    def annotate(self, alert, tenant, now=None):
        """给告警附加重保标记：命中活跃重保时按等级升档。

        - 特级：``boost=True`` 且 ``sev_boost`` 逐级升 1 档（SEV1 封顶）；
        - 一级：仅 SEV2→SEV1；
        - 二级：不升档只标记。
        附加 ``alert["assurance"] = {id, name, level, boosted}``；返回 alert。
        """
        if not isinstance(alert, dict):
            return alert
        now = float(now) if now is not None else self._now()
        plan = self._hit_plan(tenant, alert, now)
        if plan is None:
            return alert
        sev = alert.get("sev")
        if sev is None:
            sev = alert.get("level")
        sev_key = "sev" if "sev" in alert else ("level" if "level" in alert else "sev")
        new_sev, boosted = sev_boost(plan["level"], sev)
        if boosted:
            alert[sev_key] = new_sev
        alert["assurance"] = {
            "id": plan["id"], "name": plan["name"],
            "level": plan["level"], "boosted": boosted,
        }
        return alert

    # ---------------------------------------------------------------- 日志
    def add_log(self, tenant, pid, action, detail, actor):
        """追加重保日志（保障过程留痕：巡检/值守/处置记录等）。"""
        with self._lock:
            self.ensure()
            plan = self._get(tenant, pid)
            if plan is None:
                raise AssuranceError("重保计划不存在", 404, "plan_not_found")
            now = self._now()
            log = self._add_log_row(tenant, pid, now, actor, action, detail)
            return log

    # ---------------------------------------------------------------- API 分派
    @staticmethod
    def _route(path):
        route = str(path or "").split("?", 1)[0].strip("/")
        if route.startswith(_ROUTE_PREFIX):
            route = route[len(_ROUTE_PREFIX):]
        return route

    def api_get(self, tenant, path, query=None):
        """GET 分派：plans（status 过滤）/ plan（id 必填）→ (code, body)。"""
        query = query if isinstance(query, dict) else {}
        route = self._route(path)
        if route == "plans":
            status = str(query.get("status") or "").strip() or None
            return 200, {"plans": self.list_plans(tenant, status=status)}
        if route == "plan":
            pid = str(query.get("id") or "").strip()
            if not pid:
                return 400, {"error": "缺少参数: id", "code": "missing_id"}
            detail = self.get_plan(tenant, pid)
            if detail is None:
                return 404, {"error": "重保计划不存在", "code": "plan_not_found"}
            return 200, detail
        return 404, {"error": "未知重保接口: %s" % route, "code": "not_found"}

    def api_post(self, tenant, path, payload, user):
        """POST 分派：plan（创建）/ plan/close（关单战报）/ log（追加日志）。"""
        route = self._route(path)
        if route == "plan":
            try:
                plan = self.create_plan(tenant, payload or {}, user)
            except AssuranceError as exc:
                return exc.status, {"error": str(exc), "code": exc.code}
            return 200, {"plan": plan}
        payload = payload if isinstance(payload, dict) else {}
        if route == "plan/close":
            pid = str(payload.get("id") or "").strip()
            if not pid:
                return 400, {"error": "缺少参数: id", "code": "missing_id"}
            try:
                return 200, self.close(tenant, pid, user)
            except AssuranceError as exc:
                return exc.status, {"error": str(exc), "code": exc.code}
        if route == "log":
            pid = str(payload.get("id") or "").strip()
            if not pid:
                return 400, {"error": "缺少参数: id", "code": "missing_id"}
            action = str(payload.get("action") or "").strip()
            if not action:
                return 400, {"error": "缺少参数: action", "code": "missing_action"}
            try:
                log = self.add_log(tenant, pid, action,
                                   str(payload.get("detail") or ""), user)
            except AssuranceError as exc:
                return exc.status, {"error": str(exc), "code": exc.code}
            return 200, {"log": log}
        return 404, {"error": "未知重保接口: %s" % route, "code": "not_found"}
