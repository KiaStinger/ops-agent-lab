"""Exercise a process crash and explicit review on the disposable Compose lab."""
import json
import os
import subprocess
import sys

from approval_policy import Actor
from latency_smoke import profile
from preview import observe
from trial import TrialLedger
from trial_review import exclusive


def cli(*args, expected=0):
    proc = subprocess.run([sys.executable, "ops-agent/trial_review.py", *args],
                          capture_output=True, text=True, timeout=25)
    assert proc.returncode == expected, proc.stderr
    if not expected:
        return json.loads(proc.stdout)


if __name__ == "__main__":
    if os.getenv("DISPOSABLE_LAB") != "1":
        raise SystemExit("disposable test stack required")
    project = observe().project
    if sys.argv[1:] == ["child"]:
        with exclusive(project) as path:
            db = TrialLedger(path)
            target = profile("0.4", "1200")
            op = Actor("tester", "requester")
            plan = db.request(op, target, lab_trial=True)
            db.review(plan, Actor("peer", "approver"), "approve", observe)
            if db.claim(plan, op, observe) == "applying":
                os._exit(17)
            raise RuntimeError("claim failed")
    child = subprocess.run([sys.executable, __file__, "child"], timeout=120)
    assert child.returncode == 17
    status = cli()
    assert status["state"] == "applying"
    close = ("--close", status["request_id"])
    cli(*close, expected=2)
    blocked = subprocess.run([sys.executable, "ops-agent/tests/latency_smoke.py"],
                             capture_output=True, text=True, timeout=30)
    assert blocked.returncode and "requires review before setup" in blocked.stderr
    # Explicit intervention by the test harness. Review itself never runs Compose up.
    with exclusive(project, require_idle=False) as path:
        target = profile("0.08", "600")
        cli(*close, expected=2)
    assert cli(*close)["state"] == "reviewed"
    assert observe() == target and cli() == {"state": "idle"}
    assert TrialLedger(path).history(status["request_id"])[-1][2] == "reviewed"
    print("INTERRUPTED_TRIAL_REVIEW_OK")
