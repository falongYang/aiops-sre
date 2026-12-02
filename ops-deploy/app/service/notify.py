# -*- coding: utf-8 -*-
"""通知配置与分发服务（告警模块配置中心的一部分）。

职责：
  - 通知渠道（邮件 / 短信 / 钉钉 / 企业微信）的增删改查与连通性测试；
  - 告警订阅（通知策略）：关联 规则 + 渠道 + 接收人 + 级别过滤 + 频率；
  - 告警触发时的分发：引擎在 evaluate 中回调 on_alert，按订阅匹配生成通知记录。

数据持久化到 Repository（SQLite / MySQL 双后端），离线可用、Docker 下复用同一逻辑。
"""
import threading
import time
import uuid


CHANNEL_TYPES = ["邮件", "短信", "钉钉", "企业微信"]
LEVELS = ["紧急", "严重", "一般", "提示"]


class NotifyService:
    def __init__(self, repo=None):
        self.repo = repo
        self.lock = threading.Lock()
        self.channels = {}
        self.subs = {}
        self.notifications = []  # 最近通知记录（内存，重启从 repo 不恢复，演示用）
        self._load()
        self._seed_defaults()

    def _load(self):
        if self.repo:
            for c in self.repo.list_channels():
                self.channels[c["id"]] = c
            for s in self.repo.list_subs():
                self.subs[s["id"]] = s

    def _seed_defaults(self):
        if self.channels:
            return
        defaults = [
            ("邮件网关", "邮件", {"server": "smtp.ops.local", "from": "ops@ops.local"}),
            ("短信网关", "短信", {"gateway": "sms.ops.local", "sign": "智能运维平台"}),
            ("钉钉运维群", "钉钉", {"webhook": "https://oapi.dingtalk.com/robot/...", "keyword": "运维告警"}),
            ("企业微信运维群", "企业微信", {"webhook": "https://qyapi.weixin.qq.com/...", "agentid": "1000002"}),
        ]
        for name, ctype, cfg in defaults:
            self.add_channel(name, ctype, cfg, enabled=True)

    # ------------------------- 渠道 -------------------------
    def add_channel(self, name, ctype, config=None, enabled=True):
        cid = uuid.uuid4().hex[:8]
        ch = {"id": cid, "name": name, "ctype": ctype,
              "enabled": bool(enabled), "config": config or {}, "created": time.time()}
        with self.lock:
            self.channels[cid] = ch
        if self.repo:
            self.repo.save_channel(ch)
        return ch

    def update_channel(self, cid, fields):
        with self.lock:
            c = self.channels.get(cid)
            if not c:
                return False
            for k in ("name", "ctype", "enabled", "config"):
                if k in fields:
                    c[k] = fields[k]
        if self.repo:
            self.repo.update_channel(cid, fields)
        return True

    def delete_channel(self, cid):
        with self.lock:
            removed = self.channels.pop(cid, None) is not None
        if removed and self.repo:
            # 同时清理引用该渠道的订阅
            for sid, s in list(self.subs.items()):
                if s.get("channel_id") == cid:
                    self.subs.pop(sid, None)
                    if self.repo:
                        self.repo.delete_sub(sid)
            self.repo.delete_channel(cid)
        return removed

    def list_channels(self):
        with self.lock:
            return list(self.channels.values())

    def channel_name(self, cid):
        with self.lock:
            c = self.channels.get(cid)
            return c["name"] if c else "未知渠道"

    def test_channel(self, cid):
        """连通性测试（演示：依据类型返回模拟结果）。"""
        with self.lock:
            c = self.channels.get(cid)
        if not c:
            return {"ok": False, "msg": "渠道不存在"}
        if not c["enabled"]:
            return {"ok": False, "msg": "渠道已停用，请先启用"}
        cfg = c.get("config", {})
        if not cfg:
            return {"ok": False, "msg": "未配置参数"}
        tips = {
            "邮件": "SMTP 登录成功，可发送",
            "短信": "短信网关鉴权通过",
            "钉钉": "机器人 Webhook 可达",
            "企业微信": "企业微信应用 API 可达",
        }
        return {"ok": True, "msg": tips.get(c["ctype"], "连通性正常") + "（模拟）"}

    # ------------------------- 订阅 / 通知策略 -------------------------
    def add_sub(self, name, rule_id, rule_name, channel_id, receiver,
                level_filter="all", enabled=True, freq="实时"):
        sid = uuid.uuid4().hex[:8]
        s = {"id": sid, "name": name, "rule_id": rule_id, "rule_name": rule_name,
             "channel_id": channel_id, "channel_name": self.channel_name(channel_id),
             "receiver": receiver, "level_filter": level_filter,
             "enabled": bool(enabled), "freq": freq, "created": time.time()}
        with self.lock:
            self.subs[sid] = s
        if self.repo:
            self.repo.save_sub(s)
        return s

    def update_sub(self, sid, fields):
        with self.lock:
            s = self.subs.get(sid)
            if not s:
                return False
            for k in ("name", "rule_id", "rule_name", "channel_id", "receiver",
                      "level_filter", "enabled", "freq"):
                if k in fields:
                    s[k] = fields[k]
            if "channel_id" in fields:
                s["channel_name"] = self.channel_name(fields["channel_id"])
        if self.repo:
            self.repo.update_sub(sid, fields)
        return True

    def delete_sub(self, sid):
        with self.lock:
            removed = self.subs.pop(sid, None) is not None
        if removed and self.repo:
            self.repo.delete_sub(sid)
        return removed

    def toggle_sub(self, sid, enabled):
        return self.update_sub(sid, {"enabled": enabled})

    def list_subs(self):
        with self.lock:
            return list(self.subs.values())

    # ------------------------- 分发 -------------------------
    def on_alert(self, tenant, alerts):
        """引擎回调：对每条 firing 告警，按订阅匹配生成通知记录。"""
        with self.lock:
            subs = list(self.subs.values())
            chans = {c["id"]: c for c in self.channels.values()}
        made = 0
        for a in alerts:
            level = a.get("level")
            rule_name = a.get("rule_name")
            for s in subs:
                if not s.get("enabled"):
                    continue
                lf = s.get("level_filter", "all")
                if lf not in ("all", "", None) and lf != level:
                    continue
                rid = s.get("rule_id")
                if rid and rid != a.get("rule_id"):
                    continue
                # 渠道必须存在且启用
                ch = chans.get(s.get("channel_id"))
                if not ch or not ch.get("enabled"):
                    continue
                rec = {
                    "ts": time.time(),
                    "tenant": tenant,
                    "channel": ch["name"],
                    "ctype": ch["ctype"],
                    "receiver": s.get("receiver", "-"),
                    "alert_id": a.get("id"),
                    "system": a.get("system"),
                    "level": level,
                    "rule": rule_name,
                    "value": a.get("value"),
                }
                self.notifications.insert(0, rec)
                made += 1
                if len(self.notifications) > 300:
                    self.notifications = self.notifications[:300]
        return made

    def list_notifications(self, tenant=None, limit=100):
        with self.lock:
            ns = self.notifications
            if tenant:
                ns = [n for n in ns if n.get("tenant") == tenant]
            return ns[:limit]
