"""
数据治理层 · 共享数据模型 (models.py)
=====================================

角色: E006 测试/治理专家 ｜ 协同: E004 架构师
归属: WP-05 数据治理层 (依赖 WP-02 湖仓存储与数据模型)

本模块定义治理层各桩共享的数据结构，并显式映射到 WP-02 在《数据平台详细设计》
第 9.3 节给出的核心数据模型:

    quality_rule(id, dataset, type, expr, threshold, action)   # 质量规则
    data_asset(id, name, layer, classification, owner, product_flag)  # 资产与分级
    lineage(node_from, node_to, type, generated_at)            # 血缘

⚠ 说明: 本骨架为"桩"(stub)，全部运行于内存 + 标准库，可离线演示，
        不依赖任何外部存储/引擎。生产环境由 E010/E004 在 code/storage 中
        落地为 Iceberg 表，字段与本处 dataclass 一一对应。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# ---------------------------------------------------------------------------
# 1. 质量规则 (映射 WP-02: quality_rule 表)
# ---------------------------------------------------------------------------

class RuleType(str, Enum):
    """质量规则类型 —— 对应《详细设计》7.1 列出的五类规则。"""
    NOT_NULL = "not_null"                 # 非空
    VALUE_RANGE = "value_range"           # 值域 (枚举 / 区间)
    UNIQUE = "unique"                     # 唯一
    ROW_COUNT_FLUCTUATION = "row_count_fluctuation"  # 行数波动
    TIMELINESS = "timeliness"             # 及时性


@dataclass
class QualityRule:
    """
    质量规则 —— 字段对齐 WP-02 的 quality_rule 表:

        id         -> 规则唯一标识
        dataset    -> 作用的数据集 (如 gold.alert_top10)
        type       -> 规则类型 (RuleType)
        expr       -> 规则表达式 / 参数 (JSON 字符串, 见各规则桩)
        threshold  -> 阈值: 该规则允许的"通过率下限"(0~1)，低于则判违例
        action     -> 命中后的动作: block_publish(阻断Gold发布) / warn(仅告警)
    """
    id: str
    dataset: str
    type: RuleType
    expr: str                 # 例如: {"column":"alert_id"} / {"column":"cnt","min":0,"max":100000}
    threshold: float = 1.0    # 默认要求 100% 通过
    action: str = "block_publish"

    def to_wp02_row(self) -> dict:
        """导出为 WP-02 quality_rule 表一行，便于后续落库。"""
        return {
            "id": self.id,
            "dataset": self.dataset,
            "type": self.type.value,
            "expr": self.expr,
            "threshold": self.threshold,
            "action": self.action,
        }


@dataclass
class RuleResult:
    """单条规则在某次校验中的执行结果。"""
    rule_id: str
    dataset: str
    rule_type: RuleType
    total: int              # 被检查的行数 / 样本数
    passed: int             # 通过检查的行数
    pass_rate: float        # passed / total
    blocked: bool           # 是否因 threshold 未达而判违例
    action: str             # 触发动作
    detail: str = ""        # 人类可读说明


# ---------------------------------------------------------------------------
# 2. 数据集 (内存态，供规则引擎与门禁消费)
# ---------------------------------------------------------------------------

@dataclass
class Dataset:
    """
    被治理的数据集内存表示。演示用，生产由 Iceberg 表读取替代。
    rows 为列表(dict)，last_update 用于及时性规则。
    """
    name: str
    rows: list[dict] = field(default_factory=list)
    last_update: Any = None        # datetime；及时性规则使用
    previous_row_count: int = 0    # 上一周期行数；行数波动规则使用
    layer: str = "gold"            # bronze/silver/gold/platinum


# ---------------------------------------------------------------------------
# 3. 健康分 (五维) —— 对应《详细设计》7.1 健康分: 计算/存储/研发/质量/安全
# ---------------------------------------------------------------------------

class HealthDimension(str, Enum):
    COMPUTE = "compute"    # 计算
    STORAGE = "storage"    # 存储
    DEVELOP = "develop"    # 研发
    QUALITY = "quality"    # 质量
    SECURITY = "security"  # 安全


@dataclass
class HealthScore:
    """
    数据集 / 资产的健康分。五维各自 0~100，最终加权总分。
    生产环境各维由对应子系统(调度/存储/DevOps/质量/安全)回灌指标。
    """
    dataset: str
    dims: dict = field(default_factory=dict)   # {HealthDimension: 0~100}
    total: float = 0.0

    # 五维默认权重 (可在治理策略中调整)
    WEIGHTS = {
        HealthDimension.COMPUTE: 0.2,
        HealthDimension.STORAGE: 0.2,
        HealthDimension.DEVELOP: 0.2,
        HealthDimension.QUALITY: 0.25,
        HealthDimension.SECURITY: 0.15,
    }

    def compute_total(self) -> float:
        s = 0.0
        for dim, w in self.WEIGHTS.items():
            s += self.dims.get(dim, 0.0) * w
        self.total = round(s, 2)
        return self.total


# ---------------------------------------------------------------------------
# 4. 资产盘点与分级 (映射 WP-02: data_asset 表)
# ---------------------------------------------------------------------------

class Classification(str, Enum):
    """分级分类 —— 对应《详细设计》7.3 的四级。"""
    PUBLIC = "public"        # 公开
    INTERNAL = "internal"    # 内部
    SENSITIVE = "sensitive"  # 敏感
    CONFIDENTIAL = "confidential"  # 机密


@dataclass
class DataAsset:
    """
    数据资产 —— 字段对齐 WP-02 的 data_asset 表:

        id             -> 资产标识
        name           -> 资产名称
        layer          -> 所属分层 (bronze/silver/gold/platinum)
        classification -> 分级分类 (Classification)
        owner          -> 责任人 (定责)
        product_flag   -> 是否登记为"数据产品" (Gold 数据集应置 True)
    """
    id: str
    name: str
    layer: str
    classification: Classification = Classification.INTERNAL
    owner: str = ""
    product_flag: bool = False

    def to_wp02_row(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "layer": self.layer,
            "classification": self.classification.value,
            "owner": self.owner,
            "product_flag": self.product_flag,
        }


# ---------------------------------------------------------------------------
# 5. 血缘 (映射 WP-02: lineage 表)
# ---------------------------------------------------------------------------

class LineageType(str, Enum):
    TABLE = "table"      # 表级
    FIELD = "field"      # 字段级


@dataclass
class LineageEdge:
    """
    血缘边 —— 字段对齐 WP-02 的 lineage 表:

        node_from  -> 上游节点 (表或字段，格式: db.table 或 db.table.col)
        node_to    -> 下游节点
        type       -> 血缘粒度 (LineageType)
        generated_at -> 生成时间
    """
    node_from: str
    node_to: str
    type: LineageType = LineageType.FIELD
    generated_at: str = ""

    def to_wp02_row(self) -> dict:
        return {
            "node_from": self.node_from,
            "node_to": self.node_to,
            "type": self.type.value,
            "generated_at": self.generated_at,
        }


# ---------------------------------------------------------------------------
# 6. 安全中心相关结构 (RBAC / ABAC / 审计)
# ---------------------------------------------------------------------------

@dataclass
class Role:
    """RBAC 角色。"""
    name: str
    permissions: list[str] = field(default_factory=list)  # 如 ["asset:read","gold:publish"]


@dataclass
class User:
    """用户 + 角色绑定 (RBAC)。"""
    name: str
    roles: list[str] = field(default_factory=list)
    attributes: dict = field(default_factory=dict)        # ABAC 用: dept/level/clearance


@dataclass
class AuditLog:
    """
    审计日志条目。全量操作留痕，满足国企合规(对应《详细设计》7.4/10)。
    """
    ts: str
    actor: str
    action: str
    target: str
    result: str
    detail: str = ""
