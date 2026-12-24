import json
import runpy
import subprocess
from unittest.mock import patch

import pytest

import unit_status as unit


@pytest.mark.parametrize("state", sorted(unit.STATES))
def test_loaded(state):
    with patch("unit_status.run", return_value=f"ActiveState={state}\nLoadState=loaded\n"):
        assert unit.status() == state


@pytest.mark.parametrize("raw", ["", "bad", "LoadState=not-found\nActiveState=inactive",
                                  "LoadState=loaded\nActiveState=unexpected"])
def test_unknown_state(raw):
    with patch("unit_status.run", return_value=raw):
        assert unit.status() == "unknown"


@pytest.mark.parametrize("raw", ["invalid", "{}", "null", '{"PRIORITY":8}',
                                  '{"PRIORITY":"11"}', '{"PRIORITY":"3"}\n' * 21])
def test_reject_invalid_records(raw):
    with patch("unit_status.run", return_value=raw):
        assert unit.journal() == {"state": "unavailable"}


@pytest.mark.parametrize("levels,expected", [
    ([], {"state": "empty", "events": 0, "errors": 0}),
    (range(8), {"state": "observed", "events": 8, "errors": 4}),
    ([3] * 20, {"state": "sample", "events": 20, "errors": 20}),
])
def test_priority_counts(levels, expected):
    data = "\n".join(json.dumps({"PRIORITY": str(n), "MESSAGE": "private"}) for n in levels)
    with patch("unit_status.run", return_value=data):
        assert unit.journal() == expected


def test_independent_failure_and_read_only_arguments():
    with patch("subprocess.check_output", side_effect=[
            subprocess.TimeoutExpired("systemctl", 10), '{"PRIORITY":"3"}']) as call:
        report = unit.snapshot()
    assert report["active_state"] == "unknown"
    assert report["journal"]["errors"] == 1
    status, journal = call.call_args_list
    assert status.args[0][:2] == ("systemctl", "show")
    assert status.args[0][-1] == "ops-lab.service"
    assert journal.args[0] == ("journalctl", "--no-pager", "--boot=0", "--since=-15min",
                               "--lines=20", "--output=json", "--output-fields=PRIORITY",
                               "_SYSTEMD_UNIT=ops-lab.service")
    for request in (status, journal):
        assert request.kwargs == {"text": True, "stderr": subprocess.DEVNULL, "timeout": 10}


def test_cli_no_journal_access(capsys):
    with patch("subprocess.check_output", side_effect=[
            "LoadState=loaded\nActiveState=failed", PermissionError("private")]):
        runpy.run_path(unit.__file__, run_name="__main__")
    assert json.loads(capsys.readouterr().out) == {
        "unit": "ops-lab.service", "active_state": "failed", "journal": {"state": "unavailable"}}
