import logging
import logging.handlers
import os
import pathlib
import random
import time
import uuid

from fastapi import FastAPI, Request, Response
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import start_http_server
from pythonjsonlogger import jsonlogger

SERVICE_NAME = os.getenv("SERVICE_NAME", "backend-service")
METRICS_PORT = int(os.getenv("METRICS_PORT", "9465"))
TEMPO_ENDPOINT = os.getenv("TEMPO_ENDPOINT", "http://tempo:4318/v1/traces")

# Failure injection knobs — this service is the one that actually misbehaves.
ERROR_RATE = float(os.getenv("ERROR_RATE", "0.1"))
MIN_DELAY_MS = int(os.getenv("MIN_DELAY_MS", "20"))
MAX_DELAY_MS = int(os.getenv("MAX_DELAY_MS", "400"))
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

# ── OpenTelemetry ─────────────────────────────────────────────────────────────
_resource = Resource.create({"service.name": SERVICE_NAME})

# Metrics: OTel SDK → Prometheus exporter (scraped by Prometheus on METRICS_PORT)
_reader = PrometheusMetricReader()
metrics.set_meter_provider(MeterProvider(resource=_resource, metric_readers=[_reader]))
meter = metrics.get_meter(__name__)
work_counter = meter.create_counter("work_requests_total")
work_latency = meter.create_histogram("work_duration_ms")

# Traces: OTel SDK → OTLP HTTP → Tempo
_tracer_provider = TracerProvider(resource=_resource)
_tracer_provider.add_span_processor(
    BatchSpanProcessor(OTLPSpanExporter(endpoint=TEMPO_ENDPOINT))
)
trace.set_tracer_provider(_tracer_provider)
tracer = trace.get_tracer(__name__)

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

    span_context = trace.get_current_span().get_span_context()
    logger.info(
        "access",
        extra={
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": round((time.time() - started) * 1000, 2),
            "remote_addr": request.client.host if request.client else None,
            "request_id": request_id,
            "trace_id": format(span_context.trace_id, "032x") if span_context.is_valid else None,
        },
    )
    return response


# Registered AFTER the middleware above so OTel's middleware sits on the outside.
# That ordering does two jobs: the span is still active when access_log reads the
# trace_id, and the W3C `traceparent` header sent by demo-service is extracted
# first — making this service's server span a CHILD of the caller's span.
FastAPIInstrumentor.instrument_app(app)


@app.on_event("startup")
def _startup() -> None:
    start_http_server(port=METRICS_PORT)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/process", response_model=None)
def process():
    t0 = time.time()

    with tracer.start_as_current_span("process") as span:
        delay_ms = random.randint(MIN_DELAY_MS, MAX_DELAY_MS)
        span.set_attribute("work.planned_delay_ms", delay_ms)
        time.sleep(delay_ms / 1000)

        is_error = random.random() < ERROR_RATE
        status = "error" if is_error else "ok"
        duration = round((time.time() - t0) * 1000, 2)
        trace_id = format(span.get_span_context().trace_id, "032x")

        work_counter.add(1, {"status": status})
        work_latency.record(duration, {"status": status})

        if is_error:
            # Only failures get a second line — the access log already covers
            # the happy path, and duplicating it doubles log volume for nothing.
            logger.warning(
                "injected failure",
                extra={"trace_id": trace_id, "delay_ms": delay_ms},
            )
            return Response(content="boom", status_code=500)

        return {"status": "ok", "delay_ms": delay_ms}
