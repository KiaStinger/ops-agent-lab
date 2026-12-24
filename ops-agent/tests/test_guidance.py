"""Labeled snapshots independent of the model evaluation examples."""
from pathlib import Path

import pytest

from correlate import guidance
from investigate import investigate


@pytest.mark.parametrize("alert, up, latency, errors, state, first, instruction", [
    ("HighLatency", 1, 640, .03, "breach", "HighLatency", "p50"),
    ("HighLatency", 1, 690, .08, "breach", "HighErrorRate", "error rate"),
    ("HighLatency", 1, 355, .12, "within_limit", "HighErrorRate", "error rate"),
    ("HighErrorRate", 1, 410, .17, "breach", "HighErrorRate", "request volume"),
    ("HighErrorRate", 0, None, None, "unknown", "ServiceDown", "health"),
    ("ServiceDown", 0, 720, .32, "breach", "ServiceDown", "metrics endpoints"),
    ("ServiceDown", 1, 200, .01, "within_limit", "ServiceDown", "rule history"),
    ("HighLatency", 1, None, .01, "unknown", "HighLatency", "availability"),
    ("HighErrorRate", None, None, None, "unknown", "HighErrorRate", "availability"),
])
def test_runbook_selection(alert, up, latency, errors, state, first, instruction):
    def sample(_, expr):
        if "up{" in expr:
            return up, 123
        return (latency if "quantile" in expr else errors), 123

    result = guidance(alert, investigate("", sample)["checks"])
    assert result["signal_at_start"] == state
    assert result["first_runbook"] == f"runbooks/{first}.md"
    book = Path(__file__).resolve().parents[2] / result["first_runbook"]
    assert "## 1. Assess" in book.read_text()
    assert instruction in result["next_check"]
