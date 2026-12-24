"""Transactional review of lab previews. There is deliberately no executor."""
import json
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import asdict, replace

from approval_policy import Preview, Target, check, decide, propose

TERMINAL = {"approved_preview", "approved_trial", "rejected", "expired", "policy_changed", "target_changed"}


def encode(plan):
    return json.dumps(asdict(plan), sort_keys=True)


class Ledger:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS requests (
                    id TEXT PRIMARY KEY, plan TEXT NOT NULL, status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS peer_approvals (
                    id TEXT PRIMARY KEY, plan TEXT NOT NULL, approver TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit (
                    seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL, at INTEGER NOT NULL,
                    subject TEXT NOT NULL, outcome TEXT NOT NULL
                );
            """)

    def request(self, actor, target, *, lab_trial=False):
        plan = replace(propose(uuid.uuid4().hex, actor, target, int(time.time())), lab_trial=lab_trial)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO requests VALUES (?, ?, 'pending')", (plan.request_id, encode(plan)))
            db.execute("INSERT INTO audit VALUES (NULL, ?, ?, ?, 'pending')",
                       (plan.request_id, plan.created, actor.subject))
        return plan

    def load(self, request_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT plan,status FROM requests WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise KeyError("unknown request")
        fields = json.loads(row[0])
        fields["target"] = Target(**fields["target"])
        plan = Preview(**fields)
        if plan.request_id != request_id:
            raise ValueError("inconsistent request")
        return plan, row[1]

    def review(self, plan, actor, decision, observe, *, reauthorize=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT plan, status FROM requests WHERE id=?", (plan.request_id,)).fetchone()
            if row is None:
                raise KeyError("unknown request")
            if row[1] != "pending":
                outcome = "already_closed"
            elif row[0] != encode(plan):
                outcome = "preview_changed"
            else:
                # Only an eligible approval needs a fresh, read-only observation.
                outcome = check(plan, actor, decision, int(time.time()))
                if outcome == "eligible":
                    current = observe()
                    outcome = decide(plan, actor, decision, current, int(time.time()))
            if reauthorize is not None and reauthorize() != actor:
                raise PermissionError
            if outcome == "approved_trial" and reauthorize is not None:
                db.execute("INSERT INTO peer_approvals VALUES (?, ?, ?)",
                           (plan.request_id, encode(plan), actor.subject))
            if outcome in TERMINAL:
                db.execute("UPDATE requests SET status=? WHERE id=?", (outcome, plan.request_id))
            db.execute("INSERT INTO audit VALUES (NULL, ?, ?, ?, ?)",
                       (plan.request_id, int(time.time()), actor.subject, outcome))
            return outcome

    def history(self, request_id):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT at, subject, outcome FROM audit WHERE request_id=? ORDER BY seq",
                              (request_id,)).fetchall()
