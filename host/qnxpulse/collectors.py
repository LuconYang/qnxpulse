"""Real-time QNX 8.0 telemetry collectors and experiment orchestrators."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .target_conn import TargetConnection, TargetConnectionError
from .trace_parser import parse_traceprinter_output

PIDIN_CPU_RE = re.compile(
    r"CPU:(?P<cpu>\S+)\s+Release:(?P<release>\S+)\s+FreeMem:(?P<free_mb>\d+)MB/(?P<total_mb>\d+)MB"
)
PIDIN_PROC_RE = re.compile(r"Processes:\s*(?P<procs>\d+),\s*Threads:\s*(?P<threads>\d+)")
PIDIN_PROCESSOR_RE = re.compile(r"Processor(?P<idx>\d+):\s*(?P<desc>.+)")


def parse_pidin_info(raw: str) -> dict[str, Any]:
    """Parse output of QNX `pidin info` into structured metrics."""
    info: dict[str, Any] = {
        "cpu_arch": "",
        "qnx_release": "",
        "free_mem_mb": 0,
        "total_mem_mb": 0,
        "used_mem_pct": 0.0,
        "processes": 0,
        "threads": 0,
        "processors": [],
        "raw_lines": [ln.rstrip() for ln in raw.splitlines() if ln.strip()],
    }
    for line in info["raw_lines"]:
        cm = PIDIN_CPU_RE.search(line)
        if cm:
            info["cpu_arch"] = cm.group("cpu")
            info["qnx_release"] = cm.group("release")
            free_mb = int(cm.group("free_mb"))
            total_mb = int(cm.group("total_mb"))
            info["free_mem_mb"] = free_mb
            info["total_mem_mb"] = total_mb
            if total_mb > 0:
                info["used_mem_pct"] = round(((total_mb - free_mb) / total_mb) * 100.0, 2)
        pm = PIDIN_PROC_RE.search(line)
        if pm:
            info["processes"] = int(pm.group("procs"))
            info["threads"] = int(pm.group("threads"))
        prm = PIDIN_PROCESSOR_RE.search(line)
        if prm:
            info["processors"].append(
                {"id": int(prm.group("idx")), "description": prm.group("desc").strip()}
            )
    return info


PRIO_POLICY_MAP = {"f": "FIFO", "r": "RR", "s": "SPORADIC", "o": "OTHER"}
PRIO_RE = re.compile(r"^(\d+)([a-zA-Z]?)$")


def parse_pidin_threads(raw: str) -> dict[str, Any]:
    """Parse `pidin -F '%a|%b|%N|%p|%J'` (QNX 8.0 native format) into thread rows & histograms."""
    threads: list[dict[str, Any]] = []
    state_counts: Counter[str] = Counter()
    policy_counts: Counter[str] = Counter()
    prio_buckets: Counter[str] = Counter()

    last_pid = 0
    last_name = ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        if idx == 0 and ("pid" in line.lower() or "tid" in line.lower()):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5:
            continue

        if len(parts) >= 6:
            pid_s, tid_s, name, prio_s, policy, state = parts[:6]
        else:
            pid_s, tid_s, name, prio_s, state = parts[:5]
            policy = ""

        if pid_s.isdigit():
            last_pid = int(pid_s)
            if name:
                last_name = name
        elif not last_pid:
            continue

        if not tid_s.isdigit():
            continue

        pm = PRIO_RE.match(prio_s)
        prio_val = int(pm.group(1)) if pm else 0
        if not policy and pm and pm.group(2):
            policy = PRIO_POLICY_MAP.get(pm.group(2).lower(), pm.group(2).upper())

        eff_name = name or last_name or f"pid:{last_pid}"
        row = {
            "pid": last_pid,
            "tid": int(tid_s),
            "name": os.path.basename(eff_name),
            "priority": prio_val,
            "policy": policy or "OTHER",
            "state": state or "UNKNOWN",
        }
        threads.append(row)
        state_counts[row["state"]] += 1
        policy_counts[row["policy"]] += 1
        if prio_val >= 30:
            prio_buckets["rt_high (>=30)"] += 1
        elif prio_val >= 15:
            prio_buckets["rt_mid (15-29)"] += 1
        elif prio_val >= 10:
            prio_buckets["normal (10-14)"] += 1
        else:
            prio_buckets["low (<10)"] += 1

    top_rt = sorted(threads, key=lambda t: t["priority"], reverse=True)[:12]
    return {
        "total_threads": len(threads),
        "state_histogram": dict(state_counts),
        "policy_histogram": dict(policy_counts),
        "priority_buckets": dict(prio_buckets),
        "top_priority_threads": top_rt,
        "threads": threads,
    }


def filter_threads_for_process(
    parsed_threads: dict[str, Any],
    proc_name: str | None = None,
    pid: int | None = None,
) -> dict[str, Any]:
    """Filter parsed `pidin` thread rows for an arbitrary third-party QNX process."""
    all_rows = parsed_threads.get("threads", [])
    needle = proc_name.lower() if proc_name else None
    matched = [
        row
        for row in all_rows
        if (pid is not None and row["pid"] == pid)
        or (needle is not None and needle in row["name"].lower())
    ]
    pids = sorted({row["pid"] for row in matched})
    states = Counter(row["state"] for row in matched)
    policies = Counter(row["policy"] for row in matched)
    prios = [row["priority"] for row in matched]
    return {
        "query": {"proc_name": proc_name, "pid": pid},
        "matched_pids": pids,
        "process_names": sorted({row["name"] for row in matched}),
        "thread_count": len(matched),
        "priority_range": {"min": min(prios), "max": max(prios)} if prios else {"min": 0, "max": 0},
        "state_histogram": dict(states),
        "policy_histogram": dict(policies),
        "threads": matched,
    }


def parse_slog2info(raw: str, limit: int = 20) -> dict[str, Any]:
    """Parse recent lines from QNX `slog2info` and flag warnings/errors."""
    lines = [ln.rstrip() for ln in raw.splitlines() if ln.strip()]
    tail = lines[-limit:]
    errors = [ln for ln in tail if re.search(r"\b(ERROR|CRIT|CRITICAL|FATAL|FAIL)\b", ln, re.I)]
    warnings = [ln for ln in tail if re.search(r"\b(WARN|WARNING)\b", ln, re.I)]
    return {
        "total_lines": len(lines),
        "recent_lines": tail,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors[:10],
    }


def collect_system_status(conn: TargetConnection) -> dict[str, Any]:
    """Collect QNX target health via qconn + pidin + slog2info + optional /dev/qpulse."""
    qconn = conn.probe_qconn()
    uname = conn.run_ssh("uname -a").strip()
    pidin_info_raw = conn.run_ssh("pidin info")
    pidin_threads_raw = conn.run_ssh("pidin -F '%a|%b|%N|%p|%J'")
    try:
        slog_raw = conn.run_ssh("slog2info 2>/dev/null | tail -n 30 || true")
    except TargetConnectionError:
        slog_raw = ""

    resmgr_state = None
    try:
        rm_raw = conn.run_ssh("cat /dev/qpulse 2>/dev/null || true").strip()
        if rm_raw.startswith("{"):
            resmgr_state = json.loads(rm_raw)
    except (TargetConnectionError, json.JSONDecodeError):
        resmgr_state = None

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "uname": uname,
        "qconn": qconn,
        "system": parse_pidin_info(pidin_info_raw),
        "threads": parse_pidin_threads(pidin_threads_raw),
        "slog2": parse_slog2info(slog_raw),
        "resmgr_dev_qpulse": resmgr_state,
    }


def run_ipc_bench(
    conn: TargetConnection,
    mode: str = "inherit",
    iterations: int = 150,
    work_us: int = 150,
    period_us: int = 600,
    interference: bool = False,
    spinner_busy_us: int = 1500,
    spinner_sleep_us: int = 400,
    cpu: int = 1,
    deadline_us: float = 500.0,
    raw_samples: bool = False,
) -> dict[str, Any]:
    """Execute QNX 8.0 native `qpulse_ipc_bench` on the target and parse its JSON output."""
    bin_path = f"{conn.config.remote_bin_dir}/qpulse_ipc_bench"
    args = [
        bin_path,
        f"--mode={mode}",
        f"--iterations={iterations}",
        f"--work-us={work_us}",
        f"--period-us={period_us}",
        f"--spinner-busy-us={spinner_busy_us}",
        f"--spinner-sleep-us={spinner_sleep_us}",
        f"--cpu={cpu}",
        f"--deadline-us={deadline_us}",
    ]
    if interference:
        args.append("--interference")
    if raw_samples:
        args.append("--raw-samples")

    raw = conn.run_ssh(" ".join(args), timeout=max(30, conn.config.timeout_sec)).strip()
    json_line = [ln for ln in raw.splitlines() if ln.strip().startswith("{")][-1]
    return json.loads(json_line)


def run_priority_inversion_comparison(
    conn: TargetConnection,
    iterations: int = 150,
    work_us: int = 150,
    period_us: int = 600,
    deadline_us: float = 500.0,
    cpu: int = 1,
    raw_samples: bool = True,
    with_trace: bool = False,
) -> dict[str, Any]:
    """Run paired fixed-priority vs native-inheritance benchmarks under identical interference."""
    crime_trace = None
    if with_trace:
        paired = run_ipc_bench_with_trace(
            conn,
            mode="fixed",
            iterations=iterations,
            work_us=work_us,
            period_us=period_us,
            interference=True,
            cpu=cpu,
            deadline_us=deadline_us,
            raw_samples=raw_samples,
        )
        fixed_res = paired["ipc_bench"]
        crime_trace = paired["kernel_trace"]
    else:
        fixed_res = run_ipc_bench(
            conn,
            mode="fixed",
            iterations=iterations,
            work_us=work_us,
            period_us=period_us,
            interference=True,
            cpu=cpu,
            deadline_us=deadline_us,
            raw_samples=raw_samples,
        )
    inherit_res = run_ipc_bench(
        conn,
        mode="inherit",
        iterations=iterations,
        work_us=work_us,
        period_us=period_us,
        interference=True,
        cpu=cpu,
        deadline_us=deadline_us,
        raw_samples=raw_samples,
    )
    p99_fixed = fixed_res["latency_us"]["p99"]
    p99_inherit = inherit_res["latency_us"]["p99"]
    speedup = round(p99_fixed / p99_inherit, 2) if p99_inherit > 0 else 0.0
    out: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "experiment": "priority_inversion_vs_inheritance",
        "fixed_priority_bug": fixed_res,
        "native_inheritance_fix": inherit_res,
        "impact": {
            "p99_reduction_factor": speedup,
            "p99_saved_us": round(p99_fixed - p99_inherit, 3),
            "miss_rate_before_pct": fixed_res["deadline_miss_rate_pct"],
            "miss_rate_after_pct": inherit_res["deadline_miss_rate_pct"],
            "server_prio_fixed": fixed_res["priorities"]["server_observed_max"],
            "server_prio_inherited": inherit_res["priorities"]["server_observed_max"],
        },
    }
    if crime_trace is not None:
        out["kernel_trace"] = crime_trace
    return out


def run_ipc_bench_with_trace(
    conn: TargetConnection,
    mode: str = "fixed",
    iterations: int = 150,
    work_us: int = 150,
    period_us: int = 600,
    interference: bool = True,
    cpu: int = 1,
    deadline_us: float = 500.0,
    raw_samples: bool = True,
    buffers: int = 1,
    traceprinter_bin: str = "traceprinter",
) -> dict[str, Any]:
    """Run qpulse_ipc_bench concurrently with tracelogger to capture the exact .kev crime scene."""
    bin_path = f"{conn.config.remote_bin_dir}/qpulse_ipc_bench"
    args = [
        bin_path,
        f"--mode={mode}",
        f"--iterations={iterations}",
        f"--work-us={work_us}",
        f"--period-us={period_us}",
        f"--cpu={cpu}",
        f"--deadline-us={deadline_us}",
    ]
    if interference:
        args.append("--interference")
    if raw_samples:
        args.append("--raw-samples")

    remote_kev = "/tmp/qpulse_crime.kev"
    remote_json = "/tmp/qpulse_bench_out.json"
    script = (
        f"rm -f {remote_kev} {remote_json}\n"
        f"{' '.join(args)} > {remote_json} &\n"
        "BENCH_PID=$!\n"
        "sleep 0.06\n"
        f"tracelogger -n {buffers} -f {remote_kev} >/dev/null 2>&1 || true\n"
        "wait $BENCH_PID\n"
        f"cat {remote_json}\n"
    )
    raw = conn.run_ssh(script, timeout=max(45, conn.config.timeout_sec)).strip()
    json_lines = [ln for ln in raw.splitlines() if ln.strip().startswith("{")]
    if not json_lines:
        raise TargetConnectionError(f"Missing JSON from concurrent bench+trace run:\n{raw}")
    bench_res = json.loads(json_lines[-1])

    with tempfile.NamedTemporaryFile(prefix="qnxpulse_crime_", suffix=".kev", delete=False) as tf:
        local_kev = tf.name
    try:
        conn.scp_from(remote_kev, local_kev, timeout=30)
        kev_bytes = os.path.getsize(local_kev)
        proc = subprocess.run(
            [traceprinter_bin, "-f", local_kev, "-n", "-v"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            raise TargetConnectionError(
                f"Host `{traceprinter_bin}` failed (rc={proc.returncode}): {proc.stderr.strip()}"
            )
        parsed = parse_traceprinter_output(
            proc.stdout,
            cycles_per_sec=bench_res.get("cycles_per_sec"),
            filter_pids={int(bench_res["pid"])} if bench_res.get("pid") else None,
        )
        parsed["kev_bytes"] = kev_bytes
        return {"ipc_bench": bench_res, "kernel_trace": parsed}
    finally:
        if os.path.exists(local_kev):
            os.remove(local_kev)


def watch_process(
    conn: TargetConnection,
    proc_name: str | None = None,
    pid: int | None = None,
    capture_trace: bool = True,
    buffers: int = 1,
    traceprinter_bin: str = "traceprinter",
) -> dict[str, Any]:
    """Zero-instrumentation live diagnostic view of any arbitrary running QNX 8.0 process."""
    if not proc_name and pid is None:
        raise ValueError("Specify either proc_name or pid to watch.")

    status = collect_system_status(conn)
    proc_view = filter_threads_for_process(status["threads"], proc_name=proc_name, pid=pid)
    result: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "uname": status["uname"],
        "system": status["system"],
        "process": proc_view,
        "slog2": status["slog2"],
    }
    if capture_trace and proc_view["matched_pids"]:
        trace = capture_and_parse_trace(
            conn,
            buffers=buffers,
            traceprinter_bin=traceprinter_bin,
            filter_pids=set(proc_view["matched_pids"]),
            filter_proc_substr=proc_name,
        )
        result["kernel_trace"] = trace
    return result


def run_resmgr_experiment(
    conn: TargetConnection,
    fixed_priority: bool = False,
    interference: bool = True,
    iterations: int = 100,
    work_us: int = 150,
    period_us: int = 600,
    cpu: int = 1,
    deadline_us: float = 500.0,
) -> dict[str, Any]:
    """Launch /dev/qpulse resource manager + optional external jitter and benchmark devctl."""
    bin_dir = conn.config.remote_bin_dir
    rm_flag = "--fixed-priority" if fixed_priority else ""
    jit_block = (
        f"{bin_dir}/qpulse_jitter_load --cpu={cpu} --prio=20 "
        f"--busy-us=1500 --sleep-us=400 --duration-sec=6 >/dev/null 2>&1 &\n"
        "JIT_PID=$!\nsleep 0.1\n"
        if interference
        else "JIT_PID=''\n"
    )
    script = (
        "slay -f qpulse_resmgr qpulse_jitter_load 2>/dev/null || true\n"
        f"{bin_dir}/qpulse_resmgr {rm_flag} --work-us={work_us} --cpu={cpu} --prio=12 >/dev/null 2>&1 &\n"
        "RM_PID=$!\n"
        "trap 'kill -TERM $JIT_PID $RM_PID 2>/dev/null || true; wait $JIT_PID $RM_PID 2>/dev/null || true' EXIT\n"
        "sleep 0.25\n"
        f"{jit_block}"
        f"BENCH_JSON=$({bin_dir}/qpulse_resmgr --client-bench={iterations} "
        f"--work-us={work_us} --period-us={period_us} --cpu={cpu} --prio=30 --deadline-us={deadline_us})\n"
        "DEV_JSON=$(cat /dev/qpulse)\n"
        "echo \"$BENCH_JSON\"\n"
        "echo \"$DEV_JSON\"\n"
    )
    raw = conn.run_ssh(script, timeout=45).strip()
    json_lines = [ln.strip() for ln in raw.splitlines() if ln.strip().startswith("{")]
    if len(json_lines) < 2:
        raise TargetConnectionError(f"Unexpected resmgr experiment output:\n{raw}")
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "fixed" if fixed_priority else "inherit",
        "interference": interference,
        "client_bench": json.loads(json_lines[0]),
        "resmgr_snapshot": json.loads(json_lines[1]),
    }


def capture_and_parse_trace(
    conn: TargetConnection,
    buffers: int = 1,
    cycles_per_sec: int | None = None,
    traceprinter_bin: str = "traceprinter",
    filter_pids: set[int] | None = None,
    filter_proc_substr: str | None = None,
) -> dict[str, Any]:
    """Capture a live QNX 8.0 .kev trace via tracelogger and parse with host traceprinter."""
    remote_kev = "/tmp/qpulse_live.kev"
    conn.run_ssh(f"rm -f {remote_kev} && tracelogger -n {buffers} -f {remote_kev}", timeout=30)

    with tempfile.NamedTemporaryFile(prefix="qnxpulse_", suffix=".kev", delete=False) as tf:
        local_kev = tf.name

    try:
        conn.scp_from(remote_kev, local_kev, timeout=30)
        kev_bytes = os.path.getsize(local_kev)
        proc = subprocess.run(
            [traceprinter_bin, "-f", local_kev, "-n", "-v"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            raise TargetConnectionError(
                f"Host `{traceprinter_bin}` failed (rc={proc.returncode}): {proc.stderr.strip()}"
            )
        parsed = parse_traceprinter_output(
            proc.stdout,
            cycles_per_sec=cycles_per_sec,
            filter_pids=filter_pids,
            filter_proc_substr=filter_proc_substr,
        )
        parsed["kev_bytes"] = kev_bytes
        return parsed
    finally:
        if os.path.exists(local_kev):
            os.remove(local_kev)
