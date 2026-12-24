"""Disposable Compose lab only. The harness, never the preview, changes the backend."""
import json
import subprocess
import tempfile
from pathlib import Path

from approval import Ledger
from approval_policy import Actor
from preview import observe, recheck


def profile(name):
    subprocess.run(["make", name], check=True, stdout=subprocess.DEVNULL)
    target = observe()
    return {"TAIL_RATE": target.rate, "TAIL_MAX_MS": target.maximum}


with tempfile.TemporaryDirectory() as folder:
    ledger = Ledger(Path(folder) / "lab.db")
    slow = profile("slow")
    before = observe()
    result = json.loads(subprocess.check_output(["make", "-s", "preview"]))
    assert result["decision"] == "approved_preview" and result["executed"] is False
    assert before == observe() and slow == result["before"]
    plan = ledger.request(Actor("tester", "requester"), before)
    subprocess.run(["docker", "compose", "restart", "backend-service"], check=True)
    assert ledger.review(plan, Actor("peer", "approver"), "approve", recheck) == "target_changed"
    assert profile("calm") == result["after"]
    assert profile("slow") == result["rollback"]
    assert profile("calm") == result["after"]
    print("PREVIEW_RESTART_ROLLBACK_OK")
