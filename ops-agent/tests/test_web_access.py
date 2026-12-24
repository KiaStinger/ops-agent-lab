"""Exercise the real HTTP/WS server on a random loopback port without calling an LLM."""
import asyncio
import secrets
import shutil
import socket
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

import web
import web_access as policy

REPORT = "report_20251010_121212.html"


@pytest.fixture
def server(tmp_path, monkeypatch):
    shutil.copytree(web.BASE_DIR / "static", tmp_path / "static")
    (tmp_path / "config.yaml").write_text("llm:\n  provider: unavailable\nprometheus: {url: http://127.0.0.1:0}\n")
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / REPORT).write_text("<p>local report</p>")
    (reports / "report_20251010_121213.html").symlink_to(tmp_path / "config.yaml")
    monkeypatch.setattr(web, "BASE_DIR", tmp_path)
    password = secrets.token_urlsafe(32)
    monkeypatch.setenv("OPS_WEB_PASSWORD", password)
    viewer = secrets.token_urlsafe(32)
    monkeypatch.setenv("OPS_DASHBOARD_PASSWORD", viewer)
    monkeypatch.delenv("OPS_WEB_REPORTS", raising=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        instance = uvicorn.Server(uvicorn.Config(web.app, log_level="error", proxy_headers=False))
        thread = threading.Thread(target=instance.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if instance.started:
                    break
                time.sleep(0.025)
            assert instance.started
            with httpx.Client(base_url=origin, trust_env=False) as client:
                yield SimpleNamespace(viewer=("viewer", viewer), client=client, origin=origin, auth=("ops", password),
                                      ws=f"ws://127.0.0.1:{port}/ws")
        finally:
            instance.should_exit = True
            thread.join(5)
            assert not thread.is_alive()


def test_startup_requires_password(monkeypatch):
    monkeypatch.delenv("OPS_WEB_PASSWORD", raising=False)

    async def start():
        async with web.lifespan(web.app):
            pytest.fail()

    with pytest.raises(RuntimeError, match="OPS_WEB_PASSWORD"):
        asyncio.run(start())


def test_http_and_reports(server, monkeypatch):
    client, auth = server.client, server.auth
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("ops", "wrong")).status_code == 401
    assert client.get("/", auth=("other", auth[1])).status_code == 401
    assert client.get("/", auth=auth, headers={"Host": "other.invalid"}).status_code == 403
    page = client.get("/", auth=auth)
    assert page.status_code == 200 and "/ws-ticket" in page.text
    assert page.headers["cache-control"] == "no-store" and auth[1] not in page.text
    assert client.get("/openapi.json").status_code == 404
    path = "/reports/" + REPORT
    assert client.get(path).status_code == 401
    assert client.get(path, auth=auth).status_code == 404
    monkeypatch.setattr(web.app.state, "reports", True)
    assert client.get(path).status_code == 401
    report = client.get(path, auth=auth)
    assert report.status_code == 200 and "local report" in report.text
    assert "sandbox" in report.headers["content-security-policy"]
    for name in ("other.html", "report_20251010_121213.html", "report_20251010_121214.html"):
        assert client.get("/reports/" + name, auth=auth).status_code == 404


def ticket(server):
    response = server.client.post("/ws-ticket", auth=server.auth, headers={"Origin": server.origin})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()["ticket"]


def test_ticket_bound_to_origin_and_consumed_once(server):
    client = server.client
    assert client.post("/ws-ticket", headers={"Origin": server.origin}).status_code == 401
    assert client.post("/ws-ticket", auth=server.auth).status_code == 403
    assert client.post("/ws-ticket", auth=server.auth, headers={"Origin": "null"}).status_code == 403
    protocols = ["ops-v1", ticket(server)]
    for origin, offered in ((None, protocols), ("http://other.invalid", protocols),
                            (server.origin, None), (server.origin, ["ops-v1", "unknown"])):
        with pytest.raises(InvalidStatus) as error:
            connect(server.ws, origin=origin, subprotocols=offered)
        assert error.value.response.status_code == 403
    with connect(server.ws, origin=server.origin, subprotocols=protocols) as ws:
        assert ws.subprotocol == "ops-v1"
        ws.send('{"message": " "}')
        ws.send('{"message": "check"}')
        assert "Agent unavailable" in ws.recv(timeout=3)
        with pytest.raises(ConnectionClosed):
            ws.recv(timeout=3)
    with pytest.raises(InvalidStatus):
        connect(server.ws, origin=server.origin, subprotocols=protocols)
    with connect(server.ws, origin=server.origin, subprotocols=["ops-v1", ticket(server)]) as ws:
        ws.send("invalid")
        with pytest.raises(ConnectionClosed):
            ws.recv(timeout=3)


def test_policy_boundaries(monkeypatch):
    assert not policy.authenticated(SimpleNamespace(username="ops", password=""), "")
    remote = {"server": ("127.0.0.1", 80), "client": ("192.0.2.1", 1234)}
    assert policy.local_origin(remote, {}, required=False) is None
    grants = policy.Tickets()
    monkeypatch.setattr(policy.time, "monotonic", lambda: 10)
    issued = [grants.issue("first") for _ in range(64)]
    assert grants.issue("first") is None
    assert not grants.consume("other", ["ops-v1", issued[0]])
    assert not grants.consume("first", ["other", issued[1]])
    monkeypatch.setattr(policy.time, "monotonic", lambda: 40)
    assert not grants.consume("first", ["ops-v1", issued[1]])
    assert grants.issue("first") and len(grants.pending) == 1


def test_provider_failure_is_local_and_sanitized(server, monkeypatch):
    # The SDK targets this same loopback server, where /v1/messages returns 404.
    # No provider account, external request or model response is needed.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server.origin)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("LAB_TEST_ONLY", secrets.token_urlsafe(32))
    monkeypatch.setattr(web, "_config", {
        "llm": {"provider": "anthropic", "api_key_env": "LAB_TEST_ONLY"},
        "agent": {"enable_legacy_tools": True},
    })
    instance = web.build_agent(web._config)
    assert instance.registry.tool_count == 1 and not instance._generate_report
    with connect(server.ws, origin=server.origin, subprotocols=["ops-v1", ticket(server)]) as ws:
        import json
        for _ in range(2):
            ws.send('{"message":"local check"}')
            assert json.loads(ws.recv(timeout=8)) == {"type": "error", "text": "Agent task failed"}
            assert json.loads(ws.recv(timeout=3)) == {"type": "done"}


def test_dashboard_read_only(server, monkeypatch):
    c, auth = server.client, server.viewer
    monkeypatch.setattr(web.app.state, "reports", True)
    for route in ("/dashboard", "/api/dashboard"):
        assert c.get(route).status_code == 401
        assert c.get(route, auth=auth, headers={"Host": "other.invalid"}).status_code == 403
        for user in [server.auth, auth]:
            response = c.get(route, auth=user)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            assert user[1] not in response.text
            if route == "/api/dashboard":
                assert len(response.json()["signals"]) == 3
                assert all(s["alert"] == s["state"] == "unknown" for s in response.json()["signals"])
    for route in ("/", "/reports/" + REPORT):
        assert c.get(route, auth=auth).status_code == 401
    assert c.post("/ws-ticket", auth=auth, headers={"Origin": server.origin}).status_code == 401
    monkeypatch.setattr(web.app.state, "viewer", "")
    assert c.get("/dashboard", auth=("viewer", "")).status_code == 401


def test_viewer_password_is_distinct(server, monkeypatch):
    async def start():
        async with web.lifespan(web.app):
            pytest.fail()

    for invalid in ("short", server.auth[1]):
        monkeypatch.setenv("OPS_DASHBOARD_PASSWORD", invalid)
        with pytest.raises(RuntimeError, match="OPS_DASHBOARD_PASSWORD"):
            asyncio.run(start())


def test_episode_api(server, monkeypatch, tmp_path):
    import json
    import sqlite3
    from contextlib import closing
    import dashboard
    import deployments

    path, db = tmp_path / "snapshot", tmp_path / "ledger"
    monkeypatch.setattr(dashboard, "SNAPSHOT", path)
    monkeypatch.setattr(deployments, "DEFAULT_DB", db)
    monkeypatch.setenv("LOKI_URL", "http://127.0.0.1:0")
    row = dict(name="HighLatency", starts_at="2024-01-01T00:00:00Z",
               status="resolved", ends_at="2024-01-01T00:10:00Z")
    dashboard.export([row], path, "private-project")
    client = server.client
    def route():
        h = client.get("/api/dashboard", auth=server.viewer).json()["history"]
        assert "private-project" not in json.dumps(h)
        return "/api/dashboard/episodes/" + h["revision"] + "/"

    url = route()
    assert client.get(url+"0").status_code == 401
    for i in ("-1", "1"):
        assert client.get(url+i, auth=server.auth).status_code == 409
    result = client.get(url+"0", auth=server.viewer)
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["logs"]["state"] == "unavailable"
    assert result.json()["starts"]["state"] == "missing"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE starts (project, started, image, action)")
        for project, minute in [("private-project", "01"), ("other", "02"), ("private-project", "10")]:
            conn.execute("INSERT INTO starts VALUES (?, ?, ?, ?)",
                         (project, f"2024-01-01T00:{minute}:00.000000+00:00", "private-image", "manual"))
    result = client.get(url+"0", auth=server.auth)
    assert "private" not in result.text and "manual" not in result.text
    assert result.json()["starts"]["events"] == [
        dict(at="2024-01-01T00:01:00+00:00", phase="during", changed=None)]
    dashboard.export([dict(row, status="firing")], path, "private-project")
    assert client.get(url+"0", auth=server.viewer).status_code == 409
    db.write_text("broken")
    result = client.get(route()+"0", auth=server.viewer).json()
    assert result["logs"]["truncated"] and result["starts"]["state"] == "unavailable"
