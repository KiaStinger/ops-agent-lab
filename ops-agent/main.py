"""Entry point for the AI DevOps Agent CLI.

Initialisation order:

1. Load and validate ``config.yaml`` → :class:`~agent.settings.AppConfig`
2. Create the LLM client (Gemini, Groq or Anthropic).
3. Build an empty :class:`~agent.registry.ToolRegistry`.
4. Instantiate and register all tools.
5. Create :class:`~agent.core.AgentCore` and start the interactive REPL.

Quick start::

    cp config.example.yaml config.yaml   # fill in your API keys
    python main.py
    DevOps> Find zombie resources in the default namespace
"""

from __future__ import annotations

from agent.providers import create_client
import logging
import os
import sys

from dotenv import load_dotenv

load_dotenv()

from rich.console import Console
from rich.panel import Panel

from agent.core import AgentCore
from agent.registry import ToolRegistry
from agent.settings import AppConfig, load_config
from tools.ansible_tool import AnsibleTool
from tools.incident import IncidentCorrelatorTool
from tools.lab import LabTool
from tools.metrics import MetricsTool
from tools.openshift import OpenShiftTool
from tools.optimizer import ResourceOptimizerTool
from tools.pipeline import JenkinsPipelineTool
from tools.predictor import PredictiveScalerTool

console = Console()
logger = logging.getLogger(__name__)


def create_agent(config: AppConfig) -> AgentCore:
    """Initialise all components and return a ready-to-use :class:`AgentCore`.

    Args:
        config: Validated application configuration.

    Returns:
        Configured :class:`AgentCore` instance.
    """
    # ── 1. LLM client ─────────────────────────────────────────────────────
    console.print("\n[bold]1. Initializing LLM client...[/bold]")
    try:
        llm_client = create_client(config.llm.model_dump())
        console.print(f"   Provider: {config.llm.provider}")
        console.print(f"   Model:    [cyan]{config.llm.model}[/cyan]")
        console.print("   [green]Client configured[/green]")
    except ValueError as exc:
        console.print(f"   [bold red]{exc}[/bold red]")
        sys.exit(1)

    # ── 2. Tool registry ───────────────────────────────────────────────────
    console.print("\n[bold]2. Initializing tool registry...[/bold]")
    registry = ToolRegistry()
    registry.register(LabTool(config.prometheus.url))
    if not config.agent.enable_legacy_tools:
        return AgentCore(llm_client, registry, {**config.agent.model_dump(), "generate_report": False})

    # ── 3. Register tools ──────────────────────────────────────────────────
    console.print("\n[bold]3. Registering tools...[/bold]")

    # Each tool is wrapped in try/except so a missing config or import error
    # skips that tool without crashing the agent.
    _tool_specs = [
        ("Jenkins",            lambda: JenkinsPipelineTool(config.jenkins.model_dump())),
        ("Ansible",            lambda: AnsibleTool(config.ansible.model_dump())),
        ("Metrics",            lambda: MetricsTool(
            config_prometheus=config.prometheus.model_dump(),
            config_grafana=config.grafana.model_dump(),
        )),
        ("OpenShift",          lambda: OpenShiftTool(config.openshift.model_dump())),
        ("ResourceOptimizer",  lambda: ResourceOptimizerTool(
            config_k8s=config.openshift.model_dump(),
            config_prometheus=config.prometheus.model_dump(),
        )),
        ("IncidentCorrelator", lambda: IncidentCorrelatorTool(
            config_k8s=config.openshift.model_dump(),
            config_prometheus=config.prometheus.model_dump(),
            config_jenkins=config.jenkins.model_dump(),
        )),
        ("PredictiveScaler",   lambda: PredictiveScalerTool(
            config_k8s=config.openshift.model_dump(),
            config_prometheus=config.prometheus.model_dump(),
        )),
    ]

    for name, factory in _tool_specs:
        try:
            registry.register(factory())
        except Exception as exc:
            console.print(f"   [yellow]{name} tool skipped: {exc}[/yellow]")
            logger.warning("%s tool skipped: %s", name, exc)

    # Delegate tool must be registered last — it needs the full registry
    # to build filtered sub-registries for specialist sub-agents.
    try:
        from agent.specialists import ORCHESTRATOR_SYSTEM_PROMPT
        from tools.delegate import DelegateToSpecialistTool

        registry.register(DelegateToSpecialistTool(
            full_registry=registry,
            llm_config=config.llm.model_dump(),
        ))
        if not llm_client.system_prompt.strip():
            llm_client.system_prompt = ORCHESTRATOR_SYSTEM_PROMPT
    except Exception as exc:
        console.print(f"   [yellow]Delegate tool skipped: {exc}[/yellow]")
        logger.warning("Delegate tool skipped: %s", exc)

    # ── 4. Agent core ──────────────────────────────────────────────────────
    console.print("\n[bold]4. Creating AgentCore...[/bold]")
    agent = AgentCore(
        llm_client=llm_client,
        registry=registry,
        config=config.agent.model_dump(),
    )

    agent.report.prometheus_url = config.prometheus.url
    agent.report.use_kubeconfig = not bool(
        os.environ.get(config.openshift.token_env, "")
    )

    console.print("[bold green]Agent ready![/bold green]\n")
    return agent


def main() -> None:
    """CLI entry point."""
    console.print(
        Panel(
            "[bold]AI DevOps Agent[/bold]\n"
            "Intelligent DevOps assistant powered by LLM\n\n"
            "Stack: LLM (Gemini/Groq/Anthropic) · Kubernetes · Jenkins · Ansible · Prometheus",
            title="[bold blue]Starting[/bold blue]",
            border_style="blue",
        )
    )

    try:
        config = load_config()
    except FileNotFoundError as exc:
        console.print(f"[bold red]{exc}[/bold red]")
        sys.exit(1)
    except Exception as exc:
        console.print(f"[bold red]Config error: {exc}[/bold red]")
        sys.exit(1)

    agent = create_agent(config)
    agent.interactive_loop()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main()
