"""转换算子（Transform Operators）。

对应 Flink 的 operator / function：输入事件流，输出聚合流。
本骨架用纯 Python 实现，便于离线跑通；生产化时逻辑可平移到 Flink
（KeyedProcessFunction / WindowedAggregation），见 README「Flink 替换点」。

提供：
1) WindowedAlertCounter —— 按 system 在【滚动事件时间窗口】内统计告警数
                           （监控大屏告警 TOP10 的实时底座，示例转换算子）。
2) AlertRuleEvaluator  —— 在窗口聚合上做【秒级告警】规则判定（阈值触发）。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List

SEVERITIES = ("info", "warning", "critical")


class Operator:
    """算子接口：process 处理单事件；drain 取已就绪的窗口聚合；finish 收尾。"""

    def process(self, event) -> None:
        raise NotImplementedError

    def drain(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def finish(self) -> List[Dict[str, Any]]:
        raise NotImplementedError


class WindowedAlertCounter(Operator):
    """滚动窗口按 system 聚合告警数（事件时间 / event-time tumbling window）。

    说明（简化 vs 生产）：
    - 这里用事件时间戳对齐窗口（int(ts // window) * window），属于事件时间语义。
    - 简化版不处理乱序与迟到（无 watermark）；生产 Flink 用 watermark + allowedLateness。
    """

    def __init__(self, window_seconds: float = 10.0):
        self.window = window_seconds
        self._cur_start = None
        self._buckets = defaultdict(lambda: {"count": 0, "severity": defaultdict(int)})
        self._pending: List[Dict[str, Any]] = []

    def _add(self, event) -> None:
        b = self._buckets[event.system]
        b["count"] += 1
        b["severity"][event.severity] += 1

    def _close_window(self, start: float) -> None:
        by_system = {
            s: {"count": v["count"], "severity": dict(v["severity"])}
            for s, v in self._buckets.items()
        }
        self._pending.append(
            {
                "window_start": start,
                "window_seconds": self.window,
                "by_system": by_system,
            }
        )
        self._buckets = defaultdict(lambda: {"count": 0, "severity": defaultdict(int)})

    def process(self, event) -> None:
        # 清洗：丢弃系统未知或严重级非法的脏数据（对应 Silver 层基础校验）
        if not event.system or event.severity not in SEVERITIES:
            return
        wstart = int(event.ts // self.window) * self.window
        if self._cur_start is None:
            self._cur_start = wstart
        if wstart > self._cur_start:
            # 跨窗口：依次关闭已完成的窗口（含中间空窗，事件时间语义）
            s = self._cur_start
            while s < wstart:
                self._close_window(s)
                s += self.window
            self._cur_start = wstart
        self._add(event)

    def drain(self) -> List[Dict[str, Any]]:
        out = self._pending
        self._pending = []
        return out

    def finish(self) -> List[Dict[str, Any]]:
        if self._cur_start is not None:
            self._close_window(self._cur_start)
        out = self._pending
        self._pending = []
        return out


class AlertRuleEvaluator:
    """窗口聚合 → 秒级告警。规则：单窗口内某系统告警数 > threshold 即触发。"""

    def __init__(self, threshold: int = 15):
        self.threshold = threshold

    def evaluate(self, agg: Dict[str, Any]) -> List[Dict[str, Any]]:
        alerts = []
        for system, v in agg["by_system"].items():
            if v["count"] > self.threshold:
                alerts.append(
                    {
                        "alert": "SECOND_LEVEL_ALERT",
                        "system": system,
                        "count": v["count"],
                        "window_start": agg["window_start"],
                        "threshold": self.threshold,
                        "reason": (
                            f"{system} 在窗口({agg['window_start']:.0f}, "
                            f"+{agg['window_seconds']:.0f}s) 内告警 {v['count']} "
                            f"超过阈值 {self.threshold}"
                        ),
                    }
                )
        return alerts
