"""Wait for each real guest transition before requesting the next one."""
import json
import subprocess
import sys
import time

from vm_diagnose import diagnose

stages = (("http_and_unit_inactive", 0), ("serving", 0),
          ("active_http_failed", 0), ("http_and_unit_failed", 1), ("serving", 1))

with subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE) as guest:
    try:
        for expected, errors in stages:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if guest.poll() is not None:
                    raise RuntimeError("guest exited before observation")
                report = diagnose("http://127.0.0.1:19091")
                if (report["assessment"] == expected and
                        report["service"]["journal"].get("errors") == errors):
                    print("CHECK", json.dumps(report), flush=True)
                    break
                time.sleep(0.5)
            else:
                raise TimeoutError(f"expected {expected}, observed {report}")
            if expected == "serving" and errors == 1:
                # Leave the last textfile untouched while the exporter keeps serving it.
                time.sleep(16)
                stale = diagnose("http://127.0.0.1:19091")
                if stale["state"] != "both_ok" or stale["assessment"] != "unknown":
                    raise AssertionError(stale)
                print("STALE_SNAPSHOT_OK", flush=True)
            guest.stdin.write(b"next\n")
            guest.stdin.flush()
        if guest.wait(timeout=15):
            raise RuntimeError("guest failed")
    finally:
        if guest.poll() is None:
            guest.terminate()
