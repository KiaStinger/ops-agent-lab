"""Read-only comparison of two historical latency windows in the Compose lab."""
import argparse
import json
import os
import time
from urllib.error import URLError

from investigate import CHECKS, query

P95, _, LIMIT, _ = CHECKS["HighLatency"]
WINDOW = 300
UP = 'up{job="backend-service"}'
COUNT = 'work_duration_ms_count{job="backend-service"}'


def sample(url, end, seconds=WINDOW):
    """Use one evaluation instant for all signals. Short windows are for smoke tests."""
    span = f"[{seconds}s]"
    expressions = {
        "targets": f"count(count_over_time({UP}{span}))",
        "scrapes": f"min(count_over_time({UP}{span}))",
        "up": f"min(min_over_time({UP}{span}))",
        "age": f"time() - min(timestamp({UP}))",
        "resets": f"sum(resets({COUNT}{span}))",
        "requests": f"sum(increase({COUNT}{span}))",
        "recent": f"sum(increase({COUNT}[20s]))",
        "p95_ms": P95.replace("[5m]", span),
    }
    try:
        return {key: query(url, expr, end)[0] for key, expr in expressions.items()}
    except (OSError, URLError, ValueError, TypeError, KeyError, IndexError):
        return {}


def quality(data, seconds):
    if not data:
        return "query_failed"
    if (data["targets"] != 1 or data["up"] != 1 or data["age"] is None
            or data["age"] > 10 or (data["scrapes"] or 0) < seconds // 5 - 1):
        return "unreliable_scrape"
    if (data["requests"] or 0) < 100 or not data["recent"]:
        return "insufficient_traffic"
    if data["resets"] != 0 or data["p95_ms"] is None:
        return "unreliable_histogram"
    return "valid"


def compare(url, before, after, seconds=WINDOW):
    if before < seconds or after - before < seconds or after > time.time():
        raise ValueError("expected two complete, non-overlapping past windows")
    report = {"seconds": seconds, "limit_ms": LIMIT, "result": "unknown"}
    for key, end in (("before", before), ("after", after)):
        data = sample(url, end, seconds)
        report[key] = {"end": end, "quality": quality(data, seconds), **data}
    first, last = report["before"], report["after"]
    if first["quality"] == last["quality"] == "valid":
        if first["p95_ms"] <= LIMIT:
            report["result"] = "no_initial_breach"
        elif last["p95_ms"] > LIMIT:
            report["result"] = "still_high"
        else:
            report["result"] = "recovered"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=int, help="end of baseline window (Unix seconds)")
    parser.add_argument("after", type=int, help="end of follow-up window (Unix seconds)")
    args = parser.parse_args()
    try:
        result = compare(os.getenv("PROMETHEUS_URL", "http://localhost:9090"), args.before, args.after)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return 0 if result["result"] == "recovered" else 1


if __name__ == "__main__":
    raise SystemExit(main())
