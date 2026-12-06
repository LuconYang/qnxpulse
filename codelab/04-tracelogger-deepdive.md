# Lab 04: Quantifying `THREADY -> THRUNNING` Dispatch Latency with `tracelogger`

**Estimated Time**: 6 minutes | **Previous**: [Lab 03](03-priority-inversion.md) | **Next**: [Lab 05 -- CI Gates & MCP](05-ci-regression-mcp.md)

## Objectives

1. Capture a real binary `.kev` microkernel trace from QNX 8.0's instrumented kernel (`procnto-smp-instr`).
2. Decode `.kev` events with host `traceprinter -n -v` and parse them with `qnxpulse trace`.
3. Pinpoint exact starving threads (`proc_name/thread_name`, PID, TID) from `THREADY -> THRUNNING` cycle deltas.

---

## How QNX Instrumented Kernel Tracing Works

When your target boots `procnto-smp-instr` (the default in `mkqnximage`), the microkernel records 16-byte cycle-stamped events into ring buffers with minimal overhead:

- `PROCCREATE_NAME` & `PROCTHREAD_NAME`: maps numeric `pid` / `tid` to human-readable names (e.g., `qpulse_ipc_bench/qp_srv_low`).
- `THREADY`: exact 64-bit `ClockCycles()` timestamp when a thread becomes ready to run.
- `THRUNNING`: exact 64-bit `ClockCycles()` timestamp when the QNX scheduler actually dispatches that thread onto a CPU core.
- `THINTR` & `SEND_IPI_64`: hardware interrupt and cross-core inter-processor interrupt activity.
- `MSG_RECEIVEV` / `MSG_REPLYV`: microkernel IPC traffic hotspots.

**Dispatch latency** for a thread is therefore:

```text
dispatch_latency_us = (t_THRUNNING - t_THREADY) * 1e6 / cycles_per_sec
```

---

## Step 1: Capture and Parse a Live `.kev` Trace

On a live QNX 8.0 target:

```bash
PYTHONPATH=host python3 -m qnxpulse trace --buffers 1 --out /tmp/live_trace.json
```

What `qnxpulse trace` executes automatically under the hood:
1. Runs `tracelogger -n 1 -f /tmp/qpulse_live.kev` on the QNX 8.0 target.
2. Transfers `/tmp/qpulse_live.kev` back to the host via SCP (~42 KB per buffer).
3. Pipes it through host `traceprinter -f ... -n -v`.
4. Parses every `t:0x...` record via [`host/qnxpulse/trace_parser.py`](../host/qnxpulse/trace_parser.py), resolving process/thread names and computing per-thread dispatch quantiles.

---

## Step 2: Zero-Instrumentation Profiling of Any Running QNX Process (`qnxpulse watch`)

You do not need to modify or recompile a third-party QNX service to inspect its real-time behavior. Scope both `pidin` thread introspection and `.kev` dispatch latency to any running QNX 8.0 process (such as `io-sock-diag`, `devb-eide`, or your own control daemon):

```bash
# Live target (attaches to io-sock-diag with zero code changes):
PYTHONPATH=host python3 -m qnxpulse watch --proc io-sock-diag

# Or capture a concurrent crime-scene .kev while fixed-priority inversion is actively occurring:
PYTHONPATH=host python3 -m qnxpulse bench --mode compare --with-trace
```

![Zero-Instrumentation Watch on io-sock-diag and /dev/qpulse](../docs/dashboard-live-watch.png)
*Live `procnto-smp-instr` kernel trace scoped to QNX 8.0's `io-sock-diag` network manager (`44.5 KB .kev`, `1,979` events, prio-0 `idle_cpu_*` threads automatically filtered) alongside `/dev/qpulse` Resource Manager & `slog2info` diagnostics.*

You can also parse saved `traceprinter -n -v` dumps offline in CI or on macOS:

```bash
PYTHONPATH=host python3 -m qnxpulse trace \
  --file tests/fixtures/sample_traceprinter.txt \
  --cycles-per-sec 1000000000
```

Output:

```text
QNX Kernel Trace: 14 events over 4.22 ms (CPU switches={'CPU:01': 3}, INTR=1, IPI=1, IPC=2)
Dispatch Latency (THREADY->THRUNNING, n=2): min=1.79us  p50=4190.21us  p95=4190.21us  p99=4190.21us  max=4190.21us
Top Dispatch Latency Threads:
  - qpulse_ipc_bench/qp_srv_low (pid=1470485, tid=2): p50=4190.21us p99=4190.21us max=4190.21us (n=1)
  - qpulse_ipc_bench/qp_cli_high (pid=1470485, tid=1): p50=1.79us p99=1.79us max=1.79us (n=1)

Diagnosis: CRITICAL (score=60/100)
  [CRITICAL] QNX-SCHED-004 -- Microkernel Dispatch Latency Spike (THREADY -> THRUNNING)
    Evidence : Kernel trace recorded dispatch P99=4190.21 us, max=4190.21 us;
               worst thread: qpulse_ipc_bench/qp_srv_low (pid=1470485, tid=2, p99=4190.208 us).
```

Notice how setting descriptive thread names via `pthread_setname_np(pthread_self(), "qp_srv_low")` in your C code turns raw kernel PIDs into instant, actionable root-cause identification.

---

## Checkpoint Verification

- Confirm `traceprinter` reports zero parse errors on live `.kev` captures.
- Confirm `qnxpulse trace` identifies `qpulse_ipc_bench/qp_srv_low` and emits rule `QNX-SCHED-004` on the starvation fixture.

Proceed to **[Lab 05: CI Regression Gates, Live SSE Dashboard & MCP Server](05-ci-regression-mcp.md)**.
