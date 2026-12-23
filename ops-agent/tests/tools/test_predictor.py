import sys
import json
import time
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
def predictor(sample_config):
    from tools.predictor import PredictiveScalerTool
    tool = PredictiveScalerTool(
        config_k8s=sample_config["openshift"],
        config_prometheus=sample_config["prometheus"],
    )
    tool._apps_v1 = MagicMock()
    return tool


def _prom_range_resp(values=None):
    vals = values or [[time.time(), "0.05"]]
    return {
        "status": "success",
        "data": {"result": [{"metric": {"pod": "test-pod"}, "values": vals}]},
    }


# ─── Tool metadata ──────────────────────────────────────────────────────────

class TestPredictorMetadata:
    def test_name(self, predictor):
        assert predictor.name == "predictive_scaler"

    def test_schema_no_refs(self, predictor):
        from agent.llm_groq import GroqLLMClient
        schema = predictor.to_claude_tool()
        groq = GroqLLMClient._convert_tools([schema])
        s = json.dumps(groq[0]["function"]["parameters"])
        assert "$ref" not in s


# ─── analyze ────────────────────────────────────────────────────────────────

class TestAnalyze:
    def test_analyze_with_real_prometheus_data(self, predictor):
        now = time.time()
        # 48 data points over 4 hours with varying load
        values = [[now - (48 - i) * 300, str(0.05 + 0.1 * (i % 12 == 9))]
                  for i in range(48)]
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = _prom_range_resp(values)
            result = predictor.execute(action="analyze", namespace="default")

        assert "Анализ" in result
        assert "__PREDICTOR_JSON__:" in result

    def test_analyze_falls_back_to_simulation_on_empty_prometheus(self, predictor):
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = {"status": "success", "data": {"result": []}}
            result = predictor.execute(action="analyze", namespace="default")

        assert "смоделированный" in result.lower() or "Симул" in result or "__PREDICTOR_JSON__:" in result

    def test_analyze_falls_back_on_prometheus_error(self, predictor):
        with patch("requests.get", side_effect=Exception("connection refused")):
            result = predictor.execute(action="analyze", namespace="default")
        assert "__PREDICTOR_JSON__:" in result

    def test_predictor_json_has_required_fields(self, predictor):
        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(action="analyze", namespace="default")
        idx = result.index("__PREDICTOR_JSON__:") + len("__PREDICTOR_JSON__:")
        data = json.loads(result[idx:].strip())
        for field in ("peak_cpu_m", "avg_cpu_m", "peak_hours", "scale_up_at",
                      "scale_down_at", "peak_replicas", "off_replicas"):
            assert field in data, f"Missing field: {field}"

    def test_peak_replicas_at_least_2(self, predictor):
        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(action="analyze", namespace="default")
        idx = result.index("__PREDICTOR_JSON__:") + len("__PREDICTOR_JSON__:")
        data = json.loads(result[idx:].strip())
        assert data["peak_replicas"] >= 2

    def test_off_replicas_is_1(self, predictor):
        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(action="analyze", namespace="default")
        idx = result.index("__PREDICTOR_JSON__:") + len("__PREDICTOR_JSON__:")
        data = json.loads(result[idx:].strip())
        assert data["off_replicas"] == 1


# ─── recommend ──────────────────────────────────────────────────────────────

class TestRecommend:
    def test_recommend_shows_scale_times(self, predictor):
        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(
                action="recommend", namespace="default", deployment_name="nginx"
            )
        assert "Scale UP" in result
        assert "Scale DOWN" in result

    def test_recommend_shows_kubectl_commands(self, predictor):
        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(
                action="recommend", namespace="default", deployment_name="my-app"
            )
        assert "kubectl scale" in result
        assert "my-app" in result

    def test_recommend_contains_predictor_json(self, predictor):
        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(action="recommend", namespace="default")
        assert "__PREDICTOR_JSON__:" in result


# ─── apply ──────────────────────────────────────────────────────────────────

class TestApply:
    def test_dry_run_does_not_patch(self, predictor):
        result = predictor.execute(
            action="apply", namespace="default",
            deployment_name="nginx", dry_run=True,
        )
        assert "DRY RUN" in result
        predictor._apps_v1.patch_namespaced_deployment.assert_not_called()

    def test_missing_deployment_name(self, predictor):
        result = predictor.execute(action="apply", namespace="default", dry_run=False)
        assert "Укажи" in result

    def test_apply_patches_deployment(self, predictor):
        dep = MagicMock()
        dep.spec.replicas = 1
        predictor._apps_v1.read_namespaced_deployment.return_value = dep

        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(
                action="apply", namespace="default",
                deployment_name="nginx", dry_run=False,
            )

        predictor._apps_v1.patch_namespaced_deployment.assert_called_once()
        assert "nginx" in result

    def test_apply_error_returns_message(self, predictor):
        predictor._apps_v1.read_namespaced_deployment.side_effect = Exception("not found")

        with patch("requests.get", side_effect=Exception("no prom")):
            result = predictor.execute(
                action="apply", namespace="default",
                deployment_name="ghost", dry_run=False,
            )
        assert "Ошибка" in result


# ─── simulate_week ──────────────────────────────────────────────────────────

class TestSimulateWeek:
    def test_simulation_produces_data_points(self, predictor):
        from tools.predictor import PredictiveScalerTool
        points = PredictiveScalerTool._simulate_week(time.time())
        assert len(points) == 7 * 24 * 12
        assert all(v >= 0 for _, v in points)

    def test_simulation_has_higher_weekday_load(self, predictor):
        from tools.predictor import PredictiveScalerTool
        import datetime as dt
        points = PredictiveScalerTool._simulate_week(time.time())
        weekday_vals, weekend_vals = [], []
        for ts, val in points:
            wd = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).weekday()
            (weekday_vals if wd < 5 else weekend_vals).append(val)
        assert sum(weekday_vals) / len(weekday_vals) > sum(weekend_vals) / len(weekend_vals)


# ─── HTML report: predictor marker ──────────────────────────────────────────

class TestHTMLReportPredictor:
    def test_record_action_parses_predictor_marker(self):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator()
        pred = {
            "peak_cpu_m": 200, "avg_cpu_m": 70,
            "peak_hours": [9, 10], "scale_up_at": "08:45",
            "scale_down_at": "18:00", "peak_replicas": 3,
            "off_replicas": 1, "simulated": True, "hourly_avg_m": {},
        }
        raw = f"Analysis done.\n\n__PREDICTOR_JSON__:{json.dumps(pred)}"
        clean = gen.record_action("predictive_scaler", {}, raw)

        assert "__PREDICTOR_JSON__:" not in clean
        assert len(gen.predictions) == 1
        assert gen.predictions[0]["peak_replicas"] == 3

    def test_predictor_section_in_html(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        gen.predictions = [{
            "peak_cpu_m": 250, "avg_cpu_m": 80,
            "peak_hours": [9, 10, 14], "scale_up_at": "08:45",
            "scale_down_at": "18:00", "peak_replicas": 3,
            "off_replicas": 1, "simulated": True,
            "hourly_avg_m": {str(h): 50 + h * 5 for h in range(24)},
        }]
        gen.record_action("t", {}, "ok")
        path = gen.generate(task="predictive scaler test")
        content = open(path).read()
        assert "Предиктивное" in content
        assert "08:45" in content
        assert "предиктивное масштабирование" in content.lower() or "Scale" in content

    def test_predictor_simulated_note_in_html(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        gen.predictions = [{
            "peak_cpu_m": 100, "avg_cpu_m": 40,
            "peak_hours": [], "scale_up_at": "08:45",
            "scale_down_at": "18:00", "peak_replicas": 2,
            "off_replicas": 1, "simulated": True, "hourly_avg_m": {},
        }]
        gen.record_action("t", {}, "ok")
        path = gen.generate(task="test sim")
        content = open(path).read()
        assert "смоделированный" in content.lower() or "Симул" in content
