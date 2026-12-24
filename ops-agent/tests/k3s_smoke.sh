#!/usr/bin/env bash
# Create only disposable containers. Never use the host's Kubernetes context.
set -euo pipefail
umask 077
test_dir=$(cd "$(dirname "$0")" && pwd)
flags=()
if [[ ${1:-} == --worker ]]; then
    # Nested kubelet and containerd require a dedicated, disposable runner.
    [[ ${GITHUB_ACTIONS:-} == true && ${LAB_RUNNER:-} == github-hosted ]] || exit 2
    flags=(--privileged)
    options=(--snapshotter=native --pause-image=docker.io/rancher/mirrored-pause:3.6)
else
    options=(--disable-scheduler --disable-agent --egress-selector-mode=disabled)
    : "${SCHEDULER:?path to verified linux amd64 kube-scheduler v1.33.6}"
    echo "10284b4061eb2dc10790826e3f6ae3f59239a7f776b9e09581c069e8ee363d31  $SCHEDULER" | sha256sum -c --status -
fi
work=$(mktemp -d)
server=
metrics=
cleanup() {
    local failed=0
    rm -rf "$work" || failed=1
    if [[ -n $metrics ]]; then docker rm -fv "$metrics" >/dev/null || failed=1; fi
    if [[ -n $server ]]; then docker rm -fv "$server" >/dev/null || failed=1; fi
    return "$failed"
}
trap cleanup EXIT
server=$(docker run -d "${flags[@]}" -p 127.0.0.1::6443 -p 127.0.0.1::8080 \
    rancher/k3s:v1.33.6-k3s1@sha256:d7119ab9e0054692a86a8eda454f2d3370dafc1c3a96b3ace5c5599f0c1e9f15 \
    server "${options[@]}" --disable=coredns,traefik,servicelb,metrics-server,local-storage \
    --disable-network-policy)
ctl() { docker exec "$server" kubectl --namespace=ops-lab "$@"; }
for attempt in {1..60}; do
    if ctl get --raw=/readyz >/dev/null 2>&1; then break; fi
    sleep 2
done
ctl get --raw=/readyz
if [[ ${1:-} != --worker ]]; then
    docker cp "$SCHEDULER" "$server:/bin/lab-scheduler"
    docker exec -d "$server" /bin/lab-scheduler --kubeconfig=/var/lib/rancher/k3s/server/cred/scheduler.kubeconfig --leader-elect=false --secure-port=0
fi
ctl create namespace ops-lab
for account in events-reader phase-reader; do ctl create serviceaccount "$account"; done
ctl create role events-reader --resource=events --verb=list
ctl create role phase-reader --resource=pods --verb=list,watch
for account in events-reader phase-reader; do
    ctl create rolebinding "$account" --role="$account" --serviceaccount="ops-lab:$account"
    ctl create token "$account" --duration=10m > "$work/$account"
done
# Require explicit denials, not connection failures.
deny() {
    local answer
    answer=$(docker exec "$server" kubectl --as="system:serviceaccount:ops-lab:$1" \
        -n "$2" auth can-i "$3" "$4") || [[ $? == 1 ]]
    [[ $answer == no ]]
}
deny events-reader ops-lab list pods
deny events-reader default list events
deny events-reader ops-lab create events
deny phase-reader default list pods
deny phase-reader ops-lab delete pods
deny phase-reader ops-lab list events
docker exec "$server" cat /var/lib/rancher/k3s/server/tls/server-ca.crt > "$work/ca.crt"
python3 - "$work" <<'PY'
import base64
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
ca = base64.b64encode((root / "ca.crt").read_bytes()).decode()
config = {
    "kind": "Config", "apiVersion": "v1", "current-context": "lab",
    "clusters": [{"name": "lab", "cluster": {"server": "https://127.0.0.1:6443",
                                            "certificate-authority-data": ca}}],
    "users": [{"name": "reader", "user": {"token": (root / "phase-reader").read_text().strip()}}],
    "contexts": [{"name": "lab", "context": {"cluster": "lab", "user": "reader"}}],
}
(root / "config").write_text(json.dumps(config))
PY
metrics=$(docker create --network="container:$server" \
    registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.15.0@sha256:db384bf43222b066c378e77027a675d4cd9911107adba46c2922b3a55e10d6fb \
    --kubeconfig=/lab-config --resources=pods --namespaces=ops-lab --metric-allowlist=kube_pod_status_phase,kube_pod_status_ready,kube_pod_container_status_restarts_total)
tar -C "$work" --owner=65534 --group=65534 --transform=s/config/lab-config/ -cf - config | docker cp -a - "$metrics:/"
docker start "$metrics" >/dev/null
for attempt in {1..45}; do
    if ctl get serviceaccount default >/dev/null 2>&1; then break; fi
    sleep 1
done
api=$(docker port "$server" 6443/tcp)
ksm=$(docker port "$server" 8080/tcp)
observe() {
    local report
    for attempt in {1..60}; do
        if report=$(python3 "$test_dir/../k3s_status.py" --ca "$work/ca.crt" \
            --token-file "$work/events-reader" --api-port "${api##*:}" --metrics-port "${ksm##*:}"); then
            if python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["state"] != sys.argv[1])' "$1" <<<"$report"; then
                echo "$report"
                return 0
            fi
        fi
        sleep 2
    done
    echo "$report"
    ctl get pod lab-pod -o 'jsonpath={.status.containerStatuses[0].state.waiting.reason}'
    return 1
}
if [[ ${1:-} == --worker ]]; then
    source "$test_dir/k3s_recovery.sh"
else
    ctl run lab-pod --image=registry.k8s.io/pause:3.10 --restart=Never
    observe pending_with_scheduling_warning
fi
