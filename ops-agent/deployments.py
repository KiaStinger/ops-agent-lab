"""Local, project-scoped ledger of observed backend container starts."""
import argparse
import json
import re
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from receiver import timestamp

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "backend-starts.sqlite3"
ACTIONS = ("up", "slow", "chaos", "calm", "restart", "rebuild", "manual")
LOOKBACK = timedelta(minutes=30)
LIMIT = 50
FIELDS = ('{{.State.Running}} {{index .Config.Labels "com.docker.compose.project"}} '
          '{{index .Config.Labels "com.docker.compose.service"}} {{.State.StartedAt}} {{.Image}}')


def utc(raw):
    return datetime.fromisoformat(timestamp(raw)).isoformat(timespec="microseconds")


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=15).strip()


def observe(action, path):
    ids = docker("compose", "ps", "-q", "backend-service").split()
    if len(ids) != 1:
        raise ValueError("expected one backend container")
    running, project, service, started, image = docker(
        "inspect", "--type", "container", "--format", FIELDS, ids[0]).split()
    if running != "true" or service != "backend-service":
        raise ValueError("missing running backend")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image) or action not in ACTIONS:
        raise ValueError("invalid observation")
    started = utc(started)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS starts (
            project TEXT, started TEXT, image TEXT, action TEXT,
            PRIMARY KEY(project, started))""")
        change = db.execute("INSERT OR IGNORE INTO starts VALUES (?, ?, ?, ?)",
                            (project, started, image, action))
        return {"recorded": bool(change.rowcount), "started_at": started, "image": image}


def history(project, start, end, path):
    """Report observations in [start - 30 minutes, end). No ownership of incident state."""
    start, end = utc(start), utc(end)
    lower = (datetime.fromisoformat(start) - LOOKBACK).isoformat(timespec="microseconds")
    result = {"source": "local_compose_starts", "from": lower, "end_exclusive": end,
              "events": [], "note": "Timing alone cannot establish causation."}
    try:
        if not path.exists():
            return dict(result, state="missing")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("""SELECT started, image, action FROM starts
                WHERE project=? AND started>=? AND started<?
                ORDER BY started DESC LIMIT ?""", (project, lower, end, LIMIT + 1)).fetchall()
    except (sqlite3.Error, OSError):
        return dict(result, state="unavailable")
    previous = None
    for at, image, action in reversed(rows[:LIMIT]):
        result["events"].append({
            "started_at": at, "image": image, "observed_via": action,
            "phase": "before" if at < start else "during",
            "image_changed": None if previous is None else image != previous,
        })
        previous = image
    return dict(result, state="sample" if len(rows) > LIMIT else "observed" if rows else "empty")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS, nargs="?", default="manual")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    try:
        print(json.dumps(observe(args.action, args.db)))
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        parser.exit(1, "Could not record backend start. Check Compose and the local ledger.\n")


if __name__ == "__main__":
    main()
