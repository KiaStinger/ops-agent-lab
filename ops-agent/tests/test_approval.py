from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

import pytest

import approval_policy as policy
from approval import Ledger
from approval_policy import Actor, Target
import preview

REQUESTER = Actor("operator", "requester")
REVIEWER = Actor("reviewer", "approver")
TARGET = Target("lab", "container", "start", "0.4", "1200", "150")


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "audit.db")


def test_request_denials(ledger):
    with pytest.raises(ValueError):
        Actor("arbitrary text", "approver")
    with pytest.raises(PermissionError):
        ledger.request(REVIEWER, TARGET)
    for attr in ("rate", "maximum", "minimum"):
        with pytest.raises(ValueError):
            ledger.request(REQUESTER, replace(TARGET, **{attr: "different"}))


def test_review_denials_and_audit(ledger):
    plan = ledger.request(REQUESTER, TARGET)

    def forbidden():
        pytest.fail("unexpected observation")

    with pytest.raises(KeyError):
        ledger.review(replace(plan, request_id="missing"), REVIEWER, "approve", forbidden)
    for change in ({"new_rate": "1"}, {"service": "other"}, {"expires": plan.expires + 1},
                   {"requester": "other"}, {"policy": "new"}, {"operation": "other"}):
        assert ledger.review(replace(plan, **change), REVIEWER, "approve", forbidden) == "preview_changed"
    assert ledger.review(plan, Actor("operator", "approver"), "approve", forbidden) == "self_review"
    assert ledger.review(plan, REQUESTER, "approve", forbidden) == "wrong_role"
    assert ledger.review(plan, REVIEWER, "yes", forbidden) == "invalid_decision"
    assert ledger.review(plan, REVIEWER, "reject", forbidden) == "rejected"
    assert ledger.review(plan, REVIEWER, "approve", forbidden) == "already_closed"
    assert [row[2] for row in ledger.history(plan.request_id)] == [
        "pending", *(["preview_changed"] * 6), "self_review", "wrong_role",
        "invalid_decision", "rejected", "already_closed"]


@pytest.mark.parametrize("elapsed,expected", [
    (-1, "expired"), (0, "approved_preview"), (299, "approved_preview"), (300, "expired")])
def test_half_open_window(ledger, elapsed, expected):
    plan = ledger.request(REQUESTER, TARGET)
    assert plan.expires - plan.created == 300
    with patch("approval.time.time", return_value=plan.created + elapsed):
        assert ledger.review(plan, REVIEWER, "approve", lambda: TARGET) == expected


def test_expired_during_observation(ledger):
    plan = ledger.request(REQUESTER, TARGET)
    with patch("approval.time.time", side_effect=[plan.created, plan.expires, plan.expires]):
        assert ledger.review(plan, REVIEWER, "approve", lambda: TARGET) == "expired"


def test_policy_rollover(ledger, monkeypatch):
    plan = ledger.request(REQUESTER, TARGET)
    monkeypatch.setattr(policy, "VERSION", "v2")
    assert ledger.review(plan, REVIEWER, "approve", lambda: TARGET) == "policy_changed"


@pytest.mark.parametrize("attr", ["project", "container", "started", "rate", "maximum", "minimum"])
def test_drift_closes_request(ledger, attr):
    plan = ledger.request(REQUESTER, TARGET)
    changed = replace(TARGET, **{attr: "other"})
    assert ledger.review(plan, REVIEWER, "approve", lambda: changed) == "target_changed"
    assert ledger.review(plan, REVIEWER, "approve", lambda: TARGET) == "already_closed"


def test_concurrent_review_and_reopen(ledger):
    plan = ledger.request(REQUESTER, TARGET)

    def review(_):
        return ledger.review(plan, REVIEWER, "approve", lambda: TARGET)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(review, range(2))) == ["already_closed", "approved_preview"]
    history = Ledger(ledger.path).history(plan.request_id)
    assert [r[2] for r in history] == ["pending", "approved_preview", "already_closed"]


def test_unavailable(ledger):
    plan = ledger.request(REQUESTER, TARGET)
    with patch("preview.docker", side_effect=TimeoutError):
        assert ledger.review(plan, REVIEWER, "approve", preview.recheck) == "observation_failed"
    with patch("preview.docker", side_effect=["one", "false lab backend-service now"]):
        assert preview.recheck() is None


def test_demo():
    fields = "true lab backend-service start TAIL_RATE=0.4 TAIL_MIN_MS=150 TAIL_MAX_MS=1200"
    with patch("preview.docker", side_effect=["one", fields] * 2):
        result = preview.demo()
    assert result["decision"] == "approved_preview" and result["executed"] is False
    assert result["before"] == result["rollback"]
    assert result["after"] == {"TAIL_RATE": "0.08", "TAIL_MAX_MS": "600"}
