"""Inspect the running Compose lab and exercise review with two synthetic identities."""
import json
import subprocess
import tempfile
from pathlib import Path

from approval import Ledger
from approval_policy import Actor, Target
from deployments import docker

FIELDS = ('{{.State.Running}} {{index .Config.Labels "com.docker.compose.project"}} '
          '{{index .Config.Labels "com.docker.compose.service"}} {{.State.StartedAt}} '
          '{{range .Config.Env}}{{if or (eq (index (split . "=") 0) "TAIL_RATE") '
          '(eq (index (split . "=") 0) "TAIL_MAX_MS") (eq (index (split . "=") 0) "TAIL_MIN_MS")}}'
          '{{println .}}{{end}}{{end}}')


def observe():
    container, = docker("compose", "ps", "-q", "backend-service").split()
    running, project, service, started, *pairs = docker(
        "inspect", "--type", "container", "--format", FIELDS, container).split()
    if running != "true" or service != "backend-service" or len(pairs) != 3:
        raise ValueError("unexpected backend")
    env = dict(pair.split("=", 1) for pair in pairs)
    return Target(project, container, started, env["TAIL_RATE"], env["TAIL_MAX_MS"], env["TAIL_MIN_MS"])


def recheck():
    try:
        return observe()
    except (OSError, subprocess.SubprocessError, KeyError, ValueError):
        return None


def demo():
    with tempfile.TemporaryDirectory() as folder:
        ledger = Ledger(Path(folder) / "review.db")
        plan = ledger.request(Actor("demo-requester", "requester"), observe())
        before = {"TAIL_RATE": plan.target.rate, "TAIL_MAX_MS": plan.target.maximum}
        after = {"TAIL_RATE": plan.new_rate, "TAIL_MAX_MS": plan.new_maximum}
        outcome = ledger.review(plan, Actor("demo-reviewer", "approver"), "approve", recheck)
        return {"mode": "simulation", "executed": False, "operation": plan.operation,
                "service": plan.service, "policy": plan.policy, "expires_at": plan.expires,
                "before": before, "after": after, "rollback": before,
                "impact": "Recreating the backend may interrupt requests.",
                "verify": "Check scrape health and p95 after a full 5-minute window with traffic.",
                "decision": outcome, "audit": ledger.history(plan.request_id)}


if __name__ == "__main__":
    try:
        result = demo()
    except (OSError, subprocess.SubprocessError, KeyError, ValueError):
        raise SystemExit("Preview unavailable. Check the running backend and make slow profile.")
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["decision"] == "approved_preview" else 1)
