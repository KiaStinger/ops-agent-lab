# ops-agent-lab

## Ops Agent integration (preview)

[System architecture and access boundaries](docs/ARCHITECTURE.md) · [Verification report](docs/VERIFICATION.md) · [Runbooks](runbooks/README.md)

Run `make demo` for offline synthetic observations or `make investigate` to read three signals from the lab Prometheus. No API key required. Record the HighLatency timeline with `make watch-incident`. [Agent setup](ops-agent/README.md) · [Integration plan](docs/INTEGRATION.md) · [Handoff](HANDOFF.md)
Run `make diagnose` to combine the latest episode, historical Prometheus checks, Loki counts and backend starts with a runbook and reproducible API queries.
Run `make correlate` to summarize backend request logs from Loki and inspect recent backend starts for the newest lab episode. See [episode selection and limits](ops-agent/README.md).

[![CI](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/KiaStinger/ops-agent-lab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Docker Compose](https://img.shields.io/badge/docker-compose-2496ED?logo=docker&logoColor=white)](docker-compose.yml)

**A production-shaped observability stack around one deliberately-misbehaving service.**
Metrics, alerts, structured logs, SLOs and runbooks — provisioned as code, up with one `make up`.

The service fails ~10% of requests and has a realistic latency profile, so the
monitoring has something real to detect. Two commands stage the two kinds of
incident on demand: `make chaos` breaks it, `make slow` degrades it.

---

## What this demonstrates

Not "I installed Prometheus and Grafana". The things that take judgement:

| | |
|---|---|
| **Thresholds derived from data** | The latency alert threshold is the SLO, and the SLO came from measuring the service. An earlier version had a threshold *below* the healthy p95, so it fired permanently — that story is kept in the runbook as a worked example |
| **Runbooks wired into alerts** | Every rule carries a `runbook_url`. An alert nobody can write a runbook for should not be waking anyone up |
| **Realistic failure modes** | Latency is a fast body plus a slow tail, the shape every cached service has. A flat distribution has no tail, so no percentile threshold can separate a good day from a bad one |
| **Everything as code** | Dashboards, datasources, alert rules and scrape config all live in git and are baked into images. Zero manual clicks |
| **Deliberate scope** | Distributed tracing was built here and then removed, on record and with reasons. Knowing what to leave out is part of the job |

---

## Quick start

**Requires nothing but Docker** (Docker Desktop or OrbStack) **and `make`.** No
Python, no virtualenv — the application, the tests and the linter all run in
containers.

```bash
git clone https://github.com/KiaStinger/ops-agent-lab
cd ops-agent-lab

make up      # ~20 s: pulls base images, builds, starts 6 containers
make load    # in a SECOND terminal — leave it running
make open    # opens the dashboard
```

> **The dashboards are empty until traffic runs.** The repository ships no data,
> and deliberately so — nothing here is pre-recorded. Metrics, logs and alerts
> all appear within seconds of starting `make load`. If a panel says *No data*,
> that is almost always the reason, followed by the time range in the top right
> being wider than the data you have (set it to **Last 15 minutes**).

Everything else is created for you: `logs/` appears on first run, Grafana comes
up with its datasources and both dashboards already provisioned, and Prometheus
starts scraping immediately. There is no setup step and nothing to click.

**Healthy looks like this** — useful for telling "working" from "broken":

| | Expected |
|---|---|
| `make up` | 6 containers, all `healthy` within ~30 s (`make ps`) |
| Request rate | ~2.5 rps under `make load` |
| Error rate | ~10% |
| p50 / p95 latency | ~47 ms / ~350 ms |
| Alerts | `HighErrorRate` firing, the other two quiet |

`make` with no arguments prints every command and every URL. `make urls` checks
which ones are actually responding.

| Service | URL | |
|---|---|---|
| Grafana | http://localhost:3000 | `admin` / `admin` |
| Prometheus | http://localhost:9090 | `/alerts` shows rule state |
| AlertManager | http://localhost:9093 | delivered alerts, silences |
| Loki | http://localhost:3100 | queried through Grafana |
| backend-service | http://localhost:8000 | `/process`, Swagger at `/docs` |

---

## Architecture

Seven containers run the application, monitoring stack and internal notification receiver.

```mermaid
flowchart TB
    APP["<b>backend-service</b> :8000<br/>fails ~10% · slow tail on 8%<br/>the only thing that breaks"]

    PROM["<b>Prometheus</b> :9090<br/>stores numbers<br/>evaluates alert rules"]
    AM["<b>AlertManager</b> :9093<br/>groups, deduplicates,<br/>routes, silences"]
    PT["<b>Promtail</b><br/>reads Docker stdout"]
    LOKI["<b>Loki</b> :3100<br/>stores log lines"]
    GRAF["<b>Grafana</b> :3000<br/>stores nothing<br/>asks the other two"]

    PROM -->|"scrapes :9465<br/>every 5s"| APP
    APP -->|"prints JSON<br/>to stdout"| PT
    PT -->|push| LOKI
    PROM -->|"firing alerts"| AM
    AM -->|"firing / resolved"| INBOX["receiver · lab episodes"]
    GRAF -->|PromQL| PROM
    GRAF -->|LogQL| LOKI

    style APP fill:#c94,stroke:#333,color:#000
    style GRAF fill:#59a,stroke:#333,color:#fff
```

**Read the arrow directions — they are the point.**

- **Prometheus pulls.** It initiates the connection every 5 seconds. Because of
  that, a target which stops answering *is* the signal: `up == 0` is how
  `ServiceDown` works without any extra machinery.
- **Logs are passive.** The application prints to stdout like any script and
  knows nothing about Loki. Docker captures stdout to a file; Promtail reads it
  via the Docker socket and pushes. Swap Loki for anything else — no application
  code changes.
- **Grafana knows about Prometheus and Loki; neither knows about Grafana.**
  Delete Grafana and collection and alerting carry on untouched.

### Why two stores and not one

| | Metric | Log line |
|---|---|---|
| Shape | a number over time | text |
| Cost | bytes per sample | hundreds of bytes per line |
| Kept for | a year | weeks |
| Answers | *what* and *when* | *why* |
| Cannot answer | anything about one specific request | how much time went where |

They do not overlap. Each covers the other's blind spot, which is why a real
stack carries both.

---

## What one request produces

```mermaid
flowchart LR
    REQ["GET /process"] --> LAT["draw latency<br/>92%: 15–70ms<br/>8%: 150–600ms"]
    LAT --> DICE{"roll<br/>ERROR_RATE"}
    DICE -->|"90%"| OK["200<br/>{status, delay_ms}"]
    DICE -->|"10%"| ERR["500<br/>boom"]
    OK --> MET["counter +1<br/>histogram record"]
    ERR --> MET
    MET --> LOG["one JSON access line<br/>method · path · status_code<br/>duration_ms · request_id"]
    LOG --> OUT1["stdout → Promtail → Loki"]
    LOG --> OUT2["./logs/backend-service/access.log"]

    style ERR fill:#c55,stroke:#333,color:#fff
```

Two destinations for the same line is a teaching aid, not production practice —
in containers, stdout alone is the 12-factor answer. The file exists so a human
can `tail` it. `make tail` follows it.

---

## Metrics

Both defined in `backend-service/main.py` through the OpenTelemetry SDK and
exposed on a separate port (`:9465`) by `prometheus_client`.

| Metric | Type | Labels |
|---|---|---|
| `work_requests_total` | counter | `status` (ok/error), `job` |
| `work_duration_ms` | histogram | `status`, `job` |

**The `job` label is attached by Prometheus at scrape time, not by the app.**
Every query filters on it. That looks redundant with one service and is exactly
what makes adding a second one a one-line change: in Prometheus a series is
identified by name **plus** labels, so two services sharing a metric name is
normal, and a query without the filter would silently sum them.

Histogram bucket boundaries are set explicitly — tight through the fast body so
p50 is precise, spread across the tail so p95 and p99 mean something. Defaults
would collapse the whole fast body into a single bucket and report a p99 that is
pure interpolation.

---

## Alerts

Rules live in `prometheus/alerts.yml` and are evaluated by **Prometheus**.
**AlertManager has no rules at all** — its config is routing only.

```mermaid
flowchart LR
    EXPR["expression runs<br/>every 60s"] --> Q{"returned<br/>anything?"}
    Q -->|"empty"| INACT["Inactive<br/>timer reset"]
    Q -->|"non-empty"| PEND["Pending<br/>timer running"]
    PEND -->|"held long enough"| FIRE["Firing"]
    PEND -->|"became empty"| INACT
    FIRE -->|"sent"| AM["AlertManager"]
    FIRE -->|"became empty"| INACT

    style FIRE fill:#c55,stroke:#333,color:#fff
    style AM fill:#59a,stroke:#333,color:#fff
```

The surprise in there: **`>` in PromQL is a filter, not a comparison.** It
returns the series when the condition holds and nothing when it does not. So a
rule is not "is this true" but "did this query return any rows".

| Alert | Condition | Severity | Runbook |
|---|---|---|---|
| `HighErrorRate` | error rate > 5% for 1 min | warning | [📖](runbooks/HighErrorRate.md) |
| `HighLatency` | p95 > 500 ms (the SLO) for 5 min | warning | [📖](runbooks/HighLatency.md) |
| `ServiceDown` | target unreachable for 30 s | critical | [📖](runbooks/ServiceDown.md) |

`severity` is not decoration — `critical` means a phone call at night,
`warning` means a chat message read in the morning.

Each rule carries a `runbook_url` annotation, so the link travels with the
notification instead of living in someone's memory. See [`runbooks/`](runbooks/).

### Inspect delivered alerts

Run `make episodes` to see the latest state of each delivered episode. The
receiver accepts Alertmanager v4 notifications inside a dedicated Compose
network. It has no host port, external notifier, credentials or action tools.
It ignores unknown alert names and maps the three lab rules to local runbooks.
It keys episodes by alert name, fingerprint and UTC start time. Repeated
notifications and late firing events after resolution leave the record unchanged.
A new start time opens a new episode. Resolution records the sender's state.
Confirm recovery separately with `make watch-incident`.

To verify delivery on an isolated lab, run
`python3 ops-agent/tests/webhook_smoke.py` from the repository root.
It posts a synthetic HighLatency episode to the local Alertmanager API,
then checks firing and resolved in the same receiver record.

---

## SLOs, and where the threshold came from

| SLO | Target | Healthy reality |
|---|---|---|
| Availability | ≥ 99% of requests succeed | ~90% — deliberately violated, the service fails 10% by design |
| Latency | p95 ≤ 500 ms | ~350 ms |

The latency threshold was derived, not chosen:

```
measured p50    47 ms
measured p90   115 ms
measured p95   350 ms   ← healthy
measured p99   545 ms
──────────────────────
SLO / alert    500 ms   ← ~30% headroom
```

So the alert means one thing: **the service stopped keeping its own promise.**
Verified at both ends — `inactive` at p95 342 ms, `firing` at p95 753 ms under
`make slow`.

The **SLO dashboard** turns that into the language the business speaks: error
budget remaining and burn rate. Burn rate 10 means the monthly budget is gone in
three days.

---

## Staging an incident

The point of the lab. Two different failures, two different signatures.

```bash
make chaos    # 50% of requests fail       → Error Rate climbs, latency unchanged
make slow     # tail swells to 40% @1.2s   → p95 climbs, error rate unchanged
make calm     # back to normal
```

A suggested run, about fifteen minutes:

1. `make load`, then `make open`. Learn what healthy looks like: ~2 rps, ~10%
   errors, p50 near 47 ms, p95 near 350 ms
2. `make chaos`. Watch Error Rate move on the dashboard
3. After a minute, open `:9090/alerts` — `HighErrorRate` goes
   `Inactive → Pending → Firing`. Then `:9093` to see it delivered
4. Open the runbook the alert links to and follow it
5. `make calm`. Note that the alert does **not** clear instantly — the
   expression uses a rolling window, so bad requests have to age out. Production
   behaves the same way, and it surprises everyone the first time

---

## Project structure

```
ops-agent-lab/
├── backend-service/          the service under observation
│   ├── main.py               metrics, JSON access log, failure injection
│   ├── Dockerfile
│   └── tests/
├── prometheus/               scrape config + alert rules
├── alertmanager/             routing only — no rules here
├── loki/                     log storage
├── promtail/                 log shipping via the Docker socket
├── grafana/
│   ├── provisioning/         datasources + dashboard provider, as code
│   └── dashboards/           overview.json, slo.json
├── runbooks/                 one per alert, linked from the rule
├── .github/workflows/        ci.yml (lint + test), cd.yml (build + push GHCR)
├── docker-compose.yml
└── Makefile                  every operation, and every URL
```

---

## Design decisions

**Configs baked into images, not bind-mounted.** Each service `COPY`s its config
in. Avoids Docker Desktop file-sharing problems and makes the stack portable.
The cost is real and worth stating: after editing a config you must rebuild
(`make rebuild SVC=...`); a restart silently does nothing.

**Grafana provisioned as code.** Datasources and dashboards are YAML and JSON in
git, copied into the image. Reviewable in a pull request, reproducible anywhere,
impossible to lose by deleting a container.

**One service, and no tracing.** Earlier versions had an edge service in front
and a Tempo backend behind, so traces formed a two-node tree. Both were removed:
the extra service was a prop, and with one service a trace is a single span that
says nothing a metric doesn't. `CLAUDE.md` documents precisely what to restore —
including the two instrumentation calls whose ordering silently breaks trace
context, and the `\s*` in the log regex that kept the trace link from ever
appearing.

**Failure injection shaped like reality.** Latency is a fast body plus a slow
tail because that is what services with caches do. Every knob is an env var, so
incidents are staged on demand rather than waited for.

**Healthchecks and ordered startup.** Every container defines a `healthcheck`
and uses `depends_on: condition: service_healthy`, so a broken dependency is
visible in `docker compose ps` rather than as a mysterious failure downstream.

---

## Known gaps

Stated rather than hidden — each is a deliberate stopping point.

- **Volatile inbox.** The receiver keeps the last 1,000 updated episodes in memory. Restart or eviction clears their deduplication state.
- **`HighErrorRate` fires in normal operation.** The designed 10% failure rate
  exceeds its own 5% threshold. Honest for a lab where the point is to see
  alerts fire; wrong for anything real.
- **No named volumes.** The base images declare `VOLUME`, so anonymous volumes
  exist and accumulate on every recreate. `make wipe` clears them.
- **Availability SLO is violated by design** — the service fails 10% against a
  99% target.

---

## Roadmap

- [x] Grafana provisioning — dashboards and datasources as code
- [x] Alert rules in Prometheus, routed through AlertManager
- [x] Structured JSON access log shipped to Loki
- [x] SLO dashboard with error budget and burn rate
- [x] GitHub Actions CI/CD with image push to GHCR
- [x] Runbook per alert, linked from the rule
- [x] Latency alert threshold derived from the SLO
- [ ] Burn-rate alert (multi-window, multi-burn-rate)
- [x] A real AlertManager receiver so delivery can be seen end to end
- [ ] Explicit named volumes
- [ ] Helm chart for Kubernetes
- [ ] GitOps with ArgoCD

---

## License

MIT — see [LICENSE](LICENSE).
