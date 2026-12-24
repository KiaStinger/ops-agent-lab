import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace

import pytest

from approval import encode
from approval_policy import Actor, Target
from review_access import action_actor, execution_allowed
from trial import TrialLedger

TARGET = Target("lab", "original", "start", "0.4", "1200", "150")
OWNER = os.getuid()
PEER = OWNER + 1
GRANTS = f"lab {OWNER} requester\nlab {PEER} approver\n"


@pytest.fixture
def agreed(tmp_path):
    path = tmp_path / "roles"
    path.touch(mode=0o600)
    path.write_text(GRANTS)
    ledger = TrialLedger(tmp_path / "ledger")
    actor = action_actor(path, "lab", OWNER, "propose")
    plan = ledger.request(actor, TARGET, lab_trial=True)

    def permit():
        return action_actor(path, "lab", PEER, "approve", actor.subject)

    assert ledger.review(plan, permit(), "approve", lambda: TARGET,
                         reauthorize=permit) == "approved_trial"
    return ledger, plan, actor, path


@pytest.mark.parametrize("bad", [None, "", f"lab {PEER} approver\n",
                                  f"lab {OWNER} requester\nlab {PEER+1} approver\n",
                                  GRANTS.replace("lab ", "other "), "bad row"])
def test_lost_grant_invalidates_approval(agreed, bad):
    db, plan, actor, path = agreed
    if bad is None:
        path.unlink()
    else:
        path.write_text(bad)
    assert db.claim(plan, actor, lambda: TARGET, policy=path) == "authorization_lost"
    path.write_text(GRANTS)
    assert db.claim(plan, actor, lambda: TARGET, policy=path) == "not_approved"
    assert db.history(plan.request_id)[-1][2] == "authorization_lost"


def test_identity_and_fixture_boundaries(agreed):
    db, plan, actor, path = agreed
    assert not execution_allowed(path, "lab", actor.subject, actor.subject)
    assert not execution_allowed(path, "lab", actor.subject, "demo-peer")
    assert not execution_allowed(path, "lab", f"uid-{PEER}", actor.subject)
    assert db.claim_fixture(plan, actor, lambda: TARGET) == "not_permitted"
    assert db.claim(plan, actor, lambda: TARGET, policy=None) == "not_permitted"
    assert db.claim(replace(plan, requester="tester"), actor, lambda: TARGET,
                    policy=path) == "not_permitted"


@pytest.mark.parametrize("change", ["plan", "audit", "missing"])
def test_original_consent_required(agreed, change):
    db, plan, actor, path = agreed
    with closing(sqlite3.connect(db.path)) as conn, conn:
        if change == "plan":
            conn.execute("UPDATE requests SET plan=?", (encode(replace(plan, new_rate="0.2")),))
        elif change == "audit":
            conn.execute("UPDATE audit SET subject='other' WHERE outcome='approved_trial'")
        else:
            conn.execute("DELETE FROM peer_approvals")
    loaded, _ = db.load(plan.request_id)
    assert db.claim(loaded, actor, lambda: TARGET, policy=path) == "authorization_lost"


@pytest.mark.parametrize("change,reason", [
    ("revoke", "authorization_lost"), ("drift", "target_changed"), ("time", "expired")])
def test_last_check_blocks_write(agreed, change, reason, monkeypatch):
    db, plan, actor, path = agreed
    assert db.claim(plan, actor, lambda: TARGET, policy=path) == "applying"
    with pytest.raises(ValueError):
        db.advance(plan, "applying", "verifying")

    def observe():
        if change == "revoke":
            path.write_text("")
        if change == "time":
            monkeypatch.setattr("trial.time.time", lambda: plan.expires)
        return replace(TARGET, container="new") if change == "drift" else TARGET

    assert db.dispatch(plan, actor, observe, policy=path) == reason
    assert db.result(plan.request_id) == ("manual_review", None)
    assert db.dispatch(plan, actor, lambda: TARGET, policy=path) == "not_reserved"


def test_once_after_reopen(agreed):
    db, plan, actor, path = agreed
    assert db.claim(plan, actor, lambda: TARGET, policy=path) == "applying"
    db = TrialLedger(db.path)
    other = Actor(f"uid-{PEER}", "requester")
    assert db.dispatch(plan, other, lambda: TARGET, policy=path) == "not_reserved"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: db.dispatch(plan, actor, lambda: TARGET, policy=path), range(2)))
    assert sorted(results) == ["dispatching", "not_reserved"]
    db.advance(plan, "dispatching", "verifying")
    assert [event[2] for event in db.history(plan.request_id)] == [
        "pending", "approved_trial", "applying", "dispatching", "verifying"]


def test_review_cannot_switch_subject(agreed):
    db, _, actor, _ = agreed
    plan = db.request(actor, TARGET, lab_trial=True)
    peer = Actor(f"uid-{PEER}", "approver")
    with pytest.raises(PermissionError):
        db.review(plan, peer, "approve", lambda: TARGET,
                  reauthorize=lambda: Actor("other", "approver"))
    assert db.load(plan.request_id)[1] == "pending"


def test_inconsistent_id(agreed):
    db, plan, _, _ = agreed
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("UPDATE requests SET plan=?", (encode(replace(plan, request_id="different")),))
    with pytest.raises(ValueError, match="inconsistent request"):
        db.load(plan.request_id)
