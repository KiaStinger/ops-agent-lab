# Sourced only by the disposable K3s worker scenario.
for attempt in {1..30}; do
    if [[ -n $(ctl get nodes -o name) ]]; then break; fi
    sleep 2
done
ctl wait --for=condition=Ready nodes --all --timeout=120s
# Import pinned images so kubelet needs no registry credentials or external access.
for image in busybox:1.37.0@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028 \
             rancher/mirrored-pause:3.6@sha256:74c4244427b7312c5b901fe0f67cbc53683d06f4f24c6faee65d4182bf0fa893; do
    docker pull "$image" >/dev/null
    docker tag "$image" "${image%@*}"
    # Use the Docker manifest so containerd never resolves absent multi-arch index entries.
    docker save --platform=linux/amd64 "${image%@*}" | tar --delete -f - index.json oci-layout | \
        docker exec -i "$server" ctr --address /run/k3s/containerd/containerd.sock --namespace k8s.io images import --local --snapshotter native - >/dev/null
done
python3 - "$test_dir/recovery_app.sh" <<'PY' | docker exec -i "$server" kubectl create -f -
import json
import sys
from pathlib import Path

print(json.dumps({
    "apiVersion": "v1", "kind": "Pod",
    "metadata": {"name": "lab-pod", "namespace": "ops-lab"},
    "spec": {
        "automountServiceAccountToken": False,
        "volumes": [{"name": "state", "emptyDir": {}}],
        "containers": [{
            "name": "app", "image": "busybox:1.37.0", "imagePullPolicy": "Never",
            "command": ["sh", "-c", Path(sys.argv[1]).read_text()],
            "volumeMounts": [{"name": "state", "mountPath": "/state"}],
            "readinessProbe": {"httpGet": {"path": "/health", "port": 8080},
                               "periodSeconds": 2, "failureThreshold": 1}
        }]
    }
}))
PY
uid=$(ctl get pod lab-pod -o jsonpath='{.metadata.uid}')
test -n "$uid"
observe running_not_ready
ctl exec lab-pod -- touch /state/fail
observe ready_after_restart
test "$(ctl get pod lab-pod -o jsonpath='{.metadata.uid}')" = "$uid"
test "$(ctl get pod lab-pod -o jsonpath='{.status.containerStatuses[0].lastState.terminated.exitCode}')" = 42
test "$(ctl get pod lab-pod -o jsonpath='{.status.containerStatuses[0].restartCount}')" = 1
test "$(ctl exec lab-pod -- wget -Y off -qO- http://127.0.0.1:8080/health)" = recovered
echo K3S_RECOVERY_OK
