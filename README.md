# QNXPulse

**Real-Time Microkernel Telemetry, Instrumented Kernel Trace Profiler & CI Latency Regression Host Tool for QNX 8.0**

> Built for **QNX Global Hackathon 2026** -- *Developer Tooling & Host Tools*, *Best use of QNX-specific Technologies*, and *Best Codelab / Tutorial*.

![QNXPulse Live QNX 8.0 Dashboard -- Priority Inversion vs Native Inheritance](docs/dashboard-live-compare.png)
*Captured live on KVM-accelerated QNX OS 8.0.0 (`procnto-smp-instr` + `qconn :8000`): fixed-priority inversion (`1,949 us` P99, `100%` deadline misses) vs QNX 8.0 native priority inheritance (`233 us` P99, `0%` misses -- **8.35x faster**), with concurrent `.kev` kernel trace dispatch profiling and deterministic C fix recommendations.*

| Environment | Verified Specification |
| :--- | :--- |
| **QNX Version** | QNX SDP 8.0 / QNX OS `8.0.0` (`procnto-smp-instr`) |
| **Target Platforms** | QEMU `x86_64` (KVM hardware-accelerated) + `aarch64le` cross-compile verified |
| **Toolchain** | `qcc` (GCC 12.2.0 `gcc_ntox86_64`, `gcc_ntoaarch64le`), `mkqnximage`, `tracelogger`, `traceprinter`, `pidin`, `qconn`, `slog2info` |
| **Host Requirements** | Python 3.9+ (**zero third-party pip/npm dependencies**) |
| **Demo Video** | [Watch 2:33 Live QNX 8.0 Demo (YouTube)](https://youtu.be/_PvuUTCcfGw) |
| **License** | [Apache-2.0](LICENSE) |

---

## Why QNXPulse

Real-time QNX 8.0 systems (automotive ECUs, robotics, industrial controllers) rely on microkernel message passing (`MsgSend` / `MsgReceive` / `MsgReply`) and resource managers. A single misconfigured channel flag (`_NTO_CHF_FIXED_PRIORITY`) or competing mid-priority thread can trigger **unbounded priority inversion**, multiplying P99 latency by **8x--10x** and causing 100% real-time deadline violations.

Traditional GUI profilers are powerful for manual post-mortems, but hard to automate in headless CI pipelines or remote QEMU workflows. **QNXPulse** bridges that gap with:

1. **Native QNX 8.0 C11 Probes & Resource Manager (`target/`)** -- exercises 6 QNX-specific kernel subsystems (`ChannelCreate`/`MsgSend`/`MsgReply`, `_NTO_CHF_FIXED_PRIORITY` vs native priority inheritance, `/dev/qpulse` Resource Manager with custom `devctl`, `slog2_register`/`slog2c` native system logging, `ThreadCtl(_NTO_TCTL_RUNMASK)` RT core pinning, and 64-bit `ClockCycles()` timing).
2. **Zero-Instrumentation Profiling & Instrumented Kernel Trace (`procnto-smp-instr`)** -- attach to **any arbitrary running QNX 8.0 process** via `qnxpulse watch --proc <name>` (e.g. `io-sock-diag`, `devb-eide`, or your own service) or capture concurrent crime-scene `.kev` traces (`--with-trace`) via `tracelogger` + host `traceprinter` to compute per-thread **`THREADY -> THRUNNING` dispatch latency** (excluding prio-0 `idle_cpu_*` noise).
3. **Deterministic Root-Cause Engine & CI Gate (`qnxpulse diff`)** -- zero external API keys required; flags `QNX-PI-001` priority inversion, `QNX-DL-002` deadline misses, `QNX-SCHED-004` dispatch starvation, and `QNX-LOG-006` `slogger2` alerts with C fix snippets, non-zero CI exit codes, native **GitHub Actions Markdown Job Summary** (`--markdown-out`), and **JUnit XML** (`--junit-out`) reports (validated in `.github/workflows/ci.yml`).
4. **Real-Time Web Oscilloscope & Offline Artifact Workbench (`qnxpulse serve`)** -- zero-dependency HTTP + SSE diagnostic dashboard with live QNX 8.0 control, verified offline replay (including `Watch io-sock-diag` / `devb-eide`), local JSON/`traceprinter` file import, and one-click JSON report export.
5. **Native stdio MCP Server (`qnxpulse mcp`)** -- exposes 6 QNX 8.0 diagnostic tools over JSON-RPC 2.0 to Claude, Gemini, Cursor, or any MCP-compatible AI agent.

---

## Architecture

```mermaid
flowchart LR
  subgraph Target["QNX 8.0 Target (QEMU KVM x86_64 / Hardware)"]
    K["procnto-smp-instr<br/>Microkernel + ClockCycles"]
    B["qpulse_ipc_bench<br/>MsgSend/MsgReply + Priority Inheritance"]
    R["qpulse_resmgr<br/>/dev/qpulse + DCMD_QPULSE_PING"]
    J["qpulse_jitter_load<br/>Mid-Prio SCHED_FIFO Interference"]
    T["tracelogger (.kev) + pidin + slog2info + qconn"]
    B --> K
    R --> K
    J --> K
    K --> T
  end

  subgraph Host["QNXPulse Host Tool (Pure Python 3.9+ Stdlib)"]
    C["target_conn.py<br/>SSH + SCP + qconn :8000"]
    TP["trace_parser.py<br/>traceprinter -> THREADY->THRUNNING"]
    AN["analyzer.py<br/>6 Deterministic Rules + CI Diff Gate"]
    CLI["CLI: status / collect / bench / trace / watch / diff"]
    WEB["web_server.py<br/>HTTP + SSE Dashboard (:8765)"]
    MCP["mcp_server.py<br/>stdio JSON-RPC 2.0 MCP Server"]
    C --> TP --> AN
    AN --> CLI
    AN --> WEB
    AN --> MCP
  end

  T <-->|"SSH :2222 / qconn :8000"| C
```

---

## Verified Live QNX 8.0.0 Benchmark Results

Captured directly on KVM-accelerated **QNX OS `8.0.0` (`x86_64`, 2 vCPU @ 2.797 GHz, isolated RT core `CPU 1`)** with `work_us = 150 us` and a `500 us` real-time deadline:

| Scenario | Server Base -> Effective Priority | P50 Latency | P99 Latency | 500 us Deadline Misses |
| :--- | :--- | :---: | :---: | :---: |
| **Pure Microkernel Baseline** (`work_us = 0`, 1,000x) | `12 -> 30` (native) | `1.65 us` | `2.05 us` | `0.00%` |
| **Fixed-Priority Inversion Bug** (`_NTO_CHF_FIXED_PRIORITY` + prio 20 spinner) | **`12 -> 12` (locked)** | `1,701.20 us` | **`1,749.31 us`** | **`100.00%`** (150/150) |
| **QNX 8.0 Native Priority Inheritance Fix** (same prio 20 spinner) | **`12 -> 30` (boosted)** | `169.70--186.83 us` | **`172.60--225.32 us`** | **`0.00%`** (0/150) |
| **`/dev/qpulse` Resource Manager (`devctl`)** -- Fixed + external jitter | **`12 -> 12` (locked)** | `1,704.84 us` | **`1,717.73 us`** | **`99.00%`** (99/100) |
| **`/dev/qpulse` Resource Manager (`devctl`)** -- Native Inherit + external jitter | **`12 -> 30` (boosted)** | `172.26 us` | **`174.70 us`** | **`0.00%`** (0/100) |

- **Kernel trace verified**: `tracelogger -n 1` captured `41,972` bytes (`.kev`), parsed with `0` errors via `traceprinter -n -v` into `1,780` microkernel events (`PROCCREATE_NAME`, `PROCTHREAD_NAME`, `THREADY`, `THRUNNING`, `THINTR`, `SEND_IPI_64`, `MSG_RECEIVEV`, `MSG_REPLYV`).
- **Dual-arch cross-compilation verified**: all 3 C11 target binaries compile cleanly with `-std=c11 -O2 -Wall -Wextra -Werror` for both `gcc_ntox86_64` and `gcc_ntoaarch64le`.

### Live QNX 8.0 Dashboard Captures

| Native Priority Inheritance Verified (`HEALTHY 100/100`, `CI PASS`) | Zero-Instrumentation `Watch io-sock-diag` + `/dev/qpulse` & `slog2info` |
| :---: | :---: |
| ![QNXPulse Native Priority Inheritance Healthy](docs/dashboard-live-healthy.png) | ![QNXPulse Zero-Instrumentation Watch io-sock-diag](docs/dashboard-live-watch.png) |
| Server priority floats `12 -> 30` inside the QNX 8.0 microkernel (`0%` misses, CI Gate flips to `PASS`). | Profiles 40 live `io-sock-diag` threads from `.kev` traces (filtering prio-0 `idle_cpu_*` noise) alongside `/dev/qpulse` (`1,769.2 -> 195.83 us`, **9.03x**) and `slog2info`. |

---

## 30-Second Offline Quickstart (No QNX SDP Required)

Verify all unit tests, CI regression gating, `.kev` trace parsing, the Web dashboard, and the MCP Server on macOS/Linux/WSL immediately using captured QNX 8.0 fixtures:

```bash
# 1. Run full offline E2E suite (25 unit/integration tests + CLI diff + trace + watch + MCP roundtrip)
./scripts/run_e2e_regression.sh --offline

# 2. Zero-instrumentation process profiling (offline trace filter demo)
PYTHONPATH=host python3 -m qnxpulse watch --proc qpulse_ipc_bench \
  --trace-file tests/fixtures/sample_traceprinter.txt --cycles-per-sec 1000000000

# 3. Launch the real-time diagnostic dashboard in verified QNX 8.0 replay mode
PYTHONPATH=host python3 -m qnxpulse serve --offline --port 8765
# Open http://127.0.0.1:8765 and toggle "Compare Inversion vs Inherit" vs "Native Inherit"
```

---

## Full Live QNX 8.0 Reproduction (Linux x86_64 Host + KVM)

```bash
# 1. Source QNX SDP 8.0 environment
source ~/qnx800/qnxsdp-env.sh

# 2. Build all target binaries for both x86_64 and aarch64le (zero warnings)
make target-all

# 3. Build & boot headless KVM-accelerated QNX 8.0 x86_64 QEMU target (SSH :2222, qconn :8000)
./scripts/setup_qemu_target.sh start

# 4. Run full live E2E deployment, benchmarks, .kev trace, and CI regression gate
./scripts/run_e2e_regression.sh --live

# 5. Profile any arbitrary third-party QNX 8.0 process without modifying its source code
PYTHONPATH=host python3 -m qnxpulse watch --proc io-sock-diag

# 6. Launch live SSE dashboard connected to the running QNX 8.0 QEMU target
PYTHONPATH=host python3 -m qnxpulse serve --host 127.0.0.1 --ssh-port 2222 --qconn-port 8000
```

---

## AI Agent MCP Integration

Add QNXPulse as a zero-dependency stdio MCP Server to Claude Desktop, Cursor, or any MCP client:

```json
{
  "mcpServers": {
    "qnxpulse": {
      "command": "python3",
      "args": ["-m", "qnxpulse", "mcp"],
      "env": {
        "PYTHONPATH": "/path/to/qnxpulse/host"
      }
    }
  }
}
```

Pass `"--offline"` in `"args"` to test all 6 MCP tools (`qnx_target_status`, `qnx_run_priority_inversion_demo`, `qnx_capture_kernel_trace`, `qnx_watch_process`, `qnx_diagnose_report`, `qnx_ci_regression_diff`) without a live target.

---

## Hands-On Codelab (35 Minutes)

Follow our 5-part engineering workshop in [`codelab/`](codelab/README.md):

1. [01 -- Headless KVM QNX 8.0 QEMU Setup (Zero Hardware Required)](codelab/01-qemu-qnx8-setup.md)
2. [02 -- Microkernel IPC & Nanosecond ClockCycles Benchmarking](codelab/02-microkernel-ipc.md)
3. [03 -- Reproducing & Fixing Priority Inversion on Channels and `/dev/qpulse`](codelab/03-priority-inversion.md)
4. [04 -- Quantifying `THREADY -> THRUNNING` Dispatch Latency with `tracelogger`](codelab/04-tracelogger-deepdive.md)
5. [05 -- Automating CI Latency Regression Gates & AI MCP Diagnostics](codelab/05-ci-regression-mcp.md)

---

## Repository Structure

```text
qnxpulse/
├── LICENSE                      # Apache-2.0
├── Makefile                     # Top-level build & test shortcuts
├── target/                      # QNX 8.0 C11 target probes & resource manager (qcc)
│   ├── Makefile                 # x86_64 + aarch64le dual-arch build
│   └── src/
│       ├── qpulse_ipc_bench.c   # ChannelCreate/MsgSend/MsgReply + priority inversion lab
│       ├── qpulse_resmgr.c      # Native /dev/qpulse Resource Manager + devctl bench
│       └── qpulse_jitter_load.c # Controlled SCHED_FIFO interference generator
├── host/                        # Pure Python 3.9+ Host Tool (zero external deps)
│   ├── pyproject.toml
│   └── qnxpulse/
│       ├── cli.py               # status / collect / bench / trace / watch / diff / serve / mcp
│       ├── target_conn.py       # SSH / SCP / qconn :8000 transport
│       ├── collectors.py        # pidin / slog2info / bench / resmgr / tracelogger
│       ├── trace_parser.py      # traceprinter -> THREADY->THRUNNING dispatch latency
│       ├── analyzer.py          # 6 deterministic QNX rules + CI diff gate
│       ├── mcp_server.py        # stdio JSON-RPC 2.0 MCP Server
│       ├── web_server.py        # Threaded HTTP + SSE server
│       └── web/                 # Editorial-minimalist SVG oscilloscope dashboard
├── .github/workflows/ci.yml     # Ubuntu + macOS x Python 3.11/3.12 CI gate
├── docs/                        # Verified live QNX 8.0.0 dashboard screenshots
├── scripts/                     # setup_qemu_target.sh & run_e2e_regression.sh
├── tests/                       # 25 unit & integration tests + verified QNX 8.0 fixtures
└── codelab/                     # 5-part hands-on QNX 8.0 real-time diagnostics tutorial
```
