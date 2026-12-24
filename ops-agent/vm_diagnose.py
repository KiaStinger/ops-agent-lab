"""Correlate one guest's external checks with its recent systemd snapshot."""
import json
import os
from urllib.request import urlopen

import vm
from investigate import query_path
from unit_status import LIMIT, STATES, UNIT

OBSERVED = "ops_lab_unit_observed_seconds"
EVENTS = "ops_lab_journal_events"
ERRORS = "ops_lab_journal_errors"
SELECTOR = '{job="vm-node",__name__=~"' + "|".join((OBSERVED, EVENTS, ERRORS)) + '"}'


def decode(payload):
    data = payload["data"]
    if payload["status"] != "success" or data["resultType"] != "vector":
        raise ValueError("invalid query")
    values = {}
    state = None
    sources = set()
    for row in data["result"]:
        labels = row["metric"]
        name = labels["__name__"]
        if name in values:
            raise ValueError("ambiguous series")
        at, raw = row["value"]
        sources.add((labels["instance"], at))
        values[name] = float(raw)
        if name == OBSERVED:
            state = labels["state"]
    if len(sources) != 1 or OBSERVED not in values:
        raise ValueError("missing or ambiguous snapshot")
    _, evaluated = sources.pop()
    if not 0 <= evaluated - values[OBSERVED] < 15:
        raise ValueError("missing or stale snapshot")
    if state not in STATES | {"unknown"}:
        raise ValueError("invalid state")
    journal = {"state": "unavailable"}
    if EVENTS in values and ERRORS in values:
        events, errors = values[EVENTS], values[ERRORS]
        if events.is_integer() and errors.is_integer() and 0 <= errors <= events <= LIMIT:
            journal = {"state": "sample" if events == LIMIT else "observed" if events else "empty",
                       "events": int(events), "errors": int(errors)}
    return {"unit": UNIT, "active_state": state, "journal": journal}


def diagnose(url):
    report = vm.snapshot(url)
    unit = {"unit": UNIT, "active_state": "unknown", "journal": {"state": "unavailable"}}
    if report["node_scrape"] == 1:
        try:
            with urlopen(url.rstrip("/") + query_path(SELECTOR), timeout=5) as response:
                unit = decode(json.load(response))
        except (OSError, KeyError, ValueError, TypeError, OverflowError):
            pass
    pair = (report["http_probe"], unit["active_state"])
    assessment = {(1, "active"): "serving", (0, "failed"): "http_and_unit_failed",
                  (0, "inactive"): "http_and_unit_inactive", (0, "active"): "active_http_failed",
                  (1, "failed"): "conflicting", (1, "inactive"): "conflicting"}
    return dict(report, service=unit, assessment=assessment.get(pair, "unknown"))


if __name__ == "__main__":
    print(json.dumps(diagnose(os.getenv("PROMETHEUS_URL", "http://127.0.0.1:19091"))))
