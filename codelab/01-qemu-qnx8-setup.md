# Lab 01: Headless QNX SDP 8.0 & KVM-Accelerated QEMU Setup

**Estimated Time**: 8 minutes | **Next**: [Lab 02 -- Microkernel IPC & ClockCycles](02-microkernel-ipc.md)

## Objectives

1. Prepare an x86_64 Ubuntu 24.04 host with working hardware virtualization (`/dev/kvm`).
2. Install **QNX SDP 8.0** headlessly via `qnxsoftwarecenter_clt` (no GUI/X11 needed).
3. Build and boot a **QNX OS 8.0.0** QEMU `x86_64` image with the instrumented microkernel (`procnto-smp-instr`), passwordless SSH (`:2222`), and `qconn` (`:8000`).

---

## Step 1: Provision a KVM-Capable x86_64 Host

QNX SDP 8.0 host toolchains target x86_64 Linux/Windows. If you develop on an **Apple Silicon (`arm64`) Mac**, avoid slow software TCG emulation by provisioning an on-demand cloud x86_64 VM with nested Intel VT-x virtualization enabled:

```bash
# Example on Google Cloud Compute Engine (stop the VM whenever you are done)
gcloud compute instances create qnx8-dev-vm \
  --zone=us-central1-a \
  --machine-type=n2-standard-4 \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=50GB \
  --boot-disk-type=pd-balanced \
  --enable-nested-virtualization
```

Inside your Ubuntu 24.04 host, install QEMU/KVM and verify hardware virtualization:

```bash
sudo usermod -aG kvm "$USER"
sudo apt-get update && sudo apt-get install -y \
  qemu-system-x86 qemu-utils cpu-checker tmux python3 netcat-openbsd
# Re-login once so the `kvm` group takes effect, then verify:
grep -cw vmx /proc/cpuinfo
kvm-ok
```

Expected output:

```text
8
INFO: /dev/kvm exists
KVM acceleration can be used
```

---

## Step 2: Headless QNX SDP 8.0 Installation (`qnxsoftwarecenter_clt`)

1. Register a free non-commercial **QNX Everywhere 8.0** license at `https://www.qnx.com/products/everywhere/` and confirm status is **Deployed** in myQNX License Manager.
2. Download the Linux installer (`qnx-setup-2.0.4-*-linux.run`) from your myQNX account onto the Ubuntu host, then install QNX Software Center silently without a display server:

```bash
chmod +x ~/qnx-setup-2.0.4-*-linux.run
mkdir -p ~/qnx
~/qnx-setup-2.0.4-*-linux.run force-override disable-auto-start agree-to-license-terms ~/qnx
```

3. Use a temporary, mode-`600` options file (deleted automatically on exit) so your credentials never appear in shell history or `ps`:

```bash
OPT_FILE=$(mktemp) && chmod 600 "$OPT_FILE"
trap 'rm -f "$OPT_FILE"' EXIT
read -rp "myQNX email: " QNX_USER
read -rsp "myQNX password: " QNX_PASS && echo ""
printf '%s\n' "-myqnx.user" "$QNX_USER" "-myqnx.password" "$QNX_PASS" > "$OPT_FILE"

CLT=~/qnx/qnxsoftwarecenter/qnxsoftwarecenter_clt
"$CLT" @"$OPT_FILE" -syncLicenseKeys
"$CLT" @"$OPT_FILE" -activateAll
"$CLT" @"$OPT_FILE" -mirrorBaseline qnx800
"$CLT" @"$OPT_FILE" -installBaseline com.qnx.qnx800 -destination ~/qnx800 -cleanInstall
```

Verify the toolchain:

```bash
source ~/qnx800/qnxsdp-env.sh
qcc -V
```

Expected output includes both `12.2.0,gcc_ntox86_64` and `12.2.0,gcc_ntoaarch64le`.

---

## Step 3: Build & Boot the Instrumented QNX 8.0 QEMU Target

`mkqnximage` defaults to the instrumented microkernel **`procnto-smp-instr`**, enabling `tracelogger` out of the box. Use our helper script to bake a dedicated SSH key, build the disk image (~10 seconds), and boot QEMU with `-enable-kvm -cpu host` and localhost-only port forwarding (`2222 -> 22`, `8000 -> 8000`):

```bash
./scripts/setup_qemu_target.sh start
```

---

## Checkpoint Verification

Verify live target connectivity with QNXPulse:

```bash
PYTHONPATH=host python3 -m qnxpulse status
```

Expected output:

```text
QNX Target  : QNX qnx8-target 8.0.0 ... x86pc x86_64
qconn       : OK (127.0.0.1:8000, rtt=1.42ms, banner='QCONN')
System      : CPU=X86_64 Release=8.0.0 Mem=1872/2047MB free Procs=21 Threads=114
```

## Troubleshooting

| Symptom | Root Cause | Fix |
| :--- | :--- | :--- |
| `kvm-ok` says KVM cannot be used | Nested virtualization not enabled on VM | Recreate or update GCE VM with `--enable-nested-virtualization` on `n2` Intel series |
| Permission denied on `/dev/kvm` | Current shell session lacks `kvm` group | Run `newgrp kvm` or reconnect SSH after `usermod -aG kvm` |
| `qnx-setup-*.run` opens no window / exits | Missing silent flags | Ensure `force-override disable-auto-start agree-to-license-terms` are passed in order |

---

Proceed to **[Lab 02: Microkernel IPC & Nanosecond ClockCycles Benchmarking](02-microkernel-ipc.md)**.
