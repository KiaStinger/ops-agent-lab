"""
Resource Optimizer — finds and eliminates waste in a Kubernetes cluster.

Scans for zombie resources (deployments with 0 replicas, services without endpoints,
failed jobs), detects orphaned pods, and recommends right-sized CPU/memory limits
based on real Prometheus usage data.
"""

from __future__ import annotations
import json
import os
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

import requests
from pydantic import BaseModel

from tools.base import BaseTool


class ResourceOptimizerAction(str, Enum):
    SCAN_ZOMBIES  = "scan_zombies"
    SCAN_ORPHANS  = "scan_orphans"
    KILL_ZOMBIE   = "kill_zombie"
    RIGHT_SIZE    = "right_size"
    APPLY_RIGHT_SIZE = "apply_right_size"


class OptimizerParameters(BaseModel):
    action: ResourceOptimizerAction
    namespace: str = "default"
    resource_kind: Optional[str] = None
    resource_name: Optional[str] = None
    dry_run: bool = True


class ResourceOptimizerTool(BaseTool):
    """
    Инструмент оптимизации ресурсов кластера.

    Находит и уничтожает zombie-ресурсы (deployments без реплик,
    services без endpoints, failed jobs), а также анализирует
    реальное потребление CPU/memory через Prometheus и предлагает
    right-sizing рекомендации.
    """

    name = "resource_optimizer"
    description = "Optimize cluster resources: scan_zombies (idle deployments/services/jobs), scan_orphans (stuck pods), kill_zombie, right_size (CPU/memory from Prometheus), apply_right_size."
    parameters_model = OptimizerParameters

    def __init__(self, config_k8s: dict, config_prometheus: dict):
        self.api_url = config_k8s.get("api_url", "https://localhost:6443")
        self._default_namespace = config_k8s.get("default_project", "default")
        self.verify_ssl = config_k8s.get("verify_ssl", False)
        token_env = config_k8s.get("token_env", "OPENSHIFT_TOKEN")
        self.token = os.environ.get(token_env, "")

        self.prometheus_url = config_prometheus.get("url", "http://localhost:9090")
        self.prometheus_timeout = config_prometheus.get("timeout", 30)

        self._core_v1 = None
        self._apps_v1 = None
        self._batch_v1 = None

    # ------------------------------------------------------------------ #
    #  Kubernetes client (lazy init)                                       #
    # ------------------------------------------------------------------ #

    def _init_client(self):
        if self._core_v1 is not None:
            return
        from tools._k8s_client import build_k8s_clients
        _, self._core_v1, self._apps_v1, self._batch_v1 = build_k8s_clients(
            self.token, self.api_url, self.verify_ssl
        )

    # ------------------------------------------------------------------ #
    #  Dispatch                                                            #
    # ------------------------------------------------------------------ #

    def execute(self, **kwargs) -> str:
        params = OptimizerParameters(**kwargs)
        ns = params.namespace or self._default_namespace

        if params.action == ResourceOptimizerAction.SCAN_ZOMBIES:
            return self._scan_zombies(params, ns)
        if params.action == ResourceOptimizerAction.SCAN_ORPHANS:
            return self._scan_orphans(params, ns)
        if params.action == ResourceOptimizerAction.KILL_ZOMBIE:
            return self._kill_zombie(params, ns)
        if params.action == ResourceOptimizerAction.RIGHT_SIZE:
            return self._right_size(params, ns)
        if params.action == ResourceOptimizerAction.APPLY_RIGHT_SIZE:
            return self._apply_right_size(params, ns)
        return f"Неизвестное действие: {params.action}"

    # ------------------------------------------------------------------ #
    #  scan_zombies                                                        #
    # ------------------------------------------------------------------ #

    def _scan_zombies(self, params: OptimizerParameters, namespace: str) -> str:
        self._init_client()
        zombies: list[dict] = []

        # Deployments с 0 готовыми репликами
        try:
            for d in self._apps_v1.list_namespaced_deployment(namespace).items:
                ready = d.status.ready_replicas or 0
                desired = d.spec.replicas or 0
                if desired == 0:
                    zombies.append(self._zombie(
                        "Deployment", d.metadata.name, namespace,
                        "0 реплик (scaled to zero)", d.metadata.creation_timestamp
                    ))
                elif ready == 0:
                    zombies.append(self._zombie(
                        "Deployment", d.metadata.name, namespace,
                        f"0/{desired} реплик готово", d.metadata.creation_timestamp
                    ))
        except Exception as e:
            zombies.append({"kind": "ERROR", "name": "deployments", "namespace": namespace,
                            "reason": str(e), "age": "N/A"})

        # Services без endpoints
        try:
            ep_map = {
                ep.metadata.name: ep
                for ep in self._core_v1.list_namespaced_endpoints(namespace).items
            }
            for svc in self._core_v1.list_namespaced_service(namespace).items:
                if svc.metadata.name == "kubernetes":
                    continue
                ep = ep_map.get(svc.metadata.name)
                if not ep or not ep.subsets:
                    zombies.append(self._zombie(
                        "Service", svc.metadata.name, namespace,
                        "нет active endpoints", svc.metadata.creation_timestamp
                    ))
        except Exception as e:
            zombies.append({"kind": "ERROR", "name": "services", "namespace": namespace,
                            "reason": str(e), "age": "N/A"})

        # Failed Jobs
        try:
            for job in self._batch_v1.list_namespaced_job(namespace).items:
                failed = job.status.failed or 0
                active = job.status.active or 0
                if failed > 0 and active == 0:
                    zombies.append(self._zombie(
                        "Job", job.metadata.name, namespace,
                        f"failed ({failed} попыток)", job.metadata.creation_timestamp
                    ))
        except Exception:
            pass  # BatchV1 может быть недоступен в ряде кластеров

        if not zombies:
            return "Zombie-ресурсы не найдены. Кластер чист."

        lines = [f"Найдено {len(zombies)} zombie-ресурс(ов):\n"]
        for z in zombies:
            lines.append(f"  [{z['kind']}] {z['name']} — {z['reason']} (возраст: {z['age']})")
        lines.append("\nДля удаления: action=kill_zombie, resource_kind=..., resource_name=..., dry_run=false")

        return "\n".join(lines) + f"\n\n__ZOMBIES_JSON__:{json.dumps(zombies)}"

    # ------------------------------------------------------------------ #
    #  scan_orphans                                                        #
    # ------------------------------------------------------------------ #

    def _scan_orphans(self, params: OptimizerParameters, namespace: str) -> str:
        self._init_client()
        orphans: list[dict] = []

        # Собираем имена живых ReplicaSet-ов
        try:
            rs_names = {
                rs.metadata.name
                for rs in self._apps_v1.list_namespaced_replica_set(namespace).items
            }
        except Exception:
            rs_names = set()

        try:
            for pod in self._core_v1.list_namespaced_pod(namespace).items:
                phase = pod.status.phase or "Unknown"
                owners = pod.metadata.owner_references or []

                # Случай 1: под застрял в Terminating > 5 мин
                if pod.metadata.deletion_timestamp:
                    dt_ts = pod.metadata.deletion_timestamp
                    now = datetime.now(timezone.utc)
                    if dt_ts.tzinfo is None:
                        dt_ts = dt_ts.replace(tzinfo=timezone.utc)
                    stuck_min = int((now - dt_ts).total_seconds() / 60)
                    if stuck_min >= 5:
                        orphans.append(self._zombie(
                            "OrphanPod", pod.metadata.name, namespace,
                            f"Застрял в Terminating {stuck_min} мин (возможно заблокирован finalizer)",
                            pod.metadata.creation_timestamp,
                        ))
                        continue

                # Случай 2: ReplicaSet-владелец удалён, под остался
                for owner in owners:
                    if owner.kind == "ReplicaSet" and owner.name not in rs_names:
                        orphans.append(self._zombie(
                            "OrphanPod", pod.metadata.name, namespace,
                            f"ReplicaSet-владелец '{owner.name}' удалён",
                            pod.metadata.creation_timestamp,
                        ))
                        break

                # Случай 3: работающий под без владельца (создан вручную)
                else:
                    if not owners and phase in ("Running", "Pending"):
                        orphans.append(self._zombie(
                            "OrphanPod", pod.metadata.name, namespace,
                            "Под без владельца — создан вручную, не управляется K8s",
                            pod.metadata.creation_timestamp,
                        ))
        except Exception as e:
            return f"Ошибка сканирования подов: {e}"

        if not orphans:
            return f"Подов-сирот не найдено в namespace '{namespace}'."

        lines = [f"Найдено {len(orphans)} под(а)-сирота(ы) в namespace '{namespace}':\n"]
        for o in orphans:
            lines.append(f"  [{o['name']}] — {o['reason']} (возраст: {o['age']})")
        lines.append(
            "\nПоды-сироты не перезапустятся при сбое и не участвуют в rolling update. "
            "Используй kill_zombie для удаления (resource_kind=OrphanPod)."
        )
        return "\n".join(lines) + f"\n\n__ZOMBIES_JSON__:{json.dumps(orphans)}"

    # ------------------------------------------------------------------ #
    #  kill_zombie                                                         #
    # ------------------------------------------------------------------ #

    def _kill_zombie(self, params: OptimizerParameters, namespace: str) -> str:
        if not params.resource_kind or not params.resource_name:
            return "Укажи resource_kind и resource_name для удаления."

        name = params.resource_name
        kind = params.resource_kind.lower()

        if params.dry_run:
            return (
                f"[DRY RUN] {params.resource_kind}/{name} в namespace '{namespace}' "
                f"будет удалён. Передай dry_run=false для реального удаления."
            )

        self._init_client()
        try:
            if kind == "deployment":
                self._apps_v1.delete_namespaced_deployment(name, namespace)
            elif kind == "service":
                self._core_v1.delete_namespaced_service(name, namespace)
            elif kind == "job":
                self._batch_v1.delete_namespaced_job(
                    name, namespace, propagation_policy="Background"
                )
            elif kind == "configmap":
                self._core_v1.delete_namespaced_config_map(name, namespace)
            elif kind in ("pod", "orphanpod"):
                self._core_v1.delete_namespaced_pod(
                    name, namespace, grace_period_seconds=0
                )
            else:
                return (
                    f"Неизвестный kind: {params.resource_kind}. "
                    "Поддерживаются: Deployment, Service, Job, ConfigMap, OrphanPod."
                )
            return f"{params.resource_kind} '{name}' удалён из namespace '{namespace}'."
        except Exception as e:
            return f"Ошибка при удалении {params.resource_kind}/{name}: {e}"

    # ------------------------------------------------------------------ #
    #  right_size                                                          #
    # ------------------------------------------------------------------ #

    def _right_size(self, params: OptimizerParameters, namespace: str) -> str:
        self._init_client()
        recommendations: list[dict] = []

        try:
            deployments = self._apps_v1.list_namespaced_deployment(namespace).items
        except Exception as e:
            return f"Не удалось получить список deployments: {e}"

        for d in deployments:
            dep_name = d.metadata.name
            containers = d.spec.template.spec.containers
            if not containers:
                continue
            c = containers[0]
            res = c.resources

            curr_cpu_req = self._parse_cpu(self._res_val(res, "requests", "cpu", "100m"))
            curr_cpu_lim = self._parse_cpu(self._res_val(res, "limits", "cpu", "200m"))
            curr_mem_req = self._parse_mem_mi(self._res_val(res, "requests", "memory", "128Mi"))
            curr_mem_lim = self._parse_mem_mi(self._res_val(res, "limits", "memory", "256Mi"))

            cpu_m = self._prom_cpu_m(
                f'rate(container_cpu_usage_seconds_total'
                f'{{namespace="{namespace}",pod=~"{dep_name}-.*"}}[24h])'
            )
            mem_mi = self._prom_mem_mi(
                f'avg_over_time(container_memory_working_set_bytes'
                f'{{namespace="{namespace}",pod=~"{dep_name}-.*"}}[24h])'
            )

            if cpu_m is None and mem_mi is None:
                continue

            rec: dict = {
                "deployment": dep_name,
                "current": {
                    "cpu_request": f"{curr_cpu_req}m",
                    "cpu_limit": f"{curr_cpu_lim}m",
                    "memory_request": f"{curr_mem_req}Mi",
                    "memory_limit": f"{curr_mem_lim}Mi",
                },
                "actual_avg": {
                    "cpu": f"{cpu_m:.0f}m" if cpu_m is not None else "N/A",
                    "memory": f"{mem_mi:.0f}Mi" if mem_mi is not None else "N/A",
                },
                "recommended": {},
            }

            if cpu_m is not None:
                r_req = max(10, int(cpu_m * 1.2))
                r_lim = max(20, int(cpu_m * 2.0))
                rec["recommended"]["cpu_request"] = f"{r_req}m"
                rec["recommended"]["cpu_limit"] = f"{r_lim}m"
                rec["cpu_savings_pct"] = round(
                    max(0.0, (1 - r_lim / curr_cpu_lim) * 100) if curr_cpu_lim else 0, 1
                )

            if mem_mi is not None:
                r_req = max(16, int(mem_mi * 1.2))
                r_lim = max(32, int(mem_mi * 2.0))
                rec["recommended"]["memory_request"] = f"{r_req}Mi"
                rec["recommended"]["memory_limit"] = f"{r_lim}Mi"
                rec["mem_savings_pct"] = round(
                    max(0.0, (1 - r_lim / curr_mem_lim) * 100) if curr_mem_lim else 0, 1
                )

            recommendations.append(rec)

        if not recommendations:
            return (
                "Нет данных для right-sizing "
                "(Prometheus недоступен или нет метрик по deployments)."
            )

        lines = [f"Right-sizing анализ ({len(recommendations)} deployment(s)):\n"]
        for r in recommendations:
            dep = r["deployment"]
            curr = r["current"]
            rec = r["recommended"]
            actual = r["actual_avg"]
            lines.append(f"  [{dep}]")
            lines.append(
                f"    CPU:    request/limit {curr['cpu_request']}/{curr['cpu_limit']}"
                f"  →  реальный avg {actual['cpu']}"
                f"  →  рекомендован {rec.get('cpu_request','N/A')}/{rec.get('cpu_limit','N/A')}"
                + (f"  (экономия {r['cpu_savings_pct']}%)" if "cpu_savings_pct" in r else "")
            )
            lines.append(
                f"    Memory: request/limit {curr['memory_request']}/{curr['memory_limit']}"
                f"  →  реальный avg {actual['memory']}"
                f"  →  рекомендован {rec.get('memory_request','N/A')}/{rec.get('memory_limit','N/A')}"
                + (f"  (экономия {r['mem_savings_pct']}%)" if "mem_savings_pct" in r else "")
            )
            lines.append("")

        return "\n".join(lines) + f"\n__RIGHTSIZING_JSON__:{json.dumps(recommendations)}"

    # ------------------------------------------------------------------ #
    #  apply_right_size                                                    #
    # ------------------------------------------------------------------ #

    def _apply_right_size(self, params: OptimizerParameters, namespace: str) -> str:
        if not params.resource_name:
            return "Укажи resource_name (имя deployment) для применения right-sizing."
        if params.dry_run:
            return (
                f"[DRY RUN] Right-sizing для '{params.resource_name}' будет применён. "
                "Передай dry_run=false для реального применения."
            )

        self._init_client()
        name = params.resource_name
        try:
            d = self._apps_v1.read_namespaced_deployment(name, namespace)
            c = d.spec.template.spec.containers[0]
            res = c.resources

            cpu_m = self._prom_cpu_m(
                f'rate(container_cpu_usage_seconds_total'
                f'{{namespace="{namespace}",pod=~"{name}-.*"}}[24h])'
            )
            mem_mi = self._prom_mem_mi(
                f'avg_over_time(container_memory_working_set_bytes'
                f'{{namespace="{namespace}",pod=~"{name}-.*"}}[24h])'
            )

            if cpu_m is None and mem_mi is None:
                return "Нет данных Prometheus для этого deployment."

            from kubernetes import client as k8s_client

            if res is None:
                res = k8s_client.V1ResourceRequirements()
            if res.requests is None:
                res.requests = {}
            if res.limits is None:
                res.limits = {}

            if cpu_m is not None:
                res.requests["cpu"] = f"{max(10, int(cpu_m * 1.2))}m"
                res.limits["cpu"] = f"{max(20, int(cpu_m * 2.0))}m"
            if mem_mi is not None:
                res.requests["memory"] = f"{max(16, int(mem_mi * 1.2))}Mi"
                res.limits["memory"] = f"{max(32, int(mem_mi * 2.0))}Mi"

            c.resources = res
            self._apps_v1.patch_namespaced_deployment(name, namespace, d)
            return (
                f"Right-sizing применён к deployment '{name}' в namespace '{namespace}'.\n"
                f"CPU: request={res.requests.get('cpu')} limit={res.limits.get('cpu')}\n"
                f"Memory: request={res.requests.get('memory')} limit={res.limits.get('memory')}"
            )
        except Exception as e:
            return f"Ошибка при применении right-sizing к '{name}': {e}"

    # ------------------------------------------------------------------ #
    #  Prometheus helpers                                                  #
    # ------------------------------------------------------------------ #

    def _prom_query(self, query: str) -> Optional[float]:
        try:
            resp = requests.get(
                f"{self.prometheus_url}/api/v1/query",
                params={"query": query},
                timeout=self.prometheus_timeout,
            )
            data = resp.json()
            if data.get("status") == "success":
                results = data["data"].get("result", [])
                if results:
                    vals = [float(r["value"][1]) for r in results]
                    return sum(vals) / len(vals)
        except Exception:
            pass
        return None

    def _prom_cpu_m(self, query: str) -> Optional[float]:
        raw = self._prom_query(query)
        return raw * 1000 if raw is not None else None  # cores → millicores

    def _prom_mem_mi(self, query: str) -> Optional[float]:
        raw = self._prom_query(query)
        return raw / 1024 / 1024 if raw is not None else None  # bytes → MiB

    # ------------------------------------------------------------------ #
    #  Resource parsing helpers                                            #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _res_val(res, kind: str, field: str, default: str) -> str:
        try:
            bucket = getattr(res, kind, None) if res else None
            if bucket is None:
                return default
            val = bucket.get(field) if isinstance(bucket, dict) else getattr(bucket, field, None)
            return str(val) if val else default
        except Exception:
            return default

    @staticmethod
    def _parse_cpu(value: str) -> int:
        try:
            if value.endswith("m"):
                return int(value[:-1])
            return int(float(value) * 1000)
        except Exception:
            return 100

    @staticmethod
    def _parse_mem_mi(value: str) -> int:
        try:
            if value.endswith("Mi"):
                return int(value[:-2])
            if value.endswith("Gi"):
                return int(float(value[:-2]) * 1024)
            if value.endswith("Ki"):
                return max(1, int(float(value[:-2]) // 1024))
            return int(int(value) / 1024 / 1024)
        except Exception:
            return 128

    # ------------------------------------------------------------------ #
    #  Misc helpers                                                        #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _zombie(kind: str, name: str, namespace: str, reason: str, ts) -> dict:
        age = "N/A"
        if ts:
            now = datetime.now(timezone.utc)
            created = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
            delta = now - created
            days, hours = delta.days, delta.seconds // 3600
            age = f"{days}d {hours}h" if days > 0 else f"{hours}h"
        return {"kind": kind, "name": name, "namespace": namespace,
                "reason": reason, "age": age, "killed": False}
