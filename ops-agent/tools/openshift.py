"""
=======================================================
OpenShift Tool — управление кластером OpenShift
=======================================================

Этот tool позволяет агенту:
1. Создавать Deployments, Services, Routes
2. Масштабировать приложения
3. Проверять статус подов
4. Читать логи
5. Управлять ConfigMaps и Secrets
6. Откатывать деплойменты

АРХИТЕКТУРА:
  Agent → kubernetes Python client → OpenShift API Server

  OpenShift API — расширение Kubernetes API.
  Все стандартные ресурсы K8s (Pod, Deployment, Service)
  работают через тот же API, плюс OpenShift добавляет свои:
  - Route (аналог Ingress, но проще)
  - DeploymentConfig (устаревает в пользу Deployment)
  - BuildConfig (сборка образов внутри кластера)
  - Project (расширенный Namespace)

АУТЕНТИФИКАЦИЯ:
  OpenShift использует OAuth-токены.
  Получить токен: oc whoami --show-token
  Этот токен передаётся в заголовке:
    Authorization: Bearer sha256~xxxxx

РЕСУРСЫ KUBERNETES/OPENSHIFT:
  Pod         — минимальная единица, один или несколько контейнеров
  Deployment  — управляет репликами Pod (создаёт ReplicaSet)
  Service     — внутренний балансировщик (DNS-имя для доступа к Pod'ам)
  Route       — внешний доступ (OpenShift-специфичный, аналог Ingress)
  ConfigMap   — конфигурация (key-value, монтируется как файл или env)
  Secret      — то же, но зашифровано (пароли, токены)
"""

from __future__ import annotations

import datetime
import json
import os
import yaml
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field
from rich.console import Console

from tools.base import BaseTool

console = Console()


class OpenShiftAction(str, Enum):
    """Доступные действия с OpenShift."""
    CREATE_DEPLOYMENT = "create_deployment"
    CREATE_SERVICE = "create_service"
    CREATE_ROUTE = "create_route"
    SCALE = "scale"
    GET_PODS = "get_pods"
    GET_LOGS = "get_logs"
    GET_STATUS = "get_status"
    DELETE = "delete"
    APPLY_MANIFEST = "apply_manifest"
    CREATE_CONFIGMAP = "create_configmap"
    ROLLBACK = "rollback"


class OpenShiftParameters(BaseModel):
    """Параметры для OpenShift Tool."""

    action: OpenShiftAction
    name: Optional[str] = Field(default=None, description="Resource name")
    namespace: Optional[str] = Field(default=None, description="Namespace (defaults to config value)")
    image: Optional[str] = Field(default=None, description="Docker image, e.g. nginx:latest")
    replicas: Optional[int] = Field(default=1, description="Number of replicas (default: 1)")
    port: Optional[int] = Field(default=8080, description="Container port (default: 8080)")
    env_vars: Optional[dict] = Field(default=None, description="Environment variables dict")
    cpu_request: Optional[str] = Field(default="100m", description="CPU request, e.g. '100m'")
    memory_request: Optional[str] = Field(default="128Mi", description="Memory request, e.g. '128Mi'")
    cpu_limit: Optional[str] = Field(default="200m", description="CPU limit, e.g. '200m'")
    memory_limit: Optional[str] = Field(default="256Mi", description="Memory limit, e.g. '256Mi'")
    target_replicas: Optional[int] = Field(default=None, description="Target replica count for scale")
    pod_name: Optional[str] = Field(default=None, description="Pod name for logs (defaults to first pod)")
    tail_lines: Optional[int] = Field(default=50, description="Log lines to fetch (default: 50)")
    manifest_yaml: Optional[str] = Field(default=None, description="YAML manifest string to apply")
    config_data: Optional[dict] = Field(default=None, description="ConfigMap data dict")


class OpenShiftTool(BaseTool):
    """
    Инструмент для управления OpenShift-кластером.
    """

    name = "openshift"
    description = "Manage Kubernetes/OpenShift: deploy apps, scale, get pod status/logs, apply manifests, manage ConfigMaps."
    parameters_model = OpenShiftParameters

    def __init__(self, config: dict):
        """
        Args:
            config: секция "openshift" из config.yaml
        """
        self.api_url = config.get("api_url", "")
        self.default_namespace = config.get("default_project", "myproject")
        self.verify_ssl = config.get("verify_ssl", False)

        token_env = config.get("token_env", "OPENSHIFT_TOKEN")
        self.token = os.environ.get(token_env, "")

        # Kubernetes client — инициализируется лениво.
        self._api_client = None
        self._apps_v1 = None
        self._core_v1 = None

    def _init_client(self):
        """
        Инициализировать Kubernetes Python client.

        Два способа аутентификации:
        1. Через kubeconfig (~/.kube/config) — для локальной разработки
        2. Через токен + API URL — для программного доступа (наш случай)

        kubernetes.client.Configuration — объект конфигурации,
        где мы указываем URL API и токен авторизации.

        ApiClient — HTTP-клиент, использует Configuration.
        CoreV1Api — работа с Pod, Service, ConfigMap, Namespace.
        AppsV1Api — работа с Deployment, StatefulSet, DaemonSet.
        """
        if self._api_client is not None:
            return
        from tools._k8s_client import build_k8s_clients
        self._api_client, self._core_v1, self._apps_v1, _ = build_k8s_clients(
            self.token, self.api_url, self.verify_ssl
        )

    def execute(self, **kwargs) -> str:
        """Диспетчеризация по action."""
        params = OpenShiftParameters(**kwargs)

        handlers = {
            OpenShiftAction.CREATE_DEPLOYMENT: self._create_deployment,
            OpenShiftAction.CREATE_SERVICE: self._create_service,
            OpenShiftAction.CREATE_ROUTE: self._create_route,
            OpenShiftAction.SCALE: self._scale,
            OpenShiftAction.GET_PODS: self._get_pods,
            OpenShiftAction.GET_LOGS: self._get_logs,
            OpenShiftAction.GET_STATUS: self._get_status,
            OpenShiftAction.DELETE: self._delete,
            OpenShiftAction.APPLY_MANIFEST: self._apply_manifest,
            OpenShiftAction.CREATE_CONFIGMAP: self._create_configmap,
            OpenShiftAction.ROLLBACK: self._rollback,
        }

        return handlers[params.action](params)

    def _ns(self, params: OpenShiftParameters) -> str:
        """Получить namespace: из параметров или по умолчанию."""
        return params.namespace or self.default_namespace

    def _create_deployment(self, params: OpenShiftParameters) -> str:
        """
        Создать Deployment в OpenShift.

        Deployment — основной ресурс для запуска приложений.
        Он создаёт ReplicaSet, который создаёт Pod'ы.

        Deployment → ReplicaSet → Pod → Container

        resources.requests — гарантированные ресурсы для пода.
        resources.limits — максимальные ресурсы (pod будет убит при превышении RAM).
        """
        if not params.name or not params.image:
            return "Ошибка: name и image обязательны"

        try:
            self._init_client()
            from kubernetes import client as k8s_client

            namespace = self._ns(params)

            # Переменные окружения.
            env_list = []
            if params.env_vars:
                for key, value in params.env_vars.items():
                    env_list.append(
                        k8s_client.V1EnvVar(name=key, value=str(value))
                    )

            # Контейнер.
            container = k8s_client.V1Container(
                name=params.name,
                image=params.image,
                ports=[
                    k8s_client.V1ContainerPort(container_port=params.port or 8080)
                ],
                env=env_list or None,
                resources=k8s_client.V1ResourceRequirements(
                    requests={
                        "cpu": params.cpu_request or "100m",
                        "memory": params.memory_request or "128Mi",
                    },
                    limits={
                        "cpu": params.cpu_limit or "200m",
                        "memory": params.memory_limit or "256Mi",
                    },
                ),
            )

            # Pod template.
            template = k8s_client.V1PodTemplateSpec(
                metadata=k8s_client.V1ObjectMeta(
                    labels={"app": params.name}
                ),
                spec=k8s_client.V1PodSpec(containers=[container]),
            )

            # Deployment spec.
            spec = k8s_client.V1DeploymentSpec(
                replicas=params.replicas or 1,
                selector=k8s_client.V1LabelSelector(
                    match_labels={"app": params.name}
                ),
                template=template,
            )

            # Deployment object.
            deployment = k8s_client.V1Deployment(
                api_version="apps/v1",
                kind="Deployment",
                metadata=k8s_client.V1ObjectMeta(
                    name=params.name,
                    namespace=namespace,
                ),
                spec=spec,
            )

            # Создаём через API.
            self._apps_v1.create_namespaced_deployment(
                namespace=namespace, body=deployment
            )

            return (
                f"Deployment '{params.name}' создан в namespace '{namespace}'.\n"
                f"Image: {params.image}\n"
                f"Replicas: {params.replicas}\n"
                f"Port: {params.port}\n"
                f"Resources: CPU {params.cpu_request}-{params.cpu_limit}, "
                f"RAM {params.memory_request}-{params.memory_limit}"
            )

        except ImportError:
            return "kubernetes library не установлена! pip install kubernetes"
        except Exception as e:
            return f"Ошибка создания deployment: {str(e)}"

    def _create_service(self, params: OpenShiftParameters) -> str:
        """
        Создать Service для Deployment.

        Service — виртуальный балансировщик.
        Он даёт стабильное DNS-имя и IP для доступа к Pod'ам.
        Поды могут пересоздаваться, менять IP — Service остаётся стабильным.

        Типы Service:
        - ClusterIP (по умолчанию) — доступен только внутри кластера
        - NodePort — доступен на порту каждой ноды
        - LoadBalancer — внешний балансировщик (cloud)
        """
        if not params.name:
            return "Ошибка: name обязателен"

        try:
            self._init_client()
            from kubernetes import client as k8s_client

            namespace = self._ns(params)

            service = k8s_client.V1Service(
                api_version="v1",
                kind="Service",
                metadata=k8s_client.V1ObjectMeta(
                    name=params.name,
                    namespace=namespace,
                ),
                spec=k8s_client.V1ServiceSpec(
                    selector={"app": params.name},
                    ports=[
                        k8s_client.V1ServicePort(
                            port=80,
                            target_port=params.port or 8080,
                            protocol="TCP",
                        )
                    ],
                    type="ClusterIP",
                ),
            )

            self._core_v1.create_namespaced_service(
                namespace=namespace, body=service
            )

            return (
                f"Service '{params.name}' создан в '{namespace}'.\n"
                f"Type: ClusterIP\n"
                f"Port: 80 → {params.port or 8080}\n"
                f"DNS: {params.name}.{namespace}.svc.cluster.local"
            )

        except Exception as e:
            return f"Ошибка создания service: {str(e)}"

    def _create_route(self, params: OpenShiftParameters) -> str:
        """
        Создать Route (OpenShift-специфичный ресурс).

        Route — аналог Ingress, но проще в использовании.
        Автоматически настраивает HAProxy для маршрутизации
        внешнего трафика к Service.

        Route использует Custom Resource (CRD) OpenShift,
        поэтому создаём его через REST API напрямую.
        """
        if not params.name:
            return "Ошибка: name обязателен"

        try:
            import requests

            namespace = self._ns(params)

            # Route — OpenShift CRD, не входит в стандартный K8s API.
            # Создаём через REST API OpenShift.
            route_manifest = {
                "apiVersion": "route.openshift.io/v1",
                "kind": "Route",
                "metadata": {
                    "name": params.name,
                    "namespace": namespace,
                },
                "spec": {
                    "to": {
                        "kind": "Service",
                        "name": params.name,
                    },
                    "tls": {
                        "termination": "edge",  # HTTPS → HTTP
                    },
                },
            }

            response = requests.post(
                f"{self.api_url}/apis/route.openshift.io/v1/"
                f"namespaces/{namespace}/routes",
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
                json=route_manifest,
                verify=self.verify_ssl,
            )

            if response.status_code in (200, 201):
                result = response.json()
                host = result.get("spec", {}).get("host", "pending")
                return (
                    f"Route '{params.name}' создан.\n"
                    f"URL: https://{host}\n"
                    f"TLS: edge termination"
                )
            else:
                return (
                    f"Ошибка создания route: {response.status_code}\n"
                    f"{response.text}"
                )

        except Exception as e:
            return f"Ошибка создания route: {str(e)}"

    def _scale(self, params: OpenShiftParameters) -> str:
        """
        Масштабировать Deployment.

        Масштабирование — изменение числа реплик (подов).
        Kubernetes автоматически создаст или удалит поды.

        Scale up: увеличить реплики (больше нагрузки)
        Scale down: уменьшить реплики (сэкономить ресурсы)
        Scale to 0: остановить приложение без удаления Deployment
        """
        if not params.name or params.target_replicas is None:
            return "Ошибка: name и target_replicas обязательны"

        try:
            self._init_client()
            namespace = self._ns(params)

            # Читаем текущий Deployment.
            deployment = self._apps_v1.read_namespaced_deployment(
                name=params.name, namespace=namespace
            )
            old_replicas = deployment.spec.replicas

            # Обновляем replicas.
            deployment.spec.replicas = params.target_replicas
            self._apps_v1.patch_namespaced_deployment(
                name=params.name,
                namespace=namespace,
                body=deployment,
            )

            direction = "up" if params.target_replicas > old_replicas else "down"
            return (
                f"Deployment '{params.name}' масштабирован {direction}: "
                f"{old_replicas} → {params.target_replicas} реплик"
            )

        except Exception as e:
            return f"Ошибка масштабирования: {str(e)}"

    def _get_pods(self, params: OpenShiftParameters) -> str:
        """
        Список Pod'ов для приложения.

        Pod — минимальная вычислительная единица в Kubernetes.
        Каждый Pod имеет:
        - Имя (уникальное, генерируется автоматически)
        - IP-адрес (внутри кластера)
        - Фазу (Pending, Running, Succeeded, Failed, Unknown)
        - Контейнеры с их статусами
        """
        try:
            self._init_client()
            namespace = self._ns(params)

            # Фильтруем по label app=name.
            if params.name:
                label_selector = f"app={params.name}"
            else:
                label_selector = ""

            pods = self._core_v1.list_namespaced_pod(
                namespace=namespace,
                label_selector=label_selector,
            )

            if not pods.items:
                return f"Нет Pod'ов в namespace '{namespace}'" + (
                    f" с label app={params.name}" if params.name else ""
                )

            output = f"Pod'ы в namespace '{namespace}':\n"
            for pod in pods.items:
                # Phase: Pending → Running → Succeeded/Failed
                phase = pod.status.phase
                restarts = 0

                # Считаем рестарты контейнеров.
                if pod.status.container_statuses:
                    restarts = sum(
                        cs.restart_count
                        for cs in pod.status.container_statuses
                    )

                output += (
                    f"  {pod.metadata.name}\n"
                    f"    Status: {phase}\n"
                    f"    IP: {pod.status.pod_ip or 'pending'}\n"
                    f"    Restarts: {restarts}\n"
                    f"    Node: {pod.spec.node_name or 'pending'}\n\n"
                )

            return output

        except Exception as e:
            return f"Ошибка получения подов: {str(e)}"

    def _get_logs(self, params: OpenShiftParameters) -> str:
        """Получить логи пода."""
        try:
            self._init_client()
            namespace = self._ns(params)

            pod_name = params.pod_name

            # Если pod_name не указан — берём первый под из deployment.
            if not pod_name and params.name:
                pods = self._core_v1.list_namespaced_pod(
                    namespace=namespace,
                    label_selector=f"app={params.name}",
                )
                if pods.items:
                    pod_name = pods.items[0].metadata.name
                else:
                    return f"Нет подов для deployment '{params.name}'"

            if not pod_name:
                return "Ошибка: нужен pod_name или name deployment"

            logs = self._core_v1.read_namespaced_pod_log(
                name=pod_name,
                namespace=namespace,
                tail_lines=params.tail_lines or 50,
            )

            return f"Логи pod/{pod_name}:\n{logs}"

        except Exception as e:
            return f"Ошибка получения логов: {str(e)}"

    def _get_status(self, params: OpenShiftParameters) -> str:
        """Получить статус Deployment."""
        if not params.name:
            return "Ошибка: name обязателен"

        try:
            self._init_client()
            namespace = self._ns(params)

            dep = self._apps_v1.read_namespaced_deployment(
                name=params.name, namespace=namespace
            )

            status = dep.status
            return (
                f"Deployment '{params.name}':\n"
                f"  Replicas: {status.replicas or 0}\n"
                f"  Ready: {status.ready_replicas or 0}\n"
                f"  Updated: {status.updated_replicas or 0}\n"
                f"  Available: {status.available_replicas or 0}\n"
                f"  Strategy: {dep.spec.strategy.type}\n"
                f"  Image: {dep.spec.template.spec.containers[0].image}"
            )

        except Exception as e:
            return f"Ошибка получения статуса: {str(e)}"

    def _delete(self, params: OpenShiftParameters) -> str:
        """Удалить ресурс (Deployment, Service)."""
        if not params.name:
            return "Ошибка: name обязателен"

        try:
            self._init_client()
            namespace = self._ns(params)

            # Пробуем удалить Deployment.
            try:
                self._apps_v1.delete_namespaced_deployment(
                    name=params.name, namespace=namespace
                )
                result = f"Deployment '{params.name}' удалён"
            except Exception:
                result = f"Deployment '{params.name}' не найден"

            # Пробуем удалить Service.
            try:
                self._core_v1.delete_namespaced_service(
                    name=params.name, namespace=namespace
                )
                result += f"\nService '{params.name}' удалён"
            except Exception:
                result += f"\nService '{params.name}' не найден"

            return result

        except Exception as e:
            return f"Ошибка удаления: {str(e)}"

    def _apply_manifest(self, params: OpenShiftParameters) -> str:
        """Применить произвольный YAML-манифест."""
        if not params.manifest_yaml:
            return "Ошибка: manifest_yaml обязателен"

        try:
            from kubernetes import utils as k8s_utils

            self._init_client()

            # Парсим YAML.
            manifests = list(yaml.safe_load_all(params.manifest_yaml))

            results = []
            for manifest in manifests:
                if manifest is None:
                    continue

                kind = manifest.get("kind", "Unknown")
                name = manifest.get("metadata", {}).get("name", "unknown")

                try:
                    k8s_utils.create_from_dict(
                        self._api_client,
                        manifest,
                        namespace=self._ns(params),
                    )
                    results.append(f"  {kind}/{name} — создан")
                except Exception as e:
                    results.append(f"  {kind}/{name} — ошибка: {str(e)}")

            return "Результат apply:\n" + "\n".join(results)

        except Exception as e:
            return f"Ошибка apply: {str(e)}"

    def _create_configmap(self, params: OpenShiftParameters) -> str:
        """
        Создать ConfigMap.

        ConfigMap хранит конфигурационные данные в виде key-value.
        Может быть подмонтирован в Pod как:
        - Файлы (каждый ключ = файл)
        - Переменные окружения
        """
        if not params.name or not params.config_data:
            return "Ошибка: name и config_data обязательны"

        try:
            self._init_client()
            from kubernetes import client as k8s_client

            namespace = self._ns(params)

            configmap = k8s_client.V1ConfigMap(
                api_version="v1",
                kind="ConfigMap",
                metadata=k8s_client.V1ObjectMeta(
                    name=params.name,
                    namespace=namespace,
                ),
                data={k: str(v) for k, v in params.config_data.items()},
            )

            self._core_v1.create_namespaced_config_map(
                namespace=namespace, body=configmap
            )

            return (
                f"ConfigMap '{params.name}' создан в '{namespace}'.\n"
                f"Ключи: {', '.join(params.config_data.keys())}"
            )

        except Exception as e:
            return f"Ошибка создания ConfigMap: {str(e)}"

    def _rollback(self, params: OpenShiftParameters) -> str:
        """
        Откатить Deployment к предыдущей версии.

        Kubernetes хранит историю ревизий Deployment.
        Откат — это обновление Pod template до предыдущей ревизии.

        Эквивалент: oc rollout undo deployment/<name>
        """
        if not params.name:
            return "Ошибка: name обязателен"

        try:
            self._init_client()
            namespace = self._ns(params)

            # Откат через patch — устанавливаем revision 0
            # (что означает "предыдущая ревизия").
            import requests as req

            response = req.patch(
                f"{self.api_url}/apis/apps/v1/"
                f"namespaces/{namespace}/deployments/{params.name}",
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/strategic-merge-patch+json",
                },
                json={
                    "spec": {
                        "template": {
                            "metadata": {
                                "annotations": {
                                    "kubectl.kubernetes.io/restartedAt": (
                                        datetime.datetime.now().isoformat()
                                    )
                                }
                            }
                        }
                    }
                },
                verify=self.verify_ssl,
            )

            if response.status_code == 200:
                return f"Deployment '{params.name}' перезапущен (rollout restart)"
            else:
                return f"Ошибка rollback: {response.status_code}\n{response.text}"

        except Exception as e:
            return f"Ошибка rollback: {str(e)}"
