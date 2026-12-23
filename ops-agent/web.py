"""
web.py — Web UI entry point for AI DevOps Agent.

Runs a FastAPI server with WebSocket streaming so you can watch
the agent reason and act in real time inside a browser.

Usage:
    python web.py          # starts on http://localhost:8000
    python web.py --port 9000
"""

from agent.providers import create_client
import asyncio
import json
import logging
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
import yaml
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

load_dotenv()

logger = logging.getLogger(__name__)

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
    from tools.pipeline import JenkinsPipelineTool
    from tools.ansible_tool import AnsibleTool
    from tools.lab import LabTool
    from tools.metrics import MetricsTool
    from tools.openshift import OpenShiftTool
    from tools.optimizer import ResourceOptimizerTool
    from tools.incident import IncidentCorrelatorTool
    from tools.predictor import PredictiveScalerTool

    llm_cfg = config.get("llm", {})
    llm_client = create_client(llm_cfg)

    registry = ToolRegistry()
    oc_cfg = config.get("openshift", {})
    prom_cfg = config.get("prometheus", {})
    registry.register(LabTool(prom_cfg.get("url", "http://localhost:9090")))
    settings = config.get("agent", {})
    if settings.get("enable_legacy_tools") is not True:
        return AgentCore(llm_client, registry, {**settings, "generate_report": False}, on_event=on_event)

    for cls, kwargs in [
        (JenkinsPipelineTool,    {"cfg": config.get("jenkins", {})}),
        (AnsibleTool,            {"cfg": config.get("ansible", {})}),
        (MetricsTool,            {"config_prometheus": prom_cfg, "config_grafana": config.get("grafana", {})}),
        (OpenShiftTool,          {"cfg": oc_cfg}),
        (ResourceOptimizerTool,  {"config_k8s": oc_cfg, "config_prometheus": prom_cfg}),
        (IncidentCorrelatorTool, {"config_k8s": oc_cfg, "config_prometheus": prom_cfg, "config_jenkins": config.get("jenkins", {})}),
        (PredictiveScalerTool,   {"config_k8s": oc_cfg, "config_prometheus": prom_cfg}),
    ]:
        try:
            # Tools accept either positional cfg or named kwargs depending on their __init__
            if "cfg" in kwargs:
                registry.register(cls(kwargs["cfg"]))
            else:
                registry.register(cls(**kwargs))
        except Exception as e:
            logger.warning("%s skipped: %s", cls.__name__, e)

    # Delegate tool — registered last so it has access to the full registry.
    try:
        from tools.delegate import DelegateToSpecialistTool
        from agent.specialists import ORCHESTRATOR_SYSTEM_PROMPT
        registry.register(DelegateToSpecialistTool(
            full_registry=registry,
            llm_config=llm_cfg,
        ))
        if not llm_client.system_prompt.strip():
            llm_client.system_prompt = ORCHESTRATOR_SYSTEM_PROMPT
    except Exception as e:
        logger.warning("DelegateToSpecialistTool skipped: %s", e)

    agent = AgentCore(
        llm_client=llm_client,
        registry=registry,
        config=config.get("agent", {}),
        on_event=on_event,
    )
    agent.report.prometheus_url = prom_cfg.get("url", "http://localhost:9090")
    agent.report.use_kubeconfig = not bool(os.environ.get(oc_cfg.get("token_env", ""), ""))
    return agent


# ── FastAPI app ───────────────────────────────────────────────────────────────

_config: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _config
    _config = load_config()
    logger.info("Provider: %s  Model: %s",
                _config.get('llm', {}).get('provider', 'anthropic'),
                _config.get('llm', {}).get('model', '?'))
    logger.info("Open http://localhost:8000  (or the port you specified)")
    yield


app = FastAPI(title="AI DevOps Agent", lifespan=lifespan)

# Serve generated HTML reports at /reports/<filename>
reports_dir = BASE_DIR / "reports"
reports_dir.mkdir(exist_ok=True)
app.mount("/reports", StaticFiles(directory=str(reports_dir)), name="reports")


@app.get("/", response_class=HTMLResponse)
async def index():
    return (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    loop = asyncio.get_event_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def on_event(event: dict):
        # Called from agent thread — safely schedule on the event loop.
        if event.get("type") == "report":
            path = event.get("path", "")
            event["url"] = "/reports/" + Path(path).name
        loop.call_soon_threadsafe(queue.put_nowait, event)

    agent = build_agent(_config, on_event=on_event)

    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            user_input = data.get("message", "").strip()
            if not user_input:
                continue

            def run_task():
                try:
                    agent.run(user_input)
                except Exception as e:
                    on_event({"type": "error", "text": str(e)})
                finally:
                    on_event({"type": "done"})

            threading.Thread(target=run_task, daemon=True).start()

            # Forward events to browser until task finishes.
            while True:
                event = await queue.get()
                await websocket.send_text(json.dumps(event))
                if event["type"] in ("done", "error"):
                    break

    except WebSocketDisconnect:
        pass


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    uvicorn.run("web:app", host=args.host, port=args.port, reload=False)
