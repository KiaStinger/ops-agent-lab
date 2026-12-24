#!/usr/bin/env bash
# Debian trixie x86-64. Boot PID 1 and journald without host mounts or disks.
set -euo pipefail
: "${VM_KERNEL:?Linux kernel}" "${VM_BUSYBOX:?static BusyBox}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
root="$work/root"
units="$root/etc/systemd/system"
mkdir -p "$units" "$root"/{dev,proc,sys,run,tmp,var/log,usr/bin,usr/lib}
ln -s usr/bin "$root/bin"
ln -s usr/lib "$root/lib"
ln -s usr/lib64 "$root/lib64"
mkdir -p "$root/usr/lib64"
install -m755 "$VM_BUSYBOX" "$root/usr/bin/busybox"
ln -s busybox "$root/usr/bin/sh"
bins=(/usr/lib/systemd/{systemd,systemd-journald,systemd-executor} /usr/bin/{systemctl,journalctl,python3.13})
cp --parents "${bins[@]}" "$root"
cp -r /usr/lib/python3.13 "$root/usr/lib/"
kmod=/usr/lib/x86_64-linux-gnu/libkmod.so.2
install -D -m644 "$kmod" "$root$kmod"
ldd "$kmod" "${bins[@]}" | awk '/=> \// {print $3}' | sort -u |
while read -r lib; do
    install -D -m755 "$lib" "$root$lib"
done
install -m755 /lib64/ld-linux-x86-64.so.2 "$root/usr/lib64/"
cp /usr/lib/systemd/system/systemd-journald{.service,.socket,-dev-log.socket} "$units"
cp "$(dirname "$0")/../unit_status.py" "$root/"
echo 'root:x:0:0:root:/:/bin/sh' > "$root/etc/passwd"
printf 'root:x:0:\nsystemd-journal:x:999:\n' > "$root/etc/group"
echo 'ID=debian' > "$root/etc/os-release"
ln -s /usr/lib/systemd/systemd "$root/init"
cat > "$units/ops-lab.service" <<'EOF'
[Unit]
DefaultDependencies=no
After=systemd-journald.service
[Service]
ExecStart=/bin/sh /lab
StandardOutput=journal
EOF
cat > "$root/lab" <<'EOF'
if [ -f /run/fail ]; then
    echo '<3>synthetic error'
    busybox sleep 1
    exit 42
fi
if [ ! -f /run/started ]; then
    for i in $(busybox seq 1 25); do echo '<6>synthetic info'; done
    busybox touch /run/started
fi
if [ -x /bin/node_exporter ]; then
    exec busybox httpd -f -p 8080 -h /www
fi
exec busybox sleep 300
EOF
cat > "$units/check.service" <<'EOF'
[Unit]
DefaultDependencies=no
Requires=systemd-journald.service
After=systemd-journald.service
[Service]
Type=oneshot
ExecStart=/bin/sh /check
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0
EOF
cat > "$root/check" <<'EOF'
set -eu
trap 'busybox poweroff -f' EXIT
echo VM_SYSTEMD_BEGIN
if [ -x /bin/node_exporter ]; then
    for name in failover net_failover virtio_net; do busybox insmod "/$name.ko"; done
    busybox ip addr add 10.0.2.15/24 dev eth0
    busybox ip link set eth0 up
    busybox mkdir /www /run/metrics
    echo vm-ok >/www/health
    /bin/node_exporter --web.listen-address=:9100 --collector.disable-defaults \
        --collector.textfile --collector.textfile.directory=/run/metrics >/tmp/exporter.log 2>&1 &
fi
observe() {
    python3.13 -B /unit_status.py
    if [ -x /bin/node_exporter ]; then
        python3.13 -B /unit_status.py --metrics >/run/metrics/unit.tmp
        busybox mv /run/metrics/unit.tmp /run/metrics/unit.prom
        read -r signal
        test "$signal" = next
    fi
}
observe
systemctl --no-ask-password start ops-lab.service
busybox sleep 1
observe
if [ -x /bin/node_exporter ]; then
    echo degraded >/www/health
    observe
    echo vm-ok >/www/health
fi
busybox touch /run/fail
systemctl --no-ask-password restart ops-lab.service
busybox sleep 3
observe
busybox rm /run/fail
systemctl --no-ask-password start ops-lab.service
busybox sleep 1
observe
EOF
net=(-nic none)
runner=()
if [[ ${1:-} == --combined ]]; then
    test_dir=$(cd "$(dirname "$0")" && pwd)
    install -m755 "$VM_EXPORTER" "$root/usr/bin/node_exporter"
    echo StandardInput=tty-force >> "$units/check.service"
    source "$test_dir/vm_external.sh"
    runner=(env PYTHONPATH="$test_dir/.." python3 "$test_dir/vm_combined.py")
fi
(cd "$root" && find . -print0 | cpio --null --quiet -o -H newc --owner=0:0 | gzip -1 > "$work/init.gz")
rom=()
if [[ -n ${VM_BIOS:-} ]]; then rom+=(-bios "$VM_BIOS"); fi
if [[ -n ${VM_ROM_DIR:-} ]]; then rom+=(-L "$VM_ROM_DIR"); fi
"${runner[@]}" timeout 210 qemu-system-x86_64 "${rom[@]}" -accel tcg -cpu max -m 640 -nodefaults \
    -display none -serial stdio "${net[@]}" -no-reboot -kernel "$VM_KERNEL" \
    -initrd "$work/init.gz" -append 'console=ttyS0 panic=1 quiet systemd.unit=check.service systemd.show_status=no' | tee "$work/serial"
python3 - "$work/serial" <<'PY'
import json
import sys
rows = [json.loads(line) for line in open(sys.argv[1]) if line.startswith('{"unit"')]
combined = any(line.startswith("CHECK ") for line in open(sys.argv[1]))
states = ["inactive", "active", "failed", "active"]
if combined:
    states.insert(2, "active")
assert [r["active_state"] for r in rows] == states, rows
assert rows[0]["journal"] == {"state": "empty", "events": 0, "errors": 0}, rows
assert [r["journal"] for r in rows[1:]] == [
    {"state": "sample", "events": 20, "errors": errors} for errors in ([0, 0, 1, 1] if combined else [0, 1, 1])
], rows
PY
