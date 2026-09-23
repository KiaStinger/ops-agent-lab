import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

# Read at module import time by main.py, so they must be set before the import below.
os.environ.setdefault("METRICS_PORT", "19465")
os.environ.setdefault("LOG_DIR", "")  # no access.log file during tests
os.environ.setdefault("ERROR_RATE", "0")
# Keep the test suite fast: no tail, and a 1–2 ms fast path.
os.environ.setdefault("FAST_MIN_MS", "1")
os.environ.setdefault("FAST_MAX_MS", "2")
os.environ.setdefault("TAIL_RATE", "0")


@pytest.fixture(scope="module")
def main_module():
    # Importing main starts a real Prometheus HTTP server; patch it away.
    with patch("prometheus_client.start_http_server"):
        import main

        yield main


@pytest.fixture(scope="module")
def client(main_module):
    with TestClient(main_module.app) as c:
        yield c


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_process_ok(client):
    # ERROR_RATE is 0 for the test run, so this path is deterministic.
    r = client.get("/process")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert 1 <= body["delay_ms"] <= 2


def test_process_error(client, main_module, monkeypatch):
    # ERROR_RATE is read from the module global on every call, so patching it
    # makes the failure path deterministic instead of probabilistic.
    monkeypatch.setattr(main_module, "ERROR_RATE", 1.0)
    r = client.get("/process")
    assert r.status_code == 500
    assert r.text == "boom"
