"""实时 ETL 管线编排：消费原始事件 → 算子转换 → 写 Gold（对应 Flink 作业拓扑）。

拓扑（对照《详细设计》实时通道：Kafka → [Flink] → Gold）：
    Topic(alert_raw)
      └─ 消费者组 realtime-gold → RealtimePipeline
            ├─ WindowedAlertCounter  （转换/聚合算子）
            ├─ AlertRuleEvaluator    （秒级告警规则）
            └─ GoldSink              （写 Gold 层，供大屏/告警中心消费）

注意：本管线【只】负责实时侧（Kafka→Gold）。
与集成层 Bronze 的衔接由独立的 bronze-writer 消费者组完成（见 realtime_pipeline.py），
二者订阅同一 Topic，互不影响 —— 这正是 Kafka 多消费者组的用法。
"""

from __future__ import annotations

from core.bus import Topic
from core.operators import WindowedAlertCounter, AlertRuleEvaluator


class RealtimePipeline:
    def __init__(
        self,
        topic: Topic,
        gold_sink,
        window_seconds: float = 10.0,
        alert_threshold: int = 15,
        sentinel=None,
    ):
        self.topic = topic
        self.gold = gold_sink
        self.counter = WindowedAlertCounter(window_seconds=window_seconds)
        self.rules = AlertRuleEvaluator(threshold=alert_threshold)
        self.sentinel = sentinel
        # 实时通道独占一个消费者组
        self.consumer = topic.subscribe(group="realtime-gold")

    def run(self, on_window=None) -> None:
        """单线程消费循环：拉取事件直到 sentinel，然后收尾输出最后窗口。"""
        while True:
            msg = self.consumer.poll(timeout=0.05)
            if msg is self.sentinel:
                for agg in self.counter.finish():
                    self._emit(agg, on_window)
                break
            if msg is None:
                continue
            self.counter.process(msg)
            for agg in self.counter.drain():
                self._emit(agg, on_window)

    def _emit(self, agg, on_window) -> None:
        self.gold.write(agg)
        alerts = self.rules.evaluate(agg)
        if on_window:
            on_window(agg, alerts)
        for a in alerts:
            self.gold.write_alert(a)
