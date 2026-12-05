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
    run_ipc_bench,
    run_priority_inversion_comparison,
    run_resmgr_experiment,
)
from .demo_data import build_offline_bundle
from .target_conn import TargetConfig, TargetConnection, TargetConnectionError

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
            comp = run_priority_inversion_comparison(self.conn, iterations=150, raw_samples=True)
            bug = comp["fixed_priority_bug"]
            fix = comp["native_inheritance_fix"]
            self._last_error = None
            return self._update(
                source_mode="live_qnx",
                active_scenario="compare",
                status=st,
                comparison=comp,
                active_bench=bug,
                diagnosis_bug=diagnose_report({**st, "ipc_bench": bug}),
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
