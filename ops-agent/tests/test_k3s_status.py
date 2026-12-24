import json
import sys
from unittest.mock import Mock, patch

import pytest

import k3s_status as lab


def metric(uid="current", phase="Pending", value=1, namespace="ops-lab"):
    return ('kube_pod_status_phase{pod="lab-pod",namespace="' + namespace +
            '",uid="' + uid + '",phase="' + phase + '"} ' + str(value) + '\n')


def events(*uids, more=""):
    return json.dumps({"kind": "EventList", "metadata": {"continue": more}, "items": [
        {"involvedObject": {"uid": uid}, "type": "Warning",
         "reason": "FailedScheduling", "message": "private"} for uid in uids]})


@pytest.mark.parametrize("data", ["", metric(value=0), metric(namespace="other"),
                                  metric()+metric("old"), metric(phase="invented"), metric("")])
def test_phase_requires_one_sample(data):
    with pytest.raises(ValueError):
        lab.phase(data)


def test_warning_identity_and_bounds():
    assert lab.warnings(events("old", "current"), "current") == 1
    assert lab.warnings(events("old"), "current") == 0
    for raw in (events(more="page"), events(*(["a"] * 101)), '{"kind":"PodList","items":[]}'):
        with pytest.raises(ValueError):
            lab.warnings(raw, "current")


@pytest.mark.parametrize("code,data", [(403, b""), (302, b""), (200, b"a" * 1048577)])
def test_fetch_rejects(code, data):
    conn = Mock()
    response = conn.getresponse.return_value
    response.status = code
    response.read.return_value = data
    with pytest.raises(ValueError):
        lab.fetch(conn, "/metrics", {})
    conn.close.assert_called_once()


@pytest.mark.parametrize("pod,records,state", [
    ("Pending", events("current"), "pending_with_scheduling_warning"),
    ("Running", events("current"), "observed"),
    ("Pending", events("old"), "observed"),
    ("Pending", TimeoutError(), "unknown"),
])
def test_report(pod, records, state, tmp_path, capsys, monkeypatch):
    token = tmp_path / "token"
    token.write_text("synthetic")
    monkeypatch.setattr(sys, "argv", ["status", "--token-file", str(token), "--ca", "ca",
                                      "--api-port", "6443", "--metrics-port", "8080"])
    with patch("k3s_status.fetch", side_effect=[metric(phase=pod), records]), \
            patch("k3s_status.ssl.create_default_context"):
        assert lab.main() == (2 if state == "unknown" else 0)
    report = json.loads(capsys.readouterr().out)
    assert report == {"state": state, "phase": pod, "scheduling_warnings":
                      None if state == "unknown" else int(records == events("current"))}


def test_fetch_success():
    conn = Mock()
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = b"ok"
    assert lab.fetch(conn, "/metrics", {}) == "ok"
    conn.request.assert_called_once_with("GET", "/metrics", headers={})
    conn.close.assert_called_once()
