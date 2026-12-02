# -*- coding: utf-8 -*-
"""Medallion 湖仓层（Bronze/Silver/Gold）+ 可插拔采集抽象。

- Bronze：原始指标快照（按租户、时间戳）
- Silver：按部门/系统聚合
- Gold：关键 KPI 滚动指标
本地以 JSON 文件仓库实现；接口与 Iceberg 仓库保持一致，可无缝切换。
采集抽象 Collector 预留 Kafka 接入点（离线环境使用本地文件后端）。
"""
import os
import json
import time
import threading


class Repository:
    """仓库接口（与 Iceberg 仓库保持一致的契约）。"""
    def write_bronze(self, tenant, payload): raise NotImplementedError
    def write_silver(self, tenant, payload): raise NotImplementedError
    def write_gold(self, tenant, payload): raise NotImplementedError
    def latest_gold(self, tenant): raise NotImplementedError
    def bronze_count(self, tenant): raise NotImplementedError


class FileRepository(Repository):
    def __init__(self, base_dir):
        self.base = base_dir
        for layer in ("bronze", "silver", "gold"):
            os.makedirs(os.path.join(base_dir, layer), exist_ok=True)

    def _path(self, layer, tenant):
        return os.path.join(self.base, layer, tenant + ".json")

    def write_bronze(self, tenant, payload):
        self._append("bronze", tenant, payload)

    def write_silver(self, tenant, payload):
        self._append("silver", tenant, payload)

    def write_gold(self, tenant, payload):
        # Gold 仅保留最新
        p = self._path("gold", tenant)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    def _append(self, layer, tenant, payload):
        p = self._path(layer, tenant)
        arr = []
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    arr = json.load(f)
            except Exception:
                arr = []
        arr.append(payload)
        arr = arr[-200:]  # 控制体积
        with open(p, "w", encoding="utf-8") as f:
            json.dump(arr, f, ensure_ascii=False, indent=2)

    def latest_gold(self, tenant):
        p = self._path("gold", tenant)
        if not os.path.exists(p):
            return None
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def bronze_count(self, tenant):
        p = self._path("bronze", tenant)
        if not os.path.exists(p):
            return 0
        with open(p, encoding="utf-8") as f:
            return len(json.load(f))


class IcebergRepository(Repository):
    """Iceberg 仓库占位（需外部 Spark/Java 运行时，离线不可用）。"""
    def __init__(self, *a, **k):
        raise RuntimeError("Iceberg 仓库需 Spark/Java 运行时，当前环境不可用；请使用 FileRepository。")


class Collector:
    """采集抽象：本地文件后端可用；Kafka 后端预留（离线不连）。"""
    def __init__(self, backend="file"):
        self.backend = backend

    def emit(self, topic, record):
        if self.backend == "file":
            return True
        # Kafka 后端：需 bootstrap.servers，离线环境不连接
        raise RuntimeError("Kafka 后端离线不可用")


class Lake:
    def __init__(self, store, engine, base_dir, repo=None):
        self.store = store
        self.engine = engine
        self.file_repo = FileRepository(base_dir)
        self.repo = repo
        self.collector = Collector("file")
        self.lock = threading.Lock()
        self.snapshots = 0

    def snapshot(self, tenant_id):
        """对租户执行一次 Bronze->Silver->Gold 落盘。"""
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        systems = self.store.systems(tenant_id)
        bronze = {
            "ts": ts,
            "tenant": tenant_id,
            "systems": [s.to_dict() for s in systems],
        }
        self.file_repo.write_bronze(tenant_id, bronze)
        self.collector.emit("metrics.bronze", {"tenant": tenant_id, "ts": ts})

        # Silver：部门级聚合
        dept = self.store.dept_summary(tenant_id)
        silver = {"ts": ts, "tenant": tenant_id, "dept": dept}
        self.file_repo.write_silver(tenant_id, silver)

        # Gold：KPI
        st = self.store.stats(tenant_id)
        est = self.engine.stats(tenant_id)
        gold = {
            "ts": ts, "tenant": tenant_id,
            "systems": st["systems"], "metrics": st["metrics"],
            "alerts": st["alerts"], "abnormal": st["abnormal"],
            "active_alerts": est["total"],
            "avg_health": round(sum(s.health for s in systems) / max(1, len(systems)), 4),
        }
        self.file_repo.write_gold(tenant_id, gold)
        if self.repo:
            self.repo.save_gold(tenant_id, gold["metrics"], gold["systems"],
                                gold["alerts"], gold["avg_health"])
        with self.lock:
            self.snapshots += 1
        return gold

    def snapshot_all(self):
        for tid in self.store.tenant_systems:
            self.snapshot(tid)

    def info(self, tenant_id):
        return {
            "bronze_count": self.file_repo.bronze_count(tenant_id),
            "gold": self.file_repo.latest_gold(tenant_id),
            "db_gold": (self.repo.latest_gold(tenant_id) if self.repo else None),
            "backend": "file + %s" % (self.repo.kind if self.repo else "none"),
            "snapshots": self.snapshots,
        }
