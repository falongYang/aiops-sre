# -*- coding: utf-8 -*-
"""R6 安全合规扩展：敏感数据脱敏 / 登录策略 / 等保 2.0 自查清单。

- 表由 ``SecurityService.ensure()`` 幂等创建，SQLite / MySQL 双兼容 DDL。
- 脱敏为纯函数（模块级），``mask_text`` 供展示层（站内信 / 工单描述）挂钩；
  ``security.mask.enabled`` 为 repo config 全局开关。
- 登录策略存 config ``security.login.policy``（json）：
  min_length / require_complex / lockout_threshold / lockout_minutes；
  ``record_attempt`` + ``is_locked`` 由 /api/login 集成层调用（集成层另做）。
- 等保自查为静态 12 项清单（身份鉴别×3 / 访问控制×3 / 安全审计×2 /
  入侵防范×2 / 数据完整×2），支持整改备注留痕。
"""
import json
import re
import threading
import time

DEFAULT_LOGIN_POLICY = {
    "min_length": 8,
    "require_complex": 1,
    "lockout_threshold": 5,
    "lockout_minutes": 15,
}

_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_IDCARD_RE = re.compile(r"(?<!\d)(\d{17}[\dXx])(?![\dXx])")
_EMAIL_RE = re.compile(
    r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")

_DDL = (
    """CREATE TABLE IF NOT EXISTS login_attempts(
        id VARCHAR(64) NOT NULL, ts REAL NOT NULL,
        username VARCHAR(80) NOT NULL, ip VARCHAR(64) NOT NULL DEFAULT '',
        ok INT NOT NULL DEFAULT 0, PRIMARY KEY (id))""",
    """CREATE TABLE IF NOT EXISTS compliance_notes(
        id VARCHAR(64) NOT NULL, item_id VARCHAR(64) NOT NULL,
        tenant VARCHAR(64) NOT NULL DEFAULT '', ts REAL NOT NULL,
        actor VARCHAR(80) NOT NULL DEFAULT '', note TEXT,
        PRIMARY KEY (id))""",
)

_INDEX_SQLITE = (
    "CREATE INDEX IF NOT EXISTS idx_login_att_user ON login_attempts(username,ts)",
    "CREATE INDEX IF NOT EXISTS idx_sec_notes_tenant ON compliance_notes(tenant,ts)",
)

_INDEX_MYSQL = (
    ("idx_login_att_user", "login_attempts", ("username", "ts")),
    ("idx_sec_notes_tenant", "compliance_notes", ("tenant", "ts")),
)


def mask_phone(s):
    """11 位手机号脱敏：``13812345678`` → ``138****5678``。"""
    return _PHONE_RE.sub(
        lambda m: "%s****%s" % (m.group(1)[:3], m.group(1)[7:]), str(s or ""))


def mask_idcard(s):
    """18 位身份证脱敏：``110101199001011234`` → ``110***********1234``。"""
    return _IDCARD_RE.sub(
        lambda m: "%s%s%s" % (m.group(1)[:3], "*" * 11, m.group(1)[14:]),
        str(s or ""))


def mask_email(s):
    """邮箱脱敏：``zhangsan@example.com`` → ``z***@example.com``。"""
    return _EMAIL_RE.sub(
        lambda m: "%s***@%s" % (m.group(1), m.group(2)), str(s or ""))


def mask_text(text):
    """全文脱敏：按 邮箱 → 身份证 → 手机号 顺序扫描替换。

    邮箱优先，避免 ``13812345678@139.com`` 中的手机号先被替换破坏邮箱结构；
    各脱敏结果含 ``*``，不会被后续正则再次命中（幂等）。
    """
    return mask_phone(mask_idcard(mask_email(str(text or ""))))


class SecurityService:
    """安全合规服务：脱敏开关、登录策略、锁定判定与等保自查。"""

    def __init__(self, repo, iam=None, platform=None, clock=None):
        self.repo = repo
        self.iam = iam
        self.platform = platform
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._seq = 0
        self._ensured = False
        self.ensure()

    def _seq_id(self, now):
        """同毫秒内保序 id：时间前缀 + 线程安全自增序号。"""
        with self._lock:
            self._seq = (self._seq + 1) & 0xFFFFFFFF
            seq = self._seq
        return "%013x%08x" % (int(float(now) * 1000) & 0xFFFFFFFFFFFFF, seq)

    # ------------------------------------------------------------------ 基础
    def ensure(self):
        """幂等创建 login_attempts / compliance_notes 表与索引。"""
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

    def _now(self):
        return float(self.clock())

    def _config_value(self, key):
        row = self.repo.get_config(key)
        return str(row.get("value") or "") if row else ""

    # ------------------------------------------------------------------ 脱敏
    def mask_config(self):
        """脱敏全局开关（repo config security.mask.enabled，默认关）。"""
        return {"enabled": self._config_value("security.mask.enabled") == "1"}

    def set_mask_config(self, enabled):
        value = "1" if enabled else "0"
        self.repo.set_config("security", "security.mask.enabled", value,
                             desc="敏感数据脱敏全局开关")
        return {"enabled": value == "1"}

    # ------------------------------------------------------------------ 登录策略
    def login_policy(self):
        """读取登录策略 config（json），缺失回落默认并做范围钳制。"""
        policy = dict(DEFAULT_LOGIN_POLICY)
        raw = self._config_value("security.login.policy")
        if raw:
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                data = None
            if isinstance(data, dict):
                for key in policy:
                    if data.get(key) is not None:
                        policy[key] = data[key]
        return self._clamp_policy(policy)

    @staticmethod
    def _clamp_policy(policy):
        try:
            policy["min_length"] = max(1, min(64, int(policy.get("min_length") or 8)))
        except (TypeError, ValueError):
            policy["min_length"] = 8
        policy["require_complex"] = 1 if policy.get("require_complex") else 0
        try:
            policy["lockout_threshold"] = max(0, min(100, int(
                policy.get("lockout_threshold") or 0)))
        except (TypeError, ValueError):
            policy["lockout_threshold"] = 0
        try:
            policy["lockout_minutes"] = max(1, min(1440, int(
                policy.get("lockout_minutes") or 15)))
        except (TypeError, ValueError):
            policy["lockout_minutes"] = 15
        return policy

    def set_login_policy(self, payload):
        """合并更新登录策略并写回 config。"""
        payload = payload if isinstance(payload, dict) else {}
        current = self.login_policy()
        for key in current:
            if payload.get(key) is not None:
                current[key] = payload[key]
        current = self._clamp_policy(current)
        self.repo.set_config(
            "security", "security.login.policy",
            json.dumps(current, ensure_ascii=False), desc="登录安全策略")
        return current

    def check_password_policy(self, pwd):
        """按策略校验口令（长度 / 复杂度：字母+数字）→ (ok, msg)。"""
        policy = self.login_policy()
        pwd = str(pwd or "")
        if len(pwd) < policy["min_length"]:
            return False, "密码长度至少 %d 位" % policy["min_length"]
        if policy["require_complex"]:
            if not re.search(r"[A-Za-z]", pwd) or not re.search(r"\d", pwd):
                return False, "密码需同时包含字母和数字"
        return True, "密码符合策略"

    def record_attempt(self, username, ip, ok, now=None):
        """记录一次登录尝试（成功 / 失败均留痕）。"""
        now = float(now if now is not None else self._now())
        rid = self._seq_id(now)
        with self._lock:
            self.repo._exec(
                "INSERT INTO login_attempts(id,ts,username,ip,ok) VALUES(?,?,?,?,?)",
                (rid, now, str(username or ""),
                 str(ip or ""), 1 if ok else 0))

    def is_locked(self, username):
        """锁定窗口内连续失败达阈值 → True（成功登录重置连败计数）。"""
        policy = self.login_policy()
        threshold = policy["lockout_threshold"]
        if threshold <= 0:
            return False
        since = self._now() - policy["lockout_minutes"] * 60
        rows = self.repo._q(
            "SELECT ok FROM login_attempts WHERE username=? AND ts>=? "
            "ORDER BY ts, id", (str(username or ""), since))
        streak = 0
        for row in rows:
            if int(row.get("ok") or 0):
                streak = 0
            else:
                streak += 1
        return streak >= threshold

    def login_attempts_list(self, days=7):
        """近 N 天登录尝试：倒序 200 条 + 按用户失败计数。"""
        try:
            days = max(1, min(90, int(days or 7)))
        except (TypeError, ValueError):
            days = 7
        since = self._now() - days * 86400
        rows = self.repo._q(
            "SELECT * FROM login_attempts WHERE ts>=? ORDER BY ts DESC, id DESC",
            (since,))
        attempts = []
        for row in rows[:200]:
            item = dict(row)
            item["ok"] = int(item.get("ok") or 0)
            attempts.append(item)
        failed_by_user = {}
        for row in rows:
            if not int(row.get("ok") or 0):
                user = str(row.get("username") or "")
                failed_by_user[user] = failed_by_user.get(user, 0) + 1
        return {"attempts": attempts, "failed_by_user": failed_by_user}

    # ------------------------------------------------------------------ 等保自查
    @staticmethod
    def _item(item_id, domain, title, required, current, status, hint):
        return {"id": item_id, "domain": domain, "title": title,
                "required": required, "current": current,
                "status": status, "hint": hint}

    def _iam(self):
        iam = getattr(self.platform, "iam", None) \
            if self.platform is not None else None
        return iam if iam is not None else self.iam

    def _count(self, sql, params=()):
        try:
            rows = self.repo._q(sql, params)
            return int(rows[0].get("n") or 0) if rows else 0
        except Exception:
            return -1  # 表不可用

    def checklist(self, tenant):
        """等保 2.0 静态自查 12 项 + 汇总（score=passed/total*100 取整）。"""
        policy = self.login_policy()
        items = [
            # 身份鉴别 ×3
            self._item("sec-pwd-len", "身份鉴别", "口令长度策略", True,
                       "min_length=%s" % policy["min_length"],
                       "pass" if policy["min_length"] >= 8 else "fail",
                       "口令最小长度不低于 8 位（等保 8.1.4.1）"),
            self._item("sec-pwd-complex", "身份鉴别", "口令复杂度要求", True,
                       "require_complex=%s" % policy["require_complex"],
                       "pass" if policy["require_complex"] else "warn",
                       "建议开启口令复杂度校验（字母 + 数字组合）"),
            self._item("sec-lockout", "身份鉴别", "登录失败锁定阈值", True,
                       "lockout_threshold=%s" % policy["lockout_threshold"],
                       "pass" if policy["lockout_threshold"] >= 3 else "fail",
                       "连续登录失败锁定阈值不低于 3 次"),
            # 访问控制 ×3
            self._item("sec-rbac", "访问控制", "角色权限模型（RBAC）", True,
                       *self._rbac_current()),
            self._item("sec-session", "访问控制", "会话超时控制", True,
                       *self._session_current()),
            self._item("sec-default-pwd", "访问控制", "初始口令修改", True,
                       *self._default_pwd_current()),
            # 安全审计 ×2
            self._item("sec-audit-log", "安全审计", "操作审计日志", True,
                       *self._audit_log_current()),
            self._item("sec-login-log", "安全审计", "登录日志留存", True,
                       *self._login_log_current()),
            # 入侵防范 ×2
            self._item("sec-lockout-2", "入侵防范", "登录锁定已启用", True,
                       "%s 次 / %s 分钟" % (policy["lockout_threshold"],
                                            policy["lockout_minutes"]),
                       "pass" if policy["lockout_threshold"] >= 1 else "fail",
                       "启用登录失败锁定，阻断口令暴力破解"),
            self._item("sec-rate-limit", "入侵防范", "接入限流防滥用", False,
                       *self._rate_limit_current(tenant)),
            # 数据完整 ×2
            self._item("sec-mask", "数据完整", "敏感数据脱敏", True,
                       "脱敏开关 %s" % ("开" if self.mask_config()["enabled"] else "关"),
                       "pass" if self.mask_config()["enabled"] else "warn",
                       "开启 security.mask.enabled，对手机号 / 身份证 / 邮箱脱敏"),
            self._item("sec-https", "数据完整", "传输加密（HTTPS）", True,
                       "security.https=%s" % ("1" if self._config_value(
                           "security.https") == "1" else "0"),
                       "pass" if self._config_value("security.https") == "1" else "warn",
                       "生产环境经 Nginx 启用 TLS 并设置 security.https=1"),
        ]
        passed = sum(1 for item in items if item["status"] == "pass")
        total = len(items)
        score = int(passed * 100 / total) if total else 0
        return {"items": items, "passed": passed, "total": total, "score": score}

    def _rbac_current(self):
        iam = self._iam()
        if iam is None:
            return ("未接入 IAM", "warn", "未检测到 IAM，无法核验角色配置")
        roles = getattr(iam, "roles", None)
        if roles is None and hasattr(iam, "list_roles"):
            try:
                roles = iam.list_roles()
            except Exception:
                roles = None
        count = len(roles) if roles else 0
        return ("角色数 %d" % count,
                "pass" if count >= 2 else "warn",
                "至少配置 2 个角色实现三权分立（管理员 / 操作员 / 审计员）")

    def _session_current(self):
        value = self._config_value("session.timeout")
        if value:
            return ("timeout=%ss" % value, "pass", "会话空闲超时自动登出")
        return ("未配置", "warn", "建议配置 config session.timeout（秒）")

    def _default_pwd_current(self):
        changed = self._config_value("security.default_pwd_changed") == "1"
        if changed:
            return ("已修改", "pass", "内置账号初始口令已更换")
        return ("未修改", "fail", "请立即修改内置账号初始口令并清理演示账号")

    def _audit_log_current(self):
        count = self._count("SELECT COUNT(*) AS n FROM audit")
        if count < 0:
            return ("audit 表不可用", "warn", "审计表缺失，请检查数据库初始化")
        return ("审计记录 %d 条" % count,
                "pass" if count > 0 else "warn",
                "关键操作已落审计日志（等保 8.1.4.3）")

    def _login_log_current(self):
        count = self._count("SELECT COUNT(*) AS n FROM login_attempts")
        if count < 0:
            return ("登录日志表不可用", "warn", "login_attempts 表缺失")
        return ("登录记录 %d 条" % count,
                "pass" if count > 0 else "warn",
                "记录登录成功 / 失败行为，供审计追溯")

    def _rate_limit_current(self, tenant):
        ingest = getattr(self.platform, "ingest", None) \
            if self.platform is not None else None
        if ingest is None:
            return ("未接入数据接入服务", "warn",
                    "部署 ingest_ext 并为外部通道配置令牌桶限流")
        count = 0
        try:
            channels = ingest.list_channels(tenant)
            count = len(channels) if isinstance(channels, list) else 0
        except Exception:
            count = 0
        return ("接入通道 %d 个" % count,
                "pass" if count > 0 else "warn",
                "外部接入通道已启用限流（rate_per_sec 1-1000）")

    # ------------------------------------------------------------------ 留痕
    def add_note(self, tenant, item_id, note, actor=""):
        """等保整改备注留痕。"""
        now = self._now()
        nid = self._seq_id(now)
        with self._lock:
            self.repo._exec(
                "INSERT INTO compliance_notes(id,item_id,tenant,ts,actor,note) "
                "VALUES(?,?,?,?,?,?)",
                (nid, str(item_id or ""), str(tenant or ""), now,
                 str(actor or ""), str(note or "")))
        return {"id": nid, "item_id": str(item_id or ""), "tenant": str(tenant or ""),
                "ts": now, "actor": str(actor or ""), "note": str(note or "")}

    def notes(self, tenant):
        rows = self.repo._q(
            "SELECT * FROM compliance_notes WHERE tenant=? ORDER BY ts DESC, id DESC",
            (str(tenant),))
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------ API
    @staticmethod
    def _route(path):
        route = str(path or "").split("?", 1)[0].strip("/")
        if route.startswith("api/ext/security/"):
            route = route[len("api/ext/security/"):]
        return route

    def api_get(self, tenant, path, query=None):
        query = query if isinstance(query, dict) else {}
        route = self._route(path)
        if route == "mask-config":
            return (200, self.mask_config())
        if route == "mask-text":
            text = str(query.get("text") or "")
            return (200, {"text": text, "masked": mask_text(text)})
        if route == "login-policy":
            return (200, self.login_policy())
        if route == "login-attempts":
            try:
                days = int(query.get("days", 7))
            except (TypeError, ValueError):
                days = 7
            return (200, self.login_attempts_list(days))
        if route == "checklist":
            return (200, self.checklist(tenant))
        return (404, {"error": "未知安全合规接口: %s" % route})

    def api_post(self, tenant, user, path, body):
        body = body if isinstance(body, dict) else {}
        route = self._route(path)
        if route == "mask-config":
            return (200, self.set_mask_config(bool(body.get("enabled"))))
        if route == "login-policy":
            return (200, self.set_login_policy(body))
        if route == "checklist/note":
            item_id = str(body.get("item_id") or "").strip()
            note = str(body.get("note") or "").strip()
            if not item_id or not note:
                return (400, {"error": "item_id 与 note 必填"})
            record = self.add_note(tenant, item_id, note, actor=str(user or ""))
            return (200, {"note": record})
        return (404, {"error": "未知安全合规接口: %s" % route})
