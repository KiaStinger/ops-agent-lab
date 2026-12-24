from types import SimpleNamespace

import pytest

import trial_review as review
from approval_policy import Actor, Target
from review_access import action_actor
from trial import TrialLedger

TARGET = Target("lab", "first", "start", "0.4", "1200", "150")
GRANTS = "lab 1 requester\nlab 2 approver\nlab 3 requester\n"


@pytest.fixture
def server(tmp_path, monkeypatch):
    policy = tmp_path / "access"
    policy.touch(mode=0o600)
    policy.write_text(GRANTS)
    monkeypatch.setattr(review, "ROOT", tmp_path / "db")
    monkeypatch.setattr(review, "observe", lambda: TARGET)
    return SimpleNamespace(policy=policy, project="lab", disposable=True)


@pytest.mark.parametrize("uid,action,subject", [
    (1, "approve", "uid-1"), (2, "propose", None), (2, "approve", "uid-2"),
    (2, "reject", "uid-2"), (3, "show", "uid-1"), (1, "show", "other"),
    (2, "show", None), (2, "approve", "uid-4"), (2, "execute", "uid-1")
])
def test_forbidden(server, uid, action, subject):
    with pytest.raises(PermissionError):
        action_actor(server.policy, "lab", uid, action, subject)


def test_roles_and_projection(server):
    plan = review.proposal(server, 1, "propose", "")
    rid = plan["request_id"]
    assert plan["state"] == "pending"
    assert plan["after"] == {"TAIL_RATE": "0.08", "TAIL_MAX_MS": "600"}
    assert set(plan) == {"state", "request_id", "policy", "operation", "expires", "before", "after"}
    assert review.proposal(server, 2, "show", rid) == plan
    with pytest.raises(PermissionError):
        review.proposal(server, 3, "show", rid)
    server.disposable = False
    with pytest.raises(PermissionError):
        review.proposal(server, 2, "approve", rid)
    assert review.proposal(server, 1, "show", rid) == plan
    server.disposable = True
    assert review.proposal(server, 2, "reject", rid)["state"] == "rejected"
    assert review.proposal(server, 2, "approve", rid)["state"] == "already_closed"


def test_revocation_rolls_back(server, monkeypatch):
    plan = review.proposal(server, 1, "propose", "")
    rid = plan["request_id"]
    db = TrialLedger(review.ROOT / "lab.sqlite3")

    def revoke():
        server.policy.write_text("lab 2 approver\n")
        return TARGET

    monkeypatch.setattr(review, "observe", revoke)
    with pytest.raises(PermissionError):
        review.proposal(server, 2, "approve", rid)
    assert db.load(rid)[1] == "pending" and len(db.history(rid)) == 1
    server.policy.write_text(GRANTS)
    with pytest.raises(PermissionError):
        review.proposal(server, 1, "propose", "")
    server.policy.write_text(GRANTS)
    monkeypatch.setattr(review, "observe", lambda: TARGET)
    assert review.proposal(server, 2, "approve", rid)["state"] == "approved_trial"


def test_reject_non_trial_and_wrong_project(server):
    with review.exclusive("lab") as path:
        db = TrialLedger(path)
        op = Actor("uid-1", "requester")
        preview = db.request(op, TARGET)
        foreign = db.request(op, Target("other", "x", "y", "0.4", "1200", "150"), lab_trial=True)
    for plan in (preview, foreign):
        with pytest.raises(PermissionError):
            review.proposal(server, 2, "approve", plan.request_id)
    with pytest.raises(KeyError):
        db.load("missing")


def test_cli_decision_exit_status(server, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor

    uid = os.getuid()
    peer = uid + 1
    server.policy.write_text(f"lab {uid} approver\nlab {peer} requester\n")
    endpoint = server.policy.parent / "review.sock"
    args = ["--socket", str(endpoint)]
    with review.listener(endpoint, server.policy, "lab", True) as service:
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(service.serve_forever, 0.05)
            try:
                for decision in ("--approve", "--reject"):
                    rid = review.proposal(server, peer, "propose", "")["request_id"]
                    review.main(args + ["--show", rid])
                    review.main(args + [decision, rid])
                    with pytest.raises(SystemExit) as error:
                        review.main(args + [decision, rid])
                    assert error.value.code == 1
            finally:
                service.shutdown()
                task.result()
