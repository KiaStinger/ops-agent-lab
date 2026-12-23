# Runbooks

One document per alert. The on-call engineer opens these at 3am, half awake,
possibly having never touched this service before.

| Alert | Severity | Runbook |
|---|---|---|
| `HighErrorRate` | warning | [HighErrorRate.md](HighErrorRate.md) |
| `HighLatency` | warning | [HighLatency.md](HighLatency.md) |
| `ServiceDown` | critical | [ServiceDown.md](ServiceDown.md) |

## The rule these exist to enforce

**An alert without a runbook is a bad alert.** If nobody can write down what to
do when it fires, there is nothing to do, and it should not be waking anyone up.

Every alert in `prometheus/alerts.yml` carries a `runbook_url` annotation
pointing here, so the link travels with the notification.

## What severity means here

| Severity | Who finds out, and when |
|---|---|
| `critical` | Pages the on-call engineer immediately, including at night |
| `warning` | Goes to a chat channel, looked at during working hours |

This is a real decision, not a label: every `critical` is somebody woken up.
`ServiceDown` is critical because nothing works. The other two are warnings —
degraded, not dead.

## Order of work during an incident

1. **Acknowledge** so it stops escalating to the next person
2. **Assess scope** — everyone or a subset? getting worse or steady?
3. **Mitigate before diagnosing** — roll back, shift traffic, disable the
   feature. Restoring service comes first; the cause can wait for daylight
4. **Say what you are doing** in the incident channel, or three people debug
   the same thing in parallel
5. **Write down what happened** for the review

Step 3 is the one that separates practice from theory. Reading code at 3am
instead of rolling back the deploy is the classic mistake.

## Lab caveat

This is a learning stack. Two translations to keep in mind while reading:

- **"Roll back the deploy"** here means `make calm` — the failure rate is an env
  var (`ERROR_RATE`) rather than a code change, so that knob plays the part of
  a bad release.
- Check active alerts at `:9093` and run `make episodes` for webhook delivery
  and the runbook path. The local receiver has no external notification channel.
