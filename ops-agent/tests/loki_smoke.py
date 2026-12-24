"""Exercise Compose delivery and log selection with a synthetic episode."""
import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.request import urlopen

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from webhook_smoke import send, wait_for


def traffic():
    port = int(os.getenv("LAB_BACKEND_PORT", "8000"))
    try:
        with urlopen(f"http://127.0.0.1:{port}/process", timeout=5) as response:
            return response.status
    except HTTPError as exc:
        if exc.code != 500:
            raise
        return exc.code


if __name__ == "__main__":
    traffic()  # outside the episode
    time.sleep(0.2)
    now = datetime.now(timezone.utc)
    start = now.replace(microsecond=now.microsecond // 1000 * 1000)
    labels = {"alertname": "HighLatency", "scenario": uuid.uuid4().hex}
    send(labels, start, now + timedelta(minutes=3))
    fingerprint = wait_for(start, "firing")
    codes = [traffic() for _ in range(5)]
    time.sleep(1)
    end = datetime.now(timezone.utc)
    traffic()  # outside the episode
    time.sleep(0.2)
    send(labels, start, end)
    assert wait_for(start, "resolved") == fingerprint
    records = json.loads(subprocess.check_output(
        ["docker", "compose", "exec", "-T", "receiver", "python", "receiver.py", "list"]))
    project = json.loads(subprocess.check_output(
        ["docker", "compose", "config", "--format", "json"]))["name"]
    for _ in range(15):
        result = subprocess.run(
            ["python3", "ops-agent/correlate.py", "--project", project,
             "--diagnose", "--fingerprint", fingerprint, "--starts-at", start.isoformat()],
            input=json.dumps(records), text=True, capture_output=True, check=True)
        report = json.loads(result.stdout)
        if report.get("requests") == 5:
            assert report["alertmanager_status"] == "resolved"
            assert report["runbook"] == "runbooks/HighLatency.md"
            assert report["signal_at_start"] == report["metrics"]["checks"]["HighLatency"]["state"]
            assert report["metrics"]["requested_at"] == start.isoformat()
            scrape = report["metrics"]["checks"]["ServiceDown"]
            assert scrape["value"] == 1 and scrape["evaluated_at"] == start.timestamp()
            history = report["deployments"]
            assert history["state"] == "observed"
            latest = history["events"][-1]
            assert latest["phase"] == "before"
            container = subprocess.check_output(
                ["docker", "compose", "ps", "-q", "backend-service"], text=True).strip()
            assert latest["image"] == subprocess.check_output(
                ["docker", "inspect", "--format", "{{.Image}}", container], text=True).strip()
            assert report["http_5xx"] == codes.count(500)
            subprocess.run(["make", "dashboard-sync"], check=True)
            saved = dashboard.history(dashboard.SNAPSHOT, int(time.time()))
            index = next(i for i, item in enumerate(saved["items"])
                         if item["starts_at"] == start.isoformat() and item["name"] == "HighLatency")
            detail = dashboard.context(saved["revision"], index, os.getenv("LOKI_URL", "http://127.0.0.1:3100"))
            assert detail["logs"]["requests"] == 5
            assert detail["logs"]["http_5xx"] == codes.count(500)
            assert detail["starts"]["events"][-1]["phase"] == "before"
            assert "image" not in json.dumps(detail) and fingerprint not in json.dumps(detail)
            print("Matched all five in-window requests and their HTTP error count.")
            break
        time.sleep(2)
    else:
        raise AssertionError(f"Unexpected data: {report['state']} count={report.get('requests')}")
