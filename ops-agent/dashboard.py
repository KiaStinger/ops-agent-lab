"""Bounded, read-only operator view. Only the separate CLI writes a snapshot."""
import json
import math
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from investigate import CHECKS, alert_states, investigate
from receiver import timestamp

SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "dashboard.json"
STEP = 15
POINTS = 61
FAILURES = (HTTPException, OSError, ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError)


def episodes(rows):
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError("invalid inbox")
    items = []
    for row in rows:
        name, status = row["name"], row["status"]
        if name not in CHECKS or status not in ("firing", "resolved"):
            raise ValueError("invalid episode")
        start = timestamp(row["starts_at"])
        end = timestamp(row["ends_at"]) if status == "resolved" else None
        if end and datetime.fromisoformat(end) < datetime.fromisoformat(start):
            raise ValueError("invalid interval")
        items.append(dict(name=name, status=status, starts_at=start, ends_at=end))
    return sorted(items, key=lambda item: datetime.fromisoformat(item["starts_at"]), reverse=True)


def export(rows, path):
    clean = episodes(rows)
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "snapshot"
        staged.write_text(json.dumps(dict(at=int(time.time()), episodes=clean)))
        staged.chmod(0o600)
        os.replace(staged, path)


def history(path, now):
    try:
        saved = json.loads(path.read_text())
        at = int(saved["at"])
        if not 0 <= at <= now:
            raise ValueError("invalid snapshot time")
        rows = episodes(saved["episodes"])
        return dict(state="stale" if now - at > 300 else "ready", at=at, items=rows[:50])
    except FAILURES:
        return dict(state="unknown", at=None, items=[])


def series(url, expr, now):
    start = now - STEP * (POINTS - 1)
    params = urlencode(dict(query=expr, start=start, end=now, step=STEP))
    with urlopen(url.rstrip("/") + "/api/v1/query_range?" + params, timeout=5) as response:
        payload = json.load(response)
    if payload["status"] != "success" or payload.get("warnings"):
        raise ValueError("unreliable series")
    result = payload["data"]["result"]
    values = [None] * POINTS
    if not result:
        return values
    row, = result
    for at, raw in row["values"]:
        offset = at - start
        if offset % STEP or not 0 <= offset <= now - start:
            raise ValueError("unexpected time")
        value = float(raw)
        if math.isfinite(value) and value >= 0:
            values[int(offset // STEP)] = value
    return values


def snapshot(url, path=SNAPSHOT):
    now = int(time.time())
    trends = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        rules = pool.submit(alert_states, url)
        tasks = {expr: pool.submit(series, url, expr, now) for expr, *_ in CHECKS.values()}

        def current(_, expr):
            try:
                trends[expr] = tasks[expr].result()
            except FAILURES as exc:
                raise ValueError("series unavailable") from exc
            return trends[expr][-1], now

        checks = investigate(url, current)["checks"]
        try:
            states = rules.result()
        except FAILURES:
            states = {}

    signals = []
    for name, check in checks.items():
        rule = states.get(name, {})
        try:
            evaluated = timestamp(rule["last_evaluation"])
            age = now - datetime.fromisoformat(evaluated).timestamp()
            state = rule["state"] if -5 <= age <= 120 else "unknown"
        except FAILURES:
            state, evaluated = "unknown", None
        signals.append(dict(name=name, alert=state, evaluated=evaluated,
                            trend=trends.get(check["promql"], []),
                            **{k: check[k] for k in ("state", "value", "unit", "threshold", "alert_for")}))
    return dict(at=now, signals=signals, history=history(path, now))


if __name__ == "__main__":
    try:
        export(json.load(sys.stdin), SNAPSHOT)
    except FAILURES:
        raise SystemExit("Snapshot not updated. Check the isolated receiver.")
