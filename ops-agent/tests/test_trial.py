from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

import approval_policy as policy
from approval_policy import Actor, Target
from trial import TrialLedger

OP = Actor("operator", "requester")
PEER = Actor("peer", "approver")
TARGET = Target("lab", "container", "start", "0.4", "1200", "150")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr("trial.time.time", lambda: 1000)
    return TrialLedger(tmp_path / "trial.db")


def approve(db, trial=True):
    plan = db.request(OP, TARGET, lab_trial=trial)
    expected = "approved_trial" if trial else "approved_preview"
    assert db.review(plan, PEER, "approve", lambda: TARGET) == expected
    return plan


def test_preview_is_not_permission(db):
    plan = approve(db, False)
    assert db.claim_fixture(plan, OP, lambda: TARGET) == "not_approved"
    assert db.claim_fixture(replace(plan, lab_trial=True), OP, lambda: TARGET) == "not_approved"
    pending = db.request(OP, TARGET, lab_trial=True)
    assert db.claim_fixture(pending, OP, lambda: TARGET) == "not_approved"
    assert db.review(pending, PEER, "reject", lambda: TARGET) == "rejected"
    assert db.claim_fixture(pending, OP, lambda: TARGET) == "not_approved"


def test_fresh_checks(db, monkeypatch):
    plan = approve(db)
    assert db.claim_fixture(plan, PEER, lambda: TARGET) == "not_permitted"
    assert db.claim_fixture(plan, Actor("other", "requester"), lambda: TARGET) == "not_permitted"
    assert db.claim_fixture(replace(plan, new_rate="1"), OP, lambda: TARGET) == "not_approved"
    assert db.claim_fixture(plan, OP, lambda: None) == "target_changed"
    assert db.claim_fixture(plan, OP, lambda: TARGET) == "not_approved"
    old, expired = approve(db), approve(db)
    monkeypatch.setattr("trial.time.time", lambda: expired.expires)
    assert db.claim_fixture(expired, OP, lambda: TARGET) == "expired"
    monkeypatch.setattr(policy, "VERSION", "new")
    assert db.claim_fixture(old, OP, lambda: TARGET) == "policy_changed"


def test_race_and_uncertain_outcome(db):
    plan, other = approve(db), approve(db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: db.claim_fixture(plan, OP, lambda: TARGET), range(2)))
    assert sorted(results) == ["applying", "not_approved"]
    reopened = TrialLedger(db.path)
    assert reopened.claim_fixture(other, OP, lambda: TARGET) == "project_locked"
    reopened.advance(plan, "applying", "manual_review")
    assert reopened.claim_fixture(other, OP, lambda: TARGET) == "project_locked"
    assert db.result(plan.request_id) == ("manual_review", None)
    with pytest.raises(ValueError):
        db.advance(plan, "manual_review", "applying")


def evidence(outcome):
    before = dict(end=1000, quality="valid", targets=1, scrapes=60, up=1, age=1,
                  resets=0, requests=200, recent=15, p95_ms=800)
    after = dict(before, end=1310)
    if outcome == "unknown":
        after = dict(end=1310, quality="query_failed")
    elif outcome == "recovered":
        after["p95_ms"] = 500
    return dict(before=before, after=after, result=outcome, seconds=300, limit_ms=500)


@pytest.mark.parametrize("result", ["unknown", "recovered", "still_high"])
def test_outcome_and_history(db, monkeypatch, result):
    plan = approve(db)
    assert db.claim_fixture(plan, OP, lambda: TARGET) == "applying"
    db.advance(plan, "applying", "verifying")
    monkeypatch.setattr("trial.time.time", lambda: 1311)
    report = evidence(result)
    states = ["recovered"] if result == "recovered" else ["rolling_back", "rolled_back"]
    db.advance(plan, "verifying", states[0], report)
    if len(states) == 2:
        db.advance(plan, *states)
    reopened = TrialLedger(db.path)
    assert reopened.result(plan.request_id) == (states[-1], report)
    assert reopened.claim_fixture(plan, OP, lambda: TARGET) == "not_approved"
    assert [r[2] for r in reopened.history(plan.request_id)] == [
        "pending", "approved_trial", "applying", "verifying", *states]


def test_reject_wrong_evidence(db, monkeypatch):
    plan = approve(db)
    assert db.claim_fixture(plan, OP, lambda: TARGET) == "applying"
    db.advance(plan, "applying", "verifying")
    monkeypatch.setattr("trial.time.time", lambda: 1311)
    good = evidence("recovered")
    for report in (None, evidence("unknown"), dict(good, seconds=20),
                   dict(good, before=dict(good["before"], end=980)),
                   dict(good, after=dict(good["after"], end=1250)),
                   dict(good, after=dict(good["after"], recent=0)),
                   dict(good, before=dict(good["before"], p95_ms=500)),
                   dict(good, after=dict(good["after"], p95_ms=501))):
        with pytest.raises(ValueError):
            db.advance(plan, "verifying", "recovered", report)
    with pytest.raises(ValueError):
        db.advance(replace(plan, operation="other"), "verifying", "recovered", good)
    with pytest.raises(ValueError):
        db.advance(plan, "verifying", "manual_review", good)
    assert db.result(plan.request_id) == ("verifying", None)


def test_process_exit_after_claim(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / "crash.db"
    result = subprocess.run([sys.executable, "-c", """
import os, sys
from trial import TrialLedger
from approval_policy import Actor, Target
db = TrialLedger(sys.argv[1])
op = Actor("operator", "requester")
target = Target("lab", "container", "start", "0.4", "1200", "150")
plan = db.request(op, target, lab_trial=True)
db.review(plan, Actor("peer", "approver"), "approve", lambda: target)
print(plan.request_id, flush=True)
os._exit(17 if db.claim_fixture(plan, op, lambda: target) == "applying" else 1)
""", str(path)], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert result.returncode == 17
    db = TrialLedger(path)
    assert db.result(result.stdout.strip()) == ("applying", None)
    assert db.claim_fixture(approve(db), OP, lambda: TARGET) == "project_locked"
