"""调度模型：周期(cron)/事件(event)/基线(baseline)。

对应详细设计 6.1 节：调度 = 周期/事件/基线。
- PERIODIC：离线批量，按 cron 周期触发（学 DataWorks 调度周期可配）。
- EVENT   ：消息/文件到达等事件触发（学 ADF 事件触发、Kafka→Flink 流式）。
- BASELINE：关键路径基线，超时影响下游 SLA 即告警（学 DataWorks 智能基线）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class ScheduleKind(str, Enum):
    PERIODIC = "periodic"
    EVENT = "event"
    BASELINE = "baseline"


@dataclass
class Schedule:
    """节点的调度定义。"""

    kind: ScheduleKind
    # PERIODIC：cron 表达式，例如 "0 2 * * *"（每日 02:00）
    cron_expr: Optional[str] = None
    # EVENT：触发事件主题，例如 "kafka://bronze.alert_raw"
    event_topic: Optional[str] = None
    # BASELINE：期望完成时刻（基线 SLA），超时则置为风险
    baseline_sla: Optional[str] = None
    # 是否启用
    enabled: bool = True
    # 描述
    description: str = ""

    def describe(self) -> str:
        if self.kind == ScheduleKind.PERIODIC:
            return f"周期触发 cron={self.cron_expr}"
        if self.kind == ScheduleKind.EVENT:
            return f"事件触发 topic={self.event_topic}"
        if self.kind == ScheduleKind.BASELINE:
            return f"基线完成 SLA={self.baseline_sla}"
        return "未知调度"
