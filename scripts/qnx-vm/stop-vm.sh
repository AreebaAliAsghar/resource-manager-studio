#!/usr/bin/env bash
# Stop the QNX VM started by start-vm.sh.
set -euo pipefail

PIDFILE="${QNX_VM_DIR:-$HOME/qnx-vm}/output/qemu.pid"

if [ ! -f "$PIDFILE" ] || ! kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "The QNX VM is not running."
    rm -f "$PIDFILE"
    exit 0
fi

pid="$(cat "$PIDFILE")"
kill "$pid"
for _ in $(seq 1 10); do
    kill -0 "$pid" 2>/dev/null || { rm -f "$PIDFILE"; echo "The QNX VM has stopped."; exit 0; }
    sleep 0.5
done
kill -9 "$pid" 2>/dev/null || true
rm -f "$PIDFILE"
echo "The QNX VM has stopped (forced)."
