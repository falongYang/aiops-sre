"""实时通道数据模型。

对应《详细设计》5 节 Medallion 分层与 9.3 核心数据模型：
- AlertEvent      ：数据源(业务系统) → Kafka → 实时通道入口的【原始告警事件】。
- WindowAggregate ：按 system 在窗口内统计的聚合结果，落 Gold，供监控大屏 TOP10 消费。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

# 合法严重级（清洗校验依据，对应 Silver 层基础校验）
SEVERITIES = ("info", "warning", "critical")


@dataclass
class AlertEvent:
    event_id: str
    system: str          # 来源系统，如 SYS-A（对应 src_system）
    severity: str        # info / warning / critical
    message: str
    ts: float = field(default_factory=time.time)   # 事件时间戳（秒，事件时间）
    raw_payload: str = ""                           # 原始 JSON，便于落 Bronze

    @classmethod
    def from_raw(
        cls,
        system: str,
        severity: str,
        message: str,
        ts: float = None,
        event_id: str = None,
    ) -> "AlertEvent":
        ts = ts if ts is not None else time.time()
        eid = event_id or f"evt-{int(ts * 1000)}-{system}"
        payload = json.dumps(
            {
                "event_id": eid,
                "system": system,
                "severity": severity,
                "message": message,
                "ts": ts,
            },
            ensure_ascii=False,
        )
        return cls(
            event_id=eid,
            system=system,
            severity=severity,
            message=message,
            ts=ts,
            raw_payload=payload,
        )

    def to_bronze(self) -> Dict[str, Any]:
        """落 Bronze（集成层）：不可变、追加、保留原始格式。

        对应 Iceberg 表 lake.bronze.alert_raw(src_system, payload, ingest_ts, batch_id)。
        """
        return {
            "src_system": self.system,
            "payload": self.raw_payload,
            "ingest_ts": self.ts,
            "batch_id": "rt-stream",
        }


@dataclass
class WindowAggregate:
    """窗口聚合结果：一个完整时间窗口内各系统的告警计数。"""

    window_start: float
    window_seconds: float
    by_system: Dict[str, Dict[str, Any]]

    def top(self, n: int = 10) -> List[Tuple[str, Dict[str, Any]]]:
        """按告警数降序取 TOP n（监控大屏告警 TOP10 的实时底座）。"""
        ranked = sorted(
            self.by_system.items(),
            key=lambda kv: kv[1]["count"],
            reverse=True,
        )
        return ranked[:n]
