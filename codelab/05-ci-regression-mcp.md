# Lab 05: CI Latency Regression Gates, Live SSE Dashboard & AI MCP Diagnostics

**Estimated Time**: 6 minutes | **Previous**: [Lab 04](04-tracelogger-deepdive.md) | **Back to**: [Codelab Index](README.md)

## Objectives

1. Enforce automated real-time latency budgets in CI using `qnxpulse diff` (exit code `0` on PASS, `1` on FAIL).
2. Inspect real-time waveforms, `.kev` timelines, and `/dev/qpulse` metrics in the built-in zero-dependency Web dashboard (`qnxpulse serve`).
3. Connect QNXPulse to AI coding assistants via its native stdio MCP Server (`qnxpulse mcp`).

---

## Step 1: Automated CI Latency Regression Gate (`qnxpulse diff`)

Real-time regressions often sneak in silently when someone adds a channel flag, changes a thread priority, or introduces a blocking call. Lock a known-good baseline (`qnx8_inherit_baseline.json`) in your repository and fail CI whenever P99 regresses beyond your tolerance or any real-time deadline is missed:

```bash
# Fails with exit code 1 when fixed-priority inversion regresses P99 by +676%
PYTHONPATH=host python3 -m qnxpulse diff \
  tests/fixtures/qnx8_inherit_baseline.json \
  tests/fixtures/qnx8_fixed_inversion.json \
  --p99-threshold 20 \
  --max-miss-rate 0
echo "CI exit code: $?"
```

Output:

```text
=== QNXPulse CI Regression Gate: FAIL ===
  [PASS][INFO] ipc_latency_p50_us         base=   186.83  cur=  1701.20  delta=+810.58%  (informational)
  [PASS][INFO] ipc_latency_p95_us         base=   209.62  cur=  1745.06  delta=+732.50%  (informational)
  [FAIL][GATE] ipc_latency_p99_us         base=   225.32  cur=  1749.31  delta=+676.38%  (<= +20.0%)
  [PASS][INFO] ipc_latency_max_us         base=   234.11  cur=  1754.20  delta=+649.31%  (informational)
  [FAIL][GATE] deadline_miss_rate_pct     base=     0.00  cur=   100.00  delta=+100.00%  (<= 0.00%)
CI exit code: 1
```

### Example GitHub Actions Step (with Job Summary & JUnit XML)

```yaml
- name: QNX 8.0 Real-Time Latency Gate
  run: |
    PYTHONPATH=host python3 -m qnxpulse diff \
      baselines/qnx8_ipc_baseline.json \
      artifacts/current_run.json \
      --p99-threshold 20 --max-miss-rate 0 \
      --markdown-out "$GITHUB_STEP_SUMMARY" \
      --junit-out artifacts/qnxpulse-junit.xml
```

---

## Step 2: Launch the Built-In Real-Time Web Dashboard (`qnxpulse serve`)

QNXPulse ships a zero-dependency threaded HTTP + Server-Sent Events (SSE) oscilloscope UI:

```bash
# Live mode (connected to running QNX 8.0 QEMU target):
PYTHONPATH=host python3 -m qnxpulse serve --host 127.0.0.1 --ssh-port 2222 --port 8765

# Or offline replay mode (works anywhere using verified QNX 8.0 captures):
PYTHONPATH=host python3 -m qnxpulse serve --offline --port 8765
```

*Tip for remote cloud VMs*: forward the dashboard safely over SSH without opening public firewall ports:

```bash
ssh -L 8765:127.0.0.1:8765 user@your-gce-vm
```

Open `http://127.0.0.1:8765` and click **Fixed-Prio Bug** -> **Native Inherit** -> **Compare Inversion vs Inherit** (or **Watch io-sock-diag** / **Import Trace/JSON** / **Export JSON**) to inspect waveforms, `.kev` thread dispatch hotspots, CI Regression Gate verdicts (`FAIL -> PASS`), and deterministic root-cause scores (`0/100 CRITICAL -> 100/100 HEALTHY`).

---

## Step 3: Connect AI Coding Assistants via Native MCP Server (`qnxpulse mcp`)

QNXPulse includes a zero-dependency **Model Context Protocol (MCP)** stdio JSON-RPC 2.0 server exposing 6 tools:

- `qnx_target_status`
- `qnx_run_priority_inversion_demo`
- `qnx_capture_kernel_trace`
- `qnx_watch_process`
- `qnx_diagnose_report`
- `qnx_ci_regression_diff`

Test it directly from your terminal:

```bash
printf '%s\n%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | PYTHONPATH=host python3 -m qnxpulse mcp --offline
```

Register in your MCP client configuration (Claude Desktop, Cursor, etc.):

```json
{
  "mcpServers": {
    "qnxpulse": {
      "command": "python3",
      "args": ["-m", "qnxpulse", "mcp"],
      "env": {
        "PYTHONPATH": "/absolute/path/to/qnxpulse/host"
      }
    }
  }
}
```

Once connected, ask your AI assistant: *"Run a priority inversion comparison on my QNX 8.0 target and explain which C channel flag caused the deadline misses."* -- it calls real QNXPulse tools instead of guessing.

---

## Final Checkpoint

Run the full automated verification script:

```bash
./scripts/run_e2e_regression.sh --offline
# Or on your Linux KVM + QNX SDP 8.0 host:
./scripts/run_e2e_regression.sh --live
```

Congratulations! You have built, benchmarked, traced, regression-gated, and AI-enabled a complete real-time QNX 8.0 microkernel diagnostic workflow.
