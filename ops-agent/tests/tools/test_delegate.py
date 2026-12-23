"""Tests for DelegateToSpecialistTool."""

import sys
from unittest.mock import MagicMock

import pytest

# Mock heavy dependencies before importing project modules.
for mod in ["kubernetes", "kubernetes.client", "kubernetes.config",
            "kubernetes.client.rest", "openshift", "jenkins", "ansible_runner",
            "prometheus_api_client", "anthropic", "groq"]:
    sys.modules.setdefault(mod, MagicMock())

from agent.specialists import SPECIALISTS
from tools.delegate import DelegateToSpecialistTool


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_tool(specialist_result="specialist result"):
    """Return a DelegateToSpecialistTool wired with mock factories."""
    registry = MagicMock()
    registry.get_tool.return_value = None   # no specialist tools available

    mock_llm = MagicMock()
    mock_agent = MagicMock()
    mock_agent.run.return_value = specialist_result

    def llm_factory(cfg):
        return mock_llm

    def agent_factory(llm, reg, cfg, on_event=None):
        return mock_agent

    tool = DelegateToSpecialistTool(
        full_registry=registry,
        llm_config={"provider": "groq", "model": "llama-3.3-70b-versatile"},
        _llm_factory=llm_factory,
        _agent_factory=agent_factory,
    )
    return tool, mock_llm, mock_agent


# ── Basic interface ───────────────────────────────────────────────────────────

def test_tool_name():
    tool, _, _ = _make_tool()
    assert tool.name == "delegate_to_specialist"


def test_parameters_model_has_role_and_task():
    from tools.delegate import DelegateParams
    fields = DelegateParams.model_fields
    assert "role" in fields
    assert "task" in fields


def test_description_mentions_key_roles():
    tool, _, _ = _make_tool()
    desc = tool.description.lower()
    assert "kubernetes" in desc
    assert "cicd" in desc
    assert "monitoring" in desc


# ── Execution ─────────────────────────────────────────────────────────────────

def test_execute_calls_sub_agent_run():
    tool, _, mock_agent = _make_tool()
    tool.execute(role="kubernetes", task="check pods")
    mock_agent.run.assert_called_once_with("check pods")


def test_execute_returns_specialist_result():
    tool, _, _ = _make_tool("Found 3 OOM pods")
    result = tool.execute(role="kubernetes", task="check pods")
    assert "Found 3 OOM pods" in result


def test_result_includes_specialist_label():
    tool, _, _ = _make_tool()
    result = tool.execute(role="kubernetes", task="check pods")
    assert "Kubernetes Specialist" in result or "☸" in result


def test_unknown_role_falls_back_to_general():
    llm_configs = []
    registry = MagicMock()
    registry.get_tool.return_value = None
    mock_agent = MagicMock()
    mock_agent.run.return_value = "done"

    tool = DelegateToSpecialistTool(
        full_registry=registry,
        llm_config={"provider": "groq"},
        _llm_factory=lambda cfg: (llm_configs.append(cfg), MagicMock())[1],
        _agent_factory=lambda llm, reg, cfg, on_event=None: mock_agent,
    )
    tool.execute(role="nonexistent_role", task="something")

    assert len(llm_configs) == 1
    assert llm_configs[0]["system_prompt"] == SPECIALISTS["general"]["system_prompt"]


# ── LLM config ────────────────────────────────────────────────────────────────

def test_specialist_gets_its_own_system_prompt():
    captured_configs = []
    registry = MagicMock()
    registry.get_tool.return_value = None
    mock_agent = MagicMock()
    mock_agent.run.return_value = "ok"

    tool = DelegateToSpecialistTool(
        full_registry=registry,
        llm_config={"provider": "groq", "model": "llama"},
        _llm_factory=lambda cfg: (captured_configs.append(cfg), MagicMock())[1],
        _agent_factory=lambda llm, reg, cfg, on_event=None: mock_agent,
    )

    for role in ("kubernetes", "cicd", "monitoring"):
        captured_configs.clear()
        tool.execute(role=role, task="test")
        assert captured_configs[0]["system_prompt"] == SPECIALISTS[role]["system_prompt"]


def test_original_llm_config_not_mutated():
    original_config = {"provider": "groq", "model": "llama"}
    registry = MagicMock()
    registry.get_tool.return_value = None
    mock_agent = MagicMock()
    mock_agent.run.return_value = "ok"

    tool = DelegateToSpecialistTool(
        full_registry=registry,
        llm_config=original_config,
        _llm_factory=lambda cfg: MagicMock(),
        _agent_factory=lambda llm, reg, cfg, on_event=None: mock_agent,
    )
    tool.execute(role="kubernetes", task="test")

    assert "system_prompt" not in original_config, \
        "Original llm_config should not be mutated"


# ── Event emission ────────────────────────────────────────────────────────────

def test_emits_specialist_start_and_end_events():
    tool, _, _ = _make_tool()
    events = []
    tool.on_event = events.append

    tool.execute(role="kubernetes", task="check pods")

    types = [e["type"] for e in events]
    assert "specialist_start" in types
    assert "specialist_end" in types


def test_specialist_start_has_correct_role_and_emoji():
    tool, _, _ = _make_tool()
    events = []
    tool.on_event = events.append

    tool.execute(role="cicd", task="check jenkins")

    start = next(e for e in events if e["type"] == "specialist_start")
    assert start["role"] == "cicd"
    assert start["emoji"] == SPECIALISTS["cicd"]["emoji"]
    assert start["label"] == SPECIALISTS["cicd"]["label"]


def test_specialist_end_has_correct_role():
    tool, _, _ = _make_tool()
    events = []
    tool.on_event = events.append

    tool.execute(role="monitoring", task="check metrics")

    end = next(e for e in events if e["type"] == "specialist_end")
    assert end["role"] == "monitoring"


def test_no_events_when_on_event_is_none():
    tool, _, _ = _make_tool()
    tool.on_event = None
    # Should not raise
    result = tool.execute(role="kubernetes", task="check pods")
    assert result is not None


def test_specialist_events_tagged_with_role():
    """Events emitted by the specialist sub-agent should carry _specialist tag."""
    emitted_by_specialist = []
    registry = MagicMock()
    registry.get_tool.return_value = None

    def agent_factory(llm, reg, cfg, on_event=None):
        agent = MagicMock()

        def run_and_emit(task):
            if on_event:
                on_event({"type": "thinking", "text": "thinking..."})
            return "done"

        agent.run = run_and_emit
        return agent

    tool = DelegateToSpecialistTool(
        full_registry=registry,
        llm_config={"provider": "groq"},
        _llm_factory=lambda cfg: MagicMock(),
        _agent_factory=agent_factory,
    )
    tool.on_event = emitted_by_specialist.append

    tool.execute(role="monitoring", task="check metrics")

    thinking_events = [e for e in emitted_by_specialist if e.get("type") == "thinking"]
    assert len(thinking_events) == 1
    assert thinking_events[0]["_specialist"] == "monitoring"


# ── Sub-registry ──────────────────────────────────────────────────────────────

def test_sub_registry_only_has_specialist_tools():
    """The sub-agent should only receive tools listed in the specialist config."""
    sub_registries = []
    registry = MagicMock()

    def get_tool_side_effect(name):
        mock_tool = MagicMock()
        mock_tool.name = name
        return mock_tool

    registry.get_tool.side_effect = get_tool_side_effect
    mock_agent = MagicMock()
    mock_agent.run.return_value = "ok"

    def agent_factory(llm, reg, cfg, on_event=None):
        sub_registries.append(reg)
        return mock_agent

    tool = DelegateToSpecialistTool(
        full_registry=registry,
        llm_config={"provider": "groq"},
        _llm_factory=lambda cfg: MagicMock(),
        _agent_factory=agent_factory,
    )

    tool.execute(role="cicd", task="check pipelines")

    assert len(sub_registries) == 1
    sub_reg = sub_registries[0]
    expected_tools = set(SPECIALISTS["cicd"]["tools"])
    actual_tools = set(sub_reg._tools.keys())
    assert actual_tools == expected_tools


def test_tools_missing_from_registry_are_skipped():
    """If a specialist's tool is not in the registry, it's gracefully skipped."""
    registry = MagicMock()
    registry.get_tool.return_value = None   # all tools missing
    mock_agent = MagicMock()
    mock_agent.run.return_value = "ok"

    sub_registries = []

    def agent_factory(llm, reg, cfg, on_event=None):
        sub_registries.append(reg)
        return mock_agent

    tool = DelegateToSpecialistTool(
        full_registry=registry,
        llm_config={"provider": "groq"},
        _llm_factory=lambda cfg: MagicMock(),
        _agent_factory=agent_factory,
    )
    tool.execute(role="kubernetes", task="check")

    # Sub-registry should be empty (no tools available)
    assert sub_registries[0]._tools == {}
