import json
import runpy
import sys
from unittest.mock import patch

import pytest

import unit_status
import vm_diagnose as diag


def sample(name, value, state="active", instance="guest"):
    return {"metric": {"__name__": name, "state": state, "instance": instance},
            "value": [100, str(value)]}


def response(*rows):
    return {"status": "success", "data": {"resultType": "vector", "result": list(rows)}}


@pytest.mark.parametrize("rows", [
    [], [sample(diag.EVENTS, 10)], [sample(diag.OBSERVED, 85)], [sample(diag.OBSERVED, 101)],
    [sample(diag.OBSERVED, 100, "untrusted")], [sample(diag.OBSERVED, 99)] * 2,
    [sample(diag.OBSERVED, 100), sample(diag.EVENTS, 2, instance="other")],
])
def test_reject_bad_snapshot(rows):
    with pytest.raises(ValueError):
        diag.decode(response(*rows))


def test_invalid_response():
    with pytest.raises(ValueError):
        diag.decode(dict(response(), status="error"))


@pytest.mark.parametrize("events,errors,expected", [
    (0, 0, "empty"), (5, 1, "observed"), (20, 3, "sample"), (21, 0, "unavailable"),
    (2, 3, "unavailable"), (5, -1, "unavailable"), (1.5, 0, "unavailable"),
])
def test_journal(events, errors, expected):
    result = diag.decode(response(sample(diag.OBSERVED, 86), sample(diag.EVENTS, events),
                                  sample(diag.ERRORS, errors)))
    assert result["journal"]["state"] == expected
    assert result["active_state"] == "active"


@pytest.mark.parametrize("http,state,expected", [
    (1, "active", "serving"), (0, "active", "active_http_failed"),
    (0, "failed", "http_and_unit_failed"), (0, "inactive", "http_and_unit_inactive"),
    (1, "failed", "conflicting"), (1, "inactive", "conflicting"),
    (None, "active", "unknown"), (1, "unknown", "unknown"),
])
def test_combination(http, state, expected):
    with patch("vm.snapshot", return_value={"node_scrape": 1, "http_probe": http}), \
            patch("vm_diagnose.urlopen") as request:
        request.return_value.__enter__.return_value.read.return_value = json.dumps(
            response(sample(diag.OBSERVED, 99, state)))
        report = diag.diagnose("http://localhost")
    assert report["assessment"] == expected
    assert report["service"]["journal"]["state"] == "unavailable"


def test_unreachable():
    with patch("vm.snapshot", return_value={"node_scrape": 1, "http_probe": 0}), \
            patch("vm_diagnose.urlopen", side_effect=TimeoutError):
        assert diag.diagnose("http://localhost")["assessment"] == "unknown"


def test_skip_on_scrape_failure(capsys):
    with patch("vm.snapshot", return_value={"node_scrape": 0, "http_probe": 1}), \
            patch("urllib.request.urlopen", side_effect=AssertionError):
        runpy.run_path(diag.__file__, run_name="__main__")
    report = json.loads(capsys.readouterr().out)
    assert report["http_probe"] == 1
    assert report["assessment"] == "unknown"


def test_only_counts_in_metrics(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["unit_status.py", "--metrics"])
    with patch("subprocess.check_output", side_effect=[
            "LoadState=loaded\nActiveState=failed", '{"PRIORITY":"3","MESSAGE":"private"}']):
        runpy.run_path(unit_status.__file__, run_name="__main__")
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith('ops_lab_unit_observed_seconds{state="failed"} ')
    assert lines[1:] == ["ops_lab_journal_events 1", "ops_lab_journal_errors 1"]
    assert list(unit_status.metrics({"active_state": "unknown", "journal": {"state": "unavailable"}}, 10)) == [
        'ops_lab_unit_observed_seconds{state="unknown"} 10']
