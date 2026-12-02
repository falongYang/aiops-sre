# -*- coding: utf-8 -*-
"""统一数据底座：确定性随机 + 系统状态(sysState) + 多租户数据生成。

所有演示数据均由种子化 RNG 生成，保证服务重启后数据一致，便于演示与验收。
核心数据口径（与智能运维监控项目一致）：
  - 5 个部门
  - 总部(hq) 65 套系统，省分(prov-a) 15 套，外部生态(ext-b) 8 套
  - 总部累计接入指标 6,157 个
  - 告警 TOP10、各部门健康度等由 sysState 派生
"""
import hashlib
import struct
import math


class RNG:
    """xorshift64 种子化确定性随机数发生器。"""

    def __init__(self, seed: str):
        h = hashlib.sha256(seed.encode("utf-8")).digest()
        self.s = struct.unpack("<Q", h[:8])[0]

    def _next(self) -> int:
        x = self.s
        x ^= (x << 13) & 0xFFFFFFFFFFFFFFFF
        x ^= x >> 7
        x ^= (x << 17) & 0xFFFFFFFFFFFFFFFF
        self.s = x & 0xFFFFFFFFFFFFFFFF
        return self.s

    def intn(self, n: int) -> int:
        if n <= 0:
            return 0
        return self._next() % n

    def flt(self) -> float:
        return self._next() / 0xFFFFFFFFFFFFFFFF

    def range(self, lo: int, hi: int) -> int:
        if hi <= lo:
            return lo
        return lo + self.intn(hi - lo + 1)

    def pick(self, arr):
        return arr[self.intn(len(arr))]


# 部门定义
DEPARTMENTS = ["应用平台部", "数据平台部", "运营管理部", "基础平台部", "综合支撑部"]

# 各部门系统名称池（用于生成真实感系统名）
SYSTEM_POOL = {
    "应用平台部": [
        "渠道服务系统", "履约业务系统", "资讯发行系统", "积分商城", "业务通",
        "物流调度平台", "跨境业务系统", "电子商务平台", "综合商城", "资金清算系统",
        "服务网点", "票务系统", "营销活动系统", "主题门店", "商品预订系统",
        "农村电商", "政务服务系统", "跨境电商平台",
    ],
    "数据平台部": [
        "数据集成平台", "实时计算引擎", "离线数仓", "数据治理平台", "指标管理平台",
        "数据服务总线", "湖仓一体平台", "元数据管理", "数据质量中心", "主数据管理",
        "数据资产目录", "标签平台", "数据脱敏网关", "数据血缘平台",
    ],
    "运营管理部": [
        "统一门户", "用户中心", "权限中心", "认证网关", "工作流引擎",
        "消息中心", "待办中心", "组织机构管理", "审计中心", "配置中心",
        "日志平台", "监控平台", "单点登录", "应用商店",
    ],
    "基础平台部": [
        "容器平台", "微服务框架", "注册中心", "配置中心", "API网关",
        "对象存储", "消息队列", "缓存集群", "数据库中间件", "负载均衡",
        "域名解析", "堡垒机", "证书管理", "链路追踪",
    ],
    "综合支撑部": [
        "OA办公", "ERP系统", "人力资源", "财务管理", "档案管理",
        "知识库", "统一通信", "视频会议", "邮件系统", "印章管理",
        "合同管理", "项目管理",
    ],
}

STATUS_POOL = ["正常", "正常", "正常", "预警", "告警", "离线"]
LEVEL_POOL = ["紧急", "严重", "一般", "提示"]
HANDLE_POOL = ["待处理", "处理中", "已恢复", "已关闭"]


class SysState:
    """单套系统的统一状态模型，作为跨模块数据底座。"""

    def __init__(self, name, dept, alerts, metrics, health, status, owner):
        self.name = name
        self.dept = dept
        self.alerts = alerts
        self.metrics = metrics
        self.health = health
        self.status = status
        self.owner = owner

    def to_dict(self):
        return {
            "name": self.name, "dept": self.dept, "alerts": self.alerts,
            "metrics": self.metrics, "health": round(self.health, 4),
            "status": self.status, "owner": self.owner,
        }


def build_systems(rng: RNG, n: int, total_metrics=None):
    """生成 n 套系统；若指定 total_metrics 则最后一系统补齐使总部累计指标精确达标。"""
    systems = []
    counters = {d: 0 for d in DEPARTMENTS}
    pool_sizes = {d: len(SYSTEM_POOL[d]) for d in DEPARTMENTS}
    for i in range(n):
        dept = DEPARTMENTS[rng.intn(len(DEPARTMENTS))]
        idx = counters[dept]
        counters[dept] += 1
        pool = SYSTEM_POOL[dept]
        if idx < pool_sizes[dept]:
            name = pool[idx]
        else:
            name = f"{dept}-补充系统{idx - pool_sizes[dept] + 1}"
        alerts = rng.range(0, 180)
        metrics = rng.range(20, 150)
        roll = rng.flt()
        if roll < 0.55:
            status = "正常"
        elif roll < 0.75:
            status = "预警"
        elif roll < 0.92:
            status = "告警"
        else:
            status = "离线"
        health = round(max(0.55, min(0.999, 1.0 - alerts / 260.0 - rng.flt() * 0.05)), 4)
        owner = f"{dept[:2]}运维组"
        systems.append(SysState(name, dept, alerts, metrics, health, status, owner))
    if total_metrics is not None:
        part = sum(s.metrics for s in systems[:-1]) if n > 1 else 0
        last = max(20, total_metrics - part)
        systems[-1].metrics = last
        # 微调保证精确累计
        diff = total_metrics - sum(s.metrics for s in systems)
        systems[-1].metrics = max(20, systems[-1].metrics + diff)
    return systems


# 租户定义：id -> (名称, 系统数, 累计指标)
TENANTS = {
    "hq": {"name": "智能运维总部", "n": 65, "total_metrics": 6157},
    "prov-a": {"name": "某省分公司", "n": 15, "total_metrics": None},
    "ext-b": {"name": "外部生态伙伴B", "n": 8, "total_metrics": None},
}


class DataStore:
    """内存数据底座，按租户持有 sysState。"""

    def __init__(self):
        self.tenant_systems = {}
        for tid, cfg in TENANTS.items():
            rng = RNG("sysstate-" + tid)
            self.tenant_systems[tid] = build_systems(rng, cfg["n"], cfg["total_metrics"])

    def systems(self, tenant_id):
        # 超级管理员当前租户可能为空；回退到主租户，保证数据视图始终可渲染
        return self.tenant_systems.get(tenant_id, self.tenant_systems.get("hq", []))

    def total_metrics(self, tenant_id):
        return sum(s.metrics for s in self.systems(tenant_id))

    def top10_by_alerts(self, tenant_id):
        ss = sorted(self.systems(tenant_id), key=lambda s: s.alerts, reverse=True)
        return ss[:10]

    def dept_summary(self, tenant_id):
        out = []
        for d in DEPARTMENTS:
            ss = [s for s in self.systems(tenant_id) if s.dept == d]
            alerts = sum(s.alerts for s in ss)
            metrics = sum(s.metrics for s in ss)
            health = round(sum(s.health for s in ss) / len(ss), 4) if ss else 0
            out.append({"dept": d, "systems": len(ss), "alerts": alerts,
                        "metrics": metrics, "health": health})
        return out

    def stats(self, tenant_id):
        ss = self.systems(tenant_id)
        return {
            "systems": len(ss),
            "alerts": sum(s.alerts for s in ss),
            "metrics": sum(s.metrics for s in ss),
            "abnormal": sum(1 for s in ss if s.status in ("预警", "告警", "离线")),
        }
