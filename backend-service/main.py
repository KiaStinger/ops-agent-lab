import logging
import logging.handlers
import os
import pathlib
import random
import time
import uuid

from fastapi import FastAPI, Request, Response
from opentelemetry import metrics
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from prometheus_client import start_http_server
from pythonjsonlogger import jsonlogger

SERVICE_NAME = os.getenv("SERVICE_NAME", "backend-service")
METRICS_PORT = int(os.getenv("METRICS_PORT", "9465"))

# Failure injection knobs — this service is the one that actually misbehaves.
ERROR_RATE = float(os.getenv("ERROR_RATE", "0.1"))

# Latency is modelled as a fast body plus a slow tail, the shape every real
# service has: most requests hit a warm path, a minority pay for a cold cache,
# a lock, or a slow dependency. A flat distribution (the previous
# randint(20, 400)) has no tail, so no percentile threshold can separate a
# healthy day from a bad one — every threshold is either always breached or
# never breached.
FAST_MIN_MS = int(os.getenv("FAST_MIN_MS", "15"))
FAST_MAX_MS = int(os.getenv("FAST_MAX_MS", "70"))
TAIL_RATE = float(os.getenv("TAIL_RATE", "0.08"))
TAIL_MIN_MS = int(os.getenv("TAIL_MIN_MS", "150"))
TAIL_MAX_MS = int(os.getenv("TAIL_MAX_MS", "600"))


def _draw_latency_ms() -> int:
    """Fast path most of the time, slow path occasionally."""
    if random.random() < TAIL_RATE:
        return random.randint(TAIL_MIN_MS, TAIL_MAX_MS)
    return random.randint(FAST_MIN_MS, FAST_MAX_MS)
LOG_DIR = os.getenv("LOG_DIR", "/var/log/app")

# ── Logging ──────────────────────────────────────────────────────────────────
# Two destinations for the same line, on purpose:
#   stdout  → Docker → Promtail → Loki  (what Grafana searches)
#   file    → ./logs/<service>/access.log on the host  (what a human opens)
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
_formatter = jsonlogger.JsonFormatter("%(asctime)s %(levelname)s %(message)s")

_stdout_handler = logging.StreamHandler()
_stdout_handler.setFormatter(_formatter)
logger.addHandler(_stdout_handler)

if LOG_DIR:
    pathlib.Path(LOG_DIR).mkdir(parents=True, exist_ok=True)
    # Rotate at 5 MB, keep 3 old files — access.log, access.log.1, .2, .3.
    # Without this the file grows until the disk fills, which is a real outage.
    _file_handler = logging.handlers.RotatingFileHandler(
        os.path.join(LOG_DIR, "access.log"), maxBytes=5 * 1024 * 1024, backupCount=3
    )
    _file_handler.setFormatter(_formatter)
    logger.addHandler(_file_handler)

# ── Metrics ───────────────────────────────────────────────────────────────────
# OTel SDK → Prometheus exporter, scraped by Prometheus on METRICS_PORT.
_resource = Resource.create({"service.name": SERVICE_NAME})
_reader = PrometheusMetricReader()

# A histogram stores counts per bucket, not individual measurements, so
# histogram_quantile() can only interpolate WITHIN the bucket a percentile falls
# into. The SDK default jumps 100 → 250 → 500, which puts every request between
# 250 ms and MAX_DELAY_MS in one bucket and pushes the p99 estimate toward 500 —
# well above anything this service actually does, and permanently over the
# 350 ms HighLatency threshold.
#
# Boundaries are dense where the data actually is: tight through the fast body
# (15–70 ms) so p50 is precise, and spread across the tail (150–600 ms) so p95
# and p99 are meaningful. Defaults would put the whole fast body in one bucket.
#
# Change the latency knobs above and these need revisiting, or the percentiles
# silently become fiction.
_latency_buckets = View(
    instrument_name="work_duration_ms",
    aggregation=ExplicitBucketHistogramAggregation(
        [10, 20, 30, 40, 50, 60, 70, 100, 150, 200, 300, 400, 500, 600, 750, 1000]
    ),
)
metrics.set_meter_provider(
    MeterProvider(resource=_resource, metric_readers=[_reader], views=[_latency_buckets])
)
meter = metrics.get_meter(__name__)
work_counter = meter.create_counter("work_requests_total")
work_latency = meter.create_histogram("work_duration_ms")

# ── Application ───────────────────────────────────────────────────────────────
app = FastAPI(title="backend-service", version="1.0.0")


@app.middleware("http")
async def access_log(request: Request, call_next):
    """One structured access-log line per request — method, path, status, timing.

    This replaces uvicorn's plain-text access log (disabled via --no-access-log
    in the Dockerfile), which Loki could store but not parse.
    """
    started = time.time()
    request_id = str(uuid.uuid4())[:8]
    request.state.request_id = request_id

    response = await call_next(request)

    logger.info(
        "access",
        extra={
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": round((time.time() - started) * 1000, 2),
            "remote_addr": request.client.host if request.client else None,
            "request_id": request_id,
        },
    )
    return response


@app.on_event("startup")
def _startup() -> None:
    start_http_server(port=METRICS_PORT)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/process", response_model=None)
def process(request: Request):
    t0 = time.time()

    delay_ms = _draw_latency_ms()
    time.sleep(delay_ms / 1000)

    is_error = random.random() < ERROR_RATE
    status = "error" if is_error else "ok"
    duration = round((time.time() - t0) * 1000, 2)

    work_counter.add(1, {"status": status})
    work_latency.record(duration, {"status": status})

    if is_error:
        # Only failures get a second line — the access log already covers the
        # happy path, and duplicating it doubles log volume for nothing.
        logger.warning(
            "injected failure",
            extra={"request_id": request.state.request_id, "delay_ms": delay_ms},
        )
        return Response(content="boom", status_code=500)

    return {"status": "ok", "delay_ms": delay_ms}
