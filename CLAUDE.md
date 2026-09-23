# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

An observability lab: one deliberately-misbehaving FastAPI service, plus metrics and logs. The point of the repo is the *wiring between the observability components*, not the application logic — `backend-service/main.py` exists only to emit signal.

`backend-service` (:8000) serves `GET /process`. It fails ~10% of the time (`boom`, 500) and its latency is a fast body plus a slow tail — 15–70 ms for most requests, 150–600 ms for the 8% that take the slow path. That shape is deliberate: a flat distribution has no tail, and no percentile threshold can then distinguish a healthy day from a bad one.

It is the only source of failure anywhere in the stack — nothing else breaks, and nothing breaks it. Knobs (`ERROR_RATE`, `FAST_MIN_MS`, `FAST_MAX_MS`, `TAIL_RATE`, `TAIL_MIN_MS`, `TAIL_MAX_MS`) are shell-overridable: `make chaos` stages an error incident, `make slow` a latency one, `make calm` restores both.

Six containers: the service, Prometheus, AlertManager, Promtail, Loki, Grafana.

The repo previously had a second service and a Tempo tracing backend. Both were removed deliberately — the second service was a prop that existed only to make traces a two-node tree, and with one service a trace is a single span that says nothing a metric doesn't. Their history is in git; see "If tracing comes back" below.

`PLAN.md`, if present locally, is the author's original build plan. It is gitignored and **out of date** — it describes a Tempo tracing phase that was built and later removed. Trust this file and `README.md` over it.

## Commands

A `Makefile` wraps everything — `make` with no target prints the command list plus every URL and what it is for.

```bash
make up            # build and start all 6 containers
make load          # continuous traffic (LOAD_DELAY=0.1 for ~10 rps)
make chaos / calm  # raise the error rate to 50% and back — stage an incident on demand
make open          # open the overview dashboard
make urls          # print every URL and whether it responds
make test / lint   # run in a python:3.11-slim container, same as CI
make rebuild SVC=prometheus   # REQUIRED after editing any service config — see below
make down          # stop everything
```

`make test` runs in a container to match CI, but the suite also runs on a modern host Python directly (`pip install -r requirements.txt -r requirements-dev.txt && pytest tests/`). That was not true while the OTLP trace exporter was a dependency — it pulled a protobuf build that fails to import on Python 3.14.

## Architecture — the parts that span multiple files

### Configs are baked into images, not bind-mounted

Every infra service (`prometheus/`, `loki/`, `promtail/`, `alertmanager/`, `grafana/`) is its own build context with a short Dockerfile that `COPY`s its YAML into the image. Deliberate: avoids Docker Desktop file-sharing issues and keeps the stack portable.

**Consequence:** editing a YAML and running `docker compose restart <svc>` does nothing. Use `make rebuild SVC=<svc>`. This is the most common way to lose time in this repo.

### Things that fail silently

Every defect found in this repo so far has been silent — no error, no log line, just a wrong number or a missing feature. Check these first when something looks off:

| What | Where | Fails as |
|---|---|---|
| `sum()` on **both** sides of a division | every ratio query in `grafana/dashboards/*.json` and `prometheus/alerts.yml` | **Silently returns exactly 1.** `rate(m{status="error"}) / rate(m)` looks right but the denominator keeps its `status` label, so PromQL matches series pairwise and the expression reduces to `error/error`. Error Rate read 100% and `HighErrorRate` fired on a single error. Rule of thumb: if a division's two sides can have different label sets, aggregate both. |
| `sum by (le)` before `histogram_quantile` | percentile queries | One line per `status` instead of one overall percentile. |
| `isDefault: true` | `grafana/provisioning/datasources/prometheus.yml` | Every dashboard panel empties. Panels carry no datasource uid and resolve to the default. |
| tag `ops-agent-lab` | both `grafana/dashboards/*.json` | The "Dashboards" dropdown in each dashboard's link bar goes empty. A new dashboard must carry the tag. |

### Histogram buckets are tuned to the latency profile

A histogram stores per-bucket counts, so `histogram_quantile` can only interpolate *within* the bucket a percentile lands in. `main.py` sets explicit boundaries via an OTel `View`, tight through the fast body (10–70 ms) so p50 is precise and spread across the tail (150–1000 ms) so p95 and p99 mean something. SDK defaults would collapse the entire fast body into one bucket.

**Changing `TAIL_*` or `FAST_*` requires revisiting those boundaries**, and the change needs `make wipe` (see below) or old and new bucket series merge in the TSDB.

### Structured access log, one line per request

An `@app.middleware("http")` in `main.py` emits a single JSON line per request: `method`, `path`, `status_code`, `duration_ms`, `remote_addr`, `request_id`. Uvicorn's own plain-text access log is disabled with `--no-access-log` in the Dockerfile — leaving it on doubled every request with a line `| json` could not parse.

The same line goes to two destinations: stdout (→ Promtail → Loki → Grafana) and `./logs/backend-service/access.log` on the host, via a `RotatingFileHandler` capped at 5 MB × 4 generations. The file exists so a human can `tail` it; the stdout copy is what the stack consumes. Note this duplication is a teaching aid, not standard practice — in containers, stdout alone is the 12-factor answer. `LOG_DIR=""` disables the file handler (the test env does this).

### Metric names: OTel side vs Prometheus side

`main.py` creates OTel instruments `work_requests_total` (counter) and `work_duration_ms` (histogram) and exposes them through `PrometheusMetricReader`. The histogram becomes `work_duration_ms_bucket` / `_sum` / `_count` in PromQL. Everything downstream — `prometheus/alerts.yml`, `grafana/dashboards/*.json` — queries the **Prometheus-side** names.

Metrics are served by a *separate* `prometheus_client.start_http_server` on port 9465, not by the FastAPI app on 8000.

Every query is pinned to `job="backend-service"`. That label is attached by Prometheus at scrape time, not by the app. It is redundant with one service and deliberately kept: in Prometheus a series is identified by name **plus** labels, so a second service sharing these metric names is normal, and a query without the filter would silently sum both.

### State is ephemeral

`docker-compose.yml` declares no volumes, but that does **not** mean state is discarded. The `prom/prometheus` and `grafana/loki` base images declare `VOLUME` in their Dockerfiles, so Docker creates an *anonymous* volume per container. It survives `docker compose up --force-recreate` and plain `docker compose down`, and a fresh one accumulates on every recreate (`docker volume ls` grows without bound).

Only `make wipe` (`docker compose down -v`) actually wipes. This matters when changing anything that alters a metric's label set — new histogram bucket boundaries, say — because the old series linger in the TSDB and instant queries merge them with the new ones for the length of the lookback window, producing nonsense (a p99 of 10000 ms was how this was discovered). After such a change: `make wipe && make up`.

### AlertManager is a black hole by design

`alertmanager/alertmanager.yml` routes everything to a receiver named `logs` with **no notifier configured**. Alerts fire and are visible at `:9090/alerts` and `:9093`, but nothing is ever sent anywhere.

Every rule carries a `runbook_url` annotation pointing at `runbooks/`; a new rule without one is incomplete.

Rules live in `prometheus/alerts.yml`, not in AlertManager — Prometheus decides *whether* something is wrong, AlertManager decides *who hears about it*. Three rules: `HighErrorRate` (>5% for 1m), `HighLatency` (p95 >500ms for 5m), `ServiceDown` (target unreachable 30s). The latency threshold IS the SLO — measured healthy p95 is ~350 ms, giving ~30% headroom. Do not lower it without re-measuring; the previous 350 ms threshold sat below healthy p95 and fired permanently. A burn-rate alert is on the roadmap and not implemented; burn rate exists only as an SLO dashboard panel.

### Deliberate failure injection

Do not "fix" the 10% error rate or the random sleep — they are the data source for every dashboard and alert.

Tests are deterministic rather than probabilistic: `ERROR_RATE` is read from a module global on every call, so `monkeypatch.setattr(main, "ERROR_RATE", 1.0)` forces the failure path, and the test env sets `ERROR_RATE=0` for the success path. Tests also patch `prometheus_client.start_http_server` before importing `main` (importing it otherwise binds the real metrics port), and set env vars before the import, because `main.py` reads them at module scope.

## If tracing comes back

Tempo, the OTel trace exporter, the Loki→Tempo derived field and the service-map panel were all removed together. Restoring them means:

- A Tempo container plus `TracerProvider` / `BatchSpanProcessor` / `OTLPSpanExporter` in `main.py`, and `FastAPIInstrumentor.instrument_app(app)`.
- Register `instrument_app` **after** the access-log middleware. Starlette makes the last-registered middleware outermost, so this ordering keeps OTel outside and the span active when the middleware reads `trace_id`. Reversed, `trace_id` silently becomes `None`.
- The Loki derived field regex must be `'"trace_id":\s*"(\w+)"'`. The `\s*` is mandatory — python-json-logger emits `"trace_id": "…"` with a space, and without it the "View Trace in Tempo" link never appears and nothing errors.
- The service map needs Tempo's `metrics_generator` (`service-graphs`, `span-metrics` processors) remote-writing to Prometheus, which needs `--web.enable-remote-write-receiver` in its `command:`. Tempo references Prometheus by uid, so `uid: prometheus` must stay pinned.
- Tracing only earns its keep with two or more services; with one, a trace is a single span.

## If a second service is added

- `prometheus/prometheus.yml` gets a second `job_name`. Every existing query already filters by `job`, so nothing breaks.
- CI and CD run a `matrix` over `SERVICES` in the Makefile and the workflows; add one line to each.
- The telemetry bootstrap in `main.py` (~25 lines) would be duplicated. That was the previous arrangement and was accepted deliberately, since each service is its own Docker build context.

## Current state

Unfinished: burn-rate alert, exemplars, explicit named volumes (anonymous ones exist but accumulate), Helm chart, ArgoCD, minikube.
