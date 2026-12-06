"""Zero-dependency stdio MCP (Model Context Protocol) server for QNXPulse.

Exposes live or offline-replayed QNX 8.0 microkernel diagnostics, priority-inversion
experiments, .kev trace parsing, deterministic root-cause analysis, and CI regression
gating to any MCP-compatible AI coding assistant (Claude, Gemini, Cursor, etc.).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .analyzer import compare_regression, diagnose_report
from .collectors import (
    capture_and_parse_trace,
    collect_system_status,
    filter_threads_for_process,
    run_priority_inversion_comparison,
    watch_process,
)
from .demo_data import build_offline_bundle
from .target_conn import TargetConfig, TargetConnection
from .trace_parser import parse_traceprinter_output

PROTOCOL_VERSION = "2024-11-05"

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "qnx_target_status",
        "description": (
            "Inspect live QNX 8.0 target health via SSH, qconn (TCP 8000), pidin info, "
            "thread state histograms, /dev/qpulse resource manager, and deterministic diagnostics."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "qnx_run_priority_inversion_demo",
        "description": (
            "Execute paired QNX 8.0 microkernel IPC benchmarks under identical mid-priority "
            "CPU interference comparing _NTO_CHF_FIXED_PRIORITY (priority inversion bug) vs "
            "QNX 8.0 native priority inheritance (fix)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "iterations": {"type": "integer", "minimum": 10, "maximum": 5000, "default": 150},
                "work_us": {"type": "integer", "minimum": 0, "maximum": 5000, "default": 150},
                "deadline_us": {"type": "number", "minimum": 10.0, "default": 500.0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "qnx_capture_kernel_trace",
        "description": (
            "Capture a QNX 8.0 tracelogger .kev trace (or parse an existing traceprinter text file) "
            "to compute per-thread THREADY->THRUNNING dispatch latencies, interrupts, IPI, and IPC hotspots."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Optional path to an offline `traceprinter -n -v` text dump.",
                },
                "buffers": {"type": "integer", "minimum": 1, "maximum": 8, "default": 1},
                "cycles_per_sec": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "qnx_diagnose_report",
        "description": (
            "Run QNXPulse deterministic root-cause rules (QNX-PI-001, QNX-DL-002, QNX-SCHED-004, etc.) "
            "on a QNX 8.0 telemetry, benchmark, or trace JSON report."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "report": {"type": "object", "description": "Parsed QNXPulse JSON report object."},
            },
            "required": ["report"],
            "additionalProperties": False,
        },
    },
    {
        "name": "qnx_ci_regression_diff",
        "description": (
            "Compare a QNX 8.0 baseline JSON report against a current run and return PASS/FAIL "
            "CI latency regression gate results plus automated root-cause diagnostics."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "baseline": {"type": "object"},
                "current": {"type": "object"},
                "p99_threshold_pct": {"type": "number", "default": 20.0},
                "max_miss_rate_pct": {"type": "number", "default": 0.0},
            },
            "required": ["baseline", "current"],
            "additionalProperties": False,
        },
    },
    {
        "name": "qnx_watch_process",
        "description": (
            "Zero-instrumentation live or offline diagnostic inspection of any arbitrary QNX 8.0 "
            "process by name substring or PID: returns thread priorities, states, and scoped "
            "THREADY->THRUNNING dispatch latencies from .kev kernel traces."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "proc_name": {"type": "string", "description": "Process name substring (e.g. io-sock-diag, qpulse_ipc_bench)"},
                "pid": {"type": "integer", "minimum": 1},
                "capture_trace": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
]


class QNXPulseMCPServer:
    """Line-delimited JSON-RPC 2.0 MCP server over stdio."""

    def __init__(self, config: TargetConfig, offline: bool = False) -> None:
        self.config = config
        self.offline = offline
        self.conn = TargetConnection(config)

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "qnx_target_status":
            if self.offline:
                bundle = build_offline_bundle()
                result = dict(bundle["status"])
                result["source_mode"] = "offline_replay"
                result["diagnosis"] = diagnose_report(result)
                return result
            result = collect_system_status(self.conn)
            result["diagnosis"] = diagnose_report(result)
            return result

        if name == "qnx_run_priority_inversion_demo":
            if self.offline:
                bundle = build_offline_bundle()
                comp = dict(bundle["comparison"])
                comp["source_mode"] = "offline_replay"
                comp["diagnosis_fixed"] = diagnose_report(comp["fixed_priority_bug"])
                comp["diagnosis_inherit"] = diagnose_report(comp["native_inheritance_fix"])
                return comp
            iterations = int(arguments.get("iterations", 150))
            work_us = int(arguments.get("work_us", 150))
            deadline_us = float(arguments.get("deadline_us", 500.0))
            comp = run_priority_inversion_comparison(
                self.conn, iterations=iterations, work_us=work_us, deadline_us=deadline_us
            )
            comp["diagnosis_fixed"] = diagnose_report(comp["fixed_priority_bug"])
            comp["diagnosis_inherit"] = diagnose_report(comp["native_inheritance_fix"])
            return comp

        if name == "qnx_capture_kernel_trace":
            file_path = arguments.get("file_path")
            cps = arguments.get("cycles_per_sec")
            if file_path:
                text = Path(file_path).read_text(encoding="utf-8", errors="replace")
                parsed = parse_traceprinter_output(text, cycles_per_sec=cps)
                parsed["diagnosis"] = diagnose_report(parsed)
                return parsed
            if self.offline:
                bundle = build_offline_bundle()
                tr = dict(bundle["kernel_trace"])
                tr["source_mode"] = "offline_replay"
                tr["diagnosis"] = diagnose_report(tr)
                return tr
            buffers = int(arguments.get("buffers", 1))
            parsed = capture_and_parse_trace(self.conn, buffers=buffers, cycles_per_sec=cps)
            parsed["diagnosis"] = diagnose_report(parsed)
            return parsed

        if name == "qnx_diagnose_report":
            report = arguments.get("report")
            if not isinstance(report, dict):
                raise ValueError("'report' must be a JSON object")
            return diagnose_report(report)

        if name == "qnx_ci_regression_diff":
            baseline = arguments.get("baseline")
            current = arguments.get("current")
            if not isinstance(baseline, dict) or not isinstance(current, dict):
                raise ValueError("'baseline' and 'current' must be JSON objects")
            return compare_regression(
                baseline,
                current,
                p99_threshold_pct=float(arguments.get("p99_threshold_pct", 20.0)),
                max_miss_rate_pct=float(arguments.get("max_miss_rate_pct", 0.0)),
            )

        if name == "qnx_watch_process":
            proc_name = arguments.get("proc_name")
            pid = arguments.get("pid")
            if not proc_name and pid is None:
                raise ValueError("Provide 'proc_name' or 'pid'")
            if self.offline:
                bundle = build_offline_bundle()
                # Build synthetic rows from top_priority_threads + kernel trace filter for offline demo
                offline_threads = {"threads": bundle["status"]["threads"].get("top_priority_threads", [])}
                pv = filter_threads_for_process(offline_threads, proc_name=proc_name, pid=pid)
                from .demo_data import SAMPLE_TRACEPRINTER_TEXT

                tr = parse_traceprinter_output(
                    SAMPLE_TRACEPRINTER_TEXT,
                    cycles_per_sec=2797763644,
                    filter_pids={int(pid)} if pid is not None else None,
                    filter_proc_substr=proc_name,
                )
                out = {
                    "source_mode": "offline_replay",
                    "process": pv,
                    "kernel_trace": tr,
                }
                out["diagnosis"] = diagnose_report(out)
                return out
            res = watch_process(
                self.conn,
                proc_name=proc_name,
                pid=int(pid) if pid is not None else None,
                capture_trace=bool(arguments.get("capture_trace", True)),
            )
            res["diagnosis"] = diagnose_report(res)
            return res

        raise KeyError(f"Unknown tool: {name}")

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request and return a response dict (or None for notifications)."""
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no 'id' and expect no response.
        if req_id is None:
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "qnxpulse", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            try:
                payload = self._call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                        "isError": False,
                    },
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(
        self, stdin: TextIO | None = None, stdout: TextIO | None = None
    ) -> int:
        """Run the stdio JSON-RPC loop until EOF."""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err_resp) + "\n")
                out_stream.flush()
                continue

            resp = self.handle_request(req)
            if resp is not None:
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()
        return 0
