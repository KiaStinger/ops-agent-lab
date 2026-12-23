"""Shared Kubernetes client factory.

All K8s tools (openshift, optimizer, incident, predictor) use the same
connection logic:

- With a token  → Bearer-auth against a remote OpenShift / managed cluster
- Without token → load ``~/.kube/config`` (minikube, kind, local clusters)

Centralised here to avoid duplicating the same 15 lines in four files.
"""

from __future__ import annotations

from typing import Tuple


def build_k8s_clients(
    token: str,
    api_url: str,
    verify_ssl: bool,
) -> Tuple[object, object, object, object]:
    """Create and return a tuple of Kubernetes API clients.

    Args:
        token:      Bearer token for authentication.  Pass an empty string to
                    fall back to ``~/.kube/config`` (local cluster).
        api_url:    API server URL, e.g. ``https://api.cluster.example.com:6443``.
                    Ignored when *token* is empty.
        verify_ssl: Whether to verify the server's TLS certificate.

    Returns:
        ``(ApiClient, CoreV1Api, AppsV1Api, BatchV1Api)`` — the raw ApiClient
        is included so callers can make custom REST calls when needed.
    """
    from kubernetes import client as k8s_client, config as k8s_config

    if token:
        configuration = k8s_client.Configuration()
        configuration.host = api_url
        configuration.api_key["authorization"] = f"Bearer {token}"
        configuration.verify_ssl = verify_ssl
        api = k8s_client.ApiClient(configuration)
    else:
        k8s_config.load_kube_config()
        api = k8s_client.ApiClient()

    return (
        api,
        k8s_client.CoreV1Api(api),
        k8s_client.AppsV1Api(api),
        k8s_client.BatchV1Api(api),
    )
