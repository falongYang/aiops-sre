"""实时通道骨架 —— 入口。

用法：
    python3 realtime_pipeline.py            # 重放模式：用模拟数据跑通一次聚合（默认）
    python3 realtime_pipeline.py --stream   # 流式模式：持续产生并消费（演示秒级）

端到端拓扑（对照《详细设计》实时通道 Kafka → Flink → Gold）：
    数据源(业务系统)
       │  CDC / 写入
       ▼
    [MockKafka 模拟]  Topic: alert_raw
       ├─ 消费者组 bronze-writer  → BronzeSink   （集成层衔接：原始落 Bronze，批通道复用）
       └─ 消费者组 realtime-gold  → RealtimePipeline
                                         ├─ WindowedAlertCounter  （窗口聚合，示例算子）
                                         ├─ AlertRuleEvaluator    （秒级告警规则）
                                         └─ GoldSink             （写 Gold，供大屏 TOP10）
"""

from __future__ import annotations

import argparse
import os
import sys
import threading

# 允许以脚本方式直接运行（python3 realtime_pipeline.py）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.bus import Bus
from core.types import WindowAggregate
from sinks.bronze_sink import BronzeSink
from sinks.gold_sink import GoldSink
from sources.mock_kafka import MockKafkaSource
from core.pipeline import RealtimePipeline

SENTINEL = object()  # 表示「事件流结束」的控制消息


def _bronze_loop(topic, bronze, sentinel):
    """集成层消费者组：把同一原始流落到 Bronze（与实时通道解耦、互不干扰）。"""
    c = topic.subscribe(group="bronze-writer")
    while True:
        m = c.poll(timeout=0.05)
        if m is sentinel:
            break
        if m is None:
            continue
        bronze.write(m)


def _print_window(agg, alerts):
    wa = WindowAggregate(
        window_start=agg["window_start"],
        window_seconds=agg["window_seconds"],
        by_system=agg["by_system"],
    )
    top = wa.top(10)
    ws = agg["window_start"]
    print(f"\n[Gold 窗口聚合] start={ws:.1f}s  窗口={agg['window_seconds']:.0f}s")
    for rank, (system, v) in enumerate(top, 1):
        print(f"  {rank:>2}. {system:<8} count={v['count']:<4} sev={v['severity']}")
    if alerts:
        print(f"  -> 触发秒级告警 {len(alerts)} 条")


def main():
    ap = argparse.ArgumentParser(description="实时通道骨架 (Kafka→Flink→Gold 模拟)")
    ap.add_argument("--stream", action="store_true", help="流式模式（持续产生）")
    ap.add_argument("--events", type=int, default=120, help="重放事件数")
    ap.add_argument("--duration", type=float, default=30.0, help="重放时间跨度(秒)")
    ap.add_argument("--window", type=float, default=10.0, help="窗口大小(秒)")
    ap.add_argument("--threshold", type=int, default=15, help="秒级告警阈值")
    args = ap.parse_args()

    bus = Bus()
    topic = bus.topic("alert_raw")  # 对应 Kafka topic: alert_raw

    bronze = BronzeSink("bronze_alert_raw.jsonl")
    gold = GoldSink("gold_alert_top10.json")

    print("=" * 64)
    print("实时通道骨架：Mock Kafka → [总线] → Bronze(集成层) + Flink(模拟) → Gold")
    print("=" * 64)

    if args.stream:
        src = MockKafkaSource(topic)
        # 先订阅消费者组，再产生数据（保证扇出不漏消息）
        pipeline = RealtimePipeline(
            topic, gold, window_seconds=args.window,
            alert_threshold=args.threshold, sentinel=SENTINEL,
        )
        t_bronze = threading.Thread(
            target=_bronze_loop, args=(topic, bronze, SENTINEL), daemon=True
        )
        t_src = threading.Thread(
            target=src.stream, kwargs={"rate": 20.0, "seconds": 5.0}, daemon=True
        )
        t_bronze.start()
        t_src.start()
        t_src.join()                 # 等数据源停止
        topic.publish(SENTINEL)      # 通知所有消费者组结束
        pipeline.run(on_window=_print_window)
        t_bronze.join()
    else:
        src = MockKafkaSource(topic)
        pipeline = RealtimePipeline(
            topic, gold, window_seconds=args.window,
            alert_threshold=args.threshold, sentinel=SENTINEL,
        )
        t_bronze = threading.Thread(
            target=_bronze_loop, args=(topic, bronze, SENTINEL), daemon=True
        )
        t_bronze.start()
        src.replay(n=args.events, duration_s=args.duration, window_seconds=args.window)  # 先发布全部事件
        topic.publish(SENTINEL)
        pipeline.run(on_window=_print_window)                # 实时侧消费聚合
        t_bronze.join()

    print("\n聚合结果已写入：")
    print(f"  Bronze(原始): bronze_alert_raw.jsonl  ({os.path.getsize('bronze_alert_raw.jsonl')} bytes)")
    print(f"  Gold(聚合)  : gold_alert_top10.json")
    print("完成。")


if __name__ == "__main__":
    main()
