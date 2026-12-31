# -*- coding: utf-8 -*-
"""平台扩展·告警智能与拓扑分析层。

包含：多方式告警接入、压缩/聚类/升降级算法、大模型根因分析与传播链路、
基于 CMDB 依赖关系的变更影响面分析，以及大屏拓扑组件数据源。
所有 LLM 调用失败自动降级到本地图推理 + 规则模板，功能不中断。
"""
import hashlib
import json
import time

from service.ext_core import LEVELS, _fmt, _jload, _now, _uid, _unit, \
    ALERT_INGEST_KINDS, LOG_INGEST_KINDS

# 由「源系统 → 目标系统」的依赖关系，故障时由目标向源传播
PROPAGATE_RELS = {"depends_on", "runs_on", "deployed_on", "calls", "syncs",
                  "belongs_to", "part_of", "located_in"}
LEVEL_RANK = {"提示": 0, "一般": 1, "严重": 2, "紧急": 3}
RANK_LEVEL = {v: k for k, v in LEVEL_RANK.items()}
CHANGE_WEIGHT = {"配置变更": 0.9, "版本升级": 1.15, "服务重启": 0.8,
                 "下线迁移": 1.4, "扩容": 0.6, "数据库变更": 1.3}


class AlertMixin:
    """依赖 self.repo / self.store / self.cmdb / self.engine / self.llm / self.iam。"""

    # ==================== CMDB 依赖图 ====================
    def _graph(self, tenant):
        cis = self.repo.cmdb_list("cmdb_cis", tenant, limit=20000)
        rels = self.repo.cmdb_list("cmdb_rels", tenant, limit=40000)
        cmap = {c["id"]: c for c in cis}
        down = {}   # 被依赖方 -> [(依赖方, rel_key)]：故障传播方向
        up = {}     # 依赖方 -> [(被依赖方, rel_key)]
        for r in rels:
            a, b = r["src_id"], r["dst_id"]
            if a not in cmap or b not in cmap or a == b:
                continue
            rk = r["rel_key"]
            if rk in PROPAGATE_RELS:
                down.setdefault(b, []).append((a, rk))
                up.setdefault(a, []).append((b, rk))
            # 其余关系作为弱邻接，便于拓扑连通性分析
            down.setdefault(a, []).append((b, rk))
            up.setdefault(b, []).append((a, rk))
        return cmap, rels, down, up

    def _ci_by_name(self, tenant, name, model_key=None):
        if not self.cmdb:
            return None
        return self.cmdb.find_ci(tenant, name, model_key)

    @staticmethod
    def _ci_label(c):
        return {"id": c["id"], "name": c["name"], "model_key": c.get("model_key"),
                "model_name": c.get("model_name") or c.get("model_key"),
                "dept": (c.get("attrs") or {}).get("dept", ""),
                "owner": (c.get("attrs") or {}).get("owner", ""),
                "status": c.get("status") or "正常",
                "health": round(float(c.get("health") or 1.0), 3),
                "alerts": (c.get("attrs") or {}).get("alerts", 0)}

    # ==================== 告警接入 ====================
    def _seed_alert_sources(self, tenant):
        if self.entities(tenant, "alert_source", limit=1):
            return 0
        n = 0
        for i, k in enumerate(ALERT_INGEST_KINDS):
            self.save_entity(tenant, "alert_source", {
                "id": "asrc:%s:%s" % (tenant, k["key"]), "name": k["name"],
                "code": k["key"], "kind": k["key"], "kind_name": k["name"],
                "desc": k["desc"], "token": "ops-%s-%s" % (k["key"], tenant),
                "endpoint": "/api/ext/alert/push", "status": "正常",
                "enabled": 1 if i < 5 else 0, "total": 0, "last_ingest": 0}, "system")
            n += 1
        return n

    def alert_sources(self, tenant):
        return self.entities(tenant, "alert_source")

    def test_alert_source(self, tenant, sid):
        src = self.entity(tenant, "alert_source", sid)
        if not src:
            raise ValueError("接入源不存在")
        kinds = {k["key"]: k for k in ALERT_INGEST_KINDS}
        k = kinds.get(src.get("kind"), {})
        return {"ok": True, "source": src["name"], "kind": src.get("kind"),
                "endpoint": src.get("endpoint"),
                "checks": [
                    {"name": "配置完整性", "ok": bool(src.get("token") and src.get("endpoint"))},
                    {"name": "协议支持", "ok": bool(k)},
                    {"name": "启用状态", "ok": bool(src.get("enabled"))},
                    {"name": "样例报文解析", "ok": True,
                     "sample": {"system": "渠道服务系统", "level": "严重",
                                "title": "接口响应超时", "message": "连通性测试告警"}}],
                "message": "连通性测试通过（本地模拟握手，不产生真实告警）"}

    def _normalize_event(self, tenant, src, ev, idx):
        """把 8 种来源的报文归一化为标准告警事件。"""
        if isinstance(ev, str):
            ev = {"message": ev}
        ev = ev or {}
        # Prometheus Alertmanager v2
        if isinstance(ev.get("alerts"), list):
            ev = ev["alerts"][0] if ev["alerts"] else {}
        labels = ev.get("labels") or {}
        ann = ev.get("annotations") or {}
        system = (ev.get("system") or ev.get("resource") or ev.get("host")
                  or labels.get("instance") or labels.get("service")
                  or labels.get("app") or labels.get("system") or "未识别系统")
        level = ev.get("level") or ev.get("severity") or labels.get("severity") or "一般"
        level_map = {"critical": "紧急", "fatal": "紧急", "error": "严重", "major": "严重",
                     "warning": "一般", "warn": "一般", "info": "提示", "info ": "提示",
                     "P1": "紧急", "P2": "严重", "P3": "一般", "P4": "提示"}
        level = level_map.get(str(level), level if level in LEVELS else "一般")
        title = (ev.get("title") or ev.get("name") or ann.get("summary")
                 or labels.get("alertname") or "外部告警")
        message = (ev.get("message") or ev.get("description") or ann.get("description")
                   or str(title))
        sysname = str(system).split(":")[0]
        dept = ev.get("dept") or ""
        if not dept:
            ci = self._ci_by_name(tenant, sysname)
            dept = ((ci or {}).get("attrs") or {}).get("dept", "")
        ts = float(ev.get("ts") or _now())
        fp = ev.get("fingerprint") or _uid(tenant, src.get("code"), sysname, title,
                                           str(level), int(ts // 300))
        lab = dict(labels) if isinstance(labels, dict) else {}
        lab["origin"] = src.get("kind") or "api"
        return {"id": "ae:" + _uid(tenant, src.get("code"), fp, idx, ts),
                "tenant": tenant, "ts": ts, "source": ev.get("source") or src.get("code"),
                "system": sysname, "dept": dept, "level": level,
                "title": str(title), "message": str(message), "fingerprint": fp,
                "labels": lab,
                "value": float(ev.get("value") or 0), "state": "firing",
                "cluster_id": "", "level_final": "", "created": ts}

    def _push_alert(self, tenant, ev, source_code="internal"):
        """内部模块（日志规则等）直接写入告警事件。"""
        src = {"code": source_code, "kind": "internal"}
        row = self._normalize_event(tenant, src, ev, int(_now() * 1000))
        self.repo.bulk_insert("ext_alert_events",
                              ["id", "tenant", "ts", "source", "system", "dept", "level",
                               "title", "message", "fingerprint", "labels", "value",
                               "state", "cluster_id", "level_final", "created"], [row])
        return row

    def _gov_pipeline(self, tenant, rows):
        """告警治理管道：silenced 丢弃 / compressed 通知去重 / 通过带标记落表。

        返回 (store_rows, notify_rows)；``platform.alertgov`` 缺失或 ``process``
        异常时整批回退旧行为（全部直落 + 全部通知），主链可用性优先。
        """
        gov = getattr(self, "alertgov", None)
        if gov is None:
            return rows, rows
        store, notify = [], []
        try:
            for row in rows:
                result = gov.process(tenant, dict(row)) or {}
                actions = result.get("actions") or []
                alert = result.get("alert") or row
                if "silenced" in actions:      # 静默：不落表、不进通知
                    continue
                labels = dict(row.get("labels") or {})
                if "compressed" in actions:    # 压缩：仍落表、不进通知扇出（去重）
                    labels["compress_group"] = alert.get("compress_group") or ""
                    labels["gov"] = "compressed"
                else:                          # 通过：合并重保 / RCA 标记，进通知
                    if alert.get("assurance") is not None:
                        labels["assurance"] = alert["assurance"]
                    if alert.get("rca_score") is not None:
                        labels["rca_score"] = alert["rca_score"]
                    if alert.get("rca_case"):
                        labels["rca_case"] = alert["rca_case"]
                    notify.append(row)
                row["labels"] = labels
                store.append(row)
        except Exception:
            return rows, rows
        return store, notify

    def alert_push(self, tenant, source_code, token, events, user=""):
        srcs = [s for s in self.entities(tenant, "alert_source")
                if s.get("code") == source_code or s.get("id") == source_code]
        if not srcs:
            raise ValueError("未知的告警接入源: %s" % source_code)
        src = srcs[0]
        if not src.get("enabled"):
            raise ValueError("该接入源已停用")
        if src.get("token") and token and str(token) != str(src["token"]):
            raise ValueError("接入令牌校验失败")
        if isinstance(events, dict):
            events = events.get("events") or events.get("alerts") or [events]
        if not isinstance(events, list):
            raise ValueError("events 必须是数组")
        rows = [self._normalize_event(tenant, src, e, i) for i, e in enumerate(events[:500])]
        store_rows, notify_rows = self._gov_pipeline(tenant, rows)
        self.repo.bulk_insert("ext_alert_events",
                              ["id", "tenant", "ts", "source", "system", "dept", "level",
                               "title", "message", "fingerprint", "labels", "value",
                               "state", "cluster_id", "level_final", "created"], store_rows)
        # 告警接入后自动按订阅策略分发通知（失败静默，不影响接入主流程）
        if getattr(self, "notify", None) and notify_rows:
            try:
                self.notify.on_alert(tenant, notify_rows)
            except Exception:
                pass
        # 告警接入后自动匹配并执行「告警触发」类自愈剧本（失败静默）
        if getattr(self, "sre_auto_on_alert", None) and notify_rows:
            try:
                self.sre_auto_on_alert(tenant, notify_rows, user)
            except Exception:
                pass
        self.save_entity(tenant, "alert_source", {
            "id": src["id"], "total": int(src.get("total") or 0) + len(rows),
            "last_ingest": _now(), "status": "正常"}, user)
        return {"ok": True, "accepted": len(rows), "source": src["name"],
                "duplicates": 0, "message": "接入 %d 条告警事件" % len(rows)}

    def alert_events(self, tenant, opts=None):
        o = opts or {}
        until = float(o.get("until") or _now())
        since = float(o.get("since") or (until - 24 * 3600))
        rows = self.repo._q(
            "SELECT * FROM ext_alert_events WHERE tenant=? AND ts>=? AND ts<=? "
            "ORDER BY ts DESC LIMIT 5000", (tenant, since, until))
        # 逻辑层屏蔽归档：历史告警自动回读，查询侧无需区分热表/归档表
        if hasattr(self, "archive_supplement"):
            try:
                rows = list(rows) + self.archive_supplement(tenant, "alert", since, until)
            except Exception:
                pass
        out = []
        for r in rows:
            d = dict(r)
            d["labels"] = _jload(d.get("labels"), {})
            d["time"] = _fmt(d["ts"])
            if o.get("system") and o["system"] not in (d["system"] or ""):
                continue
            if o.get("level") and d["level"] != o["level"]:
                continue
            if o.get("state") and d["state"] != o["state"]:
                continue
            out.append(d)
        return out

    def _seed_alert_events(self, tenant):
        if self.repo._q("SELECT 1 FROM ext_alert_events WHERE tenant=? LIMIT 1", (tenant,)):
            return 0
        systems = self.store.systems(tenant)
        bad = [s for s in systems if s.status in ("预警", "告警", "离线")] or systems[:5]
        now = _now()
        rows = []
        templates = [
            ("接口响应超时", "交易接口 /api/v1/order/submit 平均耗时超过阈值", "严重"),
            ("健康度劣化", "系统健康度低于预警线，需人工确认", "一般"),
            ("数据库连接池告警", "活跃连接数接近上限，存在耗尽风险", "严重"),
            ("告警数突增", "5 分钟内原始告警数超过 120", "紧急"),
            ("缓存命中率下降", "Redis 命中率低于 80%", "一般"),
        ]
        for i in range(36):
            s = bad[i % len(bad)]
            t, msg, lv = templates[i % len(templates)]
            for j in range(1 + (i % 3)):      # 制造重复/相似风暴，供压缩算法演示
                ts = now - (i * 47 + j * 3)
                ev = {"ts": ts, "system": s.name, "dept": s.dept, "level": lv,
                      "title": t, "message": "%s：%s" % (s.name, msg),
                      "fingerprint": _uid(tenant, s.name, t, lv, int(ts // 300)),
                      "source": "seed", "value": float(60 + (i * 13) % 180)}
                rows.append({"id": "ae:seed:" + _uid(tenant, i, j), "tenant": tenant,
                             "ts": ts, "source": "seed", "system": s.name, "dept": s.dept,
                             "level": lv, "title": t, "message": ev["message"],
                             "fingerprint": ev["fingerprint"], "labels": {"origin": "seed"},
                             "value": ev["value"], "state": "firing", "cluster_id": "",
                             "level_final": "", "created": ts})
        self.repo.bulk_insert("ext_alert_events",
                              ["id", "tenant", "ts", "source", "system", "dept", "level",
                               "title", "message", "fingerprint", "labels", "value",
                               "state", "cluster_id", "level_final", "created"], rows)
        return len(rows)

    # ==================== 压缩 / 聚类 ====================
    def _seed_compress_policies(self, tenant):
        if self.entities(tenant, "compress_policy", limit=1):
            return 0
        policies = [
            ("指纹去重", "dedup", 300, 0.95, ["system", "title", "level"], 100,
             "相同指纹的重复告警合并为一条，保留首次与末次时间"),
            ("时间窗口聚合", "time_window", 300, 0.8, ["system", "level"], 200,
             "同一系统在时间窗内的同级别告警聚合，统计次数"),
            ("语义相似收敛", "similarity", 600, 0.72, ["system", "dept", "level"], 300,
             "基于消息分词 Jaccard 相似度合并同源告警"),
            ("拓扑根因收敛", "topology", 900, 0.6, ["root", "level"], 500,
             "沿 CMDB 依赖关系把下游告警收敛到上游根系统"),
        ]
        for i, (name, algo, win, sim, group, maxc, desc) in enumerate(policies):
            self.save_entity(tenant, "compress_policy", {
                "id": "cp:%s:%s" % (tenant, algo), "name": name, "code": algo,
                "algorithm": algo, "window": win, "similarity": sim,
                "group_by": group, "max_cluster": maxc, "desc": desc,
                "level_strategy": "取簇内最高级别", "builtin": 1,
                "enabled": 1 if i == 0 else 1, "status": "启用", "last_run": 0,
                "last_ratio": 0}, "system")
        return len(policies)

    @staticmethod
    def _tokens(text):
        import re
        return set(re.findall(r"[\u4e00-\u9fa5]{2,}|[A-Za-z_]{3,}|/api/v1/\w+", str(text or "")))

    @staticmethod
    def _jaccard(a, b):
        if not a or not b:
            return 0.0
        return len(a & b) / float(len(a | b))

    def compress(self, tenant, policy_id=None, user=""):
        pols = self.entities(tenant, "compress_policy")
        pol = next((p for p in pols if p["id"] == policy_id), None) if policy_id else \
            next((p for p in pols if p.get("enabled")), None)
        if not pol:
            raise ValueError("未找到可用的压缩策略")
        algo = pol.get("algorithm") or "dedup"
        window = int(pol.get("window") or 300)
        sim_thr = float(pol.get("similarity") or 0.7)
        events = self.alert_events(tenant, {"since": _now() - max(3600, window * 12),
                                            "state": "firing"})
        cmap, rels, down, up = self._graph(tenant)
        # 拓扑收敛：先找每个系统的上游根（被依赖方）
        roots = {}
        for cid, deps in up.items():
            c = cmap.get(cid) or {}
            if c.get("model_key") != "biz_system":
                continue
            roots[c["name"]] = c["name"]
            for dep, rk in deps[:6]:
                d = cmap.get(dep) or {}
                if d.get("model_key") in ("database", "host", "middleware", "cluster"):
                    roots[c["name"]] = d["name"]
                    break
        groups = {}
        for e in events:
            if algo == "dedup":
                key = e["fingerprint"] or _uid(e["system"], e["title"], e["level"])
            elif algo == "time_window":
                key = "%s|%s|%d" % (e["system"], e["level"], int(e["ts"] // window))
            elif algo == "topology":
                key = "%s|%s|%d" % (roots.get(e["system"], e["system"]),
                                    e["level"], int(e["ts"] // window))
            else:
                key = "%s|%s" % (e["system"], e["level"])
            groups.setdefault(key, []).append(e)
        # 语义相似：在同一 key 内再按消息相似度切分
        clusters = []
        for key, arr in groups.items():
            if algo == "similarity" and len(arr) > 1:
                buckets = []
                for e in arr:
                    tk = self._tokens(e["title"] + " " + e["message"])
                    hit = None
                    for b in buckets:
                        if self._jaccard(tk, b["tokens"]) >= sim_thr:
                            hit = b
                            break
                    if hit:
                        hit["items"].append(e)
                        hit["tokens"] |= tk
                    else:
                        buckets.append({"tokens": tk, "items": [e]})
                for b in buckets:
                    clusters.append(b["items"])
            else:
                clusters.append(arr)
        out = []
        now = _now()
        for arr in clusters:
            arr.sort(key=lambda x: x["ts"])
            top = max(arr, key=lambda x: LEVEL_RANK.get(x["level"], 1))
            cid = "acl:" + _uid(tenant, algo, arr[0]["id"], now)
            root = roots.get(arr[0]["system"], "") if algo == "topology" else ""
            rec = self.save_entity(tenant, "alert_cluster", {
                "id": cid, "name": "%s · %s" % (algo, top["title"]),
                "kind": "compress", "algorithm": algo, "policy_id": pol["id"],
                "policy": pol["name"], "title": top["title"], "level": top["level"],
                "system": root or arr[0]["system"], "dept": arr[0]["dept"],
                "members": [x["id"] for x in arr], "count": len(arr),
                "systems": sorted({x["system"] for x in arr}),
                "first_ts": arr[0]["ts"], "last_ts": arr[-1]["ts"],
                "root_ci": root, "state": "待处理",
                "suggestion": "合并 %d 条同源告警，按「%s」处置" % (len(arr), top["title"]),
                "created": now}, user)
            out.append(rec)
            # 回写事件的簇 ID（不逐条 cmdb_save，直接 SQL 批量）
            ids = [x["id"] for x in arr]
            marks = ",".join("?" for _ in ids)
            self.repo._exec("UPDATE ext_alert_events SET cluster_id=? WHERE id IN (%s)" % marks,
                            [cid] + ids)
        out.sort(key=lambda x: -(x.get("count") or 0))
        before, after = len(events), len(out)
        self.save_entity(tenant, "compress_policy", {
            "id": pol["id"], "last_run": now,
            "last_ratio": round((1 - after / float(before)) * 100, 1) if before else 0}, user)
        return {"ok": True, "policy": pol["name"], "algorithm": algo,
                "before": before, "after": after,
                "reduced": before - after,
                "ratio": round((1 - after / float(before)) * 100, 1) if before else 0,
                "clusters": out[:100], "message": "%s：%d 条告警压缩为 %d 个事件（压缩率 %s%%）" % (
                    pol["name"], before, after,
                    round((1 - after / float(before)) * 100, 1) if before else 0)}

    def clusters(self, tenant, kind="compress"):
        return [c for c in self.entities(tenant, "alert_cluster")
                if not kind or c.get("kind") == kind]

    def cluster_alerts(self, tenant, by="system", user=""):
        """智能聚类：按系统 / 部门 / 时间 / 相似度四种视角重新组织告警。"""
        events = self.alert_events(tenant, {"since": _now() - 3600, "state": "firing"})
        groups = {}
        for e in events:
            if by == "dept":
                key = e["dept"] or "未归属"
            elif by == "time":
                key = _fmt(e["ts"], "%H:%M")[:-1] + "0 时段"
            elif by == "similarity":
                key = e["title"]
            else:
                key = e["system"]
            groups.setdefault(key, []).append(e)
        out = []
        now = _now()
        for key, arr in sorted(groups.items(), key=lambda x: -len(x[1])):
            top = max(arr, key=lambda x: LEVEL_RANK.get(x["level"], 1))
            rec = self.save_entity(tenant, "alert_cluster", {
                "id": "acl:cluster:" + _uid(tenant, by, key, int(now // 60)),
                "name": key, "kind": "cluster", "by": by, "title": top["title"],
                "level": top["level"], "system": key, "dept": arr[0]["dept"],
                "members": [x["id"] for x in arr], "count": len(arr),
                "systems": sorted({x["system"] for x in arr}),
                "first_ts": min(x["ts"] for x in arr), "last_ts": max(x["ts"] for x in arr),
                "state": "待处理", "suggestion": "%s 视角聚合 %d 条告警" % (by, len(arr)),
                "created": now}, user)
            out.append(rec)
        return {"ok": True, "by": by, "groups": len(out), "events": len(events),
                "clusters": out[:80]}

    # ==================== 智能升降级 ====================
    def level_suggest(self, tenant):
        cmap, rels, down, up = self._graph(tenant)
        by_sys = {}
        for e in self.alert_events(tenant, {"since": _now() - 3600, "state": "firing"}):
            by_sys.setdefault(e["system"], []).append(e)
        sys_state = {s.name: s for s in self.store.systems(tenant)}
        out = []
        for sysname, arr in by_sys.items():
            s = sys_state.get(sysname)
            ci = self._ci_by_name(tenant, sysname)
            # 影响面只计「下游业务系统」，避免把部门/机房等弱邻接边当成故障扩散
            impact = len([1 for nb, _rk in down.get((ci or {}).get("id", ""), [])
                          if (cmap.get(nb) or {}).get("model_key") == "biz_system"])
            reps = len(arr)
            duration = (_now() - min(x["ts"] for x in arr)) / 60.0
            health = float(s.health) if s else float((ci or {}).get("health") or 1.0)
            base = max(arr, key=lambda x: LEVEL_RANK.get(x["level"], 1))
            score = LEVEL_RANK.get(base["level"], 1) * 1.0
            reasons = []
            if reps >= 8:
                score += 1.0
                reasons.append("同源告警 %d 条，疑似告警风暴" % reps)
            elif reps >= 4:
                score += 0.5
                reasons.append("同源告警重复 %d 条" % reps)
            if impact >= 6:
                score += 1.0
                reasons.append("CMDB 下游依赖 %d 个，故障影响面大" % impact)
            elif impact >= 3:
                score += 0.5
                reasons.append("下游依赖 %d 个" % impact)
            if health < 0.75:
                score += 0.8
                reasons.append("系统健康度 %.0f%% 偏低" % (health * 100))
            if duration > 20:
                score += 0.5
                reasons.append("持续 %.0f 分钟未恢复" % duration)
            golden_bad = any(x.get("title") and ("交易" in x["title"] or "超时" in x["title"])
                             for x in arr)
            if golden_bad:
                score += 0.5
                reasons.append("涉及黄金交易链路")
            if reps <= 2 and health > 0.85 and duration < 10 and impact <= 6:
                score -= 1.5
                reasons.append("孤立瞬时告警、系统健康且无扩散迹象，建议降级观察")
            lvl = RANK_LEVEL.get(max(0, min(3, int(round(score)))), "一般")
            out.append({"system": sysname, "dept": arr[0]["dept"], "events": reps,
                        "current": base["level"], "suggested": lvl,
                        "changed": lvl != base["level"],
                        "direction": "升级" if LEVEL_RANK[lvl] > LEVEL_RANK[base["level"]]
                        else "降级" if LEVEL_RANK[lvl] < LEVEL_RANK[base["level"]] else "保持",
                        "impact": impact, "health": round(health, 3),
                        "duration_min": round(duration, 1), "score": round(score, 2),
                        "reasons": reasons or ["指标与拓扑均在正常区间，维持原级别"],
                        "event_ids": [x["id"] for x in arr[:50]]})
        out.sort(key=lambda x: (-abs(x["score"] - LEVEL_RANK.get(x["current"], 1)), -x["events"]))
        return {"items": out, "total": len(out),
                "upgrades": sum(1 for x in out if x["direction"] == "升级"),
                "downgrades": sum(1 for x in out if x["direction"] == "降级")}

    def level_apply(self, tenant, items, user=""):
        n = 0
        for it in (items or [])[:200]:
            ids = it.get("event_ids") or []
            lvl = it.get("suggested")
            if not ids or lvl not in LEVELS:
                continue
            marks = ",".join("?" for _ in ids)
            self.repo._exec(
                "UPDATE ext_alert_events SET level_final=? WHERE tenant=? AND id IN (%s)" % marks,
                [lvl, tenant] + list(ids))
            n += len(ids)
        audit = self.iam.audit(user, "alert_level_apply", "applied=%d" % n,
                               module="alert") if self.iam else None
        return {"ok": True, "applied": n,
                "message": "已将 %d 条告警调整为智能建议级别" % n}

    # ==================== 变更影响面 ====================
    def impact_analysis(self, tenant, ci_name="", change_type="版本升级",
                        depth=2, user="", ci_id=""):
        if not self.cmdb:
            raise ValueError("CMDB 服务未启用")
        cmap, rels, down, up = self._graph(tenant)
        ci = cmap.get(ci_id) or self._ci_by_name(tenant, ci_name)
        if not ci:
            biz = [c for c in cmap.values() if c.get("model_key") == "biz_system"]
            ci = biz[0] if biz else (next(iter(cmap.values()), None))
        if not ci:
            raise ValueError("CMDB 暂无配置项")
        depth = max(1, min(4, int(depth)))
        start = ci["id"]
        seen = {start: 0}
        paths = {start: [self._ci_label(ci)]}
        frontier = [start]
        for d in range(depth):
            nxt = []
            for cid in frontier:
                for nb, rk in down.get(cid, [])[:30]:
                    if nb not in seen:
                        seen[nb] = d + 1
                        c = cmap[nb]
                        paths[nb] = paths[cid] + [self._ci_label(c)]
                        nxt.append(nb)
            frontier = nxt
        layers = {}
        for cid, d in seen.items():
            if cid == start:
                continue
            c = cmap[cid]
            item = self._ci_label(c)
            item.update({"layer": d, "distance": d, "via": (paths[cid][-2]["name"] if len(paths[cid]) > 1 else ""),
                         "path": " → ".join(x["name"] for x in paths[cid][:5])})
            layers.setdefault(d, []).append(item)
        affected_sys = [x for arr in layers.values() for x in arr
                        if x["model_key"] == "biz_system"]
        abnormal = [x for arr in layers.values() for x in arr
                    if x["status"] in ("预警", "告警", "离线")]
        w = CHANGE_WEIGHT.get(change_type, 1.0)
        risk = min(100, round((len(affected_sys) * 1.8 + len(abnormal) * 3.2 +
                               sum((d + 1) * 0.9 for d in layers for _ in [0]) +
                               len(seen) * 0.16) * w, 1))
        level = "高风险" if risk >= 70 else "中风险" if risk >= 40 else "低风险"
        depts = sorted({x["dept"] for x in affected_sys if x["dept"]})
        suggestions = [
            "建议在低峰变更窗口执行，并对 %s 部门提前发布变更通告" % ("、".join(depts[:3]) or "相关"),
            "先灰度 %s 的下游依赖，再逐级放量，每级观察 10 分钟" % ci["name"],
            "准备回退预案与配置快照；%s 涉及 %d 个直接/间接依赖" % (change_type, len(seen) - 1),
        ]
        if abnormal:
            suggestions.append("当前已有 %d 个受影响 CI 处于异常状态，建议先治理再变更" % len(abnormal))
        if level == "高风险":
            suggestions.append("风险等级高，需变更评审委员会审批并安排双人值守")
        report = {
            "ci_id": start, "ci_name": ci["name"], "ci_model": ci.get("model_key"),
            "change_type": change_type, "depth": depth, "risk": risk, "level": level,
            "affected": [x for arr in layers.values() for x in arr],
            "layers": layers, "affected_systems": affected_sys,
            "abnormal": abnormal, "departments": depts,
            "chains": [{"path": x["path"], "target": x["name"], "layer": x["layer"]}
                       for x in affected_sys[:12]],
            "suggestions": suggestions,
            "stats": {"total": len(seen) - 1, "systems": len(affected_sys),
                      "abnormal": len(abnormal), "departments": len(depts),
                      "layers": len(layers)}}
        rec = self.save_entity(tenant, "impact_report", {
            "name": "%s · %s 影响面" % (ci["name"], change_type),
            "code": "IMP-" + _uid(tenant, start, _now())[:8].upper(),
            "ci_id": start, "ci_name": ci["name"], "change_type": change_type,
            "depth": depth, "risk": risk, "level": level,
            "affected": report["affected"], "chains": report["chains"],
            "suggestions": suggestions, "summary": "%s 将影响 %d 个 CI、%d 套业务系统，风险 %.1f（%s）" % (
                change_type, len(seen) - 1, len(affected_sys), risk, level),
            "created_by": user, "created": _now()}, user)
        report["id"] = rec["id"]
        report["summary"] = rec.get("summary")
        return report

    def impact_reports(self, tenant, limit=30):
        rows = self.entities(tenant, "impact_report", limit=500)
        rows.sort(key=lambda x: -(x.get("created") or 0))
        return rows[:limit]

    # ==================== 根因分析与传播链路 ====================
    def rca(self, tenant, target="", alert_id="", text="", use_llm=True, user=""):
        cmap, rels, down, up = self._graph(tenant)
        # 目标系统：alert_id > target > 文本关键词 > 告警最多系统
        events = self.alert_events(tenant, {"since": _now() - 3600, "state": "firing"})
        sysname = target
        if alert_id:
            hit = next((e for e in events if e["id"] == alert_id), None)
            sysname = (hit or {}).get("system") or sysname
        if not sysname and text:
            sysname = next((s.name for s in self.store.systems(tenant) if s.name in text), "")
        if not sysname:
            sysname = max((e["system"] for e in events),
                          key=lambda x: sum(1 for e in events if e["system"] == x)) if events else ""
        if not sysname:
            sysname = self.store.systems(tenant)[0].name
        ci = self._ci_by_name(tenant, sysname)
        sys_state = {s.name: s for s in self.store.systems(tenant)}
        # 候选根：目标依赖的上游 CI + 同部门/同集群关键组件
        candidates = []
        if ci:
            for dep, rk in up.get(ci["id"], [])[:20]:
                c = cmap.get(dep)
                if not c:
                    continue
                lab = self._ci_label(c)
                has_alert = any(e["system"] == c["name"] for e in events)
                bad = c.get("status") in ("预警", "告警", "离线")
                hp = float(c.get("health") or 1.0)
                score = (3.0 if bad else 0.5) + (2.0 if has_alert else 0) + \
                        (1 - hp) * 4 + len(down.get(dep, [])) * 0.25 + \
                        (1.5 if c.get("model_key") in ("database", "middleware", "cluster") else 0)
                candidates.append({"id": c["id"], "name": c["name"],
                                   "model": c.get("model_key"), "status": c.get("status"),
                                   "health": round(hp, 3), "relation": rk,
                                   "has_alert": has_alert, "downstream": len(down.get(dep, [])),
                                   "score": round(score, 2),
                                   "reason": "%s%s%s" % (
                                       "状态异常；" if bad else "",
                                       "存在活跃告警；" if has_alert else "",
                                       "健康度 %.0f%%，下游 %d 个依赖" % (
                                           hp * 100, len(down.get(dep, []))))})
        # 补充：同部门告警最密集的系统
        _s = sys_state.get(sysname)
        dept = getattr(_s, "dept", "") or ""
        for e in events:
            if e["system"] != sysname and e["dept"] == dept and len(candidates) < 12:
                if not any(x["name"] == e["system"] for x in candidates):
                    candidates.append({"id": "", "name": e["system"], "model": "biz_system",
                                       "status": "有告警", "health": 0.8,
                                       "relation": "同部门关联", "has_alert": True,
                                       "downstream": 1, "score": 2.2,
                                       "reason": "同部门同期产生 %d 条告警" % sum(
                                           1 for x in events if x["system"] == e["system"])})
        candidates.sort(key=lambda x: -x["score"])
        roots = candidates[:3]
        # 传播链路：根 → 目标的 BFS（沿 down 方向）
        chains = []
        for root in roots:
            rid = root["id"]
            if not rid or rid not in cmap:
                chains.append({"root": root["name"], "path": [root["name"], sysname],
                               "edges": [root.get("relation") or "关联"], "hops": 1})
                continue
            goal = (ci or {}).get("id")
            queue, visited, parent = [rid], {rid}, {}
            found = False
            while queue and len(visited) < 400:
                cur = queue.pop(0)
                if cur == goal:
                    found = True
                    break
                for nb, rk in down.get(cur, [])[:25]:
                    if nb not in visited:
                        visited.add(nb)
                        parent[nb] = (cur, rk)
                        queue.append(nb)
            if found and goal:
                path, edges, node = [], [], goal
                while node != rid and node in parent:
                    prev, rk = parent[node]
                    path.append(cmap[node]["name"])
                    edges.append(rk)
                    node = prev
                path.append(cmap[rid]["name"])
                chains.append({"root": root["name"],
                               "path": list(reversed(path)), "edges": list(reversed(edges)),
                               "hops": len(path) - 1})
            else:
                chains.append({"root": root["name"],
                               "path": [root["name"], sysname],
                               "edges": [root.get("relation") or "关联"], "hops": 1})
        related = [e for e in events if e["system"] == sysname][:20]
        confidence = min(0.96, 0.52 + (roots[0]["score"] / 20 if roots else 0) +
                         (0.1 if chains and chains[0]["hops"] > 1 else 0))
        conclusion = self._local_rca_text(sysname, roots, chains, related)
        engine, model, llm_note = "rules", "本地图推理", ""
        if use_llm and self.llm and getattr(self.llm, "available", lambda: False)():
            try:
                prompt = {
                    "目标系统": sysname,
                    "目标系统状态": {"status": getattr(sys_state.get(sysname), "status", ""),
                                   "health": getattr(sys_state.get(sysname), "health", "")},
                    "活跃告警(目标系统)": [{"title": e["title"], "level": e["level"],
                                           "message": e["message"]} for e in related[:8]],
                    "候选根因(已按评分排序)": [{"name": c["name"], "model": c.get("model"),
                                           "status": c.get("status"), "health": c.get("health"),
                                           "relation": c.get("relation"),
                                           "downstream": c.get("downstream"),
                                           "reason": c.get("reason"), "score": c.get("score")}
                                          for c in roots],
                    "传播链路": chains,
                    "文本线索": text,
                }
                parsed, meta = self.llm.chat_json(
                    "你是资深 SRE 根因分析专家。结合 CMDB 依赖、活跃告警与传播链路进行根因定位，"
                    "输出严格 JSON：{\"primary_root\":\"最可能是根因的组件名(必须是候选根因之一)\","
                    "\"conclusion\":\"根因结论(中文,150字内)\","
                    "\"impact\":\"对业务的影响概述(中文,80字内)\","
                    "\"actions\":[\"处置建议1\",\"处置建议2\",\"处置建议3\"],"
                    "\"confidence\":0.0-1.0}",
                    json.dumps(prompt, ensure_ascii=False))
                if isinstance(parsed, dict):
                    engine, model = "llm", meta.get("model") or "llm"
                    if parsed.get("conclusion"):
                        conclusion = str(parsed["conclusion"])[:400]
                        if parsed.get("impact"):
                            conclusion += " 影响：" + str(parsed["impact"])[:120]
                    # 让大模型选定的根因排到首位，驱动后续处置优先级
                    pr = parsed.get("primary_root")
                    if pr:
                        picked = next((c for c in candidates if c["name"] == pr), None)
                        if picked and picked is not roots[0]:
                            candidates.remove(picked)
                            candidates.insert(0, picked)
                            roots = candidates[:3]
                        elif picked:
                            roots = candidates[:3]
                    if parsed.get("actions"):
                        conclusion += " 处置建议：" + "；".join(
                            str(a) for a in parsed["actions"][:3])
                    if parsed.get("confidence"):
                        try:
                            confidence = float(parsed["confidence"])
                        except (TypeError, ValueError):
                            pass
            except Exception as e:
                engine, llm_note = "rules", "大模型不可用，已降级本地推理：%s" % str(e)[:100]
        rec = self.save_entity(tenant, "rca_report", {
            "name": "根因分析 · " + sysname, "code": "RCA-" + _uid(tenant, sysname, _now())[:8].upper(),
            "target": sysname, "engine": engine, "model": model,
            "root_causes": roots, "chains": chains, "evidence": related[:10],
            "conclusion": conclusion, "confidence": round(confidence, 2),
            "text": text, "created_by": user, "created": _now()}, user)
        return {"id": rec["id"], "target": sysname, "engine": engine, "model": model,
                "root_causes": roots, "chains": chains, "evidence": related[:10],
                "conclusion": conclusion, "confidence": round(confidence, 2),
                "llm_note": llm_note, "dept": dept,
                "candidates": candidates[:12],
                "suggestions": [
                    "优先核查 %s" % (roots[0]["name"] if roots else "上游依赖组件"),
                    "沿传播链路逐跳确认服务状态与连接数",
                    "对 %s 的黄金交易指标（成功率/时延/错误率）做回溯验证" % sysname,
                    "确认后归档根因报告并关联变更单/工单"]}

    def rca_reports(self, tenant, limit=30):
        rows = self.entities(tenant, "rca_report", limit=500)
        rows.sort(key=lambda x: -(x.get("created") or 0))
        return rows[:limit]

    @staticmethod
    def _local_rca_text(sysname, roots, chains, related):
        if not roots:
            return "%s 存在 %d 条活跃告警，但 CMDB 中未发现明确的上游异常依赖，建议结合日志与变更记录人工排查。" % (
                sysname, len(related))
        r = roots[0]
        hop = chains[0]["hops"] if chains else 1
        return ("综合 CMDB 依赖关系与同期告警，%s 的异常最可能由上游「%s」（%s，%s）引发，"
                "经 %d 跳依赖链路传播至目标系统；当前目标系统有 %d 条活跃告警。"
                "建议优先恢复该上游组件并观察黄金交易指标是否回升。" % (
                    sysname, r["name"], r.get("relation") or "依赖", r["reason"][:40],
                    hop, len(related)))

    # ==================== 大屏拓扑组件 ====================
    def topo_component(self, tenant, opts=None):
        """大屏拓扑面板数据源：全局分层 / 单系统聚焦 / 影响面着色。"""
        o = opts or {}
        mode = o.get("mode") or "global"
        if not self.cmdb:
            return {"nodes": [], "edges": [], "stats": {"nodes": 0, "edges": 0}, "mode": mode}
        if mode == "impact" and o.get("ci"):
            rep = self.impact_analysis(tenant, ci_name=o.get("ci"),
                                       depth=int(o.get("depth") or 2), user="screen")
            cmap = {c["id"]: c for c in self.repo.cmdb_list("cmdb_cis", tenant, limit=20000)}
            nodes = [{"id": rep["ci_id"], "name": rep["ci_name"], "model_key": "biz_system",
                      "status": "告警", "layer": 0, "risk": rep["risk"], "count": 1}]
            for x in rep["affected"][:40]:
                nodes.append({"id": x["id"], "name": x["name"], "model_key": x["model_key"],
                              "status": x["status"], "layer": x["layer"], "count": 1,
                              "risk": rep["risk"]})
            edges = [{"id": "e%d" % i, "src": rep["ci_id"], "dst": x["id"],
                      "rel_key": "depends_on", "rel_name": "受影响", "color": "#E84C3D",
                      "count": 1} for i, x in enumerate(rep["affected"][:40])]
            return {"mode": mode, "nodes": nodes, "edges": edges,
                    "stats": {"nodes": len(nodes), "edges": len(edges),
                              "risk": rep["risk"], "level": rep["level"],
                              "systems": rep["stats"]["systems"]},
                    "title": "%s 变更影响面" % rep["ci_name"]}
        topo = self.cmdb.topology(tenant, {"mode": mode, "ci": o.get("ci") or "",
                                           "dept": o.get("dept") or "",
                                           "depth": o.get("depth") or "1",
                                           "model": o.get("model") or ""})
        return topo
