#!/usr/bin/env bash
# Boot the QNX image in the background and wait until ssh answers.
#
# Usage:  scripts/qnx-vm/start-vm.sh
#
# Networking uses QEMU's built-in user mode, so no bridge and no sudo are needed.
# The VM's ssh port is forwarded to 127.0.0.1:$QNX_VM_PORT (default 2222), which
# matches the defaults in target.yaml. The serial console goes to
# $QNX_VM_DIR/output/console.log.
set -euo pipefail

VM_DIR="${QNX_VM_DIR:-$HOME/qnx-vm}"
KEY="${QNX_VM_KEY:-$HOME/.ssh/qnx_vm}"
PORT="${QNX_VM_PORT:-2222}"
OUT="$VM_DIR/output"
PIDFILE="$OUT/qemu.pid"

if [ ! -f "$OUT/ifs.bin" ]; then
    echo "No image in $VM_DIR. Run scripts/qnx-vm/build-image.sh first." >&2
    exit 1
fi

if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "The QNX VM is already running (pid $(cat "$PIDFILE"))."
    exit 0
fi

accel=(-cpu max)
if [ -w /dev/kvm ]; then
    accel=(-enable-kvm -cpu host)
else
    echo "Note: no write access to /dev/kvm, so the VM will be slow." >&2
    echo "      Fix: sudo usermod -aG kvm \$USER, then restart WSL." >&2
fi

qemu-system-x86_64 "${accel[@]}" -smp 2 -m 1G \
    -kernel "$OUT/ifs.bin" \
    -drive "file=$OUT/disk-qemu.vmdk,if=ide,id=drv0" \
    -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:$PORT-:22" \
    -device virtio-net-pci,netdev=net0 \
    -object rng-random,filename=/dev/urandom,id=rng0 \
    -device virtio-rng-pci,rng=rng0 \
    -display none -serial "file:$OUT/console.log" \
    -pidfile "$PIDFILE" -daemonize

echo -n "Waiting for ssh on 127.0.0.1:$PORT "
for _ in $(seq 1 45); do
    if ssh -i "$KEY" -p "$PORT" -o BatchMode=yes -o ConnectTimeout=3 \
           -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
           -o LogLevel=ERROR root@127.0.0.1 true 2>/dev/null; then
        echo
        echo "The QNX VM is up. Log in with: ssh -i $KEY -p $PORT root@127.0.0.1"
        exit 0
    fi
    echo -n "."
    sleep 2
done

echo
echo "ssh did not come up within 90 s. Last lines of the console:" >&2
tail -n 30 "$OUT/console.log" >&2
exit 1
