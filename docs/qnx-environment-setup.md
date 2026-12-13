# Setting up a QNX 8.0 target in QEMU

ResMgr Studio builds drivers with the QNX toolchain and tests them on a real QNX 8.0 system running in QEMU. This guide sets that up on Linux, or on Windows through WSL2 with Ubuntu 24.04. Allow about an hour, most of it spent on the SDP download.

## 1. Get QNX SDP 8.0

1. Create a myQNX account and request the free **non-commercial licence** for QNX SDP 8.0.
2. When the licence email arrives, accept the licence agreement and deploy the licence to your account.
3. Download the **QNX Software Center** for Linux and run the installer.
4. In the Software Center, install **QNX SDP 8.0** into `~/qnx800`.

Your licence serial number belongs to you. Keep it out of any repository.

Check the toolchain:

```bash
source ~/qnx800/qnxsdp-env.sh
qcc -V          # should list gcc_ntox86_64 among the targets
```

## 2. Install QEMU and enable KVM

```bash
sudo apt install -y qemu-system-x86 qemu-utils
sudo usermod -aG kvm $USER
```

Log out and back in so the group change applies. On WSL, close every Ubuntu window and run `wsl --shutdown` from PowerShell. Then check:

```bash
id -nG | grep -w kvm      # your user is in the kvm group
```

Without KVM the VM still runs, but much more slowly.

## 3. Build and start the QNX VM

From the repository root:

```bash
scripts/qnx-vm/build-image.sh     # once; about a minute
scripts/qnx-vm/start-vm.sh        # boots in about 15 seconds
```

The image lives in `~/qnx-vm`, outside the repository. A dedicated ssh key, `~/.ssh/qnx_vm`, is created on first use and built into the image.

The VM uses QEMU's user-mode networking, which forwards `127.0.0.1:2222` to the VM's ssh port. It needs no bridge and no `sudo`. Log in with:

```bash
ssh -i ~/.ssh/qnx_vm -p 2222 root@127.0.0.1
```

Stop it with `scripts/qnx-vm/stop-vm.sh`. The serial console log is in `~/qnx-vm/output/console.log`.

## 4. Try a driver by hand

```bash
source ~/qnx800/qnxsdp-env.sh
resmgr generate examples/thermo.yaml -o build
cd build/thermo && make

scp -i ~/.ssh/qnx_vm -P 2222 bin/* root@127.0.0.1:/tmp/
ssh -i ~/.ssh/qnx_vm -p 2222 root@127.0.0.1
```

Then, on QNX:

```sh
cd /tmp
./thermo_resmgr &
./thermo_test              # every check passes
slay thermo_resmgr

./thermo_resmgr &
cat /dev/thermo            # prints 22
echo 30 > /dev/thermo
cat /dev/thermo            # prints 30
slay thermo_resmgr
```

The test client expects a freshly started driver, because it checks the initial values first. That's why the driver is restarted before the manual experiments.

`resmgr run` automates every step from building to deploying, testing and stopping the driver.

## Settings you can change

| Variable | Default | Used by |
|---|---|---|
| `QNX_SDP_DIR` | `~/qnx800` | `build-image.sh` |
| `QNX_VM_DIR` | `~/qnx-vm` | all three scripts |
| `QNX_VM_KEY` | `~/.ssh/qnx_vm` | `build-image.sh`, `start-vm.sh` |
| `QNX_VM_PORT` | `2222` | `start-vm.sh` |
