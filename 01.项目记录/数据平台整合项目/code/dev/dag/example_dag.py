"""示例 DAG：集成 -> Silver -> Gold -> 质量校验。

对应详细设计 6.1 与 Medallion 分层（5 节）：
  ingest   (INTEGRATION) 触发/落地 Bronze -> Silver 清洗   (TRANSFORM)
                              Silver -> Gold 聚合            (TRANSFORM)
                              Gold  -> 质量门禁              (QUALITY, 门禁语义)
质量门禁失败将阻断后续 Gold 发布（模拟中体现为下游 skipped）。
"""

from __future__ import annotations

from .engine import DAG, Task, TaskType
from .scheduler import Schedule, ScheduleKind
from transform.lowcode import TransformNode, StepOp


def build_example_dag() -> DAG:
    dag = DAG("ops_alert_medallion")

    # 1) 集成：触发告警原始数据落 Bronze（事件触发，Kafka 到达即跑）
    def h_ingest(t: Task) -> bool:
        t._log.append("读 Bronze.alert_raw, 记录 1280 条")
        return True

    dag.add_task(Task(
        id="ingest_bronze",
        name="告警原始接入",
        task_type=TaskType.INTEGRATION,
        schedule=Schedule(ScheduleKind.EVENT, event_topic="kafka://bronze.alert_raw",
                          description="Kafka CDC 到达即触发"),
        owner="E008",
        handler=h_ingest,
    ))

    # 2) Silver：去重+标准化（低代码转换节点）
    silver_node = (TransformNode(
        id="tf_silver", name="告警标准化", owner="E005",
        input_dataset="bronze.alert_raw", output_dataset="silver.alert_std")
        .add(StepOp.MAP, expr="alert_id, src_system, upper(severity) as severity, event_ts")
        .add(StepOp.FILTER, expr="severity IN ('P1','P2','P3')")
        .add(StepOp.DEDUP, keys=["alert_id"], keep="latest"))

    def h_silver(t: Task) -> bool:
        plan = silver_node.execute_stub()
        t._log.append(f"Silver 计划步数={len(plan['plan'])} -> {plan['output']}")
        return True

    dag.add_task(Task(
        id="silver_clean",
        name="Silver 清洗校验",
        task_type=TaskType.TRANSFORM,
        depends_on=["ingest_bronze"],
        schedule=Schedule(ScheduleKind.PERIODIC, cron_expr="*/30 * * * *",
                          description="每 30 分钟批处理"),
        owner="E005",
        transform_ref=silver_node.id,
        handler=h_silver,
    ))

    # 3) Gold：按系统聚合 TOP10（低代码转换节点）
    gold_node = (TransformNode(
        id="tf_gold", name="告警TOP10聚合", owner="E005",
        input_dataset="silver.alert_std", output_dataset="gold.alert_top10")
        .add(StepOp.AGG, group_by="src_system", expr="count(*) as alert_count")
        .add(StepOp.FILTER, expr="alert_count > 0"))

    def h_gold(t: Task) -> bool:
        plan = gold_node.execute_stub()
        t._log.append(f"Gold 聚合 -> {plan['output']}")
        return True

    dag.add_task(Task(
        id="gold_top10",
        name="Gold 告警TOP10",
        task_type=TaskType.TRANSFORM,
        depends_on=["silver_clean"],
        schedule=Schedule(ScheduleKind.BASELINE, baseline_sla="02:30",
                          description="基线：每日 T+1 凌晨前完成"),
        owner="E005",
        transform_ref=gold_node.id,
        handler=h_gold,
    ))

    # 4) 质量校验：门禁（失败阻断下游/阻断 Gold 发布）
    def h_quality(t: Task) -> bool:
        # 桩：模拟门禁结果。改为 return False 可观察“下游被阻断”效果。
        t._log.append("规则: 行数波动<30% 且 主键唯一 -> PASS")
        return True

    dag.add_task(Task(
        id="quality_gate",
        name="质量门禁",
        task_type=TaskType.QUALITY,
        depends_on=["gold_top10"],
        schedule=Schedule(ScheduleKind.PERIODIC, cron_expr="0 3 * * *",
                          description="Gold 发布前稽核"),
        owner="E006",
        handler=h_quality,
    ))

    # 备注：真实 DAG 中 Gold 之后会接“数据服务层 API 发布”（详细设计 8 节），
    # 此处质量门禁即发布前最后一道闸。
    return dag
