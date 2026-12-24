"""Durable lab trial state. No Docker commands or agent tools live here."""
import json
import sqlite3
import time
from contextlib import closing

from approval import Ledger, encode
from approval_policy import permit_trial
from latency import LIMIT, quality

TRANSITIONS = {
    "applying": {"verifying", "manual_review"},
    "verifying": {"recovered", "rolling_back", "manual_review"},
    "rolling_back": {"rolled_back", "manual_review"},
}


def validate_windows(report, claimed, applied):
    seconds = report["seconds"]
    before, after = report["before"], report["after"]
    if (seconds not in (60, 300) or report["limit_ms"] != LIMIT
            or not claimed - 15 <= before["end"] <= claimed
            or not applied + seconds <= after["end"] <= int(time.time())):
        raise ValueError("unrelated verification windows")
    for window in (before, after):
        data = {k: v for k, v in window.items() if k not in {"end", "quality"}}
        if quality(data, seconds) != window["quality"]:
            raise ValueError("inconsistent sample quality")
    if before["quality"] != "valid" or before["p95_ms"] <= LIMIT:
        raise ValueError("missing baseline breach")
    result = "unknown"
    if after["quality"] == "valid":
        result = "recovered" if after["p95_ms"] <= LIMIT else "still_high"
    if report["result"] != result:
        raise ValueError("inconsistent latency result")


class TrialLedger(Ledger):
    def __init__(self, path):
        super().__init__(path)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trials (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, state TEXT NOT NULL,
                    claimed INTEGER NOT NULL, applied INTEGER, evidence TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS active_trial_v2 ON trials(project)
                    WHERE state NOT IN ('recovered', 'rolled_back', 'reviewed');
                DROP INDEX IF EXISTS active_trial;
            """)

    def claim(self, plan, actor, observe):
        """Commit before any side effect. A crash leaves the project locked."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT plan,status FROM requests WHERE id=?", (plan.request_id,)).fetchone()
            if row != (encode(plan), "approved_trial"):
                return "not_approved"
            outcome = permit_trial(plan, actor, observe(), int(time.time()))
            if outcome == "applying":
                try:
                    db.execute("INSERT INTO trials VALUES (?, ?, ?, ?, NULL, NULL)",
                               (plan.request_id, plan.target.project, outcome, int(time.time())))
                except sqlite3.IntegrityError:
                    outcome = "project_locked"
            if outcome not in {"not_permitted", "project_locked"}:
                db.execute("UPDATE requests SET status=? WHERE id=?", (outcome, plan.request_id))
            db.execute("INSERT INTO audit VALUES (NULL, ?, ?, ?, ?)",
                       (plan.request_id, int(time.time()), actor.subject, outcome))
            return outcome

    def advance(self, plan, previous, state, evidence=None):
        if state not in TRANSITIONS.get(previous, set()):
            raise ValueError("invalid trial transition")
        verifying = previous == "verifying" and state != "manual_review"
        if not verifying and evidence is not None:
            raise ValueError("unexpected evidence")
        if verifying:
            if not evidence or evidence.get("result") not in {
                "recovered", "unknown", "still_high", "no_initial_breach"
            } or (state == "recovered") != (evidence["result"] == "recovered"):
                raise ValueError("inconsistent verification")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT claimed,applied FROM trials JOIN requests USING(id) "
                             "WHERE id=? AND plan=? AND state=?",
                             (plan.request_id, encode(plan), previous)).fetchone()
            if not row:
                raise ValueError("trial already moved or plan changed")
            if verifying:
                validate_windows(evidence, *row)
            db.execute("UPDATE trials SET state=?, applied=coalesce(?, applied), evidence=coalesce(?, evidence) "
                                 "WHERE id=? AND state=?",
                                 (state, int(time.time()) if state == "verifying" else None,
                                  json.dumps(evidence, allow_nan=False) if evidence else None,
                                  plan.request_id, previous))
            db.execute("UPDATE requests SET status=? WHERE id=?", (state, plan.request_id))
            db.execute("INSERT INTO audit VALUES (NULL, ?, ?, 'lab-runner', ?)",
                       (plan.request_id, int(time.time()), state))

    def result(self, request_id):
        with closing(sqlite3.connect(self.path)) as db:
            state, evidence = db.execute("SELECT state,evidence FROM trials WHERE id=?",
                                         (request_id,)).fetchone()
            return state, json.loads(evidence) if evidence else None
