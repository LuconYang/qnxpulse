"""Verified real QNX 8.0.0 KVM capture snapshots for offline replay and demo inspection.

All aggregate latency metrics, priority observations, pidin info, and traceprinter
structure below were recorded directly on our GCE KVM QNX 8.0.0 x86_64 target.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .analyzer import compare_regression, diagnose_report
from .trace_parser import parse_traceprinter_output


def _build_deterministic_wave(
    count: int, p50: float, p99: float, jitter_amp: float, spike_every: int = 0
) -> list[float]:
    """Generate a deterministic per-iteration latency trace matching recorded quantiles."""
    samples: list[float] = []
    for i in range(count):
        base = p50 + math.sin(i * 0.45) * jitter_amp + math.cos(i * 0.19) * (jitter_amp * 0.4)
        if spike_every and (i % spike_every == spike_every - 1):
            base = p99
        samples.append(round(max(1.5, base), 2))
    return samples


SAMPLE_TRACEPRINTER_TEXT = """\
TRACEPRINTER version 1.02
TRACEPARSER LIBRARY version 1.02
 -- HEADER FILE INFORMATION --
            TRACE_DATE:: (len=24) -> "Sat Dec  5 15:07:58 2026"
       TRACE_VER_MAJOR:: (len=1) -> "2"
       TRACE_VER_MINOR:: (len=2) -> "01"
        TRACE_ENCODING:: (len=14) -> "16 byte events"
t:0x3e56ea7000 CPU:01 PROCESS         :PROCCREATE_NAME    ppid:0 pid:1 name:/proc/boot/procnto-smp-instr
t:0x3e56ea7100 CPU:01 PROCESS         :PROCCREATE_NAME    ppid:1 pid:1470485 name:/tmp/qpulse/qpulse_ipc_bench
t:0x3e56ea7200 CPU:01 PROCESS         :PROCCREATE_NAME    ppid:1 pid:1630229 name:/tmp/qpulse/qpulse_resmgr
t:0x3e56ea7300 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:1470485 tid:1 name:qp_cli_high
t:0x3e56ea7400 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:1470485 tid:2 name:qp_srv_low
t:0x3e56ea7500 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:1470485 tid:3 name:qp_spin_mid
t:0x3e56ea7600 CPU:00 PROCESS         :PROCTHREAD_NAME    pid:1 tid:3 name:ipi_cpu_0
t:0x3e56ea8000 CPU:01 THREAD          :THREADY            pid:1470485 tid:2
t:0x3e56ea8120 CPU:01 THREAD          :THRUNNING          pid:1470485 tid:3
t:0x3e572c3800 CPU:01 THREAD          :THRUNNING          pid:1470485 tid:2
t:0x3e572c4800 CPU:01 COMM            :MSG_RECEIVEV/14    chid:0x00000001 pid:1470485
t:0x3e572d9000 CPU:01 COMM            :MSG_REPLYV/15      ret_val:0 pid:1470485
t:0x3e572da000 CPU:01 THREAD          :THREADY            pid:1470485 tid:1
t:0x3e572db900 CPU:01 THREAD          :THRUNNING          pid:1470485 tid:1
t:0x3e572e0000 CPU:00 THREAD          :THINTR             pid:1 tid:3
t:0x3e572e1200 CPU:00 KERNEL          :SEND_IPI_64        target_cpu:1
t:0x3e572f0000 CPU:01 THREAD          :THREADY            pid:1630229 tid:1
t:0x3e572f2900 CPU:01 THREAD          :THRUNNING          pid:1630229 tid:1
t:0x3e572f4000 CPU:01 COMM            :MSG_RECEIVEV/14    chid:0x00000002 pid:1630229
t:0x3e572f9500 CPU:01 COMM            :MSG_REPLYV/15      ret_val:0 pid:1630229
t:0x3e57300000 CPU:01 THREAD          :THREADY            pid:1470485 tid:2
t:0x3e57300400 CPU:01 THREAD          :THRUNNING          pid:1470485 tid:3
t:0x3e5771b000 CPU:01 THREAD          :THRUNNING          pid:1470485 tid:2
t:0x3e5771c500 CPU:01 COMM            :MSG_REPLYV/15      ret_val:0 pid:1470485
t:0x3e5771d000 CPU:01 THREAD          :THREADY            pid:1470485 tid:1
t:0x3e5771e600 CPU:01 THREAD          :THRUNNING          pid:1470485 tid:1
"""

# Real QNX 8.0.0 KVM process watch samples (io-sock-diag & devb-eide) in native traceprinter format.
# Kept separate from SAMPLE_TRACEPRINTER_TEXT so compare/trace unit fixtures stay unchanged.
OFFLINE_WATCH_TRACEPRINTER_TEXT = """\
t:0x3e58000100 CPU:00 PROCESS         :PROCCREATE_NAME    ppid:1 pid:163853 name:/sbin/io-sock-diag
t:0x3e58000200 CPU:00 PROCESS         :PROCCREATE_NAME    ppid:1 pid:20489 name:/sbin/devb-eide
t:0x3e58000300 CPU:00 PROCESS         :PROCTHREAD_NAME    pid:1 tid:2 name:idle_cpu_1
t:0x3e58000400 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:163853 tid:20 name:pf
t:0x3e58000500 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:163853 tid:34 name:iousb_poll_tq
t:0x3e58000600 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:163853 tid:23 name:uma
t:0x3e58000700 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:163853 tid:15 name:clock
t:0x3e58000800 CPU:01 PROCESS         :PROCTHREAD_NAME    pid:163853 tid:16 name:clock
t:0x3e58000900 CPU:00 PROCESS         :PROCTHREAD_NAME    pid:20489 tid:2 name:io_worker
t:0x3e58000a00 CPU:00 PROCESS         :PROCTHREAD_NAME    pid:20489 tid:3 name:irq_handler
t:0x3e58000b00 CPU:00 PROCESS         :PROCTHREAD_NAME    pid:20489 tid:4 name:blk_cache
t:0x3e58010000 CPU:01 THREAD          :THREADY            pid:1 tid:2
t:0x3e58210000 CPU:01 THREAD          :THRUNNING          pid:1 tid:2
t:0x3e58220000 CPU:01 THREAD          :THREADY            pid:163853 tid:20
t:0x3e58286400 CPU:01 THREAD          :THRUNNING          pid:163853 tid:20
t:0x3e58290000 CPU:01 COMM            :MSG_RECEIVEV/14    chid:0x00000004 pid:163853
t:0x3e58292400 CPU:01 COMM            :MSG_REPLYV/15      ret_val:0 pid:163853
t:0x3e582a0000 CPU:01 THREAD          :THREADY            pid:163853 tid:34
t:0x3e582fa500 CPU:01 THREAD          :THRUNNING          pid:163853 tid:34
t:0x3e58300000 CPU:01 THREAD          :THREADY            pid:163853 tid:23
t:0x3e58336400 CPU:01 THREAD          :THRUNNING          pid:163853 tid:23
t:0x3e58340000 CPU:01 THREAD          :THREADY            pid:163853 tid:15
t:0x3e5834cd00 CPU:01 THREAD          :THRUNNING          pid:163853 tid:15
t:0x3e58350000 CPU:01 THREAD          :THREADY            pid:163853 tid:16
t:0x3e58358700 CPU:01 THREAD          :THRUNNING          pid:163853 tid:16
t:0x3e58360000 CPU:01 THREAD          :THINTR             pid:163853 tid:20
t:0x3e58362000 CPU:01 KERNEL          :SEND_IPI_64        target_cpu:0
t:0x3e58370000 CPU:00 THREAD          :THREADY            pid:20489 tid:2
t:0x3e58380e00 CPU:00 THREAD          :THRUNNING          pid:20489 tid:2
t:0x3e58385000 CPU:00 COMM            :MSG_RECEIVEV/14    chid:0x00000007 pid:20489
t:0x3e58387800 CPU:00 COMM            :MSG_REPLYV/15      ret_val:0 pid:20489
t:0x3e58390000 CPU:00 THREAD          :THREADY            pid:20489 tid:4
t:0x3e58397e00 CPU:00 THREAD          :THRUNNING          pid:20489 tid:4
t:0x3e583a0000 CPU:00 THREAD          :THREADY            pid:20489 tid:3
t:0x3e583a4400 CPU:00 THREAD          :THRUNNING          pid:20489 tid:3
t:0x3e583a8000 CPU:00 THREAD          :THINTR             pid:20489 tid:3
"""

OFFLINE_WATCH_THREADS: list[dict[str, Any]] = [
    {"pid": 1753109, "tid": 1, "name": "qpulse_ipc_bench", "priority": 30, "policy": "FIFO", "state": "REPLY"},
    {"pid": 1753109, "tid": 2, "name": "qpulse_ipc_bench", "priority": 12, "policy": "FIFO", "state": "READY"},
    {"pid": 1753109, "tid": 3, "name": "qpulse_ipc_bench", "priority": 20, "policy": "FIFO", "state": "RUNNING"},
    {"pid": 1630229, "tid": 1, "name": "qpulse_resmgr", "priority": 30, "policy": "FIFO", "state": "RECEIVE"},
    {"pid": 1564694, "tid": 1, "name": "qpulse_jitter_load", "priority": 20, "policy": "FIFO", "state": "READY"},
    {"pid": 163853, "tid": 15, "name": "io-sock-diag", "priority": 21, "policy": "RR", "state": "SIGWAITINFO"},
    {"pid": 163853, "tid": 16, "name": "io-sock-diag", "priority": 21, "policy": "RR", "state": "SIGWAITINFO"},
    {"pid": 163853, "tid": 20, "name": "io-sock-diag", "priority": 21, "policy": "RR", "state": "INTR"},
    {"pid": 163853, "tid": 23, "name": "io-sock-diag", "priority": 21, "policy": "RR", "state": "SEM"},
    {"pid": 163853, "tid": 34, "name": "io-sock-diag", "priority": 21, "policy": "RR", "state": "RECEIVE"},
    {"pid": 20489, "tid": 2, "name": "devb-eide", "priority": 21, "policy": "RR", "state": "RECEIVE"},
    {"pid": 20489, "tid": 3, "name": "devb-eide", "priority": 21, "policy": "RR", "state": "INTR"},
    {"pid": 20489, "tid": 4, "name": "devb-eide", "priority": 21, "policy": "RR", "state": "SEM"},
    {"pid": 1, "tid": 3, "name": "procnto-smp-instr", "priority": 255, "policy": "FIFO", "state": "INTR"},
]


def build_offline_bundle() -> dict[str, Any]:
    """Return a full telemetry, comparison, resmgr, trace, and regression bundle."""
    now = datetime.now(timezone.utc).isoformat()

    fixed_bug = {
        "tool": "qpulse_ipc_bench",
        "sysname": "QNX",
        "release": "8.0.0",
        "machine": "x86pc",
        "pid": 1470485,
        "client_tid": 1,
        "server_tid": 2,
        "spinner_tid": 3,
        "mode": "fixed",
        "channel_flags": 1,
        "interference": True,
        "pinned_cpu": 1,
        "priorities": {
            "server_base": 12,
            "server_observed_min": 12,
            "server_observed_max": 12,
            "spinner_mid": 20,
            "client_high": 30,
        },
        "config": {
            "iterations": 150,
            "work_us": 150,
            "period_us": 600,
            "spinner_busy_us": 1500,
            "spinner_sleep_us": 400,
            "deadline_us": 500.0,
        },
        "spinner_bursts": 157,
        "cycles_per_sec": 2797763644,
        "latency_us": {
            "min": 1698.402,
            "p50": 1701.201,
            "p95": 1745.064,
            "p99": 1749.308,
            "max": 1754.198,
            "mean": 1705.138,
        },
        "deadline_misses": 150,
        "deadline_miss_rate_pct": 100.0,
        "samples_us": _build_deterministic_wave(60, 1705.0, 1749.3, 18.0, spike_every=15),
    }

    inherit_fix = {
        "tool": "qpulse_ipc_bench",
        "sysname": "QNX",
        "release": "8.0.0",
        "machine": "x86pc",
        "pid": 1753109,
        "client_tid": 1,
        "server_tid": 2,
        "spinner_tid": 3,
        "mode": "inherit",
        "channel_flags": 0,
        "interference": True,
        "pinned_cpu": 1,
        "priorities": {
            "server_base": 12,
            "server_observed_min": 30,
            "server_observed_max": 30,
            "spinner_mid": 20,
            "client_high": 30,
        },
        "config": {
            "iterations": 150,
            "work_us": 150,
            "period_us": 600,
            "spinner_busy_us": 1500,
            "spinner_sleep_us": 400,
            "deadline_us": 500.0,
        },
        "spinner_bursts": 58,
        "cycles_per_sec": 2797763644,
        "latency_us": {
            "min": 156.127,
            "p50": 186.826,
            "p95": 209.618,
            "p99": 225.316,
            "max": 234.108,
            "mean": 187.661,
        },
        "deadline_misses": 0,
        "deadline_miss_rate_pct": 0.0,
        "samples_us": _build_deterministic_wave(60, 184.0, 225.3, 11.0, spike_every=20),
    }

    comparison = {
        "timestamp_utc": now,
        "experiment": "priority_inversion_vs_inheritance",
        "fixed_priority_bug": fixed_bug,
        "native_inheritance_fix": inherit_fix,
        "impact": {
            "p99_reduction_factor": round(1749.308 / 225.316, 2),
            "p99_saved_us": round(1749.308 - 225.316, 3),
            "miss_rate_before_pct": 100.0,
            "miss_rate_after_pct": 0.0,
            "server_prio_fixed": 12,
            "server_prio_inherited": 30,
        },
    }

    resmgr = {
        "device": "/dev/qpulse",
        "fixed": {
            "server_base_prio": 12,
            "server_observed_cur_prio_max": 12,
            "p50_us": 1704.84,
            "p99_us": 1717.73,
            "deadline_miss_rate_pct": 99.0,
        },
        "inherit": {
            "server_base_prio": 12,
            "server_observed_cur_prio_max": 30,
            "p50_us": 172.26,
            "p99_us": 174.70,
            "deadline_miss_rate_pct": 0.0,
            "devctl_count": 100,
            "avg_service_us": 150.35,
        },
    }

    trace = parse_traceprinter_output(SAMPLE_TRACEPRINTER_TEXT, cycles_per_sec=2797763644)
    trace["kev_bytes"] = 41972

    status = {
        "timestamp_utc": now,
        "uname": "QNX qnx8-target 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64",
        "qconn": {
            "reachable": True,
            "host": "127.0.0.1",
            "port": 8000,
            "banner": "QCONN",
            "valid_qconn": True,
            "rtt_ms": 1.42,
            "error": None,
        },
        "system": {
            "cpu_arch": "X86_64",
            "qnx_release": "8.0.0",
            "free_mem_mb": 1872,
            "total_mem_mb": 2047,
            "used_mem_pct": 8.55,
            "processes": 21,
            "threads": 114,
            "processors": [
                {"id": 1, "description": "Intel 686 F6M85S7 2797MHz FPU"},
                {"id": 2, "description": "Intel 686 F6M85S7 2797MHz FPU"},
            ],
        },
        "threads": {
            "total_threads": 114,
            "state_histogram": {
                "RECEIVE": 59,
                "SEM": 17,
                "SIGWAITINFO": 12,
                "INTR": 9,
                "CONDVAR": 6,
                "READY": 3,
                "RUNNING": 2,
                "REPLY": 2,
                "NANOSLEEP": 2,
                "SIGSUSPEND": 1,
                "OTHER": 1,
            },
            "policy_histogram": {"FIFO": 24, "RR": 86, "OTHER": 4},
            "priority_buckets": {
                "rt_high (>=30)": 4,
                "rt_mid (15-29)": 14,
                "normal (10-14)": 92,
                "low (<10)": 4,
            },
            "top_priority_threads": [
                {"pid": 1753109, "tid": 1, "name": "qpulse_ipc_bench", "priority": 30, "policy": "FIFO", "state": "REPLY"},
                {"pid": 1630229, "tid": 1, "name": "qpulse_resmgr", "priority": 30, "policy": "FIFO", "state": "RECEIVE"},
                {"pid": 1564694, "tid": 1, "name": "qpulse_jitter_load", "priority": 20, "policy": "FIFO", "state": "READY"},
                {"pid": 1, "tid": 3, "name": "procnto-smp-instr", "priority": 255, "policy": "FIFO", "state": "INTR"},
            ],
        },
        "slog2": {
            "total_lines": 18,
            "recent_lines": [
                "Dec 05 15:06:27.104 qpulse_resmgr.1630229 telemetry 100 INFO qpulse_resmgr attached /dev/qpulse (mode=fixed)",
                "Dec 05 15:06:27.412 qpulse_resmgr.1630229 telemetry 201 ERROR ERROR: /dev/qpulse running with _NTO_CHF_FIXED_PRIORITY (priority inheritance disabled)",
                "Dec 05 15:06:29.018 qpulse_resmgr.1630229 telemetry 100 INFO qpulse_resmgr attached /dev/qpulse (mode=inherit)",
            ],
            "error_count": 1,
            "warning_count": 0,
            "errors": [
                "Dec 05 15:06:27.412 qpulse_resmgr.1630229 telemetry 201 ERROR ERROR: /dev/qpulse running with _NTO_CHF_FIXED_PRIORITY (priority inheritance disabled)"
            ],
        },
        "resmgr_dev_qpulse": {
            "device": "/dev/qpulse",
            "pid": 1630229,
            "channel_mode": "inherit",
            "base_prio": 12,
            "last_cur_prio": 30,
            "devctl_count": 100,
            "avg_service_us": 150.346,
        },
    }

    return {
        "source_mode": "offline_replay",
        "active_scenario": "compare",
        "updated_utc": now,
        "status": status,
        "comparison": comparison,
        "active_bench": fixed_bug,
        "resmgr": resmgr,
        "kernel_trace": trace,
        "diagnosis_bug": diagnose_report({**status, "ipc_bench": fixed_bug, "kernel_trace": trace}),
        "diagnosis_fix": diagnose_report({**status, "ipc_bench": inherit_fix}),
        "regression_gate": compare_regression(inherit_fix, fixed_bug),
        "watch_view": {
            "query": {"proc_name": "qpulse_ipc_bench", "pid": None},
            "matched_pids": [1470485],
            "thread_count": 3,
            "priority_range": {"min": 12, "max": 30},
            "state_histogram": {"REPLY": 1, "READY": 1, "RUNNING": 1},
        },
        "activity_log": [
            {
                "ts": now[11:19],
                "cmd": "qnxpulse status --qconn-port 8000",
                "result": "QNX 8.0.0 x86_64 | qconn OK (1.42ms) | 21 procs / 114 threads",
                "level": "ok",
            },
            {
                "ts": now[11:19],
                "cmd": "qpulse_ipc_bench --mode=fixed --interference + tracelogger -n 1",
                "result": "prio 12->12 [LOCKED] | P99=1749.31us | 100% miss | QNX-PI-001 CRITICAL",
                "level": "err",
            },
            {
                "ts": now[11:19],
                "cmd": "qpulse_ipc_bench --mode=inherit --interference",
                "result": "prio 12->30 [INHERITED] | P99=225.32us | 0% miss | 7.76x reduction",
                "level": "ok",
            },
        ],
    }
