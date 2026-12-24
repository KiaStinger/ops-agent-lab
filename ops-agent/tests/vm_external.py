"""Coordinate real guest transitions using the serial console."""
import subprocess
import sys
import time

from investigate import query
from vm import snapshot

URL = "http://127.0.0.1:19091"


def observe(guest, expected):
    limit = time.monotonic() + 45
    while time.monotonic() < limit:
        if guest.poll() is not None:
            raise RuntimeError("guest exited early")
        report = snapshot(URL)
        if report["state"] == expected:
            print(expected, flush=True)
            return
        time.sleep(0.5)
    raise TimeoutError(f"expected {expected}, observed {report}")


with subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE) as guest:
    try:
        for stage in ("both_ok", "node_scrape_failed", "both_ok", "http_probe_failed"):
            observe(guest, stage)
            if stage == "both_ok":
                for metric in ("node_cpu_seconds_total", "node_memory_MemAvailable_bytes"):
                    count, _ = query(URL, 'count(' + metric + '{job="vm-node"})')
                    if not count:
                        raise RuntimeError(f"missing {metric}")
            guest.stdin.write(b"next\n")
            guest.stdin.flush()
        if guest.wait(timeout=15):
            raise RuntimeError("guest failed")
    finally:
        if guest.poll() is None:
            guest.terminate()
