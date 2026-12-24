import json
import sys

import pytest

import latency

GOOD = dict(targets=1, scrapes=60, up=1, age=5, resets=0, requests=100, recent=1, p95_ms=500)


@pytest.mark.parametrize("field,value,reason", [
    ("targets", 2, "unreliable_scrape"), ("up", 0, "unreliable_scrape"),
    ("age", None, "unreliable_scrape"), ("age", 11, "unreliable_scrape"),
    ("scrapes", 58, "unreliable_scrape"), ("requests", 99, "insufficient_traffic"),
    ("recent", 0, "insufficient_traffic"), ("recent", None, "insufficient_traffic"),
    ("resets", 1, "unreliable_histogram"), ("p95_ms", None, "unreliable_histogram"),
])
def test_quality(field, value, reason):
    assert latency.quality({**GOOD, field: value}, 300) == reason


@pytest.mark.parametrize("before,after", [(0, 700), (600, 899), (800, 700), (500, 10**12)])
def test_invalid_intervals(before, after):
    with pytest.raises(ValueError):
        latency.compare("", before, after)


@pytest.mark.parametrize("slow,calm,outcome", [
    (501, 500, "recovered"), (501, 501, "still_high"),
    (500, 499, "no_initial_breach"), (None, 100, "unknown"), (600, None, "unknown"),
])
def test_cli(monkeypatch, capsys, slow, calm, outcome):
    calls = []

    def read(url, expr, end):
        calls.append((expr, end))
        values = {**GOOD, "p95_ms": slow if end == 600 else calm}
        return list(values.values())[(len(calls) - 1) % len(values)], end

    monkeypatch.setattr(latency, "query", read)
    monkeypatch.setattr(sys, "argv", ["latency.py", "600", "900"])
    assert latency.main() == (0 if outcome == "recovered" else 1)
    result = json.loads(capsys.readouterr().out)
    assert result["result"] == outcome
    assert [e for _, e in calls] == [600] * 8 + [900] * 8
    assert calls[-1][0] == latency.P95.replace("[5m]", "[300s]")


def test_read_error(monkeypatch):
    def fail(*args):
        raise TimeoutError

    monkeypatch.setattr(latency, "query", fail)
    report = latency.compare("", 600, 900)
    assert report["before"]["quality"] == "query_failed"
    assert report["result"] == "unknown"


def test_invalid_cli(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["latency.py", "900", "600"])
    with pytest.raises(SystemExit) as exc:
        latency.main()
    assert exc.value.code == 2
