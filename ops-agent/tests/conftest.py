"""Shared pytest fixtures available to all test files without explicit import.

Key fixtures:
- ``mock_env_vars``       — sets fake API keys for all tests (autouse).
- ``sample_config``       — realistic config dict matching config.yaml structure.
- ``jenkins_tool``        — JenkinsPipelineTool with test config.
- ``ansible_tool``        — AnsibleTool using pytest's tmp_path.
- ``metrics_tool``        — MetricsTool with test Prometheus/Grafana URLs.
- ``openshift_tool``      — OpenShiftTool with test cluster config.
- ``populated_registry``  — ToolRegistry with all four tools registered.
- ``mock_jenkins_server`` — MagicMock replacing the real Jenkins REST client.

Helper functions (importable, not fixtures):
- ``make_text_response(text)``                  — mock Claude text response.
- ``make_tool_use_response(name, input, id)``   — mock Claude tool-use response.
"""

import os
import sys
import pytest
from unittest.mock import MagicMock

# Add project root to sys.path so imports work.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tools.pipeline import JenkinsPipelineTool
from tools.ansible_tool import AnsibleTool
from tools.metrics import MetricsTool
from tools.openshift import OpenShiftTool
from agent.registry import ToolRegistry


# -------------------------------------------------------
# Fixture: environment variables
# -------------------------------------------------------


@pytest.fixture(autouse=True)
def mock_env_vars(monkeypatch):
    """Set fake API keys for the duration of each test (autouse)."""
    monkeypatch.setenv("TEST_ANTHROPIC_API_KEY", "sk-ant-test-key-123")
    monkeypatch.setenv("TEST_JENKINS_TOKEN", "test-jenkins-token")
    monkeypatch.setenv("TEST_OPENSHIFT_TOKEN", "sha256~test-token")
    monkeypatch.setenv("TEST_GRAFANA_API_KEY", "glsa_test_key_123")


# -------------------------------------------------------
# Fixture: configuration
# -------------------------------------------------------


@pytest.fixture
def sample_config():
    """Realistic config dict matching config.yaml structure, with test values."""
    return {
        "llm": {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 1024,
            "api_key_env": "TEST_ANTHROPIC_API_KEY",
            "system_prompt": "You are a test DevOps agent.",
        },
        "jenkins": {
            "url": "http://localhost:8080",
            "username": "admin",
            "token_env": "TEST_JENKINS_TOKEN",
        },
        "openshift": {
            "api_url": "https://localhost:6443",
            "token_env": "TEST_OPENSHIFT_TOKEN",
            "default_project": "test-project",
            "verify_ssl": False,
        },
        "prometheus": {
            "url": "http://localhost:9090",
            "timeout": 5,
        },
        "grafana": {
            "url": "http://localhost:3000",
            "api_key_env": "TEST_GRAFANA_API_KEY",
        },
        "ansible": {
            "private_data_dir": "/tmp/test_ansible_data",
            "inventory": "/tmp/test_ansible_data/inventory/hosts.yml",
        },
        "agent": {
            "max_iterations": 5,
            "verbose": False,
        },
    }


# -------------------------------------------------------
# Fixtures: tools
# -------------------------------------------------------


@pytest.fixture
def jenkins_tool(sample_config):
    """Return JenkinsPipelineTool initialised with test config."""
    return JenkinsPipelineTool(sample_config["jenkins"])


@pytest.fixture
def ansible_tool(sample_config, tmp_path):
    """Return AnsibleTool using pytest's tmp_path as its data directory."""
    config = sample_config["ansible"].copy()
    config["private_data_dir"] = str(tmp_path / "ansible_data")
    config["inventory"] = str(tmp_path / "ansible_data" / "inventory" / "hosts.yml")
    return AnsibleTool(config)


@pytest.fixture
def metrics_tool(sample_config):
    """Return MetricsTool with test Prometheus/Grafana URLs."""
    return MetricsTool(
        config_prometheus=sample_config["prometheus"],
        config_grafana=sample_config["grafana"],
    )


@pytest.fixture
def openshift_tool(sample_config):
    """Return OpenShiftTool with test cluster config."""
    return OpenShiftTool(sample_config["openshift"])


# -------------------------------------------------------
# Fixture: registry with all tools
# -------------------------------------------------------


@pytest.fixture
def populated_registry(jenkins_tool, ansible_tool, metrics_tool, openshift_tool):
    """Return ToolRegistry with all four tools registered."""
    registry = ToolRegistry()
    registry.register(jenkins_tool)
    registry.register(ansible_tool)
    registry.register(metrics_tool)
    registry.register(openshift_tool)
    return registry


# -------------------------------------------------------
# Fixtures: mocks for external services
# -------------------------------------------------------


@pytest.fixture
def mock_jenkins_server():
    """Return a MagicMock replacing the real Jenkins REST client."""
    mock = MagicMock()
    mock.job_exists.return_value = False
    mock.get_all_jobs.return_value = []
    return mock


@pytest.fixture
def jenkins_tool_with_mock(jenkins_tool, mock_jenkins_server):
    """Return JenkinsPipelineTool with _server replaced by mock_jenkins_server."""
    jenkins_tool._server = mock_jenkins_server
    return jenkins_tool


# -------------------------------------------------------
# Helpers for mocking Claude API responses
# -------------------------------------------------------


def make_text_response(text: str):
    """Build a mock Claude text response with stop_reason=end_turn."""
    block = MagicMock()
    block.type = "text"
    block.text = text

    response = MagicMock()
    response.stop_reason = "end_turn"
    response.content = [block]
    response.usage.input_tokens = 10
    response.usage.output_tokens = 20
    return response


def make_tool_use_response(tool_name: str, tool_input: dict, tool_id: str = "call_123"):
    """Build a mock Claude tool-use response with stop_reason=tool_use."""
    block = MagicMock()
    block.type = "tool_use"
    block.name = tool_name
    block.input = tool_input
    block.id = tool_id

    response = MagicMock()
    response.stop_reason = "tool_use"
    response.content = [block]
    response.usage.input_tokens = 10
    response.usage.output_tokens = 20
    return response
