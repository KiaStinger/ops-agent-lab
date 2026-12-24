"""Run from the root of a disposable Compose lab with Alertmanager and receiver."""
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from webhook_smoke import send, wait_for


@contextmanager
def viewer(root, prometheus=None):
    # Keep config, snapshot and start ledger separate from the operator's files.
    app = root / "ops-agent"
    app.mkdir()
    for module in ("dashboard.py", "deployments.py", "web.py"):
        shutil.copy(Path("ops-agent") / module, app)
    (app / "static").symlink_to(Path("ops-agent/static").resolve())
    with socket.socket() as offline, socket.socket() as listener:
        offline.bind(("127.0.0.1", 0))  # reserved, no listener
        missing = f"http://127.0.0.1:{offline.getsockname()[1]}"
        (app / "config.yaml").write_text(f"prometheus: {{url: {prometheus or missing}}}\n")
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.close()
        password = secrets.token_urlsafe(32)
        env = dict(os.environ, PYTHONPATH=str(Path("ops-agent").resolve()), LOKI_URL=missing,
                   OPS_WEB_PASSWORD=secrets.token_urlsafe(32), OPS_DASHBOARD_PASSWORD=password)
        process = subprocess.Popen([os.getenv("WEB_PYTHON", sys.executable), "web.py", "--port", str(port)],
                                   cwd=app, env=env)
        try:
            for _ in range(150):
                if process.poll() is not None:
                    raise RuntimeError("Dashboard failed to start")
                with socket.socket() as probe:
                    if probe.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.1)
            else:
                raise TimeoutError("Dashboard startup")
            yield f"http://127.0.0.1:{port}/dashboard", password
        finally:
            process.terminate()
            process.wait(10)


def sync(root):
    # Run the production exporter against the real, isolated receiver.
    records = subprocess.check_output(
        ["docker", "compose", "exec", "-T", "receiver", "python", "receiver.py", "list"], timeout=10)
    subprocess.run([sys.executable, str(root / "ops-agent/dashboard.py"), os.environ["COMPOSE_PROJECT_NAME"]],
                   input=records, check=True, timeout=10,
                   env=dict(os.environ, PYTHONPATH=str(Path("ops-agent").resolve())))


def check(page, root, url):
    errors = []
    page.on("pageerror", lambda exc: errors.append(exc))
    page.goto(url)
    expect(page.locator("#chat")).to_be_hidden()
    expect(page.locator("#cards .unknown")).to_have_count(3)
    expect(page.locator("#rules .unknown")).to_have_count(3)
    expect(page.locator("#source")).to_contain_text("Снимок недоступен")

    now = datetime.now(timezone.utc)
    start = now.replace(microsecond=now.microsecond // 1000 * 1000)
    labels = {"alertname": "HighLatency", "scenario": uuid.uuid4().hex}
    send(labels, start, now + timedelta(minutes=2))
    fingerprint = wait_for(start, "firing")
    sync(root)
    page.locator("#refresh").click()
    episode = page.locator(".event").filter(has_text=start.strftime("%Y-%m-%d %H:%M:%S UTC"))
    expect(episode.locator(".firing")).to_have_count(1)
    expect(episode).to_contain_text("HighLatency")
    episode.locator("summary").click()
    expect(episode).to_contain_text("Loki · Источник недоступен")
    expect(episode).to_contain_text("Журнал ещё не создан")
    expect(page.locator("main")).not_to_contain_text(fingerprint)
    page.select_option("#filter", "firing")
    expect(episode).to_have_count(1)

    send(labels, start, datetime.now(timezone.utc) - timedelta(seconds=1))
    assert wait_for(start, "resolved") == fingerprint
    sync(root)
    page.locator("#refresh").click()
    expect(episode).to_have_count(0)
    page.select_option("#filter", "")
    expect(episode).to_have_count(1)
    expect(episode.locator(".resolved")).to_have_count(1)
    expect(page.locator("#HighLatency .unknown")).to_have_count(1)
    expect(page.locator("#error")).to_be_empty()
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert not errors, errors
    print("Viewer verified delivery and resolution while live rule state stayed unknown.")


if __name__ == "__main__":
    if os.getenv("DISPOSABLE_LAB") != "1" or not os.getenv("COMPOSE_PROJECT_NAME"):
        raise SystemExit("Set DISPOSABLE_LAB=1 and COMPOSE_PROJECT_NAME for a disposable lab.")
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
        root = Path(folder)
        with viewer(root) as (url, password):
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
            try:
                page = browser.new_page(http_credentials={"username": "viewer", "password": password})
                check(page, root, url)
            finally:
                browser.close()
