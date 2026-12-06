"""Parser for QNX 8.0 `traceprinter -n -v` microkernel event streams (.kev).

Computes real microkernel dispatch latency (THREADY -> THRUNNING), CPU context
switch distributions, interrupt / IPI hotspots, and IPC activity per process/thread.
"""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from typing import Any

HEADER_KV_RE = re.compile(r"^\s*(TRACE_[A-Z0-9_]+)::\s*\(len=\d+\)\s*->\s*\"([^\"]*)\"")
EVENT_LINE_RE = re.compile(
    r"^t:(0x[0-9a-fA-F]+|\d+)\s+CPU:(\d+)\s+([A-Z0-9_]+)\s+:([^\s]+)(.*)$"
)
PID_RE = re.compile(r"\bpid:(\d+)\b")
TID_RE = re.compile(r"\btid:(\d+)\b")
NAME_RE = re.compile(r"\bname:(\S+)")

# Ignore physically impossible gaps (> 5s) caused by ring-buffer wraps between buffers.
MAX_VALID_DISPATCH_US = 5_000_000.0
DEFAULT_CYCLES_PER_SEC = 2_797_763_644


def percentile(sorted_vals: list[float], pct: float) -> float:
    """Compute nearest-rank percentile on a pre-sorted non-empty list."""
    if not sorted_vals:
        return 0.0
    idx = int(len(sorted_vals) * pct)
    if idx >= len(sorted_vals):
        idx = len(sorted_vals) - 1
    return sorted_vals[idx]


def summarize_latencies(values: list[float]) -> dict[str, Any]:
    """Compute latency distribution summary statistics in microseconds."""
    if not values:
        return {
            "samples": 0,
            "min": 0.0,
            "p50": 0.0,
            "p95": 0.0,
            "p99": 0.0,
            "max": 0.0,
            "mean": 0.0,
        }
    sv = sorted(values)
    return {
        "samples": len(sv),
        "min": round(sv[0], 3),
        "p50": round(percentile(sv, 0.50), 3),
        "p95": round(percentile(sv, 0.95), 3),
        "p99": round(percentile(sv, 0.99), 3),
        "max": round(sv[-1], 3),
        "mean": round(sum(sv) / len(sv), 3),
    }


def _parse_timestamp(raw: str) -> int:
    return int(raw, 16) if raw.startswith(("0x", "0X")) else int(raw)


def _normalize_event_name(raw_event: str) -> str:
    """Strip numeric syscall suffix like MSG_RECEIVEV/14 -> MSG_RECEIVEV."""
    return raw_event.split("/", 1)[0]


def parse_traceprinter_output(
    text: str,
    cycles_per_sec: int | None = None,
    timeline_limit: int = 80,
    filter_pids: set[int] | None = None,
    filter_proc_substr: str | None = None,
) -> dict[str, Any]:
    """Parse raw `traceprinter -n -v` stdout into structured microkernel diagnostics.

    Optionally restrict dispatch-latency, IPC, and timeline output to specific PIDs
    or a process-name substring for zero-instrumentation third-party process profiling.
    """
    header_raw: dict[str, str] = {}
    proc_names: dict[int, str] = {}
    thread_names: dict[tuple[int, int], str] = {}

    ready_ts: dict[tuple[int, int], int] = {}
    per_thread_dispatch_us: dict[tuple[int, int], list[float]] = defaultdict(list)

    event_counts: Counter[str] = Counter()
    cpu_switches: Counter[str] = Counter()
    ipc_by_pid: Counter[int] = Counter()
    interrupt_events = 0
    ipi_events = 0
    ipc_events = 0
    total_events = 0

    first_ts: int | None = None
    last_ts: int | None = None
    timeline_raw: list[dict[str, Any]] = []

    # First pass for header metadata so cycles_per_sec is known before event math.
    lines = text.splitlines()
    for line in lines[:120]:
        hm = HEADER_KV_RE.match(line)
        if hm:
            header_raw[hm.group(1)] = hm.group(2).strip()

    cps_source = "fallback"
    eff_cps = DEFAULT_CYCLES_PER_SEC
    if "TRACE_CYCLES_PER_SEC" in header_raw:
        try:
            parsed_cps = int(header_raw["TRACE_CYCLES_PER_SEC"])
            if parsed_cps > 0:
                eff_cps = parsed_cps
                cps_source = "header"
        except ValueError:
            pass
    if cycles_per_sec and cycles_per_sec > 0 and cps_source != "header":
        eff_cps = int(cycles_per_sec)
        cps_source = "target_syspage"

    for line in lines:
        if not line.startswith("t:"):
            continue
        em = EVENT_LINE_RE.match(line)
        if not em:
            continue

        total_events += 1
        ts = _parse_timestamp(em.group(1))
        cpu = f"CPU:{em.group(2)}"
        category = em.group(3)
        event_name = _normalize_event_name(em.group(4))
        rest = em.group(5)

        if first_ts is None or ts < first_ts:
            first_ts = ts
        if last_ts is None or ts > last_ts:
            last_ts = ts

        event_counts[f"{category}:{event_name}"] += 1

        pid_m = PID_RE.search(rest)
        tid_m = TID_RE.search(rest)
        pid = int(pid_m.group(1)) if pid_m else None
        tid = int(tid_m.group(1)) if tid_m else None

        if event_name == "PROCCREATE_NAME" and pid is not None:
            nm = NAME_RE.search(rest)
            if nm:
                proc_names[pid] = nm.group(1)
        elif event_name == "PROCTHREAD_NAME" and pid is not None and tid is not None:
            nm = NAME_RE.search(rest)
            if nm:
                thread_names[(pid, tid)] = nm.group(1)

        if event_name == "THREADY" and pid is not None and tid is not None:
            ready_ts[(pid, tid)] = ts
        elif event_name == "THRUNNING" and pid is not None and tid is not None:
            cpu_switches[cpu] += 1
            key = (pid, tid)
            if key in ready_ts:
                t_ready = ready_ts.pop(key)
                if ts >= t_ready:
                    delta_us = ((ts - t_ready) * 1e6) / float(eff_cps)
                    if 0.0 <= delta_us <= MAX_VALID_DISPATCH_US:
                        per_thread_dispatch_us[key].append(delta_us)
        elif event_name == "THINTR" or category == "INT":
            interrupt_events += 1
        elif event_name.startswith("SEND_IPI"):
            ipi_events += 1

        is_ipc = (
            event_name.startswith("MSG_")
            or event_name in ("THRECEIVE", "THREPLY", "THSEND", "THCONDVAR", "THMUTEX")
        )
        if is_ipc:
            ipc_events += 1
            if pid is not None:
                ipc_by_pid[pid] += 1

        if (
            len(timeline_raw) < timeline_limit
            and event_name in (
                "THREADY",
                "THRUNNING",
                "THINTR",
                "SEND_IPI_64",
                "MSG_SENDV",
                "MSG_SENDVNC",
                "MSG_RECEIVEV",
                "MSG_REPLYV",
                "THRECEIVE",
                "THREPLY",
            )
        ):
            timeline_raw.append(
                {
                    "ts_cycles": ts,
                    "cpu": cpu,
                    "category": category,
                    "event": event_name,
                    "pid": pid,
                    "tid": tid,
                }
            )

    # Resolve process/PID filter (names may appear mid-trace, so resolve after full scan).
    matched_pids: set[int] | None = None
    if filter_pids or filter_proc_substr:
        matched_pids = set(filter_pids or set())
        if filter_proc_substr:
            needle = filter_proc_substr.lower()
            for pid_k, pname in proc_names.items():
                if needle in pname.lower() or needle in os.path.basename(pname).lower():
                    matched_pids.add(pid_k)

    # Resolve human-readable labels after full scan (names may appear mid-trace).
    def label_for(pid: int | None, tid: int | None) -> str:
        if pid is None:
            return "kernel"
        pname = os.path.basename(proc_names.get(pid, f"pid:{pid}"))
        if tid is not None and (pid, tid) in thread_names:
            return f"{pname}/{thread_names[(pid, tid)]}"
        return f"{pname}:t{tid}" if tid is not None else pname

    timeline: list[dict[str, Any]] = []
    origin_ts = first_ts or 0
    for item in timeline_raw:
        if matched_pids is not None and item["pid"] not in matched_pids:
            continue
        rel_us = round(((item["ts_cycles"] - origin_ts) * 1e6) / float(eff_cps), 2)
        timeline.append(
            {
                "rel_us": rel_us,
                "cpu": item["cpu"],
                "category": item["category"],
                "event": item["event"],
                "pid": item["pid"],
                "tid": item["tid"],
                "label": label_for(item["pid"], item["tid"]),
            }
        )

    all_dispatch_us: list[float] = []
    top_dispatch_threads: list[dict[str, Any]] = []
    for (pid, tid), vals in per_thread_dispatch_us.items():
        tname = thread_names.get((pid, tid), f"tid:{tid}")
        # Exclude QNX kernel idle threads (prio 0 idle_cpu_N) whose READY->RUNNING wait is CPU busy time.
        if pid == 1 and tname.startswith("idle_"):
            continue
        if matched_pids is not None and pid not in matched_pids:
            continue
        all_dispatch_us.extend(vals)
        stats = summarize_latencies(vals)
        top_dispatch_threads.append(
            {
                "pid": pid,
                "tid": tid,
                "proc_name": os.path.basename(proc_names.get(pid, f"pid:{pid}")),
                "thread_name": tname,
                "samples": stats["samples"],
                "p50_us": stats["p50"],
                "p95_us": stats["p95"],
                "p99_us": stats["p99"],
                "max_us": stats["max"],
            }
        )
    top_dispatch_threads.sort(key=lambda x: (x["p99_us"], x["max_us"]), reverse=True)

    top_ipc_processes = [
        {
            "pid": pid,
            "proc_name": os.path.basename(proc_names.get(pid, f"pid:{pid}")),
            "ipc_events": count,
        }
        for pid, count in ipc_by_pid.most_common(20)
        if matched_pids is None or pid in matched_pids
    ][:10]

    duration_ms = 0.0
    if first_ts is not None and last_ts is not None and last_ts >= first_ts:
        duration_ms = round(((last_ts - first_ts) * 1e3) / float(eff_cps), 3)

    version = ""
    if "TRACE_VER_MAJOR" in header_raw or "TRACE_VER_MINOR" in header_raw:
        version = f"{header_raw.get('TRACE_VER_MAJOR', '?')}.{header_raw.get('TRACE_VER_MINOR', '?')}"

    result = {
        "header": {
            "trace_date": header_raw.get("TRACE_DATE", ""),
            "version": version,
            "encoding": header_raw.get("TRACE_ENCODING", ""),
            "cycles_per_sec": eff_cps,
            "cycles_per_sec_source": cps_source,
        },
        "summary": {
            "total_events": total_events,
            "trace_duration_ms": duration_ms,
            "cpu_switches": dict(sorted(cpu_switches.items())),
            "interrupt_events": interrupt_events,
            "ipi_events": ipi_events,
            "ipc_events": ipc_events,
            "known_processes": len(proc_names),
            "known_threads": len(thread_names),
        },
        "dispatch_latency_us": summarize_latencies(all_dispatch_us),
        "top_dispatch_threads": top_dispatch_threads[:10],
        "top_ipc_processes": top_ipc_processes,
        "event_type_counts": [
            {"event": ev, "count": cnt} for ev, cnt in event_counts.most_common(15)
        ],
        "timeline_preview": timeline,
    }
    if matched_pids is not None:
        result["filter"] = {
            "proc_substr": filter_proc_substr,
            "matched_pids": sorted(matched_pids),
        }
    return result
