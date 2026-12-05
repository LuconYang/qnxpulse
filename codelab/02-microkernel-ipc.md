# Lab 02: Microkernel IPC & Nanosecond ClockCycles Benchmarking

**Estimated Time**: 7 minutes | **Previous**: [Lab 01](01-qemu-qnx8-setup.md) | **Next**: [Lab 03 -- Priority Inversion](03-priority-inversion.md)

## Objectives

1. Understand QNX 8.0 synchronous microkernel message passing (`ChannelCreate`, `ConnectAttach`, `MsgSend`, `MsgReceive`, `MsgReply`).
2. Cross-compile QNXPulse target probes for both `x86_64` and `aarch64le` with `-Wall -Wextra -Werror`.
3. Measure sub-2-microsecond baseline IPC latency using 64-bit hardware `ClockCycles()` and see why RT core affinity (`_NTO_TCTL_RUNMASK`) eliminates SMP tail jitter.

---

## Step 1: How QNX 8.0 Microkernel IPC Works

Unlike monolithic kernels where drivers and filesystems execute inside kernel space, QNX 8.0 runs services as isolated user-space processes communicating through synchronous kernel-mediated channels:

1. Server creates a channel: `int chid = ChannelCreate(0);`
2. Client attaches a connection: `int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);`
3. Client calls `MsgSend(coid, &req, sizeof(req), &resp, sizeof(resp))` and transitions to `SEND`-/`REPLY`-blocked state until the server completes `MsgReceive()` and `MsgReply()`.
4. Timing uses QNX's non-blocking hardware timestamp counter `ClockCycles()` scaled by `SYSPAGE_ENTRY(qtime)->cycles_per_sec` (~2.797 GHz on our KVM host -> ~0.35 ns resolution).

Inspect the complete implementation in [`target/src/qpulse_ipc_bench.c`](../target/src/qpulse_ipc_bench.c).

---

## Step 2: Dual-Architecture Cross-Compilation

Build all 3 native QNX 8.0 C11 target tools for both `x86_64` and `aarch64le`:

```bash
source ~/qnx800/qnxsdp-env.sh
make target-all
file target/build/x86_64/qpulse_ipc_bench target/build/aarch64le/qpulse_ipc_bench
```

Expected output:

```text
target/build/x86_64/qpulse_ipc_bench:    ELF 64-bit LSB pie executable, x86-64, ..., interpreter /usr/lib/ldqnx-64.so.2
target/build/aarch64le/qpulse_ipc_bench: ELF 64-bit LSB pie executable, ARM aarch64, ..., interpreter /usr/lib/ldqnx-64.so.2
```

Deploy the `x86_64` binaries to the live QNX 8.0 QEMU target:

```bash
ssh -i ~/.ssh/id_ed25519_qnx_target -p 2222 root@127.0.0.1 "mkdir -p /tmp/qpulse"
scp -i ~/.ssh/id_ed25519_qnx_target -P 2222 target/build/x86_64/* root@127.0.0.1:/tmp/qpulse/
```

---

## Step 3: Measure Pure Microkernel IPC Baseline

Run 1,000 back-to-back `MsgSend`/`MsgReply` round-trips pinned to isolated RT core `CPU 1` (`work_us = 0`, no interference):

```bash
PYTHONPATH=host python3 -m qnxpulse bench \
  --mode inherit --iterations 1000 --work-us 0 --period-us 0 --cpu 1
```

Verified output on KVM QNX 8.0.0:

```text
IPC Bench (inherit, interference=False): p50=1.65us p95=1.67us p99=2.05us max=49.61us miss=0.00%
Diagnosis: HEALTHY (score=100/100)
  [INFO] QNX-HEALTHY -- QNX 8.0 Real-Time Determinism Verified
```

---

## Why Core Pinning (`_NTO_TCTL_RUNMASK`) Matters

Notice the dramatic difference observed during our validation on the exact same 2-vCPU QNX 8.0 QEMU target:

| Configuration | P50 Latency | P99 Latency | Why |
| :--- | :---: | :---: | :--- |
| Unpinned threads (free SMP migration across CPU 0/1) | `1.52 us` | `93.98--103.50 us` | Cross-core IPI wakeups + SSH/network IRQ contention on CPU 0 |
| Pinned to isolated RT core (`ThreadCtl(_NTO_TCTL_RUNMASK, 1<<1)`) | `1.65 us` | **`2.05 us`** (**~50x tighter**) | Eliminates cross-CPU migration and isolates RT threads from CPU 0 housekeeping |

---

## Checkpoint Verification

- Confirm both `x86_64` and `aarch64le` binaries compiled with zero warnings (`-Werror`).
- Confirm `p50` is under `5 us` and `Diagnosis: HEALTHY (score=100/100)` is printed.

Proceed to **[Lab 03: Reproducing & Fixing Priority Inversion](03-priority-inversion.md)**.
