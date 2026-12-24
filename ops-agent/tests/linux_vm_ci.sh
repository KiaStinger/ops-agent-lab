#!/usr/bin/env bash
# Runs inside the disposable Debian CI container. Keep commands off the guest console.
set -euo pipefail
apt-get update -qq
apt-get install -y --no-install-recommends qemu-system-x86 busybox-static cpio curl ca-certificates xz-utils python3 systemd libkmod2
cd /tmp
kernel=$(apt-cache depends linux-image-cloud-amd64 | awk '/Depends: linux-image-/{print $2}')
apt-get download "$kernel"
dpkg-deb -x linux-image-*.deb guest
file=node_exporter-1.9.1.linux-amd64.tar.gz
curl -fsSL --retry 3 "https://github.com/prometheus/node_exporter/releases/download/v1.9.1/$file" -o "$file"
echo "becb950ee80daa8ae7331d77966d94a611af79ad0d3307380907e0ec08f5b4e8  $file" | sha256sum -c -
tar xzf "$file"
export VM_BUSYBOX=/usr/bin/busybox VM_EXPORTER=/tmp/node_exporter-1.9.1.linux-amd64/node_exporter
file=prometheus-2.53.1.linux-amd64.tar.gz
curl -fsSL --retry 3 "https://github.com/prometheus/prometheus/releases/download/v2.53.1/$file" -o "$file"
echo "2234aa0f66d9f9b854144f6faaaed72a316df7a680d9dad7cb48e49a6fa5332c  $file" | sha256sum -c -
tar xzf "$file"
file=blackbox_exporter-0.26.0.linux-amd64.tar.gz
curl -fsSL --retry 3 "https://github.com/prometheus/blackbox_exporter/releases/download/v0.26.0/$file" -o "$file"
echo "4b1bb299c685ecff75d41e55e90aae8e02a658395fb14092c7f9c5c9d75016c7  $file" | sha256sum -c -
tar xzf "$file"
export PATH="/tmp/prometheus-2.53.1.linux-amd64:/tmp/blackbox_exporter-0.26.0.linux-amd64:$PATH"
export VM_MODULES=/tmp/guest/usr/lib/modules
VM_KERNEL=$(echo /tmp/guest/boot/vmlinuz-*)
export VM_KERNEL
bash /agent/tests/vm_smoke.sh </dev/null
bash /agent/tests/vm_smoke.sh --external </dev/null
bash /agent/tests/systemd_smoke.sh </dev/null
bash /agent/tests/systemd_smoke.sh --combined </dev/null | tee /tmp/combined.log
grep -q '^STALE_SNAPSHOT_OK' /tmp/combined.log
echo VM_SUITE_OK
