#!/usr/bin/env bash
# QNXPulse helper: build & launch a headless KVM-accelerated QNX 8.0 x86_64 QEMU target
# Requires: QNX SDP 8.0 sourced (`source ~/qnx800/qnxsdp-env.sh`), qemu-system-x86_64, tmux, /dev/kvm
set -euo pipefail

ACTION="${1:-start}"
QEMU_DIR="${QNX_QEMU_DIR:-$HOME/qnx_qemu_x86_64}"
SSH_KEY="${QNX_TARGET_SSH_KEY:-$HOME/.ssh/id_ed25519_qnx_target}"
SSH_PORT="${QNX_SSH_PORT:-2222}"
QCONN_PORT="${QNX_QCONN_PORT:-8000}"
SESSION="${QNX_TMUX_SESSION:-qnx8-qemu}"

ensure_sdp() {
  if ! command -v mkqnximage >/dev/null 2>&1; then
    if [ -f "$HOME/qnx800/qnxsdp-env.sh" ]; then
      # shellcheck disable=SC1091
      source "$HOME/qnx800/qnxsdp-env.sh"
    else
      echo "[ERROR] mkqnximage not found. Please source qnxsdp-env.sh first." >&2
      exit 1
    fi
  fi
}

build_image() {
  ensure_sdp
  mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
  if [ ! -f "$SSH_KEY" ]; then
    ssh-keygen -q -t ed25519 -N "" -C "qnxpulse-target" -f "$SSH_KEY"
  fi
  mkdir -p "$QEMU_DIR"
  cd "$QEMU_DIR"
  mkqnximage \
    --type=qemu \
    --arch=x86_64 \
    --cpu=2 \
    --ram=2G \
    --hostname=qnx8-target \
    --graphics=no \
    --sshd-pregen=yes \
    --io-sock-diag=yes \
    --ssh-ident="${SSH_KEY}.pub" \
    --noprompt \
    --build
  echo "[OK] Built QNX 8.0 x86_64 QEMU image in $QEMU_DIR/output"
}

start_vm() {
  if [ ! -f "$QEMU_DIR/output/disk-qemu.vmdk" ]; then
    build_image
  fi
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    echo "[OK] QEMU session '$SESSION' is already running."
    return 0
  fi
  KVM_FLAGS=""
  if [ -r /dev/kvm ] && [ -w /dev/kvm ]; then
    KVM_FLAGS="-enable-kvm -cpu host"
  else
    echo "[WARN] /dev/kvm unavailable; falling back to TCG emulation (slower)." >&2
    KVM_FLAGS="-cpu max"
  fi
  tmux new-session -d -s "$SESSION" \
    "qemu-system-x86_64 -smp 2 -m 2G ${KVM_FLAGS} \
      -drive file=${QEMU_DIR}/output/disk-qemu.vmdk,if=ide,id=drv0 \
      -netdev user,id=net0,hostfwd=tcp:127.0.0.1:${SSH_PORT}-:22,hostfwd=tcp:127.0.0.1:${QCONN_PORT}-:8000 \
      -device virtio-net-pci,netdev=net0,mac=52:54:00:12:34:56 \
      -serial mon:stdio -nographic 2>&1 | tee ${QEMU_DIR}/serial.log"
  echo "[INFO] Waiting for QNX 8.0 target SSH on 127.0.0.1:${SSH_PORT}..."
  for _ in $(seq 1 30); do
    if ssh -i "$SSH_KEY" -p "$SSH_PORT" \
      -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
      -o ConnectTimeout=2 -o BatchMode=yes root@127.0.0.1 "uname -a" 2>/dev/null; then
      echo "[OK] QNX 8.0 target is ready (SSH:${SSH_PORT}, qconn:${QCONN_PORT})."
      return 0
    fi
    sleep 1
  done
  echo "[ERROR] Timed out waiting for QNX SSH. Check ${QEMU_DIR}/serial.log" >&2
  exit 1
}

stop_vm() {
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    tmux kill-session -t "$SESSION"
    echo "[OK] Stopped QEMU session '$SESSION'."
  else
    echo "[INFO] Session '$SESSION' is not running."
  fi
}

case "$ACTION" in
  build) build_image ;;
  start) start_vm ;;
  stop)  stop_vm ;;
  status)
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      echo "RUNNING (tmux session: $SESSION)"
    else
      echo "STOPPED"
    fi
    ;;
  *)
    echo "Usage: $0 {build|start|stop|status}" >&2
    exit 2
    ;;
esac
