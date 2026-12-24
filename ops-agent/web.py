"""
web.py — Web UI entry point for AI DevOps Agent.

Runs a FastAPI server with WebSocket streaming so you can watch
the agent reason and act in real time inside a browser.

Usage:
    python web.py          # set OPS_WEB_PASSWORD first
    python web.py --port 9000
"""

from agent.providers import create_client
import asyncio
import dashboard
import json
import os
import sys
import re
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
import yaml
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic
from web_access import Tickets, authenticated, local_origin, valid_password

load_dotenv()


BASE_DIR = Path(__file__).parent


# ── Config ────────────────────────────────────────────────────────────────────

def load_config(path: str = "config.yaml") -> dict:
    full = BASE_DIR / path
    if not full.exists():
        print(f"[error] Config not found: {full}. Copy config.example.yaml → config.yaml")
        sys.exit(1)
    with open(full, encoding="utf-8") as f:
        return yaml.safe_load(f)


# ── Agent factory ─────────────────────────────────────────────────────────────

def build_agent(config: dict, on_event=None):
    """Create a fresh AgentCore instance for one browser session."""
    from agent.core import AgentCore
    from agent.registry import ToolRegistry
    from tools.lab import LabTool

    client = create_client(config.get("llm", {}))
    registry = ToolRegistry()
    registry.register(LabTool(config.get("prometheus", {}).get("url", "http://localhost:9090")))
    settings = {**config.get("agent", {}), "generate_report": False}
    return AgentCore(client, registry, settings, on_event=on_event)


# ── FastAPI app ───────────────────────────────────────────────────────────────

_config: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _config
    password = os.getenv("OPS_WEB_PASSWORD", "")
    if not valid_password(password):
        raise RuntimeError("Set OPS_WEB_PASSWORD to 24–128 printable ASCII characters without spaces")
    _config = load_config()
    viewer = os.getenv("OPS_DASHBOARD_PASSWORD", "")
    if viewer and (viewer == password or not valid_password(viewer)):
        raise RuntimeError("Use a distinct strong OPS_DASHBOARD_PASSWORD")
    app.state.viewer = viewer
    app.state.password = password
    app.state.tickets = Tickets()
    app.state.reports = os.getenv("OPS_WEB_REPORTS") == "1"
    yield


app = FastAPI(title="AI DevOps Agent", lifespan=lifespan, openapi_url=None)
basic = HTTPBasic(auto_error=False)


@app.middleware("http")
async def response_headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def operator(request: Request, credentials=Depends(basic)):
    origin = local_origin(request.scope, request.headers, required=request.method == "POST")
    if not origin:
        raise HTTPException(403)
    if not authenticated(credentials, app.state.password):
        raise HTTPException(401, headers={"WWW-Authenticate": 'Basic realm="Ops Lab"'})
    return origin


def dashboard_user(request: Request, credentials=Depends(basic)):
    if authenticated(credentials, app.state.viewer, "viewer"):
        if not local_origin(request.scope, request.headers, required=False):
            raise HTTPException(403)
        return "viewer"
    operator(request, credentials)
    return "ops"


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(role=Depends(dashboard_user)):
    page = (BASE_DIR / "static" / "dashboard.html").read_text(encoding="utf-8")
    return page.replace("{{ROLE}}", role)


@app.get("/api/dashboard")
def dashboard_data(role=Depends(dashboard_user)):
    url = _config.get("prometheus", {}).get("url", "http://localhost:9090")
    return dashboard.snapshot(url)


@app.get("/api/dashboard/episodes/{revision}/{index}")
def episode_context(revision: str, index: int, role=Depends(dashboard_user)):
    result = dashboard.context(revision, index, os.getenv("LOKI_URL", "http://127.0.0.1:3100"))
    if result is None:
        raise HTTPException(409, "Refresh dashboard snapshot")
    return result


@app.get("/", response_class=HTMLResponse)
async def index(origin=Depends(operator)):
    return (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")


@app.post("/ws-ticket")
async def issue_ticket(origin=Depends(operator)):
    ticket = app.state.tickets.issue(origin)
    if ticket is None:
        raise HTTPException(429)
    return {"ticket": ticket}


@app.get("/reports/{name}")
def report(name: str, origin=Depends(operator)):
    if not app.state.reports or not re.fullmatch(r"report_[0-9]{8}_[0-9]{6}\.html", name):
        raise HTTPException(404)
    folder = BASE_DIR / "reports"
    path = folder / name
    if folder.is_symlink() or path.is_symlink() or not path.is_file():
        raise HTTPException(404)
    return HTMLResponse(path.read_bytes(), headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
    })


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    origin = local_origin(websocket.scope, websocket.headers, required=True)
    if not app.state.tickets.consume(origin, websocket.scope["subprotocols"]):
        await websocket.close(code=1008)
        return
    await websocket.accept(subprotocol="ops-v1")
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def on_event(event):
        if event["type"] == "error":
            event = {"type": "error", "text": "Agent task failed"}
        loop.call_soon_threadsafe(queue.put_nowait, event)

    agent = None
    try:
        while True:
            data = await websocket.receive_json()
            message = data.get("message") if isinstance(data, dict) else None
            if not isinstance(message, str) or not message.strip():
                continue
            if agent is None:
                agent = build_agent(_config, on_event=on_event)

            def run_task():
                try:
                    agent.run(message.strip())
                except Exception:
                    on_event({"type": "error"})
                finally:
                    on_event({"type": "done"})

            task = asyncio.create_task(asyncio.to_thread(run_task))
            while True:
                event = await queue.get()
                await websocket.send_json(event)
                if event["type"] == "done":
                    await task
                    break
    except WebSocketDisconnect:
        pass
    except json.JSONDecodeError:
        await websocket.close(code=1007)
    except Exception:
        await websocket.send_json({"type": "error", "text": "Agent unavailable"})
        await websocket.close(code=1011)


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1"])
    args = parser.parse_args()
    uvicorn.run("web:app", host=args.host, port=args.port, reload=False, proxy_headers=False, ws_max_size=65536)
