"""数据开发层骨架 · 入口。

运行一次示例 DAG 的调度模拟，并打印各任务日志与最终状态。
离线可运行（仅标准库）： python main.py

对应交付要求：代码自洽、可运行示例 DAG 的一次调度模拟。
"""

from __future__ import annotations

from dag import build_example_dag
from transform.lowcode import TransformNode, StepOp


def demo_quality_block() -> None:
    """演示：质量门禁失败时下游被阻断。
    通过临时替换 handler 复现门禁语义，不影响主示例。"""
    from dag.engine import Task, TaskType, DAG
    from dag.scheduler import Schedule, ScheduleKind

    d = DAG("demo_gate")
    d.add_task(Task("a", "Gold构建", TaskType.TRANSFORM, handler=lambda t: True))
    d.add_task(Task("q", "质量门禁", TaskType.QUALITY, depends_on=["a"], handler=lambda t: False))
    d.add_task(Task("s", "API发布", TaskType.TRANSFORM, depends_on=["q"], handler=lambda t: True))
    res = d.simulate_once()
    print("门禁演示状态:", res)


def main() -> None:
    print("=" * 64)
    print(" 数据开发层 (Data Development Layer) · DAG 调度模拟")
    print("=" * 64)

    dag = build_example_dag()
    print("\n[1] DAG 结构预览")
    print(dag.render())

    print("\n[2] 低代码转换节点预览（Silver 标准化）")
    node = (TransformNode("tf_silver", "告警标准化", "bronze.alert_raw", "silver.alert_std")
            .add(StepOp.MAP, expr="alert_id, upper(severity)")
            .add(StepOp.FILTER, expr="severity IN ('P1','P2','P3')")
            .add(StepOp.DEDUP, keys=["alert_id"]))
    print(node.to_sql())

    print("\n[3] 执行一次调度模拟（拓扑序 + 依赖 + 门禁）")
    result = dag.simulate_once()
    for tid, status in result.items():
        t = dag.get(tid)
        print(f"  - {tid:14s} [{t.task_type.value:11s}] -> {status}")
        for line in t._log:
            print(f"        {line}")

    print("\n[4] 调度结果汇总:", result)

    print("\n[5] 质量门禁阻断演示")
    demo_quality_block()

    print("\n模拟完成。")
    print("提示：将 build_example_dag 的 quality_gate.handler 改为 return False，")
    print("      可观察 'API发布' 被 skipped 的门禁效果。")


if __name__ == "__main__":
    main()
