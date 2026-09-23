# HighLatency

> p99 latency above 350 ms, sustained for 2 minutes.

| | |
|---|---|
| **Severity** | warning |
| **Fires after** | 2 minutes above threshold |
| **Expression** | `histogram_quantile(0.99, sum by (le) (rate(work_duration_ms_bucket{job="backend-service"}[2m]))) > 350` |

**What users experience:** nothing fails, but the slowest 1% wait longer than
promised. Slow is a different failure from broken, and it is the one users
complain about without filing a bug.

---

## ⚠ Known problem with this alert

**This alert currently fires during completely normal operation, and the
threshold is wrong, not the service.**

`backend-service` sleeps a uniformly random 20–400 ms by design, which puts its
healthy p99 at about **398 ms** — permanently above the 350 ms threshold.

| | |
|---|---|
| Threshold | 350 ms |
| Normal p99 | ~398 ms |
| Result | Always firing |

An alert that is always firing carries no information: it cannot distinguish a
normal day from a bad one. Left alone it trains everyone to ignore it, and a
real incident then hides inside the noise. This is **alert fatigue**, and it is
the most common way monitoring dies.

**Until this is fixed, treat this alert as uninformative.** Two honest fixes:

- Raise the threshold to something the healthy service actually satisfies
  (450–500 ms), deriving it from the SLO rather than from taste
- Or accept that the service does not meet a 300 ms p95 SLO and fix the service

Not fixed yet — it is on the roadmap in `README.md`. Do not silence it without
choosing one of the two.

---

## 1. Assess

Open the [overview dashboard](http://localhost:3000/d/demo-overview) and compare
the three percentile lines against each other:

| Pattern | Meaning |
|---|---|
| p50 flat, p99 up | A tail problem. Most requests are fine; a few hit something slow — a lock, a cold cache, one bad instance |
| p50 and p99 both up | Everything is slower. Resource exhaustion, or a slow dependency on the common path |
| All three up with RPS | Load. The service is at capacity |
| p99 up, error rate also up | Read [HighErrorRate.md](HighErrorRate.md) first — timeouts often show up as both |

The median is the useful comparison here, not the average. `Avg Latency` on the
dashboard sits around 214 ms while p99 is near 398 — the mean hides exactly the
tail this alert is about.

```bash
curl -s --get 'http://localhost:9090/api/v1/query' \
  --data-urlencode 'query=histogram_quantile(0.99, sum by (le) (rate(work_duration_ms_bucket{job="backend-service"}[5m])))'
```

---

## 2. Mitigate

**In this lab:** latency is controlled by `MIN_DELAY_MS` / `MAX_DELAY_MS` in
`docker-compose.yml`. Lowering `MAX_DELAY_MS` is the equivalent of shipping a
performance fix.

**In production**, in order of preference:

1. **Roll back** if a deploy lines up with the start time
2. **Scale out** if it is load-driven — more instances, more connections
3. **Shed load** — rate-limit or disable an expensive endpoint to protect the rest
4. Restart a single bad instance if the slowness is isolated to one

---

## 3. Diagnose

Slow requests, from [Explore → Loki](http://localhost:3000/explore):

```logql
{container=~".*backend.*"} | json | duration_ms > 350
```

- **Are the slow ones all on one path?** That narrows it to specific code
- **Is the slowness constant or spiky?** Spikes suggest garbage collection,
  lock contention, or a cache expiring in lockstep
- **Did it start sharply?** Deploy or config change. Gradually? A leak

With a single service there is nowhere further to look. In a multi-service system
this is where distributed tracing answers "which dependency", which is precisely
why tracing was removed from this lab — see `CLAUDE.md`.

---

## 4. A note on the histogram

`histogram_quantile` interpolates *within* whichever bucket a percentile falls
into, so the reported p99 is only as precise as the bucket boundaries. Those are
set explicitly in `backend-service/main.py` and tuned to `MAX_DELAY_MS`.

**If you change `MAX_DELAY_MS`, revisit the boundaries** — otherwise the p99 on
the dashboard quietly becomes fiction. It previously read 494 ms for a service
that never exceeded 405, purely because the default boundaries jumped 250 → 500.

Changing bucket boundaries also requires `make wipe`, or old and new series
merge in the TSDB and produce nonsense.

---

## 5. Escalate if

- p99 above one second, or still climbing
- p50 rising too — that means everyone is affected, not just the tail
- Latency and errors rise together — timeouts cascade, and this becomes an
  availability incident rather than a performance one
