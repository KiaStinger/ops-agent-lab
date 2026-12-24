"""Disposable lab only. Compare real Prometheus windows with and without load."""
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import urlopen

from latency import compare, quality, sample

URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
EDGE = os.getenv("LAB_EDGE", "http://localhost:8000")
SECONDS = 60


def load_until(deadline):
    while time.monotonic() < deadline:
        try:
            with urlopen(EDGE + "/process", timeout=5) as response:
                response.read()
        except HTTPError as exc:
            # The lab injects HTTP 500s. Both outcomes contribute to the histogram.
            exc.close()
            if exc.code != 500:
                raise
        time.sleep(0.08)


def measure(profile):
    subprocess.run(["make", profile], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["docker", "compose", "up", "-d", "--no-recreate", "--wait",
                    "--wait-timeout", "60", "backend-service"], check=True)
    with ThreadPoolExecutor(max_workers=2) as workers:
        deadline = time.monotonic() + SECONDS + 12
        list(workers.map(load_until, [deadline, deadline]))
    return int(time.time())


if __name__ == "__main__":
    before = measure("slow")
    time.sleep(30)
    idle = sample(URL, int(time.time()), SECONDS)
    assert quality(idle, SECONDS) == "insufficient_traffic", idle
    after = measure("calm")
    report = compare(URL, before, after, SECONDS)
    assert report["result"] == "recovered", report
    print("LATENCY_SMOKE_OK", report["seconds"], report["before"]["p95_ms"],
          report["after"]["p95_ms"])
