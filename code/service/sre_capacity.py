"""Stage 21 — capacity and saturation analysis over *real* historical samples.

All figures are recomputed from the supplied event rows.  Predictions are
emitted only when there is enough genuine history with adequate coverage, and
are always accompanied by a confidence band.  This module never scales or
mutates anything — it is analysis only.
"""
import math

DAY = 86400


class CapacityError(ValueError):
    """Invalid analysis request."""


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def bucketize(samples, *, now, days, bucket_seconds):
    """Aggregate samples into fixed, aligned buckets; return series + coverage."""
    if type(days) is not int or not 1 <= days <= 180:
        raise CapacityError("分析窗口须为1–180天")
    if type(bucket_seconds) is not int or bucket_seconds not in (300, 900, 3600, 21600, 86400):
        raise CapacityError("桶粒度不合法")
    start = now - days * DAY
    count = int(math.ceil(days * DAY / bucket_seconds))
    totals = [0] * count
    goods = [0] * count
    seen = [False] * count
    for row in samples:
        ts = row.get("ts")
        total = row.get("total")
        good = row.get("good", 0)
        if not _finite(ts) or not _finite(total) or total < 0:
            continue
        if ts <= start or ts > now:
            continue
        idx = int((ts - start) // bucket_seconds)
        if idx < 0 or idx >= count:
            continue
        totals[idx] += total
        goods[idx] += good if _finite(good) else 0
        seen[idx] = True
    coverage = (sum(seen) / count) if count else 0.0
    series = [{"index": i, "total": totals[i], "good": goods[i],
               "rate": totals[i] / bucket_seconds, "observed": seen[i]}
              for i in range(count)]
    return {"series": series, "coverage": coverage, "buckets": count,
            "bucket_seconds": bucket_seconds, "from": start, "to": now}


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * pct
    low = int(math.floor(pos))
    high = int(math.ceil(pos))
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def water_level(agg, capacity=None):
    """Peak/mean/p95 request rate and utilization against a declared capacity."""
    rates = [b["rate"] for b in agg["series"] if b["observed"]]
    peak = max(rates) if rates else 0.0
    mean = (sum(rates) / len(rates)) if rates else 0.0
    p95 = _percentile(rates, 0.95)
    result = {
        "peak_rate_per_second": round(peak, 6),
        "mean_rate_per_second": round(mean, 6),
        "p95_rate_per_second": None if p95 is None else round(p95, 6),
        "observed_buckets": len(rates),
        "coverage": round(agg["coverage"], 6),
    }
    if capacity is not None:
        if not _finite(capacity) or capacity <= 0:
            raise CapacityError("容量上限须为正数")
        result["capacity_per_second"] = capacity
        result["peak_utilization"] = round(peak / capacity, 6)
        result["headroom_per_second"] = round(capacity - peak, 6)
        result["saturated"] = peak >= capacity
    else:
        result["capacity_per_second"] = None
        result["peak_utilization"] = None
        result["headroom_per_second"] = None
        result["saturated"] = None
    return result


def daily_totals(agg):
    """Collapse buckets into per-day totals (only days with observations)."""
    by_day = {}
    secs = agg["bucket_seconds"]
    for b in agg["series"]:
        if not b["observed"]:
            continue
        day = int(b["index"] * secs // DAY)
        by_day[day] = by_day.get(day, 0) + b["total"]
    return sorted(by_day.items())


def trend_and_forecast(agg, *, forecast_days=7, min_history_days=14,
                       min_coverage=0.7, min_points=7):
    """OLS trend + confidence band, or an explicit 'insufficient history' result.

    Prediction uses only observed days from the real history.  Confidence band
    is the residual standard error scaled by a 95% z-approximation, which is
    deterministic and recomputable from the returned inputs.
    """
    if type(forecast_days) is not int or not 1 <= forecast_days <= 90:
        raise CapacityError("预测天数须为1–90")
    days = daily_totals(agg)
    distinct = len(days)
    if distinct < min_history_days or agg["coverage"] < min_coverage or distinct < min_points:
        return {
            "prediction": None,
            "reason": "历史不足或覆盖不足，不产出预测",
            "observed_days": distinct,
            "coverage": round(agg["coverage"], 6),
            "required_days": min_history_days,
            "required_coverage": min_coverage,
        }
    xs = [float(d) for d, _ in days]
    ys = [float(v) for _, v in days]
    n = len(xs)
    xbar = sum(xs) / n
    ybar = sum(ys) / n
    sxx = sum((x - xbar) ** 2 for x in xs)
    if sxx <= 0:
        return {"prediction": None, "reason": "时间跨度不足，不产出预测",
                "observed_days": distinct, "coverage": round(agg["coverage"], 6)}
    sxy = sum((x - xbar) * (y - ybar) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = ybar - slope * xbar
    residuals = [y - (intercept + slope * x) for x, y in zip(xs, ys)]
    sse = sum(r * r for r in residuals)
    resid_std = math.sqrt(sse / (n - 2)) if n > 2 else 0.0
    margin = 1.96 * resid_std
    last_day = int(max(xs))
    forecast = []
    for step in range(1, forecast_days + 1):
        day = last_day + step
        point = intercept + slope * day
        forecast.append({
            "day_index": day,
            "predicted_total": round(point, 3),
            "low": round(point - margin, 3),
            "high": round(point + margin, 3),
        })
    return {
        "prediction": forecast,
        "reason": None,
        "observed_days": distinct,
        "coverage": round(agg["coverage"], 6),
        "slope_per_day": round(slope, 6),
        "intercept": round(intercept, 6),
        "residual_std": round(resid_std, 6),
        "confidence_z": 1.96,
        "method": "ordinary_least_squares",
        "recomputable": True,
    }


def analyze(samples, *, now, days=30, bucket_seconds=3600, capacity=None,
            forecast_days=7, min_history_days=14, min_coverage=0.7):
    """Full capacity analysis. ``samples`` are real event rows from the repo."""
    agg = bucketize(samples, now=now, days=days, bucket_seconds=bucket_seconds)
    level = water_level(agg, capacity=capacity)
    forecast = trend_and_forecast(
        agg, forecast_days=forecast_days, min_history_days=min_history_days,
        min_coverage=min_coverage)
    return {
        "window": {"from": agg["from"], "to": agg["to"], "days": days},
        "bucket_seconds": bucket_seconds,
        "sample_count": len(samples),
        "water_level": level,
        "trend": forecast,
        "auto_scaling": False,
        "action": "analysis_only",
    }
