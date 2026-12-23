"""Record a local HighLatency episode as JSON Lines, without changing the lab."""
import argparse
import json
import os
import time
from datetime import datetime, timezone

from investigate import diagnose


class Episode:
    """Track a single incident. Never close on missing or stale observations."""

    def __init__(self):
        self.opened = False
        self.last_firing = None
        self.confirmed_at = None
        self.closed = False

    def observe(self, checks):
        if self.closed:
            return "recovered"
        latency = checks["HighLatency"]
        rule = latency["alert"]
        state = rule["state"]
        try:
            evaluated = datetime.fromisoformat(rule["last_evaluation"].replace("Z", "+00:00"))
            if evaluated.utcoffset() is None:
                raise ValueError("rule timestamp must include a timezone")
        except (AttributeError, TypeError, ValueError, KeyError):
            self.confirmed_at = None
            return "unknown"
        sample = latency["evaluated_at"]
        # The lab evaluates rules every minute. Never trust a frozen rule API.
        if sample is not None and not -5 <= sample - evaluated.timestamp() <= 120:
            self.confirmed_at = None
            return "unknown"
        if state == "firing":
            self.opened = True
            self.confirmed_at = None
            if self.last_firing is None or evaluated > self.last_firing:
                self.last_firing = evaluated
            return "firing"
        if (state not in ("inactive", "pending") or latency["state"] == "unknown"
                or checks["ServiceDown"]["value"] != 1):
            self.confirmed_at = None
            return "unknown"
        if state == "pending" or latency["state"] == "breach":
            self.confirmed_at = None
            return "pending" if state == "pending" else "breach"
        if not self.opened:
            return "baseline"
        if evaluated <= self.last_firing or sample is None or sample < evaluated.timestamp():
            self.confirmed_at = None
            return "unknown"
        if self.confirmed_at is None:
            self.confirmed_at = sample
            return "confirming"
        if sample - self.confirmed_at < 5:
            return "confirming"
        self.closed = True
        return "recovered"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("PROMETHEUS_URL", "http://localhost:9090"))
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--timeout", type=int, default=1200)
    args = parser.parse_args()
    if args.interval < 5 or args.timeout < 1:
        parser.error("interval must be >= 5 and timeout >= 1 second")
    episode = Episode()
    end = time.monotonic() + args.timeout
    while time.monotonic() < end:
        checks = diagnose(args.url)["checks"]
        event = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "phase": episode.observe(checks),
            "scrape": checks["ServiceDown"]["value"],
            "p95_ms": checks["HighLatency"]["value"],
            "latency_rule": checks["HighLatency"]["alert"],
            "error_ratio": checks["HighErrorRate"]["value"],
            "error_rule": checks["HighErrorRate"]["alert"]["state"],
            "runbook": checks["HighLatency"]["runbook"],
        }
        print(json.dumps(event, allow_nan=False), flush=True)
        if episode.closed:
            return 0
        time.sleep(min(args.interval, max(0, end - time.monotonic())))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
