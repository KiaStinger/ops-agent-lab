"""Tests for AgentCore (agent/core.py).

Covers the agent loop:
- Simple text response (no tool calls).
- Single tool call → final text answer.
- Multiple sequential tool calls.
- max_iterations safety guard.
- Error propagation when a tool raises an exception.
"""

import pytest
from unittest.mock import MagicMock, patch

from agent.core import AgentCore
from tests.conftest import make_text_response, make_tool_use_response


@pytest.fixture
def mock_llm():
    """Mock LLMClient for AgentCore tests."""
    llm = MagicMock()
    llm.model = "claude-sonnet-4-20250514"
    llm.get_token_usage.return_value = {"input_tokens": 10, "output_tokens": 20}
    return llm


@pytest.fixture
def mock_registry():
    """Mock ToolRegistry for AgentCore tests."""
    registry = MagicMock()
    registry.get_tools_for_claude.return_value = [
        {
            "name": "test_tool",
            "description": "Test tool",
            "input_schema": {"type": "object", "properties": {}},
        }
    ]
    return registry


@pytest.fixture
def agent(mock_llm, mock_registry):
    """AgentCore with mocked LLM and Registry."""
    config = {"max_iterations": 5, "verbose": False}
    return AgentCore(mock_llm, mock_registry, config)


class TestAgentSimpleResponse:
    """Tests for simple text responses."""

    def test_simple_text_response(self, agent, mock_llm):
        """LLM returns end_turn text; agent returns it without calling any tool."""
        mock_llm.chat.return_value = make_text_response("Jenkins pipeline создан успешно!")

        result = agent.run("Создай Jenkins pipeline")

        assert "Jenkins pipeline создан успешно!" in result
        # registry.execute must not be called.
        agent.registry.execute.assert_not_called()


class TestAgentToolCalls:
    """Tests for tool calls through the agent."""

    def test_single_tool_call(self, agent, mock_llm, mock_registry):
        """LLM returns tool_use then text; registry.execute called exactly once."""
        # First response — tool_use.
        tool_response = make_tool_use_response(
            tool_name="jenkins_pipeline",
            tool_input={"action": "create", "job_name": "my-app"},
            tool_id="call_001",
        )

        # Second response (after tool_result) — text.
        text_response = make_text_response("Pipeline создан и готов к использованию.")

        mock_llm.chat.return_value = tool_response
        mock_llm.send_tool_result.return_value = text_response
        mock_registry.execute.return_value = "Pipeline 'my-app' создан."

        result = agent.run("Создай pipeline для my-app")

        # registry.execute called once.
        mock_registry.execute.assert_called_once_with(
            "jenkins_pipeline",
            {"action": "create", "job_name": "my-app"},
        )

        # send_tool_result called once.
        assert mock_llm.send_tool_result.call_count == 1
        assert "Pipeline" in result or "created" in result.lower() or "готов" in result.lower()

    def test_multiple_tool_calls(self, agent, mock_llm, mock_registry):
        """3 sequential tool calls then text; registry.execute called 3 times."""
        # Build 3 tool_use responses + final text.
        tool_response_1 = make_tool_use_response(
            "openshift", {"action": "create_deployment"}, "call_001"
        )
        tool_response_2 = make_tool_use_response(
            "openshift", {"action": "create_service"}, "call_002"
        )
        tool_response_3 = make_tool_use_response(
            "openshift", {"action": "create_route"}, "call_003"
        )
        final_response = make_text_response("Всё готово: deployment, service и route созданы.")

        # chat() returns the first tool_use.
        mock_llm.chat.return_value = tool_response_1

        # send_tool_result() returns in order: tool_use_2, tool_use_3, text.
        mock_llm.send_tool_result.side_effect = [
            tool_response_2,
            tool_response_3,
            final_response,
        ]

        mock_registry.execute.return_value = "OK"

        result = agent.run("Разверни nginx в OpenShift")

        # registry.execute called 3 times.
        assert mock_registry.execute.call_count == 3

        assert result == "Всё готово: deployment, service и route созданы."


class TestAgentSafetyGuards:
    """Tests for safety guards."""

    def test_max_iterations_guard(self, mock_llm, mock_registry):
        """Agent with max_iterations=3 stops after 3 tool calls when LLM never returns end_turn."""
        config = {"max_iterations": 3, "verbose": False}
        agent = AgentCore(mock_llm, mock_registry, config)

        # Build a tool_use block with no text attribute so _extract_text()
        # works correctly after the loop exits.
        # spec restricts attributes — hasattr(block, "text") returns False.
        def _make_tool_only_response():
            block = MagicMock(spec=["type", "name", "input", "id"])
            block.type = "tool_use"
            block.name = "test_tool"
            block.input = {"action": "test"}
            block.id = "call_inf"

            response = MagicMock()
            response.stop_reason = "tool_use"
            response.content = [block]
            response.usage.input_tokens = 10
            response.usage.output_tokens = 20
            return response

        infinite_tool_response = _make_tool_only_response()

        mock_llm.chat.return_value = infinite_tool_response
        mock_llm.send_tool_result.return_value = infinite_tool_response
        mock_registry.execute.return_value = "OK"

        # Agent must stop, not hang.
        result = agent.run("Бесконечная задача")

        # Exactly 3 execute calls (one per iteration).
        assert mock_registry.execute.call_count == 3
        assert isinstance(result, str)  # agent returns a string even at iteration limit


class TestAgentErrorHandling:
    """Tests for error handling."""

    def test_tool_error_continues(self, agent, mock_llm, mock_registry):
        """When registry.execute() raises, the error is forwarded to the LLM and the loop continues."""
        # First response — tool_use.
        tool_response = make_tool_use_response(
            "jenkins_pipeline",
            {"action": "build", "job_name": "broken-app"},
            "call_err",
        )

        # Final response after receiving the error.
        error_text_response = make_text_response(
            "Произошла ошибка при запуске билда. Проверьте конфигурацию Jenkins."
        )

        mock_llm.chat.return_value = tool_response
        mock_llm.send_tool_result.return_value = error_text_response

        # execute() raises an exception.
        mock_registry.execute.side_effect = Exception("Jenkins недоступен")

        result = agent.run("Запусти билд broken-app")

        # send_tool_result must be called with an error message.
        mock_llm.send_tool_result.assert_called_once()
        call_kwargs = mock_llm.send_tool_result.call_args

        # Verify the error string was forwarded back to Claude.
        result_arg = call_kwargs.kwargs.get("result") or call_kwargs[1].get("result", "")
        if not result_arg:
            # Fall back to positional arguments.
            result_arg = call_kwargs.args[1] if len(call_kwargs.args) > 1 else ""

        assert "ERROR" in result_arg or "Jenkins" in result_arg
