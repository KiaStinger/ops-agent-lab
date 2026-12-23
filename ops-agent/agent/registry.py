"""Tool Registry — central store for all agent tools.

The registry holds every tool registered at startup and serves three purposes:

1. **Storage** — look up any tool by name in O(1) time.
2. **Schema generation** — produce the ``tools`` list expected by the Claude API.
3. **Dispatch** — find and call the right tool when the LLM requests it.

Design pattern — *Registry* (Service Locator):
tools are registered dynamically at startup rather than hardcoded, so adding
a new tool requires no changes to the agent core.
"""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.table import Table

console = Console()


class ToolRegistry:
    """Central registry for all agent tools.

    Tools are stored by name and looked up in O(1) time.
    """

    def __init__(self) -> None:
        self._tools: dict[str, Any] = {}

    def register(self, tool: Any) -> None:
        """Register a tool instance.

        Args:
            tool: Any object with a ``.name`` string attribute and a
                  ``to_claude_tool()`` method (see :class:`~tools.base.BaseTool`).
        """
        self._tools[tool.name] = tool
        console.print(
            f"  [green]✓[/green] Registered tool: [bold]{tool.name}[/bold]"
        )

    def get_tool(self, name: str) -> Any | None:
        """Return the tool with *name*, or ``None`` if not registered."""
        return self._tools.get(name)

    def get_tools_for_claude(self) -> list[dict]:
        """Return all tool schemas in the format expected by the Claude API.

        Each entry::

            {
                "name": "tool_name",
                "description": "What the tool does",
                "input_schema": { "type": "object", "properties": {...} }
            }

        Claude uses ``description`` to decide *when* to call a tool and
        ``input_schema`` to know *what parameters* to provide.
        """
        return [tool.to_claude_tool() for tool in self._tools.values()]

    def execute(self, tool_name: str, parameters: dict) -> str:
        """Find and execute a tool by name.

        Args:
            tool_name:  Name from the LLM's ``ToolUseBlock.name``.
            parameters: Input dict from ``ToolUseBlock.input``.

        Returns:
            String result from the tool's ``execute()`` method.

        Raises:
            ValueError: No tool with *tool_name* is registered.
        """
        tool = self.get_tool(tool_name)
        if tool is None:
            raise ValueError(
                f"Tool '{tool_name}' not found in registry. "
                f"Available: {list(self._tools.keys())}"
            )
        return tool.execute(**parameters)

    def list_tools(self) -> None:
        """Print a formatted table of all registered tools to the console."""
        table = Table(title="Registered Tools")
        table.add_column("Name", style="cyan", no_wrap=True)
        table.add_column("Description", style="white")
        table.add_column("Parameters", style="yellow")

        for name, tool in self._tools.items():
            schema = tool.get_parameters_schema()
            params = ", ".join(schema.get("properties", {}).keys())
            table.add_row(name, tool.description, params or "—")

        console.print(table)

    @property
    def tool_count(self) -> int:
        """Number of registered tools."""
        return len(self._tools)
