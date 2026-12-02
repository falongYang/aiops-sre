# -*- coding: utf-8 -*-
"""真实告警规则引擎：对统一数据底座 sysState 实时求值，生成 firing / resolved 告警。

规则模型 Rule：
  - target: "all" 或部门名
  - metric: sysState 字段（alerts / health / metrics）
  - op: > >= < <= == !=
  - threshold: 阈值
  - level: 紧急/严重/一般/提示
  - enabled: 开关
引擎按租户求值，结果按 (tenant, rule_id, sys_name) 去重并维护状态。
"""
import threading
import time
import uuid

METRIC_LABEL = {"alerts": "告警数", "health": "健康度", "metrics": "指标数"}


class Rule:
    def __init__(self, id, name, target, metric, op, threshold, level, enabled=True, action="生成告警"):
        self.id = id
        self.name = name
        self.target = target
        self.metric = metric
        self.op = op
        self.threshold = threshold
        self.level = level
        self.enabled = enabled
        self.action = action

    def to_dict(self):
        return {"id": self.id, "name": self.name, "target": self.target,
                "metric": self.metric, "op": self.op, "threshold": self.threshold,
                "level": self.level, "enabled": self.enabled, "action": self.action}

    def _value_of(self, sys):
        return getattr(sys, self.metric, None)

    def eval(self, sys):
        """返回触发时的实际值（float），未触发返回 None。"""
        if not self.enabled:
            return None
        if self.target != "all" and getattr(sys, "dept", None) != self.target:
            return None
        val = self._value_of(sys)
        if val is None:
            return None
        # 健康度以百分比比较更直观
        cmp_val = val
        thr = self.threshold
        if self.metric == "health":
            cmp_val = round(val * 100, 2)
            thr = self.threshold
        ok = {
            ">": cmp_val > thr, ">=": cmp_val >= thr, "<": cmp_val < thr,
            "<=": cmp_val <= thr, "==": cmp_val == thr, "!=": cmp_val != thr,
        }.get(self.op, False)
        return val if ok else None


class Alert:
    def __init__(self, tenant, rule, sys, value):
        self.id = "ALT-" + uuid.uuid4().hex[:10].upper()
        self.tenant = tenant
        self.rule_id = rule.id
        self.rule_name = rule.name
        self.system = sys.name
        self.dept = sys.dept
        self.metric = rule.metric
        self.level = rule.level
        self.value = value
        self.status = "firing"   # firing | resolved
        self.first_seen = time.time()
        self.last_seen = time.time()
        self.ticket_id = None

    def to_dict(self):
        return {"id": self.id, "tenant": self.tenant, "rule_name": self.rule_name,
                "system": self.system, "dept": self.dept, "metric": METRIC_LABEL.get(self.metric, self.metric),
                "value": self.value, "level": self.level, "status": self.status,
                "first_seen": time.strftime("%Y-%m-%d %H:%M", time.localtime(self.first_seen)),
                "ticket_id": self.ticket_id}


class AlertEngine:
    def __init__(self, store, repo=None, notify=None):
        self.store = store
        self.repo = repo
        self.notify = notify
        self.rules = {}
        self.alerts = {}  # (tenant, rule_id, sys_name) -> Alert
        self.silences = {}  # id -> silence dict
        self.lock = threading.Lock()
        self.last_eval = 0
        self.silenced_count = 0
        self._load()

    def _load(self):
        if self.repo:
            rows = self.repo.list_rules()
            if rows:
                for r in rows:
                    self.rules[r["id"]] = Rule(
                        r["id"], r["name"], r["target"], r["metric"], r["op"],
                        r["threshold"], r["level"], bool(r["enabled"]), r["action"])
                for s in self.repo.list_silences():
                    self.silences[s["id"]] = s
                return
        self._seed()

    # ------------------------- 规则编辑 -------------------------
    def update_rule(self, rule_id, fields):
        with self.lock:
            r = self.rules.get(rule_id)
            if not r:
                return False
            for c in ("name", "target", "metric", "op", "threshold", "level", "enabled", "action"):
                if c in fields:
                    setattr(r, c, fields[c])
        if self.repo:
            self.repo.update_rule(rule_id, fields)
        return True

    # ------------------------- 静默/维护窗口 -------------------------
    def add_silence(self, s):
        with self.lock:
            self.silences[s["id"]] = s
        if self.repo:
            self.repo.save_silence(s)
        return s

    def remove_silence(self, sid):
        with self.lock:
            removed = self.silences.pop(sid, None) is not None
        if removed and self.repo:
            self.repo.delete_silence(sid)
        return removed

    def list_silences(self):
        with self.lock:
            return list(self.silences.values())

    def _active_silences(self, now=None):
        now = now if now is not None else time.time()
        out = []
        for s in self.silences.values():
            if now < s.get("start_ts", 0):
                continue
            if now > s.get("end_ts", 0):
                continue
            out.append(s)
        return out

    def _is_silenced(self, rule, sys, now=None):
        for s in self._active_silences(now):
            if s.get("level_filter", "all") not in ("all", "", None) and s["level_filter"] != rule.level:
                continue
            scope = s.get("scope_type", "all")
            val = s.get("scope_value", "all")
            if scope == "all":
                return True
            if scope == "dept" and getattr(sys, "dept", None) == val:
                return True
            if scope == "system" and sys.name == val:
                return True
        return False

    def _seed(self):
        self.add_rule(Rule(uuid.uuid4().hex[:8], "告警数过高", "all", "alerts", ">", 120, "紧急"))
        self.add_rule(Rule(uuid.uuid4().hex[:8], "健康度严重劣化", "all", "health", "<", 75, "严重"))
        self.add_rule(Rule(uuid.uuid4().hex[:8], "健康度预警", "all", "health", "<", 85, "一般"))

    def add_rule(self, rule):
        with self.lock:
            self.rules[rule.id] = rule
        if self.repo:
            self.repo.save_rule(rule.to_dict())
        return rule

    def set_enabled(self, rule_id, enabled):
        with self.lock:
            r = self.rules.get(rule_id)
            if not r:
                return False
            r.enabled = enabled
        if self.repo:
            self.repo.update_rule_enabled(rule_id, enabled)
        return True

    def delete_rule(self, rule_id):
        with self.lock:
            removed = self.rules.pop(rule_id, None) is not None
        if removed and self.repo:
            self.repo.delete_rule(rule_id)
        return removed

    def list_rules(self):
        with self.lock:
            return [r.to_dict() for r in self.rules.values()]

    def evaluate(self, tenant_id):
        """对指定租户求值一次，更新告警状态，返回当前 firing 告警列表。"""
        with self.lock:
            now = time.time()
            systems = self.store.systems(tenant_id)
            sys_by_name = {s.name: s for s in systems}
            fired_keys = set()
            silenced_count = 0
            newly_fired = []
            for sys in systems:
                for rule in self.rules.values():
                    v = rule.eval(sys)
                    if v is None:
                        continue
                    # 静默/维护窗口抑制
                    if self._is_silenced(rule, sys, now):
                        silenced_count += 1
                        key = (tenant_id, rule.id, sys.name)
                        if key in self.alerts and self.alerts[key].status == "firing":
                            self.alerts[key].status = "resolved"
                        continue
                    key = (tenant_id, rule.id, sys.name)
                    fired_keys.add(key)
                    if key in self.alerts:
                        a = self.alerts[key]
                        if a.status == "resolved":
                            a.status = "firing"
                            newly_fired.append(a.to_dict())
                        a.value = v
                        a.last_seen = now
                    else:
                        alert = Alert(tenant_id, rule, sys, v)
                        self.alerts[key] = alert
                        fired_keys.add(key)
                        newly_fired.append(alert.to_dict())
            # 标记未触发且未被静默的为 resolved
            for key, a in list(self.alerts.items()):
                if key[0] == tenant_id and key not in fired_keys and a.status == "firing":
                    a.status = "resolved"
            self.last_eval = now
            self.silenced_count = silenced_count
            # 新触发告警 -> 通知分发
            if self.notify and newly_fired:
                try:
                    self.notify.on_alert(tenant_id, newly_fired)
                except Exception:
                    pass
            return [a.to_dict() for a in self.alerts.values()
                    if a.tenant == tenant_id and a.status == "firing"]

    def evaluate_all(self):
        out = {}
        for tid in self.store.tenant_systems:
            out[tid] = self.evaluate(tid)
        return out

    def active_alerts(self, tenant_id):
        with self.lock:
            return [a.to_dict() for a in self.alerts.values()
                    if a.tenant == tenant_id and a.status == "firing"]

    def stats(self, tenant_id):
        with self.lock:
            firing = [a for a in self.alerts.values() if a.tenant == tenant_id and a.status == "firing"]
            by_level = {}
            for a in firing:
                by_level[a.level] = by_level.get(a.level, 0) + 1
            return {"total": len(firing), "by_level": by_level, "rules": len(self.rules)}

    def bind_ticket(self, alert_id, ticket_id):
        with self.lock:
            for a in self.alerts.values():
                if a.id == alert_id:
                    a.ticket_id = ticket_id
                    return True
            return False
