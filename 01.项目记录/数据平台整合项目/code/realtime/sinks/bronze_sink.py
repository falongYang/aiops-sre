"""Bronze 落盘：模拟集成层（WP-01）把原始告警事件写入 Bronze 层。

真实实现：集成服务将 Kafka 原始流写入 Iceberg Bronze 表
lake.bronze.alert_raw(src_system, payload, ingest_ts, batch_id)，
不可变、追加、保留原始格式（《详细设计》5.1）。

本骨架写 JSONL 文件，便于离线查看与批通道复核。
"""

from __future__ import annotations

import json
import os
from typing import Any


class BronzeSink:
    def __init__(self, path: str = "bronze_alert_raw.jsonl"):
        self.path = path
        # 演示可重复运行：每次覆盖，避免 JSONL 越积越多
        if os.path.exists(self.path):
            os.remove(self.path)

    def write(self, event) -> None:
        record = event.to_bronze()
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
