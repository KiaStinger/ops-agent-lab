"""Send one synthetic episode through the local Compose Alertmanager."""
import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

PORT = int(os.getenv("LAB_ALERTMANAGER_PORT", "9093"))


def send(labels, start, end):
    data = [{"labels": labels, "startsAt": start.isoformat(), "endsAt": end.isoformat()}]
    request = Request(f"http://127.0.0.1:{PORT}/api/v2/alerts",
                      json.dumps(data).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        assert 200 <= response.status < 300


def wait_for(start, status):
    for _ in range(35):
        records = json.loads(subprocess.check_output(
            ["docker", "compose", "exec", "-T", "receiver", "python", "receiver.py", "list"],
            timeout=10))
        matches = [r for r in records if r["starts_at"] == start.isoformat()
                   and r["name"] == "HighLatency"]
        if matches and matches[0]["status"] == status:
            assert len(matches) == 1
            assert matches[0]["runbook"] == "runbooks/HighLatency.md"
            print("Observed", status, flush=True)
            return matches[0]["fingerprint"]
        time.sleep(1)
    raise TimeoutError(status)


if __name__ == "__main__":
    now = datetime.now(timezone.utc)
    start = now.replace(microsecond=(now.microsecond // 1000) * 1000)
    labels = {"alertname": "HighLatency", "scenario": uuid.uuid4().hex}
    send(labels, start, now + timedelta(minutes=2))
    fingerprint = wait_for(start, "firing")
    send(labels, start, datetime.now(timezone.utc) - timedelta(seconds=1))
    assert wait_for(start, "resolved") == fingerprint
