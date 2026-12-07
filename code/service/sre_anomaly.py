"""阶段32 异常检测与趋势告警 —— 仅基于真实 SLI 样本的可复算分析。

本模块是**只读分析器**：不写入任何业务事实、不产生告警副作用、不执行
任何外部 I/O。所有输入只来自 pilot.rows(tenant, "sample") 中已落库的真实
样本；缺少历史时返回 status="unknown"，绝不臆造异常点或趋势。

算法（确定性，同输入同输出）：
- detect：以每天一个聚合点计算质量百分比（good/total），取窗口内除最后
  一点外的历史点作为基线（均值 mu、样本标准差 sigma，n-1 分母），对最后
  一点算 z=(x-mu)/sigma；sigma=0 时退化为 |x-mu| 的绝对偏差判定。
- trend：对上述每日质量序列做最小二乘（OLS）拟合 y=a+b*t，报告斜率 b
  （百分点/天）与 t 统计量；斜率超过阈值且方向与劣化一致时置 change=true。
- 阈值为整数百分点（或 z 倍数），全部作为响应字段回显，便于复算。

阶段10燃尽（pilot.evaluate / burn 策略）与本模块的每日质量基线是**不同
口径**：report 中并列展示，明确不得混用。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import OrderedDict

UNKNOWN = "unknown"
OK = "ok"
DAY = 86400
MIN_DAYS = 14          # 历史跨度下限（天）
MIN_SAMPLES = 7        # 样本条数下限
MIN_COVERAGE = 0.7     # 有样本天数 / 窗口天数 下限
DEFAULT_WINDOW = 15    # 默认分析窗口（天）：15 个日点覆盖 14 天完整跨度
DEFAULT_Z_THRESHOLD = 3.0
DEFAULT_SLOPE_THRESHOLD = 0.5  # 百分点/天
ROUND_DIGITS = 4

WRITE_ACTIONS = ("anomaly_detect", "anomaly_trend")
READ_ACTIONS = ("anomaly_report",)
# detect/trend 为 POST 写语义（按任务契约写权限），但本质是只读分析。
ALL_ACTIONS = WRITE_ACTIONS + READ_ACTIONS

LIMITATIONS = [
    "输入仅来自已落库的真实 SLI 样本 pilot_sample；缺数据一律 unknown，不臆造异常点",
    "本环境未接入 Prometheus/真实生产监控；不执行外部查询或告警投递",
    "detect/trend 为可复算的本地分析，未与任何线上告警系统联动",
    "阶段10燃尽(burn)与阶段32每日质量基线口径不同，report 并列展示，禁止混用",
]

_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,120}\Z")


class AnomalyError(ValueError):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}


def _ident(value, field):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise AnomalyError("invalid_" + field, "%s 必须为 1-120 位合法标识" % field)
    return value


def _integer(value, field, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise AnomalyError("invalid_" + field, "%s 必须为 [%d, %d] 内的整数" % (field, low, high))
    return value


def _threshold(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise AnomalyError("invalid_" + field, "%s 必须为正数" % field)
    return float(value)


def _fingerprint(payload):
    body = {k: v for k, v in payload.items() if k not in ("request_id", "user")}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _r(value):
    result = round(value, ROUND_DIGITS)
    return 0.0 if result == 0 else result


class AnomalyService:
    """基于真实样本的确定性异常/趋势分析（只读，不写业务事实）。"""

    def __init__(self, pilot, platform=None, clock=None):
        self.pilot = pilot
        self.platform = platform if platform is not None else getattr(pilot, "platform", None)
        self.clock = clock if clock is not None else getattr(pilot, "clock", lambda: 0.0)

    # ---------- 输入回源 ----------
    def _samples(self, tenant, service, sli, now, window):
        """返回 (points, coverage, span_days, sample_count)。points 按天升序。

        每天聚合质量 = 100*good/total；同一天多条样本先合并 total/good。
        coverage = 有样本天数 / window；span = last_ts - first_ts（秒）。
        """
        since = now - window * DAY - 1  # 右开区间：显式排除窗口起点之前的样本
        rows = self.pilot.rows(tenant, "sample", service, since=since, until=now + 1)
        eligible = [r for r in rows if r.get("sli") == sli
                    and isinstance(r.get("ts"), (int, float))
                    and now - window * DAY < r["ts"] <= now
                    and isinstance(r.get("total"), int) and isinstance(r.get("good"), int)
                    and r["total"] > 0 and 0 <= r["good"] <= r["total"]]
        by_day = OrderedDict()
        for r in eligible:
            day = int((now - r["ts"]) // DAY)  # 0=今天
            agg = by_day.setdefault(day, {"total": 0, "good": 0})
            agg["total"] += r["total"]
            agg["good"] += r["good"]
        points = [{"day": -d, "ts": _r(now - d * DAY),
                   "value": _r(100.0 * a["good"] / a["total"]),
                   "total": a["total"], "good": a["good"]}
                  for d, a in sorted(by_day.items(), reverse=True)]
        coverage = _r(len(points) / float(window))
        span_days = _r((points[-1]["ts"] - points[0]["ts"]) / DAY) if len(points) >= 2 else 0.0
        return points, coverage, span_days, len(eligible)

    def _history_reason(self, points, coverage, span_days, count, window):
        reasons = []
        if count < MIN_SAMPLES:
            reasons.append("样本数 %d < %d" % (count, MIN_SAMPLES))
        if len(points) < MIN_DAYS:
            reasons.append("历史跨度 %.4f 天 < %d 天" % (span_days, MIN_DAYS))
        if coverage < MIN_COVERAGE:
            reasons.append("覆盖率 %.4f < %.2f" % (coverage, MIN_COVERAGE))
        if len(points) < 3:
            reasons.append("可分析日序列不足 3 点")
        return "; ".join(reasons)

    # ---------- 算法 ----------
    @staticmethod
    def _zscore(values, z_threshold):
        """最后一点相对前面基线的 z-score；sigma=0 时退化为绝对偏差判定。"""
        history = values[:-1]
        x = values[-1]
        n = len(history)
        mu = sum(history) / n
        variance = sum((v - mu) ** 2 for v in history) / (n - 1) if n >= 2 else 0.0
        sigma = math.sqrt(variance)
        if sigma > 0:
            z = (x - mu) / sigma
            score = abs(z)
            anomalous = score >= z_threshold
            baseline = mu
            formula = "z=(x-mu)/sigma, sigma^2=sum((v-mu)^2)/(n-1)"
        else:
            z = None
            score = abs(x - mu)
            anomalous = score >= z_threshold
            baseline = mu
            formula = "sigma=0 退化为 |x-mu| 绝对偏差判定"
        return {"baseline": _r(baseline), "z": None if z is None else _r(z),
                "score": _r(score), "anomalous": anomalous, "formula": formula}

    @staticmethod
    def _ols(points, slope_threshold):
        """对 (t, value) 做最小二乘，返回斜率与截距。t 为距首个采样点的天数。"""
        xs = [float(p["day"] - points[0]["day"]) for p in points]
        ys = [float(p["value"]) for p in points]
        n = len(xs)
        mx = sum(xs) / n
        my = sum(ys) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        slope = sxy / sxx if sxx > 0 else 0.0
        intercept = my - slope * mx
        residuals = [y - (intercept + slope * x) for x, y in zip(xs, ys)]
        sse = sum(r * r for r in residuals)
        # 斜率标准误（t 检验自由度 n-2），样本不足时为 None。
        stderr = math.sqrt(sse / (n - 2) / sxx) if n >= 3 and sxx > 0 and sse >= 0 else None
        tstat = slope / stderr if stderr and stderr > 0 else (0.0 if slope == 0 else None)
        degrading = slope <= -slope_threshold
        improving = slope >= slope_threshold
        return {"slope": _r(slope), "intercept": _r(intercept),
                "slope_stderr": None if stderr is None else _r(stderr),
                "t_stat": None if tstat is None else _r(tstat),
                "change": degrading or improving,
                "direction": "degrading" if degrading else "improving" if improving else "stable",
                "formula": "y=a+b*t, b=sum((x-xbar)(y-ybar))/sum((x-xbar)^2), a=ybar-b*xbar"}

    # ---------- 动作 ----------
    def detect(self, tenant, payload, now, user=None):
        service = _ident(payload.get("service"), "service")
        sli = _ident(payload.get("sli", "availability"), "sli")
        window = _integer(payload.get("window", DEFAULT_WINDOW), "window", MIN_DAYS, 90)
        z_threshold = _threshold(payload.get("z_threshold", DEFAULT_Z_THRESHOLD), "z_threshold")
        points, coverage, span_days, count = self._samples(tenant, service, sli, now, window)
        base = {"action": "anomaly_detect", "tenant": tenant, "service": service, "sli": sli,
                "window": window, "method": "daily_quality_zscore",
                "threshold": {"z": z_threshold}, "source": "pilot_sample",
                "sample_count": count, "coverage": coverage, "span_days": span_days,
                "requirements": {"min_days": MIN_DAYS, "min_samples": MIN_SAMPLES,
                                 "min_coverage": MIN_COVERAGE},
                "ts": now, "limitations": LIMITATIONS}
        reason = self._history_reason(points, coverage, span_days, count, window)
        if reason:
            return dict(base, status=UNKNOWN, reason=reason, anomalies=[],
                        points=points, fingerprint=_fingerprint(payload))
        values = [p["value"] for p in points]
        stat = self._zscore(values, z_threshold)
        anomalies = []
        if stat["anomalous"]:
            p = points[-1]
            anomalies.append({"ts": p["ts"], "value": p["value"], "baseline": stat["baseline"],
                              "z": stat["z"], "score": stat["score"],
                              "reason": "偏差 %.4f 达到阈值 %.4f（%s）" % (stat["score"], z_threshold, stat["formula"])})
        return dict(base, status=OK, reason=None, anomalies=anomalies, points=points,
                    baseline=stat["baseline"], z=stat["z"], score=stat["score"],
                    formula=stat["formula"], fingerprint=_fingerprint(payload))

    def trend(self, tenant, payload, now, user=None):
        service = _ident(payload.get("service"), "service")
        sli = _ident(payload.get("sli", "availability"), "sli")
        window = _integer(payload.get("window", DEFAULT_WINDOW), "window", MIN_DAYS, 90)
        slope_threshold = _threshold(payload.get("slope_threshold", DEFAULT_SLOPE_THRESHOLD), "slope_threshold")
        points, coverage, span_days, count = self._samples(tenant, service, sli, now, window)
        base = {"action": "anomaly_trend", "tenant": tenant, "service": service, "sli": sli,
                "window": window, "method": "daily_quality_ols",
                "threshold": {"slope_per_day_percentage_points": slope_threshold},
                "source": "pilot_sample", "sample_count": count, "coverage": coverage,
                "span_days": span_days,
                "requirements": {"min_days": MIN_DAYS, "min_samples": MIN_SAMPLES,
                                 "min_coverage": MIN_COVERAGE},
                "ts": now, "limitations": LIMITATIONS}
        reason = self._history_reason(points, coverage, span_days, count, window)
        if reason:
            return dict(base, status=UNKNOWN, reason=reason, change=False,
                        points=points, fingerprint=_fingerprint(payload))
        stat = self._ols(points, slope_threshold)
        return dict(base, status=OK, reason=None, points=points, **stat,
                    fingerprint=_fingerprint(payload))

    def report(self, tenant, payload, now, user=None):
        detect = self.detect(tenant, payload, now, user)
        trend = self.trend(tenant, payload, now, user)
        return {"action": "anomaly_report", "tenant": tenant, "ts": now,
                "detect": detect, "trend": trend,
                "status": OK if detect.get("status") == OK and trend.get("status") == OK else UNKNOWN,
                "stage10_burn_comparison": {
                    "note": "阶段10燃尽以短/长窗口错误预算消耗率判定；阶段32以每日质量基线判定，口径不同不得混用",
                    "burn_source": "pilot.evaluate / pilot_sample",
                    "trend_source": "sre_anomaly.daily_quality_ols",
                },
                "limitations": LIMITATIONS}

    # ---------- 分发 ----------
    def handle(self, method, action, tenant, user, payload, now=None):
        payload = dict(payload or {})
        # GET query 经 ext.py 解析为 {key: [value, ...]}；单层单值展平为标量。
        payload = {k: (v[0] if isinstance(v, (list, tuple)) and len(v) == 1 else v)
                   for k, v in payload.items()}
        if method not in ("GET", "POST"):
            raise AnomalyError("invalid_method", "不支持的 HTTP 方法")
        if action not in ALL_ACTIONS:
            raise AnomalyError("unknown_action", "未知异常检测动作", 404)
        iam = getattr(self.platform, "iam", None) if self.platform is not None else None
        if action in WRITE_ACTIONS:
            if iam is None or not iam.check(user, "sre_source:configure"):
                raise AnomalyError("permission_denied", "无异常检测写入权限", 403)
            payload["user"] = user  # 载荷身份不得覆盖会话身份
        else:
            if iam is None or not (iam.check(user, "sre_health:read") or iam.check(user, "sre:*")):
                raise AnomalyError("permission_denied", "无异常检测读取权限", 403)
        when = self.clock() if now is None else now
        if action == "anomaly_detect":
            return self.detect(tenant, payload, when, user)
        if action == "anomaly_trend":
            return self.trend(tenant, payload, when, user)
        if action == "anomaly_report":
            return self.report(tenant, payload, when, user)
        raise AnomalyError("unknown_action", "未知异常检测动作", 404)
