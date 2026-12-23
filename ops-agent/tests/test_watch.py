from datetime import datetime, timezone

import pytest

from watch import Episode


def observation(rule, at, state="within_limit", up=1, sample=None):
    evaluated = datetime.fromtimestamp(at, timezone.utc).isoformat()
    return {
        "ServiceDown": {"value": up},
        "HighErrorRate": {"state": "breach"},
        "HighLatency": {
            "alert": {"state": rule, "last_evaluation": evaluated},
            "state": state,
            "evaluated_at": sample if sample is not None else at,
        },
    }


def test_full_cycle_separate_from_error_rate():
    episode = Episode()
    for data, phase in [
        (observation("inactive", 0), "baseline"),
        (observation("inactive", 60, "breach"), "breach"),
        (observation("pending", 120, "breach"), "pending"),
        (observation("firing", 420, "breach"), "firing"),
        (observation("firing", 480), "firing"),
        (observation("inactive", 540), "confirming"),
        (observation("inactive", 540, sample=540), "confirming"),
        (observation("inactive", 540, sample=546), "recovered"),
    ]:
        assert episode.observe(data) == phase
    assert episode.closed


@pytest.mark.parametrize("gap", [
    observation("inactive", 120, up=0),
    observation("inactive", 120, up=None),
    observation("inactive", 120, "unknown"),
    observation("unknown", 120),
    observation("inactive", 60),
    observation("inactive", 120, sample=250),
])
def test_gap_resets_confirmation(gap):
    episode = Episode()
    episode.observe(observation("firing", 60, "breach"))
    assert episode.observe(observation("inactive", 120)) == "confirming"
    assert episode.observe(gap) == "unknown"
    assert episode.observe(observation("inactive", 300)) == "confirming"
    assert not episode.closed


def test_pending_is_not_firing():
    episode = Episode()
    episode.observe(observation("pending", 60, "breach"))
    assert episode.observe(observation("inactive", 120)) == "baseline"
    assert not episode.closed
