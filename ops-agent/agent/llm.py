"""Anthropic Claude API client wrapper.

Handles all communication with the Claude API:
- Sending messages and receiving responses.
- Managing conversation history (Claude is stateless — history must be
  re-sent with every request).
- Handling tool use: Claude signals which tool to call; the caller executes
  it and passes the result back via :meth:`send_tool_result`.

Tool-use flow::

    User → chat() → LLM returns ToolUseBlock
    Caller executes the tool
    Caller → send_tool_result() → LLM returns next response
    ... repeat until LLM returns stop_reason="end_turn"
"""

from __future__ import annotations

import os
from typing import Any

import anthropic
from rich.console import Console

console = Console()


class LLMClient:
    """Wrapper around the Anthropic ``messages`` API.

    Attributes:
        client:               ``anthropic.Anthropic`` HTTP client.
        model:                Model ID, e.g. ``"claude-sonnet-4-20250514"``.
        max_tokens:           Maximum tokens in a single response.
        system_prompt:        System instruction sent with every request.
        conversation_history: In-memory history re-sent with every API call
                              to preserve context across turns.
    """

    def __init__(self, config: dict) -> None:
        """Initialise the client.

        Args:
            config: ``llm`` section from ``config.yaml``.
                    Required key: ``api_key_env`` (name of the env var holding
                    the Anthropic API key).

        Raises:
            ValueError: The API key environment variable is not set.
        """
        api_key = os.environ.get(config["api_key_env"])
        if not api_key:
            raise ValueError(
                f"Anthropic API key not found.\n"
                f"Set the environment variable:\n"
                f"  export {config['api_key_env']}='sk-ant-...'\n"
                f"Get a key at https://console.anthropic.com/"
            )

        self.client = anthropic.Anthropic(api_key=api_key)
        self.model: str = config.get("model", "claude-sonnet-4-20250514")
        self.max_tokens: int = config.get("max_tokens", 4096)
        self.system_prompt: str = config.get("system_prompt", "")
        self.conversation_history: list[dict[str, Any]] = []

    def chat(self, user_message: str, tools: list[dict]) -> anthropic.types.Message:
        """Send a user message to Claude and return its response.

        Args:
            user_message: Text from the user.
            tools:        Tool definitions in Claude API format.

        Returns:
            Claude's response.  Key attributes:

            - ``.content``     — list of ``TextBlock`` / ``ToolUseBlock``.
            - ``.stop_reason`` — ``"end_turn"`` or ``"tool_use"``.
            - ``.usage``       — token consumption.
        """
        self.conversation_history.append({"role": "user", "content": user_message})

        response = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=self.system_prompt,
            tools=tools,
            messages=self.conversation_history,
        )

        self.conversation_history.append({"role": "assistant", "content": response.content})
        return response

    def send_tool_result(
        self,
        tool_use_id: str,
        result: str,
        tools: list[dict],
    ) -> anthropic.types.Message:
        """Return a tool execution result to Claude and get the next response.

        Args:
            tool_use_id: The ``id`` from the ``ToolUseBlock`` Claude returned.
            result:      String output of the tool execution.
            tools:       Same tool definitions as passed to :meth:`chat`.

        Returns:
            Claude's next response (another tool call or a final text answer).
        """
        self.conversation_history.append({
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": tool_use_id, "content": result}
            ],
        })

        response = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=self.system_prompt,
            tools=tools,
            messages=self.conversation_history,
        )

        self.conversation_history.append({"role": "assistant", "content": response.content})
        return response

    def reset_history(self) -> None:
        """Clear the conversation history and start a fresh session."""
        self.conversation_history = []

    def get_token_usage(self, response: anthropic.types.Message) -> dict[str, int]:
        """Extract token counts from an API response.

        Returns:
            ``{"input_tokens": int, "output_tokens": int}``
        """
        return {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }
