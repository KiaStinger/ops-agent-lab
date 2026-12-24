"""Read-only signals for the isolated single-guest lab."""
import json
import os

from investigate import query

NODE = 'up{job="vm-node"}'
PROBE = 'probe_success{job="vm-http"}'
SCRAPE = 'up{job="vm-http"}'


def fresh(series):
    return f'({series} and (time() - timestamp({series}) < 15))'


def read(url, expr):
    try:
        value, _ = query(url, expr)
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        return None
    return value if value in (0, 1) else None


def snapshot(url):
    node = read(url, fresh(NODE))
    http = read(url, f'{fresh(PROBE)} and ({fresh(SCRAPE)} == 1)')
    states = {(1, 1): "both_ok", (0, 1): "node_scrape_failed",
              (1, 0): "http_probe_failed", (0, 0): "both_failed"}
    return {"node_scrape": node, "http_probe": http,
            "state": states.get((node, http), "unknown")}


if __name__ == "__main__":
    print(json.dumps(snapshot(os.getenv("PROMETHEUS_URL", "http://127.0.0.1:19091"))))
