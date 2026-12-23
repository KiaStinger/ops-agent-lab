"""DelegateToSpecialistTool — spawns a specialist sub-agent for a domain-specific task."""

from __future__ import annotations

from agent.providers import create_client
from typing import Callable, Optional

from pydantic import BaseModel, Field

from agent.specialists import SPECIALISTS
from tools.base import BaseTool


class DelegateParams(BaseModel):
    role: str = Field(
        description=(
            "Specialist to delegate to. "
            "One of: 'kubernetes' (pods/cluster/OOM/scaling/zombies), "
            "'cicd' (Jenkins/Ansible/pipelines), "
            "'monitoring' (Prometheus/Grafana/metrics/alerts)."
        )
    )
    task: str = Field(
        description="The specific task or question for the specialist. Be precise."
    )


class DelegateToSpecialistTool(BaseTool):
    """Spawns a domain specialist sub-agent and returns its response.

    Each specialist has:
    - a curated tool subset relevant to its domain
    - a specialised system prompt tuned for that domain
    - its own isolated conversation context
    """

    name = "delegate_to_specialist"
    description = (
        "Delegate a task to a domain specialist agent with deep expertise and the right tools. "
        "Use 'kubernetes' for cluster/pod/OOM/scaling tasks, "
        "'cicd' for Jenkins/Ansible/pipeline tasks, "
        "'monitoring' for Prometheus/Grafana/metrics tasks."
    )
    parameters_model = DelegateParams

    def __init__(
        self,
        full_registry,
        llm_config: dict,
        *,
        _llm_factory=None,
        _agent_factory=None,
    ):
        """
        Args:
            full_registry: the main ToolRegistry — used to build filtered sub-registries.
            llm_config:    LLM config dict (provider, model, api_key_env, …).
            _llm_factory:  injectable for testing — callable(config) → LLM client.
            _agent_factory: injectable for testing — callable(llm, registry, cfg, on_event) → AgentCore.
        """
        self._full_registry = full_registry
        self._llm_config = llm_config
        self._llm_factory = _llm_factory
        self._agent_factory = _agent_factory
        # Set by AgentCore.run() before each tool execution so events reach the web UI.
        self.on_event: Optional[Callable] = None

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _create_llm(self, config: dict):
        if self._llm_factory:
            return self._llm_factory(config)
        return create_client(config)

    def _create_agent(self, llm, registry, agent_config: dict, on_event):
        if self._agent_factory:
            return self._agent_factory(llm, registry, agent_config, on_event=on_event)
        from agent.core import AgentCore
        return AgentCore(llm, registry, agent_config, on_event=on_event)

    def _emit(self, event: dict) -> None:
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:
                pass

    # ── Main execute ──────────────────────────────────────────────────────────

    def execute(self, role: str, task: str) -> str:
        from agent.registry import ToolRegistry

        specialist = SPECIALISTS.get(role, SPECIALISTS["general"])

        # Build a filtered registry with only this specialist's tools.
        sub_registry = ToolRegistry()
        for tool_name in specialist["tools"]:
            tool = self._full_registry.get_tool(tool_name)
            if tool is not None:
                sub_registry._tools[tool_name] = tool

        # LLM client with the specialist's system prompt.
        spec_llm_config = {**self._llm_config, "system_prompt": specialist["system_prompt"]}
        llm = self._create_llm(spec_llm_config)

        # Wrap on_event to tag every specialist event with its role.
        def specialist_on_event(event: dict) -> None:
            self._emit({**event, "_specialist": role})

        # Signal to the UI that a specialist is starting.
        self._emit({
            "type": "specialist_start",
            "role": role,
            "emoji": specialist["emoji"],
            "label": specialist["label"],
        })

        sub_agent = self._create_agent(
            llm=llm,
            registry=sub_registry,
            # generate_report=False keeps specialists from opening browser tabs
            agent_config={"max_iterations": 10, "verbose": False, "generate_report": False},
            on_event=specialist_on_event if self.on_event else None,
        )

        result = sub_agent.run(task)

        self._emit({
            "type": "specialist_end",
            "role": role,
            "emoji": specialist["emoji"],
        })

        return f"[{specialist['emoji']} {specialist['label']}]\n{result}"
