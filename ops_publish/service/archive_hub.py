# -*- coding: utf-8 -*-
"""统一生命周期归档：日志 / 告警 / 指标按数据集分别配置，查询层透明屏蔽。

- 数据集：按 系统 / 来源 / 级别 / 指标项 划分，平台自动发现真实数据集并统计规模。
- 生命周期：热(hot_days) → 温(warm_days) → 冷(cold_days) → 归档(archive_after_days)
  → 清理(retention_days)，每个数据集可有独立策略，支持优先级与启停。
- 归档写入 ext_archive_rows（统一归档表，payload 保存原始行），可选从热表移除。
- 逻辑层屏蔽：archive_supplement() 供 log_query / alert_events / metric_query /
  archive_query 复用，把归档行与热表行合并成同一结构，上层无需感知存储位置。
"""
import json
import time

from service.ext_core import _now, _uid, _fmt, _jload

DAY = 86400.0

ARCHIVE_CATEGORIES = [
    {"key": "log", "name": "日志数据", "icon": "📜", "table": "ext_logs",
     "ts_col": "ts", "dims": ["system", "source", "level"], "desc": "应用日志、访问日志、错误日志"},
    {"key": "alert", "name": "告警数据", "icon": "🔔", "table": "ext_alert_events",
     "ts_col": "ts", "dims": ["system", "source", "level"], "desc": "告警事件与处置状态"},
    {"key": "metric", "name": "指标数据", "icon": "📈", "table": "ext_metric_samples",
     "ts_col": "ts", "dims": ["metric_key", "object_id"], "desc": "指标时序采样点"},
]
STAGES = [
    {"key": "hot", "name": "热数据", "desc": "主表在线，支持实时检索"},
    {"key": "warm", "name": "温数据", "desc": "主表在线，降低查询优先级"},
    {"key": "cold", "name": "冷数据", "desc": "仅归档表保留，逻辑层透明回读"},
    {"key": "archived", "name": "已归档", "desc": "归档表长期保存"},
]
ARCHIVE_ACTIONS = [("copy", "归档保留"), ("move", "归档并清理热表"), ("purge", "仅清理热表")]
STORAGES = ["平台归档表", "ClickHouse 冷存", "对象存储"]


def _s(v, d=""):
    return d if v is None else str(v)


def _i(v, d=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


class ArchiveMixin:
    """依赖 self.repo / self.store。"""

    # ---------------- 数据集发现 ----------------
    def archive_datasets(self, tenant):
        now = _now()
        out = []
        arch = {}
        for r in (self.repo._q("SELECT category, dataset, COUNT(*) n FROM ext_archive_rows "
                               "WHERE tenant=? GROUP BY category, dataset", (tenant,)) or []):
            arch[(r["category"], r["dataset"])] = _i(r.get("n"))
        for c in ARCHIVE_CATEGORIES:
            table, cat = c["table"], c["key"]
            for dim in c["dims"]:
                rows = self.repo._q(
                    "SELECT `%s` v, COUNT(*) n, MIN(ts) mn, MAX(ts) mx FROM %s "
                    "WHERE tenant=? GROUP BY `%s` ORDER BY n DESC LIMIT 40"
                    % (dim, table, dim), (tenant,)) or []
                for r in rows:
                    val = _s(r.get("v")) or "(空)"
                    out.append({"category": cat, "category_name": c["name"],
                                "dim": dim, "dataset": val, "hot": _i(r.get("n")),
                                "archived": arch.get((cat, val), 0),
                                "oldest": _f(r.get("mn")), "newest": _f(r.get("mx")),
                                "oldest_str": _fmt(_f(r.get("mn"))) if r.get("mn") else "-",
                                "newest_str": _fmt(_f(r.get("mx"))) if r.get("mx") else "-",
                                "age_days": round((now - _f(r.get("mn"))) / DAY, 1) if r.get("mn") else 0})
        # 命中策略
        policies = self.entities(tenant, "archive_policy")
        for d in out:
            hit = self._archive_match_policy(policies, d["category"], d)
            d["policy"] = hit.get("name") if hit else "未配置（使用默认）"
            d["policy_id"] = hit.get("id") if hit else ""
            d["lifecycle"] = ({"hot_days": _i(hit.get("hot_days"), 7),
                               "warm_days": _i(hit.get("warm_days"), 30),
                               "cold_days": _i(hit.get("cold_days"), 90),
                               "archive_after_days": _i(hit.get("archive_after_days"), 180),
                               "retention_days": _i(hit.get("retention_days"), 365)} if hit else
                              {"hot_days": 7, "warm_days": 30, "cold_days": 90,
                               "archive_after_days": 180, "retention_days": 365})
        return {"datasets": out, "categories": ARCHIVE_CATEGORIES,
                "stages": STAGES, "actions": [{"key": k, "name": n} for k, n in ARCHIVE_ACTIONS],
                "storages": STORAGES, "total": len(out)}

    def _archive_match_policy(self, policies, category, row):
        cands = [p for p in policies if _i(p.get("enabled"), 1) and p.get("category") == category]
        exact, dim, allp = [], [], []
        for p in cands:
            d, v = _s(p.get("dataset_dim")), _s(p.get("dataset_value"))
            if d == "all" or not v:
                allp.append(p)
            elif d == row.get("dim") and v == row.get("dataset"):
                exact.append(p)
            elif d == row.get("dim"):
                dim.append(p)
        for group in (exact, dim, allp):
            if group:
                return sorted(group, key=lambda x: -_i(x.get("priority"), 0))[0]
        return None

    def archive_seed(self, tenant):
        if self.entities(tenant, "archive_policy", limit=1):
            return 0
        defaults = [
            ("日志通用生命周期", "log", "all", "", 7, 30, 90, 180, 365, "move", 0),
            ("告警事件生命周期", "alert", "all", "", 14, 60, 120, 365, 730, "move", 0),
            ("指标采样生命周期", "metric", "all", "", 7, 30, 90, 180, 540, "move", 0),
            ("核心系统日志长留", "log", "system", "核心交易系统", 30, 90, 180, 365, 1095, "copy", 10),
            ("错误日志长留", "log", "level", "ERROR", 30, 90, 180, 365, 1095, "copy", 8),
        ]
        n = 0
        for name, cat, dim, val, hot, warm, cold, arc, ret, action, prio in defaults:
            self.save_entity(tenant, "archive_policy", {
                "id": "apol:%s:%s" % (tenant, _uid(name)), "name": name, "category": cat,
                "dataset_dim": dim, "dataset_value": val, "match": "exact" if val else "all",
                "hot_days": hot, "warm_days": warm, "cold_days": cold,
                "archive_after_days": arc, "retention_days": ret,
                "action": action, "storage": "平台归档表", "priority": prio,
                "enabled": 1, "archived_count": 0, "status": "启用",
                "desc": "%s：热 %d 天 / 温 %d 天 / 冷 %d 天 / %d 天归档 / %d 天清理"
                        % (cat, hot, warm, cold, arc, ret)}, "system")
            n += 1
        return n

    # ---------------- 策略 CRUD ----------------
    def archive_policies(self, tenant):
        self.archive_seed(tenant)
        rows = sorted(self.entities(tenant, "archive_policy"),
                      key=lambda x: -_i(x.get("priority")))
        return {"policies": rows, "categories": ARCHIVE_CATEGORIES,
                "actions": [{"key": k, "name": n} for k, n in ARCHIVE_ACTIONS],
                "storages": STORAGES}

    def archive_save_policy(self, tenant, p, user=""):
        cat = _s(p.get("category"))
        if cat not in [x["key"] for x in ARCHIVE_CATEGORIES]:
            raise ValueError("未知数据类别")
        eid = _s(p.get("id")) or "apol:%s:%s" % (tenant, _uid(cat, _now()))
        old = self.entity(tenant, "archive_policy", eid) or {}
        life = [_i(p.get(k), old.get(k, d)) for k, d in
                (("hot_days", 7), ("warm_days", 30), ("cold_days", 90),
                 ("archive_after_days", 180), ("retention_days", 365))]
        if not (life[0] <= life[1] <= life[2] <= life[3] <= life[4]):
            raise ValueError("生命周期须递增：热 ≤ 温 ≤ 冷 ≤ 归档 ≤ 清理")
        action = _s(p.get("action"), old.get("action", "move"))
        if action not in [x[0] for x in ARCHIVE_ACTIONS]:
            action = "move"
        body = {"id": eid, "name": _s(p.get("name"), old.get("name") or "未命名策略"),
                "category": cat, "dataset_dim": _s(p.get("dataset_dim"), old.get("dataset_dim", "all")),
                "dataset_value": _s(p.get("dataset_value"), old.get("dataset_value", "")),
                "match": _s(p.get("match"), old.get("match", "exact")),
                "hot_days": life[0], "warm_days": life[1], "cold_days": life[2],
                "archive_after_days": life[3], "retention_days": life[4],
                "action": action, "storage": _s(p.get("storage"), old.get("storage", "平台归档表")),
                "priority": _i(p.get("priority"), old.get("priority", 0)),
                "enabled": _i(p.get("enabled"), old.get("enabled", 1)),
                "archived_count": _i(old.get("archived_count")),
                "status": "启用", "desc": _s(p.get("desc"), old.get("desc", ""))}
        return {"ok": True, "policy": self.save_entity(tenant, "archive_policy", body, user)}

    def archive_delete_policy(self, tenant, eid):
        self.delete_entity(tenant, "archive_policy", eid)
        return {"ok": True, "message": "已删除"}

    def archive_toggle_policy(self, tenant, eid, enabled):
        self.save_entity(tenant, "archive_policy", {"id": eid, "enabled": _i(enabled, 1),
                                                     "status": "启用" if _i(enabled, 1) else "停用"}, "system")
        return {"ok": True, "enabled": _i(enabled, 1)}

    # ---------------- 归档执行 ----------------
    def _archive_where(self, tenant, p, now):
        """按策略构造主表筛选条件（返回 SQL 片段与参数）。"""
        cat = _s(p.get("category"))
        spec = next((x for x in ARCHIVE_CATEGORIES if x["key"] == cat), None)
        if not spec:
            return None, []
        dim, val, match = _s(p.get("dataset_dim")), _s(p.get("dataset_value")), _s(p.get("match"), "exact")
        where, args = "tenant=? AND ts<?", [tenant, now - _i(p.get("archive_after_days"), 180) * DAY]
        if dim != "all" and val and dim in spec["dims"]:
            if match == "contains":
                where += " AND `%s` LIKE ?" % dim
                args.append("%" + val + "%")
            elif match == "prefix":
                where += " AND `%s` LIKE ?" % dim
                args.append(val + "%")
            else:
                where += " AND `%s`=?" % dim
                args.append(val)
        return (spec, where, args)

    def archive_preview(self, tenant, policy_id):
        p = self.entity(tenant, "archive_policy", policy_id)
        if not p:
            raise ValueError("策略不存在")
        spec, where, args = self._archive_where(tenant, p, _now())
        if not spec:
            raise ValueError("未知数据类别")
        r = self.repo._q("SELECT COUNT(*) n, MIN(ts) mn, MAX(ts) mx FROM %s WHERE %s"
                         % (spec["table"], where), tuple(args)) or [{}]
        return {"policy": p, "matched": _i(r[0].get("n")),
                "oldest": _fmt(_f(r[0].get("mn"))) if r[0].get("mn") else "-",
                "newest": _fmt(_f(r[0].get("mx"))) if r[0].get("mx") else "-",
                "action": p.get("action")}

    def archive_run(self, tenant, policy_id=None, dry_run=False, user="", limit=5000):
        self.archive_seed(tenant)
        now = _now()
        policies = self.entities(tenant, "archive_policy")
        if policy_id:
            policies = [p for p in policies if p.get("id") == policy_id]
        results, total_copy, total_del = [], 0, 0
        for p in policies:
            if not _i(p.get("enabled"), 1):
                continue
            built = self._archive_where(tenant, p, now)
            if not built or not built[0]:
                continue
            spec, where, args = built
            rows = self.repo._q("SELECT * FROM %s WHERE %s ORDER BY ts ASC LIMIT ?"
                                % (spec["table"], where), tuple(args) + (max(1, min(20000, _i(limit))),)) or []
            if dry_run:
                results.append({"id": p.get("id"), "name": p.get("name"),
                                "category": spec["key"], "matched": len(rows),
                                "copied": 0, "deleted": 0, "dry_run": True})
                continue
            copied = 0
            for r in rows:
                row = dict(r)
                rid = _s(row.get("id")) or _uid(spec["key"], row)
                payload = json.dumps(row, ensure_ascii=False, default=str)
                dim = _s(p.get("dataset_dim"), "all")
                dval = _s(row.get(dim)) if dim in row else _s(p.get("dataset_value"))
                verb = "INSERT OR REPLACE INTO" if self.repo._is_sqlite else "REPLACE INTO"
                cols = ["id", "tenant", "category", "dataset", "ts", "system", "dept",
                        "level", "payload", "stage", "policy_id", "archived_at"]
                self.repo._exec(
                    verb + " ext_archive_rows"
                    "(%s) VALUES(%s)" % (",".join("`%s`" % c for c in cols),
                                         ",".join(["?"] * len(cols))),
                    (("arc:%s" % rid)[:64], tenant, spec["key"], dval or "(空)",
                     _f(row.get("ts")), _s(row.get("system")), _s(row.get("dept")),
                     _s(row.get("level")), payload, "archived", p.get("id"), now))
                copied += 1
            deleted = 0
            if _s(p.get("action")) in ("move", "purge") and rows:
                ids = [_s(r.get("id")) for r in rows if r.get("id")]
                for i in range(0, len(ids), 400):
                    chunk = ids[i:i + 400]
                    ph = ",".join(["?"] * len(chunk))
                    self.repo._exec("DELETE FROM %s WHERE id IN (%s)" % (spec["table"], ph),
                                    tuple(chunk))
                    deleted += len(chunk)
            total_copy += copied
            total_del += deleted
            self.save_entity(tenant, "archive_policy", {
                "id": p.get("id"), "last_run": now,
                "archived_count": _i(p.get("archived_count")) + copied,
                "last_count": copied, "last_error": ""}, user)
            results.append({"id": p.get("id"), "name": p.get("name"),
                            "category": spec["key"], "matched": len(rows),
                            "copied": copied, "deleted": deleted, "dry_run": False})
        batch = self.save_entity(tenant, "archive_batch", {
            "name": "归档批次 %s" % time.strftime("%m-%d %H:%M", time.localtime(now)),
            "copied": total_copy, "deleted": total_del, "dry_run": 1 if dry_run else 0,
            "policies": len(results), "created_by": user or "system", "status": "成功"}, user)
        return {"ok": True, "dry_run": bool(dry_run), "copied": total_copy,
                "deleted": total_del, "results": results, "batch_id": batch["id"],
                "message": ("预览：命中 %d 行" % sum(x["matched"] for x in results)) if dry_run
                           else ("归档 %d 行，清理热表 %d 行" % (total_copy, total_del))}

    def archive_batches(self, tenant, limit=50):
        rows = sorted(self.entities(tenant, "archive_batch", limit=1000),
                      key=lambda x: _f(x.get("created")), reverse=True)[:max(1, _i(limit, 50))]
        return {"batches": rows}

    # ---------------- 逻辑层透明查询 ----------------
    def archive_supplement(self, tenant, category, since=0, until=None, limit=20000):
        """返回归档表中的行，结构还原成主表行（供现有查询函数合并）。"""
        until = _f(until) or _now()
        try:
            rows = self.repo._q(
                "SELECT payload FROM ext_archive_rows WHERE tenant=? AND category=? "
                "AND ts>=? AND ts<=? ORDER BY ts DESC LIMIT ?",
                (tenant, category, _f(since), until, _i(limit, 20000))) or []
        except Exception:
            return []
        out = []
        for r in rows:
            try:
                d = json.loads(r.get("payload") or "{}")
                if isinstance(d, dict):
                    out.append(d)
            except (ValueError, TypeError):
                continue
        return out

    def archive_query(self, tenant, category, opts=None, shield=True):
        """统一查询：热表 + 归档表合并，默认屏蔽底层存储差异。"""
        o = opts or {}
        spec = next((x for x in ARCHIVE_CATEGORIES if x["key"] == category), None)
        if not spec:
            raise ValueError("未知数据类别：%s" % category)
        now = _now()
        until = _f(o.get("until")) or now
        since = _f(o.get("since")) or (until - 30 * DAY)
        limit = max(1, min(5000, _i(o.get("limit"), 200)))
        hot = self.repo._q("SELECT * FROM %s WHERE tenant=? AND ts>=? AND ts<=? "
                           "ORDER BY ts DESC LIMIT ?" % spec["table"],
                           (tenant, since, until, 20000)) or []
        cold = self.archive_supplement(tenant, category, since, until, 20000)
        hot_ids = {_s(r.get("id")) for r in hot}
        seen, rows = set(), []
        for r in list(hot) + list(cold):
            d = dict(r)
            rid = _s(d.get("id"))
            if rid in seen:
                continue
            seen.add(rid)
            d["_store"] = "热表" if rid and rid in hot_ids else "归档表"
            if o.get("system") and o["system"] not in _s(d.get("system")):
                continue
            if o.get("level") and _s(d.get("level")) != o["level"]:
                continue
            if o.get("q") and o["q"].lower() not in str(d.get("message") or d.get("title") or
                                                        d.get("metric_key") or "").lower():
                continue
            rows.append(d)
        rows.sort(key=lambda x: _f(x.get("ts")), reverse=True)
        total = len(rows)
        page = rows[:limit]
        for d in page:
            d["time"] = _fmt(_f(d.get("ts")))
            if shield:
                d.pop("_store", None)
            for k in ("fields", "labels"):
                if k in d and isinstance(d[k], str):
                    d[k] = _jload(d[k], {})
        return {"rows": page, "total": total, "hot": len(hot), "archived": len(cold),
                "category": category, "category_name": spec["name"],
                "shielded": bool(shield), "since": since, "until": until}

    def archive_stats(self, tenant):
        self.archive_seed(tenant)
        now = _now()
        out = []
        for c in ARCHIVE_CATEGORIES:
            r = self.repo._q("SELECT COUNT(*) n, MIN(ts) mn, MAX(ts) mx FROM %s WHERE tenant=?"
                             % c["table"], (tenant,)) or [{}]
            a = self.repo._q("SELECT COUNT(*) n FROM ext_archive_rows WHERE tenant=? AND category=?",
                             (tenant, c["key"])) or [{}]
            pol = [p for p in self.entities(tenant, "archive_policy")
                   if p.get("category") == c["key"] and _i(p.get("enabled"), 1)]
            out.append({"key": c["key"], "name": c["name"], "icon": c["icon"],
                        "hot": _i(r[0].get("n")), "archived": _i(a[0].get("n")),
                        "oldest": _fmt(_f(r[0].get("mn"))) if r[0].get("mn") else "-",
                        "newest": _fmt(_f(r[0].get("mx"))) if r[0].get("mx") else "-",
                        "policies": len(pol),
                        "next_archive_days": min([_i(p.get("archive_after_days"), 180)
                                                  for p in pol] or [180])})
        stages = []
        for s in STAGES:
            stages.append({"name": s["name"], "key": s["key"], "desc": s["desc"],
                           "rows": sum(x["hot"] for x in out) if s["key"] == "hot" else 0})
        return {"categories": out, "stages": stages,
                "total_hot": sum(x["hot"] for x in out),
                "total_archived": sum(x["archived"] for x in out),
                "policies": len(self.entities(tenant, "archive_policy")),
                "batches": self.archive_batches(tenant, 20)["batches"]}

    def archive_restore(self, tenant, category, aid):
        spec = next((x for x in ARCHIVE_CATEGORIES if x["key"] == category), None)
        if not spec:
            raise ValueError("未知数据类别")
        r = self.repo._q("SELECT * FROM ext_archive_rows WHERE tenant=? AND id=?",
                         (tenant, aid)) or []
        if not r:
            raise ValueError("归档记录不存在")
        try:
            row = json.loads(r[0].get("payload") or "{}")
        except (ValueError, TypeError):
            raise ValueError("归档内容损坏")
        cols = [c for c in row if c in (
            "id", "tenant", "ts", "system", "dept", "level", "source", "host", "service",
            "trace_id", "message", "fields", "created", "title", "fingerprint", "labels",
            "value", "state", "cluster_id", "level_final", "object_id", "metric_key")]
        if not cols:
            raise ValueError("归档内容不兼容")
        vals = []
        for c in cols:
            v = row[c]
            if c in ("fields", "labels") and not isinstance(v, str):
                v = json.dumps(v or {}, ensure_ascii=False)
            vals.append(v)
        verb = "INSERT OR REPLACE INTO" if self.repo._is_sqlite else "REPLACE INTO"
        self.repo._exec("%s %s(%s) VALUES(%s)" % (
            verb, spec["table"], ",".join("`%s`" % c for c in cols),
            ",".join(["?"] * len(cols))), tuple(vals))
        self.repo._exec("DELETE FROM ext_archive_rows WHERE id=?", (aid,))
        return {"ok": True, "message": "已回迁至热表，查询侧无感"}
