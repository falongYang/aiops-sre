"""Calendar-month reliability summaries from source events."""
from datetime import datetime, timezone
import re


def month_window(value, now):
    current = datetime.fromtimestamp(now, timezone.utc)
    if not value:
        value = current.strftime("%Y-%m")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
        raise ValueError("月份格式应为 YYYY-MM")
    year, month = map(int, value.split("-"))
    if not 1970 <= year <= current.year or not 1 <= month <= 12:
        raise ValueError("无效月份")
    start = datetime(year, month, 1, tzinfo=timezone.utc).timestamp()
    if start > now:
        raise ValueError("无法查询未来月份")
    next_month = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=timezone.utc)
    return value, start, min(now, next_month.timestamp())


def review_incidents(incidents, start, end):
    opened = restored = 0
    acknowledgements, recoveries, pending = [], [], []
    for incident in incidents:
        timeline = {entry["state"]: entry["ts"]
                    for entry in incident["timeline"] if entry["ts"] < end and not entry.get("event")}
        origin = timeline.get("open")
        if origin is not None and origin >= start:
            opened += 1
            if "acknowledged" in timeline:
                acknowledgements.append(timeline["acknowledged"] - origin)
            if "resolved" in timeline:
                restored += 1
                recoveries.append(timeline["resolved"] - origin)
        if "closed" in timeline:
            for action in incident["actions"]:
                if action.get("created_at", 0) >= end:
                    continue
                completed = action.get("completed_at")
                if completed is None or completed >= end:
                    pending.append({"incident": incident["ref"], "owner": action["owner"],
                                    "action": action["action"], "due": action["due"],
                                    "overdue": action["due"] < end})
    pending.sort(key=lambda item: item["due"])
    return {"opened": opened, "restored": restored, "pending": len(pending),
            "overdue": sum(item["overdue"] for item in pending),
            "mean_ack_seconds": sum(acknowledgements) / len(acknowledgements) if acknowledgements else None,
            "mean_restore_seconds": sum(recoveries) / len(recoveries) if recoveries else None,
            "pending_actions": pending}


def review_slis(samples, targets, minimum):
    counts = {key: [0, 0] for key in targets}
    for row in samples:
        if row["sli"] in counts:
            counts[row["sli"]][0] += row["good"]
            counts[row["sli"]][1] += row["total"]
    results = {}
    for key, target in targets.items():
        good, total = counts[key]
        results[key] = {
            "target": target, "total": total, "bad": total - good,
            "actual": 100 * good / total if total >= minimum else None,
            "budget_events": total * (1 - target / 100),
        }
    return results


def release_at(event, end):
    outcome = event.get("outcome") or {}
    changed = event.get("outcome_ts", end)
    result = event.copy()
    if outcome.get("failed") and event.get("failed_at", changed) < end:
        result["failed"] = True
    if "recovery_seconds" in outcome and event.get("recovered_at", changed) < end:
        result["recovery_seconds"] = outcome["recovery_seconds"]
    return result
