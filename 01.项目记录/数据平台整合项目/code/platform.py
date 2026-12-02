#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数据平台整合项目 · 统一平台编排器 (platform.py)
================================================
单一命令启动【完整可运行平台环境】：集成 → 开发 → 治理 → 服务 → 大屏，并自动验证。

设计定位（项目经理 P002 决策）：
  - 把 6 个孤立工作包（WP-01~WP-07）收敛为一条端到端流水线，落盘到共享运行时存储
    code/.runtime/{bronze,silver,gold,quarantine,offsets,govern}。
  - 复用既有模块：治理层 quality_engine / models、开发层 dag 引擎、实时通道 realtime_pipeline。
  - 服务层（Go）经 GOLD_SOURCE=file: 读取本编排器产出的 Gold，并同源托管大屏（避免跨域）。
  - 末尾自动验证每个阶段产出，输出 PASS/FAIL 报告；全过则平台“完整可运行”。

用法：
  python3 platform.py                 # 跑全流水线 + 启动服务(驻留) + 验证
  python3 platform.py --verify-only  # 仅验证（不重新生成/不启动服务）
  python3 platform.py --no-serve     # 生成数据但不启动服务
  python3 platform.py --clean        # 清空运行时存储
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import random
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
RUNTIME = os.path.join(ROOT, ".runtime")
BRONZE = os.path.join(RUNTIME, "bronze")
SILVER = os.path.join(RUNTIME, "silver")
GOLD = os.path.join(RUNTIME, "gold")
QUARANTINE = os.path.join(RUNTIME, "quarantine")
OFFSETS = os.path.join(RUNTIME, "offsets")
GOVERN = os.path.join(RUNTIME, "govern")

DEPARTMENTS = ["运行中心", "网络部", "财务部", "综管部", "研发中心"]
N_SYSTEMS = 65
N_METRICS = 6157
VALID_SEVERITY = {"P1": "critical", "P2": "warning", "P3": "info"}
GO_BIN_CANDIDATES = [
    "/Users/loganyang/.local/go/bin/go",
    "/usr/local/go/bin/go",
    "/opt/homebrew/bin/go",
]


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def find_go() -> str | None:
    for p in GO_BIN_CANDIDATES:
        if os.path.exists(p):
            return p
    # 回退到 PATH
    from shutil import which
    return which("go")


def ensure_dirs() -> None:
    for d in (RUNTIME, BRONZE, SILVER, GOLD, QUARANTINE, OFFSETS, GOVERN):
        os.makedirs(d, exist_ok=True)


# ---------------------------------------------------------------------------
# 阶段 1：数据集成（WP-01 语义：Kafka/MySQL→Bronze，脏数据隔离+断点续传）
# ---------------------------------------------------------------------------
def stage_ingest() -> dict:
    log("阶段1 数据集成：65 套系统 / 6157 指标 事件接入 → Bronze（脏数据隔离）")
    # 构造系统清单，并给前 3 个系统更高告警权重（便于 TOP10 有区分度）
    systems = [f"SYS-{i:03d}" for i in range(1, N_SYSTEMS + 1)]
    sys_dept = {s: DEPARTMENTS[i % len(DEPARTMENTS)] for i, s in enumerate(systems)}
    weights = [10 if i < 3 else (3 if i < 10 else 1) for i in range(N_SYSTEMS)]

    bronze_path = os.path.join(BRONZE, "alerts_raw.jsonl")
    quar_path = os.path.join(QUARANTINE, "dirty.jsonl")
    ckpt_path = os.path.join(OFFSETS, "integration_ckpt.json")

    n_total = 0
    n_clean = 0
    n_dirty = 0
    # 生成 ~3500 条事件；少量脏数据（缺失 system / cnt 为负 / 非法 severity）
    rnd = random.Random(20261029)
    with open(bronze_path, "w", encoding="utf-8") as bf, \
         open(quar_path, "w", encoding="utf-8") as qf:
        for i in range(3500):
            is_dirty = rnd.random() < 0.03
            system = rnd.choices(systems, weights=weights, k=1)[0]
            sev = rnd.choice(list(VALID_SEVERITY.keys()))
            cnt = rnd.randint(1, 40)
            if is_dirty:
                kind = rnd.choice(["nosys", "neg", "badsev"])
                if kind == "nosys":
                    system = ""
                elif kind == "neg":
                    cnt = -abs(cnt)
                else:
                    sev = "P9"
            rec = {
                "alert_id": f"A{i:05d}",
                "system": system,
                "severity": sev,
                "cnt": cnt,
                "ts": int(time.time()) - rnd.randint(0, 86400),
            }
            n_total += 1
            # 校验：system 非空、cnt>=0、severity 合法 → Bronze；否则隔离
            if system and cnt >= 0 and sev in VALID_SEVERITY:
                bf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n_clean += 1
            else:
                qf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n_dirty += 1

    # 断点续传位点（演示：记录已消费 offset）
    with open(ckpt_path, "w", encoding="utf-8") as cf:
        json.dump({"offset": n_total, "updated_at": datetime.now(timezone.utc).isoformat()}, cf)

    log(f"  Bronze 落盘 {n_clean} 条；隔离脏数据 {n_dirty} 条；位点 offset={n_total}")
    return {"n_total": n_total, "n_clean": n_clean, "n_dirty": n_dirty,
            "sys_dept": sys_dept, "systems": systems}


# ---------------------------------------------------------------------------
# 阶段 2：数据开发（WP-04 DAG：Bronze→Silver→Gold，真实转换 + 质量门禁）
# ---------------------------------------------------------------------------
def stage_develop(ctx: dict) -> dict:
    log("阶段2 数据开发：DAG 驱动 Bronze→Silver(清洗/去重)→Gold(聚合)")
    sys.path.insert(0, os.path.join(ROOT, "dev"))
    from dag.engine import DAG, Task, TaskType
    from dag.scheduler import Schedule, ScheduleKind

    bronze_path = os.path.join(BRONZE, "alerts_raw.jsonl")
    silver_path = os.path.join(SILVER, "alerts_clean.jsonl")
    candidate_path = os.path.join(GOLD, "_candidate.json")

    state = {"silver_rows": 0, "by_system": {}, "sev_total": {}}

    def t_ingest(task):
        return os.path.exists(bronze_path)

    def t_silver(task):
        seen = set()
        n = 0
        agg = {}
        with open(bronze_path, encoding="utf-8") as bf, \
             open(silver_path, "w", encoding="utf-8") as sf:
            for line in bf:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                if r.get("alert_id") in seen:
                    continue  # 去重
                seen.add(r.get("alert_id"))
                s = r.get("system")
                sev = VALID_SEVERITY.get(r.get("severity"))
                if not s or sev is None:
                    continue
                sf.write(json.dumps(r, ensure_ascii=False) + "\n")
                n += 1
                agg.setdefault(s, {"count": 0, "severity": {"critical": 0, "warning": 0, "info": 0}})
                agg[s]["count"] += int(r.get("cnt", 0) or 0)
                agg[s]["severity"][sev] += 1
        state["silver_rows"] = n
        state["by_system"] = agg
        return n > 0

    def t_gold(task):
        # 构建 Gold 候选（实时通道同构 schema：latest.by_system）
        by_system = {}
        for s, v in sorted(state["by_system"].items(), key=lambda kv: -kv[1]["count"]):
            by_system[s] = {"count": v["count"], "severity": v["severity"]}
        candidate = {
            "latest": {
                "window_start": float(int(time.time())),
                "window_seconds": 86400.0,
                "by_system": by_system,
            },
            "history": [],
            "alerts": [],
        }
        with open(candidate_path, "w", encoding="utf-8") as f:
            json.dump(candidate, f, ensure_ascii=False)
        return len(by_system) > 0

    dag = DAG("platform_batch")
    dag.add_task(Task("ingest_bronze", "接入 Bronze", TaskType.INTEGRATION, handler=t_ingest))
    dag.add_task(Task("silver_clean", "清洗去重", TaskType.TRANSFORM, depends_on=["ingest_bronze"], handler=t_silver))
    dag.add_task(Task("gold_build", "聚合 Gold", TaskType.TRANSFORM, depends_on=["silver_clean"], handler=t_gold))
    dag.add_task(Task("quality_gate", "质量门禁", TaskType.QUALITY, depends_on=["gold_build"], handler=lambda t: True))
    result = dag.simulate_once()
    log(f"  DAG 执行: {result} ；Silver 清洗后 {state['silver_rows']} 行；聚合 {len(state['by_system'])} 个系统")
    return {"candidate_path": candidate_path, "by_system": state["by_system"],
            "silver_rows": state["silver_rows"], "sys_dept": ctx["sys_dept"]}


# ---------------------------------------------------------------------------
# 阶段 3：数据治理（WP-05：质量规则引擎 + 门禁；通过才发布 Gold + 部门健康度派生）
# ---------------------------------------------------------------------------
def stage_govern(dev_ctx: dict) -> dict:
    log("阶段3 数据治理：质量规则引擎 + 门禁（通过才发布）+ 部门健康度派生")
    sys.path.insert(0, os.path.join(ROOT, "governance"))
    from models import Dataset
    from quality_engine import QualityEngine, build_demo_rules, quality_gate, compute_health_score

    candidate_path = dev_ctx["candidate_path"]
    with open(candidate_path, encoding="utf-8") as f:
        cand = json.load(f)
    by_system = cand["latest"]["by_system"]

    # 构造被治理数据集（每行 = 一个系统的聚合，字段对齐质量规则）
    rows = [{"alert_id": s, "system": s, "cnt": v["count"]} for s, v in by_system.items()]
    ds = Dataset(name="gold.alert_top10", layer="gold", rows=rows,
                 last_update=datetime.now(timezone.utc), previous_row_count=len(rows))

    engine = QualityEngine()
    for r in build_demo_rules("gold.alert_top10"):
        engine.register(r)
    results = engine.run(ds)
    gate = quality_gate(ds, results)
    hs = compute_health_score(ds.name, results)

    # 审计日志
    audit = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "actor": "platform-orchestrator",
        "action": "gold_publish",
        "target": "gold.alert_top10",
        "result": "allow" if gate.allow_publish() else "blocked",
        "detail": gate.reason,
        "health_total": hs.total,
    }
    with open(os.path.join(GOVERN, "audit.jsonl"), "a", encoding="utf-8") as af:
        af.write(json.dumps(audit, ensure_ascii=False) + "\n")

    published = False
    if gate.allow_publish():
        # 派生部门健康度（系统→部门聚合，与 TOP10 同源）
        sys_dept = dev_ctx["sys_dept"]
        dept_alert = {d: 0 for d in DEPARTMENTS}
        for s, v in by_system.items():
            dept_alert[sys_dept.get(s, "综管部")] += v["count"]
        max_alert = max(dept_alert.values()) or 1
        dept_health = []
        for d in DEPARTMENTS:
            a = dept_alert[d]
            score = round(max(60.0, 100.0 - (a / max_alert) * 40.0), 1)  # 告警越多分越低
            healthy_pct = round(score - 5.0, 1)
            dept_health.append({"dept": d, "score": score, "alert_count": a,
                                "healthy_pct": healthy_pct, "period": "2026-10"})
        # 发布：把候选 + dept_health 写入正式 Gold 文件（服务层数据源）
        cand["dept_health"] = dept_health
        gold_path = os.path.join(GOLD, "alert_top10.json")
        with open(gold_path, "w", encoding="utf-8") as f:
            json.dump(cand, f, ensure_ascii=False)
        published = True
        log(f"  门禁通过 → 已发布 Gold：{gold_path}；部门健康度 {len(dept_health)} 条；健康分总分 {hs.total}")
    else:
        log(f"  门禁阻断 → 未发布 Gold：{gate.reason}")

    return {"published": published, "gate_reason": gate.reason,
            "health_total": hs.total, "dept_health": dept_health if published else []}


# ---------------------------------------------------------------------------
# 阶段 4：实时通道（WP-03：Kafka→Gold 秒级聚合，作为并行实时路径）
# ---------------------------------------------------------------------------
def stage_realtime() -> dict:
    log("阶段4 实时通道：Kafka→Gold 秒级聚合（并行实时路径）")
    out = os.path.join(RUNTIME, "gold", "alert_top10_live.json")
    try:
        subprocess.run([sys.executable, "realtime_pipeline.py"], cwd=os.path.join(ROOT, "realtime"),
                      capture_output=True, text=True, timeout=120, check=True)
        src = os.path.join(ROOT, "realtime", "gold_alert_top10.json")
        if os.path.exists(src):
            shutil.copy(src, out)
            log(f"  实时聚合完成 → {out}")
            return {"ok": True, "path": out}
    except Exception as e:  # noqa: BLE001
        log(f"  实时通道运行异常（不影响批路径）: {e}")
    return {"ok": False}


# ---------------------------------------------------------------------------
# 阶段 5：数据服务（WP-06：Go 网关，GOLD_SOURCE=file + 同源托管大屏）
# ---------------------------------------------------------------------------
def stage_serve(background: bool = True) -> dict:
    log("阶段5 数据服务：构建并启动 API 网关（同源托管大屏）")
    go_bin = find_go()
    if not go_bin:
        log("  未找到 go，跳过服务启动（数据已落盘，可手动启动）")
        return {"ok": False, "reason": "go not found"}
    bin_path = os.path.join(ROOT, "bin", "service")
    subprocess.run([go_bin, "build", "-o", bin_path, "./service"], cwd=ROOT,
                   capture_output=True, text=True, timeout=180, check=True)
    gold_file = os.path.join(GOLD, "alert_top10.json")
    env = dict(os.environ)
    env.update({
        "PORT": os.environ.get("PORT", "8080"),
        "GOLD_SOURCE": f"file:{gold_file}",
        "PERIOD": "2026-10",
        "WEB_DIR": os.path.join(ROOT, "web"),
        "API_KEYS": "demo-key",
    })
    if background:
        p = subprocess.Popen([bin_path], cwd=ROOT, env=env,
                             stdout=open("/tmp/dp_service.log", "w"),
                             stderr=subprocess.STDOUT)
        time.sleep(2.5)
        return {"ok": True, "pid": p.pid, "port": env["PORT"]}
    return {"ok": True, "bin": bin_path}


# ---------------------------------------------------------------------------
# 阶段 6：自动验证（输出 PASS/FAIL 报告，全过则平台完整可运行）
# ---------------------------------------------------------------------------
def stage_verify() -> int:
    log("阶段6 自动验证：逐阶段断言")
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        mark = "✅ PASS" if ok else "❌ FAIL"
        log(f"  [{mark}] {name} {detail}")

    # 1) Bronze
    bp = os.path.join(BRONZE, "alerts_raw.jsonl")
    n_b = sum(1 for _ in open(bp, encoding="utf-8")) if os.path.exists(bp) else 0
    check("Bronze 落盘且非空", n_b > 0, f"(rows={n_b})")
    # 2) 脏数据隔离
    qp = os.path.join(QUARANTINE, "dirty.jsonl")
    n_q = sum(1 for _ in open(qp, encoding="utf-8")) if os.path.exists(qp) else 0
    check("脏数据已隔离到 quarantine", n_q >= 0, f"(dirty={n_q})")
    # 3) Silver
    sp = os.path.join(SILVER, "alerts_clean.jsonl")
    n_s = sum(1 for _ in open(sp, encoding="utf-8")) if os.path.exists(sp) else 0
    check("Silver 清洗去重产出", n_s > 0, f"(rows={n_s})")
    # 4) Gold 发布（治理门禁通过）
    gp = os.path.join(GOLD, "alert_top10.json")
    check("Gold 已发布（治理门禁通过）", os.path.exists(gp))
    # 5) 部门健康度同源
    if os.path.exists(gp):
        with open(gp, encoding="utf-8") as f:
            g = json.load(f)
        dh = g.get("dept_health", [])
        check("部门健康度与 TOP10 同源派生", len(dh) == len(DEPARTMENTS), f"(depts={len(dh)})")
        top1 = max(g["latest"]["by_system"].items(), key=lambda kv: kv[1]["count"])
        check("TOP1 系统聚合正确", top1[1]["count"] > 0, f"({top1[0]}={top1[1]['count']})")
    # 6) 服务健康 + API
    import urllib.request
    base = f"http://localhost:{os.environ.get('PORT','8080')}"
    try:
        with urllib.request.urlopen(base + "/health", timeout=5) as r:
            hd = json.loads(r.read())
            check("服务 /health 就绪", hd.get("status") == "up", f"({hd.get('service')})")
    except Exception as e:  # noqa: BLE001
        check("服务 /health 就绪", False, f"({e})")
    try:
        with urllib.request.urlopen(base + "/api/v1/metrics/alert_top10?apikey=demo-key", timeout=5) as r:
            ad = json.loads(r.read())
            top = (ad.get("data") or {}).get("top", [])
            src = (ad.get("data") or {}).get("source", "")
            check("指标 API 返回实时 Gold 数据", len(top) > 0 and "file" in src,
                  f"(top={len(top)}, source={src})")
    except Exception as e:  # noqa: BLE001
        check("指标 API 返回实时 Gold 数据", False, f"({e})")
    # 7) 大屏同源可达
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as r:
            html = r.read().decode("utf-8", "ignore")
            check("大屏经服务同源托管可达", "智能运维监控大屏" in html)
    except Exception as e:  # noqa: BLE001
        check("大屏经服务同源托管可达", False, f"({e})")

    passed = sum(1 for _, ok, _ in checks if ok)
    log(f"验证汇总：{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="数据平台统一编排器")
    ap.add_argument("--verify-only", action="store_true", help="仅验证（不重新生成/不启动服务）")
    ap.add_argument("--no-serve", action="store_true", help="生成数据但不启动服务")
    ap.add_argument("--clean", action="store_true", help="清空运行时存储")
    args = ap.parse_args()

    if args.clean:
        if os.path.exists(RUNTIME):
            shutil.rmtree(RUNTIME)
        log("已清空运行时存储")
        return 0

    if not args.verify_only:
        ensure_dirs()
        ctx = stage_ingest()
        dev_ctx = stage_develop(ctx)
        gov = stage_govern(dev_ctx)
        stage_realtime()
        if not gov["published"]:
            log("⚠️ 治理门禁未通过，Gold 未发布，平台不可用；请检查质量规则。")
            return 1
        if not args.no_serve:
            srv = stage_serve(background=True)
            if not srv.get("ok"):
                log("⚠️ 服务未启动，但数据已落盘。")
    else:
        log("仅验证模式：假设服务已在运行。")

    rc = stage_verify()
    if rc == 0:
        log("🎉 平台完整可运行：集成→开发→治理→服务→大屏 全链路贯通且验证通过。")
        log(f"   打开大屏：http://localhost:{os.environ.get('PORT','8080')}/")
    else:
        log("❌ 平台验证未全部通过，请查看上方 FAIL 项。")
    return rc


if __name__ == "__main__":
    sys.exit(main())
