from unittest.mock import patch

import pytest

import vm


@pytest.mark.parametrize("node,http,state", [
    (1, 1, "both_ok"), (0, 1, "node_scrape_failed"),
    (1, 0, "http_probe_failed"), (0, 0, "both_failed"),
    (1, None, "unknown"), (None, 0, "unknown"), (None, None, "unknown"),
])
def test_snapshot(node, http, state):
    with patch("vm.query", side_effect=[(node, 0), (http, 0)]) as query:
        assert vm.snapshot("local") == {"node_scrape": node, "http_probe": http, "state": state}
    node_expr, probe_expr = [c.args[1] for c in query.call_args_list]
    assert 'up{job="vm-node"}' in node_expr
    assert 'probe_success{job="vm-http"}' in probe_expr
    assert 'up{job="vm-http"}' in probe_expr and '== 1' in probe_expr
    assert all("timestamp(" in expr and "< 15" in expr for expr in (node_expr, probe_expr))


@pytest.mark.parametrize("error", [OSError(), ValueError(), (2, 0)])
def test_partial_failure_preserves_http(error):
    with patch("vm.query", side_effect=[error, (1, 0)]):
        assert vm.snapshot("local") == {"node_scrape": None, "http_probe": 1, "state": "unknown"}


def test_cli_unreachable_prometheus(monkeypatch, capsys):
    import json
    import runpy
    import socket

    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        monkeypatch.setenv("PROMETHEUS_URL", f"http://127.0.0.1:{unused.getsockname()[1]}")
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        runpy.run_path(vm.__file__, run_name="__main__")
    assert json.loads(capsys.readouterr().out) == {
        "node_scrape": None, "http_probe": None, "state": "unknown"}
