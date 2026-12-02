"""Mock Kafka 生产者：生成模拟原始告警事件并 publish 到 Topic。

两种模式：
- replay() ：生成一批带明确事件时间的事件（确定性，离线跑通一次聚合用）。
- stream() ：按 rate 持续产生（演示秒级消费 / 流式）。

【Flink 生产化替换点】
真实场景由业务系统 → CDC / Kafka Producer 产生 alert_raw 事件；
本模块仅用于离线演示，不接入真实 Kafka。
"""

from __future__ import annotations

import random
import time

from core.types import AlertEvent

SYSTEMS = ["SYS-A", "SYS-B", "SYS-C", "SYS-D", "SYS-E"]
SEVERITIES = ["info", "warning", "critical"]


class MockKafkaSource:
    def __init__(self, topic, rng_seed: int = 42):
        self.topic = topic
        self._rng = random.Random(rng_seed)

    def replay(
        self, n: int = 120, duration_s: float = 30.0, skew: bool = True, window_seconds: float = 10.0
    ) -> None:
        """生成 n 个事件，时间戳均匀铺在 [base, base+duration]（事件时间）。

        base 对齐到窗口边界，保证输出完整、干净的滚动窗口（便于演示）。
        skew=True 时让 SYS-A 告警显著偏多，便于演示 TOP10 与阈值秒级告警。
        """
        base = (time.time() // window_seconds) * window_seconds
        for i in range(n):
            frac = i / n  # 落在 [0,1)，避免事件正好踩在窗口边界
            ts = base + frac * duration_s
            if skew and self._rng.random() < 0.5:
                system = "SYS-A"
            else:
                system = self._rng.choice(SYSTEMS)
            severity = self._rng.choices(SEVERITIES, weights=[0.5, 0.35, 0.15])[0]
            msg = f"{system} {severity} event #{i}"
            ev = AlertEvent.from_raw(
                system, severity, msg, ts=ts, event_id=f"evt-{i:04d}"
            )
            self.topic.publish(ev)

    def stream(self, rate: float = 20.0, seconds: float = 5.0) -> None:
        """流式：按 rate（事件/秒）持续产生，真实 sleep（演示秒级消费）。"""
        end = time.time() + seconds
        i = 0
        while time.time() < end:
            system = self._rng.choice(SYSTEMS)
            severity = self._rng.choices(SEVERITIES, weights=[0.5, 0.35, 0.15])[0]
            ev = AlertEvent.from_raw(
                system, severity, f"stream #{i}", event_id=f"str-{i:04d}"
            )
            self.topic.publish(ev)
            i += 1
            time.sleep(1.0 / rate)
