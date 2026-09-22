# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

An observability lab: one deliberately-misbehaving FastAPI service surrounded by a metrics + logs + traces stack. The point of the repo is the *wiring between the observability components*, not the application logic — `backend-service/main.py` exists only to emit signal.

`backend-service` (:8000) serves `GET /process`, which sleeps a random 20–400 ms and returns 500 with body `boom` on ~10% of requests. It is the only source of failure anywhere in the stack — nothing else breaks, and nothing breaks it. The knobs are `ERROR_RATE`, `MIN_DELAY_MS` and `MAX_DELAY_MS`, overridable from the shell (see `make chaos`).

The repo previously had a second service (`demo-service`) in front of it; it was removed deliberately to keep the stack legible. Its history is in git if cross-service tracing is ever wanted back — see "If a second service is added" below, because several things are pre-wired for it.

`PLAN.md` (Russian) is the original build plan and explains the intent behind each component. It is listed in `.gitignore` as personal notes, so it is local-only.

## Commands

A `Makefile` wraps everything — `make` with no target prints the command list plus every URL and what it is for.

```bash
make up            # build and start all 7 containers
make load          # continuous traffic (LOAD_DELAY=0.1 for ~10 rps)
make chaos / calm  # raise the error rate to 50% and back — stage an incident on demand
make open          # open the overview dashboard
make urls          # print every URL and whether it responds
make test / lint   # both run in a python:3.11-slim container
make rebuild SVC=prometheus   # REQUIRED after editing any service config — see below
make down          # stop everything
```

**Python 3.11 is required, not merely recommended.** The pinned `opentelemetry-exporter-otlp-proto-http` pulls in a protobuf build that fails to import on Python 3.14 (`TypeError: Metaclasses with custom tp_new are not supported`). `make test` and `make lint` therefore run in a container, which also matches CI exactly. Running pytest on a host 3.14 will not work.

Unit tests print a wall of `ConnectionError ... port 4318` at teardown — that is the span exporter failing to reach Tempo, not a test failure. Grep for the `N passed` line.

## Architecture — the parts that span multiple files

### Configs are baked into images, not bind-mounted

Every infra service (`prometheus/`, `loki/`, `promtail/`, `tempo/`, `alertmanager/`, `grafana/`) is its own build context with a short Dockerfile that `COPY`s its YAML into the image. This was a deliberate choice to avoid Docker Desktop file-sharing issues.

**Consequence:** editing a YAML and running `docker compose restart <svc>` does nothing. Use `make rebuild SVC=<svc>`. This is the most common way to lose time in this repo.

### Cross-references that fail silently

Three separate bugs in this repo's history were all the same shape: one config file naming something in another, with nothing validating the link. None of them errored — the feature just quietly did not exist. Check these when something is mysteriously empty:

| Reference | Where | Fails as |
|---|---|---|
| `matcherRegex: '"trace_id":\s*"(\w+)"'` | `grafana/provisioning/datasources/loki.yml` | No "View Trace in Tempo" link on log lines. The `\s*` is mandatory: python-json-logger emits `"trace_id": "…"` **with a space**. |
| `uid: prometheus` | `grafana/provisioning/datasources/prometheus.yml` | Service map panel errors with "Datasource prometheus was not found". `tempo.yml` references Prometheus by this uid; without it Grafana assigns a random one. |
| tag `ops-agent-lab` | both `grafana/dashboards/*.json` | The "Dashboards" dropdown in each dashboard's link bar goes empty. A new dashboard must carry the tag. |

### The service map is generated, not drawn

`tempo/tempo.yml` runs a `metrics_generator` with the `service-graphs` and `span-metrics` processors. It derives `traces_service_graph_*` and `traces_spanmetrics_*` from spans and remote-writes them to Prometheus, which needs `--web.enable-remote-write-receiver` in its `command:` to accept them. The `nodeGraph` panel at the top of the overview dashboard then queries Tempo with `queryType: serviceMap`.

Nothing hand-draws the topology; it is inferred from traces. With one service the map is `user → backend-service`, which is thin — the map earns its keep when there is more than one node.

Verify the pipeline end to end:

```bash
curl -s 'http://localhost:9090/api/v1/query?query=traces_service_graph_request_total'
```

Empty result means the generator, the remote-write flag, or the traffic is missing — in that order of likelihood.

### Structured access log, one line per request

An `@app.middleware("http")` in `main.py` emits a single JSON line per request: `method`, `path`, `status_code`, `duration_ms`, `remote_addr`, `request_id`, `trace_id`. Uvicorn's own plain-text access log is disabled with `--no-access-log` in the Dockerfile — leaving it on doubled every request with a line `| json` could not parse.

**Middleware order matters and is load-bearing.** The access-log middleware is registered *before* `FastAPIInstrumentor.instrument_app(app)`. Starlette makes the last-registered middleware outermost, so this ordering puts OTel on the outside, which means the span is still active when the middleware reads `trace_id`. Swap the two lines and `trace_id` silently becomes `None`.

The same line goes to two destinations: stdout (→ Promtail → Loki → Grafana) and `./logs/backend-service/access.log` on the host, via a `RotatingFileHandler` capped at 5 MB × 4 generations. The file exists so a human can `tail` it; the stdout copy is what the observability stack consumes. Note this duplication is a deliberate teaching aid, not standard practice — in containers, stdout alone is the 12-factor answer.

### Metric names: OTel side vs Prometheus side

`main.py` creates OTel instruments `work_requests_total` (counter) and `work_duration_ms` (histogram). The `PrometheusMetricReader` translates these; the histogram becomes `work_duration_ms_bucket` / `_sum` / `_count` in PromQL. Everything downstream — `prometheus/alerts.yml`, `grafana/dashboards/*.json` — queries the **Prometheus-side** names.

Every query is pinned to `job="backend-service"`. That label is attached by Prometheus at scrape time, not by the app. Keeping the filter is what makes adding a second service a non-event rather than a day of debugging double-counted graphs.

Metrics are served by a *separate* `prometheus_client.start_http_server` on port 9465, not by the FastAPI app on 8000.

### Dashboards rely on Prometheus being the *default* datasource

`overview.json` and `slo.json` reference no datasource uid for their PromQL panels — they resolve to whatever Grafana considers default, which works only because `prometheus.yml` sets `isDefault: true`. Removing that flag, or adding another default, silently empties every panel. (The service map panel is the exception: it names Tempo explicitly.)

### State is ephemeral

Neither `loki.yml` nor `tempo.yml` uses external storage, and `docker-compose.yml` declares **no named volumes**. Everything lives in the container writable layer, so any `docker compose down` or rebuild wipes all historical metrics, logs and traces. Rebuilding Prometheus mid-session resets the graphs — expect a gap.

### AlertManager is a black hole by design

`alertmanager/alertmanager.yml` routes everything to a receiver named `logs` with **no notifier configured**. Alerts fire and are visible at `:9090/alerts` and `:9093`, but nothing is ever sent anywhere.

Rules live in `prometheus/alerts.yml`, not in AlertManager — Prometheus decides *whether* something is wrong, AlertManager decides *who hears about it*. Three rules: `HighErrorRate` (>5% for 1m), `HighLatency` (p99 >350ms for 2m), `ServiceDown` (target unreachable 30s). The burn-rate alert described in `PLAN.md` Phase 6 was never implemented; burn rate exists only as an SLO dashboard panel.

### Deliberate failure injection

Do not "fix" the 10% error rate or the random sleep — they are the data source for every dashboard and alert.

Tests are deterministic rather than probabilistic: `ERROR_RATE` is read from a module global on every call, so `monkeypatch.setattr(main, "ERROR_RATE", 1.0)` forces the failure path, and the test env sets `ERROR_RATE=0` for the success path. Tests also patch `prometheus_client.start_http_server` before importing `main` (importing it otherwise binds the real metrics port), and set env vars before the import, because `main.py` reads them at module scope.

## If a second service is added

The stack is already shaped for it, and these are the points that matter:

- `prometheus/prometheus.yml` gets a second `job_name`; the `job` label separates the two services' identically-named metrics. Every existing query already filters by job, so nothing breaks.
- The caller needs `HTTPXClientInstrumentor().instrument()` **before** its client is constructed (injects `traceparent`), and the callee needs `FastAPIInstrumentor.instrument_app(app)` (extracts it). Get either wrong and you get two disconnected single-service traces instead of one tree — silently.
- CI and CD run a `matrix` over `SERVICES`; add one line to each.
- The service map will grow the new node by itself, with no config change.

## Current state

- Telemetry bootstrap in `main.py` (~35 lines of logging + OTel setup) was duplicated when there were two services. With one service the duplication is gone, but keep it in mind before adding another.
- Unfinished: burn-rate alert, exemplars (metric → trace jumps), named volumes, Helm chart, ArgoCD, minikube.
