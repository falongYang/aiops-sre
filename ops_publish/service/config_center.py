# -*- coding: utf-8 -*-
"""统一配置中心：平台所有配置类对象的元数据驱动增删改查。

设计要点：
- 每类配置由 CONFIG_TYPES 中的一条元数据描述（字段、表格列、存储方式、默认值）。
- 存储分两类：entity（ext_entities 表，复用 save_entity）与 table（传统关系表，
  适配 Repo 已有的 list_*/save_*/delete_* 方法）。
- 对外只暴露 catalog / list / save / delete / toggle 五个接口，前端一套动态页面
  即可承载全部配置对象，避免为每个配置类型重复编写 CRUD 代码。
- 写操作记录审计日志；内置 CMDB 模型/关系类型禁止删除，避免破坏拓扑底座。
"""
import json
import time

from service.ext_core import _now

LEVELS = ["紧急", "严重", "一般", "提示"]
YESNO = [("1", "启用"), ("0", "停用")]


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


def _b(v, d=0):
    if v is None:
        return d
    return 0 if str(v).lower() in ("0", "false", "off", "no", "none", "") else 1


def _loads(v, default=None):
    if v is None or v == "":
        return {} if default is None else default
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return {} if default is None else default


def _dumps(v):
    if isinstance(v, str):
        return v
    return json.dumps(v or {}, ensure_ascii=False)


def _ts(v, d=0.0):
    """时间字段：接受 Unix 时间戳或 'YYYY-MM-DD HH:MM' 字符串。"""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    if not s:
        return d
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(s, fmt))
        except ValueError:
            continue
    try:
        return float(s)
    except ValueError:
        return d


def _ts_str(v):
    try:
        f = float(v)
        if f > 0:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(f))
    except (TypeError, ValueError):
        pass
    return ""


def _fld(k, title, typ="text", **kw):
    d = {"k": k, "title": title, "type": typ}
    d.update(kw)
    return d


class ConfigCenterMixin:
    """依赖 self.repo / self.entities / self.save_entity / self.delete_entity。"""

    CONFIG_TYPES = [
        # ---------------- 基础配置 ----------------
        {
            "kind": "sys_config", "group": "基础配置", "title": "系统参数",
            "desc": "平台全局键值参数（主题、开关、阈值、密钥等），按分组管理；参数键在同一个分组内唯一。",
            "store": "table", "toggle": False,
            "columns": [["grp", "分组"], ["key", "参数键"], ["value", "参数值"],
                        ["val_type", "值类型"], ["secret", "敏感", "bool"],
                        ["desc", "说明"]],
            "fields": [
                _fld("grp", "分组", "select", options=["general", "alert", "notify",
                     "dataflow", "sre", "feature", "llm"], def_="general", req=1),
                _fld("key", "参数键", req=1, help="唯一标识，编辑时不可修改"),
                _fld("value", "参数值", "textarea", req=1, full=True),
                _fld("val_type", "值类型", "select",
                     options=["text", "number", "json", "bool", "secret"], def_="text"),
                _fld("secret", "敏感参数", "checkbox", def_=0),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "cmdb_model", "group": "基础配置", "title": "CMDB 配置模型",
            "desc": "配置项类型定义（主机、应用、数据库等）；内置模型不可删除，可编辑展示属性。",
            "store": "table", "toggle": False,
            "columns": [["model_key", "模型标识"], ["name", "名称"], ["category", "分类"],
                        ["icon", "图标"], ["color", "配色"], ["builtin", "内置", "bool"]],
            "fields": [
                _fld("model_key", "模型标识", req=1, help="如 host / app / db"),
                _fld("name", "模型名称", req=1),
                _fld("category", "分类", "select",
                     options=["基础设施", "应用服务", "数据资源", "网络", "业务", "其它"]),
                _fld("icon", "图标"), _fld("color", "配色(十六进制)", def_="#009B4D"),
                _fld("attrs", "属性定义(JSON)", "json", full=True, def_="{}"),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "cmdb_rel_type", "group": "基础配置", "title": "CMDB 关系类型",
            "desc": "配置项之间的依赖/归属关系定义，驱动拓扑与变更影响面分析。",
            "store": "table", "toggle": False,
            "columns": [["rel_key", "关系标识"], ["name", "名称"],
                        ["directed", "有向", "bool"], ["color", "配色"],
                        ["builtin", "内置", "bool"]],
            "fields": [
                _fld("rel_key", "关系标识", req=1, help="如 depends_on / runs_on"),
                _fld("name", "关系名称", req=1),
                _fld("from_models", "源模型(JSON数组)", "json", def_="[]"),
                _fld("to_models", "目标模型(JSON数组)", "json", def_="[]"),
                _fld("directed", "有向关系", "checkbox", def_=1),
                _fld("color", "配色", def_="#4A90D9")],
        },
        # ---------------- 告警配置 ----------------
        {
            "kind": "alert_rule", "group": "告警配置", "title": "告警规则",
            "desc": "指标阈值规则：对目标系统的指定指标按比较符求值，命中后生成告警。",
            "store": "table", "toggle": True,
            "columns": [["name", "规则"], ["target", "目标系统"], ["metric", "指标"],
                        ["op", "比较符"], ["threshold", "阈值"], ["level", "级别"],
                        ["enabled", "状态", "bool"]],
            "fields": [
                _fld("name", "规则名称", req=1, full=True),
                _fld("target", "目标系统", def_="*"),
                _fld("metric", "指标 key", def_="cpu_usage"),
                _fld("op", "比较符", "select", options=[">", ">=", "<", "<=", "=="], def_=">"),
                _fld("threshold", "阈值", "number", def_=85),
                _fld("level", "告警级别", "select", options=LEVELS, def_="严重"),
                _fld("action", "命中动作", "select",
                     options=["notify", "ticket", "silence", "none"], def_="notify"),
                _fld("enabled", "启用", "checkbox", def_=1)],
        },
        {
            "kind": "alert_silence", "group": "告警配置", "title": "静默维护窗口",
            "desc": "按系统/级别与时间窗口抑制告警，常用于计划内变更与维护。",
            "store": "table", "toggle": False,
            "columns": [["name", "名称"], ["scope_type", "范围类型"],
                        ["scope_value", "范围值"], ["level_filter", "级别"],
                        ["start_ts", "开始", "time"], ["end_ts", "结束", "time"],
                        ["reason", "原因"]],
            "fields": [
                _fld("name", "名称", req=1, full=True),
                _fld("scope_type", "范围类型", "select",
                     options=["system", "level", "all"], def_="system"),
                _fld("scope_value", "范围值", def_="all"),
                _fld("level_filter", "级别过滤", def_="all"),
                _fld("start_ts", "开始时间", "datetime", def_="", help="YYYY-MM-DD HH:MM"),
                _fld("end_ts", "结束时间", "datetime", def_="", help="YYYY-MM-DD HH:MM"),
                _fld("reason", "原因", "textarea", full=True)],
        },
        {
            "kind": "alert_source", "group": "告警配置", "title": "告警接入源",
            "desc": "外部告警推送的接入方式、令牌与端点配置。",
            "store": "entity", "toggle": True,
            "columns": [["name", "接入源"], ["code", "方式"], ["status", "状态"],
                        ["enabled", "启用", "bool"], ["total", "累计接入"], ["desc", "说明"]],
            "fields": [
                _fld("name", "名称", req=1, full=True),
                _fld("code", "接入方式", "select", options=["webhook", "prometheus",
                     "zabbix", "email", "kafka", "snmp", "cloud", "api"], def_="webhook"),
                _fld("token", "接入令牌"),
                _fld("endpoint", "接收端点", def_="/api/ext/alert/push"),
                _fld("enabled", "启用", "checkbox", def_=1),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "compress_policy", "group": "告警配置", "title": "告警压缩策略",
            "desc": "指纹去重 / 时间窗口 / 语义相似 / 拓扑收敛四类算法的运行参数。",
            "store": "entity", "toggle": True,
            "columns": [["name", "策略"], ["algorithm", "算法"], ["window", "窗口(s)"],
                        ["similarity", "相似度"], ["max_cluster", "簇上限"],
                        ["enabled", "启用", "bool"]],
            "fields": [
                _fld("name", "策略名称", req=1, full=True),
                _fld("algorithm", "算法", "select", options=["dedup", "time_window",
                     "similarity", "topology"], def_="dedup"),
                _fld("window", "时间窗口(秒)", "number", def_=300),
                _fld("similarity", "相似度阈值", "number", def_=0.72),
                _fld("max_cluster", "簇上限", "number", def_=200),
                _fld("enabled", "启用", "checkbox", def_=1),
                _fld("desc", "说明", full=True)],
        },
        # ---------------- 日志与指标 ----------------
        {
            "kind": "log_source", "group": "日志与指标", "title": "日志接入源",
            "desc": "日志采集方式与解析格式，基于游标增量拉取。",
            "store": "entity", "toggle": True,
            "columns": [["name", "接入源"], ["code", "方式"], ["format", "格式"],
                        ["status", "状态"], ["enabled", "启用", "bool"],
                        ["checkpoint", "位点"]],
            "fields": [
                _fld("name", "名称", req=1, full=True),
                _fld("code", "接入方式", "select", options=["filebeat", "syslog",
                     "kafka", "http", "sdk", "otel", "database"], def_="filebeat"),
                _fld("format", "解析格式", "select",
                     options=["json", "regex", "grok", "plain"], def_="json"),
                _fld("enabled", "启用", "checkbox", def_=1),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "log_rule", "group": "日志与指标", "title": "日志告警规则",
            "desc": "对结构化日志流按查询表达式求值，窗口内命中数超阈值即生成告警。",
            "store": "entity", "toggle": True,
            "columns": [["name", "规则"], ["query", "查询表达式"], ["level", "级别"],
                        ["window", "窗口(s)"], ["threshold", "阈值"],
                        ["enabled", "启用", "bool"], ["hits", "累计命中"]],
            "fields": [
                _fld("name", "规则名称", req=1, full=True),
                _fld("query", "查询表达式", full=True, req=1,
                     help="如 level:ERROR duration_ms>1000"),
                _fld("level", "告警级别", "select", options=LEVELS, def_="严重"),
                _fld("window", "窗口(秒)", "number", def_=300),
                _fld("threshold", "触发阈值", "number", def_=5),
                _fld("enabled", "启用", "checkbox", def_=1),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "collect_task", "group": "日志与指标", "title": "指标采集任务",
            "desc": "指标采集的来源、目标、间隔与责任人；采集器按配置间隔真实触发。",
            "store": "table", "toggle": False,
            "columns": [["name", "任务"], ["sys_name", "目标系统"], ["source", "来源"],
                        ["interval", "间隔(s)"], ["status", "状态"],
                        ["metrics_count", "指标数"], ["owner", "责任人"]],
            "fields": [
                _fld("name", "任务名称", req=1, full=True),
                _fld("sys_name", "目标系统", def_=""),
                _fld("source", "采集来源", def_="agent"),
                _fld("target", "写入目标", def_="clickhouse"),
                _fld("interval", "采集间隔(秒)", "number", def_=60),
                _fld("status", "状态", "select",
                     options=["采集中", "已暂停", "异常"], def_="采集中"),
                _fld("metrics_count", "指标数", "number", def_=0),
                _fld("owner", "责任人")],
        },
        # ---------------- 通知配置 ----------------
        {
            "kind": "notify_channel", "group": "通知配置", "title": "通知渠道",
            "desc": "邮件/短信/企业 IM/Webhook 等通道的连接参数（JSON 配置）。",
            "store": "table", "toggle": True,
            "columns": [["name", "渠道"], ["ctype", "类型"],
                        ["enabled", "启用", "bool"], ["config", "连接参数"]],
            "fields": [
                _fld("name", "渠道名称", req=1, full=True),
                _fld("ctype", "渠道类型", "select",
                     options=["邮件", "短信", "企业微信", "钉钉", "Webhook"], def_="邮件"),
                _fld("config", "连接参数(JSON)", "json", full=True, def_="{}"),
                _fld("enabled", "启用", "checkbox", def_=1)],
        },
        {
            "kind": "notify_sub", "group": "通知配置", "title": "通知订阅与路由",
            "desc": "把告警规则按级别路由到指定渠道与接收人，可设置频率与启停。",
            "store": "table", "toggle": True,
            "columns": [["name", "订阅"], ["rule_name", "规则"],
                        ["channel_name", "渠道"], ["receiver", "接收人"],
                        ["level_filter", "级别"], ["freq", "频率"],
                        ["enabled", "启用", "bool"]],
            "fields": [
                _fld("name", "订阅名称", req=1, full=True),
                _fld("rule_id", "规则 ID"), _fld("rule_name", "规则名称"),
                _fld("channel_id", "渠道 ID"), _fld("channel_name", "渠道名称"),
                _fld("receiver", "接收人", full=True),
                _fld("level_filter", "级别过滤", def_="all"),
                _fld("freq", "通知频率", "select",
                     options=["实时", "每小时", "每天"], def_="实时"),
                _fld("enabled", "启用", "checkbox", def_=1)],
        },
        # ---------------- 大屏配置 ----------------
        {
            "kind": "dashboard", "group": "大屏配置", "title": "监控大屏看板",
            "desc": "大屏看板的名称、状态与面板定义；可在设计器中继续编排。",
            "store": "table", "toggle": False,
            "columns": [["name", "看板"], ["status", "状态"],
                        ["created_by", "创建人"], ["updated", "更新时间", "time"]],
            "fields": [
                _fld("name", "看板名称", req=1, full=True),
                _fld("status", "状态", "select",
                     options=["draft", "published"], def_="draft"),
                _fld("definition", "面板定义(JSON数组)", "json", full=True, def_="[]")],
        },
        # ---------------- SRE 配置 ----------------
        {
            "kind": "sre_config", "group": "SRE 配置", "title": "SRE 算法参数",
            "desc": "错误预算风险线、燃尽率阈值、DORA 评级基准、默认统计窗口等算法参数，修改后立即影响 SLO 与 DORA 计算。",
            "store": "entity", "toggle": True, "singleton": True,
            "columns": [["name", "参数集"], ["burn_urgent", "紧急燃尽≥"],
                        ["burn_high", "高危燃尽≥"], ["risk_high", "高风险线"],
                        ["risk_mid", "中风险线"], ["default_window_days", "默认窗口(天)"]],
            "fields": [
                _fld("name", "参数集名称", req=1, full=True, def_="默认 SRE 参数"),
                _fld("burn_urgent", "紧急燃尽率阈值", "number", def_=14.4),
                _fld("burn_high", "高危燃尽率阈值", "number", def_=6),
                _fld("risk_high", "高风险剩余预算线", "number", def_=0.25),
                _fld("risk_mid", "中风险剩余预算线", "number", def_=0.5),
                _fld("default_window_days", "SLO 默认窗口(天)", "number", def_=28),
                _fld("dora_freq_elite", "DORA Elite 周部署次数≥", "number", def_=5),
                _fld("dora_lead_elite_h", "DORA Elite 前置时长≤(h)", "number", def_=24),
                _fld("dora_lead_high_h", "DORA High 前置时长≤(h)", "number", def_=168),
                _fld("dora_cfr_low", "变更失败率低阈值(%)", "number", def_=5),
                _fld("dora_cfr_mid", "变更失败率中阈值(%)", "number", def_=15),
                _fld("mttr_elite_min", "MTTR Elite≤(分钟)", "number", def_=60),
                _fld("mttr_high_min", "MTTR High≤(分钟)", "number", def_=10080),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "slo_alert_policy", "group": "SRE 配置", "title": "燃尽率告警策略",
            "desc": "多重窗口燃尽率告警：按 SLO/服务过滤，燃尽率或预算剩余达阈值时触发并生成告警记录。",
            "store": "entity", "toggle": True,
            "columns": [["name", "策略"], ["slo_filter", "SLO 过滤"],
                        ["service_filter", "服务过滤"], ["burn_threshold", "燃尽率≥"],
                        ["budget_remaining_below", "预算剩余≤(%)"],
                        ["severity", "级别"], ["enabled", "启用", "bool"]],
            "fields": [
                _fld("name", "策略名称", req=1, full=True),
                _fld("slo_filter", "SLO 名称包含", def_="", help="留空表示全部 SLO"),
                _fld("service_filter", "服务名称包含", def_=""),
                _fld("burn_threshold", "燃尽率≥", "number", def_=6),
                _fld("budget_remaining_below", "预算剩余≤(%)", "number", def_=25,
                     help="0 表示不启用该条件"),
                _fld("severity", "告警级别", "select", options=LEVELS, def_="严重"),
                _fld("channel", "通知对象", def_="平台运维组"),
                _fld("cooldown_min", "冷却时间(分钟)", "number", def_=30),
                _fld("enabled", "启用", "checkbox", def_=1),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "oncall_schedule", "group": "SRE 配置", "title": "值班排班",
            "desc": "主/备值班组按周期轮转；系统据轮转起点与周期自动计算当前值班人。",
            "store": "entity", "toggle": True,
            "columns": [["name", "排班组"], ["role", "角色"], ["members_label", "成员"],
                        ["rotation_days", "轮转周期(天)"], ["shift_hours", "班次(小时)"],
                        ["enabled", "启用", "bool"]],
            "fields": [
                _fld("name", "排班组名称", req=1, full=True),
                _fld("role", "角色", "select", options=["主值班", "备值班", "专家待命"], def_="主值班"),
                _fld("members", "成员(JSON数组)", "json", full=True,
                     def_='["运维值班员"]', help='如 ["张三","李四"]'),
                _fld("rotation_days", "轮转周期(天)", "number", def_=7),
                _fld("shift_hours", "班次时长(小时)", "number", def_=24),
                _fld("anchor_ts", "轮转起点", "datetime", def_=""),
                _fld("channel", "通知渠道", def_="企业微信"),
                _fld("enabled", "启用", "checkbox", def_=1),
                _fld("desc", "说明", full=True)],
        },
        {
            "kind": "postmortem", "group": "SRE 配置", "title": "事故复盘",
            "desc": "无指责复盘：记录时间线、根因、影响面与改进项；改进项含负责人、截止日期与状态。",
            "store": "entity", "toggle": True,
            "columns": [["name", "复盘主题"], ["incident_code", "关联事故"],
                        ["severity", "级别"], ["author", "作者"],
                        ["action_total", "改进项"], ["action_done", "已完成"],
                        ["status", "状态"]],
            "fields": [
                _fld("name", "复盘主题", req=1, full=True),
                _fld("incident_code", "关联事故编号", def_="", help="如 INC-2301"),
                _fld("severity", "事故级别", "select",
                     options=["SEV1", "SEV2", "SEV3", "SEV4"], def_="SEV2"),
                _fld("author", "复盘负责人", def_="SRE 团队"),
                _fld("summary", "事故摘要", "textarea", full=True),
                _fld("root_cause", "根本原因", "textarea", full=True),
                _fld("impact", "影响面", "textarea", full=True),
                _fld("timeline", "时间线(JSON数组)", "json", full=True, def_="[]"),
                _fld("action_items", "改进项(JSON数组)", "json", full=True, def_="[]",
                     help='元素含 title/owner/due/status'),
                _fld("status", "状态", "select",
                     options=["草稿", "评审中", "已发布"], def_="草稿"),
                _fld("enabled", "启用", "checkbox", def_=1)],
        },
        {
            "kind": "deployment", "group": "SRE 配置", "title": "部署与变更记录",
            "desc": "DORA 四大指标的数据源：部署频率、变更前置时长、变更失败率均基于本表实时计算。",
            "store": "entity", "toggle": True,
            "columns": [["code", "部署编号"], ["service", "服务"],
                        ["ts", "部署时间", "time"], ["lead_time_min", "前置时长(分)"],
                        ["failed", "是否失败", "bool"], ["change_type", "变更类型"],
                        ["operator", "操作人"]],
            "fields": [
                _fld("code", "部署编号", req=1),
                _fld("service", "服务名称", req=1),
                _fld("ts", "部署时间", "datetime", def_=""),
                _fld("lead_time_min", "前置时长(分钟)", "number", def_=120),
                _fld("change_type", "变更类型", "select",
                     options=["版本升级", "配置变更", "紧急修复", "回滚", "扩容"], def_="版本升级"),
                _fld("operator", "操作人", def_="发布平台"),
                _fld("failed", "是否失败", "checkbox", def_=0),
                _fld("enabled", "启用", "checkbox", def_=1)],
        },
    ]

    CONFIG_MAP = {c["kind"]: c for c in CONFIG_TYPES}

    # ==================== 元数据与播种 ====================
    @staticmethod
    def _public_fields(c):
        """把内部字段元数据转成前端表单可直接消费的格式（def_ → def）。"""
        out = []
        for f in c["fields"]:
            g = dict(f)
            if "def_" in g:
                g["def"] = g.pop("def_")
            out.append(g)
        return out

    def config_catalog(self):
        groups = []
        for c in self.CONFIG_TYPES:
            if c["group"] not in groups:
                groups.append(c["group"])
        return {"groups": groups, "types": [
            {"kind": c["kind"], "group": c["group"], "title": c["title"],
             "desc": c["desc"], "columns": c["columns"], "fields": self._public_fields(c),
             "toggle": c.get("toggle", False), "singleton": c.get("singleton", False)}
            for c in self.CONFIG_TYPES]}

    def config_seed(self, tenant):
        """新增 SRE 配置类的幂等播种，保证页面首次打开即有可编辑的默认参数。"""
        if hasattr(self, "sre_seed"):
            self.sre_seed(tenant)  # 同时播种 deployment（DORA 数据源）
        if not self.entities(tenant, "sre_config", limit=1):
            self.save_entity(tenant, "sre_config", {
                "id": "srecfg:%s:default" % tenant, "name": "默认 SRE 参数",
                "burn_urgent": 14.4, "burn_high": 6, "risk_high": 0.25,
                "risk_mid": 0.5, "default_window_days": 28,
                "dora_freq_elite": 5, "dora_lead_elite_h": 24,
                "dora_lead_high_h": 168, "dora_cfr_low": 5, "dora_cfr_mid": 15,
                "mttr_elite_min": 60, "mttr_high_min": 10080, "enabled": 1,
                "desc": "SLO 风险线、燃尽率与 DORA 评级基准，修改后实时生效。"}, "system")
        if not self.entities(tenant, "slo_alert_policy", limit=1):
            self.save_entity(tenant, "slo_alert_policy", {
                "id": "slopol:%s:fast" % tenant, "name": "快燃告警（1 小时窗口）",
                "slo_filter": "", "service_filter": "", "burn_threshold": 14.4,
                "budget_remaining_below": 0, "severity": "紧急",
                "channel": "平台运维组", "cooldown_min": 15, "enabled": 1,
                "desc": "燃尽率 ≥14.4 表示 1 小时内可能耗尽整月错误预算。"}, "system")
            self.save_entity(tenant, "slo_alert_policy", {
                "id": "slopol:%s:slow" % tenant, "name": "预算余量预警（30 天窗口）",
                "slo_filter": "", "service_filter": "", "burn_threshold": 6,
                "budget_remaining_below": 25, "severity": "严重",
                "channel": "SRE 团队", "cooldown_min": 60, "enabled": 1,
                "desc": "燃尽率 ≥6 或错误预算剩余低于 25% 时预警。"}, "system")
        if not self.entities(tenant, "oncall_schedule", limit=1):
            now = _now()
            self.save_entity(tenant, "oncall_schedule", {
                "id": "oncall:%s:primary" % tenant, "name": "平台运维主值班组",
                "role": "主值班", "members": ["张伟", "李娜", "王强"],
                "rotation_days": 7, "shift_hours": 24, "anchor_ts": now,
                "channel": "企业微信", "enabled": 1,
                "desc": "7 天一轮，按成员顺序轮值。"}, "system")
            self.save_entity(tenant, "oncall_schedule", {
                "id": "oncall:%s:backup" % tenant, "name": "平台运维备值班组",
                "role": "备值班", "members": ["赵敏", "陈晨"],
                "rotation_days": 7, "shift_hours": 24, "anchor_ts": now,
                "channel": "企业微信", "enabled": 1, "desc": "主值班未响应时升级。"}, "system")
        if not self.entities(tenant, "postmortem", limit=1):
            self.save_entity(tenant, "postmortem", {
                "id": "pm:%s:2301" % tenant, "name": "核心交易链路主库宕机复盘",
                "incident_code": "INC-2301", "severity": "SEV1", "author": "SRE 团队",
                "summary": "主库节点异常导致交易链路不可用 95 分钟。",
                "root_cause": "主库磁盘故障且高可用切换脚本超时未生效。",
                "impact": "核心交易系统下单接口不可用，影响约 12 分钟峰值流量。",
                "timeline": [{"time": "T+0", "event": "主库无响应"},
                             {"time": "T+2min", "event": "告警触发，值班介入"},
                             {"time": "T+95min", "event": "切备库恢复"}],
                "action_items": [
                    {"title": "缩短 HA 切换超时", "owner": "张伟", "due": "2026-11-20", "status": "进行中"},
                    {"title": "补充主库磁盘巡检", "owner": "李娜", "due": "2026-11-15", "status": "已完成"}],
                "status": "已发布", "enabled": 1}, "system")

    # ==================== 查询 ====================
    def config_list(self, tenant, kind, q="", limit=500):
        c = self.CONFIG_MAP.get(kind)
        if not c:
            raise ValueError("未知配置类型: %s" % kind)
        self.config_seed(tenant)
        items = self._table_list(tenant, kind) if c["store"] == "table" \
            else self.entities(tenant, kind, limit=limit)
        items = [self._view_item(kind, x) for x in items]
        if q:
            ql = str(q).lower()
            items = [x for x in items
                     if any(ql in str(v).lower() for k, v in x.items()
                            if k not in ("data", "config", "definition", "attrs"))]
        items = items[:limit]
        enabled = sum(1 for x in items if _b(x.get("enabled"), 1))
        return {"items": items, "total": len(items), "enabled": enabled,
                "kind": kind, "meta": {
                    "kind": kind, "group": c["group"], "title": c["title"],
                    "desc": c["desc"], "columns": c["columns"],
                    "fields": self._public_fields(c), "toggle": c.get("toggle", False),
                    "singleton": c.get("singleton", False)}}

    def _view_item(self, kind, r):
        """统一视图：解析 JSON 列、格式化时间列、补齐派生统计字段。"""
        d = dict(r)
        for k in ("config", "definition", "attrs", "from_models", "to_models"):
            if k in d and isinstance(d[k], str):
                d[k] = _loads(d[k], {} if k in ("config", "definition", "attrs") else [])
        if kind == "sys_config":
            d["secret"] = _b(d.get("secret"))
        if kind == "alert_silence":
            for k in ("start_ts", "end_ts"):
                if k in d:
                    d[k] = _ts_str(d[k])
        if kind == "dashboard" and d.get("updated"):
            d["updated"] = _ts_str(d["updated"])
        if kind == "deployment" and d.get("ts"):
            d["ts"] = _ts_str(d["ts"])
        if kind == "oncall_schedule":
            ms = d.get("members")
            if isinstance(ms, str):
                ms = _loads(ms, [])
            d["members"] = ms if isinstance(ms, list) else []
            d["members_label"] = ", ".join(str(x) for x in d["members"])
        if kind == "postmortem":
            acts = d.get("action_items") or []
            if isinstance(acts, str):
                acts = _loads(acts, [])
            if not isinstance(acts, list):
                acts = []
            d["action_total"] = len(acts)
            d["action_done"] = sum(1 for a in acts
                                   if isinstance(a, dict) and a.get("status") == "已完成")
        return d

    def _table_list(self, tenant, kind):
        repo = self.repo
        if kind == "sys_config":
            return repo.list_configs()
        if kind == "alert_rule":
            return repo.list_rules()
        if kind == "alert_silence":
            return repo.list_silences()
        if kind == "collect_task":
            return repo.list_collect_tasks(tenant)
        if kind == "notify_channel":
            return repo.list_channels()
        if kind == "notify_sub":
            return repo.list_subs()
        if kind == "dashboard":
            return repo.list_dashboards(tenant)
        if kind == "cmdb_model":
            return repo.cmdb_list("cmdb_models", tenant=tenant, limit=500)
        if kind == "cmdb_rel_type":
            return repo.cmdb_list("cmdb_rel_types", tenant=tenant, limit=500)
        return []

    # ==================== 保存 / 删除 / 启停 ====================
    def _norm_item(self, tenant, kind, item):
        c = self.CONFIG_MAP[kind]
        d = dict(item or {})
        for f in c["fields"]:
            k, typ = f["k"], f.get("type", "text")
            if typ == "json":
                v = d.get(k)
                if isinstance(v, str):
                    try:
                        d[k] = json.loads(v) if v.strip() else ([] if "数组" in f["title"] else {})
                    except ValueError:
                        raise ValueError("「%s」不是合法 JSON" % f["title"])
                elif v is None:
                    d[k] = [] if "数组" in f["title"] else {}
            elif typ == "number":
                d[k] = _f(d.get(k), _f(f.get("def_"), 0))
            elif typ == "checkbox":
                d[k] = _b(d.get(k), _b(f.get("def_"), 0))
            elif typ == "datetime":
                d[k] = _ts(d.get(k), _now() if k == "ts" else 0)
            else:
                if d.get(k) is None:
                    d[k] = f.get("def_", "")
                d[k] = _s(d[k])
        for f in c["fields"]:
            if f.get("req") and str(d.get(f["k"], "")).strip() == "":
                raise ValueError("「%s」不能为空" % f["title"])
        return d

    def config_save(self, tenant, kind, item, user=""):
        c = self.CONFIG_MAP.get(kind)
        if not c:
            raise ValueError("未知配置类型: %s" % kind)
        self.config_seed(tenant)
        d = self._norm_item(tenant, kind, item)
        eid = _s(d.get("id"))
        if c.get("singleton"):
            exist = self.entities(tenant, kind, limit=1)
            if exist:
                eid = exist[0]["id"]
        if not eid:
            eid = "%s:%s:%d" % (kind, tenant, int(_now() * 1000))
        d["id"] = eid
        # 业务主键编辑时保持不变，避免产生重复对象
        if c["store"] == "table":
            old = self._table_get(tenant, kind, eid) or {}
            for pk in ("key", "model_key", "rel_key"):
                if pk in d and old.get(pk) and str(d[pk]) != str(old[pk]):
                    d[pk] = old[pk]
        # T3.3：编辑已有对象时先记录旧版本快照（版本历史与 diff 的数据源）
        prev = self.entity(tenant, kind, eid) if c["store"] == "entity" \
            else (self._table_get(tenant, kind, eid) or None)
        if prev:
            self._config_snapshot(tenant, kind, prev, user)
        if c["store"] == "entity":
            out = self.save_entity(tenant, kind, d, user)
        else:
            out = self._table_save(tenant, kind, eid, d, user)
        self.repo.add_audit(user or "system", "配置保存",
                            "%s / %s" % (c["title"], d.get("name") or d.get("key") or eid),
                            tenant=tenant, module="config", target=kind)
        return {"ok": True, "item": self._view_item(kind, out)}

    # ==================== T3.3：版本历史 / 模板 / 导入导出 ====================
    VERSION_KIND = "__config_version"
    TEMPLATE_GRP = "config_template"

    def _config_snapshot(self, tenant, kind, prev, user=""):
        """把旧配置对象存为版本快照；每 (kind, eid) 保留最近 20 份。

        注意：快照的归属 kind 存 data.cfg_kind（不能叫 kind——
        ext_entities 的 kind 列会在 _ent_view 展开时覆盖同名 data 键）。
        """
        eid = _s(prev.get("id"))
        snap = dict(prev)
        snap.pop("data", None)
        vid = "cv-%s-%s-%d" % (kind, eid or "-", int(_now() * 1000))
        self.save_entity(tenant, self.VERSION_KIND, {
            "id": vid, "cfg_kind": kind, "eid": eid,
            "name": _s(prev.get("name") or prev.get("key") or eid),
            "snap": snap, "by": user or "system"}, user)
        self._config_prune_versions(tenant, kind, eid)

    def _config_prune_versions(self, tenant, kind, eid, keep=20):
        rows = [r for r in self.entities(tenant, self.VERSION_KIND)
                if r.get("cfg_kind") == kind and _s(r.get("eid")) == _s(eid)]
        rows.sort(key=lambda r: -_ts(r.get("updated")))
        for r in rows[keep:]:
            self.repo.cmdb_delete("ext_entities", r["id"])

    # diff 时跳过的系统元数据（保存时间戳/归属等非业务字段）
    _META_SKIP = {"updated", "created", "created_by", "tenant", "status"}

    def config_versions(self, tenant, kind, eid, limit=20):
        rows = [r for r in self.entities(tenant, self.VERSION_KIND)
                if r.get("cfg_kind") == kind and _s(r.get("eid")) == _s(eid)]
        rows.sort(key=lambda r: -_ts(r.get("updated")))
        # snap 留在服务端做 diff，列表不回传大 JSON
        return [{"id": r["id"], "ts": _ts_str(r.get("updated")), "by": _s(r.get("by")),
                 "name": _s(r.get("name"))} for r in rows[:limit]]

    def config_diff(self, tenant, kind, eid, va, vb):
        """字段级 diff：va/vb 为版本 id，按 snap 逐字段比较。"""
        vers = {r["id"]: r for r in self.entities(tenant, self.VERSION_KIND)
                if r.get("cfg_kind") == kind and _s(r.get("eid")) == _s(eid)}
        if va not in vers or vb not in vers:
            raise ValueError("版本不存在")
        sa, sb = vers[va].get("snap") or {}, vers[vb].get("snap") or {}
        diffs = []
        for k in sorted(set(sa) | set(sb)):
            if k in self._META_SKIP:
                continue
            if _dumps(sa.get(k)) != _dumps(sb.get(k)):
                diffs.append({"field": k, "from": sa.get(k), "to": sb.get(k)})
        return {"kind": kind, "eid": _s(eid),
                "a": {"id": va, "ts": _ts_str(vers[va].get("updated")), "by": _s(vers[va].get("by"))},
                "b": {"id": vb, "ts": _ts_str(vers[vb].get("updated")), "by": _s(vers[vb].get("by"))},
                "diffs": diffs}

    def config_rollback(self, tenant, kind, version_id, user=""):
        ver = self.entity(tenant, self.VERSION_KIND, version_id)
        if not ver or ver.get("cfg_kind") != kind:
            raise ValueError("版本不存在")
        snap = dict(ver.get("snap") or {})
        eid = _s(ver.get("eid"))
        if not eid:
            raise ValueError("该版本缺少对象标识，无法回滚")
        snap["id"] = eid  # 回滚走 config_save：先快照当前值（可再回滚回来）
        return self.config_save(tenant, kind, snap, user)

    def config_templates(self, tenant, kind):
        """配置模板：存 sys_config(grp=config_template, key='kind:name')，value 为 JSON。"""
        out = []
        for r in self.repo.list_configs(self.TEMPLATE_GRP):
            k, _, name = r["key"].partition(":")
            if k != kind:
                continue
            out.append({"name": name, "kind": kind, "tpl": _loads(r["value"], {})})
        return out

    def config_save_template(self, tenant, kind, name, item, user=""):
        if kind not in self.CONFIG_MAP:
            raise ValueError("未知配置类型: %s" % kind)
        name = _s(name).strip()
        if not name:
            raise ValueError("模板名称不能为空")
        snap = {k: v for k, v in dict(item or {}).items() if k != "id"}
        self.repo.set_config(self.TEMPLATE_GRP, "%s:%s" % (kind, name),
                             _dumps(snap), "json", 0,
                             "配置模板（%s）" % self.CONFIG_MAP[kind]["title"])
        self.repo.add_audit(user or "system", "模板保存",
                            "%s / %s" % (self.CONFIG_MAP[kind]["title"], name),
                            tenant=tenant, module="config", target=kind)
        return {"ok": True, "name": name}

    def config_delete_template(self, tenant, kind, name):
        self.repo.del_config(self.TEMPLATE_GRP, "%s:%s" % (kind, _s(name)))
        return {"ok": True}

    def config_export(self, tenant, kinds=None):
        """导出：全部或指定 kind 的配置项（含字段定义，供导入端校验）。"""
        out = {}
        for kind, c in self.CONFIG_MAP.items():
            if kinds and kind not in kinds:
                continue
            items = self._table_list(tenant, kind) if c["store"] == "table" \
                else self.entities(tenant, kind)
            out[kind] = {"title": c["title"], "store": c["store"],
                         "items": [self._view_item(kind, x) for x in items]}
        return {"tenant": tenant, "exported_at": _ts_str(_now()),
                "configs": out}

    def config_import(self, tenant, data, user=""):
        """导入：{configs: {kind: {items: [...]}}}，逐项走 config_save（同主键覆盖）。"""
        cfgs = (data or {}).get("configs") or {}
        stats, errors = {}, []
        for kind, payload in cfgs.items():
            if kind not in self.CONFIG_MAP:
                errors.append("未知类型 %s 已跳过" % kind)
                continue
            n = 0
            for item in (payload or {}).get("items") or []:
                try:
                    self.config_save(tenant, kind, dict(item), user)
                    n += 1
                except Exception as ex:
                    errors.append("%s: %s" % (kind, ex))
            if n:
                stats[kind] = n
        self.repo.add_audit(user or "system", "配置导入",
                            "共导入 %d 类 / %d 项" % (len(stats), sum(stats.values())),
                            tenant=tenant, module="config")
        return {"ok": True, "imported": stats, "errors": errors}

    def _table_save(self, tenant, kind, eid, d, user):
        repo = self.repo
        old = self._table_get(tenant, kind, eid) or {}
        if kind == "sys_config":
            repo.set_config(d["grp"], d["key"], d["value"], d.get("val_type", "text"),
                            _b(d.get("secret")), d.get("desc", ""))
            return {"id": "%s:%s" % (d["grp"], d["key"]), "grp": d["grp"],
                    "key": d["key"], "value": d["value"], "val_type": d.get("val_type"),
                    "secret": _b(d.get("secret")), "desc": d.get("desc", "")}
        if kind == "alert_rule":
            r = {"id": eid, "name": d["name"], "target": d.get("target", "*"),
                 "metric": d.get("metric", ""), "op": d.get("op", ">"),
                 "threshold": _f(d.get("threshold")), "level": d.get("level", "严重"),
                 "enabled": _b(d.get("enabled"), 1), "action": d.get("action", "notify")}
            repo.save_rule(r)
            return r
        if kind == "alert_silence":
            s = {"id": eid, "name": d["name"], "scope_type": d.get("scope_type", "system"),
                 "scope_value": d.get("scope_value", "all"),
                 "level_filter": d.get("level_filter", "all"),
                 "start_ts": _ts(d.get("start_ts"), _now()) or _now(),
                 "end_ts": _ts(d.get("end_ts"), _now() + 3600) or (_now() + 3600),
                 "reason": d.get("reason", ""), "created_by": user,
                 "created": _f(old.get("created"), _now())}
            repo.save_silence(s)
            return s
        if kind == "collect_task":
            t = {"id": eid, "tenant": tenant, "name": d["name"],
                 "sys_name": d.get("sys_name", ""), "source": d.get("source", ""),
                 "target": d.get("target", ""), "interval": _i(d.get("interval"), 60),
                 "status": d.get("status", "采集中"),
                 "last_time": _f(old.get("last_time"), 0),
                 "metrics_count": _i(d.get("metrics_count"), 0),
                 "owner": d.get("owner", ""), "created": _f(old.get("created"), _now())}
            repo.save_collect_task(t)
            return t
        if kind == "notify_channel":
            ch = {"id": eid, "name": d["name"], "ctype": d.get("ctype", "邮件"),
                  "enabled": _b(d.get("enabled"), 1), "config": d.get("config", {}),
                  "created": _f(old.get("created"), _now())}
            repo.save_channel(ch)
            return ch
        if kind == "notify_sub":
            s = {"id": eid, "name": d["name"], "rule_id": d.get("rule_id", ""),
                 "rule_name": d.get("rule_name", ""), "channel_id": d.get("channel_id", ""),
                 "channel_name": d.get("channel_name", ""),
                 "receiver": d.get("receiver", ""),
                 "level_filter": d.get("level_filter", "all"),
                 "enabled": _b(d.get("enabled"), 1), "freq": d.get("freq", "实时"),
                 "created": _f(old.get("created"), _now())}
            repo.save_sub(s)
            return s
        if kind == "dashboard":
            b = {"id": eid, "tenant": tenant, "name": d["name"],
                 "status": d.get("status", "draft"), "definition": d.get("definition", []),
                 "created_by": old.get("created_by") or user,
                 "created": _f(old.get("created"), _now())}
            repo.save_dashboard(b)
            return b
        if kind in ("cmdb_model", "cmdb_rel_type"):
            table = "cmdb_models" if kind == "cmdb_model" else "cmdb_rel_types"
            row = {"id": eid, "tenant": tenant,
                   "created_by": old.get("created_by") or user,
                   "created": _f(old.get("created"), _now()), "updated": _now(),
                   "builtin": _b(old.get("builtin"), 0)}
            for k in ("model_key", "name", "category", "icon", "color", "attrs",
                      "rel_key", "from_models", "to_models", "directed"):
                if k in d:
                    row[k] = d[k]
            repo.cmdb_save(table, row)
            return row
        raise ValueError("不支持的配置存储类型: %s" % kind)

    def _table_get(self, tenant, kind, eid):
        for r in self._table_list(tenant, kind):
            if str(r.get("id")) == str(eid):
                return r
        return None

    def config_delete(self, tenant, kind, eid):
        c = self.CONFIG_MAP.get(kind)
        if not c or not eid:
            raise ValueError("缺少配置类型或主键")
        if c.get("singleton"):
            raise ValueError("SRE 算法参数为全局单例，只能编辑不能删除")
        if c["store"] == "entity":
            ok = self.delete_entity(tenant, kind, eid)
        else:
            ok = self._table_delete(tenant, kind, eid)
        self.repo.add_audit("system", "配置删除", "%s / %s" % (c["title"], eid),
                            tenant=tenant, module="config", target=kind)
        return {"ok": bool(ok)}

    def _table_delete(self, tenant, kind, eid):
        repo = self.repo
        old = self._table_get(tenant, kind, eid)
        if not old:
            return False
        if kind in ("cmdb_model", "cmdb_rel_type") and _b(old.get("builtin")):
            raise ValueError("内置 CMDB 模型/关系类型不可删除")
        if kind == "sys_config":
            repo._exec("DELETE FROM configs WHERE id=?", (eid,))
        elif kind == "alert_rule":
            repo.delete_rule(eid)
        elif kind == "alert_silence":
            repo.delete_silence(eid)
        elif kind == "collect_task":
            repo.delete_collect_task(eid)
        elif kind == "notify_channel":
            repo.delete_channel(eid)
        elif kind == "notify_sub":
            repo.delete_sub(eid)
        elif kind == "dashboard":
            repo.delete_dashboard(eid)
        elif kind in ("cmdb_model", "cmdb_rel_type"):
            repo.cmdb_delete("cmdb_models" if kind == "cmdb_model" else "cmdb_rel_types", eid)
        else:
            return False
        return True

    def config_toggle(self, tenant, kind, eid, user=""):
        c = self.CONFIG_MAP.get(kind)
        if not c or not c.get("toggle"):
            raise ValueError("该配置类型不支持启停切换")
        if c["store"] == "entity":
            cur = self.entity(tenant, kind, eid)
            if not cur:
                raise ValueError("配置对象不存在")
            new = 0 if _b(cur.get("enabled"), 1) else 1
            self.save_entity(tenant, kind, {"id": eid, "enabled": new}, user)
        else:
            old = self._table_get(tenant, kind, eid)
            if not old:
                raise ValueError("配置对象不存在")
            new = 0 if _b(old.get("enabled"), 1) else 1
            if kind == "alert_rule":
                self.repo.update_rule_enabled(eid, new)
            elif kind == "notify_channel":
                self.repo.update_channel(eid, {"enabled": new})
            elif kind == "notify_sub":
                self.repo.update_sub(eid, {"enabled": new})
            else:
                raise ValueError("该配置类型不支持启停切换")
        self.repo.add_audit(user or "system", "配置启停",
                            "%s / %s → %s" % (c["title"], eid, "启用" if new else "停用"),
                            tenant=tenant, module="config", target=kind)
        return {"ok": True, "enabled": new}
