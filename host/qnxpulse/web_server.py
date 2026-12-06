"""Built-in zero-dependency HTTP + SSE real-time diagnostic dashboard server for QNXPulse."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import __version__
from .analyzer import compare_regression, diagnose_report
from .collectors import (
    capture_and_parse_trace,
    collect_system_status,
    filter_threads_for_process,
    run_ipc_bench,
    run_priority_inversion_comparison,
    run_resmgr_experiment,
    watch_process,
)
from .demo_data import SAMPLE_TRACEPRINTER_TEXT, build_offline_bundle
from .target_conn import TargetConfig, TargetConnection, TargetConnectionError
from .trace_parser import parse_traceprinter_output

WEB_DIR = Path(__file__).parent / "web"

STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


class DashboardController:
    """Thread-safe state store and action runner backing HTTP and SSE endpoints."""

    def __init__(self, config: TargetConfig, offline: bool = False) -> None:
        self.config = config
        self.offline = offline
        self.conn = TargetConnection(config)
        self._lock = threading.Lock()
        self._version = 1
        self._busy = False
        self._last_error: str | None = None
        self._state: dict[str, Any] = build_offline_bundle()
        if not offline:
            self._state["source_mode"] = "live_qnx"
            self.refresh_status_safe()

    def snapshot(self) -> tuple[int, dict[str, Any]]:
        with self._lock:
            payload = dict(self._state)
            payload["busy"] = self._busy
            payload["last_error"] = self._last_error
            payload["version"] = self._version
            return self._version, payload

    def _update(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self._state.update(kwargs)
            self._state["updated_utc"] = datetime.now(timezone.utc).isoformat()
            self._version += 1
            return dict(self._state)

    def _append_log(self, cmd: str, result: str, level: str = "ok") -> None:
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        with self._lock:
            log = list(self._state.get("activity_log", []))
            log.append({"ts": ts, "cmd": cmd, "result": result, "level": level})
            self._state["activity_log"] = log[-8:]

    def refresh_status_safe(self) -> dict[str, Any]:
        if self.offline:
            return self._update(updated_utc=datetime.now(timezone.utc).isoformat())
        try:
            st = collect_system_status(self.conn)
            self._last_error = None
            return self._update(source_mode="live_qnx", status=st)
        except TargetConnectionError as exc:
            self._last_error = str(exc)
            return self._update()

    def run_compare(self) -> dict[str, Any]:
        if self.offline:
            bundle = build_offline_bundle()
            bundle["active_scenario"] = "compare"
            self._last_error = None
            return self._update(**bundle)

        with self._lock:
            self._busy = True
            self._version += 1
        try:
            st = collect_system_status(self.conn)
            comp = run_priority_inversion_comparison(
                self.conn, iterations=150, raw_samples=True, with_trace=True
            )
            bug = comp["fixed_priority_bug"]
            fix = comp["native_inheritance_fix"]
            imp = comp["impact"]
            crime_trace = comp.get("kernel_trace") or self._state.get("kernel_trace")
            self._append_log(
                "qnxpulse bench --mode compare --with-trace",
                f"fixed P99={bug['latency_us']['p99']:.1f}us (12->{imp['server_prio_fixed']}) vs "
                f"inherit P99={fix['latency_us']['p99']:.1f}us (12->{imp['server_prio_inherited']}) | {imp['p99_reduction_factor']}x faster",
                level="err" if bug["deadline_misses"] > 0 else "ok",
            )
            self._last_error = None
            return self._update(
                source_mode="live_qnx",
                active_scenario="compare",
                status=st,
                comparison=comp,
                active_bench=bug,
                kernel_trace=crime_trace,
                diagnosis_bug=diagnose_report({**st, "ipc_bench": bug, "kernel_trace": crime_trace}),
                diagnosis_fix=diagnose_report({**st, "ipc_bench": fix}),
                regression_gate=compare_regression(fix, bug),
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            return self._update()
        finally:
            with self._lock:
                self._busy = False
                self._version += 1

    def run_single_bench(
        self, mode: str = "fixed", interference: bool = True, resmgr: bool = False
    ) -> dict[str, Any]:
        if mode not in ("fixed", "inherit"):
            raise ValueError(f"Unsupported bench mode: {mode}")

        if self.offline:
            bundle = build_offline_bundle()
            comp = bundle["comparison"]
            selected = comp["fixed_priority_bug"] if mode == "fixed" else comp["native_inheritance_fix"]
            baseline = comp["native_inheritance_fix"]
            active_trace = bundle["kernel_trace"] if mode == "fixed" else None
            diag_input = {**bundle["status"], "ipc_bench": selected}
            if active_trace:
                diag_input["kernel_trace"] = active_trace
            else:
                diag_input["slog2"] = {"total_lines": 0, "recent_lines": [], "error_count": 0, "warning_count": 0, "errors": []}
            self._append_log(
                f"qpulse_ipc_bench --mode={mode} --interference",
                f"prio 12->{selected['priorities']['server_observed_max']} | "
                f"P99={selected['latency_us']['p99']:.1f}us | miss={selected['deadline_miss_rate_pct']:.1f}%",
                level="err" if mode == "fixed" else "ok",
            )
            self._last_error = None
            return self._update(
                active_scenario=f"bench_{mode}",
                active_bench=selected,
                diagnosis_bug=diagnose_report(diag_input),
                regression_gate=compare_regression(baseline, selected),
            )

        with self._lock:
            self._busy = True
            self._version += 1
        try:
            st = collect_system_status(self.conn)
            if resmgr:
                rm_res = run_resmgr_experiment(
                    self.conn, fixed_priority=(mode == "fixed"), interference=interference
                )
                bench = rm_res["client_bench"]
            else:
                bench = run_ipc_bench(
                    self.conn,
                    mode=mode,
                    iterations=150,
                    interference=interference,
                    raw_samples=True,
                )
            baseline = self._state.get("comparison", {}).get("native_inheritance_fix", bench)
            self._append_log(
                f"qpulse_ipc_bench --mode={mode} {'--interference' if interference else ''}".strip(),
                f"P50={bench['latency_us']['p50']:.1f}us P99={bench['latency_us']['p99']:.1f}us miss={bench['deadline_miss_rate_pct']:.1f}%",
                level="err" if bench["deadline_misses"] > 0 else "ok",
            )
            self._last_error = None
            return self._update(
                source_mode="live_qnx",
                active_scenario=f"bench_{mode}",
                status=st,
                active_bench=bench,
                diagnosis_bug=diagnose_report({**st, "ipc_bench": bench}),
                regression_gate=compare_regression(baseline, bench),
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            return self._update()
        finally:
            with self._lock:
                self._busy = False
                self._version += 1

    def run_trace_capture(self) -> dict[str, Any]:
        if self.offline:
            bundle = build_offline_bundle()
            self._last_error = None
            return self._update(
                active_scenario="trace",
                kernel_trace=bundle["kernel_trace"],
                diagnosis_bug=diagnose_report(
                    {**bundle["status"], "ipc_bench": self._state["active_bench"], "kernel_trace": bundle["kernel_trace"]}
                ),
            )

        with self._lock:
            self._busy = True
            self._version += 1
        try:
            cps = self._state.get("active_bench", {}).get("cycles_per_sec")
            trace = capture_and_parse_trace(self.conn, buffers=1, cycles_per_sec=cps)
            dl = trace["dispatch_latency_us"]
            self._append_log(
                "tracelogger -n 1 && traceprinter -n -v",
                f"{trace['summary']['total_events']} events ({trace.get('kev_bytes', 0)/1024:.1f} KB) | "
                f"dispatch P99={dl['p99']:.2f}us ({dl['samples']} pairs)",
                level="ok",
            )
            self._last_error = None
            return self._update(
                source_mode="live_qnx",
                active_scenario="trace",
                kernel_trace=trace,
                diagnosis_bug=diagnose_report(
                    {**self._state["status"], "ipc_bench": self._state["active_bench"], "kernel_trace": trace}
                ),
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            return self._update()
        finally:
            with self._lock:
                self._busy = False
                self._version += 1

    def run_watch_proc(self, proc_name: str = "io-sock-diag") -> dict[str, Any]:
        if not proc_name.strip():
            raise ValueError("proc name cannot be empty")
        if self.offline:
            bundle = build_offline_bundle()
            offline_threads = {"threads": bundle["status"]["threads"].get("top_priority_threads", [])}
            pv = filter_threads_for_process(offline_threads, proc_name=proc_name)
            tr = parse_traceprinter_output(
                SAMPLE_TRACEPRINTER_TEXT, cycles_per_sec=2797763644, filter_proc_substr=proc_name
            )
            tr["kev_bytes"] = 41972
            self._append_log(
                f"qnxpulse watch --proc {proc_name}",
                f"matched PIDs={tr.get('filter', {}).get('matched_pids', [])} | dispatch P99={tr['dispatch_latency_us']['p99']:.2f}us",
                level="ok",
            )
            self._last_error = None
            return self._update(
                active_scenario="watch",
                watch_view=pv,
                kernel_trace=tr,
                diagnosis_bug=diagnose_report({"kernel_trace": tr}),
            )

        with self._lock:
            self._busy = True
            self._version += 1
        try:
            res = watch_process(self.conn, proc_name=proc_name, capture_trace=True, buffers=1)
            pv = res["process"]
            kt = res.get("kernel_trace") or self._state.get("kernel_trace")
            dp99 = kt["dispatch_latency_us"]["p99"] if kt else 0.0
            self._append_log(
                f"qnxpulse watch --proc {proc_name}",
                f"PIDs={pv['matched_pids']} threads={pv['thread_count']} prio={pv['priority_range']['min']}..{pv['priority_range']['max']} | dispatch P99={dp99:.2f}us",
                level="ok",
            )
            self._last_error = None
            return self._update(
                source_mode="live_qnx",
                active_scenario="watch",
                watch_view=pv,
                kernel_trace=kt,
                diagnosis_bug=diagnose_report(res),
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            return self._update()
        finally:
            with self._lock:
                self._busy = False
                self._version += 1

    def run_resmgr_compare(self) -> dict[str, Any]:
        if self.offline:
            bundle = build_offline_bundle()
            self._append_log(
                "qnxpulse bench --resmgr (fixed vs inherit + slog2c)",
                "fixed P99=1717.7us (99% miss) vs inherit P99=174.7us (0% miss, 9.8x faster)",
                level="ok",
            )
            return self._update(active_scenario="resmgr", resmgr=bundle["resmgr"], status=bundle["status"])

        with self._lock:
            self._busy = True
            self._version += 1
        try:
            rm_fix = run_resmgr_experiment(self.conn, fixed_priority=True, interference=True, iterations=80)
            rm_inh = run_resmgr_experiment(self.conn, fixed_priority=False, interference=True, iterations=80)
            st = collect_system_status(self.conn)
            resmgr_summary = {
                "device": "/dev/qpulse",
                "fixed": {
                    "server_base_prio": rm_fix["client_bench"]["server_base_prio"],
                    "server_observed_cur_prio_max": rm_fix["client_bench"]["server_observed_cur_prio_max"],
                    "p50_us": rm_fix["client_bench"]["latency_us"]["p50"],
                    "p99_us": rm_fix["client_bench"]["latency_us"]["p99"],
                    "deadline_miss_rate_pct": rm_fix["client_bench"]["deadline_miss_rate_pct"],
                },
                "inherit": {
                    "server_base_prio": rm_inh["client_bench"]["server_base_prio"],
                    "server_observed_cur_prio_max": rm_inh["client_bench"]["server_observed_cur_prio_max"],
                    "p50_us": rm_inh["client_bench"]["latency_us"]["p50"],
                    "p99_us": rm_inh["client_bench"]["latency_us"]["p99"],
                    "deadline_miss_rate_pct": rm_inh["client_bench"]["deadline_miss_rate_pct"],
                    "devctl_count": rm_inh["resmgr_snapshot"]["devctl_count"],
                    "avg_service_us": rm_inh["resmgr_snapshot"]["avg_service_us"],
                },
            }
            self._append_log(
                "qpulse_resmgr (/dev/qpulse fixed vs inherit + slog2c)",
                f"fixed P99={resmgr_summary['fixed']['p99_us']:.1f}us ({resmgr_summary['fixed']['deadline_miss_rate_pct']:.0f}% miss) vs "
                f"inherit P99={resmgr_summary['inherit']['p99_us']:.1f}us ({resmgr_summary['inherit']['deadline_miss_rate_pct']:.0f}% miss)",
                level="ok",
            )
            self._last_error = None
            return self._update(
                source_mode="live_qnx",
                active_scenario="resmgr",
                status=st,
                resmgr=resmgr_summary,
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            return self._update()
        finally:
            with self._lock:
                self._busy = False
                self._version += 1


def create_server(
    config: TargetConfig,
    bind: str = "127.0.0.1",
    port: int = 8765,
    offline: bool = False,
) -> tuple[ThreadingHTTPServer, DashboardController]:
    """Instantiate the threaded HTTP + SSE server without starting serve_forever()."""
    controller = DashboardController(config, offline=offline)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, data: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in STATIC_FILES:
                fname, ctype = STATIC_FILES[path]
                fpath = WEB_DIR / fname
                if not fpath.exists():
                    self.send_error(HTTPStatus.NOT_FOUND, "UI asset missing")
                    return
                body = fpath.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/health":
                self._send_json(
                    {
                        "ok": True,
                        "version": __version__,
                        "mode": "offline_replay" if controller.offline else "live_qnx",
                    }
                )
                return

            if path == "/api/state":
                _, payload = controller.snapshot()
                self._send_json(payload)
                return

            if path == "/api/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                last_ver = -1
                try:
                    for _ in range(300):
                        ver, payload = controller.snapshot()
                        if ver != last_ver:
                            chunk = f"event: state\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            last_ver = ver
                        else:
                            self.wfile.write(b": heartbeat\n\n")
                            self.wfile.flush()
                        time.sleep(1.5)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
                if path == "/api/action/compare":
                    self._send_json(controller.run_compare())
                    return
                if path == "/api/action/bench":
                    mode = str(body.get("mode", "fixed"))
                    interference = bool(body.get("interference", True))
                    resmgr = bool(body.get("resmgr", False))
                    self._send_json(controller.run_single_bench(mode, interference, resmgr))
                    return
                if path == "/api/action/trace":
                    self._send_json(controller.run_trace_capture())
                    return
                if path == "/api/action/watch":
                    proc = str(body.get("proc", "io-sock-diag"))
                    self._send_json(controller.run_watch_proc(proc))
                    return
                if path == "/api/action/resmgr":
                    self._send_json(controller.run_resmgr_compare())
                    return
                if path == "/api/action/refresh":
                    self._send_json(controller.refresh_status_safe())
                    return
                self.send_error(HTTPStatus.NOT_FOUND, "Unknown action")
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = ReusableThreadingHTTPServer((bind, port), Handler)
    return server, controller
