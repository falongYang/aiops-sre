"""阶段35：容量规划与成本视角（在阶段21之上叠加，只读且不自动扩缩容）。

设计口径（与证据一致，不臆造）：
  * 实测利用率栏完全复用阶段21的 sre_capacity.analyze()/Pilot.capacity_analysis()，
    不重新实现、不修改阶段21模块；置信区间沿用 OLS + 1.96*残差标准差。
  * 成本栏是估算，与实测栏分列；缺单价时不臆造价格/账单，
    value=None / status="unknown" / source="missing"，并带 estimate_is_fact=False
    与「估算，非事实」说明。
  * what-if 场景必须显式给出调用方提供的参数（流量乘数或容量倍率），
    结果标记 scenario="what_if_estimate"，只读、不写任何外部状态。
  * 纯确定性计算：无随机、无 sleep、无网络 I/O；同输入同输出。
  * 跨租户隔离：一律用会话 tenant 读取；载荷中的 tenant/user 身份不采信。
"""
from __future__ import annotations

from collections import OrderedDict

from service import sre_capacity
from service.sre_catalog import CatalogError
from service.sre_pilot import delivery_metrics  # noqa: F401  (reuse established pattern)

OK = "ok"
PARTIAL = "partial"
UNKNOWN = "unknown"
MISSING = "missing"
ESTIMATE_NOTE = "估算，非事实"
ACTION_ANALYSIS = "analysis_only"
SCENARIO_WHAT_IF = "what_if_estimate"
COST_FACTOR_SOURCE = "caller_supplied"
WATER_LEVEL_SOURCE = "stage21_water_level.mean_rate_per_second"
FORECAST_METHOD = "stage21:ordinary_least_squares"
CONFIDENCE_Z = 1.96
LIMITATIONS = [
    "实测利用率回源阶段21容量分析；成本是在其上的估算，与实测分栏，estimate_is_fact=False",
    "缺单价/成本因子时标 unknown，不臆造价格或账单；what-if 参数必须显式提供",
    "只读分析：不自动扩缩容、不修改任何实体、不连接外部计费/容量系统",
    "确定性纯计算：无随机、无 sleep、无网络；同输入同输出",
]


class CapacityCostError(CatalogError):
    """Invalid capacity-cost request."""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(code, message, status, details)


def _positive_number(value, low=0.0, high=1e12):
    return (type(value) in (int, float) and value == value and
            value not in (float("inf"), float("-inf")) and low <= value <= high)


def _round(value, digits=6):
    return round(value, digits) if value is not None else None


def _ratio(value, factor):
    return value * factor


class CapacityCostService:
    """Stage 21 capacity analysis + an overlay of clearly-labelled cost estimates."""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform or getattr(pilot, "platform", None)
        self.clock = clock or getattr(pilot, "clock", None)

    # ---------- validation ----------

    def _validate_service(self, tenant, service):
        """Resolve the service from the session tenant, never from the payload."""
        if not isinstance(service, str) or not service or len(service) > 80:
            raise CapacityCostError("service_not_found", "服务不存在", 404)
        rows = self.pilot.rows(tenant, "service")
        for row in rows:
            if row.get("code") == service or row.get("id") == service:
                return row.get("code") or service
        raise CapacityCostError("service_not_found", "服务不存在", 404)

    @staticmethod
    def _as_int(value):
        """GET query params arrive as strings; coerce an integral string once.

        Non-integral / non-numeric values are returned unchanged so the strict
        type checks below still reject them (missing=unknown, never a guess)."""
        if isinstance(value, str):
            try:
                return int(value)
            except (TypeError, ValueError):
                return value
        return value

    def _as_number(self, value):
        if isinstance(value, str) and value != "":
            try:
                return float(value)
            except (TypeError, ValueError):
                return value
        return value

    def _validate_params(self, payload):
        days = self._as_int(payload.get("days", 30))
        if type(days) is not int or not 1 <= days <= 180:
            raise CapacityCostError("invalid_days", "分析窗口须为1–180天")
        bucket = self._as_int(payload.get("bucket_seconds", 3600))
        if type(bucket) is not int or bucket not in (300, 900, 3600, 21600, 86400):
            raise CapacityCostError("invalid_bucket_seconds", "桶粒度不合法")
        forecast_days = self._as_int(payload.get("forecast_days", 7))
        if type(forecast_days) is not int or not 1 <= forecast_days <= 90:
            raise CapacityCostError("invalid_forecast_days", "预测天数须为1–90")
        capacity = self._as_number(payload.get("capacity"))
        if capacity is not None and not _positive_number(capacity, 0.0, 1e12):
            raise CapacityCostError("invalid_capacity", "容量上限须为正数")
        factor = self._as_number(payload.get("unit_cost_per_request"))
        if factor is not None and not _positive_number(factor, 0.0, 1e12):
            raise CapacityCostError("invalid_cost_factor", "成本因子须为非负数")
        return days, bucket, forecast_days, capacity, factor

    # ---------- measured column: delegate to stage 21 ----------

    def _measured(self, tenant, service, days, bucket, forecast_days, capacity, now):
        # Pilot.capacity_analysis 内部做 days/service 校验；这里复用阶段21 analyze()
        # 的纯函数，保证实测栏与阶段21口径逐字一致（不重算、不改写）。
        samples = self.pilot.rows(tenant, "sample", service,
                                  now - days * sre_capacity.DAY, now + 1)
        analysis = sre_capacity.analyze(
            samples, now=now, days=days, bucket_seconds=bucket,
            capacity=capacity, forecast_days=forecast_days)
        analysis["service"] = service
        analysis["tenant"] = tenant
        analysis["source"] = "stage21_capacity_analysis"
        return analysis, samples

    # ---------- estimated column ----------

    def _cost_estimate(self, measured, factor, scenario_multiplier=1.0):
        water = measured.get("water_level", {})
        mean_rate = water.get("mean_rate_per_second")
        trend = measured.get("trend", {})
        predicted = trend.get("prediction")
        basis = {
            "source": WATER_LEVEL_SOURCE,
            "mean_rate_per_second": mean_rate,
            "forecast_source": FORECAST_METHOD,
            "forecast_days": [p["day_index"] for p in predicted] if predicted else [],
        }
        parameters = {"traffic_multiplier": _round(scenario_multiplier)}
        if factor is None:
            return OrderedDict([
                ("status", UNKNOWN),
                ("source", MISSING),
                ("value", None),
                ("estimate_is_fact", False),
                ("note", ESTIMATE_NOTE),
                ("reason", "缺少单价/成本因子，不臆造成本或账单"),
                ("basis", basis),
                ("factor", {"source": MISSING}),
                ("parameters", parameters),
                ("scenario", None),
            ])

        observed_rate = mean_rate or 0.0
        window_seconds = measured.get("window", {}).get("days", 0) * sre_capacity.DAY
        requests = observed_rate * window_seconds * scenario_multiplier
        total = _round(requests * factor)
        return OrderedDict([
            ("status", OK),
            ("source", COST_FACTOR_SOURCE),
            ("value", total),
            ("currency", "unspecified"),
            ("estimate_is_fact", False),
            ("note", ESTIMATE_NOTE),
            ("basis", basis),
            ("factor", {"source": COST_FACTOR_SOURCE,
                        "unit_cost_per_request": factor}),
            ("parameters", parameters),
            ("scenario", SCENARIO_WHAT_IF if scenario_multiplier != 1.0 else None),
        ])

    def _view(self, tenant, service, days, bucket, forecast_days, capacity, factor,
              multiplier, now, user=None):
        measured, _samples = self._measured(tenant, service, days, bucket,
                                            forecast_days, capacity, now)
        estimated = self._cost_estimate(measured, factor, multiplier)
        excluded = []
        if estimated["status"] == UNKNOWN:
            excluded.append("cost")
        result = OrderedDict([
            ("status", PARTIAL if excluded else OK),
            ("service", service),
            ("tenant", tenant),
            ("action", ACTION_ANALYSIS),
            ("auto_scaling", False),
            ("estimate_is_fact", False),
            ("measured", measured),
            ("estimated", {"cost": estimated,
                           "unit_cost_per_request": factor}),
            ("unit_cost_per_request", factor),
            ("excluded_columns", excluded),
            ("note", "实测利用率与估算成本分栏；估算不是事实"),
            ("limitations", LIMITATIONS),
            ("ts", now),
            ("actor", user),
        ])
        return result

    # ---------- public actions ----------

    def capacity_cost_view(self, tenant, payload, now, user=None):
        service = self._validate_service(tenant, payload.get("service"))
        days, bucket, forecast_days, capacity, factor = self._validate_params(payload)
        return self._view(tenant, service, days, bucket, forecast_days,
                          capacity, factor, 1.0, now, user=user)

    def capacity_cost_scenario(self, tenant, payload, now, user=None):
        service = self._validate_service(tenant, payload.get("service"))
        days, bucket, forecast_days, capacity, factor = self._validate_params(payload)
        # what-if 参数必须显式给出，绝不臆造默认值参与估算。
        multiplier = payload.get("traffic_multiplier")
        if not _positive_number(multiplier, 0.0, 1e6):
            raise CapacityCostError(
                "missing_scenario_parameter",
                "what-if 场景必须显式提供 traffic_multiplier 参数")
        result = self._view(tenant, service, days, bucket, forecast_days,
                            capacity, factor, float(multiplier), now, user=user)
        result["scenario"] = SCENARIO_WHAT_IF
        result["estimate_is_fact"] = False
        result["estimated"]["cost"]["scenario"] = SCENARIO_WHAT_IF
        return result

    def capacity_cost_explain(self, tenant, payload, now):
        return OrderedDict([
            ("status", OK),
            ("tenant", tenant),
            ("confidence_z", CONFIDENCE_Z),
            ("forecast_method", FORECAST_METHOD),
            ("measured_source", "stage21_capacity_analysis"),
            ("missing_policy", "缺单价/成本因子时 value=None / status=unknown / source=missing，不臆造"),
            ("scenario_policy", "what-if 参数必须显式提供；结果标 what_if_estimate，不自动扩缩容"),
            ("estimate_policy", ESTIMATE_NOTE),
            ("auto_scaling", False),
            ("limitations", LIMITATIONS),
            ("ts", now),
        ])

    def capacity_cost_report(self, tenant, payload, now):
        limit = payload.get("limit", 50)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise CapacityCostError("invalid_limit", "limit 须为1–200")
        rows = self.pilot.rows(tenant, "service")
        services = sorted({r.get("code") for r in rows if isinstance(r.get("code"), str)})
        wanted = payload.get("service")
        if wanted not in (None, ""):  # ext.api_get 未提供的 GET 参数填默认空串
            service = self._validate_service(tenant, wanted)
            services = [service] if service in services else []
        items = []
        for service in services[:limit]:
            days, bucket, forecast_days, capacity, factor = self._validate_params(payload)
            view = self._view(tenant, service, days, bucket, forecast_days,
                              capacity, factor, 1.0, now)
            items.append({
                "service": service,
                "status": view["status"],
                "cost_status": view["estimated"]["cost"]["status"],
                "cost_value": view["estimated"]["cost"]["value"],
                "measured_utilization": view["measured"]["water_level"]["peak_utilization"],
                "auto_scaling": False,
            })
        estimated = sum(1 for i in items if i["cost_status"] == OK)
        return OrderedDict([
            ("status", OK),
            ("tenant", tenant),
            ("services", items),
            ("counts", {"estimated": estimated, "unknown": len(items) - estimated}),
            ("action", ACTION_ANALYSIS),
            ("auto_scaling", False),
            ("estimate_is_fact", False),
            ("limitations", LIMITATIONS),
            ("ts", now),
        ])

    # ---------- dispatch ----------

    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        if method not in ("GET", "POST"):
            raise CapacityCostError("invalid_method", "不支持的 HTTP 方法")
        if action not in ACTIONS:
            raise CapacityCostError("unknown_action", "未知容量成本动作", 404)
        iam = getattr(self.platform, "iam", None)
        if iam is None:
            raise CapacityCostError("permission_denied", "缺少 IAM，拒绝容量成本请求", 403)
        if action in WRITE_ACTIONS:
            if method != "POST":
                raise CapacityCostError("invalid_method", action + " 需要 POST")
            if not iam.check(user, "sre_source:configure"):
                raise CapacityCostError("permission_denied", "无容量成本 what-if 权限", 403)
            payload["user"] = user  # 载荷身份不采信，服务端会话身份覆盖
        else:
            if method != "GET":
                raise CapacityCostError("invalid_method", action + " 需要 GET")
            # sre:* 是只读访客实际持有的宽泛通配；IAM 前缀规则下它不匹配
            # sre_health:read，因此显式放行。
            if not (iam.check(user, "sre_health:read") or iam.check(user, "sre:*")):
                raise CapacityCostError("permission_denied", "无容量成本读取权限", 403)
        when = self.clock() if now is None else now
        if action == "capacity_cost_view":
            return self.capacity_cost_view(tenant, payload, when, user=user)
        if action == "capacity_cost_scenario":
            return self.capacity_cost_scenario(tenant, payload, when, user=user)
        if action == "capacity_cost_explain":
            return self.capacity_cost_explain(tenant, payload, when)
        return self.capacity_cost_report(tenant, payload, when)


# 稳定动作清单（供测试与未来中心化接线使用；本模块不改共享文件）。
READ_ACTIONS = ("capacity_cost_view", "capacity_cost_explain", "capacity_cost_report")
WRITE_ACTIONS = ("capacity_cost_scenario",)
ACTIONS = READ_ACTIONS + WRITE_ACTIONS
