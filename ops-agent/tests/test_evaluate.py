import json
import socket
import sys
from unittest.mock import patch

import pytest

import evaluate as ev


def test_offline(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["evaluate"])
    with patch("evaluate.HTTPConnection", side_effect=AssertionError):
        assert ev.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["baseline"]["correct"] == report["total"] == 8
    assert report["baseline"]["correct_abstentions"] == 2
    assert report["baseline"]["missed_breaches"] == 0
    assert "model" not in report


def test_real_refused_connection(monkeypatch, capsys):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        monkeypatch.setattr(sys, "argv", ["evaluate", "--local-port", str(unused.getsockname()[1])])
        assert ev.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["model"]["missed_breaches"] == 4
    assert report["model"]["unavailable"] == report["baseline"]["correct"] == 8
    assert report["model"]["correct"] == report["model"]["correct_abstentions"] == 0


@pytest.mark.parametrize("status,body,expected", [
    (503, b"", "unavailable"), (200, b"{}", "invalid"),
    (200, b'{"choices":[{"message":{"content":"latency\\n"}}]}', "latency"),
    (200, b'{"choices":[{"message":{"content":"restart now"}}]}', "invalid"),
])
def test_protocol_only(status, body, expected):
    with patch("evaluate.HTTPConnection") as client:
        response = client.return_value.getresponse.return_value
        response.status, response.read.return_value = status, body
        assert ev.classify((1, 750, 0), 18081) == expected
        client.assert_called_once_with("127.0.0.1", 18081, timeout=15)
        payload = json.loads(client.return_value.request.call_args.args[2])
        assert payload["messages"][0]["content"] == ev.PROMPT + json.dumps(
            {"up": 1, "p95_ms": 750, "error_ratio": 0})
        client.return_value.close.assert_called_once()


def test_bad_port(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["evaluate", "--local-port", "0"])
    with pytest.raises(SystemExit):
        ev.main()
