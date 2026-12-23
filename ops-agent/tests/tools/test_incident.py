import sys
import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
import pytest


_mock_k8s = MagicMock()
_mock_k8s_client = MagicMock()
_mock_k8s.client = _mock_k8s_client


@pytest.fixture(autouse=True)
def patch_k8s():
    with patch.dict(sys.modules, {
        "kubernetes": _mock_k8s,
        "kubernetes.client": _mock_k8s_client,
    }):
        yield


@pytest.fixture
def incident_tool(sample_config):
    from tools.incident import IncidentCorrelatorTool
    tool = IncidentCorrelatorTool(
        config_k8s=sample_config["openshift"],
        config_prometheus=sample_config["prometheus"],
        config_jenkins=sample_config["jenkins"],
    )
    tool._core_v1 = MagicMock()
    tool._apps_v1 = MagicMock()
    return tool


def _make_pod(name, namespace="default", oom=False, crash=False, restarts=0):
    pod = MagicMock()
    pod.metadata.name = name
    pod.metadata.namespace = namespace

    cs = MagicMock()
    cs.name = "app"
    cs.restart_count = restarts

    if oom:
        cs.last_state.terminated.reason = "OOMKilled"
        cs.last_state.terminated.finished_at = datetime(2026, 4, 28, 12, 0, tzinfo=timezone.utc)
    else:
        cs.last_state.terminated = None

    if crash:
        cs.state.waiting.reason = "CrashLoopBackOff"
    else:
        cs.state.waiting = None

    pod.status.container_statuses = [cs]
    return pod


def _make_event(reason, message, ev_type="Warning", obj_name="pod-abc", count=1):
    ev = MagicMock()
    ev.type = ev_type
    ev.reason = reason
    ev.message = message
    ev.count = count
    ev.involved_object.name = obj_name
    # Используем текущее время чтобы событие попало в lookback window
    ev.last_timestamp = datetime.now(timezone.utc)
    ev.event_time = None
    ev.metadata.namespace = "default"
    return ev


# ─── Tool metadata ──────────────────────────────────────────────────────────

class TestIncidentMetadata:
    def test_name(self, incident_tool):
        assert incident_tool.name == "incident_correlator"

    def test_description_not_empty(self, incident_tool):
        assert len(incident_tool.description) > 20

    def test_schema_valid(self, incident_tool):
        from agent.llm_groq import GroqLLMClient
        schema = incident_tool.to_claude_tool()
        groq = GroqLLMClient._convert_tools([schema])
        s = json.dumps(groq[0]["function"]["parameters"])
        assert "$ref" not in s
        assert "$defs" not in s


# ─── detect ─────────────────────────────────────────────────────────────────

class TestDetect:
    def test_detects_oomkilled(self, incident_tool):
        pod = _make_pod("api-abc", oom=True, restarts=5)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]
        incident_tool._core_v1.list_namespaced_event.return_value.items = []

        result = incident_tool.execute(action="detect", namespace="default")

        assert "OOMKilled" in result
        assert "api-abc" in result

    def test_detects_crashloopbackoff(self, incident_tool):
        pod = _make_pod("worker-xyz", crash=True, restarts=8)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]
        incident_tool._core_v1.list_namespaced_event.return_value.items = []

        result = incident_tool.execute(action="detect", namespace="default")

        assert "CrashLoopBackOff" in result
        assert "worker-xyz" in result

    def test_detects_warning_events(self, incident_tool):
        incident_tool._core_v1.list_namespaced_pod.return_value.items = []
        ev = _make_event("BackOff", "Back-off restarting failed container")
        incident_tool._core_v1.list_namespaced_event.return_value.items = [ev]

        result = incident_tool.execute(action="detect", namespace="default")

        assert "BackOff" in result or "Event" in result

    def test_healthy_cluster_message(self, incident_tool):
        incident_tool._core_v1.list_namespaced_pod.return_value.items = []
        incident_tool._core_v1.list_namespaced_event.return_value.items = []

        result = incident_tool.execute(action="detect", namespace="default")

        assert "не найдено" in result.lower() or "здоров" in result.lower()

    def test_result_contains_incident_json_marker(self, incident_tool):
        pod = _make_pod("broken", oom=True, restarts=3)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]
        incident_tool._core_v1.list_namespaced_event.return_value.items = []

        result = incident_tool.execute(action="detect", namespace="default")

        assert "__INCIDENT_JSON__:" in result
        idx = result.index("__INCIDENT_JSON__:") + len("__INCIDENT_JSON__:")
        data = json.loads(result[idx:].strip())
        assert isinstance(data, list)
        assert any(i["type"] == "OOMKilled" for i in data)

    def test_skips_normal_events(self, incident_tool):
        incident_tool._core_v1.list_namespaced_pod.return_value.items = []
        normal_ev = _make_event("Pulled", "image pulled", ev_type="Normal")
        incident_tool._core_v1.list_namespaced_event.return_value.items = [normal_ev]

        result = incident_tool.execute(action="detect", namespace="default")

        assert "не найдено" in result.lower() or "здоров" in result.lower()


# ─── correlate ──────────────────────────────────────────────────────────────

class TestCorrelate:
    def test_missing_resource_name(self, incident_tool):
        result = incident_tool.execute(action="correlate", namespace="default")
        assert "Укажи" in result

    def test_correlates_k8s_events(self, incident_tool):
        ev = _make_event("OOMKilling", "OOM killer", obj_name="api-server-abc")
        incident_tool._core_v1.list_namespaced_event.return_value.items = [ev]

        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = {"status": "success", "data": {"result": []}}
            result = incident_tool.execute(
                action="correlate", namespace="default", resource_name="api-server-abc"
            )

        assert "api-server-abc" in result
        assert "OOMKilling" in result

    def test_correlates_prometheus_data(self, incident_tool):
        incident_tool._core_v1.list_namespaced_event.return_value.items = []

        prom_resp = {
            "status": "success",
            "data": {"result": [{"metric": {}, "values": [[0, "0.05"], [60, "0.08"]]}]},
        }
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = prom_resp
            result = incident_tool.execute(
                action="correlate", namespace="default", resource_name="pod-xyz"
            )

        assert "CPU" in result or "Prometheus" in result

    def test_correlate_contains_json_marker(self, incident_tool):
        incident_tool._core_v1.list_namespaced_event.return_value.items = []
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = {"status": "success", "data": {"result": []}}
            result = incident_tool.execute(
                action="correlate", namespace="default", resource_name="pod-abc"
            )
        assert "__INCIDENT_JSON__:" in result

    def test_correlate_no_jenkins_without_config(self, incident_tool):
        incident_tool.jenkins_url = ""
        incident_tool._core_v1.list_namespaced_event.return_value.items = []
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = {"status": "success", "data": {"result": []}}
            result = incident_tool.execute(
                action="correlate", namespace="default", resource_name="pod-abc"
            )
        assert "Jenkins" not in result or "нет событий" in result.lower() or "Correlation" in result


# ─── generate_runbook ────────────────────────────────────────────────────────

class TestGenerateRunbook:
    def test_creates_runbook_with_commands(self, incident_tool):
        result = incident_tool.execute(
            action="generate_runbook", namespace="default", resource_name="api-server"
        )
        assert "kubectl" in result
        assert "api-server" in result

    def test_runbook_contains_json_marker(self, incident_tool):
        result = incident_tool.execute(
            action="generate_runbook", namespace="default", resource_name="pod-abc"
        )
        assert "__RUNBOOK_JSON__:" in result
        idx = result.index("__RUNBOOK_JSON__:") + len("__RUNBOOK_JSON__:")
        data = json.loads(result[idx:].strip())
        assert "title" in data
        assert "commands" in data
        assert len(data["commands"]) > 0

    def test_runbook_namespace_in_commands(self, incident_tool):
        result = incident_tool.execute(
            action="generate_runbook", namespace="production", resource_name="nginx"
        )
        idx = result.index("__RUNBOOK_JSON__:") + len("__RUNBOOK_JSON__:")
        data = json.loads(result[idx:].strip())
        assert any("production" in cmd for cmd in data["commands"])


# ─── HTML report: incident + runbook markers ─────────────────────────────────

class TestHTMLReportIncidents:
    def test_record_action_parses_incident_marker(self):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator()
        incidents = [
            {"type": "OOMKilled", "severity": "critical", "namespace": "default",
             "pod": "api-abc", "container": "app", "restarts": 5,
             "timestamp": None, "message": "OOM"},
        ]
        raw = f"Found incidents.\n\n__INCIDENT_JSON__:{json.dumps(incidents)}"
        clean = gen.record_action("incident_correlator", {}, raw)

        assert "__INCIDENT_JSON__:" not in clean
        assert len(gen.incidents) == 1
        assert gen.incidents[0]["type"] == "OOMKilled"

    def test_record_action_parses_runbook_marker(self):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator()
        runbook = {"title": "Test Runbook", "generated_at": "2026-01-01T00:00:00",
                   "namespace": "default", "resource": "pod", "commands": ["kubectl get pods"]}
        raw = f"Runbook OK.\n\n__RUNBOOK_JSON__:{json.dumps(runbook)}"
        clean = gen.record_action("incident_correlator", {}, raw)

        assert "__RUNBOOK_JSON__:" not in clean
        assert len(gen.runbooks) == 1
        assert gen.runbooks[0]["title"] == "Test Runbook"

    def test_incidents_appear_in_html(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        gen.incidents = [
            {"type": "OOMKilled", "severity": "critical", "namespace": "default",
             "pod": "api-abc", "container": "app", "restarts": 7,
             "timestamp": "2026-04-28T12:00:00", "message": "OOM killed"},
        ]
        gen.record_action("t", {}, "ok")
        path = gen.generate(task="test")
        content = open(path).read()
        assert "OOMKilled" in content
        assert "api-abc" in content
        assert "Инциденты" in content

    def test_runbook_appears_in_html(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        gen.runbooks = [{
            "title": "Runbook: OOMKilled nginx",
            "generated_at": "2026-04-28T12:00:00",
            "namespace": "default", "resource": "nginx",
            "commands": ["kubectl describe pod nginx -n default"],
            "sections": {"prevention": ["Увеличь memory limit"]},
        }]
        gen.record_action("t", {}, "ok")
        path = gen.generate(task="test")
        content = open(path).read()
        assert "Runbook" in content
        assert "kubectl describe pod nginx" in content
        assert "Увеличь memory limit" in content


# ─── analyze_oom ─────────────────────────────────────────────────────────────

class TestAnalyzeOom:
    def _make_oom_pod(self, name, limit_mi=256, restarts=5):
        pod = MagicMock()
        pod.metadata.name = name
        pod.metadata.namespace = "default"

        cs = MagicMock()
        cs.name = "app"
        cs.restart_count = restarts
        cs.last_state.terminated.reason = "OOMKilled"
        cs.last_state.terminated.finished_at = datetime(2026, 4, 28, 12, 0, tzinfo=timezone.utc)

        container = MagicMock()
        container.name = "app"
        container.resources.limits = {"memory": f"{limit_mi}Mi"}
        pod.spec.containers = [container]
        pod.status.container_statuses = [cs]
        return pod

    def test_no_oom_pods_returns_clean_message(self, incident_tool):
        pod = MagicMock()
        pod.metadata.name = "healthy"
        pod.spec.containers = []
        pod.status.container_statuses = []
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]
        incident_tool._core_v1.list_node.return_value.items = []

        result = incident_tool.execute(action="analyze_oom", namespace="default")

        assert "не найдено" in result.lower()

    def test_detects_oom_and_recommends_higher_limit(self, incident_tool):
        pod = self._make_oom_pod("api-server", limit_mi=256)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]
        incident_tool._core_v1.list_node.return_value.items = []

        with patch("requests.get", side_effect=Exception("no prom")):
            result = incident_tool.execute(action="analyze_oom", namespace="default")

        assert "api-server" in result
        assert "Рекомендованный" in result or "recommended" in result.lower()

    def test_recommended_limit_greater_than_current(self, incident_tool):
        pod = self._make_oom_pod("worker", limit_mi=128, restarts=3)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]
        incident_tool._core_v1.list_node.return_value.items = []

        with patch("requests.get", side_effect=Exception("no prom")):
            result = incident_tool.execute(action="analyze_oom", namespace="default")

        assert "__OOM_ANALYSIS_JSON__:" in result
        idx = result.index("__OOM_ANALYSIS_JSON__:") + len("__OOM_ANALYSIS_JSON__:")
        data = json.loads(result[idx:].strip())
        assert data[0]["recommended_mi"] > data[0]["limit_mi"]

    def test_detects_memory_leak_pattern(self, incident_tool):
        pod = self._make_oom_pod("leaky-app", limit_mi=512)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]
        incident_tool._core_v1.list_node.return_value.items = []

        # Симулируем данные Prometheus с ростом памяти (утечка).
        # container_memory_working_set_bytes возвращает байты.
        # Рост с 100Mi до 390Mi (в байтах) = явная утечка > 25%.
        now = __import__("time").time()
        mi = 1024 * 1024
        growing_values = [[now - (29 - i) * 60, str((100 + i * 10) * mi)] for i in range(30)]
        prom_resp = {
            "status": "success",
            "data": {"result": [{"metric": {}, "values": growing_values}]},
        }
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = prom_resp
            result = incident_tool.execute(action="analyze_oom", namespace="default")

        idx = result.index("__OOM_ANALYSIS_JSON__:") + len("__OOM_ANALYSIS_JSON__:")
        data = json.loads(result[idx:].strip())
        assert data[0]["pattern"] == "leak"

    def test_risk_level_high_when_small_node(self, incident_tool):
        pod = self._make_oom_pod("big-app", limit_mi=100)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]

        # Маленькая нода: 512 Mi
        node = MagicMock()
        node.status.capacity = {"memory": "524288Ki"}  # 512 Mi
        incident_tool._core_v1.list_node.return_value.items = [node]

        with patch("requests.get", side_effect=Exception("no prom")):
            result = incident_tool.execute(action="analyze_oom", namespace="default")

        idx = result.index("__OOM_ANALYSIS_JSON__:") + len("__OOM_ANALYSIS_JSON__:")
        data = json.loads(result[idx:].strip())
        assert data[0]["risk_level"] in ("MEDIUM", "HIGH")

    def test_risk_low_when_large_node(self, incident_tool):
        pod = self._make_oom_pod("small-app", limit_mi=64)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod]

        # Большая нода: 64 GiB
        node = MagicMock()
        node.status.capacity = {"memory": "67108864Ki"}  # 64 GiB
        incident_tool._core_v1.list_node.return_value.items = [node]

        with patch("requests.get", side_effect=Exception("no prom")):
            result = incident_tool.execute(action="analyze_oom", namespace="default")

        idx = result.index("__OOM_ANALYSIS_JSON__:") + len("__OOM_ANALYSIS_JSON__:")
        data = json.loads(result[idx:].strip())
        assert data[0]["risk_level"] == "LOW"

    def test_filter_by_resource_name(self, incident_tool):
        pod_a = self._make_oom_pod("api-server", limit_mi=256)
        pod_b = self._make_oom_pod("worker", limit_mi=512)
        incident_tool._core_v1.list_namespaced_pod.return_value.items = [pod_a, pod_b]
        incident_tool._core_v1.list_node.return_value.items = []

        with patch("requests.get", side_effect=Exception("no prom")):
            result = incident_tool.execute(
                action="analyze_oom", namespace="default", resource_name="api-server"
            )

        idx = result.index("__OOM_ANALYSIS_JSON__:") + len("__OOM_ANALYSIS_JSON__:")
        data = json.loads(result[idx:].strip())
        assert len(data) == 1
        assert data[0]["pod"] == "api-server"

    def test_oom_analysis_in_html_report(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        analyses = [{
            "pod": "api-server", "container": "app",
            "limit_mi": 256, "peak_mi": 254.0, "restarts": 7,
            "killed_at": None, "pattern": "burst",
            "pattern_label": "Всплеск до 254Mi при лимите 256Mi.",
            "recommended_mi": 384, "increase_pct": 50,
            "risk_level": "LOW", "risk_desc": "Безопасно",
            "recommendations": ["Увеличь limit до 384Mi"],
            "mem_series_mi": [100.0, 150.0, 200.0, 254.0],
        }]
        raw = f"OOM Analysis.\n\n__OOM_ANALYSIS_JSON__:{json.dumps(analyses)}"
        gen.record_action("incident_correlator", {}, raw)
        path = gen.generate(task="oom test")
        content = open(path).read()
        assert "OOM Analysis" in content
        assert "api-server" in content
        assert "384" in content

    def test_oom_marker_stripped_from_action_result(self):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator()
        entry = {
            "pod": "x", "container": "c", "limit_mi": 128, "peak_mi": 127,
            "restarts": 2, "killed_at": None, "pattern": "burst",
            "pattern_label": "burst", "recommended_mi": 192, "increase_pct": 50,
            "risk_level": "LOW", "risk_desc": "ok",
            "recommendations": [], "mem_series_mi": [],
        }
        raw = f"Found OOM.\n\n__OOM_ANALYSIS_JSON__:{json.dumps([entry])}"
        clean = gen.record_action("incident_correlator", {}, raw)
        assert "__OOM_ANALYSIS_JSON__:" not in clean
        assert len(gen.oom_analyses) == 1
