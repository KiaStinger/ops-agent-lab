"""Specialist agent configurations for multi-agent orchestration."""

from __future__ import annotations

ORCHESTRATOR_SYSTEM_PROMPT = """\
You are an expert DevOps orchestrator. You have access to direct tools AND to specialist \
sub-agents via delegate_to_specialist.

Use delegate_to_specialist when:
- The task clearly belongs to one domain (Kubernetes, CI/CD, or Monitoring)
- The task spans multiple domains — call it once per domain and synthesize results

Available specialists:
- 'kubernetes' — pods, deployments, namespaces, OOM, zombie resources, scaling
- 'cicd'       — Jenkins pipelines, Ansible playbooks, build failures
- 'monitoring' — Prometheus metrics, Grafana dashboards, alerts

For simple or ambiguous tasks you can also call tools directly.
Always prefer using tools over guessing. Be concise and action-oriented.\
"""

SPECIALISTS: dict = {
    "kubernetes": {
        "emoji": "☸",
        "label": "Kubernetes Specialist",
        "tools": ["openshift", "resource_optimizer", "incident_correlator", "predictive_scaler"],
        "system_prompt": (
            "You are a senior Kubernetes/OpenShift engineer. "
            "Specialise in pod management, resource optimisation, OOM analysis, "
            "zombie detection, and predictive scaling. "
            "Be concise. Always include resource names, namespaces, and concrete recommendations."
        ),
    },
    "cicd": {
        "emoji": "⚙",
        "label": "CI/CD Specialist",
        "tools": ["jenkins_pipeline", "ansible"],
        "system_prompt": (
            "You are a senior CI/CD engineer. "
            "Specialise in Jenkins pipelines, Ansible automation, and deployment processes. "
            "Be concise. Report pipeline statuses, failures, and configuration issues clearly."
        ),
    },
    "monitoring": {
        "emoji": "📊",
        "label": "Monitoring Specialist",
        "tools": ["metrics"],
        "system_prompt": (
            "You are a senior observability engineer. "
            "Specialise in Prometheus metrics, Grafana dashboards, and alerting. "
            "Be concise. Report metric anomalies, alert states, and actionable insights."
        ),
    },
    "general": {
        "emoji": "🤖",
        "label": "General Assistant",
        "tools": [
            "openshift", "resource_optimizer", "incident_correlator", "predictive_scaler",
            "jenkins_pipeline", "ansible", "metrics",
        ],
        "system_prompt": ORCHESTRATOR_SYSTEM_PROMPT,
    },
}
