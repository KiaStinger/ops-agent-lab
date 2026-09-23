# ServiceDown

> Prometheus has been unable to scrape `backend-service` for 30 seconds.

| | |
|---|---|
| **Severity** | **critical — this one wakes someone up** |
| **Fires after** | 30 seconds |
| **Expression** | `up{job="backend-service"} == 0` |

**What users experience:** most likely a total outage. Verify that before
assuming it.

---

## What `up == 0` actually means

Prometheus sets `up` to 1 when a scrape succeeds and 0 when it fails. Nothing
more. It means **the metrics port stopped answering**, which is usually but not
always the same as "the service is down".

Check the real failure modes in this order — they need different fixes:

| Actual state | How to tell |
|---|---|
| Process is dead or crash-looping | `docker compose ps` shows it restarting or exited |
| Process alive, app port fine, metrics port not | `/health` on :8000 answers but :9465 does not |
| Process alive but hung | Both ports time out rather than refusing |
| Network or DNS between Prometheus and the service | The service answers locally; only Prometheus cannot reach it |

The second row matters: users may be perfectly fine while this alert fires.
Confirm user impact before declaring an outage.

---

## 1. Assess — 30 seconds of commands

```bash
docker compose ps                                  # running? restarting? exited?
curl -sS -o /dev/null -w '%{http_code}\n' localhost:8000/health   # app port
curl -sS -o /dev/null -w '%{http_code}\n' localhost:9465/metrics  # metrics port
```

What Prometheus itself thinks of the target, including the actual error:

```bash
curl -s 'http://localhost:9090/api/v1/targets?state=active' \
  | python3 -m json.tool | grep -E 'health|lastError|scrapeUrl'
```

`lastError` usually names the problem outright — connection refused, timeout,
DNS failure.

---

## 2. Mitigate

```bash
docker compose restart backend-service
```

**Grab the logs first — a restart destroys the evidence:**

```bash
docker compose logs backend-service --tail 200 > /tmp/incident-$(date +%s).log
```

If it restarts and immediately dies again, stop restarting. A crash loop means
the cause is in configuration or startup, and each restart just resets the clock.

```bash
docker compose logs backend-service --tail 50     # look at the last lines before exit
```

---

## 3. Diagnose

**Check recent changes first.** An outage that starts on its own, with no deploy,
is rare. Look at what shipped or changed in the last hour before anything else.

Specific to this stack:

| Cause | Confirm | Fix |
|---|---|---|
| Container stopped or was never started | `docker compose ps` | `make up` |
| Port 8000 or 9465 taken by another process on the host | `lsof -i :8000` | free the port, or change the mapping |
| Bad config baked into the image | logs show a startup error | fix, then `make rebuild SVC=backend-service` |
| Docker itself is down | `docker info` fails | start OrbStack / Docker Desktop |
| Disk full | `df -h` | free space — this breaks everything at once, not just this service |

If the whole stack is down rather than one service, suspect the host or the
Docker daemon, not the application.

---

## 4. Escalate immediately if

- The service does not come back after one restart
- It is crash-looping
- Multiple services are down at once — the cause is below the application layer
- You cannot reach Docker or the host at all

This is a `critical` alert. Escalating early is correct behaviour and costs far
less than a prolonged outage.

---

## 5. After

Total outages always get a written review. The three questions it must answer:

- **How long** from breakage to detection (MTTD), and to recovery (MTTR)?
- **Why did it break** — and why did nothing catch it earlier?
- **What stops a repeat** — with an owner and a date, or nothing changes

Write it blameless. Not "someone pushed a bad config" but "a bad config could
reach production without validation — add the check to CI". People who get
blamed stop reporting, and then you stop finding out.
