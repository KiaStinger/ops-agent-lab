"""Google Gemini API client — same interface as LLMClient and GroqLLMClient.

Free tier: 1,500 requests/day, 1,000,000 tokens/day — no TPM bottleneck.
Get an API key (no credit card) at https://aistudio.google.com/apikey
"""

from __future__ import annotations

import copy
import os
import uuid

from google import genai
from google.genai import types


class _Block:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


class _Usage:
    def __init__(self, input_tokens: int = 0, output_tokens: int = 0):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _Response:
    def __init__(self, stop_reason: str, content: list, usage: _Usage):
        self.stop_reason = stop_reason
        self.content = content
        self.usage = usage


class GeminiLLMClient:
    """Gemini client with the same interface as GroqLLMClient / LLMClient.

    AgentCore never needs to know which provider is active — all three
    clients return the same normalised _Response/_Block objects.
    """

    def __init__(self, config: dict):
        api_key = os.environ.get(config["api_key_env"])
        if not api_key:
            raise ValueError(
                f"Gemini API key not found. Add to .env:\n"
                f"  {config['api_key_env']}=AIza...\n"
                f"Get a free key at https://aistudio.google.com/apikey"
            )
        self.client = genai.Client(api_key=api_key)
        self.model = config.get("model", "gemini-2.0-flash")
        self.max_tokens = config.get("max_tokens", 4096)
        self.system_prompt = config.get("system_prompt", "")

        # Gemini conversation history: list of {"role": "user"|"model", "parts": [...]}
        self.conversation_history: list[dict] = []

        # Maps generated tool-use IDs → tool names (Gemini doesn't return IDs)
        self._pending_tool_name: dict[str, str] = {}

    # ── Public interface ──────────────────────────────────────────────────

    def chat(self, user_message: str, tools: list) -> _Response:
        self.conversation_history.append({
            "role": "user",
            "parts": [{"text": user_message}],
        })
        response = self._call_api(tools)
        self._save_assistant_turn(response)
        return self._normalize(response)

    def send_tool_result(self, tool_use_id: str, result: str, tools: list) -> _Response:
        tool_name = self._pending_tool_name.pop(tool_use_id, tool_use_id)
        self.conversation_history.append({
            "role": "user",
            "parts": [{"function_response": {"name": tool_name, "response": {"result": result}}}],
        })
        response = self._call_api(tools)
        self._save_assistant_turn(response)
        return self._normalize(response)

    def reset_history(self):
        self.conversation_history = []
        self._pending_tool_name = {}

    def get_token_usage(self, response: _Response) -> dict:
        return {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }

    # ── Private ───────────────────────────────────────────────────────────

    def _call_api(self, tools: list):
        gemini_tools = self._convert_tools(tools)
        config_kwargs: dict = {
            "max_output_tokens": self.max_tokens,
        }
        if self.system_prompt:
            config_kwargs["system_instruction"] = self.system_prompt
        if gemini_tools:
            config_kwargs["tools"] = gemini_tools

        return self.client.models.generate_content(
            model=self.model,
            contents=self.conversation_history,
            config=types.GenerateContentConfig(**config_kwargs),
        )

    def _save_assistant_turn(self, response) -> None:
        parts = []
        candidate = response.candidates[0]
        for part in candidate.content.parts:
            if hasattr(part, "function_call") and part.function_call:
                fc = part.function_call
                parts.append({"function_call": {"name": fc.name, "args": dict(fc.args)}})
            elif hasattr(part, "text") and part.text:
                parts.append({"text": part.text})
        if parts:
            self.conversation_history.append({"role": "model", "parts": parts})

    def _normalize(self, response) -> _Response:
        content: list[_Block] = []
        has_tool_call = False

        candidate = response.candidates[0]
        for part in candidate.content.parts:
            if hasattr(part, "function_call") and part.function_call:
                fc = part.function_call
                tool_id = str(uuid.uuid4())
                self._pending_tool_name[tool_id] = fc.name
                content.append(_Block(
                    type="tool_use",
                    id=tool_id,
                    name=fc.name,
                    input=dict(fc.args),
                ))
                has_tool_call = True
            elif hasattr(part, "text") and part.text:
                content.append(_Block(type="text", text=part.text))

        stop_reason = "tool_use" if has_tool_call else "end_turn"

        usage_meta = getattr(response, "usage_metadata", None)
        usage = _Usage(
            input_tokens=getattr(usage_meta, "prompt_token_count", 0) or 0,
            output_tokens=getattr(usage_meta, "candidates_token_count", 0) or 0,
        )
        return _Response(stop_reason=stop_reason, content=content, usage=usage)

    @staticmethod
    def _convert_tools(tools: list) -> list:
        """Convert from Anthropic schema format to Gemini FunctionDeclaration list."""
        if not tools:
            return []
        declarations = []
        for t in tools:
            schema = GeminiLLMClient._clean_schema(t["input_schema"])
            declarations.append(types.FunctionDeclaration(
                name=t["name"],
                description=t["description"],
                parameters=schema,
            ))
        return [types.Tool(function_declarations=declarations)]

    @staticmethod
    def _clean_schema(schema: dict) -> dict:
        """Inline $defs/$ref and strip unsupported fields for Gemini."""
        schema = copy.deepcopy(schema)
        defs = schema.pop("$defs", {})

        def resolve(obj):
            if isinstance(obj, dict):
                if "$ref" in obj:
                    ref_name = obj["$ref"].split("/")[-1]
                    if ref_name in defs:
                        return resolve(copy.deepcopy(defs[ref_name]))
                    return obj
                return {
                    k: resolve(v)
                    for k, v in obj.items()
                    if k not in ("title", "default")
                }
            if isinstance(obj, list):
                return [resolve(i) for i in obj]
            return obj

        return resolve(schema)
