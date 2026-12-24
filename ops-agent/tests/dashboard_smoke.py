"""Check the local Compose lab after webhook_smoke.py and dashboard-sync."""
import time

import dashboard

for _ in range(30):
    report = dashboard.snapshot("http://127.0.0.1:9090")
    assert report["history"]["state"] == "ready"
    assert any(item["name"] == "HighLatency" and item["status"] == "resolved"
               for item in report["history"]["items"])
    signals = {s["name"]: s for s in report["signals"]}
    if signals["ServiceDown"]["value"] == 1 and all(s["alert"] != "unknown" for s in signals.values()):
        print("Dashboard received live metrics, rules and resolved episode")
        break
    time.sleep(2)
else:
    raise SystemExit("Dashboard sources not ready")
