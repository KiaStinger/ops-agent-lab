"""
=======================================================
Report Service — отчёты и Web UI дашборд
=======================================================

МИКРОСЕРВИС 3 из 3.

Что делает:
  - Агрегирует данные от Metrics Collector и Alert Service
  - Генерирует отчёты (uptime, SLA, инциденты)
  - Предоставляет Web UI (HTML-дашборд) для просмотра
  - REST API для программного доступа к отчётам

ТЕХНОЛОГИИ:
  Flask — классический Python web-фреймворк.
    Проще FastAPI, идеален для серверного рендеринга HTML.
    Jinja2 — встроенный шаблонизатор для HTML.
    Синхронный — достаточно для генерации отчётов.

  Зачем Flask, а не FastAPI:
    Показать разницу подходов. FastAPI = async + API-first.
    Flask = синхронный + HTML-шаблоны. В микросервисной
    архитектуре разные сервисы МОГУТ использовать разные
    фреймворки — это нормально.

ПОРТ: 8003
WEB UI: GET / (HTML-дашборд)
"""

import os
import time
from datetime import datetime

from flask import Flask, render_template, jsonify
from prometheus_client import Counter, generate_latest, CONTENT_TYPE_LATEST
import requests as http_requests

# -------------------------------------------------------
# Flask app
# -------------------------------------------------------

app = Flask(__name__)

# URLs других сервисов (из ENV для Docker).
METRICS_URL = os.environ.get("METRICS_COLLECTOR_URL", "http://localhost:8001")
ALERTS_URL = os.environ.get("ALERT_SERVICE_URL", "http://localhost:8002")

# Prometheus.
PROM_REQUESTS = Counter("http_requests_total", "Total HTTP requests", ["method", "endpoint"])
PROM_REPORT_GENERATED = Counter("reports_generated_total", "Total reports generated")

_start_time = time.time()

# -------------------------------------------------------
# Хелперы для запросов к другим сервисам
# -------------------------------------------------------


def _fetch_json(url: str, timeout: int = 5) -> dict | list | None:
    """
    Получить JSON от другого сервиса.

    В микросервисной архитектуре сервисы ПАДАЮТ.
    Поэтому ВСЕГДА обрабатываем ошибки сети.
    Timeout — максимум 5 секунд ожидания.
    """
    try:
        resp = http_requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"Ошибка запроса к {url}: {e}")
        return None


def _get_current_metrics() -> dict:
    """Получить текущие метрики от Metrics Collector."""
    return _fetch_json(f"{METRICS_URL}/api/v1/current") or {
        "cpu_percent": 0, "memory_percent": 0, "disk_percent": 0, "status": "unknown"
    }


def _get_metrics_history(minutes: int = 30) -> list:
    """Получить историю метрик."""
    return _fetch_json(f"{METRICS_URL}/api/v1/history?minutes={minutes}") or []


def _get_active_alerts() -> list:
    """Получить активные алерты от Alert Service."""
    return _fetch_json(f"{ALERTS_URL}/api/v1/alerts") or []


def _get_alert_history() -> list:
    """Получить историю алертов."""
    return _fetch_json(f"{ALERTS_URL}/api/v1/alerts/history") or []


def _get_alert_stats() -> dict:
    """Получить статистику алертов."""
    return _fetch_json(f"{ALERTS_URL}/api/v1/stats") or {
        "total_rules": 0, "active_alerts": 0, "total_fired": 0,
        "by_severity": {"info": 0, "warning": 0, "critical": 0}
    }


def _check_service_health(name: str, url: str) -> dict:
    """Проверить здоровье сервиса."""
    try:
        resp = http_requests.get(f"{url}/health", timeout=3)
        data = resp.json()
        return {"name": name, "status": "healthy", "uptime": data.get("uptime_seconds", 0)}
    except Exception:
        return {"name": name, "status": "down", "uptime": 0}


# -------------------------------------------------------
# API Endpoints
# -------------------------------------------------------


@app.route("/health")
def health():
    PROM_REQUESTS.labels(method="GET", endpoint="/health").inc()
    return jsonify({
        "status": "healthy",
        "service": "report-service",
        "uptime_seconds": round(time.time() - _start_time, 1),
    })


@app.route("/metrics")
def prometheus_metrics():
    return generate_latest().decode("utf-8"), 200, {
        "Content-Type": CONTENT_TYPE_LATEST,
    }


@app.route("/api/v1/report")
def generate_report():
    """
    Сгенерировать JSON-отчёт.

    Агрегирует данные от всех сервисов в единый отчёт.
    """
    PROM_REQUESTS.labels(method="GET", endpoint="/api/v1/report").inc()
    PROM_REPORT_GENERATED.inc()

    metrics = _get_current_metrics()
    alerts = _get_active_alerts()
    alert_stats = _get_alert_stats()
    history = _get_metrics_history(minutes=60)

    # Вычисляем SLA (упрощённо).
    # SLA = процент времени, когда не было critical-алертов.
    total_points = len(history) or 1
    healthy_points = sum(1 for h in history if h.get("cpu_percent", 0) < 90)
    sla_percent = round((healthy_points / total_points) * 100, 2)

    # Определяем общий статус.
    critical_count = alert_stats.get("by_severity", {}).get("critical", 0)
    warning_count = alert_stats.get("by_severity", {}).get("warning", 0)

    if critical_count > 0:
        overall_status = "critical"
    elif warning_count > 0:
        overall_status = "warning"
    else:
        overall_status = "healthy"

    services = [
        _check_service_health("metrics-collector", METRICS_URL),
        _check_service_health("alert-service", ALERTS_URL),
        _check_service_health("report-service", f"http://localhost:8003"),
    ]

    return jsonify({
        "generated_at": datetime.now().isoformat(),
        "overall_status": overall_status,
        "sla_percent": sla_percent,
        "current_metrics": metrics,
        "active_alerts": len(alerts),
        "alert_stats": alert_stats,
        "services": services,
        "alerts": alerts,
    })


# -------------------------------------------------------
# Web UI (HTML-дашборд)
# -------------------------------------------------------


@app.route("/")
def dashboard():
    """
    Главная страница — HTML-дашборд.

    render_template() — рендерит Jinja2-шаблон.
    Flask ищет шаблоны в папке templates/.
    Мы передаём данные из Python в HTML через переменные.
    """
    PROM_REQUESTS.labels(method="GET", endpoint="/").inc()

    metrics = _get_current_metrics()
    alerts = _get_active_alerts()
    alert_stats = _get_alert_stats()
    history = _get_metrics_history(minutes=30)

    services = [
        _check_service_health("metrics-collector", METRICS_URL),
        _check_service_health("alert-service", ALERTS_URL),
    ]

    # SLA
    total_points = len(history) or 1
    healthy_points = sum(1 for h in history if h.get("cpu_percent", 0) < 90)
    sla_percent = round((healthy_points / total_points) * 100, 2)

    return render_template(
        "dashboard.html",
        metrics=metrics,
        alerts=alerts,
        alert_stats=alert_stats,
        services=services,
        sla_percent=sla_percent,
        history=history[-20:],  # последние 20 точек
        now=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


# -------------------------------------------------------
# Запуск
# -------------------------------------------------------

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8003, debug=True)
