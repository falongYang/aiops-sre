# -*- coding: utf-8 -*-
"""CMDB 配置管理数据库：元模型、实例、关系、拓扑、自动发现、大模型治理。

设计要点
  - 元模型驱动：CI 模型（含属性定义）与关系类型都是可维护的数据，不是硬编码枚举；
  - 两类维护入口：自动发现（真实数据源比对 → 候选差异 → 人工采纳）与人工对接
    （模型/关系类型/CI/关系 CRUD、批量导入、人工标签）；
  - 所有来源可追溯：source=seed/discovery/manual/llm，confidence 与 discovered_by；
  - 大模型可选：配置中心提供 OpenAI 兼容端点即可启用，否则本地语义规则引擎兜底。
"""
import hashlib
import json
import re
import time
import logging

from . import data as D
from . import dataflow as DF
from .llm import LLMEngine, LocalReasoner, LLMError

logger = logging.getLogger(__name__)

GREEN = "#009B4D"


def _attr(key, title, typ="text", required=False, options=None, default=""):
    return {"key": key, "title": title, "type": typ,
            "required": bool(required), "options": options or [], "default": default}


# ---------------------------------------------------------------------------
# 内置元模型（首次启动播种；之后可在界面里增删改）
# ---------------------------------------------------------------------------
BUILTIN_MODELS = [
    {"model_key": "biz_system", "name": "业务系统", "category": "应用", "icon": "🖥️",
     "color": "#009B4D", "attrs": [
        _attr("sys_code", "系统编码", required=True), _attr("dept", "所属部门"),
        _attr("owner", "运维负责人"), _attr("level", "重要等级", "select",
                                          options=["核心", "重要", "一般"]),
        _attr("env", "环境", "select", options=["生产", "预发", "测试"]),
        _attr("tech", "技术栈"), _attr("ip", "访问地址"),
        _attr("metrics", "指标数", "num"), _attr("alerts", "告警数", "num")]},
    {"model_key": "app_module", "name": "应用模块", "category": "应用", "icon": "🧩",
     "color": "#2EB872", "attrs": [_attr("sys_code", "所属系统"), _attr("lang", "开发语言"),
                                   _attr("version", "版本")]},
    {"model_key": "host", "name": "主机/虚拟机", "category": "基础设施", "icon": "🗄️",
     "color": "#4A90D9", "attrs": [_attr("ip", "IP 地址", required=True),
                                   _attr("os", "操作系统"), _attr("cpu", "CPU 核数", "num"),
                                   _attr("mem", "内存(GB)", "num"), _attr("idc", "所属机房")]},
    {"model_key": "container", "name": "容器/Pod", "category": "基础设施", "icon": "📦",
     "color": "#1ABC9C", "attrs": [_attr("namespace", "命名空间"), _attr("image", "镜像")]},
    {"model_key": "database", "name": "数据库", "category": "数据", "icon": "💾",
     "color": "#9B59B6", "attrs": [_attr("engine", "数据库类型", "select",
                                         options=["MySQL", "GaussDB", "Oracle", "ClickHouse", "Redis"]),
                                   _attr("version", "版本"), _attr("ip", "地址"),
                                   _attr("size_gb", "容量(GB)", "num")]},
    {"model_key": "middleware", "name": "中间件", "category": "数据", "icon": "🔀",
     "color": "#FF9F40", "attrs": [_attr("mtype", "类型", "select",
                                         options=["Kafka", "Redis", "Nginx", "Zookeeper", "RabbitMQ"]),
                                   _attr("ip", "地址"), _attr("version", "版本")]},
    {"model_key": "cluster", "name": "集群", "category": "基础设施", "icon": "🧱",
     "color": "#34495E", "attrs": [_attr("ctype", "集群类型"), _attr("node_count", "节点数", "num")]},
    {"model_key": "network", "name": "网络设备", "category": "基础设施", "icon": "🌐",
     "color": "#7FD1A6", "attrs": [_attr("ip", "VIP/地址"), _attr("dtype", "设备类型")]},
    {"model_key": "storage", "name": "存储", "category": "基础设施", "icon": "💽",
     "color": "#F2C94C", "attrs": [_attr("stype", "存储类型"), _attr("size_tb", "容量(TB)", "num")]},
    {"model_key": "department", "name": "组织部门", "category": "组织", "icon": "🏢",
     "color": "#E84C3D", "attrs": [_attr("manager", "部门负责人"), _attr("systems", "系统数", "num")]},
    {"model_key": "idc", "name": "机房/可用区", "category": "组织", "icon": "🏛️",
     "color": "#95A5A6", "attrs": [_attr("region", "地域"), _attr("racks", "机柜数", "num")]},
]

BUILTIN_REL_TYPES = [
    {"rel_key": "belongs_to", "name": "隶属于", "from_models": ["biz_system", "host", "cluster"],
     "to_models": ["department", "idc"], "directed": 1, "color": "#E84C3D"},
    {"rel_key": "part_of", "name": "组成部分", "from_models": ["app_module", "container"],
     "to_models": ["biz_system", "cluster"], "directed": 1, "color": "#2EB872"},
    {"rel_key": "runs_on", "name": "运行于", "from_models": ["biz_system", "app_module", "database"],
     "to_models": ["host", "container", "cluster"], "directed": 1, "color": "#009B4D"},
    {"rel_key": "deployed_in", "name": "部署于", "from_models": ["host", "container", "cluster"],
     "to_models": ["cluster", "idc"], "directed": 1, "color": "#4A90D9"},
    {"rel_key": "depends_on", "name": "依赖于", "from_models": ["biz_system", "app_module"],
     "to_models": ["database", "middleware", "biz_system"], "directed": 1, "color": "#FF9F40"},
    {"rel_key": "calls", "name": "调用", "from_models": ["biz_system", "app_module"],
     "to_models": ["biz_system", "app_module"], "directed": 1, "color": "#9B59B6"},
    {"rel_key": "syncs", "name": "数据同步", "from_models": ["database", "biz_system"],
     "to_models": ["database", "biz_system"], "directed": 1, "color": "#F2C94C"},
    {"rel_key": "located_in", "name": "位于", "from_models": ["cluster", "host", "idc"],
     "to_models": ["idc"], "directed": 1, "color": "#95A5A6"},
]

DISCOVERY_RULES = [
    {"key": "system_inventory", "name": "系统清单比对", "source": "DataStore 真实系统状态",
     "desc": "比对纳管系统清单与 CMDB 业务系统，识别新增系统与属性漂移（部门/负责人/健康度/告警数）"},
    {"key": "collector_target", "name": "采集目标发现", "source": "指标采集任务表",
     "desc": "从采集任务的 source/target 解析主机与中间件资产，并生成系统→资源依赖关系"},
    {"key": "ch_metrics", "name": "指标流系统发现", "source": "ClickHouse ops.metrics",
     "desc": "查询实时指标流中出现但尚未纳管的系统（CH 不可用时自动跳过）"},
    {"key": "dependency_infer", "name": "依赖关系推断", "source": "系统命名/部门/技术语义",
     "desc": "按门户→认证、应用→数据总线等已知调用语义推断缺失的系统间调用关系"},
    {"key": "orphan_check", "name": "孤儿配置项检查", "source": "CMDB 关系表",
     "desc": "找出没有任何关系的配置项，建议补齐部门归属，保障拓扑完整"},
]

TAG_DIMS = ["业务域", "技术栈", "重要等级", "环境", "责任团队", "合规等级"]

LAYER_OF_MODEL = {"department": 0, "idc": 0, "cluster": 1, "biz_system": 2,
                  "app_module": 3, "network": 1, "host": 3, "container": 3,
                  "database": 3, "middleware": 3, "storage": 3}


def _id(prefix, *parts):
    raw = "|".join(str(p) for p in parts)
    return "%s-%s" % (prefix, hashlib.md5(raw.encode("utf-8")).hexdigest()[:14])


def _now():
    return time.time()


class CMDBService:
    def __init__(self, repo, store, dataflow=None, iam=None):
        self.repo = repo
        self.store = store
        self.dataflow = dataflow
        self.iam = iam
        self.llm = LLMEngine(repo)
        self.reasoner = LocalReasoner()
        self._last_auto_ts = 0.0
        self._seed_stats = {}

    # =====================================================================
    # 一、初始化 / 元模型
    # =====================================================================
    def bootstrap(self, tenants=None):
        """启动时播种：元模型始终补齐；CI/关系仅在该租户为空时生成。"""
        tenants = tenants or list(self.store.tenant_systems.keys())
        out = []
        for t in tenants:
            self._seed_models(t)
            n = self.repo.cmdb_count("cmdb_cis", t)
            if n == 0:
                stat = self._seed_instances(t)
            else:
                stat = {"skipped": True, "cis": n,
                        "rels": self.repo.cmdb_count("cmdb_rels", t)}
            self._seed_stats[t] = stat
            out.append({"tenant": t, **stat})
        return out

    def _seed_models(self, tenant):
        exist_m = {m["model_key"] for m in self.repo.cmdb_list("cmdb_models", tenant)}
        exist_r = {r["rel_key"] for r in self.repo.cmdb_list("cmdb_rel_types", tenant)}
        for m in BUILTIN_MODELS:
            if m["model_key"] in exist_m:
                continue
            self.repo.cmdb_save("cmdb_models", {
                "id": _id("mdl", tenant, m["model_key"]), "tenant": tenant,
                "builtin": 1, "created_by": "system", **m})
        for r in BUILTIN_REL_TYPES:
            if r["rel_key"] in exist_r:
                continue
            self.repo.cmdb_save("cmdb_rel_types", {
                "id": _id("rlt", tenant, r["rel_key"]), "tenant": tenant,
                "builtin": 1, "created_by": "system", **r})

    def _seed_instances(self, tenant):
        """由真实系统状态确定性派生完整 CMDB 实例与关系。"""
        ss = self.store.systems(tenant)
        rng = D.RNG("cmdb-seed-" + tenant)
        now = _now()
        cis, rels = [], []

        def ci(model_key, name, attrs=None, tags=None, status="正常", health=1.0,
               source="seed", code="", uid=None):
            # uid 用于同名不同部门的系统（如「配置中心」在多个部门各有一套），
            # 保证确定性 ID 不碰撞、65 套系统全部独立纳管
            cid = _id("ci", tenant, model_key, uid or name)
            cis.append({"id": cid, "tenant": tenant, "model_key": model_key,
                        "name": name, "code": code or name,
                        "attrs": attrs or {}, "tags": tags or {}, "manual_tags": [],
                        "status": status, "health": float(health), "source": source,
                        "confidence": 1.0, "discovered_by": "bootstrap",
                        "created_by": "system", "created": now, "updated": now})
            return cid

        def rel(rel_key, src, dst, attrs=None, confidence=0.95):
            rels.append({"id": _id("rel", tenant, rel_key, src, dst),
                         "tenant": tenant, "rel_key": rel_key, "src_id": src,
                         "dst_id": dst, "attrs": attrs or {}, "source": "seed",
                         "confidence": confidence, "created_by": "system",
                         "created": now})

        dept_ids = {}
        for d in D.DEPARTMENTS:
            dept_ids[d] = ci("department", d, {
                "manager": d[:2] + "负责人",
                "systems": sum(1 for s in ss if s.dept == d)})
        idc_names = (["北京亦庄机房", "北京望京机房", "上海浦东机房"] if tenant == "hq"
                     else ["%s主中心机房" % tenant, "%s灾备机房" % tenant])
        idc_ids = [ci("idc", n, {"region": "华北" if i == 0 else "华东",
                                 "racks": 20 + i * 12}) for i, n in enumerate(idc_names)]
        cluster_ids = []
        for d in D.DEPARTMENTS:
            for j in range(2):
                cname = "%s-%s集群%d" % (d[:2], "生产" if j == 0 else "容灾", j + 1)
                cid = ci("cluster", cname, {"ctype": "Kubernetes",
                                            "node_count": 12 + rng.range(0, 40)})
                cluster_ids.append((d, cid))
                rel("located_in", cid, idc_ids[len(cluster_ids) % len(idc_ids)])

        sys_ids = []
        for i, s in enumerate(ss):
            d = s.to_dict()
            biz = ci("biz_system", s.name, {
                "sys_code": "SYS-%s-%04d" % (tenant.upper(), i + 1),
                "dept": s.dept, "owner": s.owner,
                "level": "核心" if s.alerts >= 100 else ("重要" if s.alerts >= 40 else "一般"),
                "env": "生产", "tech": "Java/Spring Cloud",
                "ip": "10.20.%d.%d" % (rng.intn(32), rng.range(1, 254)),
                "metrics": s.metrics, "alerts": s.alerts},
                status=s.status, health=s.health, uid="biz:%d" % i)
            sys_ids.append((s, biz))
            rel("belongs_to", biz, dept_ids[s.dept])
            mod = ci("app_module", s.name + "-核心服务", {
                "sys_code": "SYS-%s-%04d" % (tenant.upper(), i + 1),
                "lang": "Java", "version": "2.%d.0" % rng.range(1, 9)},
                uid="mod:%d" % i)
            rel("part_of", mod, biz)
            cl = next((c for dd, c in cluster_ids if dd == s.dept), cluster_ids[0][1])
            for h in range(2):
                hip = "10.%d.%d.%d" % (20 + h, rng.intn(64), rng.range(1, 254))
                host = ci("host", "%s-node%02d" % (s.name, h + 1), {
                    "ip": hip, "os": "麒麟V10" if h == 0 else "CentOS 7.9",
                    "cpu": rng.range(8, 64), "mem": rng.range(16, 256),
                    "idc": idc_names[0]}, status=s.status, health=s.health,
                    uid="host:%d:%d" % (i, h))
                rel("runs_on", biz, host)
                rel("deployed_in", host, cl)
            db = ci("database", s.name + "-主库", {
                "engine": ["MySQL", "GaussDB", "Oracle", "ClickHouse"][rng.intn(4)],
                "version": "8.0", "ip": "10.30.%d.%d" % (rng.intn(64), rng.range(1, 254)),
                "size_gb": rng.range(50, 4000)}, uid="db:%d" % i)
            rel("depends_on", biz, db)
            for m in range(1 + rng.intn(2)):
                mtype = ["Kafka", "Redis", "Nginx", "Zookeeper", "RabbitMQ"][rng.intn(5)]
                mw = ci("middleware", "%s-%s-%d" % (s.name, mtype, m + 1), {
                    "mtype": mtype, "version": "3.%d" % rng.range(1, 9),
                    "ip": "10.40.%d.%d" % (rng.intn(64), rng.range(1, 254))},
                    uid="mw:%d:%d" % (i, m))
                rel("depends_on", biz, mw)

        # 系统间调用：确定性配对，避免自环与重复
        n = len(sys_ids)
        for i, (s, sid) in enumerate(sys_ids):
            for k in (3, 11):
                j = (i * 7 + k) % n
                if j == i or not sys_ids[j]:
                    continue
                rel("calls", sid, sys_ids[j][1], {"protocol": "HTTP/gRPC"}, 0.88)
        # 数据同步：数据库 → 数仓类系统
        wh = [sid for s, sid in sys_ids if any(
            w in s.name for w in ("数仓", "数据集成", "湖仓", "实时计算"))]
        for s, sid in sys_ids[:min(15, n)]:
            if wh:
                dst = wh[rng.intn(len(wh))]
                if dst != sid:
                    rel("syncs", sid, dst, {"mode": "CDC"}, 0.8)

        sqlite = getattr(self.repo, "_is_sqlite", True)
        if sqlite:
            try:
                self.repo._exec("BEGIN")
            except Exception:
                pass
        try:
            for c in cis:
                self.repo.cmdb_save("cmdb_cis", c)
            for r in rels:
                self.repo.cmdb_save("cmdb_rels", r)
            if sqlite:
                self.repo._exec("COMMIT")
        except Exception as e:
            if sqlite:
                self.repo._exec("ROLLBACK")
            logger.warning("CMDB 播种失败 %s: %s", tenant, e)
            return {"error": str(e)}
        return {"cis": len(cis), "rels": len(rels), "models": len(BUILTIN_MODELS),
                "rel_types": len(BUILTIN_REL_TYPES)}

    # =====================================================================
    # 二、通用查询 / CRUD
    # =====================================================================
    def models(self, tenant):
        return self.repo.cmdb_list("cmdb_models", tenant, limit=500)

    def rel_types(self, tenant):
        return self.repo.cmdb_list("cmdb_rel_types", tenant, limit=500)

    def model_map(self, tenant):
        return {m["model_key"]: m for m in self.models(tenant)}

    def rel_type_map(self, tenant):
        return {r["rel_key"]: r for r in self.rel_types(tenant)}

    def cis(self, tenant, model_key=None, q="", status="", source="", limit=5000):
        rows = self.repo.cmdb_list("cmdb_cis", tenant, limit=limit)
        mm = self.model_map(tenant)
        q = (q or "").strip().lower()
        out = []
        for c in rows:
            if model_key and c["model_key"] != model_key:
                continue
            if status and c.get("status") != status:
                continue
            if source and c.get("source") != source:
                continue
            if q and q not in (c["name"] or "").lower() and q not in str(c.get("attrs") or {}).lower():
                continue
            m = mm.get(c["model_key"], {})
            c = dict(c)
            c["model_name"] = m.get("name", c["model_key"])
            c["icon"] = m.get("icon", "•")
            c["color"] = m.get("color", GREEN)
            out.append(c)
        return out

    def ci(self, tenant, cid):
        c = self.repo.cmdb_get("cmdb_cis", cid)
        if not c or c["tenant"] != tenant:
            return None
        mm = self.model_map(tenant)
        c["model_name"] = mm.get(c["model_key"], {}).get("name", c["model_key"])
        return c

    def find_ci(self, tenant, name, model_key=None):
        for c in self.repo.cmdb_list("cmdb_cis", tenant,
                                     {"name": name}, limit=8):
            if not model_key or c["model_key"] == model_key:
                return c
        return None

    def save_ci(self, tenant, payload, user=""):
        cid = payload.get("id")
        # 局部更新时先从已有行继承 name / model_key，避免「只改属性」把模型重置成 biz_system
        old = (self.repo.cmdb_get("cmdb_cis", cid) or {}) if cid else {}
        name = str(payload.get("name") or old.get("name") or "").strip()
        model_key = str(payload.get("model_key") or old.get("model_key") or "biz_system").strip()
        if not name:
            raise ValueError("CI 名称不能为空")
        if model_key not in self.model_map(tenant):
            raise ValueError("未知的 CI 模型: %s" % model_key)
        exist = (self.repo.cmdb_get("cmdb_cis", cid) if cid else None) or \
            self.find_ci(tenant, name, model_key)
        cid = cid or (exist or {}).get("id") or _id("ci", tenant, model_key, name)
        old = self.repo.cmdb_get("cmdb_cis", cid) or {}
        old_attrs = old.get("attrs") if isinstance(old.get("attrs"), dict) else {}
        old_tags = old.get("tags") if isinstance(old.get("tags"), dict) else {}
        attrs = dict(old_attrs)
        new_attrs = payload.get("attrs")
        if isinstance(new_attrs, str):
            try:
                new_attrs = json.loads(new_attrs)
            except (ValueError, TypeError):
                new_attrs = {}
        if isinstance(new_attrs, dict):
            attrs.update(new_attrs)
        # 顶层扁平字段也写进 attrs，方便人工表单（dept/owner/ip...）
        for k in ("sys_code", "dept", "owner", "ip", "level", "env", "tech",
                  "metrics", "alerts", "version", "os", "cpu", "mem", "engine"):
            if k in payload and payload[k] is not None:
                attrs[k] = payload[k]
        tags = dict(old_tags)
        if isinstance(payload.get("tags"), dict):
            tags.update(payload["tags"])
        row = self.repo.cmdb_save("cmdb_cis", {
            "id": cid, "tenant": tenant, "model_key": model_key, "name": name,
            "code": payload.get("code") or name, "attrs": attrs, "tags": tags,
            "status": payload.get("status") or old.get("status") or "正常",
            "health": float(payload.get("health", old.get("health", 1.0)) or 1.0),
            "source": "manual" if not exist else old.get("source", "manual"),
            "confidence": 1.0, "created_by": user or old.get("created_by", ""),
        })
        return row

    def delete_ci(self, tenant, cid):
        c = self.repo.cmdb_get("cmdb_cis", cid)
        if not c or c["tenant"] != tenant:
            return False
        self.repo.cmdb_delete("cmdb_cis", cid)   # 连带删除关系
        return True

    def rels(self, tenant, rel_key=None, ci_id=None, limit=10000):
        rows = self.repo.cmdb_list("cmdb_rels", tenant, limit=limit)
        cmap = {c["id"]: c for c in self.repo.cmdb_list("cmdb_cis", tenant, limit=10000)}
        rmap = self.rel_type_map(tenant)
        out = []
        for r in rows:
            if rel_key and r["rel_key"] != rel_key:
                continue
            if ci_id and ci_id not in (r["src_id"], r["dst_id"]):
                continue
            r = dict(r)
            r["rel_name"] = rmap.get(r["rel_key"], {}).get("name", r["rel_key"])
            r["color"] = rmap.get(r["rel_key"], {}).get("color", GREEN)
            r["src_name"] = (cmap.get(r["src_id"]) or {}).get("name", r["src_id"])
            r["dst_name"] = (cmap.get(r["dst_id"]) or {}).get("name", r["dst_id"])
            r["src_model"] = (cmap.get(r["src_id"]) or {}).get("model_key", "")
            r["dst_model"] = (cmap.get(r["dst_id"]) or {}).get("model_key", "")
            out.append(r)
        return out

    def save_rel(self, tenant, payload, user=""):
        rel_key = str(payload.get("rel_key") or "").strip()
        if rel_key not in self.rel_type_map(tenant):
            raise ValueError("未知的关系类型: %s" % rel_key)
        src = payload.get("src_id") or payload.get("src")
        dst = payload.get("dst_id") or payload.get("dst")
        if not src:
            c = self.find_ci(tenant, str(payload.get("src_name") or ""))
            src = (c or {}).get("id")
        if not dst:
            c = self.find_ci(tenant, str(payload.get("dst_name") or ""))
            dst = (c or {}).get("id")
        if not src or not dst:
            raise ValueError("关系的源/目标 CI 不存在，请先创建配置项")
        if src == dst:
            raise ValueError("不允许创建自环关系")
        for r in self.repo.cmdb_list("cmdb_rels", tenant,
                                     {"rel_key": rel_key, "src_id": src, "dst_id": dst},
                                     limit=5):
            return r
        return self.repo.cmdb_save("cmdb_rels", {
            "tenant": tenant, "rel_key": rel_key, "src_id": src, "dst_id": dst,
            "attrs": payload.get("attrs") or {}, "source": "manual",
            "confidence": 1.0, "created_by": user})

    def delete_rel(self, tenant, rid):
        r = self.repo.cmdb_get("cmdb_rels", rid)
        if not r or r["tenant"] != tenant:
            return False
        self.repo.cmdb_delete("cmdb_rels", rid)
        return True

    def save_model(self, tenant, payload, user=""):
        key = str(payload.get("model_key") or "").strip().lower()
        if not re.match(r"^[a-z][a-z0-9_]{1,40}$", key or ""):
            raise ValueError("模型标识需为小写字母开头的英文/数字/下划线组合")
        if not str(payload.get("name") or "").strip():
            raise ValueError("模型名称不能为空")
        exist = next((m for m in self.models(tenant) if m["model_key"] == key), None)
        attrs = payload.get("attrs")
        if isinstance(attrs, str):
            try:
                attrs = json.loads(attrs)
            except (ValueError, TypeError):
                attrs = []
        if not isinstance(attrs, list):
            attrs = (exist or {}).get("attrs") or []
        attrs = [a for a in attrs if isinstance(a, dict) and a.get("key")]
        return self.repo.cmdb_save("cmdb_models", {
            "id": payload.get("id") or (exist or {}).get("id") or _id("mdl", tenant, key),
            "tenant": tenant, "model_key": key, "name": payload["name"].strip(),
            "category": payload.get("category") or "自定义",
            "icon": payload.get("icon") or "🧩",
            "color": payload.get("color") or GREEN,
            "attrs": attrs, "builtin": int((exist or {}).get("builtin") or 0),
            "created_by": user or (exist or {}).get("created_by", "")})

    def delete_model(self, tenant, mid):
        m = self.repo.cmdb_get("cmdb_models", mid)
        if not m or m["tenant"] != tenant:
            return {"ok": False, "error": "模型不存在"}
        if m.get("builtin"):
            return {"ok": False, "error": "内置模型不可删除（可编辑属性与名称）"}
        used = self.repo.cmdb_count("cmdb_cis", tenant, {"model_key": m["model_key"]})
        if used:
            return {"ok": False, "error": "该模型下还有 %d 个配置项，先迁移或删除后再操作" % used}
        self.repo.cmdb_delete("cmdb_models", mid)
        return {"ok": True}

    def save_rel_type(self, tenant, payload, user=""):
        key = str(payload.get("rel_key") or "").strip().lower()
        if not re.match(r"^[a-z][a-z0-9_]{1,40}$", key or ""):
            raise ValueError("关系标识需为小写字母开头的英文/数字/下划线组合")
        if not str(payload.get("name") or "").strip():
            raise ValueError("关系名称不能为空")
        exist = next((r for r in self.rel_types(tenant) if r["rel_key"] == key), None)
        for fld in ("from_models", "to_models"):
            v = payload.get(fld)
            if isinstance(v, str):
                payload[fld] = [x.strip() for x in v.split(",") if x.strip()]
        return self.repo.cmdb_save("cmdb_rel_types", {
            "id": payload.get("id") or (exist or {}).get("id") or _id("rlt", tenant, key),
            "tenant": tenant, "rel_key": key, "name": payload["name"].strip(),
            "from_models": payload.get("from_models") or ["biz_system"],
            "to_models": payload.get("to_models") or ["biz_system"],
            "directed": int(payload.get("directed", 1)),
            "color": payload.get("color") or "#4A90D9",
            "builtin": int((exist or {}).get("builtin") or 0),
            "created_by": user or (exist or {}).get("created_by", "")})

    def delete_rel_type(self, tenant, rid):
        r = self.repo.cmdb_get("cmdb_rel_types", rid)
        if not r or r["tenant"] != tenant:
            return {"ok": False, "error": "关系类型不存在"}
        used = self.repo.cmdb_count("cmdb_rels", tenant, {"rel_key": r["rel_key"]})
        if used:
            return {"ok": False, "error": "该关系类型下还有 %d 条关系实例" % used}
        self.repo.cmdb_delete("cmdb_rel_types", rid)
        return {"ok": True}

    def set_tags(self, tenant, cid, tags, replace=False):
        c = self.ci(tenant, cid)
        if not c:
            return None
        tags = tags if isinstance(tags, dict) else {}
        old_tags = c.get("tags") if isinstance(c.get("tags"), dict) else {}
        cur = {} if replace else dict(old_tags)
        for k, v in (tags or {}).items():
            if str(v).strip():
                cur[str(k).strip()] = str(v).strip()
        manual = list(c.get("manual_tags") or [])
        for k in tags or {}:
            if k and k not in manual:
                manual.append(k)
        return self.repo.cmdb_save("cmdb_cis", {
            "id": cid, "tags": cur, "manual_tags": manual})

    def import_items(self, tenant, payload, user=""):
        """批量人工对接：支持 JSON 数组或 CSV 文本（name,model_key,dept,owner,ip,...）。"""
        items = payload.get("items")
        fmt = "json"
        if not items and payload.get("csv"):
            fmt = "csv"
            lines = [l for l in str(payload["csv"]).splitlines() if l.strip()]
            if not lines:
                raise ValueError("CSV 内容为空")
            head = [x.strip() for x in lines[0].split(",")]
            items = []
            for line in lines[1:]:
                parts = [x.strip() for x in line.split(",")]
                items.append(dict(zip(head, parts + [""] * (len(head) - len(parts)))))
        if not isinstance(items, list):
            raise ValueError("需要 items 数组或 csv 文本")
        ok, fail = 0, []
        for it in items[:500]:
            try:
                attrs = {k: v for k, v in it.items()
                         if k not in ("id", "name", "model_key", "status", "tags", "health")}
                self.save_ci(tenant, {"name": it.get("name"),
                                      "model_key": it.get("model_key") or "biz_system",
                                      "status": it.get("status") or "正常",
                                      "tags": it.get("tags") or {}, "attrs": attrs}, user)
                ok += 1
            except Exception as e:
                fail.append({"name": it.get("name"), "error": str(e)})
        return {"total": len(items), "ok": ok, "failed": fail, "format": fmt}

    def overview(self, tenant):
        cis = self.repo.cmdb_list("cmdb_cis", tenant, limit=20000)
        rels = self.repo.cmdb_list("cmdb_rels", tenant, limit=30000)
        mm = self.model_map(tenant)
        by_model, by_source, by_status = {}, {}, {}
        for c in cis:
            by_model[c["model_key"]] = by_model.get(c["model_key"], 0) + 1
            by_source[c.get("source") or "-"] = by_source.get(c.get("source") or "-", 0) + 1
            by_status[c.get("status") or "-"] = by_status.get(c.get("status") or "-", 0) + 1
        by_rel = {}
        for r in rels:
            by_rel[r["rel_key"]] = by_rel.get(r["rel_key"], 0) + 1
        return {
            "models": len(mm), "rel_types": len(self.rel_types(tenant)),
            "cis": len(cis), "rels": len(rels),
            "by_model": [{"key": k, "name": mm.get(k, {}).get("name", k),
                          "icon": mm.get(k, {}).get("icon", "•"),
                          "color": mm.get(k, {}).get("color", GREEN), "count": v}
                         for k, v in sorted(by_model.items(), key=lambda x: -x[1])],
            "by_rel": [{"key": k, "name": self.rel_type_map(tenant).get(k, {}).get("name", k),
                        "count": v} for k, v in sorted(by_rel.items(), key=lambda x: -x[1])],
            "by_source": by_source, "by_status": by_status,
            "seed": self._seed_stats.get(tenant, {}),
        }

    # =====================================================================
    # 三、拓扑
    # =====================================================================
    def topology(self, tenant, opts=None):
        opts = opts or {}
        mode = opts.get("mode") or "focus"
        all_cis = self.repo.cmdb_list("cmdb_cis", tenant, limit=20000)
        all_rels = self.repo.cmdb_list("cmdb_rels", tenant, limit=40000)
        cmap = {c["id"]: c for c in all_cis}
        mm, rm = self.model_map(tenant), self.rel_type_map(tenant)

        def node(c, layer=0):
            m = mm.get(c["model_key"], {})
            return {"id": c["id"], "name": c["name"], "model_key": c["model_key"],
                    "model_name": m.get("name", c["model_key"]),
                    "icon": m.get("icon", "•"), "color": m.get("color", GREEN),
                    "status": c.get("status") or "正常", "health": c.get("health", 1.0),
                    "tags": c.get("tags") or {}, "attrs": c.get("attrs") or {},
                    "layer": layer, "count": 1}

        if mode == "global":
            # 按模型聚合的分层总览，避免上千节点压垮前端
            groups = {}
            for c in all_cis:
                k = c["model_key"]
                g = groups.setdefault(k, {"ids": set(), "alerts": 0, "bad": 0})
                g["ids"].add(c["id"])
                g["alerts"] += int((c.get("attrs") or {}).get("alerts") or 0)
                if c.get("status") in ("预警", "告警", "离线"):
                    g["bad"] += 1
            nodes = []
            for k, g in groups.items():
                m = mm.get(k, {})
                nodes.append({"id": "agg:" + k, "model_key": k,
                              "name": "%s (%d)" % (m.get("name", k), len(g["ids"])),
                              "model_name": m.get("name", k), "icon": m.get("icon", "•"),
                              "color": m.get("color", GREEN), "count": len(g["ids"]),
                              "bad": g["bad"], "layer": LAYER_OF_MODEL.get(k, 2),
                              "status": "预警" if g["bad"] else "正常"})
            id2model = {cid: c["model_key"] for cid, c in cmap.items()}
            agg = {}
            for r in all_rels:
                a, b = id2model.get(r["src_id"]), id2model.get(r["dst_id"])
                if not a or not b:
                    continue
                key = (a, b, r["rel_key"])
                agg[key] = agg.get(key, 0) + 1
            edges = [{"id": "e%d" % i, "src": "agg:" + a, "dst": "agg:" + b,
                      "rel_key": rk, "rel_name": rm.get(rk, {}).get("name", rk),
                      "color": rm.get(rk, {}).get("color", GREEN), "count": cnt}
                     for i, ((a, b, rk), cnt) in enumerate(sorted(agg.items()))]
            return {"mode": mode, "nodes": nodes, "edges": edges,
                    "stats": {"nodes": len(nodes), "edges": len(edges),
                              "cis": len(all_cis), "rels": len(all_rels)}}

        # focus / dept：BFS 子图
        depth = max(1, min(3, int(opts.get("depth") or 1)))
        dept = opts.get("dept") or ""
        target = opts.get("ci") or ""
        seeds = []
        if dept:
            seeds = [c["id"] for c in all_cis
                     if (c.get("attrs") or {}).get("dept") == dept
                     and c["model_key"] == "biz_system"]
        if not seeds:
            c = cmap.get(target) or self.find_ci(tenant, target, "biz_system")
            if not c:
                biz = [x for x in all_cis if x["model_key"] == "biz_system"]
                c = biz[0] if biz else (all_cis[0] if all_cis else None)
            seeds = [c["id"]] if c else []
        model_filter = opts.get("model") or ""
        adj = {}
        for r in all_rels:
            adj.setdefault(r["src_id"], []).append((r["dst_id"], r))
            adj.setdefault(r["dst_id"], []).append((r["src_id"], r))
        keep, layers, edge_map = set(), {}, {}
        frontier = set(seeds)
        for cid in seeds:
            layers[cid] = 0
        keep.update(seeds)
        for d in range(depth):
            nxt = set()
            for cid in frontier:
                for nb, r in adj.get(cid, [])[:40]:
                    edge_map[r["id"]] = r
                    if nb not in keep:
                        nxt.add(nb)
                        layers[nb] = d + 1
            keep |= nxt
            frontier = nxt
        # 补内部边
        for r in all_rels:
            if r["src_id"] in keep and r["dst_id"] in keep and len(edge_map) < 1200:
                edge_map[r["id"]] = r
        nodes = [node(cmap[cid], layers.get(cid, depth))
                 for cid in keep if cid in cmap and
                 (not model_filter or cmap[cid]["model_key"] == model_filter)]
        visible = {x["id"] for x in nodes}
        edges = []
        for r in edge_map.values():
            if r["src_id"] in visible and r["dst_id"] in visible:
                rt = rm.get(r["rel_key"], {})
                edges.append({"id": r["id"], "src": r["src_id"], "dst": r["dst_id"],
                              "rel_key": r["rel_key"], "rel_name": rt.get("name", r["rel_key"]),
                              "color": rt.get("color", GREEN), "count": 1,
                              "source": r.get("source")})
        return {"mode": mode, "focus": [cmap[s]["name"] for s in seeds if s in cmap][:5],
                "depth": depth, "nodes": nodes, "edges": edges,
                "stats": {"nodes": len(nodes), "edges": len(edges),
                          "cis": len(all_cis), "rels": len(all_rels)},
                "systems": [{"id": c["id"], "name": c["name"]}
                            for c in all_cis if c["model_key"] == "biz_system"][:300]}

    # =====================================================================
    # 四、自动发现
    # =====================================================================
    def discovery_rules(self):
        return DISCOVERY_RULES

    def run_discovery(self, tenant, rules=None, user="", kind="auto"):
        rules = rules or [r["key"] for r in DISCOVERY_RULES]
        rules = [r for r in rules if r in {x["key"] for x in DISCOVERY_RULES}]
        all_cis = self.repo.cmdb_list("cmdb_cis", tenant, limit=20000)
        biz_by_name = {c["name"]: c for c in all_cis if c["model_key"] == "biz_system"}
        rels = self.repo.cmdb_list("cmdb_rels", tenant, limit=40000)
        rel_pairs = {(r["rel_key"], r["src_id"], r["dst_id"]) for r in rels}
        connected = {x for r in rels for x in (r["src_id"], r["dst_id"])}
        ss = self.store.systems(tenant)
        candidates, skipped = [], []
        seq = [0]

        def cand(action, rule, reason, confidence, evidence="", **kw):
            seq[0] += 1
            candidates.append({"id": "cand-%d-%d" % (int(_now() * 1000), seq[0]),
                               "action": action, "rule": rule, "reason": reason,
                               "confidence": confidence, "evidence": evidence,
                               "state": "pending", **kw})

        if "system_inventory" in rules:
            for s in ss:
                d = s.to_dict()
                c = biz_by_name.get(s.name)
                if not c:
                    cand("add_ci", "system_inventory", "纳管系统清单中存在、CMDB 未登记",
                         0.98, "DataStore.systems(%s)" % tenant,
                         model_key="biz_system", name=s.name,
                         attrs={"sys_code": "AUTO-%s" % _id("", tenant, s.name)[1:9],
                                "dept": s.dept, "owner": s.owner, "metrics": s.metrics,
                                "alerts": s.alerts, "env": "生产"},
                         status=s.status, health=s.health, dept=s.dept)
                else:
                    diff = {}
                    attrs = c.get("attrs") or {}
                    for k, v in (("dept", s.dept), ("owner", s.owner),
                                 ("metrics", s.metrics), ("alerts", s.alerts)):
                        if str(attrs.get(k, "")) != str(v):
                            diff[k] = v
                    if diff or c.get("status") != s.status:
                        cand("update_ci", "system_inventory",
                             "属性漂移: " + ",".join(sorted(diff)) if diff else "状态变化",
                             0.95, "DataStore vs CMDB attrs", ci_id=c["id"],
                             name=s.name, attrs=diff, status=s.status, health=s.health)

        if "collector_target" in rules:
            try:
                tasks = self.repo.list_collect_tasks(tenant)
            except Exception:
                tasks = []
            for t in tasks:
                target = str(t.get("target") or "")
                ips = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", target)
                sysn = t.get("sys_name") or ""
                label = ips[0] if ips else (target or str(t.get("source") or "采集代理"))
                cname = "采集节点-" + label
                if not self.find_ci(tenant, cname, "host"):
                    cand("add_ci", "collector_target", "采集任务 %s 的目标地址" % t.get("name"),
                         0.86, "collect_tasks.target=%s" % target[:80],
                         model_key="host", name=cname,
                         attrs={"ip": label, "os": "采集代理", "source": t.get("source")},
                         link_sys=sysn)
                if sysn and sysn in biz_by_name:
                    cand("add_rel", "collector_target", "系统与其采集节点的依赖关系",
                         0.8, "collect_tasks.name=%s" % t.get("name"),
                         rel_key="depends_on", src_name=sysn, dst_name=cname)

        if "ch_metrics" in rules:
            try:
                ch = DF._ClickHouseClient(host="127.0.0.1", port=8123, user="default",
                                          password="", database="ops", timeout=3)
                sql = ("SELECT DISTINCT system FROM ops.metrics WHERE tenant='%s' "
                       "ORDER BY system LIMIT 200" % tenant.replace("'", "\\'"))
                rows = ch.query(sql).result_rows
                found = 0
                for row in rows:
                    name = str(row[0]).strip()
                    if name and name not in biz_by_name and name not in {s.name for s in ss}:
                        cand("add_ci", "ch_metrics", "指标流中出现但未纳管的系统",
                             0.9, "ops.metrics DISTINCT system",
                             model_key="biz_system", name=name,
                             attrs={"env": "生产", "owner": "待认领"})
                        found += 1
                if not found:
                    skipped.append({"rule": "ch_metrics", "reason": "无未纳管系统"})
            except Exception as e:
                skipped.append({"rule": "ch_metrics", "reason": "ClickHouse 不可用: %s" % str(e)[:100]})

        if "dependency_infer" in rules:
            by_name = biz_by_name
            pairs = [("统一门户", "用户中心"), ("统一门户", "认证网关"),
                     ("统一门户", "权限中心"), ("工作流引擎", "消息中心"),
                     ("数据服务总线", "数据集成平台"), ("指标管理平台", "实时计算引擎"),
                     ("湖仓一体平台", "离线数仓"), ("渠道服务系统", "订单履约系统"),
                     ("监控平台", "日志平台"), ("API网关", "注册中心")]
            for a, b in pairs:
                if a not in by_name or b not in by_name:
                    continue
                if ("calls", by_name[a]["id"], by_name[b]["id"]) in rel_pairs:
                    continue
                cand("add_rel", "dependency_infer", "语义推断的调用链：%s → %s" % (a, b),
                     0.66, "运维语义规则", rel_key="calls", src_name=a, dst_name=b)

        if "orphan_check" in rules:
            for c in all_cis:
                if c["id"] in connected or c["model_key"] == "department":
                    continue
                dept = (c.get("attrs") or {}).get("dept")
                if c["model_key"] == "biz_system" and dept:
                    d = self.find_ci(tenant, dept, "department")
                    if d and ("belongs_to", c["id"], d["id"]) not in rel_pairs:
                        cand("add_rel", "orphan_check", "孤立配置项，建议补齐部门归属",
                             0.99, "CMDB 关系表无关联边",
                             rel_key="belongs_to", src_name=c["name"], dst_name=dept)
                else:
                    cand("quality", "orphan_check", "孤立配置项，需人工确认归属",
                         0.5, "CMDB 关系表无关联边", name=c["name"], ci_id=c["id"])

        batch = self.repo.cmdb_save("cmdb_discoveries", {
            "tenant": tenant, "kind": kind, "rules": rules, "status": "pending",
            "candidate_count": len(candidates), "applied_count": 0,
            "detail": {"candidates": candidates, "skipped": skipped,
                       "summary": {"scanned_cis": len(all_cis), "scanned_rels": len(rels),
                                   "systems": len(ss)}},
            "created_by": user, "created": _now()})
        return self._batch_view(batch)

    def batches(self, tenant, limit=30):
        out = []
        for b in self.repo.cmdb_list("cmdb_discoveries", tenant, limit=limit):
            out.append({"id": b["id"], "kind": b.get("kind"), "status": b.get("status"),
                        "rules": b.get("rules") or [],
                        "candidate_count": b.get("candidate_count", 0),
                        "applied_count": b.get("applied_count", 0),
                        "created": b.get("created"), "created_by": b.get("created_by"),
                        "applied_at": b.get("applied_at")})
        return out

    def batch(self, tenant, bid):
        b = self.repo.cmdb_get("cmdb_discoveries", bid)
        if not b or b["tenant"] != tenant:
            return None
        return self._batch_view(b)

    def _batch_view(self, b):
        d = b.get("detail") or {}
        if isinstance(d, str):
            try:
                d = json.loads(d)
            except (ValueError, TypeError):
                d = {}
        cands = d.get("candidates") or []
        return {"id": b["id"], "kind": b.get("kind"), "status": b.get("status"),
                "rules": b.get("rules") or [], "created": b.get("created"),
                "created_by": b.get("created_by"), "applied_at": b.get("applied_at"),
                "candidates": cands, "skipped": d.get("skipped") or [],
                "summary": d.get("summary") or {},
                "counts": {"total": len(cands),
                           "pending": sum(1 for x in cands if x.get("state") == "pending"),
                           "applied": sum(1 for x in cands if x.get("state") == "applied"),
                           "ignored": sum(1 for x in cands if x.get("state") == "ignored")}}

    def apply_discovery(self, tenant, bid, candidate_ids=None, user=""):
        b = self.repo.cmdb_get("cmdb_discoveries", bid)
        if not b or b["tenant"] != tenant:
            return {"ok": False, "error": "发现批次不存在"}
        detail = b.get("detail") or {}
        if isinstance(detail, str):
            detail = json.loads(detail)
        cands = detail.get("candidates") or []
        want = set(candidate_ids or [])
        ok, fail = 0, []
        for c in cands:
            if c.get("state") != "pending":
                continue
            if want and c["id"] not in want:
                continue
            try:
                self._apply_candidate(tenant, c, user)
                c["state"] = "applied"
                ok += 1
            except Exception as e:
                c["state"] = "failed"
                c["error"] = str(e)[:120]
                fail.append({"id": c["id"], "error": str(e)[:120]})
        detail["candidates"] = cands
        states = [x.get("state") for x in cands]
        status = ("applied" if "pending" not in states else "partial")
        self.repo.cmdb_save("cmdb_discoveries", {
            "id": bid, "status": status, "detail": detail,
            "applied_count": sum(1 for x in cands if x.get("state") == "applied"),
            "applied_at": _now()})
        return {"ok": True, "applied": ok, "failed": fail, "batch": self._batch_view(
            self.repo.cmdb_get("cmdb_discoveries", bid))}

    def ignore_discovery(self, tenant, bid, candidate_ids=None):
        b = self.repo.cmdb_get("cmdb_discoveries", bid)
        if not b or b["tenant"] != tenant:
            return {"ok": False, "error": "发现批次不存在"}
        detail = b.get("detail") or {}
        if isinstance(detail, str):
            detail = json.loads(detail)
        want = set(candidate_ids or [])
        n = 0
        for c in detail.get("candidates") or []:
            if c.get("state") == "pending" and (not want or c["id"] in want):
                c["state"] = "ignored"
                n += 1
        self.repo.cmdb_save("cmdb_discoveries", {"id": bid, "detail": detail})
        return {"ok": True, "ignored": n}

    def _apply_candidate(self, tenant, c, user=""):
        action = c.get("action")
        if action == "quality":
            return  # 数据质量提示仅记录，不自动改模型
        if action in ("add_ci", "update_ci"):
            row = self.save_ci(tenant, {
                "id": c.get("ci_id"), "model_key": c.get("model_key") or "biz_system",
                "name": c.get("name"), "attrs": c.get("attrs") or {},
                "status": c.get("status") or "正常", "health": c.get("health", 1.0)}, user)
            # 新建的 CI 标记发现来源；已存在的 CI 只补置信度，保留原始创建来源（seed/manual）
            mark = {"id": row["id"], "confidence": c.get("confidence", 0.8),
                    "discovered_by": c.get("rule", "")}
            if action == "add_ci":
                mark["source"] = "discovery"
            self.repo.cmdb_save("cmdb_cis", mark)
            # 补部门归属 / 采集节点依赖
            dept = c.get("dept")
            if action == "add_ci" and dept:
                d = self.find_ci(tenant, dept, "department")
                if d:
                    self.save_rel(tenant, {"rel_key": "belongs_to",
                                          "src_id": row["id"], "dst_id": d["id"]}, user)
            link = c.get("link_sys")
            if action == "add_ci" and link:
                s = self.find_ci(tenant, link, "biz_system")
                if s:
                    self.save_rel(tenant, {"rel_key": "depends_on",
                                          "src_id": s["id"], "dst_id": row["id"]}, user)
        elif action == "add_rel":
            self.save_rel(tenant, {"rel_key": c.get("rel_key"),
                                  "src_name": c.get("src_name"),
                                  "dst_name": c.get("dst_name"),
                                  "attrs": {"from": c.get("rule")}}, user)
        else:
            raise ValueError("未知候选动作: %s" % action)

    def auto_discover_tick(self):
        """后台定时触发（配置中心开关 + 间隔控制）。"""
        if not self.repo:
            return None
        try:
            on = (self.repo.get_config("cmdb_auto_discovery") or {}).get("value", "0")
            interval = float((self.repo.get_config("cmdb_discovery_interval") or {})
                             .get("value", "600") or 600)
        except Exception:
            return None
        if str(on) != "1" or time.time() - self._last_auto_ts < interval:
            return None
        self._last_auto_ts = time.time()
        out = []
        for tenant in self.store.tenant_systems:
            try:
                b = self.run_discovery(tenant, user="scheduler", kind="scheduled")
                self.apply_discovery(tenant, b["id"], user="scheduler")
                out.append({"tenant": tenant, "batch": b["id"],
                            "candidates": b["counts"]["total"]})
            except Exception as e:
                logger.warning("CMDB 自动发现失败 %s: %s", tenant, e)
        return out

    # =====================================================================
    # 五、大模型智能治理
    # =====================================================================
    def ai_config(self, tenant):
        cfg = self.llm.config()
        return {"config": cfg, "available": self.llm.available(),
                "engine": "llm" if self.llm.available() else "rules",
                "dims": TAG_DIMS,
                "catalog": {"models": [m["model_key"] for m in self.models(tenant)],
                            "rel_types": [r["rel_key"] for r in self.rel_types(tenant)]}}

    def ai_jobs(self, tenant, limit=30):
        return self.repo.cmdb_list("cmdb_ai_jobs", tenant, limit=limit)

    def _job(self, tenant, job_type, engine, model, status, total, success,
             elapsed, detail, user):
        return self.repo.cmdb_save("cmdb_ai_jobs", {
            "tenant": tenant, "job_type": job_type, "engine": engine,
            "model": model, "status": status, "total": int(total),
            "success": int(success), "elapsed": round(elapsed, 3),
            "detail": detail, "created_by": user, "finished": _now()})

    def ai_discover(self, tenant, text, user="", apply=False):
        t0 = _now()
        text = (text or "").strip()
        if len(text) < 8:
            raise ValueError("请提供至少 8 个字的运维描述文本")
        catalog = {"models": [m["model_key"] for m in self.models(tenant)],
                   "rel_types": [r["rel_key"] for r in self.rel_types(tenant)]}
        engine, model, note = "rules", "local-semantic", ""
        parsed = None
        if self.llm.available():
            system = ("你是资深 CMDB 配置管理专家。从用户给的智能运维文本中抽取配置项与关系。"
                      "只输出 JSON 对象，不要任何解释。格式："
                      '{"cis":[{"model_key":"biz_system","name":"名称","attrs":{"ip":""},'
                      '"evidence":"原文片段","confidence":0.8}],'
                      '"rels":[{"rel_key":"depends_on","src_name":"A","dst_name":"B",'
                      '"evidence":"原文片段","confidence":0.8}]}。'
                      "model_key 只能取：%s；rel_key 只能取：%s；名称保持中文原文、不要臆造。"
                      % (",".join(catalog["models"]), ",".join(catalog["rel_types"])))
            try:
                parsed, meta = self.llm.chat_json(system, text[:6000])
                engine, model = "llm", meta.get("model", "")
            except LLMError as e:
                note = "大模型不可用，已降级本地语义规则：%s" % str(e)[:100]
        if parsed is None:
            parsed = self.reasoner.extract(text, catalog)
            if not note:
                note = parsed.get("note", "")
        cands = self._ai_candidates(tenant, parsed, catalog)
        # 复用发现批次的采纳链路
        batch = self.repo.cmdb_save("cmdb_discoveries", {
            "tenant": tenant, "kind": "ai", "rules": ["llm_extract"],
            "status": "pending", "candidate_count": len(cands), "applied_count": 0,
            "detail": {"candidates": cands, "skipped": [],
                       "summary": {"engine": engine, "model": model,
                                   "text_chars": len(text), "note": note}},
            "created_by": user})
        applied = None
        if apply and cands:
            applied = self.apply_discovery(tenant, batch["id"], user=user)
        job = self._job(tenant, "discover", engine, model, "done", len(cands),
                        len([c for c in cands if c["action"] != "duplicate"]),
                        _now() - t0, {"batch_id": batch["id"], "note": note,
                                      "text_preview": text[:160]}, user)
        return {"engine": engine, "model": model, "note": note,
                "batch_id": batch["id"], "candidates": cands,
                "counts": {"cis": len([c for c in cands if c["action"] == "add_ci"]),
                           "rels": len([c for c in cands if c["action"] == "add_rel"]),
                           "duplicate": len([c for c in cands if c["action"] == "duplicate"])},
                "applied": applied, "job_id": job["id"]}

    def _ai_candidates(self, tenant, parsed, catalog, prefix="ai"):
        """把大模型/规则输出规范化为发现候选，并做白名单校验、去重、字段裁剪。"""
        models = set(catalog["models"])
        rels = set(catalog["rel_types"])
        out, seq = [], [0]

        def add(**kw):
            seq[0] += 1
            out.append({"id": "%s-%d-%d" % (prefix, int(_now() * 1000), seq[0]),
                        "rule": kw.pop("rule", "llm_extract"), "state": "pending", **kw})

        for x in (parsed.get("cis") or [])[:60]:
            if not isinstance(x, dict):
                continue
            name = str(x.get("name") or "").strip()[:80]
            mk = str(x.get("model_key") or "biz_system")
            if len(name) < 2:
                continue
            if mk not in models:
                mk = "biz_system"
            attrs = x.get("attrs") if isinstance(x.get("attrs"), dict) else {}
            attrs = {k: str(v)[:120] for k, v in list(attrs.items())[:12]}
            ev = str(x.get("evidence") or "")[:160]
            conf = _conf(x.get("confidence"), 0.75)
            if self.find_ci(tenant, name, mk):
                add(action="duplicate", reason="已存在，无需重复纳管",
                    confidence=conf, evidence=ev, name=name, model_key=mk)
            else:
                add(action="add_ci", reason="智能解析发现的新配置项",
                    confidence=conf, evidence=ev, name=name, model_key=mk,
                    attrs=attrs)
        for x in (parsed.get("rels") or [])[:80]:
            if not isinstance(x, dict):
                continue
            rk = str(x.get("rel_key") or "depends_on")
            if rk not in rels:
                rk = "depends_on"
            a = str(x.get("src_name") or "").strip()[:80]
            b = str(x.get("dst_name") or "").strip()[:80]
            if len(a) < 2 or len(b) < 2 or a == b:
                continue
            add(action="add_rel", reason="智能解析发现的关系",
                confidence=_conf(x.get("confidence"), 0.7),
                evidence=str(x.get("evidence") or "")[:160],
                rel_key=rk, src_name=a, dst_name=b)
        return out

    def ai_tags(self, tenant, scope="all", dims=None, apply=False, user="", limit=200):
        t0 = _now()
        dims = [d for d in (dims or TAG_DIMS) if d in TAG_DIMS] or TAG_DIMS
        cis = self.cis(tenant)
        if scope and scope != "all":
            if scope.startswith("model:"):
                cis = [c for c in cis if c["model_key"] == scope[6:]]
            elif scope.startswith("q:"):
                cis = [c for c in cis if scope[2:].lower() in c["name"].lower()]
            elif scope.startswith("id:"):
                cis = [c for c in cis if c["id"] == scope[3:]]
        if not apply:
            cis = cis[:limit]
        engine, model, note = "rules", "local-semantic", ""
        result = None
        if self.llm.available():
            brief = [{"id": c["id"], "name": c["name"],
                      "model": c["model_key"],
                      "dept": (c.get("attrs") or {}).get("dept", ""),
                      "alerts": (c.get("attrs") or {}).get("alerts", 0)} for c in cis[:40]]
            system = ("你是智能运维 CMDB 数据治理专家。为给出的配置项打标签，只输出 JSON："
                      '{"items":[{"id":"...","tags":{"业务域":"...","技术栈":"..."}}]}。'
                      "可用维度：%s。业务域取值限：交易与履约/数据域/管理支撑域/基础技术域/"
                      "企业职能域/金融与电商域；重要等级限：核心/重要/一般；"
                      "环境限：生产/非生产；合规等级限：等保二级/等保三级。"
                      "不要输出解释，id 必须来自输入。" % ",".join(dims))
            try:
                result, meta = self.llm.chat_json(system, json.dumps(brief, ensure_ascii=False))
                engine, model = "llm", meta.get("model", "")
            except LLMError as e:
                note = "大模型不可用，已降级本地语义规则：%s" % str(e)[:100]
        if result is None:
            result = self.reasoner.suggest_tags(cis, dims)
            if not note:
                note = result.get("note", "")
        items = []
        valid = {c["id"]: c for c in cis}
        for it in (result.get("items") or []):
            if not isinstance(it, dict):
                continue
            cid = it.get("id")
            if cid not in valid:
                continue
            tags = {str(k): str(v)[:60] for k, v in (it.get("tags") or {}).items()
                    if k in dims and str(v).strip()}
            if tags:
                items.append({"id": cid, "name": valid[cid]["name"],
                              "tags": tags, "old_tags": valid[cid].get("tags") or {}})
        applied = 0
        if apply:
            for it in items:
                c = valid[it["id"]]
                manual = set(c.get("manual_tags") or [])
                merged = {k: v for k, v in it["tags"].items() if k not in manual}
                if merged:
                    self.repo.cmdb_save("cmdb_cis", {
                        "id": c["id"],
                        "tags": {**(c.get("tags") or {}), **merged}})
                    applied += 1
        job = self._job(tenant, "tags", engine, model, "done", len(cis), applied or len(items),
                        _now() - t0, {"scope": scope, "dims": dims, "apply": bool(apply),
                                      "note": note, "sample": items[:8]}, user)
        return {"engine": engine, "model": model, "note": note, "dims": dims,
                "scope": scope, "scanned": len(cis), "suggested": len(items),
                "applied": applied, "items": items[:100], "job_id": job["id"]}

    # =====================================================================
    # 六、HTTP API 分派（由 api.py 包装为 JSON 响应）
    # =====================================================================
    WRITE_PATHS = {"/api/cmdb/model", "/api/cmdb/model/delete",
                   "/api/cmdb/rel_type", "/api/cmdb/rel_type/delete",
                   "/api/cmdb/ci", "/api/cmdb/ci/delete", "/api/cmdb/ci/tags",
                   "/api/cmdb/rel", "/api/cmdb/rel/delete", "/api/cmdb/import",
                   "/api/cmdb/discovery/run", "/api/cmdb/discovery/apply",
                   "/api/cmdb/discovery/ignore", "/api/cmdb/ai/config",
                   "/api/cmdb/ai/discover", "/api/cmdb/ai/tags",
                   "/api/cmdb/seed"}

    def api_get(self, path, qs, session):
        tenant, user = session["tenant"], session["user"]

        def q(k, default=""):
            v = qs.get(k)
            return (v[0] if isinstance(v, list) and v else v) or default

        if path == "/api/cmdb/overview":
            return 200, {"overview": self.overview(tenant)}
        if path == "/api/cmdb/models":
            return 200, {"models": self.models(tenant),
                         "rel_types": self.rel_types(tenant)}
        if path == "/api/cmdb/cis":
            return 200, {"cis": self.cis(
                tenant, q("model"), q("q"), q("status"), q("source"),
                int(q("limit", "5000") or 5000)),
                "models": self.models(tenant)}
        if path == "/api/cmdb/ci":
            c = self.ci(tenant, q("id"))
            if not c:
                return 404, {"error": "配置项不存在"}
            c["relations"] = self.rels(tenant, ci_id=c["id"])
            return 200, {"ci": c}
        if path == "/api/cmdb/rels":
            return 200, {"rels": self.rels(tenant, q("rel_key"), q("ci")),
                         "rel_types": self.rel_types(tenant)}
        if path == "/api/cmdb/topology":
            opts = {"mode": q("mode", "focus"), "ci": q("ci"), "depth": q("depth", "1"),
                    "dept": q("dept"), "model": q("model")}
            return 200, {"topology": self.topology(tenant, opts),
                         "departments": D.DEPARTMENTS}
        if path == "/api/cmdb/discovery/rules":
            return 200, {"rules": self.discovery_rules(),
                         "batches": self.batches(tenant)}
        if path == "/api/cmdb/discovery/batch":
            b = self.batch(tenant, q("id"))
            return (200, {"batch": b}) if b else (404, {"error": "批次不存在"})
        if path == "/api/cmdb/ai/config":
            return 200, self.ai_config(tenant)
        if path == "/api/cmdb/ai/jobs":
            return 200, {"jobs": self.ai_jobs(tenant)}
        if path == "/api/cmdb/export":
            typ = q("type", "all")
            out = {"tenant": tenant, "exported": _now()}
            if typ in ("cis", "all"):
                out["models"] = self.models(tenant)
                out["cis"] = self.cis(tenant)
            if typ in ("rels", "all"):
                out["rel_types"] = self.rel_types(tenant)
                out["rels"] = self.rels(tenant)
            return 200, out
        return 404, {"error": "not found"}

    def api_post(self, path, p, session):
        tenant, user = session["tenant"], session["user"]
        if path == "/api/cmdb/model":
            return 200, {"ok": True, "model": self.save_model(tenant, p, user)}
        if path == "/api/cmdb/model/delete":
            return 200, self.delete_model(tenant, p.get("id"))
        if path == "/api/cmdb/rel_type":
            return 200, {"ok": True, "rel_type": self.save_rel_type(tenant, p, user)}
        if path == "/api/cmdb/rel_type/delete":
            r = self.repo.cmdb_get("cmdb_rel_types", p.get("id"))
            if not r or r["tenant"] != tenant:
                return 404, {"error": "关系类型不存在"}
            used = self.repo.cmdb_count("cmdb_rels", tenant, {"rel_key": r["rel_key"]})
            if used:
                return 400, {"error": "仍有 %d 条关系实例" % used}
            self.repo.cmdb_delete("cmdb_rel_types", p.get("id"))
            return 200, {"ok": True}
        if path in ("/api/cmdb/ci", "/api/cmdb/ci/tags"):
            if path.endswith("/tags"):
                tags = p.get("tags") or {}
                if p.get("tag_key"):
                    tags = {str(p["tag_key"]): str(p.get("tag_value") or "")}
                if isinstance(tags, str):
                    try:
                        tags = json.loads(tags)
                    except (ValueError, TypeError):
                        tags = {}
                c = self.set_tags(tenant, p.get("id"), tags,
                                  bool(p.get("replace")))
                return (200, {"ok": True, "ci": c}) if c else (404, {"error": "配置项不存在"})
            return 200, {"ok": True, "ci": self.save_ci(tenant, p, user)}
        if path == "/api/cmdb/ci/delete":
            return (200, {"ok": True}) if self.delete_ci(tenant, p.get("id")) \
                else (404, {"error": "配置项不存在"})
        if path == "/api/cmdb/rel":
            return 200, {"ok": True, "rel": self.save_rel(tenant, p, user)}
        if path == "/api/cmdb/rel/delete":
            return (200, {"ok": True}) if self.delete_rel(tenant, p.get("id")) \
                else (404, {"error": "关系不存在"})
        if path == "/api/cmdb/import":
            return 200, self.import_items(tenant, p, user)
        if path == "/api/cmdb/discovery/run":
            rules = p.get("rules")
            if isinstance(rules, str):
                rules = [rules]
            return 200, {"ok": True,
                         "batch": self.run_discovery(tenant, rules, user)}
        if path == "/api/cmdb/discovery/apply":
            return 200, self.apply_discovery(tenant, p.get("batch_id") or p.get("id"),
                                             p.get("candidate_ids"), user)
        if path == "/api/cmdb/discovery/ignore":
            return 200, self.ignore_discovery(tenant, p.get("batch_id") or p.get("id"),
                                              p.get("candidate_ids"))
        if path == "/api/cmdb/ai/config":
            return 200, {"ok": True, "config": self.llm.save_config(p),
                         "available": self.llm.available()}
        if path == "/api/cmdb/ai/discover":
            return 200, self.ai_discover(tenant, p.get("text"), user,
                                         bool(p.get("apply")))
        if path == "/api/cmdb/ai/tags":
            return 200, self.ai_tags(tenant, p.get("scope") or "all",
                                     p.get("dims"), bool(p.get("apply")), user)
        if path == "/api/cmdb/seed":
            stat = self.bootstrap([tenant])
            return 200, {"ok": True, "seed": stat}
        return 404, {"error": "not found"}


def _conf(v, default):
    try:
        f = float(v)
        return round(max(0.0, min(1.0, f)), 2)
    except (TypeError, ValueError):
        return default
