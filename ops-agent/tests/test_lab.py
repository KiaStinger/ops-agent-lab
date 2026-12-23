import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

import investigate
from agent.providers import create_client
from agent.settings import load_config


def test_thresholds_and_missing():
    values = iter([1, 500, .05])
    checks = investigate.investigate("", lambda *_: (next(values), 123))["checks"]
    assert {row["state"] for row in checks.values()} == {"within_limit"}
    values = iter([0, 501, None])
    checks = investigate.investigate("", lambda *_: (next(values), 123))["checks"]
    assert [row["state"] for row in checks.values()] == ["breach", "breach", "unknown"]


def test_query_failure_is_local():
    def read(_, expr):
        if "quantile" in expr:
            raise TimeoutError
        return (.1 if "requests" in expr else 1), 123
    checks = investigate.investigate("", read)["checks"]
    assert checks["HighLatency"]["reason"] == "query failed"
    assert checks["HighErrorRate"]["state"] == "breach"


@pytest.mark.parametrize("rows", [[], [{"value": [1, "NaN"]}], [{"value": [1, "+Inf"]}]])
def test_no_data(rows):
    with patch("investigate.urlopen") as http:
        http.return_value.__enter__.return_value.read.return_value = json.dumps(
            {"status": "success", "data": {"result": rows}})
        assert investigate.query("http://localhost", "up") == (None, None)


def test_rules_and_runbooks():
    root = Path(__file__).resolve().parents[2]
    rules = yaml.safe_load((root / "prometheus/alerts.yml").read_text())["groups"][0]["rules"]
    for rule in rules:
        name = rule["alert"]
        expr, _, threshold, duration = investigate.CHECKS[name]
        expected = 'up{job="backend-service"} == 0' if name == 'ServiceDown' else f"{expr} > {threshold}"
        assert " ".join(rule["expr"].split()) == expected
        assert duration == rule["for"]
        assert (root / f"runbooks/{name}.md").is_file()


def test_only_diagnostics_by_default():
    import main
    import web
    config = load_config("config.example.yaml")
    with patch("main.create_client"), patch("web.create_client"):
        for instance in (main.create_agent(config), web.build_agent(config.model_dump())):
            assert instance.registry.tool_count == 1
            assert not instance._generate_report
            with patch("tools.lab.diagnose", return_value={"checks": {}}):
                assert json.loads(instance.registry.execute("lab_diagnosis", {})) == {"checks": {}}


@pytest.mark.parametrize("provider,target", [
    ("gemini", "agent.llm_gemini.GeminiLLMClient"),
    ("groq", "agent.llm_groq.GroqLLMClient"),
    ("anthropic", "agent.llm.LLMClient"),
])
def test_provider(provider, target):
    cfg = {"provider": provider}
    with patch(target) as client:
        assert create_client(cfg) is client.return_value
        client.assert_called_once_with(cfg)


def test_unknown_provider():
    with pytest.raises(ValueError):
        create_client({"provider": "missing"})


def rules_response(http, rules):
    http.return_value.__enter__.return_value.read.return_value = json.dumps({
        "status": "success", "data": {"groups": [
            {"name": "another-service", "rules": [
                {"name": "HighLatency", "state": "firing", "health": "ok"}]},
            {"name": "backend-service", "rules": rules},
        ]},
    })


@pytest.mark.parametrize("phase", ["pending", "inactive", "firing"])
def test_alert_is_distinct_from_threshold(phase):
    with patch("investigate.urlopen") as http:
        rules_response(http, [{"name": "HighLatency", "state": phase, "health": "ok"}])
        with patch("investigate.investigate", return_value={"checks": {
            "HighLatency": {"state": "breach"}, "ServiceDown": {"state": "unknown"}}}):
            checks = investigate.diagnose("http://prom")["checks"]
        assert checks["HighLatency"]["alert"]["state"] == phase
        assert checks["HighLatency"]["state"] == "breach"
        assert checks["ServiceDown"]["alert"]["state"] == "unknown"


def test_rule_api_failure_preserves_signal():
    with patch("investigate.alert_states", side_effect=TimeoutError), patch(
            "investigate.investigate", return_value={"checks": {"HighLatency": {"value": 700}}}):
        result = investigate.diagnose("http://prom")
    assert result["checks"]["HighLatency"]["value"] == 700
    assert result["checks"]["HighLatency"]["alert"]["state"] == "unknown"
    assert result["warning"]


def test_unhealthy_or_ambiguous_rules_are_ignored():
    rule = {"name": "HighLatency", "state": "firing", "health": "ok"}
    with patch("investigate.urlopen") as http:
        rules_response(http, [rule, rule, dict(rule, name="ServiceDown", health="err")])
        assert investigate.alert_states("http://prom") == {}
