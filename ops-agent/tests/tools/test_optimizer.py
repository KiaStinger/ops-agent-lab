import sys
import json
import pytest
from unittest.mock import MagicMock, patch


# Mock kubernetes before any import of optimizer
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
def optimizer(sample_config):
    from tools.optimizer import ResourceOptimizerTool
    tool = ResourceOptimizerTool(
        config_k8s=sample_config["openshift"],
        config_prometheus=sample_config["prometheus"],
    )
    return tool


@pytest.fixture
def optimizer_with_k8s(optimizer):
    optimizer._core_v1 = MagicMock()
    optimizer._apps_v1 = MagicMock()
    optimizer._batch_v1 = MagicMock()
    return optimizer


# ------------------------------------------------------------------ #
#  Tool metadata                                                       #
# ------------------------------------------------------------------ #

class TestOptimizerMetadata:
    def test_name(self, optimizer):
        assert optimizer.name == "resource_optimizer"

    def test_has_description(self, optimizer):
        assert len(optimizer.description) > 20

    def test_claude_schema_has_required_fields(self, optimizer):
        schema = optimizer.to_claude_tool()
        assert schema["name"] == "resource_optimizer"
        assert "description" in schema
        assert "input_schema" in schema

    def test_action_enum_in_schema(self, optimizer):
        schema = optimizer.get_parameters_schema()
        # action should be a required field
        assert "action" in schema.get("properties", {})


# ------------------------------------------------------------------ #
#  scan_zombies                                                        #
# ------------------------------------------------------------------ #

class TestScanZombies:
    def _make_deployment(self, name, desired, ready):
        d = MagicMock()
        d.metadata.name = name
        d.metadata.creation_timestamp = None
        d.spec.replicas = desired
        d.status.ready_replicas = ready
        return d

    def _make_service(self, name):
        svc = MagicMock()
        svc.metadata.name = name
        svc.metadata.creation_timestamp = None
        return svc

    def _make_endpoint(self, name, has_subsets=True):
        ep = MagicMock()
        ep.metadata.name = name
        ep.subsets = [MagicMock()] if has_subsets else None
        return ep

    def test_finds_zero_replica_deployment(self, optimizer_with_k8s):
        d = self._make_deployment("ghost-app", desired=0, ready=0)
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = [d]
        optimizer_with_k8s._core_v1.list_namespaced_service.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_endpoints.return_value.items = []
        optimizer_with_k8s._batch_v1.list_namespaced_job.return_value.items = []

        result = optimizer_with_k8s.execute(action="scan_zombies", namespace="default")

        assert "ghost-app" in result
        assert "scaled to zero" in result

    def test_finds_deployment_with_no_ready_replicas(self, optimizer_with_k8s):
        d = self._make_deployment("broken-app", desired=3, ready=0)
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = [d]
        optimizer_with_k8s._core_v1.list_namespaced_service.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_endpoints.return_value.items = []
        optimizer_with_k8s._batch_v1.list_namespaced_job.return_value.items = []

        result = optimizer_with_k8s.execute(action="scan_zombies", namespace="default")

        assert "broken-app" in result
        assert "0/3" in result

    def test_finds_service_without_endpoints(self, optimizer_with_k8s):
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = []
        svc = self._make_service("orphan-svc")
        optimizer_with_k8s._core_v1.list_namespaced_service.return_value.items = [svc]
        ep = self._make_endpoint("orphan-svc", has_subsets=False)
        optimizer_with_k8s._core_v1.list_namespaced_endpoints.return_value.items = [ep]
        optimizer_with_k8s._batch_v1.list_namespaced_job.return_value.items = []

        result = optimizer_with_k8s.execute(action="scan_zombies", namespace="default")

        assert "orphan-svc" in result
        assert "endpoints" in result

    def test_skips_kubernetes_service(self, optimizer_with_k8s):
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = []
        svc = self._make_service("kubernetes")
        optimizer_with_k8s._core_v1.list_namespaced_service.return_value.items = [svc]
        ep = self._make_endpoint("kubernetes", has_subsets=False)
        optimizer_with_k8s._core_v1.list_namespaced_endpoints.return_value.items = [ep]
        optimizer_with_k8s._batch_v1.list_namespaced_job.return_value.items = []

        result = optimizer_with_k8s.execute(action="scan_zombies", namespace="default")

        assert "чист" in result.lower() or "не найден" in result.lower()

    def test_finds_failed_job(self, optimizer_with_k8s):
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_service.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_endpoints.return_value.items = []

        job = MagicMock()
        job.metadata.name = "data-migration"
        job.metadata.creation_timestamp = None
        job.status.failed = 3
        job.status.active = 0
        optimizer_with_k8s._batch_v1.list_namespaced_job.return_value.items = [job]

        result = optimizer_with_k8s.execute(action="scan_zombies", namespace="default")

        assert "data-migration" in result
        assert "failed" in result

    def test_clean_cluster_message(self, optimizer_with_k8s):
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_service.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_endpoints.return_value.items = []
        optimizer_with_k8s._batch_v1.list_namespaced_job.return_value.items = []

        result = optimizer_with_k8s.execute(action="scan_zombies", namespace="default")

        assert "чист" in result.lower() or "не найден" in result.lower()

    def test_result_contains_json_marker(self, optimizer_with_k8s):
        d = self._make_deployment("zombie", desired=0, ready=0)
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = [d]
        optimizer_with_k8s._core_v1.list_namespaced_service.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_endpoints.return_value.items = []
        optimizer_with_k8s._batch_v1.list_namespaced_job.return_value.items = []

        result = optimizer_with_k8s.execute(action="scan_zombies", namespace="default")

        assert "__ZOMBIES_JSON__:" in result
        marker_idx = result.index("__ZOMBIES_JSON__:") + len("__ZOMBIES_JSON__:")
        data = json.loads(result[marker_idx:].strip())
        assert any(z["name"] == "zombie" for z in data)


# ------------------------------------------------------------------ #
#  kill_zombie                                                         #
# ------------------------------------------------------------------ #

class TestScanOrphans:
    def _make_pod(self, name, phase="Running", owners=None, deletion_ts=None):
        pod = MagicMock()
        pod.metadata.name = name
        pod.metadata.namespace = "default"
        pod.metadata.creation_timestamp = None
        pod.metadata.deletion_timestamp = deletion_ts
        pod.metadata.owner_references = owners or []
        pod.status.phase = phase
        return pod

    def test_finds_pod_without_owner(self, optimizer_with_k8s):
        pod = self._make_pod("lonely-pod", phase="Running", owners=[])
        optimizer_with_k8s._apps_v1.list_namespaced_replica_set.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_pod.return_value.items = [pod]

        result = optimizer_with_k8s.execute(action="scan_orphans", namespace="default")

        assert "lonely-pod" in result
        assert "вручную" in result or "без владельца" in result

    def test_finds_pod_with_deleted_replicaset(self, optimizer_with_k8s):
        owner = MagicMock()
        owner.kind = "ReplicaSet"
        owner.name = "deleted-rs"
        pod = self._make_pod("orphan-pod", owners=[owner])
        # ReplicaSet "deleted-rs" не существует
        optimizer_with_k8s._apps_v1.list_namespaced_replica_set.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_pod.return_value.items = [pod]

        result = optimizer_with_k8s.execute(action="scan_orphans", namespace="default")

        assert "orphan-pod" in result
        assert "deleted-rs" in result

    def test_finds_stuck_terminating_pod(self, optimizer_with_k8s):
        from datetime import datetime, timezone, timedelta
        stuck_ts = datetime.now(timezone.utc) - timedelta(minutes=10)
        pod = self._make_pod("stuck-pod", phase="Terminating", deletion_ts=stuck_ts)
        optimizer_with_k8s._apps_v1.list_namespaced_replica_set.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_pod.return_value.items = [pod]

        result = optimizer_with_k8s.execute(action="scan_orphans", namespace="default")

        assert "stuck-pod" in result
        assert "Terminating" in result

    def test_ignores_fresh_terminating_pod(self, optimizer_with_k8s):
        from datetime import datetime, timezone, timedelta
        fresh_ts = datetime.now(timezone.utc) - timedelta(seconds=30)
        pod = self._make_pod("fresh-deleting", phase="Terminating", deletion_ts=fresh_ts)
        optimizer_with_k8s._apps_v1.list_namespaced_replica_set.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_pod.return_value.items = [pod]

        result = optimizer_with_k8s.execute(action="scan_orphans", namespace="default")

        assert "не найдено" in result.lower() or "fresh-deleting" not in result

    def test_healthy_managed_pod_not_flagged(self, optimizer_with_k8s):
        owner = MagicMock()
        owner.kind = "ReplicaSet"
        owner.name = "existing-rs"
        pod = self._make_pod("healthy-pod", owners=[owner])
        rs = MagicMock()
        rs.metadata.name = "existing-rs"
        optimizer_with_k8s._apps_v1.list_namespaced_replica_set.return_value.items = [rs]
        optimizer_with_k8s._core_v1.list_namespaced_pod.return_value.items = [pod]

        result = optimizer_with_k8s.execute(action="scan_orphans", namespace="default")

        assert "не найдено" in result.lower()

    def test_orphan_result_contains_zombies_marker(self, optimizer_with_k8s):
        pod = self._make_pod("lonely", phase="Running", owners=[])
        optimizer_with_k8s._apps_v1.list_namespaced_replica_set.return_value.items = []
        optimizer_with_k8s._core_v1.list_namespaced_pod.return_value.items = [pod]

        result = optimizer_with_k8s.execute(action="scan_orphans", namespace="default")

        assert "__ZOMBIES_JSON__:" in result
        import json
        idx = result.index("__ZOMBIES_JSON__:") + len("__ZOMBIES_JSON__:")
        data = json.loads(result[idx:].strip())
        assert any(z["kind"] == "OrphanPod" for z in data)

    def test_kill_orphan_pod(self, optimizer_with_k8s):
        optimizer_with_k8s.execute(
            action="kill_zombie", namespace="default",
            resource_kind="OrphanPod", resource_name="lonely-pod",
            dry_run=False,
        )
        optimizer_with_k8s._core_v1.delete_namespaced_pod.assert_called_once()


class TestKillZombie:
    def test_dry_run_does_not_delete(self, optimizer_with_k8s):
        result = optimizer_with_k8s.execute(
            action="kill_zombie",
            namespace="default",
            resource_kind="Deployment",
            resource_name="ghost-app",
            dry_run=True,
        )
        assert "DRY RUN" in result
        optimizer_with_k8s._apps_v1.delete_namespaced_deployment.assert_not_called()

    def test_deletes_deployment(self, optimizer_with_k8s):
        result = optimizer_with_k8s.execute(
            action="kill_zombie",
            namespace="default",
            resource_kind="Deployment",
            resource_name="ghost-app",
            dry_run=False,
        )
        optimizer_with_k8s._apps_v1.delete_namespaced_deployment.assert_called_once_with(
            "ghost-app", "default"
        )
        assert "ghost-app" in result
        assert "удалён" in result

    def test_deletes_service(self, optimizer_with_k8s):
        optimizer_with_k8s.execute(
            action="kill_zombie",
            namespace="default",
            resource_kind="Service",
            resource_name="orphan-svc",
            dry_run=False,
        )
        optimizer_with_k8s._core_v1.delete_namespaced_service.assert_called_once_with(
            "orphan-svc", "default"
        )

    def test_deletes_job(self, optimizer_with_k8s):
        optimizer_with_k8s.execute(
            action="kill_zombie",
            namespace="default",
            resource_kind="Job",
            resource_name="failed-job",
            dry_run=False,
        )
        optimizer_with_k8s._batch_v1.delete_namespaced_job.assert_called_once()

    def test_missing_params_returns_error(self, optimizer_with_k8s):
        result = optimizer_with_k8s.execute(
            action="kill_zombie",
            namespace="default",
            dry_run=False,
        )
        assert "Укажи" in result

    def test_unknown_kind_returns_error(self, optimizer_with_k8s):
        result = optimizer_with_k8s.execute(
            action="kill_zombie",
            namespace="default",
            resource_kind="PersistentVolumeClaim",
            resource_name="old-pvc",
            dry_run=False,
        )
        assert "Неизвестный kind" in result or "Поддерживаются" in result


# ------------------------------------------------------------------ #
#  right_size                                                          #
# ------------------------------------------------------------------ #

class TestRightSize:
    def _make_deployment(self, name, cpu_req="100m", cpu_lim="200m",
                         mem_req="128Mi", mem_lim="256Mi"):
        d = MagicMock()
        d.metadata.name = name
        c = MagicMock()
        c.resources.requests = {"cpu": cpu_req, "memory": mem_req}
        c.resources.limits = {"cpu": cpu_lim, "memory": mem_lim}
        d.spec.template.spec.containers = [c]
        return d

    def test_returns_recommendations_when_prometheus_has_data(
        self, optimizer_with_k8s
    ):
        d = self._make_deployment("api-server", "200m", "500m", "256Mi", "512Mi")
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = [d]

        prom_resp = {
            "status": "success",
            "data": {"result": [{"metric": {}, "value": [0, "0.05"]}]},
        }
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = prom_resp
            result = optimizer_with_k8s.execute(action="right_size", namespace="default")

        assert "api-server" in result
        assert "right_size" in result.lower() or "анализ" in result.lower()

    def test_no_data_when_prometheus_unavailable(self, optimizer_with_k8s):
        d = self._make_deployment("api-server")
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = [d]

        with patch("requests.get", side_effect=Exception("connection refused")):
            result = optimizer_with_k8s.execute(action="right_size", namespace="default")

        assert "нет данных" in result.lower() or "недоступен" in result.lower()

    def test_result_contains_rightsizing_json_marker(self, optimizer_with_k8s):
        d = self._make_deployment("nginx", "100m", "200m", "128Mi", "256Mi")
        optimizer_with_k8s._apps_v1.list_namespaced_deployment.return_value.items = [d]

        prom_resp = {
            "status": "success",
            "data": {"result": [{"metric": {}, "value": [0, "0.04"]}]},
        }
        with patch("requests.get") as mock_get:
            mock_get.return_value.json.return_value = prom_resp
            result = optimizer_with_k8s.execute(action="right_size", namespace="default")

        assert "__RIGHTSIZING_JSON__:" in result
        marker_idx = result.index("__RIGHTSIZING_JSON__:") + len("__RIGHTSIZING_JSON__:")
        data = json.loads(result[marker_idx:].strip())
        assert any(r["deployment"] == "nginx" for r in data)

    def test_apply_dry_run(self, optimizer_with_k8s):
        result = optimizer_with_k8s.execute(
            action="apply_right_size",
            namespace="default",
            resource_name="nginx",
            dry_run=True,
        )
        assert "DRY RUN" in result
        optimizer_with_k8s._apps_v1.patch_namespaced_deployment.assert_not_called()

    def test_apply_missing_name(self, optimizer_with_k8s):
        result = optimizer_with_k8s.execute(
            action="apply_right_size",
            namespace="default",
            dry_run=False,
        )
        assert "Укажи" in result


# ------------------------------------------------------------------ #
#  HTML report integration                                             #
# ------------------------------------------------------------------ #

class TestHTMLReport:
    def test_record_action_strips_zombie_marker(self):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator()
        raw = "Найдено 1 zombie.\n\n__ZOMBIES_JSON__:[{\"kind\":\"Deployment\",\"name\":\"x\",\"namespace\":\"default\",\"reason\":\"0 реплик\",\"age\":\"1d\",\"killed\":false}]"
        clean = gen.record_action("resource_optimizer", {}, raw)
        assert "__ZOMBIES_JSON__:" not in clean
        assert len(gen.zombies) == 1
        assert gen.zombies[0]["name"] == "x"

    def test_record_action_strips_rightsizing_marker(self):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator()
        data = [{"deployment": "nginx", "current": {}, "recommended": {}, "actual_avg": {}}]
        raw = f"Анализ...\n__RIGHTSIZING_JSON__:{json.dumps(data)}"
        clean = gen.record_action("resource_optimizer", {}, raw)
        assert "__RIGHTSIZING_JSON__:" not in clean
        assert len(gen.rightsizing) == 1
        assert gen.rightsizing[0]["deployment"] == "nginx"

    def test_generate_creates_html_file(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        gen.record_action("openshift", {"action": "get_pods"}, "pod-abc Running")
        path = gen.generate(task="Тестовая задача", model="test-model")
        assert path.endswith(".html")
        content = open(path).read()
        assert "Тестовая задача" in content
        assert "openshift" in content

    def test_generate_includes_zombies_table(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        gen.zombies = [
            {"kind": "Deployment", "name": "ghost", "namespace": "default",
             "reason": "0 реплик", "age": "5d", "killed": False}
        ]
        gen.record_action("resource_optimizer", {}, "found 1")
        path = gen.generate(task="zombie scan")
        content = open(path).read()
        assert "ghost" in content
        assert "Deployment" in content

    def test_generate_includes_chart_js_when_rightsizing(self, tmp_path):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator(output_dir=str(tmp_path))
        gen.rightsizing = [{
            "deployment": "api",
            "current": {"cpu_request": "100m", "cpu_limit": "200m",
                        "memory_request": "128Mi", "memory_limit": "256Mi"},
            "recommended": {"cpu_request": "60m", "cpu_limit": "120m",
                            "memory_request": "90Mi", "memory_limit": "180Mi"},
            "actual_avg": {"cpu": "50m", "memory": "75Mi"},
            "cpu_savings_pct": 40.0,
            "mem_savings_pct": 30.0,
        }]
        gen.record_action("resource_optimizer", {}, "analysis done")
        path = gen.generate(task="right size")
        content = open(path).read()
        assert "chart.js" in content.lower() or "Chart" in content
        assert "api" in content

    def test_reset_clears_state(self):
        from tools.html_report import HTMLReportGenerator
        gen = HTMLReportGenerator()
        gen.record_action("tool", {}, "result")
        gen.zombies = [{"kind": "X"}]
        gen.reset()
        assert gen.actions == []
        assert gen.zombies == []
        assert gen.rightsizing == []
