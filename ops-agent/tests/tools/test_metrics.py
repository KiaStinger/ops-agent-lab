"""
=======================================================
Тесты для MetricsTool (tools/metrics.py)
=======================================================

Тестируем все действия Metrics Tool:
- query: мгновенный PromQL-запрос
- query_range: запрос за период
- health_check: проверка здоровья сервисов
- list_targets: список scrape targets
- list_alerts: активные алерты
- create_dashboard: создание Grafana-дашборда

requests.get и requests.post мокаются через @patch.
"""

import pytest
from unittest.mock import patch, MagicMock


class TestMetricsQuery:
    """Тесты мгновенных PromQL-запросов."""

    @patch("requests.get")
    def test_query_success(self, mock_get, metrics_tool):
        """
        Успешный PromQL-запрос: возвращает результат с метками и значением.
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {"job": "nginx", "instance": "localhost:9090"},
                        "value": [1234567890, "0.95"],
                    }
                ]
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(
            action="query",
            promql='rate(http_requests_total[5m])',
        )

        assert "0.95" in result
        assert "nginx" in result

    @patch("requests.get")
    def test_query_no_results(self, mock_get, metrics_tool):
        """Запрос без результатов — пустой список."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {"result": []},
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(
            action="query",
            promql="nonexistent_metric",
        )

        assert "не вернул данных" in result

    def test_query_missing_promql(self, metrics_tool):
        """Запрос без PromQL-выражения — ошибка."""
        result = metrics_tool.execute(action="query")
        assert "Ошибка" in result


class TestMetricsQueryRange:
    """Тесты запросов за период."""

    @patch("requests.get")
    def test_query_range_success(self, mock_get, metrics_tool):
        """
        Range-запрос: возвращает серию значений.
        Проверяем, что в выводе есть min, max, avg.
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {"job": "nginx"},
                        "values": [
                            [1234567890, "1.0"],
                            [1234567950, "2.0"],
                            [1234568010, "3.0"],
                        ],
                    }
                ]
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(
            action="query_range",
            promql="rate(http_requests_total[5m])",
            duration_minutes=30,
        )

        assert "min=" in result
        assert "max=" in result
        assert "avg=" in result


class TestMetricsHealthCheck:
    """Тесты проверки здоровья сервисов."""

    @patch("requests.get")
    def test_health_check_healthy(self, mock_get, metrics_tool):
        """Все сервисы up=1 — все healthy."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {"job": "nginx", "instance": "web1:9090"},
                        "value": [1234567890, "1"],
                    },
                    {
                        "metric": {"job": "postgres", "instance": "db1:9090"},
                        "value": [1234567890, "1"],
                    },
                ]
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(action="health_check")

        assert "2 healthy" in result
        assert "0 unhealthy" in result

    @patch("requests.get")
    def test_health_check_mixed(self, mock_get, metrics_tool):
        """
        Смешанный health: один up, один down.
        Проверяем счётчики healthy/unhealthy.
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {"job": "nginx", "instance": "web1:9090"},
                        "value": [1234567890, "1"],
                    },
                    {
                        "metric": {"job": "redis", "instance": "cache1:9090"},
                        "value": [1234567890, "0"],
                    },
                ]
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(action="health_check")

        assert "1 healthy" in result
        assert "1 unhealthy" in result

    @patch("requests.get")
    def test_health_check_specific_service(self, mock_get, metrics_tool):
        """
        Проверка конкретного сервиса — в PromQL должен быть фильтр по job.
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {"job": "nginx", "instance": "web1:9090"},
                        "value": [1234567890, "1"],
                    },
                ]
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(
            action="health_check",
            service_name="nginx",
        )

        # Проверяем, что запрос содержит фильтр по job.
        call_kwargs = mock_get.call_args
        query_params = call_kwargs.kwargs.get("params") or call_kwargs[1].get("params", {})
        assert "nginx" in query_params.get("query", "")


class TestMetricsTargets:
    """Тесты списка targets."""

    @patch("requests.get")
    def test_list_targets(self, mock_get, metrics_tool):
        """Получение списка scrape targets."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "activeTargets": [
                    {
                        "labels": {"job": "nginx"},
                        "scrapeUrl": "http://nginx:9113/metrics",
                        "health": "up",
                        "lastScrape": "2024-01-01T00:00:00Z",
                    },
                    {
                        "labels": {"job": "node-exporter"},
                        "scrapeUrl": "http://node:9100/metrics",
                        "health": "up",
                        "lastScrape": "2024-01-01T00:00:00Z",
                    },
                ]
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(action="list_targets")

        assert "nginx" in result
        assert "node-exporter" in result


class TestMetricsAlerts:
    """Тесты списка алертов."""

    @patch("requests.get")
    def test_list_alerts_none(self, mock_get, metrics_tool):
        """Нет активных алертов — сообщение 'Нет активных алертов'."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {"alerts": []},
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(action="list_alerts")

        assert "Нет активных алертов" in result

    @patch("requests.get")
    def test_list_alerts_with_data(self, mock_get, metrics_tool):
        """
        Есть активные алерты — проверяем, что severity и name отображаются.
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "alerts": [
                    {
                        "labels": {
                            "alertname": "HighMemoryUsage",
                            "severity": "critical",
                        },
                        "annotations": {
                            "summary": "Memory usage > 90%",
                        },
                        "state": "firing",
                    }
                ]
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        result = metrics_tool.execute(action="list_alerts")

        assert "critical" in result
        assert "HighMemoryUsage" in result


class TestMetricsDashboard:
    """Тесты создания Grafana-дашбордов."""

    @patch("requests.post")
    def test_create_dashboard_success(self, mock_post, metrics_tool):
        """Успешное создание дашборда — mock post 200."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "url": "/d/abc123/my-dashboard",
        }
        mock_post.return_value = mock_response

        result = metrics_tool.execute(
            action="create_dashboard",
            dashboard_title="My Dashboard",
            metrics_list=["up", "http_requests_total"],
        )

        assert "создан" in result
        assert "My Dashboard" in result

    def test_create_dashboard_missing_title(self, metrics_tool):
        """Создание дашборда без title — ошибка."""
        result = metrics_tool.execute(action="create_dashboard")
        assert "Ошибка" in result
