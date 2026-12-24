"""Two kernel identities, one disposable backend, no Docker access for the second client."""
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from deployments import docker
from approval_policy import Actor
from latency import LIMIT, quality, sample
from latency_smoke import SECONDS, URL, apply_profile, measure, profile
from preview import observe
from trial import TrialLedger
from trial_review import ROOT, exclusive, request

CLIENT = """
import socket, sys
with socket.socket(socket.AF_UNIX) as client:
    client.connect('/review.sock')
    client.sendall((sys.argv[1] + '\\n').encode())
    print(client.makefile().readline())
"""


def mapped(kind, number, reverse=False):
    rows = docker("compose", "exec", "-T", "backend-service", "cat", f"/proc/self/{kind}_map")
    for row in rows.splitlines():
        inside, host, size = map(int, row.split())
        src, dst = (host, inside) if reverse else (inside, host)
        if src <= number < src + size:
            return number - src + dst
    raise RuntimeError("test identity outside container mapping")


def run(folder):
    endpoint = folder / "review.sock"
    policy = folder / "access"
    policy.touch(mode=0o600)
    owner = os.getuid()
    peer = mapped("uid", 12345)
    group = mapped("gid", os.getgid(), reverse=True)
    assert owner != peer
    image = docker("compose", "images", "-q", "backend-service")
    project = observe().project
    with exclusive(project):
        target = profile("0.4", "1200")

    def grant(scope, first="requester"):
        policy.write_text(f"{project} {owner} {first}\n{scope} {peer} approver\n")

    def second(command):
        reply = docker("run", "--rm", "--network=none", "--cap-drop=ALL", "--user", f"12345:{group}",
                       "-v", f"{endpoint}:/review.sock:ro", image, "python", "-c", CLIENT, command)
        return json.loads(reply)

    grant(project)
    service = subprocess.Popen(["python3", "ops-agent/trial_review.py", "--serve", str(policy),
                                "--socket", str(endpoint)])
    try:
        for _ in range(100):
            if endpoint.exists():
                break
            time.sleep(0.1)
        plan = request(endpoint, "propose")
        rid = plan["request_id"]
        approve = "approve " + rid
        denied = {"error": "access denied"}
        assert request(endpoint, approve) == denied
        grant(project, "approver")
        assert request(endpoint, approve) == denied
        grant(project + "-other")
        assert second(approve) == denied
        grant(project, "viewer")
        assert second(approve) == denied
        grant(project)
        assert second("show " + rid) == plan
        assert second(approve)["state"] == "approved_trial"
        assert second(approve)["state"] == "already_closed"
        assert request(endpoint, "show " + rid)["state"] == "approved_trial"
        assert observe() == target
        history = TrialLedger(ROOT / (project + ".sqlite3")).history(rid)
        assert [event[1:] for event in history[:2]] == [
            (f"uid-{owner}", "pending"), (f"uid-{peer}", "approved_trial")]
        print("DISTINCT_PEER_APPROVAL_OK", flush=True)
        actor = Actor(f"uid-{owner}", "requester")
        grant(project + "-other")
        with exclusive(project) as path:
            db = TrialLedger(path)
            revoked, _ = db.load(rid)
            if db.claim(revoked, actor, observe, policy=policy) != "authorization_lost":
                raise RuntimeError("revoked approval was not blocked")
            assert observe() == target
        grant(project)
        assert request(endpoint, "show " + rid)["state"] == "authorization_lost"
        fresh = request(endpoint, "propose")["request_id"]
        assert second("approve " + fresh)["state"] == "approved_trial"
        with exclusive(project) as path:
            db = TrialLedger(path)
            approved, _ = db.load(fresh)
            before = measure()
            baseline = sample(URL, before, SECONDS)
            if quality(baseline, SECONDS) != "valid" or baseline["p95_ms"] <= LIMIT:
                raise RuntimeError("expected baseline breach")
            if db.claim(approved, actor, observe, policy=policy) != "applying":
                raise RuntimeError("reservation refused")
            if db.dispatch(approved, actor, observe, policy=policy) != "dispatching":
                raise RuntimeError("dispatch refused")
            state, report = apply_profile(db, approved, before, True, "dispatching")
            assert state == "recovered", report
            assert db.dispatch(approved, actor, observe, policy=policy) == "not_reserved"
            print("PEER_REAUTH_RECOVERY_OK", report["before"]["p95_ms"], report["after"]["p95_ms"])
    finally:
        service.terminate()
        service.wait(timeout=10)


if __name__ == "__main__":
    if os.getenv("DISPOSABLE_LAB") != "1":
        raise SystemExit("disposable test stack required")
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
