import json
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pytest

from correlate import LIMIT, correlate, ns, select, summarize

START = "2026-01-01T00:00:00+00:00"
END = "2026-01-01T00:01:00+00:00"
RECORD = dict(name="HighLatency", status="resolved", starts_at=START, ends_at=END,
              fingerprint="one", runbook="untrusted")
LO, HI = ns(START), ns(END)


def response(*rows):
    return {"status": "success", "data": {"resultType": "streams",
            "result": [{"values": rows}] if rows else []}}


def test_selection():
    other = dict(RECORD, starts_at=END)
    assert select([other, RECORD]) == other
    assert select([other, RECORD], "one", "2026-01-01T01:00:00+01:00") == RECORD
    with pytest.raises(ValueError):
        select([RECORD], "two")
    with pytest.raises(ValueError):
        select([RECORD, other], "one")


def test_exact_window_and_counts():
    with patch("correlate.urlopen") as http:
        http.return_value.__enter__.return_value.read.return_value = json.dumps(
            response([str(LO), "200 500"], [str(HI - 1), "500 501"]))
        report = correlate(RECORD, "lab", "http://localhost:3100")
    params = parse_qs(urlsplit(http.call_args.args[0]).query)
    assert params["start"] == [str(LO)] and params["end"] == [str(HI)]
    assert 'compose_service="backend-service"' in params["query"][0]
    assert 'compose_project="lab"' in params["query"][0]
    assert report["state"] == "observed"
    assert report["requests"] == 2 and report["http_5xx"] == report["over_500_ms"] == 1
    assert report["runbook"] == "runbooks/HighLatency.md"


@pytest.mark.parametrize("row", [[HI, "200 50"], [LO - 1, "500 20"], [LO, "500 NaN"],
                                 [LO, "0 50"], [LO, "200 -1"], [LO, "raw log"]])
def test_bad_samples(row):
    with pytest.raises(ValueError):
        summarize(response(row), LO, HI)


def test_empty_unavailable_and_limit():
    assert summarize(response(), LO, HI) == {"state": "empty"}
    assert summarize(response(*([[LO, "200 1"]] * LIMIT)), LO, HI)["state"] == "sample"
    with pytest.raises(ValueError):
        summarize({"status": "error", "data": {}}, LO, HI)
    with patch("correlate.urlopen", side_effect=TimeoutError):
        assert correlate(RECORD, "lab", "http://loki")["state"] == "unavailable"


def test_active_episode():
    with patch("correlate.urlopen") as http:
        http.return_value.__enter__.return_value.read.return_value = json.dumps(response())
        record = dict(RECORD, starts_at="2000-01-01T00:00:00Z", status="firing", ends_at=None)
        assert correlate(record, "lab", "http://loki")["state"] == "empty"


@pytest.mark.parametrize("record, project", [(RECORD, 'a"'), (dict(RECORD, status="bad"), "lab"),
                                              (dict(RECORD, ends_at=START), "lab")])
def test_invalid_inputs(record, project):
    with pytest.raises(ValueError):
        correlate(record, project, "http://loki")


def test_cli(monkeypatch, capsys):
    import io
    import sys
    import correlate as cli
    monkeypatch.setattr(sys, "argv", ["correlate", "--project", "lab"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([RECORD])))
    with patch("correlate.urlopen", side_effect=TimeoutError):
        assert cli.main() == 2
    assert json.loads(capsys.readouterr().out)["state"] == "unavailable"
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))
    with pytest.raises(SystemExit):
        cli.main()


def test_diagnose_partial_data(monkeypatch, capsys, tmp_path):
    import io
    import sys
    import correlate as cli

    monkeypatch.setenv("PROMETHEUS_URL", "http://private.example")
    monkeypatch.setattr(sys, "argv", ["correlate", "--project", "lab", "--diagnose",
                                      "--history", str(tmp_path / "missing")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([RECORD])))
    with patch("correlate.urlopen", side_effect=TimeoutError), patch("investigate.urlopen") as http:
        http.return_value.__enter__.return_value.read.side_effect = [
            json.dumps({"status": "success", "data": {"result": [{"value": [stamp, val]}]}})
            for stamp, val in [(LO // 10**9, "1"), (HI // 10**9, "700"), (LO // 10**9, "NaN")]]
        assert cli.main() == 2
    out = capsys.readouterr().out
    assert "private.example" not in out and "untrusted" not in out
    report = json.loads(out)
    assert report["state"] == "unavailable" and report["deployments"]["state"] == "missing"
    assert report["alertmanager_status"] == "resolved"
    assert report["runbook"] == "runbooks/HighLatency.md" and report["next_check"]
    assert parse_qs(urlsplit(report["loki_path"]).query)["start"] == [str(LO)]
    checks = report["metrics"]["checks"]
    assert checks["ServiceDown"]["state"] == "within_limit"
    assert checks["HighLatency"]["state"] == checks["HighErrorRate"]["state"] == "unknown"
    assert len(http.call_args_list) == len(checks) == 3
    for call, check in zip(http.call_args_list, checks.values()):
        assert call.args[0] == "http://private.example" + check["path"]
        assert parse_qs(urlsplit(check["path"]).query) == {"time": [START], "query": [check["promql"]]}
