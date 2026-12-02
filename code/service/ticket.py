# -*- coding: utf-8 -*-
"""工单流转状态机：告警派生的处置工单，具备受控状态迁移与操作审计。"""
import threading
import time
import uuid

STATES = ["待处理", "处理中", "已恢复", "已关闭"]
TRANSITIONS = {
    "待处理": ["处理中", "已关闭"],
    "处理中": ["已恢复", "已关闭"],
    "已恢复": ["已关闭", "处理中"],
    "已关闭": [],
}


class Ticket:
    def __init__(self, tenant, title, system, level, owner, alert_id=None):
        self.id = "TK-" + uuid.uuid4().hex[:8].upper()
        self.tenant = tenant
        self.title = title
        self.system = system
        self.level = level
        self.owner = owner
        self.status = "待处理"
        self.created = time.time()
        self.updated = time.time()
        self.alert_id = alert_id
        self.history = [{"time": _fmt(self.created), "action": "创建工单", "by": owner or "系统"}]

    @classmethod
    def from_dict(cls, d):
        t = cls.__new__(cls)
        t.id = d["id"]
        t.tenant = d["tenant"]
        t.title = d["title"]
        t.system = d["system"]
        t.level = d["level"]
        t.owner = d["owner"]
        t.status = d["status"]
        t.created = d.get("created", time.time())
        t.updated = d.get("updated", time.time())
        t.alert_id = d.get("alert_id")
        t.history = d.get("history", [])
        return t

    def transition(self, to, by):
        if to not in TRANSITIONS.get(self.status, []):
            return False, "非法迁移：%s -> %s" % (self.status, to)
        self.status = to
        self.updated = time.time()
        self.history.append({"time": _fmt(self.updated), "action": "状态变更 -> " + to, "by": by or "系统"})
        return True, ""

    def to_dict(self):
        return {"id": self.id, "tenant": self.tenant, "title": self.title,
                "system": self.system, "level": self.level, "owner": self.owner,
                "status": self.status, "created": self.created, "updated": self.updated,
                "alert_id": self.alert_id, "history": self.history,
                "next": TRANSITIONS.get(self.status, [])}


def _fmt(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class TicketWorkflow:
    def __init__(self, repo=None):
        self.repo = repo
        self.tickets = {}
        self.lock = threading.Lock()
        self._load()

    def _load(self):
        if not self.repo:
            return
        for d in self.repo.list_all_tickets():
            # 还原时间字段为数值（DB 中存的是时间戳），并将列名 sys_name 映射回 system
            d = dict(d)
            d["created"] = float(d.get("created") or time.time())
            d["updated"] = float(d.get("updated") or time.time())
            if "sys_name" in d:
                d["system"] = d.get("sys_name")
            t = Ticket.from_dict(d)
            self.tickets[t.id] = t

    def create(self, tenant, title, system, level, owner, alert_id=None):
        t = Ticket(tenant, title, system, level, owner, alert_id)
        with self.lock:
            self.tickets[t.id] = t
        if self.repo:
            self.repo.save_ticket(t.to_dict())
        return t

    def transition(self, ticket_id, to, by):
        with self.lock:
            t = self.tickets.get(ticket_id)
            if not t:
                return False, "工单不存在"
            ok, msg = t.transition(to, by)
            if ok and self.repo:
                self.repo.update_ticket(t.id, t.status, t.updated, t.history)
            return ok, msg

    def list(self, tenant):
        with self.lock:
            return [t.to_dict() for t in self.tickets.values() if t.tenant == tenant]
