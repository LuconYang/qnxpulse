# Lab 03: Reproducing & Fixing Priority Inversion (Channels & `/dev/qpulse`)

**Estimated Time**: 8 minutes | **Previous**: [Lab 02](02-microkernel-ipc.md) | **Next**: [Lab 04 -- Tracelogger Deep Dive](04-tracelogger-deepdive.md)

## Objectives

1. Reproduce real **unbounded priority inversion** on QNX 8.0 by passing `_NTO_CHF_FIXED_PRIORITY` to `ChannelCreate()`.
2. Observe QNX 8.0's native **microkernel priority inheritance** dynamically boosting a low-priority server (`12 -> 30`) via `SchedGet()` (`sched_curpriority`).
3. Verify the exact same real-time guarantee across process boundaries using QNXPulse's native QNX Resource Manager (`/dev/qpulse`) and POSIX `devctl()`.

---

## The Real-Time Scheduling Setup (CPU 1)

Three `SCHED_FIFO` threads share isolated core `CPU 1`:

- **Low-priority Server (`qp_srv_low`, base prio `12`)**: receives requests, performs `150 us` of deterministic work, and replies.
- **Mid-priority Spinner (`qp_spin_mid`, prio `20`)**: executes periodic `1,500 us` CPU bursts separated by `400 us` sleeps.
- **High-priority Real-Time Client (`qp_cli_high`, prio `30`)**: sends a message every `600 us` with a **`500 us` real-time deadline**.

```text
Fixed-priority bug (_NTO_CHF_FIXED_PRIORITY):
  Client(30) --MsgSend--> Server(12)  <== preempted for 1500 us by Spinner(20) !!
  Result: High-priority client misses 100% of 500 us deadlines.

QNX 8.0 native inheritance (ChannelCreate(0)):
  Client(30) --MsgSend--> Server(12 -> 30)  ==> outranks Spinner(20), completes in ~170 us!
  Result: 0% deadline misses, P99 latency drops ~8x--10x.
```

---

## Step 1: Run the Paired Microkernel Channel Experiment

Run both configurations back-to-back under identical prio-20 interference:

```bash
PYTHONPATH=host python3 -m qnxpulse bench --mode compare --out /tmp/compare.json
```

Verified live QNX 8.0.0 output:

```text
=== QNX 8.0 Priority Inversion vs Native Inheritance Comparison ===
  [FIXED BUG]   prio 12->12 | p50=1701.20us  p99=1749.31us  miss=100.00%
  [INHERIT FIX] prio 12->30 | p50=186.83us   p99=225.32us   miss=0.00%
  Impact      : P99 reduced 7.76x (saved 1523.99 us), deadline miss 100.00% -> 0.00%

Diagnosis: CRITICAL (score=20/100)
  [CRITICAL] QNX-PI-001 -- Unbounded Priority Inversion Detected on QNX Channel
    Evidence : Server remained pinned at effective prio 12 (base 12) while servicing
               prio 30 client under prio 20 interference; P99=1749.31 us, deadline_miss=100.00%.
    Fix      : Remove _NTO_CHF_FIXED_PRIORITY from ChannelCreate() so the QNX 8.0
               microkernel automatically floats server priority to match the calling client.
```

Look closely at `prio 12->30`: inside [`qpulse_ipc_bench.c`](../target/src/qpulse_ipc_bench.c), the server calls `SchedGet(0, 0, &sp)` while handling the message and reports `sp.sched_curpriority`. In fixed mode it stays locked at `12`; in native inherit mode the QNX 8.0 microkernel atomically floats it to `30`, immediately preventing preemption by the prio-20 spinner.

![Live QNX 8.0 Priority Inversion vs Native Inheritance](../docs/dashboard-live-compare.png)
*Live QNXPulse oscilloscope on QNX OS 8.0.0: fixed-priority inversion (`1,949 us` P99, `100%` misses) vs native inheritance (`233 us` P99, `0%` misses -- **8.35x faster**), triggering `QNX-PI-001` and `QNX-DL-002` with exact C fix snippets.*

![Native Priority Inheritance Healthy Verification](../docs/dashboard-live-healthy.png)
*Switching to native inheritance flips the CI Regression Gate to `PASS` (`HEALTHY 100/100`, `0%` deadline misses).*

---

## Step 2: Cross-Process Resource Manager Proof (`/dev/qpulse`)

In production QNX systems, drivers and services expose POSIX pathnames via **Resource Managers** (`dispatch_create_channel` + `resmgr_attach` + `iofunc_*`).

[`target/src/qpulse_resmgr.c`](../target/src/qpulse_resmgr.c) mounts `/dev/qpulse` supporting both:
- `cat /dev/qpulse` (`io_read` returning live JSON metrics)
- `devctl(fd, DCMD_QPULSE_PING, &ping, sizeof(ping), &ret)` (`io_devctl` measuring cross-process I/O round-trip)

Run `/dev/qpulse` against a **separate external interference process** (`qpulse_jitter_load` at prio `20`):

```bash
# 1. Fixed-priority resource manager (reproduces cross-process priority inversion)
PYTHONPATH=host python3 -m qnxpulse bench --resmgr --mode fixed --interference

# 2. Native QNX 8.0 priority inheritance (fixes inversion automatically)
PYTHONPATH=host python3 -m qnxpulse bench --resmgr --mode inherit --interference
```

Verified QNX 8.0.0 results:

| `/dev/qpulse` Mode | Observed Server Priority | P50 `devctl` Latency | P99 `devctl` Latency | 500 us Miss Rate |
| :--- | :---: | :---: | :---: | :---: |
| `--fixed-priority` + external prio 20 jitter | `12 -> 12` | `1,704.84 us` | **`1,717.73 us`** | **`99.00%`** |
| Default native inheritance + same jitter | **`12 -> 30`** | `172.26 us` | **`174.70 us`** (**9.8x faster**) | **`0.00%`** |

---

## Engineering Takeaway

- **Never set `_NTO_CHF_FIXED_PRIORITY`** on channels or resource managers servicing real-time clients unless you explicitly prove no lower-priority server can block a higher-priority caller.
- If a server uses internal POSIX mutexes shared across worker threads, also configure `pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT)`.

Proceed to **[Lab 04: Quantifying Dispatch Latency with `tracelogger`](04-tracelogger-deepdive.md)**.
