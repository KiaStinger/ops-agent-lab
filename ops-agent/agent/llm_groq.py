"""Groq API client — adapts the OpenAI-compatible Groq API to the same interface as LLMClient.

The Groq API uses OpenAI message format, which differs from Anthropic in several ways:

+------------------------------+------------------------------+
| Anthropic                    | OpenAI / Groq                |
+==============================+==============================+
| stop_reason: "tool_use"      | finish_reason: "tool_calls"  |
| stop_reason: "end_turn"      | finish_reason: "stop"        |
| tool_result in role="user"   | role="tool" separate message |
+------------------------------+------------------------------+

This module normalises Groq responses into the same object shape that
AgentCore expects from LLMClient, so the agent core never needs to know
which provider is active.
"""

from __future__ import annotations

import copy
import json
import os

from groq import Groq
from rich.console import Console

console = Console()


class _Block:
    """Имитирует Anthropic TextBlock / ToolUseBlock."""
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


class _Usage:
    """Normalised token-usage container (mirrors anthropic.types.Usage)."""

    def __init__(self, input_tokens: int = 0, output_tokens: int = 0):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _Response:
    """Нормализованный ответ — выглядит как anthropic.types.Message."""
    def __init__(self, stop_reason: str, content: list, usage: _Usage):
        self.stop_reason = stop_reason
        self.content = content
        self.usage = usage


class GroqLLMClient:
    """
    Клиент для Groq API с тем же интерфейсом, что и LLMClient.

    AgentCore не знает, с кем работает — с Anthropic или Groq.
    Оба класса возвращают одинаково устроенные объекты ответа.
    """

    def __init__(self, config: dict):
        api_key = os.environ.get(config["api_key_env"])
        if not api_key:
            raise ValueError(
                f"Groq API key not found. Add to .env:\n"
                f"  {config['api_key_env']}=gsk_..."
            )
        self.client = Groq(api_key=api_key)
        self.model = config.get("model", "llama-3.3-70b-versatile")
        self.max_tokens = config.get("max_tokens", 4096)
        self.system_prompt = config.get("system_prompt", "")

        # History in OpenAI format: role/content/tool_calls/tool_call_id
        self.conversation_history: list[dict] = []

    def chat(self, user_message: str, tools: list) -> _Response:
        self.conversation_history.append({"role": "user", "content": user_message})
        for attempt in range(3):
            try:
                response = self._call_api(tools)
                self._save_assistant_turn(response)
                return self._normalize(response)
            except Exception as e:
                if "tool_use_failed" in str(e) or "Failed to call a function" in str(e):
                    if attempt < 2:
                        # Nudge the model back onto the right track and retry.
                        self.conversation_history.append({
                            "role": "user",
                            "content": "Please call the appropriate tool using the function calling API.",
                        })
                        continue
                    self.conversation_history.pop()  # remove nudge
                    self.conversation_history.pop()  # remove original user message
                    return _Response(
                        stop_reason="end_turn",
                        content=[_Block(type="text", text=(
                            "Could not generate a valid tool call after retries. "
                            "Try rephrasing the task."
                        ))],
                        usage=_Usage(),
                    )
                raise
        # unreachable, but satisfies type checkers
        raise RuntimeError("chat() loop exited without returning")

    def send_tool_result(self, tool_use_id: str, result: str, tools: list) -> _Response:
        # Groq expects tool results as a separate role='tool' message.
        self.conversation_history.append({
            "role": "tool",
            "tool_call_id": tool_use_id,
            "content": result,
        })
        try:
            response = self._call_api(tools)
        except Exception as e:
            # Model generated a malformed tool call.
            # Roll back history and return a user-friendly text response.
            if "tool_use_failed" in str(e) or "Failed to call a function" in str(e):
                self.conversation_history.pop()  # remove tool result
                # remove the preceding assistant turn that has tool_calls
                if self.conversation_history and self.conversation_history[-1].get("tool_calls"):
                    self.conversation_history.pop()
                return _Response(
                    stop_reason="end_turn",
                    content=[_Block(type="text", text=(
                        "Could not call the tool correctly. "
                        "Try rephrasing the task — specify the namespace and resource name explicitly."
                    ))],
                    usage=_Usage(),
                )
            raise
        self._save_assistant_turn(response)
        return self._normalize(response)

    def reset_history(self):
        self.conversation_history = []

    def get_token_usage(self, response: _Response) -> dict:
        return {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }

    # ------------------------------------------------------------------ #
    #  Private                                                             #
    # ------------------------------------------------------------------ #

    def _call_api(self, tools: list):
        groq_tools = self._convert_tools(tools)
        kwargs = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            messages=[{"role": "system", "content": self.system_prompt}]
            + self.conversation_history,
        )
        if groq_tools:
            kwargs["tools"] = groq_tools
            kwargs["tool_choice"] = "auto"
        return self.client.chat.completions.create(**kwargs)

    def _save_assistant_turn(self, response):
        msg = response.choices[0].message
        entry: dict = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            entry["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in msg.tool_calls
            ]
        self.conversation_history.append(entry)

    def _normalize(self, response) -> _Response:
        msg = response.choices[0].message
        finish_reason = response.choices[0].finish_reason

        content: list[_Block] = []

        if msg.content:
            content.append(_Block(type="text", text=msg.content))

        if msg.tool_calls:
            # Only process the first tool call per iteration —
            # AgentCore sends results immediately before the next iteration.
            tc = msg.tool_calls[0]
            content.append(_Block(
                type="tool_use",
                id=tc.id,
                name=tc.function.name,
                input=json.loads(tc.function.arguments),
            ))

        stop_reason = "tool_use" if finish_reason == "tool_calls" else "end_turn"
        usage = _Usage(
            input_tokens=response.usage.prompt_tokens if response.usage else 0,
            output_tokens=response.usage.completion_tokens if response.usage else 0,
        )
        return _Response(stop_reason=stop_reason, content=content, usage=usage)

    @staticmethod
    def _convert_tools(tools: list) -> list:
        """Convert Anthropic tool schema to OpenAI/Groq format."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": GroqLLMClient._clean_schema(t["input_schema"]),
                },
            }
            for t in tools
        ]

    @staticmethod
    def _clean_schema(schema: dict) -> dict:
        """
        Groq does not support $defs/$ref in JSON Schema.
        Pydantic generates them for enum fields.

        Solution: recursively inline all $ref definitions and strip 'title' fields.
        """
        schema = copy.deepcopy(schema)
        defs = schema.pop("$defs", {})

        def resolve(obj):
            if isinstance(obj, dict):
                if "$ref" in obj:
                    ref_name = obj["$ref"].split("/")[-1]
                    if ref_name in defs:
                        resolved = copy.deepcopy(defs[ref_name])
                        resolved.pop("title", None)
                        return resolve(resolved)
                    return obj
                return {
                    k: resolve(v)
                    for k, v in obj.items()
                    if k != "title"
                }
            if isinstance(obj, list):
                return [resolve(i) for i in obj]
            return obj

        return resolve(schema)
