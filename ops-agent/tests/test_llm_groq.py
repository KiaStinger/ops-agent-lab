"""Tests for GroqLLMClient (agent/llm_groq.py).

The Groq API is mocked — no real HTTP requests are made.
Covers: initialisation, schema conversion ($ref inlining), response
normalisation, conversation history management, and tool_use_failed recovery.
"""

import json
import os
import pytest
from unittest.mock import MagicMock, patch


# ─── Helpers ────────────────────────────────────────────────────────────────

def _make_groq_response(content_text=None, tool_calls=None, finish_reason=None):
    """Build a mock Groq API response."""
    msg = MagicMock()
    msg.content = content_text
    msg.tool_calls = tool_calls or []

    choice = MagicMock()
    choice.message = msg
    choice.finish_reason = finish_reason or ("tool_calls" if tool_calls else "stop")

    resp = MagicMock()
    resp.choices = [choice]
    resp.usage.prompt_tokens = 10
    resp.usage.completion_tokens = 20
    return resp


def _make_tool_call(name, arguments_dict, call_id="call_123"):
    tc = MagicMock()
    tc.id = call_id
    tc.function.name = name
    tc.function.arguments = json.dumps(arguments_dict)
    return tc


def _sample_tools():
    return [{
        "name": "openshift",
        "description": "Manage OpenShift cluster",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["get_pods", "scale"]},
                "namespace": {"type": "string"},
            },
            "required": ["action"],
        },
    }]


# ─── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def groq_config(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_key")
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "max_tokens": 1024,
        "api_key_env": "GROQ_API_KEY",
        "system_prompt": "You are a DevOps agent.",
    }


@pytest.fixture
def groq_client(groq_config):
    with patch("groq.Groq"):
        from agent.llm_groq import GroqLLMClient
        client = GroqLLMClient(groq_config)
        client.client = MagicMock()
        return client


# ─── Initialization ──────────────────────────────────────────────────────────

class TestGroqInit:
    def test_init_with_valid_key(self, groq_config, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "gsk_valid")
        with patch("groq.Groq"):
            from agent.llm_groq import GroqLLMClient
            client = GroqLLMClient(groq_config)
        assert client.model == "llama-3.3-70b-versatile"
        assert client.max_tokens == 1024

    def test_init_missing_key_raises(self, groq_config, monkeypatch):
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        with patch("groq.Groq"):
            from agent.llm_groq import GroqLLMClient
            with pytest.raises(ValueError, match="GROQ_API_KEY"):
                GroqLLMClient(groq_config)

    def test_history_starts_empty(self, groq_client):
        assert groq_client.conversation_history == []


# ─── Schema conversion ───────────────────────────────────────────────────────

class TestSchemaConversion:
    def test_converts_to_openai_format(self, groq_client):
        from agent.llm_groq import GroqLLMClient
        tools = _sample_tools()
        result = GroqLLMClient._convert_tools(tools)
        assert result[0]["type"] == "function"
        assert result[0]["function"]["name"] == "openshift"
        assert "parameters" in result[0]["function"]

    def test_no_refs_or_defs_in_schema(self, groq_client):
        from agent.llm_groq import GroqLLMClient
        tools = [{
            "name": "test",
            "description": "test tool",
            "input_schema": {
                "type": "object",
                "properties": {
                    "action": {"$ref": "#/$defs/MyEnum"},
                },
                "$defs": {"MyEnum": {"type": "string", "enum": ["a", "b"]}},
            },
        }]
        result = GroqLLMClient._convert_tools(tools)
        s = json.dumps(result[0]["function"]["parameters"])
        assert "$ref" not in s
        assert "$defs" not in s

    def test_inline_ref_gets_resolved(self, groq_client):
        from agent.llm_groq import GroqLLMClient
        schema = {
            "type": "object",
            "properties": {
                "action": {"$ref": "#/$defs/Action"},
            },
            "$defs": {"Action": {"type": "string", "enum": ["create", "delete"]}},
        }
        result = GroqLLMClient._clean_schema(schema)
        assert result["properties"]["action"]["type"] == "string"
        assert "enum" in result["properties"]["action"]

    def test_strips_title_fields(self, groq_client):
        from agent.llm_groq import GroqLLMClient
        schema = {
            "title": "MyModel",
            "type": "object",
            "properties": {
                "name": {"title": "Name", "type": "string"},
            },
        }
        result = GroqLLMClient._clean_schema(schema)
        assert "title" not in result
        assert "title" not in result["properties"]["name"]

    def test_empty_tools_returns_empty_list(self, groq_client):
        from agent.llm_groq import GroqLLMClient
        assert GroqLLMClient._convert_tools([]) == []


# ─── Response normalization ──────────────────────────────────────────────────

class TestNormalization:
    def test_text_response_gives_end_turn(self, groq_client):
        resp = _make_groq_response(content_text="Done!", finish_reason="stop")
        groq_client.client.chat.completions.create.return_value = resp

        result = groq_client.chat("hello", [])

        assert result.stop_reason == "end_turn"
        assert result.content[0].type == "text"
        assert result.content[0].text == "Done!"

    def test_tool_call_gives_tool_use(self, groq_client):
        tc = _make_tool_call("openshift", {"action": "get_pods", "namespace": "default"})
        resp = _make_groq_response(tool_calls=[tc], finish_reason="tool_calls")
        groq_client.client.chat.completions.create.return_value = resp

        result = groq_client.chat("show pods", _sample_tools())

        assert result.stop_reason == "tool_use"
        block = next(b for b in result.content if b.type == "tool_use")
        assert block.name == "openshift"
        assert block.input == {"action": "get_pods", "namespace": "default"}
        assert block.id == "call_123"

    def test_only_first_tool_call_returned(self, groq_client):
        tc1 = _make_tool_call("tool_a", {"x": 1}, "id_1")
        tc2 = _make_tool_call("tool_b", {"y": 2}, "id_2")
        resp = _make_groq_response(tool_calls=[tc1, tc2], finish_reason="tool_calls")
        groq_client.client.chat.completions.create.return_value = resp

        result = groq_client.chat("do stuff", _sample_tools())

        tool_blocks = [b for b in result.content if b.type == "tool_use"]
        assert len(tool_blocks) == 1
        assert tool_blocks[0].name == "tool_a"

    def test_token_usage_extracted(self, groq_client):
        resp = _make_groq_response(content_text="ok")
        groq_client.client.chat.completions.create.return_value = resp

        result = groq_client.chat("hi", [])
        usage = groq_client.get_token_usage(result)

        assert usage["input_tokens"] == 10
        assert usage["output_tokens"] == 20


# ─── Conversation history ────────────────────────────────────────────────────

class TestHistory:
    def test_chat_appends_user_and_assistant(self, groq_client):
        resp = _make_groq_response(content_text="Hello!")
        groq_client.client.chat.completions.create.return_value = resp

        groq_client.chat("Hi there", [])

        assert len(groq_client.conversation_history) == 2
        assert groq_client.conversation_history[0]["role"] == "user"
        assert groq_client.conversation_history[1]["role"] == "assistant"

    def test_send_tool_result_appends_tool_message(self, groq_client):
        resp = _make_groq_response(content_text="Got it")
        groq_client.client.chat.completions.create.return_value = resp

        groq_client.send_tool_result("call_123", "pods: nginx running", [])

        tool_msgs = [m for m in groq_client.conversation_history if m["role"] == "tool"]
        assert len(tool_msgs) == 1
        assert tool_msgs[0]["tool_call_id"] == "call_123"
        assert tool_msgs[0]["content"] == "pods: nginx running"

    def test_reset_history_clears_all(self, groq_client):
        resp = _make_groq_response(content_text="Hi")
        groq_client.client.chat.completions.create.return_value = resp
        groq_client.chat("hello", [])
        assert len(groq_client.conversation_history) > 0

        groq_client.reset_history()

        assert groq_client.conversation_history == []

    def test_history_grows_across_multiple_turns(self, groq_client):
        resp = _make_groq_response(content_text="ok")
        groq_client.client.chat.completions.create.return_value = resp

        groq_client.chat("turn 1", [])
        groq_client.chat("turn 2", [])

        assert len(groq_client.conversation_history) == 4  # 2 user + 2 assistant

    def test_system_prompt_not_in_history(self, groq_client):
        resp = _make_groq_response(content_text="ok")
        groq_client.client.chat.completions.create.return_value = resp
        groq_client.chat("hi", [])

        roles = [m["role"] for m in groq_client.conversation_history]
        assert "system" not in roles

    def test_system_prompt_sent_in_api_call(self, groq_client):
        groq_client.system_prompt = "You are a DevOps agent."
        resp = _make_groq_response(content_text="ok")
        groq_client.client.chat.completions.create.return_value = resp

        groq_client.chat("hi", [])

        call_kwargs = groq_client.client.chat.completions.create.call_args
        messages = call_kwargs[1]["messages"] if call_kwargs[1] else call_kwargs[0][0]
        sys_msgs = [m for m in messages if m.get("role") == "system"]
        assert len(sys_msgs) == 1
        assert "DevOps" in sys_msgs[0]["content"]


# ─── tool_use_failed error handling ─────────────────────────────────────────

class TestToolUseFailed:
    def test_tool_use_failed_returns_friendly_message(self, groq_client):
        # First call succeeds (chat)
        resp_ok = _make_groq_response(content_text="calling tool")
        groq_client.client.chat.completions.create.side_effect = [
            resp_ok,
            Exception("400: tool_use_failed — Failed to call a function"),
        ]

        groq_client.chat("do something", [])
        result = groq_client.send_tool_result("id_1", "some result", [])

        assert result.stop_reason == "end_turn"
        text = " ".join(b.text for b in result.content if hasattr(b, "text"))
        assert "tool" in text.lower() or "rephrasing" in text.lower() or "correctly" in text.lower()

    def test_non_tool_use_error_reraises(self, groq_client):
        groq_client.client.chat.completions.create.side_effect = Exception("500 Server Error")
        with pytest.raises(Exception, match="500 Server Error"):
            groq_client.send_tool_result("id_1", "result", [])
