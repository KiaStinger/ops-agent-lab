# ops-agent-lab

[![CI](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Docker Compose](https://img.shields.io/badge/docker-compose-2496ED?logo=docker&logoColor=white)](docker-compose.yml)

A production-style observability lab: one deliberately-misbehaving FastAPI service, and the full stack needed to understand what it is doing.
All **three pillars of observability** — metrics, logs, and traces — provisioned as code and up with a single `make up`.

---

## Why this project is different

Most junior DevOps portfolios show: *"I ran Prometheus and Grafana."*

| What most juniors have | What this project has |
|---|---|
| Metrics only | Metrics + logs + traces, correlated by `trace_id` |
| Grafana set up manually | Grafana provisioned as code — zero clicks |
| No alerts | Alert rules evaluated by Prometheus, routed by AlertManager |
| No SLO concept | SLO dashboard with error budget and burn rate |
| Unstructured logs | JSON access log, one line per request, searchable in Grafana |
| No CI/CD | GitHub Actions: lint → test → build → push to GHCR |

---

## Stack

| Tool | Version | Role |
|------|---------|------|
| FastAPI | 0.115 | The service under observation |
| OpenTelemetry SDK | 1.27 | Unified instrumentation (metrics + traces) |
| Prometheus | 2.53 | Metrics storage and alert evaluation |
| AlertManager | 0.27 | Alert routing, grouping, deduplication |
| Grafana Loki | 3.0 | Log storage |
| Promtail | 3.0 | Log shipping (reads Docker stdout) |
| Grafana Tempo | 2.5 | Trace storage + service-graph generation |
| Grafana | 11.1 | Dashboards over all three |

---

## Architecture

Two layers. On top, the application. Below, everything that watches it — and the three signals reach their stores by **three different mechanisms**, which is the detail most people miss.

```
                         ┌──────────────────────────────┐
     GET /process ─────► │  backend-service      :8000  │
                         │                              │
                         │  sleeps 20–400 ms at random  │
                         │  fails ~10% (ERROR_RATE)     │
                         │                              │
                         │  the ONLY thing that breaks  │
                         └──┬────────┬──────────┬───────┘
                            │        │          │
     ┌──────────────────────┘        │          └──────────────────┐
     │ Prometheus PULLS               │ prints to stdout           │ PUSHES spans
     │ :9465/metrics every 5s         │                            │ OTLP → :4318
     ▼                                ▼                            ▼
┌──────────────┐              ┌──────────────┐            ┌──────────────┐
│  Prometheus  │              │   Promtail   │            │    Tempo     │
│    :9090     │              │ Docker socket│            │    :3200     │
│   numbers    │              └──────┬───────┘            │ span trees   │
└──┬────────┬──┘                     │ push               │              │
   │        │                        ▼                    │ derives the  │
   │        │                 ┌──────────────┐            │ service map  │
   │        │                 │     Loki     │            └──────┬───────┘
   │        │                 │    :3100     │                   │
   │        │                 │    lines     │                   │
   │        │                 └──────┬───────┘                   │
   │        │                        │                           │
   │        ▼                        │                           │
   │  ┌──────────────┐               │                           │
   │  │ AlertManager │               │                           │
   │  │    :9093     │               │                           │
   │  └──────────────┘               │                           │
   │                                 │                           │
   └───────────────┬─────────────────┴───────────────────────────┘
                   ▼
          ┌──────────────────────────────────────────┐
          │            Grafana  :3000                 │
          │                                           │
          │  Stores nothing. Asks the three backends  │
          │  at the moment you open a panel.          │
          └──────────────────────────────────────────┘
```

**Why three mechanisms, not one:**

- **Prometheus pulls.** It scrapes `:9465/metrics` every 5 seconds. Because it initiates the call, a target that stops answering *is* the signal — that is how `ServiceDown` works at all.
- **Logs are passive.** The service just prints to stdout, exactly like any script, and knows nothing about Loki. Docker captures stdout to a file; Promtail reads it via the Docker socket and pushes to Loki. Swap Loki for anything else and no application code changes.
- **Traces are pushed.** A span describes an event that already finished — there is nothing to poll after the fact, so the service sends it as it completes.

**Why three stores, not one:** a metric is a number (bytes per sample, keep it for a year, but it can never tell you about one specific request); a log is text (hundreds of bytes per line, keep it for weeks, but it cannot tell you where the time went); a trace is a tree (answers *where*, but is useless if there is only one service). They do not overlap — each covers the others' blind spot.

---

## Quick start

**Prerequisites:** Docker (Docker Desktop or OrbStack), `make`

```bash
git clone https://github.com/KiaStinger/ops-agent-lab
cd ops-agent-lab
make up
```

Run `make` with no arguments for the full command list and every URL. The common ones:

| Command | What it does |
|---------|--------------|
| `make up` / `make down` | Start / stop the stack |
| `make load` | Continuous traffic until Ctrl-C |
| `make chaos` / `make calm` | Raise the error rate to 50% and back — stage an incident on demand |
| `make open` | Open the overview dashboard |
| `make urls` | Print every URL and whether it is responding |
| `make test` / `make lint` | Run in a Python 3.11 container, same as CI |
| `make rebuild SVC=prometheus` | Rebuild one service after editing its config |

| Service | URL | Notes |
|---------|-----|-------|
| Grafana | http://localhost:3000 | `admin` / `admin` (local dev only) |
| Prometheus | http://localhost:9090 | `/alerts` shows rule state |
| AlertManager | http://localhost:9093 | |
| Loki | http://localhost:3100 | |
| Tempo | http://localhost:3200 | |
| backend-service | http://localhost:8000 | `/process` is the endpoint; Swagger at `/docs` |

Grafana opens with datasources and dashboards already configured. Every dashboard carries a link bar to Prometheus, alerts, AlertManager and Loki Explore, so Grafana is the single entry point rather than six ports to memorise.

---

## Observability features

### Metrics — Prometheus + Grafana

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `work_requests_total` | Counter | `status` (ok/error), `job` | Total requests |
| `work_duration_ms` | Histogram | `status`, `job` | Request duration in milliseconds |

The `job` label is attached by Prometheus at scrape time, not by the application. Every dashboard panel and alert rule filters on it. That discipline looks redundant with one service and becomes essential the moment there are two: in Prometheus a time series is identified by name **plus** labels, so two services sharing a metric name is normal, and a query without the filter silently sums them.

**Demo Service Overview** shows the service map, request rate, error rate and latency percentiles (p50 / p95 / p99).

### Alerts — Prometheus evaluates, AlertManager routes

Rules live in `prometheus/alerts.yml`. AlertManager has no rules at all — its config is routing only.

| Alert | Condition | Severity |
|-------|-----------|----------|
| `HighErrorRate` | error rate > 5% for 1 min | warning |
| `HighLatency` | p99 > 350 ms for 2 min | warning |
| `ServiceDown` | target unreachable for 30 s | critical |

Prometheus decides *whether* something is wrong; AlertManager decides *who hears about it*, groups related alerts into one notification, deduplicates across replicas, and throttles repeats. Rule state at http://localhost:9090/alerts, delivered alerts at http://localhost:9093.

With the default 10% error rate, `HighErrorRate` fires on its own within a minute of starting traffic — nothing needs to be broken by hand.

> **Note:** The demo AlertManager receiver has no notifier configured, so alerts are visible in the UI but never sent. Production deployments add email, Slack or PagerDuty receivers in `alertmanager/alertmanager.yml`.

### Logs — structured access log → Loki

One JSON line per request, written to stdout and to `./logs/backend-service/access.log`:

```json
{
  "asctime": "2026-09-22 22:18:32,983",
  "levelname": "INFO",
  "message": "access",
  "method": "GET",
  "path": "/process",
  "status_code": 200,
  "duration_ms": 298.54,
  "remote_addr": "192.168.97.1",
  "request_id": "92bb682a",
  "trace_id": "c2f82960d4dbd9cc469ab86ab9d1d0b9"
}
```

Uvicorn's own plain-text access log is disabled — one parseable line beats two half-useful ones. In **Grafana → Explore → Loki**:

```logql
{container=~".*backend.*"} | json | status_code >= 500
```

Every line carries the `trace_id` of the request that produced it, which is what links logs to traces in both directions.

### Traces — Tempo + OpenTelemetry

Each request produces a span tree, exported via OTLP HTTP to Tempo. Expanding a log line in Grafana reveals a **View Trace in Tempo** link; from a span, Tempo jumps back to that trace's logs.

Tempo also runs a `metrics_generator` that derives service-graph metrics from spans and writes them to Prometheus. The **Service Map** panel at the top of the overview dashboard is drawn from those: nodes are services, arrows are calls, and nothing draws it by hand. Add a second service and it appears on the map by itself.

### SLO Dashboard

| SLO | Target |
|-----|--------|
| Availability | ≥ 99% successful requests |
| Latency | p95 < 300 ms |

Shows current SLI gauges, error budget remaining (%), and burn rate. Burn rate > 14.4 means the monthly error budget will be exhausted in under 2 days.

---

## CI/CD — GitHub Actions

| Workflow | Trigger | Steps |
|----------|---------|-------|
| `ci.yml` | Push / PR touching `backend-service/**` | Lint (`ruff`) → test (`pytest`) with pip caching |
| `cd.yml` | Push to `main` touching `backend-service/**` | Build → push to GHCR with `latest` and SHA tags |

Both run a `matrix` over the service list, so adding a second service costs one line per workflow rather than a copied job.

---

## Project structure

```
ops-agent-lab/
├── backend-service/          # The service under observation
│   ├── main.py               # OTel metrics + traces, JSON access log, failure injection
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── ruff.toml
│   ├── Dockerfile
│   └── tests/test_main.py
├── prometheus/               # Scrape config + alert rules
├── alertmanager/             # Routing only — no rules live here
├── loki/                     # Log storage
├── promtail/                 # Log shipping via Docker socket
├── tempo/                    # Trace storage + metrics_generator (service map)
├── grafana/
│   ├── provisioning/         # Datasources and dashboard provider, as code
│   └── dashboards/           # overview.json (+ service map), slo.json
├── .github/workflows/        # ci.yml, cd.yml
├── docker-compose.yml
└── Makefile                  # Every operation, plus every URL
```

---

## Design decisions

**Configs baked into Docker images** — each service `COPY`s its config in rather than bind-mounting it. Avoids Docker Desktop file-sharing issues and makes the stack portable. The cost: after editing a config you must rebuild (`make rebuild SVC=...`), because a restart will not pick it up.

**Grafana provisioning as code** — datasources and dashboards are YAML and JSON in the repo, copied into the Grafana image. Reproducible, reviewable in a pull request, and impossible to lose by deleting a container.

**One service, on purpose** — an earlier version had an edge service in front to make traces a two-node tree. It was removed because the extra hop cost more in comprehension than it bought in realism. Everything needed to add one back is documented in `CLAUDE.md`, and the `job`-label discipline in every query is what makes that a small change.

**`trace_id` in every log line** — the active span's trace ID is injected into each structured log. This is the key that links Loki and Tempo inside Grafana.

**Failure injection is configurable** — `ERROR_RATE`, `MIN_DELAY_MS` and `MAX_DELAY_MS` are env vars, so `make chaos` stages an incident on demand instead of waiting for chance.

**Healthchecks on every service** — each container defines a `healthcheck` and uses `depends_on: condition: service_healthy`, so startup is ordered and a broken dependency is obvious in `docker compose ps`.

---

## Roadmap

- [x] Grafana provisioning (dashboards as code)
- [x] AlertManager with alert rules
- [x] Structured JSON access log with Loki + trace correlation
- [x] Distributed traces with Tempo
- [x] Service map generated from traces
- [x] SLO dashboard with error budget and burn rate
- [x] GitHub Actions CI/CD with image push to GHCR
- [ ] Burn-rate alert (multi-window, multi-burn-rate)
- [ ] Exemplars — jump from a latency spike straight to the slow trace
- [ ] Named volumes so logs and traces survive a restart
- [ ] Helm chart for Kubernetes deployment
- [ ] GitOps with ArgoCD
