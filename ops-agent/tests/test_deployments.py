import json
import sys

import pytest

import deployments as d

START = "2026-01-01T01:00:00Z"
END = "2026-01-01T02:00:00Z"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "starts.db"

    def record(time, image="a", project="lab", running="true", service="backend-service"):
        fields = f"{running} {project} {service} 2026-01-01T{time} sha256:{image * 64}"
        monkeypatch.setattr(d, "docker", lambda *args: "backend" if args[0] == "compose" else fields)
        return d.observe("up", path)

    return path, record


def test_window_and_restarts(ledger):
    path, record = ledger
    record("00:29:59.999999Z")
    assert record("00:30:00Z")["recorded"]
    assert not record("01:30:00+01:00")["recorded"]
    record("01:00:00Z")
    record("01:01:00Z", project="other")
    record("01:59:59.999999999Z", "b")
    record("02:00:00Z")
    report = d.history("lab", START, END, path)
    assert report["state"] == "observed"
    assert [(e["phase"], e["image_changed"]) for e in report["events"]] == [
        ("before", None), ("during", False), ("during", True)]
    assert d.history("unknown", START, END, path)["state"] == "empty"


def test_limit(ledger):
    path, record = ledger
    for i in range(51):
        record(f"01:00:{i:02}Z")
    report = d.history("lab", START, END, path)
    assert report["state"] == "sample"
    assert len(report["events"]) == 50
    assert report["events"][0]["started_at"].startswith("2026-01-01T01:00:01.")


def test_no_data(ledger):
    path, _ = ledger
    assert d.history("lab", START, END, path)["state"] == "missing"
    assert not path.exists()
    path.write_bytes(b"invalid database")
    assert d.history("lab", START, END, path)["state"] == "unavailable"


@pytest.mark.parametrize("kwargs", [{"running": "false"}, {"service": "other"}, {"image": "x"}])
def test_invalid(ledger, kwargs):
    path, record = ledger
    with pytest.raises(ValueError):
        record("01:00:00Z", **kwargs)
    assert not path.exists()


def test_cli(ledger, monkeypatch, capsys):
    path, record = ledger
    record("01:00:00Z")
    monkeypatch.setattr(sys, "argv", ["deployments.py", "--db", str(path)])
    d.main()
    assert json.loads(capsys.readouterr().out)["recorded"] is False
    monkeypatch.setattr(d, "docker", lambda *args: "one two")
    with pytest.raises(SystemExit) as exc:
        d.main()
    assert exc.value.code == 1
