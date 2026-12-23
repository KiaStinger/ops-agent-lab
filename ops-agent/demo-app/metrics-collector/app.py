"""
=======================================================
Metrics Collector Service — сбор метрик инфраструктуры
=======================================================

МИКРОСЕРВИС 1 из 3.

Что делает:
  - Собирает системные метрики (CPU, RAM, Disk, Network)
  - Хранит историю метрик в памяти (in-memory storage)
  - Предоставляет REST API для запроса метрик
  - Экспортирует метрики для Prometheus (/metrics)

ТЕХНОЛОГИИ:
  FastAPI — современный Python web-фреймворк.
    - Async (асинхронный) — обрабатывает тысячи запросов
    - Автоматическая документация (Swagger UI на /docs)
    - Валидация через Pydantic (как в нашем агенте!)
    - Type hints → автогенерация OpenAPI спецификации

  Uvicorn — ASGI-сервер (Asynchronous Server Gateway Interface).
    Запускает FastAPI-приложение. Аналог gunicorn, но для async.

  psutil — библиотека для сбора системной информации.
    CPU usage, RAM, disk I/O, network I/O, процессы.

  prometheus_client — экспорт метрик в формате Prometheus.
    Prometheus периодически обращается на /metrics и
    считывает текущие значения в текстовом формате:
      cpu_usage_percent 45.2
      memory_used_bytes 1073741824

ПОРТ: 8001
HEALTH: GET /health
DOCS:   GET /docs (Swagger UI)
"""

import time
import threading
from datetime import datetime, timedelta
from collections import deque
from typing import Optional

# FastAPI — основа микросервиса.
from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import PlainTextResponse

# Pydantic — для описания моделей данных в API.
from pydantic import BaseModel

# psutil — сбор системных метрик.
import psutil

# prometheus_client — экспорт метрик для Prometheus.
from prometheus_client import (
    Gauge,          # метрика типа Gauge (текущее значение)
    Counter,        # метрика типа Counter (только растёт)
    generate_latest,  # генерирует текст для /metrics
    CONTENT_TYPE_LATEST,
)

# -------------------------------------------------------
# Создание FastAPI-приложения
# -------------------------------------------------------
# title, description, version — метаданные для Swagger UI.

app = FastAPI(
    title="Metrics Collector Service",
    description="Сбор и хранение метрик инфраструктуры (CPU, RAM, Disk, Network)",
    version="1.0.0",
)

# -------------------------------------------------------
# Prometheus метрики
# -------------------------------------------------------
# Gauge — метрика, которая может расти и падать.
# Идеально для CPU%, RAM%, Disk%.
# Counter — метрика, которая только растёт (запросы, ошибки).

PROM_CPU = Gauge("cpu_usage_percent", "CPU usage in percent")
PROM_MEMORY = Gauge("memory_usage_percent", "Memory usage in percent")
PROM_MEMORY_BYTES = Gauge("memory_used_bytes", "Memory used in bytes")
PROM_DISK = Gauge("disk_usage_percent", "Disk usage in percent")
PROM_NET_SENT = Counter("network_bytes_sent_total", "Network bytes sent")
PROM_NET_RECV = Counter("network_bytes_recv_total", "Network bytes received")
PROM_REQUESTS = Counter("http_requests_total", "Total HTTP requests", ["method", "endpoint"])

# -------------------------------------------------------
# In-Memory Storage (хранилище метрик)
# -------------------------------------------------------
# deque — двусторонняя очередь с ограниченным размером.
# maxlen=1440 — храним последние 1440 точек.
# При сборе каждые 5 секунд: 1440 * 5 = 7200 сек = 2 часа.
#
# В продакшене здесь была бы база данных (InfluxDB, TimescaleDB).
# Для демо — достаточно in-memory.

MAX_HISTORY = 1440

metrics_history: deque = deque(maxlen=MAX_HISTORY)

# Последние собранные метрики (моментальный снимок).
latest_metrics: dict = {}

# Предыдущие значения сетевых счётчиков (для вычисления дельты).
_prev_net = {"sent": 0, "recv": 0}

# -------------------------------------------------------
# Pydantic-модели (схемы данных API)
# -------------------------------------------------------


class MetricPoint(BaseModel):
    """Одна точка метрик в определённый момент времени."""
    timestamp: str
    cpu_percent: float
    memory_percent: float
    memory_used_mb: float
    memory_total_mb: float
    disk_percent: float
    disk_used_gb: float
    disk_total_gb: float
    net_sent_mb: float
    net_recv_mb: float


class HealthResponse(BaseModel):
    """Ответ /health endpoint."""
    status: str
    service: str
    uptime_seconds: float
    metrics_collected: int


class MetricsSummary(BaseModel):
    """Краткая сводка текущих метрик."""
    cpu_percent: float
    memory_percent: float
    disk_percent: float
    status: str  # healthy / warning / critical


# -------------------------------------------------------
# Сбор метрик (фоновый поток)
# -------------------------------------------------------

_start_time = time.time()


def collect_metrics():
    """
    Собрать текущие системные метрики.

    psutil — кроссплатформенная библиотека.
    Работает на Linux, macOS, Windows.
    """
    global latest_metrics, _prev_net

    # CPU — процент использования за 1 секунду.
    cpu = psutil.cpu_percent(interval=0)

    # RAM — информация о памяти.
    mem = psutil.virtual_memory()

    # Disk — информация о диске (корневой раздел).
    disk = psutil.disk_usage("/")

    # Network — байты отправлено/получено.
    net = psutil.net_io_counters()

    # Вычисляем дельту сети (сколько передано с прошлого сбора).
    net_sent_delta = max(0, net.bytes_sent - _prev_net["sent"]) if _prev_net["sent"] else 0
    net_recv_delta = max(0, net.bytes_recv - _prev_net["recv"]) if _prev_net["recv"] else 0
    _prev_net["sent"] = net.bytes_sent
    _prev_net["recv"] = net.bytes_recv

    # Формируем точку метрик.
    point = {
        "timestamp": datetime.now().isoformat(),
        "cpu_percent": cpu,
        "memory_percent": mem.percent,
        "memory_used_mb": round(mem.used / 1024 / 1024, 1),
        "memory_total_mb": round(mem.total / 1024 / 1024, 1),
        "disk_percent": disk.percent,
        "disk_used_gb": round(disk.used / 1024 / 1024 / 1024, 2),
        "disk_total_gb": round(disk.total / 1024 / 1024 / 1024, 2),
        "net_sent_mb": round(net.bytes_sent / 1024 / 1024, 2),
        "net_recv_mb": round(net.bytes_recv / 1024 / 1024, 2),
    }

    # Сохраняем в историю.
    metrics_history.append(point)
    latest_metrics = point

    # Обновляем Prometheus метрики.
    PROM_CPU.set(cpu)
    PROM_MEMORY.set(mem.percent)
    PROM_MEMORY_BYTES.set(mem.used)
    PROM_DISK.set(disk.percent)
    PROM_NET_SENT.inc(net_sent_delta)
    PROM_NET_RECV.inc(net_recv_delta)


def metrics_collector_loop():
    """
    Фоновый цикл сбора метрик каждые 5 секунд.

    threading.Thread(daemon=True) — поток завершится
    автоматически при выходе из основного процесса.
    """
    while True:
        try:
            collect_metrics()
        except Exception as e:
            print(f"Ошибка сбора метрик: {e}")
        time.sleep(5)


# Запускаем фоновый сбор при импорте модуля.
_collector_thread = threading.Thread(target=metrics_collector_loop, daemon=True)
_collector_thread.start()

# Первичный сбор.
collect_metrics()

# -------------------------------------------------------
# API Endpoints
# -------------------------------------------------------


@app.get("/health", response_model=HealthResponse)
def health():
    """
    Health check endpoint.

    Каждый микросервис ОБЯЗАН иметь /health.
    Kubernetes/OpenShift используют его для:
    - livenessProbe — сервис жив?
    - readinessProbe — сервис готов принимать трафик?

    Prometheus проверяет его через метрику 'up'.
    """
    PROM_REQUESTS.labels(method="GET", endpoint="/health").inc()
    return HealthResponse(
        status="healthy",
        service="metrics-collector",
        uptime_seconds=round(time.time() - _start_time, 1),
        metrics_collected=len(metrics_history),
    )


@app.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics():
    """
    Prometheus metrics endpoint.

    Prometheus обращается сюда каждые 15 секунд (scrape_interval)
    и собирает метрики в текстовом формате:

      # HELP cpu_usage_percent CPU usage in percent
      # TYPE cpu_usage_percent gauge
      cpu_usage_percent 45.2

    generate_latest() — генерирует этот формат из всех
    зарегистрированных метрик (PROM_CPU, PROM_MEMORY, ...).
    """
    return PlainTextResponse(
        content=generate_latest().decode("utf-8"),
        media_type=CONTENT_TYPE_LATEST,
    )


@app.get("/api/v1/current", response_model=MetricsSummary)
def get_current_metrics():
    """Получить текущие метрики (моментальный снимок)."""
    PROM_REQUESTS.labels(method="GET", endpoint="/api/v1/current").inc()

    if not latest_metrics:
        raise HTTPException(status_code=503, detail="Метрики ещё не собраны")

    # Определяем статус по порогам.
    cpu = latest_metrics["cpu_percent"]
    mem = latest_metrics["memory_percent"]
    disk = latest_metrics["disk_percent"]

    if cpu > 90 or mem > 90 or disk > 95:
        status = "critical"
    elif cpu > 70 or mem > 70 or disk > 85:
        status = "warning"
    else:
        status = "healthy"

    return MetricsSummary(
        cpu_percent=cpu,
        memory_percent=mem,
        disk_percent=disk,
        status=status,
    )


@app.get("/api/v1/history", response_model=list[MetricPoint])
def get_metrics_history(
    minutes: int = Query(default=30, ge=1, le=120, description="Период в минутах"),
):
    """
    Получить историю метрик за последние N минут.

    Query параметры — параметры в URL после ?.
    Пример: /api/v1/history?minutes=60
    """
    PROM_REQUESTS.labels(method="GET", endpoint="/api/v1/history").inc()

    cutoff = datetime.now() - timedelta(minutes=minutes)
    cutoff_str = cutoff.isoformat()

    filtered = [
        MetricPoint(**point)
        for point in metrics_history
        if point["timestamp"] >= cutoff_str
    ]

    return filtered


@app.get("/api/v1/snapshot")
def get_full_snapshot():
    """
    Полный снимок всех метрик (для Alert Service).
    Возвращает raw dict — без Pydantic-валидации для скорости.
    """
    PROM_REQUESTS.labels(method="GET", endpoint="/api/v1/snapshot").inc()
    return latest_metrics or {"error": "Метрики ещё не собраны"}


# -------------------------------------------------------
# Запуск
# -------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    # uvicorn.run() — запуск ASGI-сервера.
    # host="0.0.0.0" — слушать на всех интерфейсах (нужно для Docker).
    # port=8001 — порт сервиса.
    uvicorn.run(app, host="0.0.0.0", port=8001)
