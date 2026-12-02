"""低代码可视化转换节点（数据开发层）。

对应详细设计 6.1 节“可视化 DAG + 拖拽转换（学 ADF Mapping Data Flows），降低非开发门槛。”
与 6.2 节 Copilot 协同：可视化步骤可被 Copilot 反向生成 SQL（详见 README）。

设计：一个转换节点 = 有序的“步骤(Step)”链。每步是可视化拖拽算子（映射/过滤/去重/关联/校验）。
执行桩(execute) 不真正跑数据，而是把步骤链编译成“可执行计划(plan)”并打印，
真实实现会翻译为 Spark SQL / Flink SQL / DataFrame 作业。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List


class StepOp(str, Enum):
    MAP = "map"             # 字段映射/表达式（如 col = upper(src_name)）
    FILTER = "filter"       # 行过滤（如 status != 'closed'）
    DEDUP = "dedup"         # 去重（按 key 保留最新）
    JOIN = "join"           # 关联（left/inner，on 条件）
    AGG = "agg"             # 聚合（group by + 指标）
    VALIDATE = "validate"   # 质量校验（非空/值域/唯一）


@dataclass
class TransformStep:
    op: StepOp
    config: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"op": self.op.value, "config": self.config}


@dataclass
class TransformNode:
    """一个可视化转换节点的完整描述（可序列化为 JSON 存 Git，即 Pipeline 即代码）。"""

    id: str
    name: str
    input_dataset: str        # 上游数据集（如 bronze.alert_raw）
    output_dataset: str       # 输出数据集（如 silver.alert_std）
    steps: List[TransformStep] = field(default_factory=list)
    owner: str = ""

    def add(self, op: StepOp, **config) -> "TransformNode":
        self.steps.append(TransformStep(op, config))
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "input_dataset": self.input_dataset,
            "output_dataset": self.output_dataset,
            "owner": self.owner,
            "steps": [s.to_dict() for s in self.steps],
        }

    def to_sql(self) -> str:
        """桩：把可视化步骤编译为等价 SQL（占位实现，仅做可读性展示）。

        Copilot 会在真实场景中补全复杂表达式与方言适配。
        """
        proj = self.steps and self.steps[0].config.get("expr", "*") or "*"
        sql = [f"-- TransformNode: {self.name} ({self.id})",
               f"INSERT OVERWRITE {self.output_dataset}",
               f"SELECT {proj}"]
        sql.append(f"FROM {self.input_dataset}")
        for s in self.steps:
            if s.op == StepOp.FILTER:
                sql.append(f"WHERE {s.config.get('expr', '1=1')}")
            elif s.op == StepOp.JOIN:
                sql.append(f"{s.config.get('type','LEFT JOIN')} {s.config.get('right','')} "
                           f"ON {s.config.get('on','')}")
            elif s.op == StepOp.AGG:
                sql.append(f"GROUP BY {s.config.get('group_by','')}")
            elif s.op == StepOp.VALIDATE:
                sql.append(f"-- quality: {s.config}")
        return "\n".join(sql)

    def execute_stub(self) -> Dict[str, Any]:
        """执行桩：不真正计算，返回编译后的执行计划与状态。

        真实实现会把 plan 提交到 Spark/Flink 执行器。
        """
        plan = [{"step": i + 1, **s.to_dict()} for i, s in enumerate(self.steps)]
        return {
            "node_id": self.id,
            "input": self.input_dataset,
            "output": self.output_dataset,
            "status": "planned",
            "plan": plan,
            "sql_preview": self.to_sql(),
        }
