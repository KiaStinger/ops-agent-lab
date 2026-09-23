# ops-agent-lab

[![CI](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Docker Compose](https://img.shields.io/badge/docker-compose-2496ED?logo=docker&logoColor=white)](docker-compose.yml)

A production-style observability lab: one deliberately-misbehaving FastAPI service, and the stack needed to understand what it is doing.
Metrics, alerts, structured logs and SLOs — provisioned as code, up with a single `make up`.

---

## Why this project is different

Most junior DevOps portfolios show: *"I ran Prometheus and Grafana."*

| What most juniors have | What this project has |
|---|---|
| Metrics only | Metrics **and** structured logs, in one Grafana |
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
| OpenTelemetry SDK | 1.27 | Metric instrumentation |
| Prometheus | 2.53 | Metrics storage and alert evaluation |
| AlertManager | 0.27 | Alert routing, grouping, deduplication |
| Grafana Loki | 3.0 | Log storage |
| Promtail | 3.0 | Log shipping (reads Docker stdout) |
| Grafana | 11.1 | Dashboards over both |

---

## Architecture

Two layers. On top, the application. Below, everything that watches it — and the two signals reach their stores by **two different mechanisms**, which is the detail most people miss.

```
                    ┌──────────────────────────────┐
  GET /process ───► │  backend-service      :8000  │
                    │                              │
                    │  sleeps 20–400 ms at random  │
                    │  fails ~10% (ERROR_RATE)     │
                    │                              │
                    │  the ONLY thing that breaks  │
                    └──────┬───────────────┬───────┘
                           │               │
   ┌───────────────────────┘               └────────────┐
   │ Prometheus PULLS                       prints to   │
   │ :9465/metrics every 5s                 stdout      │
   ▼                                                    ▼
┌──────────────┐                              ┌──────────────┐
│  Prometheus  │                              │   Promtail   │
│    :9090     │                              │ Docker socket│
│   numbers    │                              └──────┬───────┘
└──┬────────┬──┘                                     │ push
   │        │ firing rules                           ▼
   │        ▼                               ┌──────────────┐
   │  ┌──────────────┐                      │     Loki     │
   │  │ AlertManager │                      │    :3100     │
   │  │    :9093     │                      │    lines     │
   │  └──────────────┘                      └──────┬───────┘
   │                                               │
   └────────────────────┬──────────────────────────┘
                        ▼
          ┌──────────────────────────────────────┐
          │           Grafana  :3000              │
          │                                       │
          │  Stores nothing. Asks both backends   │
          │  at the moment you open a panel.      │
          └──────────────────────────────────────┘
```

**Why two mechanisms, not one:**

- **Prometheus pulls.** It scrapes `:9465/metrics` every 5 seconds. Because it initiates the call, a target that stops answering *is* the signal — that is how `ServiceDown` works at all.
- **Logs are passive.** The service just prints to stdout, exactly like any script, and knows nothing about Loki. Docker captures stdout to a file; Promtail reads it via the Docker socket and pushes to Loki. Swap Loki for anything else and no application code changes.

**Why two stores, not one:** a metric is a number — bytes per sample, cheap to keep for a year, instant to graph, but it can never tell you about one specific request. A log is text — hundreds of bytes per line, kept for weeks, and it can. Neither can do the other's job, which is why they are stored separately.

A third pillar, distributed tracing, answers *where inside a request* the time went. It was built here and then removed: with a single service a trace is one span, which says nothing a metric doesn't. `CLAUDE.md` documents exactly what to restore if a second service ever arrives.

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
| `make wipe` | Stop and delete stored metrics/logs — needed after changing metric labels |
| `make load` | Continuous traffic until Ctrl-C |
| `make chaos` | Stage an ERROR incident — 50% of requests fail |
| `make slow` | Stage a LATENCY incident — the tail gets fatter and slower |
| `make calm` | Back to normal |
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

**Demo Service Overview** shows request rate, error rate and latency percentiles (p50 / p95 / p99).

### Alerts — Prometheus evaluates, AlertManager routes

Rules live in `prometheus/alerts.yml`. AlertManager has no rules at all — its config is routing only.

| Alert | Condition | Severity |
|-------|-----------|----------|
| `HighErrorRate` | error rate > 5% for 1 min | warning |
| `HighLatency` | p95 > 500 ms (the SLO) for 5 min | warning |
| `ServiceDown` | target unreachable for 30 s | critical |

Prometheus decides *whether* something is wrong; AlertManager decides *who hears about it*, groups related alerts into one notification, deduplicates across replicas, and throttles repeats. Rule state at http://localhost:9090/alerts, delivered alerts at http://localhost:9093.

With the default 10% error rate, `HighErrorRate` fires on its own within a minute of starting traffic — nothing needs to be broken by hand.

Each rule carries a `runbook_url` annotation pointing at [`runbooks/`](runbooks/) — a document per alert saying what it means, how to assess scope, and what to do first. The rule this enforces: **an alert nobody can write a runbook for is an alert that should not be waking anyone up.**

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
  "request_id": "92bb682a"
}
```

Uvicorn's own plain-text access log is disabled — one parseable line beats two half-useful ones. In **Grafana → Explore → Loki**:

```logql
{container=~".*backend.*"} | json | status_code >= 500
```

Each line carries a `request_id`, so a single request can be followed across every line it produced.

### SLO Dashboard

| SLO | Target |
|-----|--------|
| Availability | ≥ 99% successful requests |
| Latency | p95 ≤ 500 ms |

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
│   ├── main.py               # OTel metrics, JSON access log, failure injection
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── ruff.toml
│   ├── Dockerfile
│   └── tests/test_main.py
├── prometheus/               # Scrape config + alert rules
├── alertmanager/             # Routing only — no rules live here
├── loki/                     # Log storage
├── promtail/                 # Log shipping via Docker socket
├── grafana/
│   ├── provisioning/         # Datasources and dashboard provider, as code
│   └── dashboards/           # overview.json, slo.json
├── runbooks/                 # One per alert — what to do when it fires
├── .github/workflows/        # ci.yml, cd.yml
├── docker-compose.yml
└── Makefile                  # Every operation, plus every URL
```

---

## Design decisions

**Configs baked into Docker images** — each service `COPY`s its config in rather than bind-mounting it. Avoids Docker Desktop file-sharing issues and makes the stack portable. The cost: after editing a config you must rebuild (`make rebuild SVC=...`), because a restart will not pick it up.

**Grafana provisioning as code** — datasources and dashboards are YAML and JSON in the repo, copied into the Grafana image. Reproducible, reviewable in a pull request, and impossible to lose by deleting a container.

**One service, and no tracing** — earlier versions had an edge service in front and a Tempo backend behind, so traces formed a two-node tree. Both were removed: the extra service was a prop, and with one service a trace is a single span that says nothing a metric doesn't. What it cost in impressiveness it bought back in a stack you can hold in your head. `CLAUDE.md` documents exactly what to restore, and the `job`-label filter kept in every query is what makes that a small change rather than a rewrite.

**Keeping the `job` filter anyway** — every query names `job="backend-service"` even though there is only one job. In Prometheus a series is identified by name *plus* labels, so a second service sharing these metric names is normal and would silently double every graph. The filter is the cheap insurance.

**Failure injection is configurable, and shaped like reality** — latency is a fast body (15–70 ms) plus a slow tail (150–600 ms on 8% of requests), the shape every service with a cache has. A flat distribution, which is what this used to be, has no tail, so no percentile threshold can separate a healthy day from a bad one. Every knob is an env var, so `make chaos` (errors) and `make slow` (latency) stage the two different kinds of incident on demand.

**Alert thresholds derived from measurement, not taste** — healthy p95 is ~350 ms, so the latency SLO is 500 ms and the alert fires at exactly that: the promise being broken. The previous threshold sat *below* the healthy p95 and therefore fired permanently, which is how monitoring dies.

**Healthchecks on every service** — each container defines a `healthcheck` and uses `depends_on: condition: service_healthy`, so startup is ordered and a broken dependency is obvious in `docker compose ps`.

---

## Roadmap

- [x] Grafana provisioning (dashboards as code)
- [x] AlertManager with alert rules
- [x] Structured JSON access log shipped to Loki
- [x] Runbooks linked from every alert
- [x] SLO dashboard with error budget and burn rate
- [x] GitHub Actions CI/CD with image push to GHCR
- [x] Latency alert threshold derived from the SLO
- [ ] Burn-rate alert (multi-window, multi-burn-rate)
- [ ] Explicit named volumes — anonymous ones exist (the base images declare `VOLUME`) but accumulate on every recreate
- [ ] Distributed tracing, if a second service is added
- [ ] Helm chart for Kubernetes deployment
- [ ] GitOps with ArgoCD
