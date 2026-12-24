#!/usr/bin/env bash
# Boot a disposable x86-64 guest with no disks, NICs, or host mounts.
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
node_exporter --web.listen-address=127.0.0.1:9100 --collector.disable-defaults \
    --collector.meminfo --collector.cpu >/tmp/exporter.log 2>&1 &
pid=$!
for attempt in $(seq 1 30); do
    if wget -q -T 3 -O /tmp/sample http://127.0.0.1:9100/metrics 2>/dev/null; then break; fi
    sleep 1
done
grep -q '^node_cpu_seconds_total{' /tmp/sample
grep -q '^node_memory_MemAvailable_bytes ' /tmp/sample
echo VM_METRICS_OK
kill "$pid"
wait "$pid" 2>/dev/null || true
if wget -q -T 3 -O /tmp/after http://127.0.0.1:9100/metrics 2>/dev/null; then exit 1; fi
echo VM_EXPORTER_STOP_OK
GUEST
chmod +x "$work/root/init"
(cd "$work/root" && find . -print0 | cpio --null --quiet -o -H newc | gzip -1 > "$work/init.gz")
rom=()
if [[ -n ${VM_BIOS:-} ]]; then rom+=(-bios "$VM_BIOS"); fi
if [[ -n ${VM_ROM_DIR:-} ]]; then rom+=(-L "$VM_ROM_DIR"); fi
timeout 150 qemu-system-x86_64 "${rom[@]}" -accel tcg -cpu max -m 384 -nodefaults \
    -display none -serial stdio -nic none -no-reboot -kernel "$VM_KERNEL" \
    -initrd "$work/init.gz" -append 'console=ttyS0 panic=1 quiet' | tee "$work/serial"
grep -q '^VM_METRICS_OK' "$work/serial"
grep -q '^VM_EXPORTER_STOP_OK' "$work/serial"
