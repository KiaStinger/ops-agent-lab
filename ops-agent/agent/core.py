"""Agent Core — the main AI DevOps Agent execution loop.

Implements the **ReAct** (Reasoning + Acting) pattern:

1. User submits a task.
2. LLM analyses the task and the available tools.
3. LLM decides: answer in text  OR  call a tool.
4. If a tool is called: execute it and return the result to the LLM.
5. LLM continues (may call more tools).
6. When the LLM replies with plain text — the loop ends.

``stop_reason`` values returned by the API:

- ``"end_turn"``   — LLM finished; response is text.
- ``"tool_use"``   — LLM wants to call a tool.
- ``"max_tokens"`` — token limit reached.
"""

from __future__ import annotations

import json
import traceback

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

from agent.llm import LLMClient
from agent.registry import ToolRegistry
from tools.html_report import HTMLReportGenerator

console = Console()


class AgentCore:
    """Main agent class — combines an LLM client (brain) with a ToolRegistry (hands).

    Implements the agent loop: iteratively calls the LLM and executes tools
    until the LLM produces a final text answer.
    """

    def __init__(
        self,
        llm_client: LLMClient,
        registry: ToolRegistry,
        config: dict,
        on_event=None,
    ) -> None:
        """Initialise the agent.

        Args:
            llm_client:  Anthropic or Groq LLM wrapper.
            registry:    ToolRegistry with all registered tools.
            config:      ``agent`` section of ``config.yaml``.
            on_event:    Optional ``callback(event: dict)`` used by the web UI
                         to stream agent events in real time.  When provided,
                         verbose terminal output is suppressed.
        """
        self.llm = llm_client
        self.registry = registry

        self.max_iterations: int = config.get("max_iterations", 20)
        self.verbose: bool = config.get("verbose", True)
        self._generate_report: bool = config.get("generate_report", True)

        self._on_event = on_event
        if on_event is not None:
            self.verbose = False

        self.report = HTMLReportGenerator()

    # ── Event streaming ───────────────────────────────────────────────────

    def _emit(self, event: dict) -> None:
        """Send an event to the web UI callback, if one is registered."""
        if self._on_event:
            try:
                self._on_event(event)
            except Exception:
                pass

    # ── Main loop ─────────────────────────────────────────────────────────

    def run(self, user_input: str) -> str:
        """Execute a user task using the ReAct agent loop.

        Flow: User → LLM → [Tool → Result → LLM]* → Final text answer

        Args:
            user_input: Natural-language task from the user.

        Returns:
            The agent's final text answer.
        """
        tools = self.registry.get_tools_for_claude()

        # Sync the delegate tool's event callback so specialist events
        # propagate to the web UI through the same channel.
        _delegate = self.registry.get_tool("delegate_to_specialist")
        if _delegate is not None:
            _delegate.on_event = self._on_event

        self.report.reset()

        if self.verbose:
            console.print(
                Panel(user_input, title="[bold blue]User Task[/bold blue]")
            )

        # ── Step 1: first LLM call ────────────────────────────────────────
        response = self.llm.chat(user_input, tools)

        # ── Step 2: agent loop ────────────────────────────────────────────
        # Continues while the LLM wants to call tools.
        # Exits when stop_reason == "end_turn" (text answer) or the
        # iteration limit is reached.
        iteration = 0

        while response.stop_reason == "tool_use" and iteration < self.max_iterations:
            iteration += 1

            if self.verbose:
                console.print(
                    f"\n[dim]--- Iteration {iteration}/{self.max_iterations} ---[/dim]"
                )

            # response.content is a list of blocks:
            # - TextBlock  (type="text")    — LLM reasoning text
            # - ToolUseBlock (type="tool_use") — tool invocation request

            for block in response.content:

                # ── TextBlock: LLM reasoning ──────────────────────────────
                if block.type == "text":
                    if block.text.strip():
                        self._emit({"type": "thinking", "text": block.text})
                    if self.verbose and block.text.strip():
                        console.print(
                            Panel(
                                Markdown(block.text),
                                title="[bold yellow]Thinking[/bold yellow]",
                                border_style="yellow",
                            )
                        )

                # ── ToolUseBlock: tool invocation ─────────────────────────
                elif block.type == "tool_use":
                    tool_name = block.name
                    tool_input = block.input
                    tool_use_id = block.id

                    self._emit({"type": "tool_call", "tool": tool_name, "params": tool_input})
                    if self.verbose:
                        console.print(
                            Panel(
                                f"Tool: [bold cyan]{tool_name}[/bold cyan]\n"
                                f"Parameters: {json.dumps(tool_input, indent=2)}",
                                title="[bold green]Tool Call[/bold green]",
                                border_style="green",
                            )
                        )

                    try:
                        result = self.registry.execute(tool_name, tool_input)
                        result_str = self.report.record_action(
                            tool_name, tool_input, str(result)
                        )
                        truncated = len(result_str) > 2000
                        self._emit({
                            "type": "tool_result",
                            "tool": tool_name,
                            "result": result_str[:2000],
                            "truncated": truncated,
                        })

                        if self.verbose:
                            display = result_str[:500]
                            if len(result_str) > 500:
                                display += "... (truncated)"
                            console.print(
                                Panel(
                                    display,
                                    title="[bold]Result[/bold]",
                                    border_style="blue",
                                )
                            )

                    except Exception as exc:
                        # Pass the error back to the LLM so it can adapt.
                        result_str = f"ERROR executing {tool_name}: {exc}"
                        self._emit({
                            "type": "tool_result",
                            "tool": tool_name,
                            "result": result_str,
                            "truncated": False,
                        })
                        if self.verbose:
                            console.print(f"[bold red]Error:[/bold red] {exc}")
                            traceback.print_exc()

                    response = self.llm.send_tool_result(
                        tool_use_id=tool_use_id,
                        result=result_str,
                        tools=tools,
                    )

        # ── Step 3: extract final answer ──────────────────────────────────
        if iteration >= self.max_iterations:
            console.print(
                "[bold red]Iteration limit reached — agent stopped.[/bold red]"
            )

        final_response = self._extract_text(response)
        if not final_response.strip() and iteration >= self.max_iterations:
            final_response = (
                "Iteration limit reached — the task may be incomplete. "
                "Try breaking it into smaller steps."
            )

        self._emit({"type": "answer", "text": final_response})
        if self.verbose:
            console.print(
                Panel(
                    Markdown(final_response),
                    title="[bold green]Agent Response[/bold green]",
                    border_style="green",
                )
            )

        usage = self.llm.get_token_usage(response)
        self._emit({"type": "tokens", "input": usage["input_tokens"], "output": usage["output_tokens"]})
        if self.verbose:
            console.print(
                f"[dim]Tokens: ↑{usage['input_tokens']} ↓{usage['output_tokens']}[/dim]"
            )

        if self._generate_report and self._should_generate_report():
            try:
                console.print("[dim]Collecting cluster data for report...[/dim]")
                self.report.fetch_cluster_snapshot()
                report_path = self.report.generate(task=user_input, model=self.llm.model)
                self._emit({"type": "report", "path": str(report_path)})
                console.print(f"\n[dim cyan]HTML report: {report_path}[/dim cyan]")
                self.report.open_in_browser(report_path)
            except Exception as exc:
                console.print(f"[dim yellow]Could not generate report: {exc}[/dim yellow]")

        return final_response

    # ── Report helpers ────────────────────────────────────────────────────

    # Tools that always justify generating a full HTML report.
    _REPORT_TOOLS = {
        "resource_optimizer",
        "incident_correlator",
        "predictive_scaler",
        "metrics",
        "openshift",
    }

    def _should_generate_report(self) -> bool:
        """Return True when the session warrants an HTML report."""
        if not self.report.actions:
            return False
        if len(self.report.actions) >= 2:
            return True
        called = {a["tool"] for a in self.report.actions}
        return bool(called & self._REPORT_TOOLS)

    def _extract_text(self, response) -> str:
        """Concatenate all TextBlock text from an LLM response."""
        return "\n".join(
            block.text
            for block in response.content
            if hasattr(block, "text")
        )

    # ── Interactive REPL ──────────────────────────────────────────────────

    def interactive_loop(self) -> None:
        """Run the interactive terminal REPL (Read-Eval-Print Loop).

        Special commands:

        - ``exit`` / ``quit``  — exit the agent.
        - ``clear`` / ``reset`` — clear conversation history.
        - ``tools``             — list registered tools.
        """
        console.print(
            Panel(
                "[bold]AI DevOps Agent[/bold]\n"
                "Enter a task or command. Type 'exit' to quit.\n"
                f"Model: {self.llm.model}\n"
                f"Tools: {self.registry.tool_count}",
                title="[bold blue]Welcome[/bold blue]",
                border_style="blue",
            )
        )
        self.registry.list_tools()

        while True:
            try:
                console.print()
                user_input = console.input("[bold green]DevOps> [/bold green]")

                if not user_input.strip():
                    continue

                cmd = user_input.strip().lower()

                if cmd in ("exit", "quit"):
                    console.print("[yellow]Goodbye![/yellow]")
                    break

                if cmd in ("clear", "reset"):
                    self.llm.reset_history()
                    console.print("[yellow]History cleared.[/yellow]")
                    continue

                if cmd == "tools":
                    self.registry.list_tools()
                    continue

                self.run(user_input)

            except KeyboardInterrupt:
                console.print("\n[yellow]Interrupted by user.[/yellow]")
                break

            except Exception as exc:
                console.print(f"[bold red]Error: {exc}[/bold red]")
                if self.verbose:
                    traceback.print_exc()
