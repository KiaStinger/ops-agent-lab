import os
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

# Read at module import time by main.py, so they must be set before the import below.
os.environ.setdefault("METRICS_PORT", "19464")
os.environ.setdefault("TEMPO_ENDPOINT", "http://localhost:4318/v1/traces")
os.environ.setdefault("BACKEND_URL", "http://backend-service.invalid:8000")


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


def _stub(main_module, response=None, exc=None):
    """Replace the outgoing backend call so tests never touch the network."""

    def _call(url, *args, **kwargs):
        if exc is not None:
            raise exc
        return response

    return patch.object(main_module._client, "get", side_effect=_call)


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200


def test_work_ok_passes_backend_payload_through(client, main_module):
    backend_response = httpx.Response(
        200,
        json={"status": "ok", "delay_ms": 42},
        request=httpx.Request("GET", "http://backend-service/process"),
    )
    with _stub(main_module, response=backend_response):
        r = client.get("/work")

    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "request_id" in body
    assert body["backend"] == {"status": "ok", "delay_ms": 42}


def test_work_propagates_backend_failure(client, main_module):
    backend_response = httpx.Response(
        500,
        text="boom",
        request=httpx.Request("GET", "http://backend-service/process"),
    )
    with _stub(main_module, response=backend_response):
        r = client.get("/work")

    assert r.status_code == 500
    assert r.text == "boom"


def test_work_handles_backend_unreachable(client, main_module):
    # A transport error must be reported as an error, not crash the edge service.
    with _stub(main_module, exc=httpx.ConnectError("backend down")):
        r = client.get("/work")

    assert r.status_code == 500
    assert r.text == "boom"
