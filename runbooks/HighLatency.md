# HighLatency

> p95 latency above 500 ms — the latency SLO — sustained for 5 minutes.

| | |
|---|---|
| **Severity** | warning |
| **Fires after** | 5 minutes above threshold |
| **Expression** | `histogram_quantile(0.95, sum by (le) (rate(work_duration_ms_bucket{job="backend-service"}[5m]))) > 500` |

**What users experience:** nothing fails, but the slowest requests take longer than
promised. Slow is a different failure from broken, and it is the one users
complain about without filing a bug.

---

## Where the 500 ms comes from

Not from taste. It is the latency SLO, and the SLO was derived from the measured
distribution with deliberate headroom:

| | Value |
|---|---|
| Measured p50 | ~47 ms |
| Measured p90 | ~115 ms |
| **Measured p95 (healthy)** | **~350 ms** |
| Measured p99 | ~545 ms |
| **SLO / alert threshold** | **500 ms** — ~30% headroom over healthy p95 |

So this alert means exactly one thing: **the service has stopped keeping the
promise it makes.** Not "a number looks big".

Verified at both ends: healthy the rule sits `inactive` at p95 ≈ 342 ms; under
`make slow` it goes `pending` → `firing` at p95 ≈ 753 ms.

> **History worth keeping.** The threshold used to be p99 > 350 ms against a
> healthy p99 of ~398 ms, so it fired permanently. An always-firing alert cannot
> separate a good day from a bad one, everyone learns to ignore it, and a real
> incident then hides in the noise. If you ever find yourself silencing an alert,
> fix the threshold or fix the service — those are the only two honest options.

## 1. Assess

Open the [overview dashboard](http://localhost:3000/d/demo-overview) and compare
the three percentile lines against each other:

| Pattern | Meaning |
|---|---|
| p50 flat, p95/p99 up | A tail problem — the usual case. Most requests are fine; a slice hits something slow: a cold cache, a lock, one bad instance |
| p50 up too | Everything is slower. Resource exhaustion, or a slow dependency on the common path |
| All three up with RPS | Load. The service is at capacity |
| p99 up, error rate also up | Read [HighErrorRate.md](HighErrorRate.md) first — timeouts often show up as both |

The median is the useful comparison here, not the average. Healthy, p50 sits near
47 ms while p95 is near 350 — the mean hides exactly the tail this alert is about.
A rising p95 with a flat p50 means most users notice nothing while a minority
suffers, which is the hardest kind of incident to spot without percentiles.

```bash
curl -s --get 'http://localhost:9090/api/v1/query' \
  --data-urlencode 'query=histogram_quantile(0.99, sum by (le) (rate(work_duration_ms_bucket{job="backend-service"}[5m])))'
```

---

## 2. Mitigate

**In this lab:**

```bash
make calm          # restores the normal latency profile
```

Latency is shaped by `TAIL_RATE`, `TAIL_MIN_MS` and `TAIL_MAX_MS` — the fraction
of requests taking the slow path and how slow it is. `make slow` fattens the
tail to 40% of requests at up to 1200 ms, which is what a cache that stopped
working, or a dependency that got slow, looks like from the outside.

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
into, so a reported percentile is only as precise as the bucket boundaries.
Those are set explicitly in `backend-service/main.py`: tight through the fast
body (15–70 ms) so p50 is accurate, spread across the tail (150–600 ms) so p95
and p99 mean something.

**If you change the latency knobs, revisit the boundaries** — otherwise the
percentiles quietly become fiction. They once read 494 ms for a service that
never exceeded 405, purely because the default boundaries jumped 250 → 500.

Changing bucket boundaries also requires `make wipe`, or old and new series
merge in the TSDB and produce nonsense.

---

## 5. Escalate if

- p95 above one second, or still climbing
- p50 rising too — that means everyone is affected, not just the tail
- Latency and errors rise together — timeouts cascade, and this becomes an
  availability incident rather than a performance one
