"""Tests for specialist agent configurations."""

import pytest
from agent.specialists import SPECIALISTS, ORCHESTRATOR_SYSTEM_PROMPT


REQUIRED_FIELDS = {"emoji", "label", "tools", "system_prompt"}


def test_all_required_fields_present():
    for name, spec in SPECIALISTS.items():
        missing = REQUIRED_FIELDS - spec.keys()
        assert not missing, f"Specialist '{name}' missing fields: {missing}"


def test_no_empty_tool_lists():
    for name, spec in SPECIALISTS.items():
        assert len(spec["tools"]) > 0, f"Specialist '{name}' has no tools"


def test_known_roles_exist():
    assert "kubernetes" in SPECIALISTS
    assert "cicd" in SPECIALISTS
    assert "monitoring" in SPECIALISTS
    assert "general" in SPECIALISTS


def test_emojis_are_non_empty_strings():
    for name, spec in SPECIALISTS.items():
        assert isinstance(spec["emoji"], str) and spec["emoji"].strip(), \
            f"Specialist '{name}' has invalid emoji"


def test_labels_are_non_empty_strings():
    for name, spec in SPECIALISTS.items():
        assert isinstance(spec["label"], str) and spec["label"].strip(), \
            f"Specialist '{name}' has invalid label"


def test_system_prompts_are_non_empty():
    for name, spec in SPECIALISTS.items():
        assert len(spec["system_prompt"]) > 20, \
            f"Specialist '{name}' system_prompt is too short or empty"


def test_kubernetes_has_k8s_tools():
    tools = SPECIALISTS["kubernetes"]["tools"]
    assert "openshift" in tools
    assert "resource_optimizer" in tools
    assert "incident_correlator" in tools
    assert "predictive_scaler" in tools


def test_cicd_has_pipeline_tools():
    tools = SPECIALISTS["cicd"]["tools"]
    assert "jenkins_pipeline" in tools
    assert "ansible" in tools


def test_monitoring_has_metrics_tool():
    assert "metrics" in SPECIALISTS["monitoring"]["tools"]


def test_general_contains_all_specialist_tools():
    general_tools = set(SPECIALISTS["general"]["tools"])
    for name, spec in SPECIALISTS.items():
        if name == "general":
            continue
        for tool in spec["tools"]:
            assert tool in general_tools, \
                f"General specialist missing tool '{tool}' from '{name}' specialist"


def test_orchestrator_prompt_mentions_all_roles():
    prompt_lower = ORCHESTRATOR_SYSTEM_PROMPT.lower()
    assert "kubernetes" in prompt_lower
    assert "cicd" in prompt_lower
    assert "monitoring" in prompt_lower


def test_orchestrator_prompt_mentions_delegation():
    assert "delegate_to_specialist" in ORCHESTRATOR_SYSTEM_PROMPT


def test_no_duplicate_emojis():
    emojis = [spec["emoji"] for spec in SPECIALISTS.values()]
    assert len(emojis) == len(set(emojis)), "Duplicate emojis found across specialists"


def test_general_system_prompt_is_orchestrator_prompt():
    assert SPECIALISTS["general"]["system_prompt"] == ORCHESTRATOR_SYSTEM_PROMPT
