"""进程内总线：用 queue.Queue 模拟 Kafka Topic 的发布/订阅（扇出到多个消费者组）。

设计对应关系（《详细设计》3.3 / 11 节）：
- Topic      ≈ Kafka Topic（如 alert_raw），支持多消费者组独立消费（fan-out）。
- Consumer   ≈ Kafka Consumer Group，每个组有独立 offset，互不干扰。
- publish    ≈ Producer 投递；poll ≈ consumer.poll()。

【Flink 生产化替换点】
将此模块的 Topic/Consumer 换成真实 Kafka 客户端（如 kafka-python / confluent-kafka），
保持 publish() / poll() / subscribe() 接口不变，上层管线与算子无需改动。
"""

from __future__ import annotations

import queue
import threading
from typing import List, Optional


class Topic:
    """进程内 Topic：发布事件并扇出给所有订阅的消费者组。"""

    def __init__(self, name: str, maxsize: int = 10000):
        self.name = name
        self._subs: List[queue.Queue] = []
        self._lock = threading.Lock()

    def subscribe(self, group: str) -> "Consumer":
        """新增一个消费者组，返回其独立 Consumer（带独立队列，互不影响）。"""
        q = queue.Queue(maxsize=10000)
        with self._lock:
            self._subs.append(q)
        return Consumer(self, group, q)

    def publish(self, msg) -> None:
        """向所有消费者组投递（扇出）。队列满时做简单背压：丢弃最旧。"""
        with self._lock:
            for q in self._subs:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    # 演示用背压：满则丢弃最旧再入队。
                    # 真实 Kafka 有持久化 + 消费者重放，不会丢数据。
                    try:
                        q.get_nowait()
                        q.put_nowait(msg)
                    except queue.Empty:
                        pass


class Consumer:
    """对应 Kafka 消费者组的拉取接口。"""

    def __init__(self, topic: Topic, group: str, q: queue.Queue):
        self.topic = topic
        self.group = group
        self._q = q

    def poll(self, timeout: float = 0.05):
        """拉取一条消息，超时返回 None（对应 Kafka 的 timeout 语义）。"""
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None


class Bus:
    """轻量总线管理：按名取 Topic（不存在则创建）。"""

    def __init__(self):
        self._topics: dict[str, Topic] = {}

    def topic(self, name: str) -> Topic:
        if name not in self._topics:
            self._topics[name] = Topic(name)
        return self._topics[name]
