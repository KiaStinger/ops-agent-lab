"""Versioned, preview-only policy. Callers supply identities from trusted context."""
from dataclasses import dataclass
import re

VERSION = "lab-latency-v1"
TTL = 300


@dataclass(frozen=True)
class Actor:
    subject: str
    role: str

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", self.subject):
            raise ValueError("expected a pseudonymous subject")


@dataclass(frozen=True)
class Target:
    project: str
    container: str
    started: str
    rate: str
    maximum: str
    minimum: str


@dataclass(frozen=True)
class Preview:
    request_id: str
    requester: str
    created: int
    expires: int
    target: Target
    policy: str = VERSION
    operation: str = "restore_lab_latency"
    service: str = "backend-service"
    new_rate: str = "0.08"
    new_maximum: str = "600"


def propose(request_id, actor, target, now):
    if actor.role != "requester":
        raise PermissionError("requester required")
    if (target.rate, target.maximum, target.minimum) != ("0.4", "1200", "150"):
        raise ValueError("expected the lab slow profile")
    return Preview(request_id, actor.subject, now, now + TTL, target)


def check(plan, actor, decision, now):
    if actor.role != "approver":
        return "wrong_role"
    if actor.subject == plan.requester:
        return "self_review"
    if decision == "reject":
        return "rejected"
    if decision != "approve":
        return "invalid_decision"
    if plan.policy != VERSION:
        return "policy_changed"
    if not plan.created <= now < plan.expires:
        return "expired"
    return "eligible"


def decide(plan, actor, decision, current, now):
    outcome = check(plan, actor, decision, now)
    if outcome != "eligible":
        return outcome
    if current is None:
        return "observation_failed"
    if current != plan.target:
        return "target_changed"
    return "approved_preview"
