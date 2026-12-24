"""Read-only Loki evidence for one lab episode. Never print source log lines."""
import argparse
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from deployments import DEFAULT_DB, history
from investigate import investigate, query, query_path
from receiver import RUNBOOKS, timestamp

LIMIT = 1000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def ns(value):
    delta = datetime.fromisoformat(timestamp(value)) - EPOCH
    return ((delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds) * 1000


def select(records, fingerprint=None, start=None):
    matches = [r for r in records if (not fingerprint or r["fingerprint"] == fingerprint)
               and (not start or timestamp(r["starts_at"]) == timestamp(start))]
    if not matches:
        raise ValueError("no matching episode")
    if len(matches) > 1 and (fingerprint or start):
        raise ValueError("ambiguous episode: specify fingerprint and starts-at")
    return max(matches, key=lambda r: ns(r["starts_at"]))


def logql(project):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("invalid Compose project")
    return ('{compose_service="backend-service",compose_project="' + project + '"}'
            ' | json kind="message", route="path", code="status_code", elapsed="duration_ms"'
            ' | __error__="" | kind="access" | route="/process"'
            ' | line_format "{{.code}} {{.elapsed}}"')


def summarize(payload, start, end):
    data = payload["data"]
    if payload["status"] != "success" or data["resultType"] != "streams":
        raise ValueError("invalid Loki response")
    total = errors = slow = 0
    for stream in data["result"]:
        for stamp, line in stream["values"]:
            if not start <= int(stamp) < end:
                raise ValueError("unexpected timestamp")
            code, duration = line.split()
            code, duration = int(code), float(duration)
            if not (100 <= code <= 599 and math.isfinite(duration) and duration >= 0):
                raise ValueError("invalid access sample")
            total += 1
            errors += code >= 500
            slow += duration > 500
    if not total:
        return {"state": "empty"}
    return {"state": "sample" if total >= LIMIT else "observed",
            "requests": total, "http_5xx": errors, "over_500_ms": slow}


def correlate(record, project, url):
    start = timestamp(record["starts_at"])
    if record["status"] == "resolved":
        end = timestamp(record["ends_at"])
    elif record["status"] == "firing":
        end = datetime.now(timezone.utc).isoformat()
    else:
        raise ValueError("unknown episode state")
    return log_window(record["name"], project, url, start, end)


def log_window(name, project, url, start, end):
    query = logql(project)
    lo, hi = ns(start), ns(end)
    if hi <= lo:
        raise ValueError("empty or reversed interval")
    params = {"query": query, "start": lo, "end": hi, "limit": LIMIT, "direction": "backward"}
    report = {"alert": name, "runbook": RUNBOOKS[name],
              "start": start, "end_exclusive": end, "logql": query, "limit": LIMIT}
    report["loki_path"] = "/loki/api/v1/query_range?" + urlencode(params)
    endpoint = url.rstrip("/") + report["loki_path"]
    try:
        with urlopen(endpoint, timeout=8) as response:
            report.update(summarize(json.load(response), lo, hi))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        report["state"] = "unavailable"
    return report


ASSESSMENT = {
    "HighLatency": "Compare p50, p95 and p99 with request volume over the episode.",
    "HighErrorRate": "Compare error rate and request volume over the episode. Check the trend.",
    "ServiceDown": "Check the application health and metrics endpoints separately. Inspect target errors.",
}


def guidance(alert, checks):
    """Keep delivered alert identity separate from the first runbook to consult."""
    state = checks[alert]["state"]
    first = alert
    if checks["ServiceDown"]["state"] == "breach":
        first = "ServiceDown"
    elif alert == "HighLatency" and checks["HighErrorRate"]["state"] == "breach":
        first = "HighErrorRate"

    if first != alert or state == "breach":
        step = ASSESSMENT[first]
    elif state == "within_limit":
        step = "Review the rule history and evaluation window. One sample cannot confirm recovery."
    else:
        step = "Verify metric availability and rule history before interpreting the alert."
    return {"signal_at_start": state, "first_runbook": RUNBOOKS[first], "next_check": step}


def diagnose(report, record, prometheus):
    """Use the same instant for all signals, including after resolution."""
    at = report["start"]

    def historical(url, expr):
        value, evaluated = query(url, expr, at)
        if value is not None and round(float(evaluated) * 1000) != ns(at) // 1_000_000:
            raise ValueError("unexpected evaluation time")
        return value, evaluated

    metrics = investigate(prometheus, historical)
    metrics["requested_at"] = at
    for check in metrics["checks"].values():
        check["path"] = query_path(check["promql"], at)
    return dict(report, metrics=metrics, alertmanager_status=record["status"],
                **guidance(report["alert"], metrics["checks"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--diagnose", action="store_true", help="include Prometheus at episode start")
    parser.add_argument("--history", type=Path, default=DEFAULT_DB)
    parser.add_argument("--fingerprint")
    parser.add_argument("--starts-at")
    parser.add_argument("--url", default=os.getenv("LOKI_URL", "http://127.0.0.1:3100"))
    args = parser.parse_args()
    try:
        record = select(json.load(sys.stdin), args.fingerprint, args.starts_at)
        report = correlate(record, args.project, args.url)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        parser.error("No unique valid episode. Check make episodes and the project name.")
    report["deployments"] = history(args.project, report["start"], report["end_exclusive"], args.history)
    if args.diagnose:
        report = diagnose(report, record, os.getenv("PROMETHEUS_URL", "http://localhost:9090"))
    print(json.dumps(report, indent=2))
    return 2 if report["state"] == "unavailable" else 0


if __name__ == "__main__":
    raise SystemExit(main())
