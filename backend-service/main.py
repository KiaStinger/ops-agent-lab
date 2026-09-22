import logging
import os
import random
import time

from fastapi import FastAPI, Response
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

# ── Logging ──────────────────────────────────────────────────────────────────
logger = logging.getLogger(__name__)
_handler = logging.StreamHandler()
_handler.setFormatter(jsonlogger.JsonFormatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(_handler)
logger.setLevel(logging.INFO)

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

# Extracts the W3C `traceparent` header sent by demo-service, so the server span
# created here becomes a CHILD of the caller's span instead of a new root trace.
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

        logger.info(
            "work processed",
            extra={
                "trace_id": trace_id,
                "status": status,
                "duration_ms": duration,
                "delay_ms": delay_ms,
            },
        )

        if is_error:
            return Response(content="boom", status_code=500)
        return {"status": "ok", "delay_ms": delay_ms}
