"""Local unit contracts. No cluster, external provider or pipeline is contacted."""
import json
import runpy
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from kubernetes import client

import main
import watch
from agent.llm_groq import GroqLLMClient
from tools._k8s_client import build_k8s_clients
from tools.metrics import MetricsTool
from tools.openshift import OpenShiftTool
from tools.optimizer import ResourceOptimizerTool
from tools.pipeline import JenkinsPipelineTool


def test_groq_failed_retries_preserve_only_prior_turns(monkeypatch):
    monkeypatch.setenv("LAB_FIXTURE", "unit-only")
    llm = GroqLLMClient({"api_key_env": "LAB_FIXTURE"})
    previous = {"role": "assistant", "content": "previous"}
    llm.conversation_history.append(previous)
    call = Mock(side_effect=ValueError("tool_use_failed"))
    monkeypatch.setattr(llm, "_call_api", call)
    response = llm.chat("new task", [])
    assert response.stop_reason == "end_turn" and "retries" in response.content[0].text
    assert llm.conversation_history == [previous] and call.call_count == 3
    llm.client.close()


def test_kubernetes_sdk_construction():
    api, core, apps, batch = build_k8s_clients("unit-only", "https://127.0.0.1:0", True)
    assert api.configuration.verify_ssl
    assert all(c.api_client is api for c in (core, apps, batch))
    api.close()


@pytest.fixture
def cluster(monkeypatch):
    clients = tuple(Mock() for _ in range(4))
    monkeypatch.setattr("tools._k8s_client.build_k8s_clients", lambda *args: clients)
    return clients


@pytest.mark.parametrize("action", ["create_service", "create_route", "scale", "get_logs",
                                    "get_status", "delete", "apply_manifest", "create_configmap", "rollback"])
def test_missing_parameters_do_not_change_cluster(cluster, action):
    result = OpenShiftTool({}).execute(action=action)
    assert "Ошибка" in result
    assert not any(c.method_calls for c in cluster)


def test_log_selection(cluster):
    tool = OpenShiftTool({})
    core = cluster[1]
    core.list_namespaced_pod.return_value.items = []
    assert "Нет подов" in tool.execute(action="get_logs", name="api")
    core.list_namespaced_pod.return_value.items = [client.V1Pod(metadata=client.V1ObjectMeta(name="api-a"))]
    core.read_namespaced_pod_log.return_value = "ready"
    assert "api-a" in tool.execute(action="get_logs", name="api", tail_lines=4)
    core.read_namespaced_pod_log.assert_called_once_with(name="api-a", namespace="myproject", tail_lines=4)
    core.read_namespaced_pod_log.side_effect = OSError("offline")
    assert "offline" in tool.execute(action="get_logs", name="api")


def test_manifest_results_are_separate(cluster, monkeypatch):
    tool = OpenShiftTool({})
    create = Mock(side_effect=[None, ValueError("invalid")])
    monkeypatch.setattr("kubernetes.utils.create_from_dict", create)
    manifest = "kind: Service\nmetadata: {name: api}\n---\n---\nkind: Pod\nmetadata: {name: worker}"
    report = tool.execute(action="apply_manifest", manifest_yaml=manifest)
    assert "Service/api — создан" in report and "Pod/worker" in report and "invalid" in report
    assert "Ошибка" in tool.execute(action="apply_manifest", manifest_yaml="broken: [")
    assert create.call_count == 2


def test_rollout_is_reported_as_restart(cluster, monkeypatch):
    tool = OpenShiftTool({"api_url": "http://127.0.0.1:0", "token_env": "LAB_FIXTURE"})
    patch = Mock(side_effect=[Mock(status_code=200), Mock(status_code=409, text="conflict"), OSError("offline")])
    monkeypatch.setattr("requests.patch", patch)
    for expected in ["rollout restart", "409", "offline"]:
        assert expected in tool.execute(action="rollback", name="api")


def test_optimizer_preserves_limits_on_missing_metrics(cluster, monkeypatch):
    tool = ResourceOptimizerTool({}, {})
    apps = cluster[2]
    container = client.V1Container(name="worker")
    apps.read_namespaced_deployment.return_value.spec.template.spec.containers = [container]
    args = dict(action="apply_right_size", resource_name="worker", dry_run=False)
    monkeypatch.setattr(tool, "_prom_query", Mock(side_effect=[None, None, 0.1, 100*1048576]))
    assert "Нет данных" in tool.execute(**args)
    apps.patch_namespaced_deployment.assert_not_called()
    assert "120m" in tool.execute(**args)
    assert container.resources.limits == {"cpu": "200m", "memory": "200Mi"}
    apps.patch_namespaced_deployment.assert_called_once()
    apps.read_namespaced_deployment.side_effect = OSError("offline")
    assert "offline" in tool.execute(**args)


def test_optimizer_units_and_age():
    tool = ResourceOptimizerTool({}, {})
    assert tool._parse_cpu("0.25") == 250 and tool._parse_cpu("bad") == 100
    assert [tool._parse_mem_mi(v) for v in ("1Gi", "1024Ki", "1048576", "bad")] == [1024, 1, 1, 128]
    assert tool._res_val(None, "requests", "cpu", "n/a") == "n/a"
    ts = datetime.now(timezone.utc) - timedelta(days=2)
    assert tool._zombie("Job", "job", "lab", "idle", ts)["age"].startswith("2d")


@pytest.mark.parametrize("action", ["query", "query_range", "list_alerts", "list_targets", "health_check"])
def test_metrics_offline(monkeypatch, action):
    monkeypatch.setattr("requests.get", Mock(side_effect=OSError("offline")))
    result = MetricsTool({}, {}).execute(action=action, promql="up")
    assert "offline" in result


@pytest.mark.parametrize("action", ["build", "logs", "status", "list"])
def test_pipeline_offline(monkeypatch, action):
    tool = JenkinsPipelineTool({})
    monkeypatch.setattr(tool, "_get_server", Mock(side_effect=OSError("offline")))
    assert "offline" in tool.execute(action=action, job_name="api")


def test_watch_timeout_and_invalid_interval(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["watch", "--interval", "1"])
    with pytest.raises(SystemExit):
        watch.main()
    monkeypatch.setattr(sys, "argv", ["watch", "--timeout", "1", "--url", "http://127.0.0.1:0"])
    assert watch.main() == 1
    assert json.loads(capsys.readouterr().out)["phase"] == "unknown"


def test_demo_and_unavailable_cli(monkeypatch, capsys):
    import investigate
    monkeypatch.setattr(sys, "argv", ["investigate", "--demo", "down"])
    runpy.run_path(investigate.__file__, run_name="__main__")
    assert json.loads(capsys.readouterr().out)["checks"]["ServiceDown"]["state"] == "breach"
    monkeypatch.setattr(sys, "argv", ["investigate", "--url", "http://127.0.0.1:0"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(investigate.__file__, run_name="__main__")
    assert exc.value.code == 2


def test_main_starts_read_only(monkeypatch):
    monkeypatch.setenv("LAB_FIXTURE", "unit-only")
    monkeypatch.setattr(main, "load_config", lambda: main.AppConfig(llm={"api_key_env": "LAB_FIXTURE"}))
    monkeypatch.setattr("agent.core.console.input", lambda *args: "exit")
    main.main()


def test_snapshot_rendering(monkeypatch, tmp_path):
    from tools.html_report import HTMLReportGenerator
    from types import SimpleNamespace as Record

    core, apps = Mock(), Mock()
    monkeypatch.setattr("kubernetes.config.load_kube_config", lambda: None)
    monkeypatch.setattr(client, "CoreV1Api", lambda: core)
    monkeypatch.setattr(client, "AppsV1Api", lambda: apps)
    meta = Record(name="sample", namespace="lab", creation_timestamp=datetime.now(timezone.utc))
    spec = Record(node_name="node", containers=[Record(image="demo")])
    core.list_namespace.return_value.items = [Record(metadata=meta)]
    core.list_pod_for_all_namespaces.return_value.items = [
        Record(metadata=meta, spec=spec, status=Record(phase="Running", container_statuses=[Record(restart_count=3)]))]
    core.list_service_for_all_namespaces.return_value.items = [Record(metadata=meta, spec=Record(type="ClusterIP"))]
    apps.list_deployment_for_all_namespaces.return_value.items = [
        Record(metadata=meta, status=Record(ready_replicas=1), spec=Record(replicas=2, template=Record(spec=spec)))]
    report = HTMLReportGenerator(output_dir=str(tmp_path))
    report._fetch_k8s()
    assert report.cluster_snapshot["pods"][0]["restarts"] == 3
    assert report.cluster_snapshot["deployments"][0]["desired"] == 2
    assert "sample" in report._render_cluster()


def test_pipeline_before_first_build():
    tool = JenkinsPipelineTool({})
    tool._server = Mock()
    tool._server.get_job_info.return_value = {"lastBuild": None}
    for action in ("build", "logs", "status"):
        assert "job_name" in tool.execute(action=action)
    assert "Нет билдов" in tool.execute(action="logs", job_name="new")
    assert "не собирался" in tool.execute(action="status", job_name="new")


def test_local_inventory_only(tmp_path):
    from tools.ansible_tool import AnsibleTool
    tool = AnsibleTool(dict(private_data_dir=str(tmp_path)))
    for action in ("add_host", "check_mode", "generate_playbook"):
        assert "Ошибка" in tool.execute(action=action)
    for name in ("first.invalid", "second.invalid"):
        tool.execute(action="add_host", hostname=name)
    result = tool.execute(action="list_inventory")
    assert "first.invalid" in result and "second.invalid" in result
    (tmp_path / "inventory/hosts.yml").write_text("[")
    assert "Ошибка" in tool.execute(action="list_inventory")


def test_legacy_registration_isolates_failed_optional_tools(monkeypatch):
    monkeypatch.setenv("LAB_FIXTURE", "unit-only")
    monkeypatch.setattr(main, "AnsibleTool", Mock(side_effect=RuntimeError("unavailable")))
    monkeypatch.setattr("tools.delegate.DelegateToSpecialistTool", Mock(side_effect=RuntimeError("unavailable")))
    config = main.AppConfig(llm={"api_key_env": "LAB_FIXTURE"}, agent={"enable_legacy_tools": True})
    agent = main.create_agent(config)
    assert agent.registry.get_tool("lab_diagnosis")
    assert not agent.registry.get_tool("delegate_to_specialist")
    agent.llm.client.close()


def test_unavailable_cluster_responses(cluster):
    tool = OpenShiftTool({})
    _, core, apps, _ = cluster
    core.create_namespaced_service.side_effect = OSError("offline")
    core.create_namespaced_config_map.side_effect = OSError("offline")
    core.list_namespaced_pod.side_effect = OSError("offline")
    apps.read_namespaced_deployment.side_effect = OSError("offline")
    apps.patch_namespaced_deployment_scale.side_effect = OSError("offline")
    apps.create_namespaced_deployment.side_effect = OSError("offline")
    for action in ("create_service", "create_configmap", "get_status", "get_pods", "scale", "create_deployment"):
        result = tool.execute(action=action, name="api", image="example", env_vars={"MODE": "test"},
                              config_data={"mode": "test"}, target_replicas=2)
        assert "Ошибка" in result, action


def test_local_kubeconfig_factory(monkeypatch):
    load = Mock()
    monkeypatch.setattr("kubernetes.config.load_kube_config", load)
    api, core, apps, batch = build_k8s_clients("", "", True)
    load.assert_called_once_with()
    assert all(c.api_client is api for c in (core, apps, batch))
    api.close()


def test_preview_simulation_exit_codes(monkeypatch, capsys):
    import preview
    fields = "true lab backend-service start TAIL_RATE=0.4 TAIL_MIN_MS=150 TAIL_MAX_MS=1200"
    monkeypatch.setattr("deployments.docker", Mock(side_effect=["a"*64, fields, "a"*64, fields, OSError()]))
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(preview.__file__, run_name="__main__")
    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out)["executed"] is False
    with pytest.raises(SystemExit, match="Preview unavailable"):
        runpy.run_path(preview.__file__, run_name="__main__")


def test_watch_rejects_naive_time_and_keeps_closed_state():
    episode = watch.Episode()
    data = {"HighLatency": {"alert": {"state": "inactive", "last_evaluation": "2026-01-01T10:00:00"}}}
    assert episode.observe(data) == "unknown"
    episode.closed = True
    assert episode.observe({}) == "recovered"


def test_receiver_entrypoints(monkeypatch, capsys):
    import http.server
    import threading
    import urllib.request
    import receiver
    from tests.test_receiver import payload, event

    ready = threading.Event()
    bound = []
    real_server = http.server.HTTPServer
    real_open = urllib.request.urlopen

    def local_server(address, handler):
        assert address[1] == 8080
        server = real_server(("127.0.0.1", 0), handler)
        bound.append(server)
        ready.set()
        return server

    monkeypatch.setattr(http.server, "HTTPServer", local_server)
    monkeypatch.setattr(sys, "argv", ["receiver"])
    worker = threading.Thread(target=runpy.run_path, args=(receiver.__file__,), kwargs={"run_name": "__main__"},
                              daemon=True)
    worker.start()
    assert ready.wait(5)
    server = bound[0]
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with real_open(base+"/alerts", json.dumps(payload(event())).encode(), timeout=5) as response:
            assert json.load(response)["changed"] == 1

        def local_list(url, timeout):
            assert url == "http://127.0.0.1:8080/episodes"
            return real_open(base+"/episodes", timeout=timeout)

        monkeypatch.setattr(urllib.request, "urlopen", local_list)
        monkeypatch.setattr(sys, "argv", ["receiver", "list"])
        runpy.run_path(receiver.__file__, run_name="__main__")
        assert json.loads(capsys.readouterr().out)[0]["name"] == "HighLatency"
    finally:
        server.shutdown()
        worker.join(5)
    assert not worker.is_alive()
