"""Local inspection and explicit closure of interrupted disposable Compose trials."""
import argparse
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from pathlib import Path

from deployments import docker
from preview import observe
from trial import TrialLedger

ROOT = Path(__file__).resolve().parents[1] / "data" / "trials"
OPEN = "state NOT IN ('recovered', 'rolled_back', 'reviewed')"


def active(db, project):
    return db.execute(f"SELECT id,state FROM trials WHERE project=? AND {OPEN}",
                      (project,)).fetchone()


@contextmanager
def exclusive(project, *, require_idle=True):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("invalid Compose project")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = ROOT / (project + ".sqlite3")
    with (ROOT / (project + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not require_idle and not path.exists():
            raise ValueError("no trial ledger")
        if require_idle:
            TrialLedger(path)
        with closing(sqlite3.connect(path)) as db:
            if require_idle and active(db, project):
                raise ValueError("interrupted trial requires review before setup")
        yield path


def inspect_or_close(project, request_id=None):
    with exclusive(project, require_idle=False) as path, closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = active(db, project)
        if request_id is None:
            if not row:
                return {"state": "idle"}
            events = db.execute("SELECT outcome FROM audit WHERE request_id=? ORDER BY seq", (row[0],))
            return {"request_id": row[0], "state": row[1], "events": [r[0] for r in events]}
        if not row or request_id != row[0]:
            raise ValueError("no matching interrupted trial")
        target = observe()
        if (target.project != project or (target.rate, target.maximum, target.minimum)
                != ("0.08", "600", "150")):
            raise ValueError("expected default latency profile in the same project")
        health = docker("inspect", "--format", "{{.State.Health.Status}}", target.container)
        if health != "healthy" or observe() != target:
            raise ValueError("backend unhealthy or changed")
        db.execute("UPDATE trials SET state='reviewed' WHERE id=?", (request_id,))
        db.execute("UPDATE requests SET status='reviewed' WHERE id=?", (request_id,))
        db.execute("INSERT INTO audit VALUES (NULL, ?, ?, 'local-review', 'reviewed')",
                   (request_id, int(time.time())))
        return {"request_id": request_id, "state": "reviewed"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--close", metavar="REQUEST_ID")
    args = parser.parse_args(argv)
    if args.close is not None and os.getenv("DISPOSABLE_LAB") != "1":
        parser.error("closure requires DISPOSABLE_LAB=1")
    try:
        project = json.loads(docker("compose", "config", "--format", "json", "--no-interpolate"))["name"]
        print(json.dumps(inspect_or_close(project, args.close)))
    except BlockingIOError:
        parser.error("trial runner or review is active")
    except (ValueError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError):
        parser.error("check ledger, request ID, project and backend health/profile")


if __name__ == "__main__":
    main()
