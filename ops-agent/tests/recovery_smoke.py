"""Real ServiceDown rule, independent HTTP traffic and viewer recovery."""
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

from browser_smoke import sync, viewer
from webhook_smoke import PORT


@contextmanager
def child(args, **options):
    process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
    try:
        yield process
    finally:
        process.terminate()
        try:
            process.wait(8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def load(base, stop, counts):
    while not stop.wait(0.25):
        try:
            with urlopen(base + "/process", timeout=2) as response:
                assert response.status == 200
            counts["ok"] += 1
        except OSError:
            counts["failed"] += 1


def observe(page, root, base, state, episode=None):
    deadline = time.monotonic() + 130
    down = state == "firing"
    while time.monotonic() < deadline:
        sync(root)
        with page.expect_response("**/api/dashboard") as pending:
            page.locator("#refresh").click()
        data = pending.value.json()
        page.locator("#refresh:enabled").wait_for()
        signal = next(i for i in data["signals"] if i["name"] == "ServiceDown")
        events = [i for i in data["history"]["items"] if i["name"] == "ServiceDown"]
        if episode:
            events = [i for i in events if i["starts_at"] == episode]
        try:
            with urlopen(base + "/health", timeout=2) as response:
                healthy = json.load(response)["status"] == "ok"
        except OSError:
            healthy = False
        expected = "firing" if down else "resolved"
        if (healthy != down and signal["value"] == int(healthy)
                and signal["alert"] == state and page.locator("#ServiceDown ." + state).count()
                and (not (down or episode) or
                     (len(events) == 1 and events[0]["status"] == expected
                      and page.locator(".event", has_text="ServiceDown").locator("." + expected).count()))):
            print("HTTP", healthy, "up", signal["value"], "rule", state, "episodes", len(events), flush=True)
            return events[0]["starts_at"] if events else None
        time.sleep(3)
    raise TimeoutError(f"Expected {state}, last rule {signal['alert']}, up {signal['value']}")


def run(root, browser):
    sockets = [socket.socket() for _ in range(3)]
    for sock in sockets:
        sock.bind(("127.0.0.1", 0))
    http, metrics, prom = [s.getsockname()[1] for s in sockets]
    for sock in sockets:
        sock.close()
    base = f"http://127.0.0.1:{http}"
    target = f"127.0.0.1:{prom}"
    config = root / "prometheus.yml"
    config.write_text(json.dumps({
        "global": {"scrape_interval": "5s", "evaluation_interval": "5s"},
        "rule_files": [str(Path("prometheus/alerts.yml").resolve())],
        "alerting": {"alertmanagers": [{"static_configs": [{"targets": [f"127.0.0.1:{PORT}"]}]}]},
        "scrape_configs": [{"job_name": "backend-service",
                            "static_configs": [{"targets": [f"127.0.0.1:{metrics}"]}]}],
    }))

    def backend():
        return child([os.environ["BACKEND_PYTHON"], "-m", "uvicorn", "main:app", "--port", str(http)],
                     cwd="backend-service", env=dict(os.environ, METRICS_PORT=str(metrics),
                                                     ERROR_RATE="0", LOG_DIR=str(root)))

    counts = dict(ok=0, failed=0)
    stop = threading.Event()
    worker = threading.Thread(target=load, args=(base, stop, counts), daemon=True)
    with child([os.environ["PROMETHEUS_BIN"], "--config.file=" + str(config),
                "--web.listen-address=" + target, "--storage.tsdb.path=" + str(root / "db")]), \
            viewer(root, "http://" + target) as (url, password):
        page = browser.new_page(http_credentials={"username": "viewer", "password": password})
        worker.start()
        try:
            with backend() as service:
                page.goto(url)
                observe(page, root, base, "inactive")
                assert service.poll() is None and counts["ok"] > 0
            before = counts.copy()
            episode = observe(page, root, base, "firing")
            assert episode and counts["failed"] > before["failed"]
            with backend() as service:
                observe(page, root, base, "inactive", episode)
                assert service.poll() is None and counts["ok"] > before["ok"]
        finally:
            stop.set()
            worker.join(4)


if __name__ == "__main__":
    if os.getenv("DISPOSABLE_LAB") != "1" or not os.getenv("COMPOSE_PROJECT_NAME"):
        raise SystemExit("Require a named disposable Compose lab")
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        try:
            run(Path(folder), browser)
        finally:
            browser.close()
