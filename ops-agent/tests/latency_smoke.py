"""Disposable lab only. Compare real Prometheus windows with and without load."""
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import urlopen

from approval_policy import Actor
from preview import observe, recheck
from trial import TrialLedger
from trial_review import exclusive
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


def profile(rate, maximum):
    env = dict(os.environ, TAIL_RATE=rate, TAIL_MAX_MS=maximum)
    subprocess.run(["docker", "compose", "up", "-d", "--no-build", "--no-deps",
                    "--wait", "--wait-timeout", "60", "backend-service"],
                   env=env, timeout=90, check=True)
    return observe()


def measure():
    with ThreadPoolExecutor(max_workers=2) as workers:
        deadline = time.monotonic() + SECONDS + 12
        list(workers.map(load_until, [deadline, deadline]))
    return int(time.time())


def matches(current, original, rate, maximum):
    return (current.project == original.project and current.container != original.container
            and (current.rate, current.maximum, current.minimum) == (rate, maximum, original.minimum))


def run(path, with_load):
    db = TrialLedger(path)
    requester = Actor("lab-operator", "requester")
    target = observe()
    before = measure()
    initial = sample(URL, before, SECONDS)
    assert quality(initial, SECONDS) == "valid" and initial["p95_ms"] > 500, initial
    plan = db.request(requester, target, lab_trial=True)
    decision = db.review(plan, Actor("lab-peer", "approver"), "approve", recheck)
    if decision != "approved_trial":
        raise RuntimeError("trial not approved")
    if db.claim_fixture(plan, requester, recheck) != "applying":
        raise RuntimeError("trial refused")
    if observe() != target:
        db.advance(plan, "applying", "manual_review")
        raise RuntimeError("target drift")
    return apply_profile(db, plan, before, with_load, "applying")


def apply_profile(db, plan, before, with_load, phase):
    target = plan.target
    try:
        applied = profile(plan.new_rate, plan.new_maximum)
        if not matches(applied, target, plan.new_rate, plan.new_maximum):
            raise RuntimeError("unexpected replacement")
        db.advance(plan, phase, "verifying")
        phase = "verifying"
        if with_load:
            after = measure()
        else:
            time.sleep(SECONDS + 12)
            after = int(time.time())
        report = compare(URL, before, after, SECONDS)
        if observe() != applied:
            raise RuntimeError("verification target changed")
        if report["result"] == "recovered":
            db.advance(plan, phase, "recovered", report)
        else:
            db.advance(plan, phase, "rolling_back", report)
            phase = "rolling_back"
            if observe() != applied:
                raise RuntimeError("rollback target changed")
            restored = profile(target.rate, target.maximum)
            if not matches(restored, applied, target.rate, target.maximum):
                raise RuntimeError("rollback mismatch")
            db.advance(plan, phase, "rolled_back")
    except Exception:
        db.advance(plan, phase, "manual_review")
        raise
    reopened = TrialLedger(db.path)
    if not plan.requester.startswith("uid-"):
        assert reopened.claim_fixture(plan, Actor(plan.requester, "requester"), recheck) == "not_approved"
    return reopened.result(plan.request_id)


if __name__ == "__main__":
    if os.getenv("DISPOSABLE_LAB") != "1":
        raise SystemExit("Requires DISPOSABLE_LAB=1 on an isolated test stack")
    with exclusive(observe().project) as path:
        profile("0.4", "1200")
        state, failed = run(path, False)
        assert state == "rolled_back" and failed["after"]["quality"] == "insufficient_traffic", failed
        print("TRIAL_ROLLBACK_OK", flush=True)
        state, report = run(path, True)
        assert state == "recovered", report
        print("LATENCY_SMOKE_OK", report["seconds"], report["before"]["p95_ms"],
              report["after"]["p95_ms"])
