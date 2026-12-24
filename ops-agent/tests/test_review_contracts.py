"""Offline SDK contracts, CLI lifecycle and diagnostic boundary cases."""
import json
import time
from unittest.mock import Mock

import pytest
from google.genai import types

import main
from agent.core import AgentCore
from agent.llm_gemini import GeminiLLMClient
from agent.registry import ToolRegistry
from agent.settings import AppConfig
from tools.html_report import HTMLReportGenerator
from tools.incident import IncidentCorrelatorTool
from tools.lab import LabTool


def gemini(monkeypatch, legacy=False):
    monkeypatch.setenv("LAB_FIXTURE", "local-test-only")
    config = AppConfig(llm=dict(provider="gemini", model="fixture", api_key_env="LAB_FIXTURE",
                                system_prompt="Read only"),
                       agent=dict(enable_legacy_tools=legacy), prometheus=dict(url="http://127.0.0.1:0"))
    return main.create_agent(config)


def test_cli_registry_and_sdk(monkeypatch, capsys):
    agent = gemini(monkeypatch)
    assert agent.registry.tool_count == 1
    assert agent.registry.get_tool("lab_diagnosis")
    replies = iter([
        [types.Part(text="Check"), types.Part(function_call=types.FunctionCall(name="lab_diagnosis", args={}))],
        [types.Part(text="No evidence")],
    ])
    calls = []

    def respond(self, *, model, contents, config):
        assert model == "fixture" and config.tools[0].function_declarations[0].name == "lab_diagnosis"
        calls.append(contents[-1])
        return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(parts=next(replies)))])

    monkeypatch.setattr(type(agent.llm.client.models), "generate_content", respond)
    assert agent.run("Read metrics") == "No evidence"
    result = calls[-1]["parts"][0]["function_response"]
    assert result["name"] == "lab_diagnosis"
    assert json.loads(result["response"]["result"])["checks"]["ServiceDown"]["state"] == "unknown"
    assert len(agent.llm.conversation_history) == 4
    commands = iter(["", "tools", "reset", "quit"])
    monkeypatch.setattr("agent.core.console.input", lambda *a: next(commands))
    agent.interactive_loop()
    assert not agent.llm.conversation_history
    assert "History cleared" in capsys.readouterr().out
    agent.llm.client.close()


def test_schema_and_provider_errors(monkeypatch):
    cls = GeminiLLMClient
    schema = {"$defs": {"item": {"type": "string", "default": "abc"}},
              "anyOf": [{"$ref": "#/$defs/item"}, {"$ref": "#/$defs/other"}]}
    assert cls._clean_schema(schema)["anyOf"] == [{"type": "string"}, {"$ref": "#/$defs/other"}]
    assert schema["$defs"]["item"]["default"] == "abc"
    assert cls._convert_tools([]) == []
    monkeypatch.delenv("LAB_FIXTURE", raising=False)
    with pytest.raises(SystemExit) as exc:
        main.create_agent(AppConfig(llm=dict(provider="gemini", api_key_env="LAB_FIXTURE")))
    assert exc.value.code == 1


def test_legacy_registration_only(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    agent = gemini(monkeypatch, True)
    assert agent.registry.get_tool("delegate_to_specialist")
    assert agent.registry.get_tool("incident_correlator")
    assert agent.registry.tool_count == 9
    agent.llm.client.close()


@pytest.mark.parametrize("error", [FileNotFoundError(), ValueError("invalid")])
def test_bad_cli_config(monkeypatch, error):
    monkeypatch.setattr(main, "load_config", Mock(side_effect=error))
    with pytest.raises(SystemExit) as exc:
        main.main()
    assert exc.value.code == 1


def test_repl_recovers_and_interrupts(monkeypatch, capsys):
    agent = gemini(monkeypatch)
    monkeypatch.setattr("agent.core.console.input", Mock(side_effect=["task", KeyboardInterrupt()]))
    monkeypatch.setattr(agent, "run", Mock(side_effect=ValueError("test failure")))
    agent.interactive_loop()
    out = capsys.readouterr().out
    assert "test failure" in out and "Interrupted" in out
    agent.llm.client.close()


def test_event_failure_does_not_cancel_answer():
    from tests.conftest import make_text_response
    llm = Mock()
    llm.chat.return_value = make_text_response("done")
    llm.get_token_usage.return_value = dict(input_tokens=1, output_tokens=2)
    hook = Mock(side_effect=RuntimeError())
    agent = AgentCore(llm, ToolRegistry(), {}, on_event=hook)
    assert agent.run("hello") == "done"
    assert [c.args[0]["type"] for c in hook.call_args_list] == ["answer", "tokens"]
    agent.report.actions = [{"tool": LabTool.name}]
    assert not agent._should_generate_report()
    agent.report.actions *= 2
    assert agent._should_generate_report()


@pytest.mark.parametrize("raw,limit,capacity", [
    ("2Gi", 2048, 2048), ("512Mi", 512, 512), ("2048Ki", 2, 2),
    ("1048576", 1, 1), ("invalid", 256, 0)])
def test_memory_units(raw, limit, capacity):
    assert IncidentCorrelatorTool._parse_mem_mi(raw) == limit
    assert IncidentCorrelatorTool._parse_mem_ki_to_mi(raw) == capacity


def series(values):
    return {"status": "success", "data": {"result": [
        {"metric": {"pod": "api", "namespace": "lab"}, "value": [0, "4"],
         "values": [[i, str(v)] for i, v in enumerate(values)]}]}}


@pytest.mark.parametrize("amount,pattern", [(40, "marginal"), (98, "burst")])
def test_flat_memory_never_implies_growth(monkeypatch, amount, pattern):
    response = Mock()
    response.json.return_value = series([amount * 1048576] * 10)
    monkeypatch.setattr("requests.get", lambda *a, **k: response)
    report = IncidentCorrelatorTool({}, {}, {})._analyze_single_oom(
        dict(pod="api", container="app", limit_mi=100, restarts=1), "lab", 128)
    assert report["pattern"] == pattern
    assert report["recommended_mi"] >= 100
    if pattern == "burst":
        assert report["risk_level"] == "HIGH"


def test_incident_partial_sources(monkeypatch):
    tool = IncidentCorrelatorTool({}, {}, {})
    tool._core_v1 = Mock()
    tool._core_v1.list_namespaced_pod.side_effect = OSError("pods offline")
    tool._core_v1.list_namespaced_event.side_effect = OSError("events offline")
    tool.jenkins_url, tool.jenkins_token = "http://127.0.0.1:0", "local-test-only"
    tool.prometheus_url = tool.jenkins_url
    assert "pods offline" in tool.execute(action="detect")
    assert "events offline" in tool.execute(action="correlate", resource_name="api")
    assert "pods offline" in tool.execute(action="analyze_oom")
    recent = dict(number=7, result="SUCCESS", timestamp=time.time()*1000)
    builds = [dict(name="recent", lastBuild=recent), dict(name="old", lastBuild=None)]
    response = Mock(status_code=200)
    response.json.return_value = {"jobs": builds}
    monkeypatch.setattr("requests.get", lambda *a, **k: response)
    result = tool.execute(action="correlate", resource_name="api")
    assert "recent #7" in result and "old #" not in result


def test_report_series_and_missing_values(monkeypatch, tmp_path):
    response = Mock()
    response.json.return_value = series([0, 0.125, 0.5])
    monkeypatch.setattr("requests.get", lambda *a, **k: response)
    report = HTMLReportGenerator(output_dir=str(tmp_path))
    report._fetch_prometheus()
    cpu = report.cluster_snapshot["cpu_series"][0]
    assert cpu["label"] == "lab/api" and cpu["data"][-1] == {"x": 2000, "y": 500}
    assert "cpuLine" in report._render_prometheus()[1]
    assert "rpsChart" in report._render_app_metrics()[1]
    assert "Нет данных" in report._line_chart_js("empty", [], "", "")
    assert report._parse_m("bad") == report._parse_mi("bad") == 0
    assert report._age(None) == "N/A"
    for marker in ["__PREDICTOR_JSON__:", "__INCIDENT_JSON__:"]:
        assert report.record_action("metrics", {}, "partial " + marker + "{") == "partial"
    assert not report.incidents and not report.predictions
