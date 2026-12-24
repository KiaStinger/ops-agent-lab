"""
Incident Correlator — cross-correlates events across K8s, Prometheus, and Jenkins.

Detects OOMKilled and CrashLoopBackOff pods, correlates timing with metric anomalies
and recent deployments, generates runbooks, and analyses memory leak vs burst patterns.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone, timedelta
from enum import Enum
from typing import Optional

import requests
from pydantic import BaseModel

from tools.base import BaseTool


class IncidentAction(str, Enum):
    DETECT           = "detect"
    CORRELATE        = "correlate"
    GENERATE_RUNBOOK = "generate_runbook"
    ANALYZE_OOM      = "analyze_oom"


class IncidentParameters(BaseModel):
    action: IncidentAction
    namespace: str = "default"
    resource_name: Optional[str] = None
    lookback_minutes: int = 60


class IncidentCorrelatorTool(BaseTool):
    name = "incident_correlator"
    description = "Correlate incidents across K8s events, Prometheus, and Jenkins: detect (OOMKilled/CrashLoop), correlate (pod analysis), generate_runbook, analyze_oom."
    parameters_model = IncidentParameters

    def __init__(self, config_k8s: dict, config_prometheus: dict, config_jenkins: dict):
        token_env = config_k8s.get("token_env", "OPENSHIFT_TOKEN")
        self.token = os.environ.get(token_env, "")
        self.api_url = config_k8s.get("api_url", "")
        self.verify_ssl = config_k8s.get("verify_ssl", False)

        self.prometheus_url = config_prometheus.get("url", "http://localhost:9090")
        self.prometheus_timeout = config_prometheus.get("timeout", 10)

        self.jenkins_url = config_jenkins.get("url", "")
        self.jenkins_user = config_jenkins.get("username", "")
        jenkins_token_env = config_jenkins.get("token_env", "JENKINS_TOKEN")
        self.jenkins_token = os.environ.get(jenkins_token_env, "")

        self._core_v1 = None
        self._apps_v1 = None

    # ------------------------------------------------------------------ #

    def _init_client(self):
        if self._core_v1 is not None:
            return
        from tools._k8s_client import build_k8s_clients
        _, self._core_v1, self._apps_v1, _ = build_k8s_clients(
            self.token, self.api_url, self.verify_ssl
        )

    def execute(self, **kwargs) -> str:
        params = IncidentParameters(**kwargs)
        if params.action == IncidentAction.DETECT:
            return self._detect(params)
        if params.action == IncidentAction.CORRELATE:
            return self._correlate(params)
        if params.action == IncidentAction.GENERATE_RUNBOOK:
            return self._generate_runbook(params)
        if params.action == IncidentAction.ANALYZE_OOM:
            return self._analyze_oom(params)
        return f"Неизвестное действие: {params.action}"

    # ------------------------------------------------------------------ #
    #  detect                                                              #
    # ------------------------------------------------------------------ #

    def _detect(self, params: IncidentParameters) -> str:
        self._init_client()
        ns = params.namespace
        incidents: list[dict] = []

        # 1. Pods: OOMKilled / CrashLoopBackOff
        try:
            pods = self._core_v1.list_namespaced_pod(ns).items
            for pod in pods:
                for cs in (pod.status.container_statuses or []):
                    # OOMKilled in last terminated state
                    term = None
                    if cs.last_state and cs.last_state.terminated:
                        term = cs.last_state.terminated
                    if term and term.reason == "OOMKilled":
                        finished = term.finished_at
                        incidents.append({
                            "type": "OOMKilled",
                            "severity": "critical",
                            "namespace": ns,
                            "pod": pod.metadata.name,
                            "container": cs.name,
                            "restarts": cs.restart_count or 0,
                            "timestamp": finished.isoformat() if finished else None,
                            "message": (
                                f"Container '{cs.name}' убит Out-of-Memory. "
                                f"Рестартов: {cs.restart_count}. "
                                "Увеличь memory limit или исправь утечку памяти."
                            ),
                        })

                    # CrashLoopBackOff
                    if cs.state and cs.state.waiting:
                        if cs.state.waiting.reason == "CrashLoopBackOff":
                            incidents.append({
                                "type": "CrashLoopBackOff",
                                "severity": "critical",
                                "namespace": ns,
                                "pod": pod.metadata.name,
                                "container": cs.name,
                                "restarts": cs.restart_count or 0,
                                "timestamp": None,
                                "message": (
                                    f"Container '{cs.name}' в CrashLoopBackOff. "
                                    f"Рестартов: {cs.restart_count}."
                                ),
                            })
        except Exception as e:
            incidents.append({
                "type": "ERROR", "severity": "warning",
                "namespace": ns, "pod": "–", "container": "–",
                "restarts": 0, "timestamp": None, "message": str(e),
            })

        # 2. Warning Events
        try:
            lookback = datetime.now(timezone.utc) - timedelta(minutes=params.lookback_minutes)
            for ev in self._core_v1.list_namespaced_event(ns).items:
                if ev.type != "Warning":
                    continue
                ev_time = ev.last_timestamp or ev.event_time
                if ev_time:
                    ts = ev_time if ev_time.tzinfo else ev_time.replace(tzinfo=timezone.utc)
                    if ts < lookback:
                        continue
                incidents.append({
                    "type": f"Event:{ev.reason or 'Unknown'}",
                    "severity": "warning",
                    "namespace": ns,
                    "pod": ev.involved_object.name or "–",
                    "container": None,
                    "restarts": ev.count or 1,
                    "timestamp": ev_time.isoformat() if ev_time else None,
                    "message": (ev.message or "")[:200],
                })
        except Exception as e:
            incidents.append({
                "type": "ERROR", "severity": "warning", "namespace": ns,
                "pod": "–", "container": None, "restarts": 0,
                "timestamp": None, "message": f"Ошибка чтения events: {e}",
            })

        if not incidents:
            return (
                f"Инцидентов не найдено в namespace '{ns}' "
                f"за последние {params.lookback_minutes} мин. Всё здорово."
            )

        oom   = [i for i in incidents if i["type"] == "OOMKilled"]
        crash = [i for i in incidents if i["type"] == "CrashLoopBackOff"]
        evts  = [i for i in incidents if i["type"].startswith("Event:")]

        lines = [f"Найдено {len(incidents)} инцидент(ов) в namespace '{ns}':\n"]
        if oom:
            lines.append(f"  🔴 OOMKilled ({len(oom)}):")
            for i in oom:
                lines.append(f"     [{i['pod']}] {i['container']} — рестартов: {i['restarts']}")
        if crash:
            lines.append(f"  🔴 CrashLoopBackOff ({len(crash)}):")
            for i in crash:
                lines.append(f"     [{i['pod']}] {i['container']} — рестартов: {i['restarts']}")
        if evts:
            lines.append(f"  ⚠️  K8s Warning Events ({len(evts)}):")
            for i in evts[:5]:
                lines.append(f"     [{i['pod']}] {i['type']}: {i['message'][:80]}")
        lines.append("\nДля деталей: action=correlate, resource_name=<pod_name>")

        return "\n".join(lines) + f"\n\n__INCIDENT_JSON__:{json.dumps(incidents)}"

    # ------------------------------------------------------------------ #
    #  correlate                                                           #
    # ------------------------------------------------------------------ #

    def _correlate(self, params: IncidentParameters) -> str:
        if not params.resource_name:
            return "Укажи resource_name (имя пода) для корреляции."
        self._init_client()
        name = params.resource_name
        ns   = params.namespace

        corr: dict = {
            "resource": name, "namespace": ns,
            "k8s_events": [], "prometheus": {}, "jenkins": [],
        }

        # K8s Events
        try:
            for ev in self._core_v1.list_namespaced_event(ns).items:
                if name not in (ev.involved_object.name or ""):
                    continue
                corr["k8s_events"].append({
                    "reason": ev.reason,
                    "message": (ev.message or "")[:200],
                    "count": ev.count or 1,
                    "type": ev.type,
                    "time": ev.last_timestamp.isoformat() if ev.last_timestamp else None,
                })
        except Exception as e:
            corr["k8s_events"] = [{"error": str(e)}]

        # Prometheus metrics around incident
        try:
            now_ts = datetime.now(timezone.utc).timestamp()
            start  = now_ts - params.lookback_minutes * 60

            def _prom(query):
                r = requests.get(
                    f"{self.prometheus_url}/api/v1/query_range",
                    params={"query": query, "start": start, "end": now_ts, "step": "60s"},
                    timeout=self.prometheus_timeout,
                )
                d = r.json()
                if d.get("status") == "success" and d["data"]["result"]:
                    vals = [float(v[1]) for v in d["data"]["result"][0]["values"]]
                    return round(sum(vals) / len(vals), 2), round(max(vals), 2)
                return None, None

            cpu_avg, cpu_max = _prom(f'rate(container_cpu_usage_seconds_total{{pod=~"{name}.*"}}[5m])')
            mem_avg, mem_max = _prom(f'container_memory_working_set_bytes{{pod=~"{name}.*"}}')

            if cpu_avg is not None:
                corr["prometheus"]["cpu_avg_m"] = round(cpu_avg * 1000, 1)
                corr["prometheus"]["cpu_max_m"] = round(cpu_max * 1000, 1)
            if mem_avg is not None:
                corr["prometheus"]["mem_avg_mi"] = round(mem_avg / 1024 / 1024, 1)
                corr["prometheus"]["mem_max_mi"] = round(mem_max / 1024 / 1024, 1)
        except Exception as e:
            corr["prometheus"]["error"] = str(e)

        # Jenkins recent builds
        if self.jenkins_url and self.jenkins_token:
            try:
                r = requests.get(
                    f"{self.jenkins_url}/api/json"
                    "?tree=jobs[name,lastBuild[number,result,timestamp,url]]",
                    auth=(self.jenkins_user, self.jenkins_token), timeout=5,
                )
                if r.status_code == 200:
                    cutoff_ms = (datetime.now().timestamp() - params.lookback_minutes * 60) * 1000
                    for job in r.json().get("jobs", []):
                        lb = job.get("lastBuild") or {}
                        if lb.get("timestamp", 0) > cutoff_ms:
                            corr["jenkins"].append({
                                "job": job["name"],
                                "build": lb.get("number"),
                                "result": lb.get("result"),
                            })
            except Exception:
                pass

        # Text summary
        lines = [f"Корреляция: {name} (ns={ns})\n"]
        lines.append("  📋 K8s Events:")
        for ev in (corr["k8s_events"] or [{"message": "нет событий"}])[:5]:
            if "error" in ev:
                lines.append(f"     Ошибка: {ev['error']}")
            else:
                lines.append(f"     [{ev.get('type','?')}] {ev.get('reason','')} ×{ev.get('count',1)}: {ev.get('message','')[:80]}")

        p = corr["prometheus"]
        if "cpu_avg_m" in p or "mem_avg_mi" in p:
            lines.append(f"\n  📊 Prometheus (последние {params.lookback_minutes} мин):")
            if "cpu_avg_m" in p:
                lines.append(f"     CPU:    avg {p['cpu_avg_m']}m / max {p['cpu_max_m']}m")
            if "mem_avg_mi" in p:
                lines.append(f"     Memory: avg {p['mem_avg_mi']}Mi / max {p['mem_max_mi']}Mi")

        if corr["jenkins"]:
            lines.append(f"\n  🔨 Jenkins builds:")
            for b in corr["jenkins"]:
                lines.append(f"     [{b['result']}] {b['job']} #{b['build']}")

        return "\n".join(lines) + f"\n\n__INCIDENT_JSON__:{json.dumps([corr])}"

    # ------------------------------------------------------------------ #
    #  generate_runbook                                                    #
    # ------------------------------------------------------------------ #

    def _generate_runbook(self, params: IncidentParameters) -> str:
        ns       = params.namespace
        resource = params.resource_name or "unknown"

        commands = [
            f"kubectl describe pod {resource} -n {ns}",
            f"kubectl logs {resource} -n {ns} --previous --tail=100",
            f"kubectl get events -n {ns} --sort-by='.lastTimestamp'",
            f"kubectl top pod {resource} -n {ns}",
        ]

        runbook = {
            "title": f"Runbook: инцидент с {resource} в {ns}",
            "generated_at": datetime.now().isoformat(),
            "namespace": ns,
            "resource": resource,
            "commands": commands,
            "sections": {
                "summary": f"Инцидент обнаружен в поде {resource}, namespace {ns}.",
                "diagnosis_commands": commands,
                "prevention": [
                    "Настрой memory limits с запасом 2× от реального потребления",
                    "Добавь liveness/readiness probes для раннего обнаружения проблем",
                    "Настрой PodDisruptionBudget для zero-downtime",
                    "Включи HPA (Horizontal Pod Autoscaler) для автоматического масштабирования",
                ],
            },
        }

        lines = [
            f"📖 Runbook создан: {resource} в namespace {ns}\n",
            "Команды для диагностики:",
        ]
        for cmd in commands:
            lines.append(f"  $ {cmd}")
        lines.append("\nRunbook сохранён в HTML-отчёте сессии.")

        return "\n".join(lines) + f"\n\n__RUNBOOK_JSON__:{json.dumps(runbook)}"

    # ------------------------------------------------------------------ #
    #  analyze_oom                                                         #
    # ------------------------------------------------------------------ #

    def _analyze_oom(self, params: IncidentParameters) -> str:
        self._init_client()
        ns = params.namespace

        # Найти все OOMKilled контейнеры
        oom_targets = []
        try:
            pods = self._core_v1.list_namespaced_pod(ns).items
            for pod in pods:
                if params.resource_name and pod.metadata.name != params.resource_name:
                    continue
                for cs in (pod.status.container_statuses or []):
                    term = cs.last_state.terminated if cs.last_state else None
                    if term and term.reason == "OOMKilled":
                        # Получаем текущий memory limit из spec
                        limit_mi = 256
                        for c in (pod.spec.containers or []):
                            if c.name == cs.name and c.resources and c.resources.limits:
                                raw = c.resources.limits.get("memory", "256Mi")
                                limit_mi = self._parse_mem_mi(str(raw))
                                break
                        oom_targets.append({
                            "pod": pod.metadata.name,
                            "container": cs.name,
                            "limit_mi": limit_mi,
                            "restarts": cs.restart_count or 0,
                            "killed_at": term.finished_at.isoformat() if term.finished_at else None,
                        })
        except Exception as e:
            return f"Ошибка получения данных подов: {e}"

        if not oom_targets:
            target = f" для пода '{params.resource_name}'" if params.resource_name else ""
            return f"OOMKilled контейнеров не найдено в namespace '{ns}'{target}."

        # Получаем суммарную память нод для оценки риска
        total_node_mi = 0
        try:
            for node in self._core_v1.list_node().items:
                raw = node.status.capacity.get("memory", "0Ki")
                total_node_mi += self._parse_mem_ki_to_mi(str(raw))
        except Exception:
            pass

        analyses = []
        for target in oom_targets:
            analyses.append(self._analyze_single_oom(target, ns, total_node_mi))

        # Текстовый отчёт
        lines = [f"OOM Analysis: {len(analyses)} контейнер(ов) в namespace '{ns}'\n"]
        risk_icons = {"LOW": "🟢", "MEDIUM": "🟡", "HIGH": "🔴"}
        for a in analyses:
            lines.append(f"  [{a['pod']}:{a['container']}]")
            lines.append(f"    Текущий limit:    {a['limit_mi']}Mi  (рестартов: {a['restarts']})")
            lines.append(f"    Пик потребления:  {a['peak_mi']}Mi")
            lines.append(f"    Паттерн:          {a['pattern_label']}")
            lines.append(f"    Рекомендованный:  {a['recommended_mi']}Mi (+{a['increase_pct']}%)")
            ico = risk_icons.get(a['risk_level'], '⚪')
            lines.append(f"    Риск: {ico} {a['risk_level']} — {a['risk_desc']}")
            lines.append("")

        return "\n".join(lines) + f"\n\n__OOM_ANALYSIS_JSON__:{json.dumps(analyses)}"

    def _analyze_single_oom(self, target: dict, namespace: str, total_node_mi: int) -> dict:
        pod = target["pod"]
        container = target["container"]
        limit_mi = target["limit_mi"]

        # Запрашиваем Prometheus: тренд памяти за последний час
        peak_mi = float(limit_mi)
        pattern = "unknown"
        pattern_label = "Недостаточно данных Prometheus"
        mem_series: list[float] = []

        try:
            now_ts = time.time()
            resp = requests.get(
                f"{self.prometheus_url}/api/v1/query_range",
                params={
                    "query": (
                        f'container_memory_working_set_bytes'
                        f'{{pod=~"{pod}.*",container="{container}"}}'
                    ),
                    "start": now_ts - 3600,
                    "end": now_ts,
                    "step": "60s",
                },
                timeout=self.prometheus_timeout,
            )
            data = resp.json()
            if data.get("status") == "success" and data["data"]["result"]:
                mem_series = [
                    float(v[1]) / 1024 / 1024
                    for v in data["data"]["result"][0]["values"]
                ]
        except Exception:
            pass

        if len(mem_series) >= 10:
            peak_mi = max(mem_series)
            n = len(mem_series)
            first_avg = sum(mem_series[: n // 3]) / (n // 3)
            last_avg  = sum(mem_series[-(n // 3) :]) / (n // 3)
            growth = (last_avg - first_avg) / max(first_avg, 1) * 100

            if growth > 25:
                pattern = "leak"
                pattern_label = (
                    f"🔴 Возможная утечка памяти — рост {growth:.0f}% за час. "
                    "Необходимо профилировать приложение (heap dump, pprof)."
                )
            elif peak_mi >= limit_mi * 0.95:
                pattern = "burst"
                pattern_label = (
                    f"🟡 Всплеск до {peak_mi:.0f}Mi при лимите {limit_mi}Mi. "
                    "Лимит слишком мал для пиковой нагрузки."
                )
            else:
                pattern = "marginal"
                pattern_label = (
                    f"⚪ Превышение лимита не подтверждено "
                    f"(avg {sum(mem_series)/len(mem_series):.0f}Mi < {limit_mi}Mi)."
                )
        elif limit_mi > 0:
            pattern = "no_data"
            pattern_label = (
                "ℹ️  Prometheus не содержит данных по этому контейнеру. "
                "Рекомендован консервативный запас."
            )
            peak_mi = float(limit_mi)

        # Рекомендованный лимит
        if pattern == "leak":
            recommended_mi = max(limit_mi, int(peak_mi * 2.0))   # 2× при утечке — запас + time to react
        else:
            recommended_mi = max(limit_mi, int(peak_mi * 1.5))   # +50% при всплеске / недостатке данных

        increase_pct = int((recommended_mi - limit_mi) / max(limit_mi, 1) * 100)
        increase_abs = recommended_mi - limit_mi

        # Оценка риска для ноды
        risk_level = "LOW"
        risk_desc  = "Безопасно применить — нода имеет достаточный запас."
        if total_node_mi > 0:
            node_pct = increase_abs / total_node_mi * 100
            if node_pct > 15:
                risk_level = "HIGH"
                risk_desc = (
                    f"Высокий риск — увеличение займёт {node_pct:.1f}% суммарной памяти нод. "
                    "Возможен node pressure и eviction других подов."
                )
            elif node_pct > 7:
                risk_level = "MEDIUM"
                risk_desc = (
                    f"Умеренный риск — {node_pct:.1f}% памяти нод. "
                    "Проверь node allocatable перед применением."
                )

        # Конкретные рекомендации по паттерну
        recommendations = []
        if pattern == "marginal":
            recommendations = ["Сверь время OOM и полноту метрик до изменения лимита"]
        elif pattern == "leak":
            recommendations = [
                "Сделай heap dump приложения для поиска утечки",
                "Добавь мониторинг: alertmanager на рост >80% лимита",
                f"Проверь запас на ноде перед изменением лимита до {recommended_mi}Mi",
                "Проверь перезапуски и параметры livenessProbe",
            ]
        elif pattern == "burst":
            recommendations = [
                f"Увеличь memory limit с {limit_mi}Mi до {recommended_mi}Mi",
                "Настрой HPA для автоматического горизонтального масштабирования",
                "Рассмотри VPA (Vertical Pod Autoscaler) для автоматического right-sizing",
                "Добавь Prometheus alert: container_memory_working_set_bytes > 80% limit",
            ]
        else:
            recommendations = [
                f"Увеличь memory limit с {limit_mi}Mi до {recommended_mi}Mi",
                "Установи requests = 70% от нового limit",
                "Собери baseline нагрузки за 7 дней перед финальными значениями",
            ]

        return {
            "pod": pod,
            "container": container,
            "limit_mi": limit_mi,
            "peak_mi": round(peak_mi, 1),
            "restarts": target["restarts"],
            "killed_at": target.get("killed_at"),
            "pattern": pattern,
            "pattern_label": pattern_label,
            "recommended_mi": recommended_mi,
            "increase_pct": increase_pct,
            "risk_level": risk_level,
            "risk_desc": risk_desc,
            "recommendations": recommendations,
            "mem_series_mi": [round(v, 1) for v in mem_series[-30:]],  # последние 30 точек
        }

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
            return 256

    @staticmethod
    def _parse_mem_ki_to_mi(value: str) -> int:
        try:
            if value.endswith("Ki"):
                return int(float(value[:-2]) / 1024)
            if value.endswith("Mi"):
                return int(value[:-2])
            if value.endswith("Gi"):
                return int(float(value[:-2]) * 1024)
            return int(int(value) / 1024 / 1024)
        except Exception:
            return 0
