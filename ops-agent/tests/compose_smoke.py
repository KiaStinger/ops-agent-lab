"""Run from the repository root with Compose and make load active."""
import json
import subprocess
import sys
import time


def check():
    deadline = time.monotonic() + 150
    while True:
        proc = subprocess.run([sys.executable, "ops-agent/investigate.py"],
                              capture_output=True, text=True, check=True)
        report = json.loads(proc.stdout)
        checks = report["checks"]
        if (report["source"] == "prometheus"
                and checks["ServiceDown"]["value"] == 1
                and checks["HighLatency"]["value"] is not None
                and all(c["alert"]["state"] != "unknown" for c in checks.values())):
            print(proc.stdout)
            return
        if time.monotonic() > deadline:
            raise SystemExit("Prometheus did not reach readiness: " + proc.stdout)
        time.sleep(5)


if __name__ == "__main__":
    check()
