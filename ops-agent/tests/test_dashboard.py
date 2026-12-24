import json
import time
from datetime import datetime, timezone

import pytest

import dashboard as view
from receiver import Inbox


def test_receiver_projection(tmp_path):
    inbox = Inbox()
    alert = dict(labels={"alertname": "HighLatency"}, startsAt="2026-01-01T00:00:00Z",
                 status="firing", fingerprint="private")
    path = tmp_path / "data" / "dashboard.json"
    for status in ("firing", "resolved"):
        alert.update(status=status, endsAt="2026-01-01T00:01:00Z")
        inbox.accept(dict(version="4", alerts=[alert]))
        view.export(list(inbox.records.values()), path, "lab")
        assert "private" not in path.read_text() and path.stat().st_mode & 0o777 == 0o600
        at = json.loads(path.read_text())["at"]
        h = view.history(path, at + 300)
        assert h["state"] == "ready" and len(h["items"]) == 1
        assert h["items"][0]["status"] == status
        assert view.history(path, at + 301)["state"] == "stale"
        assert view.history(path, at - 1)["state"] == "unknown"
    row = h["items"][0]
    for invalid in ([dict(row, ends_at="2025-01-01T00:00:00Z")], [dict(row, name="other")],
                    [dict(row, status="unknown")], [row]*1001, {}):
        with pytest.raises(ValueError):
            view.export(invalid, path, "lab")
        assert view.history(path, at) == h
    view.export([row]*51, path, "lab")
    assert len(view.history(path, int(time.time()))["items"]) == 50
    path.write_text("invalid")
    assert view.history(path, at)["state"] == "unknown"


def test_gaps(tmp_path, monkeypatch):
    path = tmp_path / "range"
    rows = []
    payload = dict(status="success", data=dict(result=rows))
    monkeypatch.setattr(view, "urlopen", lambda url, timeout: path.open())
    def read():
        path.write_text(json.dumps(payload))
        return view.series("http://localhost", "up", 900)
    assert read() == [None]*61
    rows.append(dict(values=[[0,"0"],[15,"NaN"],[30,"-1"],[900,"1"]]))
    assert read() == [0]+[None]*59+[1]
    rows[0]["values"].append([901, "1"])
    with pytest.raises(ValueError):
        read()
    payload["warnings"] = ["partial"]
    with pytest.raises(ValueError):
        read()


def test_independent_sources(tmp_path, monkeypatch):
    now = int(time.time())
    def rule(age):
        return dict(state="pending", last_evaluation=datetime.fromtimestamp(now-age, timezone.utc).isoformat())
    monkeypatch.setattr(view, "alert_states", lambda url: {"ServiceDown":rule(0), "HighLatency":rule(180)})
    monkeypatch.setattr(view, "series", lambda url, expr, at: [None]*60+[0])
    down, latency, errors = view.snapshot("", tmp_path/"missing")["signals"]
    assert (down["alert"], down["state"]) == ("pending", "breach")
    assert latency["alert"] == errors["alert"] == "unknown"
    assert latency["state"] == "within_limit"


def test_context_bounds(tmp_path, monkeypatch):
    path = tmp_path / "snapshot"
    monkeypatch.setattr(view, "SNAPSHOT", path)
    row = dict(name="ServiceDown", starts_at="2024-01-01T00:00:00Z",
               ends_at="2024-01-01T00:00:00Z", status="resolved")
    view.export([row], path, "lab")
    saved = json.loads(path.read_text())
    assert view.context(saved["revision"], 0, "") is None
    path.write_text(json.dumps(dict(saved, revision="x"*32)))
    assert view.history(path, saved["at"])["state"] == "unknown"
    with pytest.raises(ValueError):
        view.export([row], path, "invalid project")
    view.export([dict(row, status="firing")], path, "lab")
    def failed(*args):
        raise OSError()
    monkeypatch.setattr(view.correlate, "log_window", failed)
    monkeypatch.setattr(view.deployments, "history", failed)
    saved = json.loads(path.read_text())
    report = view.context(saved["revision"], 0, "")
    assert report["logs"]["state"] == report["starts"]["state"] == "unavailable"
    assert datetime.fromisoformat(report["end"]).timestamp() == saved["at"]
    assert datetime.fromisoformat(report["logs"]["start"]).timestamp() == saved["at"] - 3600
