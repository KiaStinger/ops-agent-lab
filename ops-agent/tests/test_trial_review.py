import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

import trial_review as review
from approval_policy import Actor, Target
from trial import TrialLedger

SLOW = Target("lab", "first", "start", "0.4", "1200", "150")
CALM = replace(SLOW, container="second", rate="0.08", maximum="600")


@pytest.fixture(autouse=True)
def root(monkeypatch, tmp_path):
    monkeypatch.setattr(review, "ROOT", tmp_path / "trials")


def access(write):
    return Actor("local-review", "reviewer")


def interrupt(state="applying"):
    with review.exclusive("lab") as path:
        db = TrialLedger(path)
        op = Actor("tester", "requester")
        plan = db.request(op, SLOW, lab_trial=True)
        db.review(plan, Actor("peer", "approver"), "approve", lambda: SLOW)
        assert db.claim_fixture(plan, op, lambda: SLOW) == "applying"
        if state != "applying":
            db.advance(plan, "applying", "verifying")
        if state == "manual_review":
            db.advance(plan, "verifying", state)
        return db, plan


def test_path_and_lock():
    with pytest.raises(ValueError, match="invalid"):
        with review.exclusive("../other"):
            pytest.fail()
    with pytest.raises(ValueError, match="no trial"):
        review.inspect_or_close("lab", access)
    with review.exclusive("lab") as path:
        assert path.parent.stat().st_mode & 0o777 == 0o700
        with pytest.raises(BlockingIOError):
            review.inspect_or_close("lab", access)
        with review.exclusive("other") as other:
            assert path != other


@pytest.mark.parametrize("state", ["applying", "verifying", "manual_review"])
def test_reconcile(monkeypatch, state):
    db, plan = interrupt(state)
    rid = plan.request_id
    with pytest.raises(ValueError, match="requires review"):
        with review.exclusive("lab"):
            pytest.fail()
    report = review.inspect_or_close("lab", access)
    assert report["state"] == state and report["events"][-1] == state
    assert "container" not in report and report["request_id"] == rid
    with pytest.raises(ValueError, match="no matching"):
        review.inspect_or_close("lab", access, "wrong")
    for target in (SLOW, replace(CALM, project="other")):
        monkeypatch.setattr(review, "observe", lambda: target)
        with pytest.raises(ValueError, match="default"):
            review.inspect_or_close("lab", access, rid)
    monkeypatch.setattr(review, "observe", lambda: CALM)
    monkeypatch.setattr(review, "docker", lambda *args: "starting")
    with pytest.raises(ValueError, match="unhealthy"):
        review.inspect_or_close("lab", access, rid)
    monkeypatch.setattr(review, "docker", lambda *args: "healthy")
    monkeypatch.setattr(review, "observe", iter([CALM, replace(CALM, started="later")]).__next__)
    with pytest.raises(ValueError, match="changed"):
        review.inspect_or_close("lab", access, rid)
    assert db.result(rid) == (state, None)
    monkeypatch.setattr(review, "observe", lambda: CALM)
    assert review.inspect_or_close("lab", access, rid)["state"] == "reviewed"
    assert db.result(rid) == ("reviewed", None)
    assert db.history(rid)[-1][1:] == ("local-review", "reviewed")
    assert review.inspect_or_close("lab", access) == {"state": "idle"}
    with pytest.raises(ValueError, match="no matching"):
        review.inspect_or_close("lab", access, rid)
    assert interrupt()[1].request_id != rid


def test_migrate_original_index():
    with review.exclusive("lab") as path, closing(sqlite3.connect(path)) as db:
        db.executescript("""
            DROP INDEX active_trial_v2;
            CREATE UNIQUE INDEX active_trial ON trials(project)
                WHERE state NOT IN ('recovered', 'rolled_back');
        """)
        TrialLedger(path)
        indexes = {row[1] for row in db.execute("PRAGMA index_list(trials)")}
        assert "active_trial_v2" in indexes and "active_trial" not in indexes


def test_access_revoked_before_commit(monkeypatch):
    from review_access import authorize
    import os

    db, plan = interrupt()
    policy = review.ROOT / "access"
    policy.touch(mode=0o600)
    policy.write_text(f"lab {os.getuid()} reviewer\n")

    def check(write):
        return authorize(policy, "lab", os.getuid(), write)

    def health(*args):
        policy.write_text(f"lab {os.getuid()} viewer\n")
        return "healthy"

    monkeypatch.setattr(review, "observe", lambda: CALM)
    monkeypatch.setattr(review, "docker", health)
    with pytest.raises(PermissionError):
        review.inspect_or_close("lab", check, plan.request_id)
    assert db.result(plan.request_id) == ("applying", None)
    assert db.history(plan.request_id)[-1][2] == "applying"
