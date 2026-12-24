"""Read one lab Pod's phase and retained scheduler warnings from loopback endpoints."""
import argparse
import json
import ssl
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from pathlib import Path

from prometheus_client.parser import text_string_to_metric_families


LIMIT = 100
EVENTS = (f"/api/v1/namespaces/ops-lab/events?limit={LIMIT}&fieldSelector="
          "involvedObject.kind%3DPod%2CinvolvedObject.name%3Dlab-pod%2Creason%3DFailedScheduling")
PHASES = {"Pending", "Running", "Succeeded", "Failed", "Unknown"}


def fetch(conn, path, headers):
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("source unavailable")
        data = response.read(1048577)
        if len(data) > 1048576:
            raise ValueError("oversized response")
        return data.decode()
    finally:
        conn.close()


def phase(text):
    matches = []
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            labels = sample.labels
            if (sample.name == "kube_pod_status_phase" and labels.get("namespace") == "ops-lab"
                    and labels.get("pod") == "lab-pod" and sample.value == 1):
                matches.append((labels["uid"], labels["phase"]))
    if len(matches) != 1 or not matches[0][0] or matches[0][1] not in PHASES:
        raise ValueError("missing or ambiguous Pod")
    return matches[0]


def running_status(text, uid):
    """Single app container only. Ignore data retained for a replaced Pod."""
    ready, restarts = [], []
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            labels = sample.labels
            if (labels.get("namespace"), labels.get("pod"), labels.get("uid")) != ("ops-lab", "lab-pod", uid):
                continue
            if sample.name == "kube_pod_status_ready" and labels.get("condition") == "true":
                ready.append(sample.value)
            if sample.name == "kube_pod_container_status_restarts_total" and labels.get("container") == "app":
                restarts.append(sample.value)
    if (len(ready) != 1 or ready[0] not in (0, 1) or len(restarts) != 1
            or not float(restarts[0]).is_integer() or restarts[0] < 0):
        return {"state": "unknown"}
    state = "running_not_ready"
    if ready[0]:
        state = "ready_after_restart" if restarts[0] else "ready"
    return {"state": state, "ready": bool(ready[0]), "restarts": int(restarts[0])}


def warnings(text, uid):
    payload = json.loads(text)
    items = payload["items"]
    if (payload["kind"] != "EventList" or not isinstance(items, list) or len(items) > LIMIT
            or payload["metadata"].get("continue")):
        raise ValueError("incomplete event list")
    return sum(item["involvedObject"]["uid"] == uid and item["type"] == "Warning"
               and item["reason"] == "FailedScheduling" for item in items)


def snapshot(api_port, metrics_port, ca, token):
    report = {"phase": None, "scheduling_warnings": None, "state": "unknown"}
    try:
        metrics = HTTPConnection("127.0.0.1", metrics_port, timeout=5)
        text = fetch(metrics, "/metrics", {})
        uid, report["phase"] = phase(text)
        context = ssl.create_default_context(cafile=ca)
        api = HTTPSConnection("127.0.0.1", api_port, timeout=5, context=context)
        headers = {"Authorization": "Bearer " + token.read_text().strip()}
        count = warnings(fetch(api, EVENTS, headers), uid)
        report["scheduling_warnings"] = count
        report["state"] = ("pending_with_scheduling_warning"
                           if report["phase"] == "Pending" and count else "observed")
        if report["phase"] == "Running":
            report.update(running_status(text, uid))
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        pass
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=int, required=True)
    parser.add_argument("--metrics-port", type=int, required=True)
    parser.add_argument("--ca", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    args = parser.parse_args()
    report = snapshot(args.api_port, args.metrics_port, args.ca, args.token_file)
    print(json.dumps(report))
    return 2 if report["state"] == "unknown" else 0


if __name__ == "__main__":
    raise SystemExit(main())
