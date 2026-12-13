#!/usr/bin/env bash
# Build a QNX 8.0 x86_64 virtual machine image for QEMU, with ssh enabled.
#
# Usage:  scripts/qnx-vm/build-image.sh
# Needs:  QNX SDP 8.0 installed (default ~/qnx800), QEMU, and KVM access.
#
# The image is written to $QNX_VM_DIR (default ~/qnx-vm), outside the repository,
# and root logs in over ssh with the key $QNX_VM_KEY (default ~/.ssh/qnx_vm).
set -euo pipefail

SDP_DIR="${QNX_SDP_DIR:-$HOME/qnx800}"
VM_DIR="${QNX_VM_DIR:-$HOME/qnx-vm}"
KEY="${QNX_VM_KEY:-$HOME/.ssh/qnx_vm}"

if [ ! -f "$SDP_DIR/qnxsdp-env.sh" ]; then
    echo "QNX SDP not found at $SDP_DIR. Install SDP 8.0 or set QNX_SDP_DIR." >&2
    exit 1
fi
# shellcheck disable=SC1091
source "$SDP_DIR/qnxsdp-env.sh" >/dev/null

if [ ! -f "$KEY" ]; then
    echo "Creating ssh key $KEY"
    mkdir -p "$(dirname "$KEY")"
    ssh-keygen -q -t ed25519 -N '' -C qnx-vm -f "$KEY"
fi

mkdir -p "$VM_DIR"
cd "$VM_DIR"
echo "Building the QNX image in $VM_DIR (this takes about a minute)"
mkqnximage --noprompt --type=qemu --arch=x86_64 \
    --ssh-ident="$KEY.pub" --hostname=resmgr-vm \
    --cpu=2 --ram=1G --data-size=200

echo "Done. Start it with scripts/qnx-vm/start-vm.sh"
