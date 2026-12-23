"""Read-only incident checks. No SDK, model, cluster or credentials required."""
import argparse
import json
import math
import os
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen

CHECKS = {
    "ServiceDown": ('min(up{job="backend-service"})', 'scrape', 1, '30s'),
    "HighLatency": (
        'histogram_quantile(0.95, sum by (le) (rate(work_duration_ms_bucket{job="backend-service"}[5m])))',
        'ms', 500, '5m'),
    "HighErrorRate": (
        'sum(rate(work_requests_total{job="backend-service",status="error"}[1m]))'
        ' / sum(rate(work_requests_total{job="backend-service"}[1m]))',
        'ratio', 0.05, '1m'),
}
GUIDANCE = {
    "ServiceDown": "Check the metrics endpoint and application health separately.",
    "HighLatency": "Compare the slow tail with traffic and recent deployments.",
    "HighErrorRate": "Group failed requests by route and correlate with application logs.",
}


def query_path(expr, at=None):
    params = {"query": expr}
    if at is not None:
        params["time"] = at
    return "/api/v1/query?" + urlencode(params)


def query(url, expr, at=None):
    endpoint = url.rstrip("/") + query_path(expr, at)
    with urlopen(endpoint, timeout=5) as response:
        payload = json.load(response)
    if payload["status"] != "success":
        raise ValueError("query failed")
    rows = payload["data"]["result"]
    if len(rows) != 1:
        return None, None
    timestamp, raw = rows[0]["value"]
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        return None, None
    return value, timestamp


def investigate(url, reader=query):
    checks = {}
    for name, (expr, unit, threshold, duration) in CHECKS.items():
        try:
            value, timestamp = reader(url, expr)
            reason = None if value is not None else "no usable sample"
        except (URLError, OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
            value, timestamp, reason = None, None, "query failed"
        state = "unknown"
        if value is not None:
            breached = value < threshold if name == "ServiceDown" else value > threshold
            state = "breach" if breached else "within_limit"
        checks[name] = dict(state=state, value=value, unit=unit, threshold=threshold,
                            evaluated_at=timestamp, promql=expr, reason=reason,
                            alert_for=duration, runbook=f"runbooks/{name}.md",
                            next_check=GUIDANCE[name] if state == "breach" else None)
    return {"job": "backend-service", "source": "prometheus", "checks": checks,
            "note": "Instant threshold checks only. Confirm alert duration in Prometheus. "
                    "A failed scrape does not prove service downtime."}


def alert_states(url):
    """Match the lab's rule group only. Missing or unhealthy rules are unknown."""
    with urlopen(url.rstrip("/") + "/api/v1/rules?type=alert", timeout=5) as response:
        payload = json.load(response)
    if payload["status"] != "success":
        raise ValueError("rule query failed")
    states = {}
    seen = set()
    for group in payload["data"]["groups"]:
        if group["name"] != "backend-service":
            continue
        for rule in group["rules"]:
            name = rule["name"]
            if name not in CHECKS:
                continue
            state = rule.get("state")
            if (name in seen or rule.get("health") != "ok"
                    or state not in ("inactive", "pending", "firing")):
                states.pop(name, None)
            else:
                states[name] = {"state": state, "last_evaluation": rule.get("lastEvaluation")}
            seen.add(name)
    return states


def diagnose(url):
    result = investigate(url)
    try:
        states = alert_states(url)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        states = {}
        result["warning"] = "Could not read Prometheus alert rules"
    for name, check in result["checks"].items():
        check["alert"] = states.get(name, {"state": "unknown", "last_evaluation": None})
    result["note"] = (
        "state is the current threshold check. alert.state comes from Prometheus rule "
        "evaluation and can lag. Unknown data never confirms recovery. "
        "A failed scrape does not prove service downtime."
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.getenv("PROMETHEUS_URL", "http://localhost:9090"))
    parser.add_argument("--demo", choices=["slow", "errors", "down", "healthy", "missing"])
    args = parser.parse_args()
    if args.demo:
        samples = {
            "slow": (1, 753, .01), "errors": (1, 350, .5), "down": (0, None, None),
            "healthy": (1, 350, .005), "missing": (None, None, None),
        }
        values = {spec[0]: value for spec, value in zip(CHECKS.values(), samples[args.demo])}
        result = investigate("", lambda _, expr: (values[expr], None))
        result["source"] = "synthetic:" + args.demo
    else:
        result = diagnose(args.url)
    print(json.dumps(result, indent=2, allow_nan=False))
    if any(c["reason"] == "query failed" for c in result["checks"].values()):
        raise SystemExit(2)
