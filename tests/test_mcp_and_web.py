"""Unit and integration tests for QNXPulse MCP Server and HTTP/SSE Web Dashboard."""

import io
import json
import threading
import unittest
from pathlib import Path
from urllib import error as urlerror
from urllib import request

from qnxpulse.mcp_server import QNXPulseMCPServer
from qnxpulse.target_conn import TargetConfig
from qnxpulse.web_server import create_server

FIXTURES = Path(__file__).parent / "fixtures"


class TestMCPServer(unittest.TestCase):
    def setUp(self) -> None:
        self.server = QNXPulseMCPServer(TargetConfig(), offline=True)

    def test_mcp_initialize_and_tools_list(self) -> None:
        init_resp = self.server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertIsNotNone(init_resp)
        assert init_resp is not None
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "qnxpulse")

        # Notifications return None
        notif = self.server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(notif)

        tools_resp = self.server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools_resp is not None
        names = {t["name"] for t in tools_resp["result"]["tools"]}
        self.assertEqual(
            names,
            {
                "qnx_target_status",
                "qnx_run_priority_inversion_demo",
                "qnx_capture_kernel_trace",
                "qnx_diagnose_report",
                "qnx_ci_regression_diff",
                "qnx_watch_process",
            },
        )

    def test_mcp_stdio_roundtrip_and_tool_calls(self) -> None:
        requests = [
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "qnx_target_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "qnx_run_priority_inversion_demo", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "qnx_capture_kernel_trace", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "qnx_watch_process", "arguments": {"proc_name": "qpulse_ipc_bench"}}},
            {"jsonrpc": "2.0", "id": 14, "method": "tools/call", "params": {"name": "unknown_tool", "arguments": {}}},
        ]
        stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout = io.StringIO()
        rc = self.server.serve_stdio(stdin=stdin, stdout=stdout)
        self.assertEqual(rc, 0)

        responses = [json.loads(ln) for ln in stdout.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(responses), 5)

        status_data = json.loads(responses[0]["result"]["content"][0]["text"])
        self.assertEqual(status_data["system"]["qnx_release"], "8.0.0")
        self.assertFalse(responses[0]["result"]["isError"])

        comp_data = json.loads(responses[1]["result"]["content"][0]["text"])
        self.assertGreater(comp_data["impact"]["p99_reduction_factor"], 5.0)
        self.assertEqual(comp_data["diagnosis_fixed"]["status"], "CRITICAL")
        self.assertEqual(comp_data["diagnosis_inherit"]["status"], "HEALTHY")

        trace_data = json.loads(responses[2]["result"]["content"][0]["text"])
        self.assertGreater(trace_data["dispatch_latency_us"]["samples"], 0)

        watch_data = json.loads(responses[3]["result"]["content"][0]["text"])
        self.assertEqual(watch_data["kernel_trace"]["filter"]["matched_pids"], [1470485])
        self.assertFalse(responses[3]["result"]["isError"])

        # Unknown tool returns clean MCP isError=True rather than crashing
        self.assertTrue(responses[4]["result"]["isError"])


class TestWebDashboardServer(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd, self.ctrl = create_server(TargetConfig(), bind="127.0.0.1", port=0, offline=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def _get(self, path: str) -> tuple[int, str, str]:
        with request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")

    def _post(self, path: str, body: dict) -> tuple[int, dict]:
        req = request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_static_assets_and_api_endpoints(self) -> None:
        code, ctype, html = self._get("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("QNXPulse", html)

        code_css, ctype_css, css = self._get("/styles.css")
        self.assertEqual(code_css, 200)
        self.assertIn("text/css", ctype_css)
        self.assertIn("--bg: #F7F6F3", css)

        code_js, ctype_js, js = self._get("/app.js")
        self.assertEqual(code_js, 200)
        self.assertIn("javascript", ctype_js)
        self.assertIn("EventSource", js)

        code_h, _, health_raw = self._get("/api/health")
        self.assertEqual(code_h, 200)
        self.assertTrue(json.loads(health_raw)["ok"])

        code_s, _, state_raw = self._get("/api/state")
        self.assertEqual(code_s, 200)
        state = json.loads(state_raw)
        self.assertEqual(state["source_mode"], "offline_replay")
        self.assertEqual(state["regression_gate"]["verdict"], "FAIL")

    def test_post_actions_switch_scenarios(self) -> None:
        code_inh, res_inh = self._post("/api/action/bench", {"mode": "inherit", "interference": True})
        self.assertEqual(code_inh, 200)
        self.assertEqual(res_inh["active_scenario"], "bench_inherit")
        self.assertEqual(res_inh["regression_gate"]["verdict"], "PASS")
        self.assertEqual(res_inh["diagnosis_bug"]["status"], "HEALTHY")
        self.assertEqual(res_inh["diagnosis_bug"]["health_score"], 100)

        code_fix, res_fix = self._post("/api/action/bench", {"mode": "fixed", "interference": True})
        self.assertEqual(code_fix, 200)
        self.assertEqual(res_fix["active_scenario"], "bench_fixed")
        self.assertEqual(res_fix["regression_gate"]["verdict"], "FAIL")

        code_tr, res_tr = self._post("/api/action/trace", {})
        self.assertEqual(code_tr, 200)
        self.assertEqual(res_tr["active_scenario"], "trace")

        code_w, res_w = self._post("/api/action/watch", {"proc": "qpulse_ipc_bench"})
        self.assertEqual(code_w, 200)
        self.assertEqual(res_w["active_scenario"], "watch")
        self.assertEqual(res_w["kernel_trace"]["filter"]["matched_pids"], [1470485])

        code_rm, res_rm = self._post("/api/action/resmgr", {})
        self.assertEqual(code_rm, 200)
        self.assertEqual(res_rm["active_scenario"], "resmgr")
        self.assertGreaterEqual(len(res_rm["activity_log"]), 1)

    def test_offline_watch_iosock_and_devb_populate_real_samples(self) -> None:
        code_io, res_io = self._post("/api/action/watch", {"proc": "io-sock-diag"})
        self.assertEqual(code_io, 200)
        self.assertEqual(res_io["watch_view"]["matched_pids"], [163853])
        self.assertGreaterEqual(res_io["watch_view"]["thread_count"], 5)
        self.assertGreaterEqual(res_io["kernel_trace"]["dispatch_latency_us"]["samples"], 5)
        names_io = {t["thread_name"] for t in res_io["kernel_trace"]["top_dispatch_threads"]}
        self.assertIn("pf", names_io)
        self.assertNotIn("idle_cpu_1", names_io)

        code_db, res_db = self._post("/api/action/watch", {"proc": "devb-eide"})
        self.assertEqual(code_db, 200)
        self.assertEqual(res_db["watch_view"]["matched_pids"], [20489])
        self.assertGreaterEqual(res_db["kernel_trace"]["dispatch_latency_us"]["samples"], 3)

    def test_import_artifact_json_trace_and_error_handling(self) -> None:
        # 1. Import a bench JSON report
        bug_json = (FIXTURES / "qnx8_fixed_inversion.json").read_text(encoding="utf-8")
        code_j, res_j = self._post(
            "/api/action/import", {"filename": "qnx8_fixed_inversion.json", "content": bug_json}
        )
        self.assertEqual(code_j, 200)
        self.assertEqual(res_j["source_mode"], "imported_artifact")
        self.assertEqual(res_j["active_scenario"], "import")
        self.assertEqual(res_j["regression_gate"]["verdict"], "FAIL")

        # 2. Import raw traceprinter text
        raw_trace = (FIXTURES / "sample_traceprinter.txt").read_text(encoding="utf-8")
        code_t, res_t = self._post(
            "/api/action/import",
            {"filename": "sample_traceprinter.txt", "content": raw_trace, "cycles_per_sec": 1000000000},
        )
        self.assertEqual(code_t, 200)
        self.assertEqual(res_t["kernel_trace"]["summary"]["total_events"], 14)
        self.assertEqual(res_t["diagnosis_bug"]["status"], "CRITICAL")
        self.assertEqual(res_t["diagnosis_bug"]["findings"][0]["rule_id"], "QNX-SCHED-004")

        # 3. Invalid content returns HTTP 400 with readable error
        req = request.Request(
            f"http://127.0.0.1:{self.port}/api/action/import",
            data=json.dumps({"filename": "bad.txt", "content": "not a qnx trace"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urlerror.HTTPError) as ctx:
            request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_export_snapshot_endpoint(self) -> None:
        with request.urlopen(f"http://127.0.0.1:{self.port}/api/export", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
            payload = json.loads(resp.read().decode("utf-8"))
            self.assertIn("comparison", payload)
            self.assertIn("regression_gate", payload)


if __name__ == "__main__":
    unittest.main()
