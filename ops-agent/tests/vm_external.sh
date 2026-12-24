# Sourced by vm_smoke.sh in external mode.
: "${VM_MODULES:?guest kernel modules directory}"
for name in failover net_failover virtio_net; do
    xz -dc "$(find "$VM_MODULES" -name "$name.ko.xz" -print -quit)" > "$work/root/$name.ko"
done
cat > "$work/probes.yml" <<'EOF'
modules:
  health:
    prober: http
    timeout: 2s
    http:
      preferred_ip_protocol: ip4
      valid_status_codes: [200]
      fail_if_body_not_matches_regexp: ['^vm-ok']
EOF
cat > "$work/prom.yml" <<'EOF'
global:
  scrape_interval: 3s
  scrape_timeout: 2500ms
scrape_configs:
  - job_name: vm-node
    static_configs:
      - targets: ['127.0.0.1:19100']
  - job_name: vm-http
    metrics_path: /probe
    params:
      module: [health]
      target: ['http://127.0.0.1:18082/health']
    static_configs:
      - targets: ['127.0.0.1:19115']
EOF
blackbox_exporter --config.file="$work/probes.yml" --web.listen-address=127.0.0.1:19115 > "$work/blackbox.log" 2>&1 &
probe=$!
prometheus --config.file="$work/prom.yml" --web.listen-address=127.0.0.1:19091 --storage.tsdb.path="$work/db" > "$work/prom.log" 2>&1 &
prom=$!
cleanup_vm() {
    kill "$prom" 2>/dev/null || true
    if [[ -n $probe ]]; then kill "$probe" 2>/dev/null || true; fi
    wait 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup_vm EXIT
sleep 1
kill -0 "$probe" && kill -0 "$prom" || { tail "$work/"*.log; exit 1; }
net=(-netdev user,id=lab,restrict=on,hostfwd=tcp:127.0.0.1:19100-:9100,hostfwd=tcp:127.0.0.1:18082-:8080
     -device virtio-net-pci,netdev=lab,romfile=)
runner=(env PYTHONPATH="$test_dir/.." python3 "$test_dir/vm_external.py")
