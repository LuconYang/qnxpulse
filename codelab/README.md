# QNXPulse Codelab: Real-Time Microkernel Diagnostics on QNX 8.0

**Duration**: ~35 minutes | **Hardware Required**: None (QEMU `x86_64` with KVM) | **Level**: Systems / Embedded Developers

Welcome to the hands-on workshop for mastering **QNX 8.0 real-time microkernel observability, priority inheritance, instrumented kernel tracing, and CI latency gating** using **QNXPulse**.

## What You Will Build and Verify

By completing all 5 labs, you will move from a bare Linux x86_64 host (or cloud VM for Apple Silicon Mac developers) to a fully automated real-time diagnostic pipeline:

| Lab | Topic | Time | Key QNX 8.0 Primitives |
| :--- | :--- | :---: | :--- |
| **[Lab 01](01-qemu-qnx8-setup.md)** | Headless QNX SDP 8.0 & KVM QEMU Target Setup | 8 min | `qnxsoftwarecenter_clt`, `mkqnximage`, `procnto-smp-instr`, `qconn` |
| **[Lab 02](02-microkernel-ipc.md)** | Microkernel IPC & RT Core Pinning Benchmarks | 7 min | `ChannelCreate`, `MsgSend`/`MsgReceive`/`MsgReply`, `ClockCycles()`, `_NTO_TCTL_RUNMASK` |
| **[Lab 03](03-priority-inversion.md)** | Reproducing & Fixing Priority Inversion (Channels & `/dev/qpulse`) | 8 min | `_NTO_CHF_FIXED_PRIORITY`, `SchedGet()` (`sched_curpriority`), `resmgr_attach`, `devctl` |
| **[Lab 04](04-tracelogger-deepdive.md)** | Quantifying Dispatch Latency with `tracelogger` | 6 min | `tracelogger`, `traceprinter`, `THREADY -> THRUNNING`, `THINTR`, `SEND_IPI_64` |
| **[Lab 05](05-ci-regression-mcp.md)** | CI Regression Gates, Live SSE Dashboard & MCP Server | 6 min | `qnxpulse diff`, `qnxpulse serve`, `qnxpulse mcp` |

## Prerequisites

- **QNX Everywhere 8.0** free non-commercial license (instant automated approval at `https://www.qnx.com/products/everywhere/`).
- **x86_64 Linux Host with KVM** (Ubuntu 24.04 recommended).
  - *Using an Apple Silicon (`arm64`) Mac?* Lab 01 includes an exact 1-command Google Cloud GCE `n2-standard-4` (`--enable-nested-virtualization`) setup so you get near-native KVM speed instead of slow TCG emulation.
- **Python 3.9+** on your host (no `pip` or `npm` packages required).

## Quick Verification Before You Start

Verify your local checkout and Python runtime in 5 seconds:

```bash
./scripts/run_e2e_regression.sh --offline
```

Expected final line:

```text
=== [SUCCESS] Offline E2E verification passed. ===
```

Ready? Start with **[Lab 01: Headless QNX SDP 8.0 & KVM QEMU Target Setup](01-qemu-qnx8-setup.md)**.
