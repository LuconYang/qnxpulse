"""Deterministic QNX 8.0 root-cause analyzer and CI latency regression gate."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any


def _extract_bench(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize IPC or resource-manager benchmark dicts from various report shapes."""
    if not isinstance(payload, dict):
        return None
    if "latency_us" in payload and isinstance(payload["latency_us"], dict):
        return payload
    for key in ("ipc_bench", "bench", "client_bench", "native_inheritance_fix"):
        sub = payload.get(key)
        if isinstance(sub, dict) and "latency_us" in sub:
            return sub
    return None


def _extract_trace(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    if "dispatch_latency_us" in payload:
        return payload
    for key in ("kernel_trace", "trace"):
        sub = payload.get(key)
        if isinstance(sub, dict) and "dispatch_latency_us" in sub:
            return sub
    return None


def diagnose_report(report: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic QNX 8.0 microkernel root-cause rules on a telemetry/bench/trace report."""
    findings: list[dict[str, Any]] = []
    bench = _extract_bench(report)
    trace = _extract_trace(report)

    pi_detected = False
    if bench:
        lat = bench.get("latency_us", {})
        p50 = float(lat.get("p50", 0.0))
        p99 = float(lat.get("p99", 0.0))
        max_us = float(lat.get("max", 0.0))

        mode = bench.get("mode", "")
        ch_flags = int(bench.get("channel_flags", 0))
        prios = bench.get("priorities", {})
        srv_base = int(prios.get("server_base", bench.get("server_base_prio", 0)))
        srv_obs_max = int(
            prios.get("server_observed_max", bench.get("server_observed_cur_prio_max", 0))
        )
        cli_high = int(prios.get("client_high", bench.get("client_prio", 0)))
        spin_mid = int(prios.get("spinner_mid", 0))

        cfg = bench.get("config", {})
        deadline_us = float(cfg.get("deadline_us", bench.get("deadline_us", 0.0)))
        misses = int(bench.get("deadline_misses", 0))
        miss_rate = float(bench.get("deadline_miss_rate_pct", 0.0))

        is_fixed = (mode == "fixed") or bool(ch_flags & 0x0001) or (
            cli_high > 0 and srv_obs_max > 0 and srv_obs_max < cli_high
        )

        # Rule QNX-PI-001: Priority Inversion on Fixed-Priority Channel / Resource Manager
        if is_fixed and cli_high > srv_obs_max and (
            (deadline_us > 0 and p99 > deadline_us) or (p50 > 0 and p99 > p50 * 2.0) or misses > 0
        ):
            pi_detected = True
            findings.append(
                {
                    "rule_id": "QNX-PI-001",
                    "severity": "CRITICAL",
                    "title": "Unbounded Priority Inversion Detected on QNX Channel",
                    "evidence": (
                        f"Server remained pinned at effective prio {srv_obs_max} (base {srv_base}) "
                        f"while servicing prio {cli_high} client"
                        + (f" under prio {spin_mid} interference" if spin_mid else "")
                        + f"; P99={p99:.2f} us, max={max_us:.2f} us, deadline_miss={miss_rate:.2f}%."
                    ),
                    "root_cause": (
                        "Channel was created with _NTO_CHF_FIXED_PRIORITY (or priority inheritance "
                        "disabled), allowing mid-priority CPU threads to preempt the low-priority "
                        "server thread while a high-priority real-time client blocks in MsgSend()."
                    ),
                    "qnx_fix": (
                        "Remove _NTO_CHF_FIXED_PRIORITY from ChannelCreate() so the QNX 8.0 "
                        "microkernel automatically floats server priority to match the calling client."
                    ),
                    "code_hint": "int chid = ChannelCreate(0); /* enables native QNX priority inheritance */",
                }
            )

        # Rule QNX-DL-002: Real-Time Deadline Breach
        if misses > 0:
            findings.append(
                {
                    "rule_id": "QNX-DL-002",
                    "severity": "CRITICAL" if miss_rate >= 5.0 else "WARN",
                    "title": "Real-Time Latency Deadline Violation",
                    "evidence": (
                        f"{misses} samples ({miss_rate:.2f}%) exceeded deadline {deadline_us:.1f} us "
                        f"(P99={p99:.2f} us, max={max_us:.2f} us)."
                    ),
                    "root_cause": (
                        "End-to-end IPC / resource manager round-trip exceeded the configured "
                        "deterministic real-time budget."
                    ),
                    "qnx_fix": (
                        "Verify SCHED_FIFO priority hierarchy, isolate RT workloads with "
                        "ThreadCtl(_NTO_TCTL_RUNMASK, ...), and capture tracelogger .kev to inspect preemption."
                    ),
                    "code_hint": "ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(1UL << rt_cpu));",
                }
            )

        # Rule QNX-TAIL-003: Non-PI Tail Latency Jitter Amplification
        if not pi_detected and p50 > 0 and p99 > 50.0 and (p99 / p50) >= 5.0:
            findings.append(
                {
                    "rule_id": "QNX-TAIL-003",
                    "severity": "WARN",
                    "title": "High Tail Latency Amplification (P99/P50 >= 5x)",
                    "evidence": f"P50={p50:.2f} us vs P99={p99:.2f} us (ratio={p99 / p50:.1f}x, max={max_us:.2f} us).",
                    "root_cause": (
                        "Intermittent preemption by higher-priority OS daemons, interrupts, or "
                        "unpinned SMP migration is causing latency spikes."
                    ),
                    "qnx_fix": (
                        "Pin RT server & client to a dedicated core via _NTO_TCTL_RUNMASK and inspect "
                        "THINTR / THREADY->THRUNNING spikes with `qnxpulse trace`."
                    ),
                    "code_hint": "qnxpulse trace --capture --out trace.json",
                }
            )

    # Rule QNX-SCHED-004: Microkernel Dispatch Starvation from .kev trace
    if trace:
        dlat = trace.get("dispatch_latency_us", {})
        dp99 = float(dlat.get("p99", 0.0))
        dmax = float(dlat.get("max", 0.0))
        top_threads = trace.get("top_dispatch_threads", [])
        if dp99 > 250.0 or dmax > 1000.0:
            worst = top_threads[0] if top_threads else {}
            culprit = (
                f"{worst.get('proc_name', '?')}/{worst.get('thread_name', '?')} "
                f"(pid={worst.get('pid')}, tid={worst.get('tid')}, p99={worst.get('p99_us')} us)"
                if worst
                else f"global dispatch p99={dp99:.2f} us"
            )
            findings.append(
                {
                    "rule_id": "QNX-SCHED-004",
                    "severity": "CRITICAL" if dp99 > 1000.0 else "WARN",
                    "title": "Microkernel Dispatch Latency Spike (THREADY -> THRUNNING)",
                    "evidence": (
                        f"Kernel trace recorded dispatch P99={dp99:.2f} us, max={dmax:.2f} us; "
                        f"worst thread: {culprit}."
                    ),
                    "root_cause": (
                        "Ready thread waited in the QNX scheduler run queue before acquiring CPU, "
                        "indicating CPU contention or priority inversion on the target core."
                    ),
                    "qnx_fix": (
                        "Raise critical thread SCHED_FIFO priority above competing CPU burners or "
                        "partition CPU budgets with QNX Adaptive Partitioning (APS)."
                    ),
                    "code_hint": "SchedSet(0, 0, SCHED_FIFO, &sp);",
                }
            )

    # Rule QNX-MEM-005 & QNX-LOG-006: System health checks
    sys_info = report.get("system")
    if isinstance(sys_info, dict):
        used_pct = float(sys_info.get("used_mem_pct", 0.0))
        if used_pct >= 85.0:
            findings.append(
                {
                    "rule_id": "QNX-MEM-005",
                    "severity": "WARN",
                    "title": "High System Memory Utilization",
                    "evidence": (
                        f"Used memory reached {used_pct:.1f}% "
                        f"(FreeMem={sys_info.get('free_mem_mb')}MB/{sys_info.get('total_mem_mb')}MB)."
                    ),
                    "root_cause": "Available RAM on QNX target is below 15% safety margin.",
                    "qnx_fix": "Audit per-process heap via `pidin mem` for memory leaks or oversized buffers.",
                    "code_hint": "pidin mem",
                }
            )

    slog = report.get("slog2")
    if isinstance(slog, dict) and int(slog.get("error_count", 0)) > 0:
        findings.append(
            {
                "rule_id": "QNX-LOG-006",
                "severity": "WARN",
                "title": "Errors Reported in QNX System Logger (slog2info)",
                "evidence": f"Detected {slog['error_count']} error lines in recent slog2info tail.",
                "root_cause": "Driver or system service logged runtime errors into slogger2.",
                "qnx_fix": "Inspect `slog2info` output for failing resource managers or hardware faults.",
                "code_hint": "slog2info | tail -n 50",
            }
        )

    crit_cnt = sum(1 for f in findings if f["severity"] == "CRITICAL")
    warn_cnt = sum(1 for f in findings if f["severity"] == "WARN")
    score = max(0, 100 - crit_cnt * 40 - warn_cnt * 15)
    status = "CRITICAL" if crit_cnt > 0 else ("DEGRADED" if warn_cnt > 0 else "HEALTHY")

    if not findings:
        summary_ev = "All checked QNX 8.0 real-time latency, priority inheritance, and kernel metrics are within target bounds."
        if bench:
            lat = bench.get("latency_us", {})
            summary_ev = (
                f"IPC/Resource Manager P50={lat.get('p50', 0):.2f} us, "
                f"P99={lat.get('p99', 0):.2f} us, deadline misses={bench.get('deadline_misses', 0)}."
            )
        findings.append(
            {
                "rule_id": "QNX-HEALTHY",
                "severity": "INFO",
                "title": "QNX 8.0 Real-Time Determinism Verified",
                "evidence": summary_ev,
                "root_cause": "No priority inversion, deadline breach, or dispatch starvation detected.",
                "qnx_fix": "Keep this snapshot as a CI regression baseline via `qnxpulse diff`.",
                "code_hint": "qnxpulse diff baseline.json current.json",
            }
        )

    return {
        "status": status,
        "health_score": score,
        "critical_count": crit_cnt,
        "warning_count": warn_cnt,
        "findings": findings,
    }


def _pct_change(base: float, cur: float) -> float:
    if base <= 0.0:
        return 0.0 if cur <= 0.0 else 100.0
    return round(((cur - base) / base) * 100.0, 2)


def compare_regression(
    baseline: dict[str, Any],
    current: dict[str, Any],
    p99_threshold_pct: float = 20.0,
    max_miss_rate_pct: float = 0.0,
    dispatch_p99_threshold_pct: float = 30.0,
) -> dict[str, Any]:
    """Compare a baseline QNX 8.0 report against a current run for CI regression gating."""
    base_b = _extract_bench(baseline)
    cur_b = _extract_bench(current)
    base_t = _extract_trace(baseline)
    cur_t = _extract_trace(current)

    checks: list[dict[str, Any]] = []

    if base_b and cur_b:
        for metric in ("p50", "p95", "p99", "max"):
            bv = float(base_b["latency_us"].get(metric, 0.0))
            cv = float(cur_b["latency_us"].get(metric, 0.0))
            delta_pct = _pct_change(bv, cv)
            is_gate = metric == "p99"
            passed = (delta_pct <= p99_threshold_pct) if is_gate else True
            checks.append(
                {
                    "metric": f"ipc_latency_{metric}_us",
                    "baseline": round(bv, 3),
                    "current": round(cv, 3),
                    "delta_pct": delta_pct,
                    "gate": is_gate,
                    "limit": f"<= +{p99_threshold_pct:.1f}%" if is_gate else "informational",
                    "passed": passed,
                }
            )

        b_miss = float(base_b.get("deadline_miss_rate_pct", 0.0))
        c_miss = float(cur_b.get("deadline_miss_rate_pct", 0.0))
        checks.append(
            {
                "metric": "deadline_miss_rate_pct",
                "baseline": round(b_miss, 2),
                "current": round(c_miss, 2),
                "delta_pct": round(c_miss - b_miss, 2),
                "gate": True,
                "limit": f"<= {max_miss_rate_pct:.2f}%",
                "passed": c_miss <= max_miss_rate_pct,
            }
        )

    if base_t and cur_t:
        b_dp99 = float(base_t["dispatch_latency_us"].get("p99", 0.0))
        c_dp99 = float(cur_t["dispatch_latency_us"].get("p99", 0.0))
        d_delta = _pct_change(b_dp99, c_dp99)
        checks.append(
            {
                "metric": "kernel_dispatch_p99_us",
                "baseline": round(b_dp99, 3),
                "current": round(c_dp99, 3),
                "delta_pct": d_delta,
                "gate": True,
                "limit": f"<= +{dispatch_p99_threshold_pct:.1f}%",
                "passed": d_delta <= dispatch_p99_threshold_pct,
            }
        )

    if not checks:
        raise ValueError("Neither baseline nor current contains comparable benchmark or trace metrics.")

    failed_gates = [c for c in checks if c["gate"] and not c["passed"]]
    verdict = "FAIL" if failed_gates else "PASS"
    diagnosis = diagnose_report(current)

    return {
        "verdict": verdict,
        "failed_gate_count": len(failed_gates),
        "checks": checks,
        "current_diagnosis": diagnosis,
    }


def render_regression_markdown(
    result: dict[str, Any],
    title: str = "QNXPulse CI Latency Regression Gate",
) -> str:
    """Render a compare_regression() result as GitHub Flavored Markdown (for $GITHUB_STEP_SUMMARY)."""
    verdict = str(result.get("verdict", "UNKNOWN"))
    failed_cnt = int(result.get("failed_gate_count", 0))
    diag = result.get("current_diagnosis") or {}
    status = str(diag.get("status", "UNKNOWN"))
    score = diag.get("health_score", "--")
    badge = "PASS" if verdict == "PASS" else f"FAIL ({failed_cnt} gate breach{'es' if failed_cnt != 1 else ''})"

    lines: list[str] = [
        f"## {title}",
        "",
        f"**Verdict:** `{badge}` | **Health Score:** `{score}/100 ({status})`",
        "",
        "| Metric | Baseline | Current | Delta | Limit | Gate |",
        "| :--- | ---: | ---: | ---: | :--- | :---: |",
    ]
    for chk in result.get("checks", []):
        gate_str = "**PASS**" if chk["passed"] else "**FAIL**"
        if not chk.get("gate"):
            gate_str = "INFO"
        lines.append(
            f"| `{chk['metric']}` | `{chk['baseline']:.2f}` | `{chk['current']:.2f}` "
            f"| `{chk['delta_pct']:+.2f}%` | `{chk['limit']}` | {gate_str} |"
        )

    findings = diag.get("findings") or []
    if findings:
        lines.extend(["", "### Deterministic QNX 8.0 Diagnostics", ""])
        for f in findings:
            lines.append(f"- **`[{f['severity']}] {f['rule_id']}` -- {f['title']}**")
            lines.append(f"  - *Evidence*: {f['evidence']}")
            lines.append(f"  - *Recommended Fix*: {f['qnx_fix']}")
            if f.get("code_hint"):
                lines.append(f"  - *Code Hint*: `{f['code_hint']}`")
    lines.append("")
    return "\n".join(lines)


def render_regression_junit_xml(
    result: dict[str, Any],
    testsuite_name: str = "qnxpulse.ci_regression_gate",
) -> str:
    """Render a compare_regression() result as standard JUnit XML for CI test reporters."""
    checks = list(result.get("checks", []))
    diag = result.get("current_diagnosis") or {}
    findings = diag.get("findings") or []
    failures = [c for c in checks if c.get("gate") and not c.get("passed")]

    suite = ET.Element(
        "testsuite",
        attrib={
            "name": testsuite_name,
            "tests": str(len(checks)),
            "failures": str(len(failures)),
            "errors": "0",
            "skipped": "0",
        },
    )
    diag_summary = "; ".join(
        f"[{f['severity']}] {f['rule_id']}: {f['evidence']} Fix: {f['qnx_fix']}" for f in findings
    )
    for chk in checks:
        tc = ET.SubElement(
            suite,
            "testcase",
            attrib={
                "classname": testsuite_name,
                "name": str(chk["metric"]),
            },
        )
        if chk.get("gate") and not chk.get("passed"):
            fail_el = ET.SubElement(
                tc,
                "failure",
                attrib={
                    "type": "LatencyRegressionGateFailure",
                    "message": (
                        f"{chk['metric']} regressed from {chk['baseline']:.2f} to {chk['current']:.2f} "
                        f"({chk['delta_pct']:+.2f}%, limit {chk['limit']})"
                    ),
                },
            )
            fail_el.text = diag_summary or "QNX 8.0 real-time latency regression detected."

    xml_bytes = ET.tostring(suite, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8") + "\n"
