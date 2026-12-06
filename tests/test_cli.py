"""CLI end-to-end offline tests for QNXPulse."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from qnxpulse.cli import main

FIXTURES = Path(__file__).parent / "fixtures"


class TestCLI(unittest.TestCase):
    def test_cli_trace_offline_file(self) -> None:
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            out_json = str(Path(tmp) / "trace_out.json")
            with redirect_stdout(buf):
                rc = main(
                    [
                        "trace",
                        "--file",
                        str(FIXTURES / "sample_traceprinter.txt"),
                        "--cycles-per-sec",
                        "1000000000",
                        "--out",
                        out_json,
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["summary"]["total_events"], 14)
            self.assertEqual(data["diagnosis"]["status"], "CRITICAL")
            self.assertTrue(Path(out_json).exists())

    def test_cli_diff_exit_codes(self) -> None:
        base = str(FIXTURES / "qnx8_inherit_baseline.json")
        bug = str(FIXTURES / "qnx8_fixed_inversion.json")

        buf_fail = io.StringIO()
        with redirect_stdout(buf_fail):
            rc_fail = main(["diff", base, bug])
        self.assertEqual(rc_fail, 1)
        self.assertIn("CI Regression Gate: FAIL", buf_fail.getvalue())
        self.assertIn("QNX-PI-001", buf_fail.getvalue())

        buf_pass = io.StringIO()
        with redirect_stdout(buf_pass):
            rc_pass = main(["diff", base, base, "--json"])
        self.assertEqual(rc_pass, 0)
        self.assertEqual(json.loads(buf_pass.getvalue())["verdict"], "PASS")

    def test_cli_watch_offline_trace_file(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(
                [
                    "watch",
                    "--proc",
                    "qpulse_ipc_bench",
                    "--trace-file",
                    str(FIXTURES / "sample_traceprinter.txt"),
                    "--cycles-per-sec",
                    "1000000000",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["process"]["matched_pids"], [1470485])
        self.assertEqual(data["diagnosis"]["status"], "CRITICAL")


if __name__ == "__main__":
    unittest.main()
