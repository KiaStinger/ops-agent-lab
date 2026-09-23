# HighErrorRate

> More than 5% of requests to `backend-service` returned 5xx, sustained for 1 minute.

| | |
|---|---|
| **Severity** | warning — chat, not a phone call |
| **Fires after** | 1 minute above threshold |
| **Expression** | `sum(rate(work_requests_total{job="backend-service",status="error"}[1m])) / sum(rate(work_requests_total{job="backend-service"}[1m])) > 0.05` |

**What users experience:** roughly 1 request in 20 fails outright. The service
is up and answering — it is answering wrong.

---

## 1. Assess (1 minute)

Open the [overview dashboard](http://localhost:3000/d/demo-overview), range
**Last 15 minutes**, and read three panels together:

| What you see | What it probably is |
|---|---|
| Error Rate up, RPS flat | Something broke on its own. Most likely a deploy or a config change |
| Error Rate up, RPS also up | Load-driven — the service is failing under a volume it cannot take |
| Error Rate climbing steadily | Getting worse. Escalate to critical, do not wait for it to level off |
| Error Rate spiked and returned | Transient. Note it, no action |

Current value from the command line:

```bash
curl -s --get 'http://localhost:9090/api/v1/query' \
  --data-urlencode 'query=100 * sum(rate(work_requests_total{job="backend-service",status="error"}[5m])) / sum(rate(work_requests_total{job="backend-service"}[5m]))'
```

---

## 2. Mitigate — before you understand why

**In this lab:**

```bash
make calm          # restores ERROR_RATE to 0.1
```

**What this stands in for in production,** in order of preference:

1. **Roll back the last deploy.** Fastest and safest. Check what shipped in the
   last hour before anything else
2. **Disable the failing feature** by flag, if there is one
3. **Shift traffic** to a healthy region or an older version
4. Restart — last resort. It hides the evidence and usually only defers the problem

Do not start reading code yet.

---

## 3. Diagnose

Failing requests, from [Explore → Loki](http://localhost:3000/explore):

```logql
{container=~".*backend.*"} | json | status_code >= 500
```

Questions worth asking of that output, in order:

- **Are the failures on one path or all of them?** One path points at a specific
  code change; all paths point at a shared dependency
- **Did they all start at the same second?** A sharp edge means a deploy or a
  config push. A gradual ramp means resource exhaustion — memory, connections, disk
- **Is there a second line next to each failure?** This service logs
  `"message": "injected failure"` alongside the access line when it fails
  deliberately — see "Known causes"

Container logs directly:

```bash
docker compose logs backend-service --tail 100 | grep -i warning
```

---

## 4. Known causes in this stack

There is exactly one thing that fails here, and it fails on purpose:

| Cause | How to confirm | Fix |
|---|---|---|
| Someone ran `make chaos` | `docker compose exec backend-service printenv ERROR_RATE` returns `0.5` | `make calm` |
| `ERROR_RATE` edited in `docker-compose.yml` | same check, any value above 0.1 | set it back and `make rebuild SVC=backend-service` |

If `ERROR_RATE` is `0.1` and the error rate is still above 5%, something genuinely
unexpected is happening — that is a real finding and worth writing up.

Note that 10% is the *designed* failure rate, comfortably above the 5% threshold.
**This alert fires during normal operation of the lab.** That is itself a
threshold problem — see the same discussion in [HighLatency.md](HighLatency.md).

---

## 5. Escalate if

- Error rate above 50%, or climbing without levelling off
- It survives a rollback — the cause is not the deploy
- It started at the same moment as an alert on another service — look for the
  shared dependency instead

---

## 6. After

Note in the incident channel: when it started, what you changed, when it
recovered. Those three timestamps are what the review is built from.
