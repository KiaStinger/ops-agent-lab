# ops-agent-lab

[![CI](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Docker Compose](https://img.shields.io/badge/docker-compose-2496ED?logo=docker&logoColor=white)](docker-compose.yml)

A production-style observability lab built on FastAPI, Prometheus, Grafana, Loki, and Tempo.  
Implements all **three pillars of observability** — metrics, logs, and traces — across **two communicating services**, in a single `docker compose up`.

---

## Why this project is different

Most junior DevOps portfolios show: *"I ran Prometheus and Grafana."*

| What most juniors have | What this project has |
|---|---|
| Metrics only | Metrics + Logs + Traces (full triad) |
| One service — traces are a single span | Two services — traces are a real tree, latency is attributable |
| Grafana set up manually | Grafana provisioned as code — zero clicks |
| No alerts | AlertManager with real alert rules |
| No SLO concept | SLO dashboard with error budget and burn rate |
| No CI/CD | GitHub Actions: lint → test → build → push |

---

## Stack

| Tool | Version | Role |
|------|---------|------|
| FastAPI | 0.115 | Both microservices (edge + backend) |
| OpenTelemetry SDK | 1.27 | Unified instrumentation (metrics + traces) |
| Prometheus | 2.53 | Metrics collection and alert evaluation |
| AlertManager | 0.27 | Alert routing and deduplication |
| Grafana Loki | 3.0 | Log aggregation |
| Grafana Tempo | 2.5 | Distributed tracing backend |
| Grafana | 11.1 | Unified dashboards — metrics, logs, traces |
| Promtail | 3.0 | Log collection agent (Docker socket) |

---

## Architecture

```
                        HTTP client
                             │ GET /work
                             ▼
     ┌──────────────────────────────────────────────────────┐
     │  demo-service :8000  —  the edge                      │
     │  calls backend and mirrors its status                 │
     │  records the user-facing SLI (counter + histogram)    │
     │  httpx injects W3C `traceparent` on the way out ──────┼──┐
     └──────────────────────────────────────────────────────┘  │ GET /process
                                                               ▼
     ┌──────────────────────────────────────────────────────────┐
     │  backend-service :8001  —  the misbehaver                 │
     │  sleeps 20–400 ms at random, fails ~10% (ERROR_RATE)      │
     │  reads `traceparent` → its span is a CHILD of the edge    │
     └──────────────────────────────────────────────────────────┘

  Both services emit the same three signals:

    metrics :9464 / :9465        traces → OTLP :4318        JSON logs → stdout
            │                            │                          │
            ▼                            ▼                          ▼
    ┌──────────────┐            ┌──────────────┐          ┌──────────────────┐
    │  Prometheus  │            │    Tempo     │          │    Promtail      │
    │    :9090     │            │    :3200     │          │ (Docker socket)  │
    └──────┬───────┘            └──────┬───────┘          └────────┬─────────┘
           │ alerts                    │                           │ push
           ▼                           │                           ▼
    ┌──────────────┐                   │                   ┌──────────────┐
    │ AlertManager │                   │                   │     Loki     │
    │    :9093     │                   │                   │    :3100     │
    └──────────────┘                   │                   └──────┬───────┘
                                       │                          │
                    ┌──────────────────▼──────────────────────────▼─────┐
                    │                  Grafana :3000                     │
                    │  Dashboards: Demo Service Overview · SLO Dashboard │
                    │  Explore: Loki ⇄ Tempo, linked both ways by        │
                    │           trace_id — from either service's logs    │
                    └────────────────────────────────────────────────────┘
```

**Data flow in detail:**
1. Client calls `GET /work` on demo-service
2. demo-service opens a span and calls `backend-service/process`; the instrumented httpx client attaches the `traceparent` header
3. backend-service extracts that header, so its server span joins the *same* trace as a child — one trace now spans two services
4. Each service records its own metric and writes a structured JSON log line carrying the shared `trace_id`
5. Prometheus scrapes both services every 5 seconds, telling them apart by the `job` label
6. Spans are exported to Tempo via OTLP HTTP; Promtail ships stdout to Loki via the Docker socket
7. Grafana queries all three backends, correlated by `trace_id` in both directions

A healthy trace is **9 spans across 2 services**:

```
[demo-service]  GET /work            218ms  SERVER
  [demo-service]  work               216ms  INTERNAL
    [demo-service]  GET              214ms  CLIENT     ← httpx
      [backend-service] GET /process 212ms  SERVER     ← context propagated
        [backend-service] process    210ms  INTERNAL   ← the actual work
```

That nesting is the whole point: of the 218 ms a user waited, 214 ms was spent waiting on the backend, and 210 ms of that was the backend's own work. Latency becomes *attributable* instead of merely visible.

---

## Quick start

**Prerequisites:** Docker (Docker Desktop or OrbStack)

```bash
git clone https://github.com/KiaStinger/ops-agent-lab
cd ops-agent-lab
docker compose up --build -d
```

All services include healthchecks and `restart: unless-stopped`.  
Grafana opens with datasources and dashboards already configured — no manual setup needed.

A `Makefile` wraps the common operations — run `make` with no arguments to list them:

| Command | What it does |
|---------|--------------|
| `make up` / `make down` | Start / stop the stack |
| `make open` | Open the overview dashboard |
| `make load` | Continuous traffic until Ctrl-C |
| `make chaos` / `make calm` | Raise the backend error rate to 50% and back — stage an incident on demand |
| `make test` / `make lint` | Run both suites in a Python 3.11 container |
| `make rebuild SVC=prometheus` | Rebuild one service after editing its config |

Every dashboard also carries a link bar (top right) to Prometheus, alert state, AlertManager, Loki Explore and Swagger, so Grafana works as the single entry point rather than a set of ports to memorise.

| Service | URL | Notes |
|---------|-----|-------|
| Grafana | http://localhost:3000 | `admin` / `admin` (local dev only) |
| Prometheus | http://localhost:9090 | |
| AlertManager | http://localhost:9093 | |
| Loki | http://localhost:3100 | |
| Tempo | http://localhost:3200 | |
| demo-service | http://localhost:8000 | Edge — send traffic here. Swagger UI at `/docs` |
| backend-service | http://localhost:8001 | Called by the edge; usually no need to hit directly |

### Generate traffic

```bash
# Single request
curl http://localhost:8000/work

# Load test — watch dashboards update in real time
for i in $(seq 1 200); do curl -s http://localhost:8000/work > /dev/null; done
```

---

## Observability features

### Metrics — Prometheus + Grafana

Both services expose the same custom metrics via OpenTelemetry → Prometheus exporter:

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `work_requests_total` | Counter | `status` (ok/error), `job` | Total requests |
| `work_duration_ms` | Histogram | `status`, `job` | Request duration in milliseconds |

The metric *names* are identical across services — what separates them is the `job` label Prometheus attaches at scrape time. This is deliberate: in Prometheus a time series is identified by name **plus** labels, so per-service metric prefixes are an anti-pattern that stops working the moment you have ten services.

The practical consequence: **every query must filter by job.** A bare `sum(work_requests_total)` double-counts, since each request is recorded once at the edge and once at the backend. All dashboard panels and alert rules are pinned to `job="demo-service"` — the edge is what users actually experience.

**Demo Service Overview** dashboard shows request rate (RPS), error rate (%), and latency percentiles (p50 / p95 / p99).

### Alerts — Prometheus + AlertManager

Four alert rules defined in `prometheus/alerts.yml`:

| Alert | Condition | Severity |
|-------|-----------|----------|
| `HighErrorRate` | edge error rate > 5% for 1 min | warning |
| `HighLatency` | edge p99 > 350 ms for 2 min | warning |
| `ServiceDown` | demo-service unreachable for 30 s | critical |
| `BackendDown` | backend-service unreachable for 30 s | critical |

View alert state at http://localhost:9090/alerts  
AlertManager UI at http://localhost:9093

> **Note:** The demo AlertManager is configured to log alerts only (no external notifications). Production deployments should add email, Slack, or PagerDuty receivers in `alertmanager/alertmanager.yml`.

### Logs — Loki + Promtail + Grafana

Every request produces a structured JSON log line:

```json
{
  "asctime": "2026-05-18 21:11:17",
  "levelname": "INFO",
  "message": "request handled",
  "request_id": "07492782",
  "trace_id": "e0e1394dba8b331a57cca3ece8e40ca5",
  "status": "ok",
  "duration_ms": 389.13
}
```

Promtail collects logs via the Docker socket and pushes to Loki.  
In **Grafana → Explore → Loki**, filter with LogQL:

```logql
{container=~".*service.*"} | json | status = "error"
```

The `.*service.*` matcher covers both containers, so a single query shows the edge's view and the backend's view of the same failures side by side.

The `trace_id` field links directly to Tempo — click **View Trace in Tempo** from any log line.

### Traces — Tempo + OpenTelemetry + Grafana

Each `/work` request produces a **9-span trace spanning both services**, exported via OTLP HTTP to Tempo. In **Grafana → Explore → Tempo**, browse traces by service name or paste a trace ID.

The join between the services is the W3C `traceparent` header, and it works because of two lines that look like boilerplate:

- demo-service calls `HTTPXClientInstrumentor().instrument()` **before** building its client — this injects the header on outgoing calls
- backend-service calls `FastAPIInstrumentor.instrument_app(app)` — this extracts it, making its server span a child rather than a new root

Break either and nothing errors; you just silently get two disconnected single-service traces instead of one tree.

Trace-to-logs correlation is pre-configured in both directions: clicking a span jumps to the matching Loki logs filtered by that `trace_id`, and any log line — from *either* service — offers **View Trace in Tempo**.

### SLO Dashboard

Two SLOs defined and tracked:

| SLO | Target | PromQL |
|-----|--------|--------|
| Availability | ≥ 99% successful requests | `sum(rate(work_requests_total{job="demo-service",status="ok"}[1h])) / sum(rate(work_requests_total{job="demo-service"}[1h]))` |
| Latency | p95 < 300 ms | `histogram_quantile(0.95, rate(work_duration_ms_bucket{job="demo-service"}[1h]))` |

SLOs are measured at the **edge**, because that is the latency and error rate a user actually experiences — a backend that is fast but unreachable is still a bad minute for the user.

The **SLO Dashboard** shows current SLI gauges, error budget remaining (%), and burn rate.  
Burn rate > 14.4 means the monthly error budget will be exhausted in under 2 days.

---

## CI/CD — GitHub Actions

| Workflow | Trigger | Steps |
|----------|---------|-------|
| `ci.yml` | Push / PR touching either service | Lint (`ruff`) → test (`pytest`) with pip caching |
| `cd.yml` | Push to `main` touching either service | Build → push to GHCR with `latest` and SHA tags |

Both workflows run a `matrix` over `[demo-service, backend-service]`, so the two services are linted, tested, built, and published independently — and adding a third service costs one line per matrix.

---

## Project structure

```
ops-agent-lab/
├── demo-service/             # Edge: calls backend, records the user-facing SLI
│   ├── main.py               # OTel metrics + traces + JSON logging + httpx client
│   ├── requirements.txt      # Production dependencies
│   ├── requirements-dev.txt  # pytest, httpx, ruff
│   ├── ruff.toml             # Linter config
│   ├── Dockerfile
│   ├── .dockerignore
│   └── tests/
│       └── test_main.py
├── backend-service/          # Where latency and failures originate
│   ├── main.py               # Same telemetry bootstrap + the failure injection
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── ruff.toml
│   ├── Dockerfile
│   ├── .dockerignore
│   └── tests/
│       └── test_main.py
├── prometheus/
│   ├── prometheus.yml        # Scrape config + alertmanager endpoint
│   ├── alerts.yml            # Alert rules: HighErrorRate, HighLatency, ServiceDown
│   └── Dockerfile
├── alertmanager/
│   ├── alertmanager.yml      # Route config (log-only for demo)
│   └── Dockerfile
├── loki/
│   ├── loki.yml              # Single-node local storage config
│   └── Dockerfile
├── promtail/
│   ├── promtail.yml          # Docker socket log collection
│   └── Dockerfile
├── tempo/
│   ├── tempo.yml             # OTLP receiver + local storage
│   └── Dockerfile
├── grafana/
│   ├── Dockerfile
│   ├── provisioning/
│   │   ├── datasources/      # Prometheus, Loki, Tempo — auto-configured
│   │   └── dashboards/       # Dashboard provider config
│   └── dashboards/
│       ├── overview.json     # RPS / latency / error rate
│       └── slo.json          # SLO gauges + error budget + burn rate
├── .github/
│   └── workflows/
│       ├── ci.yml            # Lint + test on every push
│       └── cd.yml            # Build + push image on main
├── .gitignore
├── LICENSE
└── docker-compose.yml        # Full stack: 7 services with healthchecks
```

---

## Design decisions

**Configs baked into Docker images** — all services use `COPY` in their Dockerfile instead of bind mounts. This avoids Docker Desktop file-sharing permission issues and makes the stack fully portable across machines.

**Grafana provisioning as code** — datasources and dashboards are provisioned via YAML files copied into the Grafana image. The stack is fully reproducible: `docker compose up` gives you a working Grafana with dashboards, with zero manual clicks.

**OpenTelemetry SDK for both metrics and traces** — a single instrumentation library covers two observability pillars. Metrics are exported via the Prometheus exporter; traces are exported via OTLP HTTP to Tempo.

**`trace_id` in every log line** — the active OTel span's trace ID is injected into each structured log. This is the key that enables jumping between Loki logs and Tempo traces inside Grafana.

**Healthchecks on every service** — each container defines a `healthcheck` and uses `depends_on: condition: service_healthy` for critical dependencies. Services restart automatically with `restart: unless-stopped`.

**Two services instead of one** — a single-service trace is one span, which proves nothing about distributed tracing. Splitting the work so that failures and latency live *behind* a network hop is what makes a trace a tree and turns "the request was slow" into "the request spent 96% of its time waiting on backend-service".

**Failure injection is configurable, not hardcoded** — `ERROR_RATE`, `MIN_DELAY_MS` and `MAX_DELAY_MS` are env vars on `backend-service` in `docker-compose.yml`. Raise `ERROR_RATE` to trigger alerts on demand instead of waiting for chance.

**Shared telemetry setup is duplicated, not abstracted** — both `main.py` files repeat the same ~35 lines of logging and OTel bootstrap. Sharing it would mean moving the Docker build context to the repo root; keeping each service a self-contained build context is the more common real-world trade-off.

---

## Roadmap

- [x] Grafana provisioning (dashboards as code)
- [x] AlertManager with alert rules
- [x] Structured logs with Loki + trace correlation
- [x] Distributed traces with Tempo
- [x] SLO dashboard with error budget and burn rate
- [x] GitHub Actions CI/CD with image push to GHCR
- [x] Second service — cross-service trace propagation, multi-target scraping
- [ ] Burn-rate alert (multi-window, multi-burn-rate)
- [ ] Exemplars — jump from a latency spike straight to the slow trace
- [ ] Named volumes so logs and traces survive a restart
- [ ] Helm chart for Kubernetes deployment
- [ ] GitOps with ArgoCD
- [ ] Kubernetes deployment on local minikube
