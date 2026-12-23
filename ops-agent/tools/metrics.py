"""
Metrics Tool — Prometheus query interface and Grafana dashboard builder.

Executes PromQL queries, checks service health via the 'up' metric, lists scrape
targets and active alerts, and creates Grafana dashboards via the HTTP API.
"""

from __future__ import annotations

import os
import json
from typing import Optional
from enum import Enum
from datetime import datetime, timedelta

from pydantic import BaseModel, Field
from rich.console import Console

from tools.base import BaseTool

console = Console()


class MetricsAction(str, Enum):
    """Доступные действия с метриками."""
    QUERY = "query"                    # PromQL-запрос (мгновенный)
    QUERY_RANGE = "query_range"        # PromQL-запрос за период
    HEALTH_CHECK = "health_check"      # проверка здоровья сервисов
    LIST_TARGETS = "list_targets"      # список scrape targets
    LIST_ALERTS = "list_alerts"        # активные алерты
    CREATE_DASHBOARD = "create_dashboard"  # создать Grafana-дашборд


class MetricsParameters(BaseModel):
    """Параметры для Metrics Tool."""

    action: MetricsAction
    promql: Optional[str] = Field(default=None, description="PromQL query, e.g. 'rate(http_requests_total[5m])'")
    duration_minutes: Optional[int] = Field(default=60, description="Time range in minutes for query_range (default: 60)")
    step: Optional[str] = Field(default="60s", description="Step for query_range, e.g. '60s'")
    service_name: Optional[str] = Field(default=None, description="Service name for health_check (all if omitted)")
    dashboard_title: Optional[str] = Field(default=None, description="Grafana dashboard title")
    metrics_list: Optional[list[str]] = Field(default=None, description="Metric names for dashboard")


class MetricsTool(BaseTool):
    """
    Инструмент для мониторинга через Prometheus и Grafana.
    """

    name = "metrics"
    description = "Prometheus and Grafana monitoring: execute PromQL queries, check service health, list alerts, create dashboards."
    parameters_model = MetricsParameters

    def __init__(self, config_prometheus: dict, config_grafana: dict):
        """
        Args:
            config_prometheus: секция "prometheus" из config.yaml
            config_grafana: секция "grafana" из config.yaml
        """
        self.prometheus_url = config_prometheus.get("url", "http://localhost:9090")
        self.prom_timeout = config_prometheus.get("timeout", 30)

        self.grafana_url = config_grafana.get("url", "http://localhost:3000")
        grafana_key_env = config_grafana.get("api_key_env", "GRAFANA_API_KEY")
        self.grafana_api_key = os.environ.get(grafana_key_env, "")

    def execute(self, **kwargs) -> str:
        """Диспетчеризация по action."""
        params = MetricsParameters(**kwargs)

        handlers = {
            MetricsAction.QUERY: self._query,
            MetricsAction.QUERY_RANGE: self._query_range,
            MetricsAction.HEALTH_CHECK: self._health_check,
            MetricsAction.LIST_TARGETS: self._list_targets,
            MetricsAction.LIST_ALERTS: self._list_alerts,
            MetricsAction.CREATE_DASHBOARD: self._create_dashboard,
        }

        return handlers[params.action](params)

    def _query(self, params: MetricsParameters) -> str:
        """
        Выполнить мгновенный PromQL-запрос.

        PromQL (Prometheus Query Language) — язык запросов к метрикам.
        Мгновенный запрос возвращает ТЕКУЩЕЕ значение.

        Примеры PromQL:
          up                               — 1 если сервис жив, 0 если нет
          rate(http_requests_total[5m])     — RPS за 5 минут
          histogram_quantile(0.95, ...)     — 95-й перцентиль
        """
        if not params.promql:
            return "Ошибка: promql обязателен для запроса"

        try:
            import requests

            # Prometheus API endpoint для мгновенного запроса.
            response = requests.get(
                f"{self.prometheus_url}/api/v1/query",
                params={"query": params.promql},
                timeout=self.prom_timeout
            )
            response.raise_for_status()
            data = response.json()

            if data["status"] != "success":
                return f"Ошибка Prometheus: {data.get('error', 'unknown')}"

            # Форматируем результат.
            results = data["data"]["result"]
            if not results:
                return f"Запрос '{params.promql}' не вернул данных"

            output = f"Запрос: {params.promql}\nРезультаты:\n"
            for r in results:
                # metric — labels (ключ-значение идентификатора)
                # value — [timestamp, значение]
                metric_labels = r.get("metric", {})
                value = r.get("value", [None, "N/A"])

                label_str = ", ".join(f'{k}="{v}"' for k, v in metric_labels.items())
                output += f"  {{{label_str}}} = {value[1]}\n"

            return output

        except ImportError:
            return "Библиотека requests не установлена!"
        except Exception as e:
            return f"Ошибка запроса Prometheus: {str(e)}"

    def _query_range(self, params: MetricsParameters) -> str:
        """
        Выполнить PromQL-запрос за период времени.

        Range query возвращает серию значений (time series).
        Полезно для анализа трендов: рос ли трафик, была ли нагрузка.
        """
        if not params.promql:
            return "Ошибка: promql обязателен"

        try:
            import requests

            # Вычисляем временной диапазон.
            end_time = datetime.now()
            start_time = end_time - timedelta(minutes=params.duration_minutes or 60)

            response = requests.get(
                f"{self.prometheus_url}/api/v1/query_range",
                params={
                    "query": params.promql,
                    "start": start_time.isoformat() + "Z",
                    "end": end_time.isoformat() + "Z",
                    "step": params.step or "60s",
                },
                timeout=self.prom_timeout
            )
            response.raise_for_status()
            data = response.json()

            if data["status"] != "success":
                return f"Ошибка: {data.get('error', 'unknown')}"

            results = data["data"]["result"]
            if not results:
                return f"Запрос '{params.promql}' не вернул данных за период"

            output = (
                f"Запрос: {params.promql}\n"
                f"Период: {params.duration_minutes} мин\n"
                f"Шаг: {params.step}\n"
                f"Серий: {len(results)}\n\n"
            )

            # Показываем краткую статистику для каждой серии.
            for r in results:
                labels = r.get("metric", {})
                values = r.get("values", [])
                label_str = ", ".join(f'{k}="{v}"' for k, v in labels.items())

                # Извлекаем только значения (без timestamp).
                nums = [float(v[1]) for v in values if v[1] != "NaN"]
                if nums:
                    output += (
                        f"  {{{label_str}}}:\n"
                        f"    min={min(nums):.4f} "
                        f"max={max(nums):.4f} "
                        f"avg={sum(nums)/len(nums):.4f} "
                        f"points={len(nums)}\n"
                    )

            return output

        except Exception as e:
            return f"Ошибка range query: {str(e)}"

    def _health_check(self, params: MetricsParameters) -> str:
        """
        Проверить здоровье сервисов.

        Использует метрику 'up' — стандартную метрику Prometheus.
        up = 1 означает, что Prometheus успешно опросил target.
        up = 0 означает, что target недоступен.
        """
        try:
            import requests

            # Если указан конкретный сервис — фильтруем.
            if params.service_name:
                query = f'up{{job="{params.service_name}"}}'
            else:
                query = "up"

            response = requests.get(
                f"{self.prometheus_url}/api/v1/query",
                params={"query": query},
                timeout=self.prom_timeout
            )
            response.raise_for_status()
            data = response.json()

            results = data.get("data", {}).get("result", [])
            if not results:
                return "Нет данных о здоровье сервисов. Проверь targets в Prometheus."

            output = "Здоровье сервисов:\n"
            healthy = 0
            unhealthy = 0

            for r in results:
                metric = r.get("metric", {})
                value = r.get("value", [None, "0"])
                is_up = value[1] == "1"

                job = metric.get("job", "unknown")
                instance = metric.get("instance", "unknown")
                status = "HEALTHY" if is_up else "DOWN"
                icon = "OK" if is_up else "FAIL"

                output += f"  [{icon}] {job} ({instance}) — {status}\n"

                if is_up:
                    healthy += 1
                else:
                    unhealthy += 1

            output += f"\nИтого: {healthy} healthy, {unhealthy} unhealthy"
            return output

        except Exception as e:
            return f"Ошибка health check: {str(e)}"

    def _list_targets(self, params: MetricsParameters) -> str:
        """
        Показать scrape targets Prometheus.

        Targets — это endpoint'ы, которые Prometheus периодически
        опрашивает (scrape) для сбора метрик.
        """
        try:
            import requests

            response = requests.get(
                f"{self.prometheus_url}/api/v1/targets",
                timeout=self.prom_timeout
            )
            response.raise_for_status()
            data = response.json()

            targets = data.get("data", {}).get("activeTargets", [])
            if not targets:
                return "Нет активных targets"

            output = "Prometheus Scrape Targets:\n"
            for t in targets:
                output += (
                    f"  - Job: {t.get('labels', {}).get('job', '?')}\n"
                    f"    URL: {t.get('scrapeUrl', '?')}\n"
                    f"    State: {t.get('health', '?')}\n"
                    f"    Last scrape: {t.get('lastScrape', '?')}\n\n"
                )

            return output

        except Exception as e:
            return f"Ошибка получения targets: {str(e)}"

    def _list_alerts(self, params: MetricsParameters) -> str:
        """Показать активные алерты в Prometheus."""
        try:
            import requests

            response = requests.get(
                f"{self.prometheus_url}/api/v1/alerts",
                timeout=self.prom_timeout
            )
            response.raise_for_status()
            data = response.json()

            alerts = data.get("data", {}).get("alerts", [])
            if not alerts:
                return "Нет активных алертов. Всё в порядке."

            output = f"Активные алерты ({len(alerts)}):\n"
            for alert in alerts:
                labels = alert.get("labels", {})
                annotations = alert.get("annotations", {})
                output += (
                    f"  - [{labels.get('severity', '?')}] "
                    f"{labels.get('alertname', '?')}\n"
                    f"    Summary: {annotations.get('summary', 'N/A')}\n"
                    f"    State: {alert.get('state', '?')}\n\n"
                )

            return output

        except Exception as e:
            return f"Ошибка получения алертов: {str(e)}"

    def _create_dashboard(self, params: MetricsParameters) -> str:
        """
        Создать Grafana-дашборд.

        Grafana API принимает дашборд в формате JSON.
        Мы генерируем JSON-описание дашборда с панелями
        для каждой указанной метрики.

        Grafana Dashboard JSON Model:
        {
            "dashboard": {
                "title": "...",
                "panels": [
                    {"type": "graph", "targets": [{"expr": "promql"}]}
                ]
            }
        }
        """
        if not params.dashboard_title:
            return "Ошибка: dashboard_title обязателен"

        metrics = params.metrics_list or ["up"]

        # Генерируем панели.
        panels = []
        for i, metric in enumerate(metrics):
            panels.append({
                "id": i + 1,
                "title": metric,
                "type": "timeseries",
                "gridPos": {
                    "h": 8,      # высота панели
                    "w": 12,     # ширина (из 24 колонок)
                    "x": (i % 2) * 12,  # позиция X (2 в ряд)
                    "y": (i // 2) * 8,  # позиция Y
                },
                "targets": [
                    {
                        "datasource": {"type": "prometheus"},
                        "expr": metric,
                        "legendFormat": "{{instance}}",
                    }
                ],
                "fieldConfig": {
                    "defaults": {
                        "custom": {
                            "drawStyle": "line",
                            "lineWidth": 2,
                        }
                    }
                }
            })

        dashboard = {
            "dashboard": {
                "title": params.dashboard_title,
                "tags": ["ai-agent", "auto-generated"],
                "timezone": "browser",
                "panels": panels,
                "refresh": "30s",
                "time": {"from": "now-1h", "to": "now"},
            },
            "overwrite": True,
        }

        try:
            import requests

            response = requests.post(
                f"{self.grafana_url}/api/dashboards/db",
                headers={
                    "Authorization": f"Bearer {self.grafana_api_key}",
                    "Content-Type": "application/json",
                },
                json=dashboard,
                timeout=30
            )

            if response.status_code == 200:
                result = response.json()
                url = f"{self.grafana_url}{result.get('url', '')}"
                return (
                    f"Дашборд '{params.dashboard_title}' создан!\n"
                    f"URL: {url}\n"
                    f"Панелей: {len(panels)}\n"
                    f"Метрики: {', '.join(metrics)}"
                )
            else:
                return (
                    f"Ошибка создания дашборда: {response.status_code}\n"
                    f"Ответ: {response.text}"
                )

        except Exception as e:
            # Если Grafana недоступна — сохраняем JSON локально.
            dashboard_path = f"grafana_dashboard_{params.dashboard_title.replace(' ', '_')}.json"
            with open(dashboard_path, "w") as f:
                json.dump(dashboard, f, indent=2)

            return (
                f"Grafana недоступна ({str(e)}).\n"
                f"Дашборд сохранён локально: {dashboard_path}\n"
                f"Импортируй вручную: Grafana → + → Import → Upload JSON"
            )
