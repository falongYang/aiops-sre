"""Gold 落盘：实时聚合结果写入 Gold 层，供监控大屏 / 告警中心消费。

真实实现：Flink 流式写出 Iceberg Gold 表（如 gold.alert_top10），
数据服务层（WP-06）经 API 网关（Go 网关）推送给监控大屏 / 告警中心
（《详细设计》8.1 / 8.3：Gold 即 API）。

本骨架写 JSON 快照（latest + history + alerts），并暴露 latest 供「大屏」读取；
秒级告警同时写 gold.alerts，对接告警中心。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional


class GoldSink:
    def __init__(self, path: str = "gold_alert_top10.json"):
        self.path = path
        self.latest: Optional[Dict[str, Any]] = None
        self.history: List[Dict[str, Any]] = []
        self.alerts: List[Dict[str, Any]] = []

    def write(self, agg: Dict[str, Any]) -> None:
        self.latest = agg
        self.history.append(agg)
        self._flush()

    def write_alert(self, alert: Dict[str, Any]) -> None:
        self.alerts.append(alert)
        print(f"  [秒级告警] {alert['reason']}")
        self._flush()

    def _flush(self) -> None:
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "latest": self.latest,
                    "history": self.history[-50:],
                    "alerts": self.alerts[-50:],
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
