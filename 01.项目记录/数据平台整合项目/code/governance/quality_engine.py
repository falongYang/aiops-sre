"""
数据治理层 · 质量规则引擎桩 (quality_engine.py)
================================================

角色: E006 测试/治理专家 ｜ WP-05
依赖: WP-02 quality_rule 表 (见 models.QualityRule)

能力:
  1) 规则引擎: 支持五类规则 (非空 / 值域 / 唯一 / 行数波动 / 及时性)。
  2) 五维健康分: 计算 / 存储 / 研发 / 质量 / 安全 占位计算。
  3) 质量门禁: 对 Gold 数据集执行规则后，若存在 action=block_publish 且
     未达 threshold 的违例，则判定"阻断 Gold 发布"(gate=False)。

说明: 全部为桩实现，规则在内存 Dataset 上执行，可离线演示。
      生产替换为: 读取 Iceberg 表 -> 提交引擎(Spark/Trino)批量稽核。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from models import (
    Dataset, HealthDimension, HealthScore, QualityRule,
    RuleResult, RuleType,
)


# ---------------------------------------------------------------------------
# 1. 规则执行器 (五类规则)
# ---------------------------------------------------------------------------

class QualityEngine:
    """质量规则引擎。注册规则 -> 对 Dataset 执行 -> 产出 RuleResult 列表。"""

    def __init__(self) -> None:
        self.rules: list[QualityRule] = []

    def register(self, rule: QualityRule) -> None:
        self.rules.append(rule)

    # -- 单类规则实现 ------------------------------------------------------

    def _check_not_null(self, ds: Dataset, expr: dict) -> tuple[int, int, str]:
        col = expr["column"]
        total = len(ds.rows)
        passed = sum(1 for r in ds.rows if r.get(col) not in (None, "",))
        return total, passed, f"列 {col} 非空检查"

    def _check_value_range(self, ds: Dataset, expr: dict) -> tuple[int, int, str]:
        col = expr["column"]
        lo, hi = expr.get("min"), expr.get("max")
        allowed = set(expr.get("enum", []))
        total = len(ds.rows)
        passed = 0
        for r in ds.rows:
            v = r.get(col)
            ok = True
            if lo is not None or hi is not None:
                try:
                    fv = float(v)
                    if lo is not None and fv < lo:
                        ok = False
                    if hi is not None and fv > hi:
                        ok = False
                except (TypeError, ValueError):
                    ok = False
            if allowed and v not in allowed:
                ok = False
            passed += int(ok)
        return total, passed, f"列 {col} 值域检查 min={lo} max={hi} enum={sorted(allowed)}"

    def _check_unique(self, ds: Dataset, expr: dict) -> tuple[int, int, str]:
        col = expr["column"]
        total = len(ds.rows)
        seen, passed = set(), 0
        for r in ds.rows:
            v = r.get(col)
            if v in seen:
                continue
            seen.add(v)
            passed += 1
        return total, passed, f"列 {col} 唯一性检查 (去重后 {passed}/{total})"

    def _check_row_count_fluctuation(self, ds: Dataset, expr: dict) -> tuple[int, int, str]:
        # 行数波动: 当前行数相对上一周期波动应在 [min_pct, max_pct] 内
        min_pct, max_pct = expr.get("min_pct", -0.5), expr.get("max_pct", 0.5)
        cur = len(ds.rows)
        prev = ds.previous_row_count or cur
        if prev == 0:
            rate = 1.0
        else:
            rate = 1.0 - abs(cur - prev) / prev
        within = (min_pct <= (cur - prev) / prev <= max_pct) if prev else True
        total, passed = 1, (1 if within else 0)
        return total, passed, (
            f"行数波动检查 当前={cur} 上一周期={prev} "
            f"允许区间[{min_pct:+.0%},{max_pct:+.0%}]"
        )

    def _check_timeliness(self, ds: Dataset, expr: dict) -> tuple[int, int, str]:
        # 及时性: 距上次更新不应超过 max_delay_minutes
        max_delay = expr.get("max_delay_minutes", 60)
        now = datetime.now(timezone.utc)
        last = ds.last_update
        if last is None:
            return 1, 0, "及时性检查 无 last_update 时间戳"
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        delay_min = (now - last).total_seconds() / 60.0
        ok = delay_min <= max_delay
        return 1, (1 if ok else 0), (
            f"及时性检查 延迟={delay_min:.1f}min 上限={max_delay}min"
        )

    _DISPATCH = {
        RuleType.NOT_NULL: "_check_not_null",
        RuleType.VALUE_RANGE: "_check_value_range",
        RuleType.UNIQUE: "_check_unique",
        RuleType.ROW_COUNT_FLUCTUATION: "_check_row_count_fluctuation",
        RuleType.TIMELINESS: "_check_timeliness",
    }

    # -- 执行 --------------------------------------------------------------

    def run(self, ds: Dataset) -> list[RuleResult]:
        """对数据集执行所有作用于它的规则，返回结果列表。"""
        results: list[RuleResult] = []
        for rule in self.rules:
            if rule.dataset != ds.name:
                continue
            fn = getattr(self, self._DISPATCH[rule.type])
            total, passed, detail = fn(ds, json.loads(rule.expr))
            pass_rate = (passed / total) if total else 1.0
            blocked = pass_rate < rule.threshold
            results.append(RuleResult(
                rule_id=rule.id, dataset=ds.name, rule_type=rule.type,
                total=total, passed=passed, pass_rate=round(pass_rate, 4),
                blocked=blocked, action=rule.action, detail=detail,
            ))
        return results


# ---------------------------------------------------------------------------
# 2. 五维健康分计算 (占位)
# ---------------------------------------------------------------------------

def compute_health_score(
    dataset: str,
    rule_results: Iterable[RuleResult],
    *,
    compute_metric: float = 90.0,
    storage_metric: float = 85.0,
    develop_metric: float = 88.0,
    security_metric: float = 95.0,
) -> HealthScore:
    """
    五维健康分占位计算。
      - 质量维(quality): 由本次规则通过率直接推导 (违例越多分越低)。
      - 其余四维(计算/存储/研发/安全): 占位指标，生产由各子系统回灌。
    """
    results = list(rule_results)
    if results:
        avg_rate = sum(r.pass_rate for r in results) / len(results)
        quality_metric = round(avg_rate * 100, 2)
    else:
        quality_metric = 100.0

    hs = HealthScore(dataset=dataset)
    hs.dims = {
        HealthDimension.COMPUTE: compute_metric,
        HealthDimension.STORAGE: storage_metric,
        HealthDimension.DEVELOP: develop_metric,
        HealthDimension.QUALITY: quality_metric,
        HealthDimension.SECURITY: security_metric,
    }
    hs.compute_total()
    return hs


# ---------------------------------------------------------------------------
# 3. 质量门禁 (阻断 Gold 发布)
# ---------------------------------------------------------------------------

@dataclass
class GateDecision:
    dataset: str
    passed: bool            # True=允许发布, False=阻断 Gold 发布
    blocked_rules: list[str]
    results: list[RuleResult]
    reason: str = ""

    def allow_publish(self) -> bool:
        return self.passed


def quality_gate(ds: Dataset, results: list[RuleResult]) -> GateDecision:
    """
    质量门禁: 对 Gold 数据集执行。
    规则: 任一 action='block_publish' 且 blocked=True 的规则存在 -> 门禁不通过，
          阻断该 Gold 数据集发布(即不得进入数据服务层/对外 API)。
    仅 warn 动作的违例不阻断，仅记录。
    """
    blocked_rules = [
        r.rule_id for r in results
        if r.blocked and r.action == "block_publish"
    ]
    warn_rules = [
        r.rule_id for r in results
        if r.blocked and r.action == "warn"
    ]
    passed = len(blocked_rules) == 0
    reason = (
        "门禁通过，允许 Gold 发布" if passed
        else f"门禁阻断: 命中 block_publish 规则 {blocked_rules}"
    )
    if warn_rules:
        reason += f"；告警(warn)规则 {warn_rules}"
    return GateDecision(
        dataset=ds.name, passed=passed,
        blocked_rules=blocked_rules, results=results, reason=reason,
    )


# ---------------------------------------------------------------------------
# 便捷: 组装演示用规则集 (对应 WP-02 quality_rule 表行)
# ---------------------------------------------------------------------------

def build_demo_rules(dataset: str = "gold.alert_top10") -> list[QualityRule]:
    return [
        QualityRule("R1", dataset, RuleType.NOT_NULL,
                    '{"column":"alert_id"}', threshold=1.0, action="block_publish"),
        QualityRule("R2", dataset, RuleType.UNIQUE,
                    '{"column":"alert_id"}', threshold=1.0, action="block_publish"),
        QualityRule("R3", dataset, RuleType.VALUE_RANGE,
                    '{"column":"cnt","min":0,"max":100000}', threshold=1.0,
                    action="block_publish"),
        QualityRule("R4", dataset, RuleType.ROW_COUNT_FLUCTUATION,
                    '{"min_pct":-0.5,"max_pct":0.5}', threshold=1.0,
                    action="warn"),
        QualityRule("R5", dataset, RuleType.TIMELINESS,
                    '{"max_delay_minutes":120}', threshold=1.0,
                    action="block_publish"),
    ]
