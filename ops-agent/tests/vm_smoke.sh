#!/usr/bin/env bash
# Boot a disposable x86-64 guest with no disks or host mounts.
set -euo pipefail
: "${VM_KERNEL:?Linux kernel}" "${VM_BUSYBOX:?static BusyBox}" "${VM_EXPORTER:?static Node Exporter}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/root"/{bin,dev,proc,sys,tmp}
install -m755 "$VM_BUSYBOX" "$work/root/bin/busybox"
install -m755 "$VM_EXPORTER" "$work/root/bin/node_exporter"
cat > "$work/root/init" <<'GUEST'
#!/bin/busybox sh
export PATH=/bin
/bin/busybox --install -s /bin
trap 'poweroff -f' EXIT
set -eu
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
ip link set lo up
address=127.0.0.1
advance() {
    read -r signal
    test "$signal" = next
}
if [ -f /virtio_net.ko ]; then
    insmod /failover.ko
    insmod /net_failover.ko
    insmod /virtio_net.ko
    ip addr add 10.0.2.15/24 dev eth0
    ip link set eth0 up
    address=0.0.0.0
    mkdir /www
    echo vm-ok >/www/health
    httpd -f -p 8080 -h /www &
    app=$!
fi
start_exporter() {
node_exporter --web.listen-address="$address":9100 --collector.disable-defaults \
    --collector.meminfo --collector.cpu >/tmp/exporter.log 2>&1 &
pid=$!
}
start_exporter
for attempt in $(seq 1 30); do
    if wget -q -T 3 -O /tmp/sample http://127.0.0.1:9100/metrics 2>/dev/null; then break; fi
    sleep 1
done
grep -q '^node_cpu_seconds_total{' /tmp/sample
grep -q '^node_memory_MemAvailable_bytes ' /tmp/sample
echo VM_METRICS_OK
if [ -n "${app:-}" ]; then advance; fi
kill "$pid"
wait "$pid" 2>/dev/null || true
if wget -q -T 3 -O /tmp/after http://127.0.0.1:9100/metrics 2>/dev/null; then exit 1; fi
echo VM_EXPORTER_STOP_OK
if [ -n "${app:-}" ]; then
    advance
    start_exporter
    advance
    kill "$app"
    wait "$app" 2>/dev/null || true
    advance
    echo VM_EXTERNAL_OK
fi
GUEST
net=(-nic none)
runner=()
test_dir=$(cd "$(dirname "$0")" && pwd)
if [[ ${1:-} == --external ]]; then source "$test_dir/vm_external.sh"; fi
chmod +x "$work/root/init"
(cd "$work/root" && find . -print0 | cpio --null --quiet -o -H newc | gzip -1 > "$work/init.gz")
rom=()
if [[ -n ${VM_BIOS:-} ]]; then rom+=(-bios "$VM_BIOS"); fi
if [[ -n ${VM_ROM_DIR:-} ]]; then rom+=(-L "$VM_ROM_DIR"); fi
"${runner[@]}" timeout 210 qemu-system-x86_64 "${rom[@]}" -accel tcg -cpu max -m 384 -nodefaults \
    -display none -serial stdio "${net[@]}" -no-reboot -kernel "$VM_KERNEL" \
    -initrd "$work/init.gz" -append 'console=ttyS0 panic=1 quiet' | tee "$work/serial"
grep -q '^VM_METRICS_OK' "$work/serial"
grep -q '^VM_EXPORTER_STOP_OK' "$work/serial"
if [[ ${1:-} == --external ]]; then grep -q '^VM_EXTERNAL_OK' "$work/serial"; fi
if [[ ${1:-} == --external ]]; then
    wait_state() {
        for attempt in {1..20}; do
            if python3 "$test_dir/../vm.py" | python3 -c '
import json, sys
r = json.load(sys.stdin)
sys.exit(0 if r["state"] == sys.argv[1] and r["node_scrape"] == 0 else 1)' "$1"; then
                echo "$1"
                return
            fi
            sleep 1
        done
        return 1
    }
    wait_state both_failed
    kill "$probe"
    wait "$probe" || true
    probe=
    wait_state unknown
    kill -0 "$prom"
fi
