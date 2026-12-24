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
    ("Running", events("current"), "unknown"),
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
                      None if isinstance(records, TimeoutError) else int(records == events("current"))}


def test_fetch_success():
    conn = Mock()
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = b"ok"
    assert lab.fetch(conn, "/metrics", {}) == "ok"
    conn.request.assert_called_once_with("GET", "/metrics", headers={})
    conn.close.assert_called_once()


def lifecycle(ready=1, restarts=1, uid="current", container="app"):
    labels = f'namespace="ops-lab",pod="lab-pod",uid="{uid}"'
    return (f'kube_pod_status_ready{{{labels},condition="true"}} {ready}\n'
            f'kube_pod_container_status_restarts_total{{{labels},container="{container}"}} {restarts}\n')


@pytest.mark.parametrize("ready,restarts,state", [
    (0, 0, "running_not_ready"), (0, 2, "running_not_ready"),
    (1, 0, "ready"), (1, 1, "ready_after_restart"),
])
def test_running_snapshot(ready, restarts, state, tmp_path):
    token = tmp_path / "token"
    token.write_text("synthetic")
    samples = metric(phase="Running") + lifecycle(ready, restarts) + lifecycle(uid="old")
    with patch("k3s_status.fetch", side_effect=[samples, events("old")]), \
            patch("k3s_status.ssl.create_default_context"):
        report = lab.snapshot(6443, 8080, "ca", token)
    assert report == {"phase": "Running", "state": state, "ready": bool(ready),
                      "restarts": restarts, "scheduling_warnings": 0}


@pytest.mark.parametrize("data", [
    lifecycle(uid="old"), lifecycle(container="sidecar"), lifecycle(ready=2),
    lifecycle(restarts=-1), lifecycle(restarts="NaN"), lifecycle(restarts=1.5),
    lifecycle() + lifecycle(),
])
def test_reject_ambiguous_lifecycle(data):
    assert lab.running_status(data, "current") == {"state": "unknown"}
