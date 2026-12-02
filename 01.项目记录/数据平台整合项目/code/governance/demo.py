"""
数据治理层 · 演示入口 (demo.py)
================================

角色: E006 测试/治理专家 ｜ WP-05
离线运行: `python3 demo.py` (仅标准库)

演示内容:
  A. 质量规则引擎: 在 Gold 数据集上跑五类规则 -> 健康分五维 -> 质量门禁判断
     - 用例1 (脏数据): 含空/重复 alert_id、越界 cnt、更新延迟 -> 门禁阻断
     - 用例2 (干净数据): 全部通过 -> 门禁放行
  B. 元数据/血缘: 解析一段 SQL 生成字段级血缘，并做下游影响追溯
  C. 安全中心: RBAC/ABAC 鉴权 + 手机号/账号脱敏 + 审计
  D. 资产分级: 登记 Gold 资产为数据产品并定责，输出盘点统计
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from models import Classification, DataAsset, Dataset, QualityRule, Role, User
from quality_engine import (
    QualityEngine, build_demo_rules, compute_health_score, quality_gate,
)
from lineage import LineageCollector
from security_center import SecurityCenter
from asset import AssetRegistry


def _banner(title: str) -> None:
    print("\n" + "=" * 64)
    print("  " + title)
    print("=" * 64)


# ---------------------------------------------------------------------------
# A. 质量校验 + 门禁
# ---------------------------------------------------------------------------

def demo_quality() -> None:
    _banner("A. 质量规则引擎 + 五维健康分 + 质量门禁")

    rules = build_demo_rules("gold.alert_top10")
    engine = QualityEngine()
    for r in rules:
        engine.register(r)
        print(f"  注册规则 {r.id}: {r.type.value} 阈值={r.threshold} 动作={r.action}")

    # 用例1: 脏数据
    now = datetime.now(timezone.utc)
    dirty = Dataset(
        name="gold.alert_top10", layer="gold",
        rows=[
            {"alert_id": "A001", "system": "SYS-A", "cnt": 120},
            {"alert_id": None,    "system": "SYS-B", "cnt": 30},   # 空 alert_id
            {"alert_id": "A001",  "system": "SYS-A", "cnt": 120},  # 重复 alert_id
            {"alert_id": "A004",  "system": "SYS-C", "cnt": 999999},  # 越界 cnt
        ],
        last_update=now - timedelta(minutes=200),  # 延迟超 120min
        previous_row_count=4,
    )
    print("\n  [用例1] 脏数据 gold.alert_top10 ——")
    res1 = engine.run(dirty)
    for r in res1:
        flag = "❌违例" if r.blocked else "✅通过"
        print(f"    {r.rule_id} {r.rule_type.value}: 通过率={r.pass_rate} {flag} | {r.detail}")
    hs1 = compute_health_score(dirty.name, res1)
    print(f"    五维健康分: { {k.value:v for k,v in hs1.dims.items()} } 总分={hs1.total}")
    gate1 = quality_gate(dirty, res1)
    print(f"    门禁决策: passed={gate1.passed} -> {gate1.reason}")
    print(f"    >>> Gold 发布: {'阻断 ✋' if not gate1.allow_publish() else '允许'}")

    # 用例2: 干净数据
    clean = Dataset(
        name="gold.alert_top10", layer="gold",
        rows=[
            {"alert_id": "A001", "system": "SYS-A", "cnt": 120},
            {"alert_id": "A002", "system": "SYS-B", "cnt": 30},
            {"alert_id": "A003", "system": "SYS-C", "cnt": 55},
        ],
        last_update=now - timedelta(minutes=10),
        previous_row_count=3,
    )
    print("\n  [用例2] 干净数据 gold.alert_top10 ——")
    res2 = engine.run(clean)
    for r in res2:
        flag = "❌违例" if r.blocked else "✅通过"
        print(f"    {r.rule_id} {r.rule_type.value}: 通过率={r.pass_rate} {flag} | {r.detail}")
    hs2 = compute_health_score(clean.name, res2)
    gate2 = quality_gate(clean, res2)
    print(f"    五维健康分总分={hs2.total}")
    print(f"    门禁决策: passed={gate2.passed} -> {gate2.reason}")
    print(f"    >>> Gold 发布: {'阻断 ✋' if not gate2.allow_publish() else '允许 ✅'}")


# ---------------------------------------------------------------------------
# B. 血缘
# ---------------------------------------------------------------------------

def demo_lineage() -> None:
    _banner("B. 元数据/血缘采集 (字段级)")
    col = LineageCollector()
    sql = ("INSERT INTO gold.alert_top10 (alert_id, system, cnt) "
           "SELECT id, src_system, alert_count FROM silver.alert_clean")
    edges = col.parse_sql(sql)
    print("  解析 SQL 生成字段级血缘:")
    for e in edges:
        print(f"    {e.node_from}  -->  {e.node_to}  [{e.type.value}]")

    # 下游影响追溯: 若 silver.alert_clean 变更，影响哪些 Gold?
    impact = col.downstream("silver.alert_clean")
    print(f"\n  影响追溯: silver.alert_clean 变更 -> 下游 {impact}")
    # 上游血统
    lineage = col.upstream("gold.alert_top10.cnt")
    print(f"  血统追溯: gold.alert_top10.cnt <- 上游 {lineage}")


# ---------------------------------------------------------------------------
# C. 安全中心
# ---------------------------------------------------------------------------

def demo_security() -> None:
    _banner("C. 安全中心 (RBAC/ABAC + 脱敏 + 审计)")
    sc = SecurityCenter()
    sc.add_role(Role("analyst", ["asset:read"]))
    sc.add_role(Role("publisher", ["asset:read", "gold:publish"]))
    sc.add_user(User("u_analyst", ["analyst"], {"dept": "ops", "clearance": 1}))
    sc.add_user(User("u_pub", ["publisher"], {"dept": "data", "clearance": 3}))

    allow1 = sc.authorize("u_analyst", "gold:publish", {"min_clearance": 3})
    print(f"  分析师尝试 gold:publish(需 clearance>=3): {'允许' if allow1 else '拒绝 ✋'}")
    allow2 = sc.authorize("u_pub", "gold:publish", {"min_clearance": 3})
    print(f"  发布者尝试 gold:publish(需 clearance>=3): {'允许 ✅' if allow2 else '拒绝'}")

    phone = sc.mask_field("phone", "13812345678")
    account = sc.mask_field("account", "zhangsan@corp.com")
    print(f"  脱敏示例: 手机号 13812345678 -> {phone}")
    print(f"  脱敏示例: 账号 zhangsan@corp.com -> {account}")

    print("  审计日志(最新3条):")
    for log in sc.audit_logs()[-3:]:
        print(f"    {log.ts} {log.actor} {log.action} -> {log.result} ({log.detail})")


# ---------------------------------------------------------------------------
# D. 资产分级
# ---------------------------------------------------------------------------

def demo_asset() -> None:
    _banner("D. 资产盘点与分级")
    reg = AssetRegistry()
    reg.register(DataAsset("ast_top10", "告警TOP10", "gold", Classification.INTERNAL, ""))
    reg.register(DataAsset("ast_user", "用户明细", "silver", Classification.SENSITIVE, ""))

    reg.classify("ast_user", Classification.CONFIDENTIAL, owner="E006")
    reg.as_data_product("ast_top10", owner="E006")  # Gold -> 数据产品定责

    print("  资产盘点统计:", reg.summary())
    for a in reg.assets.values():
        print(f"    {a.id} {a.name} 层={a.layer} 分级={a.classification.value} "
              f"责任人={a.owner} 数据产品={a.product_flag}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    print("\n########## 数据治理层骨架演示 (WP-05 / E006) ##########")
    demo_quality()
    demo_lineage()
    demo_security()
    demo_asset()
    _banner("演示结束")


if __name__ == "__main__":
    main()
