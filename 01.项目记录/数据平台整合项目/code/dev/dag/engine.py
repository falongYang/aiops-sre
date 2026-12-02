"""DAG 工作流引擎桩（数据开发层核心）。

对应详细设计 6.1 节“节点(Task)=计算/集成/质量动作；边=依赖(DAG)；调度=周期/事件/基线”。

设计约定（与存储 Medallion 分层对齐，详见详细设计 5 节）：
- INTEGRATION 任务：把集成层落地的 Bronze 数据接入，或触发全增量同步。
- TRANSFORM    任务：Silver/Gold 加工（低代码转换或 SQL）。
- QUALITY      任务：质量门禁（健康分/规则/稽核），失败可阻断 Gold 发布。

本桩仅做“一次调度模拟”：按拓扑序执行、尊重依赖、质量失败即阻断下游（门禁语义）。
真实引擎会接入调度器、元数据目录、执行器；此处用桩函数代替真实计算，保证离线可运行。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional

from .scheduler import Schedule, ScheduleKind


class TaskType(str, Enum):
    INTEGRATION = "integration"
    TRANSFORM = "transform"
    QUALITY = "quality"


# 真实实现会调用集成服务/Spark/Flink/质量引擎；此处为桩。
TaskHandler = Callable[["Task"], bool]


@dataclass
class Task:
    """DAG 中的一个节点。"""

    id: str
    name: str
    task_type: TaskType
    depends_on: List[str] = field(default_factory=list)
    schedule: Optional[Schedule] = None
    owner: str = ""                 # 责任人（如 E008/E005）
    description: str = ""
    # 低代码转换（TRANSFORM 任务可挂），详见 transform/lowcode.py
    transform_ref: Optional[str] = None
    # 桩执行函数：返回 True 表示成功
    handler: Optional[TaskHandler] = None
    # 运行态（模拟用）
    _status: str = "pending"
    _log: List[str] = field(default_factory=list)

    def run_stub(self) -> bool:
        self._status = "running"
        self._log.append(f"[start] {self.name} ({self.task_type.value})")
        ok = True
        if self.handler is not None:
            ok = self.handler(self)
        self._status = "success" if ok else "failed"
        self._log.append(f"[done] status={self._status}")
        return ok


class DAGError(Exception):
    pass


class DAG:
    """有向无环图工作流。"""

    def __init__(self, name: str):
        self.name = name
        self._tasks: Dict[str, Task] = {}

    def add_task(self, task: Task) -> "DAG":
        if task.id in self._tasks:
            raise DAGError(f"重复任务 id={task.id}")
        self._tasks[task.id] = task
        return self

    def get(self, task_id: str) -> Task:
        return self._tasks[task_id]

    def _validate(self) -> None:
        ids = set(self._tasks)
        for t in self._tasks.values():
            for dep in t.depends_on:
                if dep not in ids:
                    raise DAGError(f"任务 {t.id} 依赖不存在的节点 {dep}")
        # 环检测（DFS）
        visiting, visited = set(), set()

        def dfs(nid: str, stack: List[str]):
            if nid in visiting:
                raise DAGError(f"检测到环：{' -> '.join(stack + [nid])}")
            if nid in visited:
                return
            visiting.add(nid)
            for dep in self._tasks[nid].depends_on:
                dfs(dep, stack + [nid])
            visiting.discard(nid)
            visited.add(nid)

        for nid in self._tasks:
            dfs(nid, [])

    def topo_order(self) -> List[str]:
        """返回拓扑序（被依赖者先于依赖者执行）。"""
        self._validate()
        indeg = {tid: 0 for tid in self._tasks}
        for t in self._tasks.values():
            for dep in t.depends_on:
                indeg[t.id] += 1
        queue = [tid for tid, d in indeg.items() if d == 0]
        order: List[str] = []
        while queue:
            nid = queue.pop(0)
            order.append(nid)
            # 找到依赖于 nid 的下游任务，减入度
            for t in self._tasks.values():
                if nid in t.depends_on and indeg[t.id] > 0:
                    indeg[t.id] -= 1
                    if indeg[t.id] == 0:
                        queue.append(t.id)
        if len(order) != len(self._tasks):
            raise DAGError("拓扑排序失败（存在环）")
        return order

    def simulate_once(self, delay: float = 0.0) -> Dict[str, str]:
        """模拟一次调度：按拓扑序执行，依赖失败/质量门禁失败则阻断下游。

        返回 {task_id: status}。
        """
        self._validate()
        order = self.topo_order()
        result: Dict[str, str] = {}
        for tid in order:
            t = self._tasks[tid]
            # 检查上游是否全部成功
            upstream_failed = [d for d in t.depends_on if self._tasks[d]._status != "success"]
            if upstream_failed:
                t._status = "skipped"
                t._log.append(f"[skip] 上游未通过: {upstream_failed}")
                result[tid] = t._status
                continue
            ok = t.run_stub()
            result[tid] = t._status
            # 质量门禁：失败即阻断 Gold 后续（详细设计 7.1 稽核门禁）
            if not ok and t.task_type == TaskType.QUALITY:
                t._log.append("[gate] 质量门禁未通过，阻断下游 Gold 发布")
            if delay:
                time.sleep(delay)
        return result

    def render(self) -> str:
        lines = [f"DAG: {self.name}"]
        for tid in self.topo_order():
            t = self._tasks[tid]
            deps = ",".join(t.depends_on) or "-"
            sched = t.schedule.describe() if t.schedule else "无调度"
            lines.append(f"  [{t.task_type.value:11s}] {tid:14s} <- {deps:20s} | {sched}")
        return "\n".join(lines)
