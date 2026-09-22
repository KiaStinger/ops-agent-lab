# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

An observability lab: two small FastAPI services surrounded by a full metrics + logs + traces stack. The point of the repo is the *wiring between the observability components*, not the application logic — both services exist only to emit signal.

- **`demo-service`** (:8000) is the edge. It receives `/work`, calls the backend over HTTP, and records the user-facing metric. It contains no latency or failure logic of its own.
- **`backend-service`** (:8001) is where misbehaviour lives: `/process` sleeps a random 20–400 ms and fails ~10% of the time, tunable via the `ERROR_RATE` / `MIN_DELAY_MS` / `MAX_DELAY_MS` env vars in `docker-compose.yml`.

The split exists so traces have something to show. With a single service a trace is one span and proves nothing; here a trace is a tree across two services, and the "where is the time going" question has a real answer.

`PLAN.md` (Russian) is the original phase-by-phase build plan and explains the intent behind each component — it is the best source for *why* a piece exists. Note it is listed in `.gitignore` ("personal planning notes, not for GitHub"), so it is local-only and will never appear in the repo once git is initialized. `README.md` is the portfolio-facing description.

## Commands

A `Makefile` at the repo root wraps all of the below — `make` with no target lists them, and `make rebuild SVC=<service>` handles the baked-config rebuild described later. The raw commands:

All stack commands run from the repo root; all Python commands run from a service directory.

```bash
# Bring up the whole stack (7 services)
docker compose up --build -d

# Rebuild ONE service after editing its config — see "Configs are baked in" below
docker compose up -d --build prometheus

docker compose logs -f demo-service
docker compose down             # no named volumes exist — this destroys all Loki/Tempo data

# Generate traffic
curl http://localhost:8000/work
for i in $(seq 1 200); do curl -s http://localhost:8000/work > /dev/null; done
```

```bash
cd demo-service                 # or: cd backend-service — same commands, each is self-contained

pip install -r requirements.txt -r requirements-dev.txt
ruff check .                    # ruff.toml lives per-service, not at repo root
pytest tests/ -v --tb=short
pytest tests/test_main.py::test_work_propagates_backend_failure -v    # single test

uvicorn main:app --reload       # local run; span export to `tempo` will fail noisily (harmless)
```

**Python 3.11 is required, not merely recommended.** The pinned `opentelemetry-exporter-otlp-proto-http` pulls in a protobuf build that fails to import on Python 3.14 (`TypeError: Metaclasses with custom tp_new are not supported`). If the host has no 3.11, run the suite in a container instead — this matches the CI environment exactly:

```bash
docker run --rm -v "$PWD/demo-service":/app -w /app python:3.11-slim \
  sh -c "pip install -q -r requirements.txt -r requirements-dev.txt && pytest tests/ -q"
```

Unit tests print a wall of `ConnectionError ... port 4318` at teardown — that is the span exporter failing to reach Tempo, not a test failure. Grep for the `N passed` line.

Service endpoints: Grafana `:3000` (admin/admin), Prometheus `:9090`, AlertManager `:9093`, Loki `:3100`, Tempo `:3200`, demo-service `:8000` (app) / `:9464` (metrics), backend-service `:8001` (app) / `:9465` (metrics).

## Architecture — the parts that span multiple files

### Configs are baked into images, not bind-mounted

Every infra service (`prometheus/`, `loki/`, `promtail/`, `tempo/`, `alertmanager/`, `grafana/`) is its own build context with a 3-line Dockerfile that `COPY`s its YAML into the image. This was a deliberate choice to avoid Docker Desktop file-sharing issues.

**Consequence:** editing a YAML and running `docker compose restart <svc>` does nothing. You must `docker compose up -d --build <svc>`. This is the most common way to lose time in this repo.

### The `trace_id` correlation chain

This is the repo's centerpiece and it spans four files. Breaking any link fails *silently* — Grafana just stops showing the jump link.

1. `demo-service/main.py` reads the active span's trace ID and puts it in the log record's `extra` as `trace_id`; `python-json-logger` serializes it to stdout as `"trace_id":"<32 hex>"`.
2. `promtail/promtail.yml` scrapes container stdout via the Docker socket (`docker_sd_configs`), relabels container name → `container`, and pushes to Loki.
3. `grafana/provisioning/datasources/loki.yml` defines a `derivedFields` entry with `matcherRegex: '"trace_id":"(\w+)"'` pointing at `datasourceUid: tempo`.
4. `grafana/provisioning/datasources/tempo.yml` defines the reverse direction via `tracesToLogsV2` → `datasourceUid: loki`.

The datasource `uid: loki` / `uid: tempo` values are hardcoded cross-references between those two files. Renaming the log field, changing the log formatter, or changing a uid breaks the link.

### Trace context propagation across the HTTP boundary

The thing that makes one trace out of two services is the W3C `traceparent` header, and it is carried by two instrumentation calls that look like boilerplate but are not:

- `demo-service/main.py` calls `HTTPXClientInstrumentor().instrument()` **before** constructing `_client`. This patches httpx to inject `traceparent` into outgoing requests. Instrument after the client is built and the header silently stops being sent.
- `backend-service/main.py` calls `FastAPIInstrumentor.instrument_app(app)`, which extracts that header and makes its server span a child of the caller's span.

Break either one and nothing errors — you simply get two disconnected single-service traces instead of one tree. Verify with:

```bash
TID=$(docker compose logs demo-service --no-log-prefix | grep '"message": "request handled"' | tail -1 \
      | python3 -c "import json,sys; print(json.load(sys.stdin)['trace_id'])")
curl -s "http://localhost:3200/api/traces/$TID" | python3 -m json.tool | grep -c spanId
```

A healthy trace is 9 spans across 2 services: `GET /work` (server) → `work` → `GET` (client) → `GET /process` (server) → `process`.

### Both services export the SAME metric names — the `job` label separates them

`demo-service` and `backend-service` both define `work_requests_total` and `work_duration_ms`. They are told apart only by the `job` label Prometheus attaches at scrape time (`prometheus/prometheus.yml` defines one job per service).

**Every query must filter by job.** A bare `sum(work_requests_total)` returns roughly double the real traffic, because each request is counted once at the edge and once at the backend. All 19 metric references in `grafana/dashboards/*.json` and the rules in `prometheus/alerts.yml` are pinned to `job="demo-service"` — the edge is what users actually experience. Any new panel or rule must do the same.

### Metric names: OTel side vs Prometheus side

`main.py` creates OTel instruments `work_requests_total` (counter) and `work_duration_ms` (histogram). The `PrometheusMetricReader` translates these; the histogram becomes `work_duration_ms_bucket` / `_sum` / `_count` in PromQL. Everything downstream — `prometheus/alerts.yml`, `grafana/dashboards/overview.json`, `grafana/dashboards/slo.json` — queries the **Prometheus-side** names. Renaming an instrument in `main.py` requires updating all three.

Metrics are served by a *separate* `prometheus_client.start_http_server`, not by the FastAPI app — port 9464 for demo-service, 9465 for backend-service, while both apps listen on 8000 inside their container. Prometheus scrapes both every 5s.

### Dashboard link bar and tags

Both dashboards carry a top-level `links` array (external links to Prometheus, alerts, AlertManager, Loki Explore, Swagger) plus a `type: "dashboards"` entry that resolves by the shared tag `ops-agent-lab`. That tag is what makes the two dashboards cross-link; removing it from either one silently empties that dropdown. A new dashboard should carry the same tag.

Because dashboards are baked into the Grafana image, editing `links` requires `make rebuild SVC=grafana` — a restart will not pick it up.

### Dashboards rely on Prometheus being the *default* datasource

`overview.json` and `slo.json` contain no datasource `uid` references — the only uids in those files are the dashboards' own (`demo-overview`, `demo-slo`). Their panels resolve to whatever Grafana considers default, which works only because `grafana/provisioning/datasources/prometheus.yml` sets `isDefault: true`. Removing that flag, or adding another default datasource, silently empties every panel. (Loki and Tempo, by contrast, are reached through Explore and the derived-field links, so they do need their explicit uids.)

### State is ephemeral

Neither `loki.yml` nor `tempo.yml` uses external storage — both write to a local filesystem path (`/loki/chunks`, `/var/tempo/blocks`) and `docker-compose.yml` declares **no named volumes at all**. Everything lives in the container writable layer, so any `docker compose down` (or a rebuild) wipes all historical logs and traces. This is fine for a demo but means you cannot investigate anything from before the last restart.

### AlertManager is a black hole by design

`alertmanager/alertmanager.yml` routes everything to a receiver named `logs` that has **no notifier configured** — just a bare `- name: logs`. Alerts fire and are visible in the `:9093` UI and at `:9090/alerts`, but nothing is ever sent anywhere. Adding real notifications means adding a config block to that receiver. Also note `prometheus/alerts.yml` has only three rules; the error-budget burn-rate alert described in `PLAN.md` Phase 6 was never implemented (the burn rate exists only as an SLO dashboard panel).

### Startup ordering

`docker-compose.yml` chains `depends_on: condition: service_healthy`: tempo → backend-service → demo-service → (demo-service + alertmanager) → prometheus → grafana. Every service has a healthcheck. A misconfigured service that never reports healthy will block everything downstream from starting — check `docker compose ps` for `(unhealthy)` before debugging further.

### Deliberate failure injection

`backend-service`'s `/process` sleeps 20–400 ms at random and returns 500 with body `boom` on ~10% of requests. This is the data source for every dashboard and alert — do not "fix" it. `demo-service` adds no failures of its own; it mirrors whatever the backend returned, and also maps an unreachable backend (`httpx.HTTPError`) to the same 500/`boom` response.

Tests are deterministic rather than probabilistic, in both services:

- `backend-service` reads `ERROR_RATE` into a module global that `/process` consults on every call, so `monkeypatch.setattr(main, "ERROR_RATE", 1.0)` forces the failure path. The test env sets `ERROR_RATE=0` for the success path.
- `demo-service` never touches the network in tests: `_stub()` patches `main._client.get` to return a canned `httpx.Response` or raise `httpx.ConnectError`.

Both suites patch `prometheus_client.start_http_server` before importing `main` (importing it otherwise binds the real metrics port), and both set env vars before the import, because `main.py` reads them at module scope.

## Current state

- CI and CD both run a `matrix` over `[demo-service, backend-service]`, so adding a third service means adding one line to each matrix, not copying a job.
- Telemetry bootstrap (~35 lines of logging + OTel setup) is **duplicated** between the two `main.py` files rather than shared. This is deliberate: each service is its own Docker build context, so sharing would require moving the build context to the repo root. Keep them in sync by hand.
- Unfinished roadmap items: burn-rate alert (exists only as an SLO dashboard panel), exemplars for metric→trace jumps, named volumes, Helm chart, ArgoCD GitOps, minikube deployment.
