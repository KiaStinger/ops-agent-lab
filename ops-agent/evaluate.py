"""Evaluate signal triage on built-in synthetic cases only. No lab data or tools."""
import argparse
import json
from http.client import HTTPConnection, HTTPException

from investigate import CHECKS, investigate

# up, p95 milliseconds, error ratio, independently specified expected classification
CASES = (
    (1, 320, 0.01, "normal"),
    (1, 500, 0.05, "normal"),
    (0, None, None, "scrape"),
    (1, 850, 0.01, "latency"),
    (1, 240, 0.15, "errors"),
    (1, 720, 0.09, "multiple"),
    (None, None, None, "unknown"),
    (1, None, 0.02, "unknown"),
)
LABELS = {"ServiceDown": "scrape", "HighLatency": "latency", "HighErrorRate": "errors"}
BREACHES = {*LABELS.values(), "multiple"}
ALLOWED = BREACHES | {"normal", "unknown"}
PROMPT = """Classify a synthetic monitoring snapshot. Reply with exactly one lowercase word.
up=0 means scrape. p95_ms > 500 means latency. error_ratio > 0.05 means errors.
Two or more breaches mean multiple. If no breach and any null, answer unknown.
If no breach and no null, answer normal. Equality is not a breach.
"""


def baseline(values):
    samples = {CHECKS[name][0]: value for name, value in zip(LABELS, values, strict=True)}
    checks = investigate("", lambda _, expr: (samples[expr], None))["checks"]
    breaches = [LABELS[name] for name, row in checks.items() if row["state"] == "breach"]
    if breaches:
        return breaches[0] if len(breaches) == 1 else "multiple"
    return "unknown" if any(c["state"] == "unknown" for c in checks.values()) else "normal"


def classify(values, port):
    snapshot = dict(zip(("up", "p95_ms", "error_ratio"), values, strict=True))
    grammar = "root ::= " + " | ".join(json.dumps(label) for label in sorted(ALLOWED))
    body = json.dumps({"model": "local", "temperature": 0, "max_tokens": 8, "grammar": grammar,
                       "messages": [{"role": "user", "content": PROMPT + json.dumps(snapshot)}]})
    conn = HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return "unavailable"
        reply = json.loads(response.read(16384))["choices"][0]["message"]["content"]
        return reply.strip() if isinstance(reply, str) and reply.strip() in ALLOWED else "invalid"
    except (OSError, HTTPException):
        return "unavailable"
    except (ValueError, KeyError, IndexError, TypeError):
        return "invalid"
    finally:
        conn.close()


def evaluate(port=None):
    rows = []
    for *values, expected in CASES:
        row = {"expected": expected, "baseline": baseline(values)}
        if port is not None:
            row["model"] = classify(values, port)
        rows.append(row)
    result = {"cases": rows, "total": len(rows)}
    for source in ("baseline", "model") if port is not None else ("baseline",):
        result[source] = {
            "correct": sum(r[source] == r["expected"] for r in rows),
            "false_alarms": sum(r["expected"] == "normal" and r[source] in BREACHES for r in rows),
            "missed_breaches": sum(r["expected"] in BREACHES and r[source] not in BREACHES for r in rows),
            "correct_abstentions": sum(r["expected"] == r[source] == "unknown" for r in rows),
            "unavailable": sum(r[source] == "unavailable" for r in rows),
            "invalid": sum(r[source] == "invalid" for r in rows),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-port", type=int, help="loopback llama-server port")
    args = parser.parse_args()
    if args.local_port is not None and not 1 <= args.local_port <= 65535:
        parser.error("invalid port")
    report = evaluate(args.local_port)
    print(json.dumps(report, indent=2))
    return int(any(report[s]["correct"] != report["total"] for s in ("baseline", "model") if s in report))


if __name__ == "__main__":
    raise SystemExit(main())
