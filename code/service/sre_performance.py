"""Stage 26 — 性能与并发加固（有界查询 / 索引建议 / 负载模型 / CAS / 容量报告）。

Self-contained: only temporary SQLite and the local loopback HTTP fixture are used.
No MySQL DDL, no Prometheus, no production I/O and no real-browser access.

Observable boundary: ``environment`` is always ``"local-substitute"``.  Hardware,
OS and data volume are reported as ``unknown`` unless the real environment supplies
them; nothing is fabricated.  Central wiring in api.py/ext.py/sre_pilot.py belongs
to the lead and is deliberately not modified here.
"""
import hashlib
import json
import math

from service.sre_catalog import CatalogError

MAX_SAMPLES = 100000
DEFAULT_MAX_LIMIT = 5000
MAX_LIMIT = 100000
UNKNOWN = "unknown"

ROUTES = (
    "perf_index_plan", "perf_indexes_apply", "perf_measure",
    "perf_report", "perf_cas_probe",
)
MUTATIONS = ("perf_indexes_apply", "perf_cas_probe")


class PerformanceError(CatalogError):
    """Stage 26 domain error (CatalogError is a ValueError, so API maps status)."""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(code, message, status, details)


# ---------------------------------------------------------------------------
# 1. bounded queries
# ---------------------------------------------------------------------------
def bounded_rows(pilot, tenant, kind, service, *, limit, max_limit=DEFAULT_MAX_LIMIT):
    """Return ``(rows, truncated_flag)`` with a hard upper bound on row count.

    ``pilot.rows`` already applies its own SQL LIMIT, so this helper never issues
    an unbounded query; the extra slice keeps memory bounded to ``limit`` rows.
    ``from``/``to`` of the pilot API map to ``since``/``until`` positional args.
    """
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise PerformanceError("invalid_limit", "limit 必须是 1..%d 的整数" % MAX_LIMIT, 400)
    if type(max_limit) is not int or not 1 <= max_limit <= MAX_LIMIT:
        raise PerformanceError("invalid_max_limit",
                               "max_limit 必须是 1..%d 的整数" % MAX_LIMIT, 400)
    effective = min(limit, max_limit)
    rows = pilot.rows(tenant, kind, service, None, None) or []
    truncated = len(rows) > effective
    return rows[:effective], truncated


# ---------------------------------------------------------------------------
# 2. index recommendations (data only — never executed against real MySQL)
# ---------------------------------------------------------------------------
def index_plan():
    """Advisory indexes for the hot query paths; no DDL is executed here."""
    return [
        {
            "name": "idx_perf_ext_entities_tenant_kind_name",
            "table": "ext_entities",
            "columns": ["tenant", "kind", "name"],
            "query_path": "ext_entities by tenant/kind/name",
            "dialect": "both",
            "sqlite_ddl": ("CREATE INDEX IF NOT EXISTS idx_perf_ext_entities_tenant_kind_name "
                           "ON ext_entities(tenant,kind,name)"),
            "mysql_ddl": ("CREATE INDEX idx_perf_ext_entities_tenant_kind_name "
                          "ON ext_entities(tenant,kind,name)"),
            "reason": "实体检索先按租户与类型过滤，再按名称定位；复合索引覆盖三段谓词。",
            "local_table": "ext_entities",
        },
        {
            "name": "idx_perf_ext_events_tenant_ts",
            "table": "ext_events",
            "columns": ["tenant", "ts"],
            "query_path": "ext_events by tenant/ts",
            "dialect": "mysql-advisory-only",
            "sqlite_ddl": None,
            "mysql_ddl": "CREATE INDEX idx_perf_ext_events_tenant_ts ON ext_events(tenant,ts)",
            "reason": ("事件表按租户+时间窗扫描；本地 SQLite 仓库没有 ext_events 表，"
                       "该建议仅作为数据返回，不对真实 MySQL 执行。"),
            "local_table": None,
        },
        {
            "name": "idx_perf_audit_actor_ts",
            "table": "audit",
            "columns": ["username", "ts"],
            "logical_columns": ["actor", "ts"],
            "query_path": "audit by actor/ts",
            "dialect": "both",
            "sqlite_ddl": "CREATE INDEX IF NOT EXISTS idx_perf_audit_actor_ts ON audit(username,ts)",
            "mysql_ddl": "CREATE INDEX idx_perf_audit_actor_ts ON audit(username,ts)",
            "reason": "审计按操作者+时间回溯；本地 audit 表的 actor 列实际名为 username。",
            "local_table": "audit",
        },
    ]


def apply_local_indexes(repo):
    """Apply only the SQLite-safe indexes to a *local* SQLite repo.

    Returns a report dict.  Any failure is captured in ``errors``; a non-SQLite
    repo is refused without executing DDL.
    """
    result = {
        "status": "ok", "applied": [], "skipped": [], "errors": [],
        "environment": "local-substitute",
        "note": "只对本地 SQLite 执行 CREATE INDEX IF NOT EXISTS；真实 MySQL DDL 不在本模块执行。",
    }
    if repo is None or not getattr(repo, "_is_sqlite", False):
        result["status"] = "unknown"
        result["errors"].append("非本地 SQLite 仓库：拒绝执行索引 DDL")
        return result
    for entry in index_plan():
        ddl = entry.get("sqlite_ddl")
        table = entry.get("local_table")
        if not ddl or not table:
            result["skipped"].append({
                "name": entry["name"], "reason": "无本地表/无本地 DDL，仅保留建议"})
            continue
        try:
            exists = repo._q("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                             (table,))
            if not exists:
                result["skipped"].append({
                    "name": entry["name"], "reason": "本地表不存在: " + table})
                continue
            repo._exec(ddl)
            result["applied"].append({"name": entry["name"], "table": table})
        except Exception as exc:  # local DDL is best-effort and fully reported
            result["errors"].append({"name": entry["name"], "error": str(exc)})
    if result["errors"]:
        result["status"] = "error"
    return result


# ---------------------------------------------------------------------------
# 3. load model
# ---------------------------------------------------------------------------
def _percentile(sorted_values, p):
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = (len(sorted_values) - 1) * p
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return float(sorted_values[low])
    return float(sorted_values[low] + (rank - low) * (sorted_values[high] - sorted_values[low]))


def _normalize_samples(samples):
    if not isinstance(samples, (list, tuple)):
        raise PerformanceError("samples_invalid", "samples 必须是样本列表", 400)
    if len(samples) > MAX_SAMPLES:
        raise PerformanceError("sample_limit_exceeded",
                               "样本数 %d 超过 %d 上限" % (len(samples), MAX_SAMPLES), 400,
                               {"max_samples": MAX_SAMPLES})
    out = []
    for item in samples:
        if isinstance(item, dict):
            operation, duration = item.get("operation"), item.get("duration_ms")
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            operation, duration = item
        elif type(item) in (int, float) and not isinstance(item, bool):
            operation, duration = "unspecified", item
        else:
            raise PerformanceError("sample_invalid", "样本格式无效", 400)
        operation = str(operation).strip() if operation not in (None, "") else "unspecified"
        if (type(duration) not in (int, float) or isinstance(duration, bool)
                or not math.isfinite(duration) or duration < 0):
            raise PerformanceError("sample_invalid", "样本耗时必须是非负有限数值", 400)
        out.append((operation, float(duration)))
    return out


def measure(tenant, service, *, samples, target_p95_ms, target_p99_ms, now):
    """Compute p50/p95/p99 by linear interpolation and compare with targets.

    Latencies come from the caller; this module never claims real hardware runs.
    """
    normalized = _normalize_samples(samples)
    if not normalized:
        raise PerformanceError("samples_required", "至少需要 1 个延迟样本", 400)
    if type(target_p95_ms) not in (int, float) or not math.isfinite(target_p95_ms) or target_p95_ms < 0:
        raise PerformanceError("invalid_target", "target_p95_ms 必须是非负有限数值", 400)
    if type(target_p99_ms) not in (int, float) or not math.isfinite(target_p99_ms) or target_p99_ms < 0:
        raise PerformanceError("invalid_target", "target_p99_ms 必须是非负有限数值", 400)
    values = sorted(duration for _, duration in normalized)
    p50, p95, p99 = (_percentile(values, 0.50), _percentile(values, 0.95),
                     _percentile(values, 0.99))
    pass_p95, pass_p99 = p95 <= target_p95_ms, p99 <= target_p99_ms
    operations = sorted({op for op, _ in normalized})
    return {
        "status": "ok" if pass_p95 and pass_p99 else "fail",
        "tenant": tenant,
        "service": service or UNKNOWN,
        "measured_at": now,
        "sample_count": len(normalized),
        "max_samples": MAX_SAMPLES,
        "distinct_operations": operations,
        "distinct_operation_count": len(operations),
        "p50_ms": p50, "p95_ms": p95, "p99_ms": p99,
        "target_p95_ms": float(target_p95_ms), "target_p99_ms": float(target_p99_ms),
        "pass_p95": pass_p95, "pass_p99": pass_p99,
        "environment": "local-substitute",
        "environment_note": ("延迟样本由调用方提供，本地未进行真实压测；"
                             "hardware/os/data_volume 需由真实环境补充，当前为 unknown。"),
        "hardware": UNKNOWN, "os": UNKNOWN, "data_volume": UNKNOWN,
        "source": "caller_supplied_samples",
        "percentile_method": "linear-interpolation (rank=(n-1)*p)",
    }


# ---------------------------------------------------------------------------
# 4. concurrency conflicts (expected_version CAS + request_id replay)
# ---------------------------------------------------------------------------
def _fingerprint(action, tenant, payload):
    body = {k: v for k, v in payload.items()
            if k not in ("expected_version", "request_id")}
    raw = json.dumps({"action": action, "tenant": tenant, "body": body},
                     sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cas_update(repo, tenant, kind, external, data, user, *, expected_version,
               request_id=None, now=None, action="perf_cas_probe"):
    """CAS write on a Pilot-like repository (``get``/``put`` facade).

    ``repo`` is the repository facade used by sibling Stage 15 modules: a Pilot
    exposing ``get``/``put`` backed by temporary SQLite.  Reads and writes go
    through that facade only.  Version starts at 1 for a new object.
    """
    if not hasattr(repo, "get") or not hasattr(repo, "put"):
        raise PerformanceError("repo_unsupported", "CAS 需要 Pilot 风格的 get/put 仓库", 400)
    if type(expected_version) is not int or expected_version < 1:
        raise PerformanceError("invalid_version", "expected_version 必须是正整数", 400)
    if not isinstance(data, dict):
        raise PerformanceError("invalid_data", "data 必须是对象", 400)
    current = repo.get(tenant, kind, external)
    fingerprint = _fingerprint(action, tenant, data)
    if request_id and current and current.get("request_id") == request_id:
        if current.get("request_fingerprint") not in (None, fingerprint):
            raise PerformanceError("idempotency_conflict", "请求 ID 已用于其他内容", 409,
                                   {"request_id": request_id})
        return {"status": "ok", "replayed": True, "version": current.get("version", 1),
                "request_id": request_id, "row": current}
    version = current.get("version", 1) if current else 1
    if expected_version != version:
        raise PerformanceError("version_conflict", "记录已更新，请刷新后重试", 409,
                               {"current_version": version, "expected_version": expected_version})
    body = dict(data)
    body.update({
        "version": version + 1,
        "request_id": request_id,
        "request_fingerprint": fingerprint,
        "created": now if now is not None else body.get("created"),
        "cas_history": (list((current or {}).get("cas_history") or []) +
                        [{"action": action, "ts": now, "actor": user,
                          "from_version": version}]),
    })
    lock = getattr(repo, "lock", None)
    repo_platform = getattr(repo, "platform", None)
    repo_repo = getattr(repo_platform, "repo", None)
    transaction = getattr(repo_repo, "transaction", None)
    if lock is not None and transaction is not None:
        with lock, transaction():
            written = repo.put(tenant, kind, external, body, user)
    else:
        written = repo.put(tenant, kind, external, body, user)
    return {"status": "ok", "replayed": False, "version": written.get("version", version + 1),
            "request_id": request_id, "row": written}


# ---------------------------------------------------------------------------
# 5. capacity report
# ---------------------------------------------------------------------------
LIMITATIONS = [
    "environment=local-substitute：未测量真实硬件、操作系统、网络与数据量；hardware/os/data_volume 保持 unknown，需真实环境补充。",
    "延迟样本由调用方提供，本地未进行真实压测或 Prometheus/MySQL 查询；P95/P99 为线性插值估计。",
    "有界查询依赖 pilot.rows 的 SQL LIMIT 与本模块 limit/max_limit 双层上限；未执行真实 EXPLAIN 或慢查询日志分析。",
    "索引建议仅为数据；apply_local_indexes 只对本地 SQLite 生效，不对真实 MySQL 执行 DDL。",
    "中心化接线（api.py/ext.py/sre_pilot.py）由 lead 负责，本模块只在实例级测试 shim 中被分派。",
    "未声明服务/来源/样本规模或 P95/P99 目标时，对应字段为 unknown，不以 0 或成功替代。",
]


def report(tenant, payload, now, pilot=None, platform=None):
    """One evidence dict combining load model, bounded stats and index plan."""
    payload = payload or {}
    service = payload.get("service") or UNKNOWN
    source = payload.get("source") or UNKNOWN
    sample_scale = payload.get("sample_scale") or UNKNOWN
    samples = payload.get("samples")
    measurement = {
        "status": UNKNOWN,
        "reason": "缺少样本或 P95/P99 目标，未生成负载结论",
        "environment": "local-substitute", "hardware": UNKNOWN,
        "os": UNKNOWN, "data_volume": UNKNOWN,
    }
    if samples is not None and payload.get("target_p95_ms") is not None \
            and payload.get("target_p99_ms") is not None:
        measurement = measure(tenant, service, samples=samples,
                              target_p95_ms=payload["target_p95_ms"],
                              target_p99_ms=payload["target_p99_ms"], now=now)
    bounds = {"status": UNKNOWN, "reason": "未提供 pilot，未执行有界查询"}
    if pilot is not None:
        limit = payload.get("query_limit", 200)
        try:
            rows, truncated = bounded_rows(pilot, tenant, "sample", service,
                                           limit=limit if type(limit) is int else 200,
                                           max_limit=payload.get("query_max_limit") or DEFAULT_MAX_LIMIT)
            bounds = {"status": "ok", "returned_rows": len(rows), "truncated": truncated,
                      "limit": min(limit, payload.get("query_max_limit") or DEFAULT_MAX_LIMIT),
                      "kind": "sample", "service": service}
        except (PerformanceError, ValueError) as exc:
            bounds = {"status": UNKNOWN, "reason": str(exc)}
    overall = measurement.get("status", UNKNOWN)
    if overall not in ("ok", "fail"):
        overall = UNKNOWN
    return {
        "status": overall,
        "tenant": tenant,
        "service": service,
        "source": source,
        "sample_scale": sample_scale,
        "now": now,
        "measurement": measurement,
        "bounded_queries": bounds,
        "indexes": index_plan(),
        "index_count": len(index_plan()),
        "environment": "local-substitute",
        "hardware": UNKNOWN, "os": UNKNOWN, "data_volume": UNKNOWN,
        "limitations": list(LIMITATIONS),
    }


class PerformanceService:
    """Stage 26 service bound to a Pilot instance (fixed clock in tests)."""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or getattr(pilot, "platform", None)
        self.clock = clock or getattr(pilot, "clock", None) or (lambda: 0.0)

    def _require(self, user, perm):
        iam = getattr(self.platform, "iam", None) if self.platform else None
        if iam is not None and not iam.check(user, perm):
            raise PerformanceError("permission_denied", "无权限：%s" % perm, 403,
                                   {"permission": perm})

    def measure(self, tenant, service, *, samples, target_p95_ms, target_p99_ms, now=None):
        return measure(tenant, service, samples=samples, target_p95_ms=target_p95_ms,
                       target_p99_ms=target_p99_ms,
                       now=self.clock() if now is None else now)

    def report(self, tenant, payload, now=None):
        return report(tenant, payload, self.clock() if now is None else now,
                      pilot=self.pilot, platform=self.platform)

    def handle(self, method, action, tenant, user, payload, now):
        payload = payload or {}
        if action not in ROUTES:
            raise PerformanceError("unknown_action", "未知性能动作", 404)
        if action == "perf_index_plan":
            if method != "GET":
                raise PerformanceError("method_not_allowed", "perf_index_plan 仅支持 GET", 400)
            # Reads via pilot are open; no fabricated fine-grained gate for viewers.
            indexes = index_plan()
            return {"status": "ok", "indexes": indexes, "count": len(indexes),
                    "environment": "local-substitute"}
        if method != "POST":
            raise PerformanceError("method_not_allowed", "%s 仅支持 POST" % action, 400)
        if action in MUTATIONS:
            self._require(user, "sre_source:configure")
        if action == "perf_indexes_apply":
            repo = getattr(self.platform, "repo", None) if self.platform else None
            return apply_local_indexes(repo)
        if action == "perf_measure":
            try:
                return self.measure(tenant, payload.get("service"),
                                    samples=payload.get("samples"),
                                    target_p95_ms=payload.get("target_p95_ms"),
                                    target_p99_ms=payload.get("target_p99_ms"), now=now)
            except PerformanceError as exc:
                return {"status": "error", "code": exc.code,
                        "error": str(exc), "details": exc.details}
        if action == "perf_report":
            return self.report(tenant, payload, now)
        if action == "perf_cas_probe":
            try:
                return cas_update(
                    self.pilot, tenant, payload.get("kind") or "perf_probe",
                    payload.get("external") or payload.get("id"),
                    payload.get("data") or {}, user,
                    expected_version=payload.get("expected_version"),
                    request_id=payload.get("request_id"), now=now, action=action)
            except PerformanceError as exc:
                return {"status": "error", "code": exc.code,
                        "error": str(exc), "details": exc.details}
        raise PerformanceError("unknown_action", "未知性能动作", 404)
