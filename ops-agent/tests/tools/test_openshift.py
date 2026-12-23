"""
=======================================================
Тесты для OpenShiftTool (tools/openshift.py)
=======================================================

Тестируем все действия OpenShift Tool:
- create_deployment: создание Deployment
- create_service: создание Service
- create_route: создание Route (через REST API)
- scale: масштабирование
- get_pods: список подов
- get_logs: логи подов
- get_status: статус Deployment
- delete: удаление ресурсов
- create_configmap: создание ConfigMap

Kubernetes-клиент мокается через _core_v1 и _apps_v1 = MagicMock().
Для методов, которые импортируют kubernetes.client внутри,
мы подменяем модуль kubernetes в sys.modules.
"""

import sys
import pytest
from unittest.mock import MagicMock, patch


# Создаём мок модуля kubernetes, чтобы from kubernetes import client работало.
# Это нужно потому, что kubernetes не установлен в тестовом окружении,
# а методы _create_deployment, _create_service, _create_configmap
# делают import внутри try-except.
_mock_k8s_module = MagicMock()
_mock_k8s_client = MagicMock()
_mock_k8s_module.client = _mock_k8s_client


@pytest.fixture(autouse=True)
def patch_kubernetes_module():
    """
    Подменяем модуль kubernetes в sys.modules на мок.
    Это позволяет 'from kubernetes import client as k8s_client' работать
    без реальной установки библиотеки.
    """
    with patch.dict(sys.modules, {"kubernetes": _mock_k8s_module, "kubernetes.client": _mock_k8s_client}):
        yield


@pytest.fixture
def openshift_tool_with_mocks(openshift_tool):
    """
    OpenShiftTool с подменёнными Kubernetes-клиентами.
    Устанавливаем _core_v1 и _apps_v1 напрямую,
    обходя ленивую инициализацию _init_client().
    """
    openshift_tool._core_v1 = MagicMock()
    openshift_tool._apps_v1 = MagicMock()
    # Устанавливаем _api_client, чтобы _init_client() не пыталась
    # инициализировать реальный клиент (проверка is not None).
    openshift_tool._api_client = MagicMock()
    return openshift_tool


class TestOpenShiftDeployment:
    """Тесты создания Deployment."""

    def test_create_deployment(self, openshift_tool_with_mocks):
        """
        Создание Deployment — mock create_namespaced_deployment.
        Проверяем, что результат содержит информацию о создании.
        """
        tool = openshift_tool_with_mocks

        result = tool.execute(
            action="create_deployment",
            name="nginx",
            image="nginx:latest",
            replicas=3,
            port=80,
        )

        tool._apps_v1.create_namespaced_deployment.assert_called_once()
        assert "создан" in result
        assert "nginx" in result

    def test_create_deployment_missing_params(self, openshift_tool_with_mocks):
        """Создание Deployment без обязательных параметров — ошибка."""
        result = openshift_tool_with_mocks.execute(
            action="create_deployment",
            name="nginx",
            # image не указан — ошибка
        )

        assert "Ошибка" in result


class TestOpenShiftService:
    """Тесты создания Service."""

    def test_create_service(self, openshift_tool_with_mocks):
        """Создание Service — mock create_namespaced_service."""
        tool = openshift_tool_with_mocks

        result = tool.execute(
            action="create_service",
            name="nginx",
            port=80,
        )

        tool._core_v1.create_namespaced_service.assert_called_once()
        assert "создан" in result
        assert "nginx" in result


class TestOpenShiftRoute:
    """Тесты создания Route."""

    @patch("requests.post")
    def test_create_route(self, mock_post, openshift_tool_with_mocks):
        """Создание Route через REST API — mock requests.post 201."""
        mock_response = MagicMock()
        mock_response.status_code = 201
        mock_response.json.return_value = {
            "spec": {"host": "nginx-test-project.apps.example.com"}
        }
        mock_post.return_value = mock_response

        result = openshift_tool_with_mocks.execute(
            action="create_route",
            name="nginx",
        )

        assert "создан" in result


class TestOpenShiftScale:
    """Тесты масштабирования."""

    def test_scale(self, openshift_tool_with_mocks):
        """
        Масштабирование: read текущий Deployment, patch новое количество реплик.
        """
        tool = openshift_tool_with_mocks

        # Мокаем текущий Deployment с 2 репликами.
        mock_deployment = MagicMock()
        mock_deployment.spec.replicas = 2
        tool._apps_v1.read_namespaced_deployment.return_value = mock_deployment

        result = tool.execute(
            action="scale",
            name="nginx",
            target_replicas=5,
        )

        tool._apps_v1.read_namespaced_deployment.assert_called_once()
        tool._apps_v1.patch_namespaced_deployment.assert_called_once()
        assert "масштабирован" in result
        assert "5" in result


class TestOpenShiftPods:
    """Тесты получения списка подов."""

    def test_get_pods(self, openshift_tool_with_mocks):
        """
        Список подов — mock list_namespaced_pod с mock pod объектами.
        """
        tool = openshift_tool_with_mocks

        # Создаём мок пода.
        mock_pod = MagicMock()
        mock_pod.metadata.name = "nginx-abc123"
        mock_pod.status.phase = "Running"
        mock_pod.status.pod_ip = "10.128.0.5"
        mock_pod.spec.node_name = "node-1"
        mock_pod.status.container_statuses = [
            MagicMock(restart_count=0)
        ]

        mock_pod_list = MagicMock()
        mock_pod_list.items = [mock_pod]
        tool._core_v1.list_namespaced_pod.return_value = mock_pod_list

        result = tool.execute(
            action="get_pods",
            name="nginx",
        )

        assert "nginx-abc123" in result
        assert "Running" in result

    def test_get_pods_empty(self, openshift_tool_with_mocks):
        """Нет подов — сообщение 'Нет Pod'ов'."""
        tool = openshift_tool_with_mocks

        mock_pod_list = MagicMock()
        mock_pod_list.items = []
        tool._core_v1.list_namespaced_pod.return_value = mock_pod_list

        result = tool.execute(
            action="get_pods",
            name="nginx",
        )

        assert "Нет Pod" in result


class TestOpenShiftLogs:
    """Тесты получения логов."""

    def test_get_logs(self, openshift_tool_with_mocks):
        """Получение логов пода — mock read_namespaced_pod_log."""
        tool = openshift_tool_with_mocks

        tool._core_v1.read_namespaced_pod_log.return_value = (
            "2024-01-01 Starting nginx...\n"
            "2024-01-01 nginx is running\n"
        )

        result = tool.execute(
            action="get_logs",
            pod_name="nginx-abc123",
        )

        assert "nginx is running" in result


class TestOpenShiftStatus:
    """Тесты получения статуса Deployment."""

    def test_get_status(self, openshift_tool_with_mocks):
        """Получение статуса — mock read_namespaced_deployment."""
        tool = openshift_tool_with_mocks

        mock_deployment = MagicMock()
        mock_deployment.status.replicas = 3
        mock_deployment.status.ready_replicas = 3
        mock_deployment.status.updated_replicas = 3
        mock_deployment.status.available_replicas = 3
        mock_deployment.spec.strategy.type = "RollingUpdate"
        mock_deployment.spec.template.spec.containers = [
            MagicMock(image="nginx:1.25")
        ]
        tool._apps_v1.read_namespaced_deployment.return_value = mock_deployment

        result = tool.execute(
            action="get_status",
            name="nginx",
        )

        assert "nginx" in result
        assert "Ready: 3" in result


class TestOpenShiftDelete:
    """Тесты удаления ресурсов."""

    def test_delete(self, openshift_tool_with_mocks):
        """
        Удаление — mock delete_namespaced_deployment и delete_namespaced_service.
        """
        tool = openshift_tool_with_mocks

        result = tool.execute(
            action="delete",
            name="nginx",
        )

        tool._apps_v1.delete_namespaced_deployment.assert_called_once()
        tool._core_v1.delete_namespaced_service.assert_called_once()
        assert "удалён" in result


class TestOpenShiftConfigMap:
    """Тесты создания ConfigMap."""

    def test_create_configmap(self, openshift_tool_with_mocks):
        """Создание ConfigMap — mock create_namespaced_config_map."""
        tool = openshift_tool_with_mocks

        result = tool.execute(
            action="create_configmap",
            name="app-config",
            config_data={"DB_HOST": "postgres", "DB_PORT": "5432"},
        )

        tool._core_v1.create_namespaced_config_map.assert_called_once()
        assert "создан" in result


class TestOpenShiftDefaults:
    """Тесты значений по умолчанию."""

    def test_default_namespace(self, openshift_tool_with_mocks):
        """
        Проверяем, что при отсутствии namespace используется
        default_project из конфига — 'test-project'.
        """
        tool = openshift_tool_with_mocks

        mock_pod_list = MagicMock()
        mock_pod_list.items = []
        tool._core_v1.list_namespaced_pod.return_value = mock_pod_list

        result = tool.execute(
            action="get_pods",
            name="nginx",
            # namespace не указан — должен использоваться default
        )

        # Проверяем, что list_namespaced_pod вызван с namespace='test-project'.
        call_kwargs = tool._core_v1.list_namespaced_pod.call_args
        assert call_kwargs.kwargs.get("namespace") == "test-project" or \
            (call_kwargs.args and call_kwargs.args[0] == "test-project")
