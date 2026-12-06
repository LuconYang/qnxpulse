"""Unit tests for QNX 8.0 collectors, deterministic analyzer, and CI regression gate."""

import json
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from qnxpulse.analyzer import (
    compare_regression,
    diagnose_report,
    render_regression_junit_xml,
    render_regression_markdown,
)
from qnxpulse.collectors import (
    filter_threads_for_process,
    parse_pidin_info,
    parse_pidin_threads,
    parse_slog2info,
)
from qnxpulse.trace_parser import parse_traceprinter_output

FIXTURES = Path(__file__).parent / "fixtures"

REAL_PIDIN_INFO = """\
CPU:X86_64 Release:8.0.0  FreeMem:1872MB/2047MB BootTime:Dec 05 15:06:27 UTC 2026
Processes: 21, Threads: 114
Processor1: 328366 Intel 686 F6M85S7 2797MHz FPU
Processor2: 328366 Intel 686 F6M85S7 2797MHz FPU
"""

REAL_PIDIN_THREADS = """\
     pid|tid|name              |prio|STATE
       1|  1|procnto-smp-instr |  0f|RUNNING
        |  2|                  |  0f|READY
 1470485|  1|/tmp/qpulse/qpulse_ipc_bench| 30f|REPLY
 1470485|  2|/tmp/qpulse/qpulse_ipc_bench| 12r|RECEIVE
 1470485|  3|/tmp/qpulse/qpulse_ipc_bench| 20f|RUNNING
"""


class TestCollectorsAndAnalyzer(unittest.TestCase):
    def test_parse_pidin_info_real_qnx8(self) -> None:
        info = parse_pidin_info(REAL_PIDIN_INFO)
        self.assertEqual(info["cpu_arch"], "X86_64")
        self.assertEqual(info["qnx_release"], "8.0.0")
        self.assertEqual(info["free_mem_mb"], 1872)
        self.assertEqual(info["total_mem_mb"], 2047)
        self.assertEqual(info["processes"], 21)
        self.assertEqual(info["threads"], 114)
        self.assertEqual(len(info["processors"]), 2)
        self.assertAlmostEqual(info["used_mem_pct"], 8.55, places=2)

    def test_parse_pidin_threads(self) -> None:
        parsed = parse_pidin_threads(REAL_PIDIN_THREADS)
        self.assertEqual(parsed["total_threads"], 5)
        self.assertEqual(parsed["state_histogram"]["RUNNING"], 2)
        self.assertEqual(parsed["state_histogram"]["REPLY"], 1)
        self.assertEqual(parsed["state_histogram"]["RECEIVE"], 1)
        self.assertEqual(parsed["policy_histogram"]["FIFO"], 4)
        self.assertEqual(parsed["policy_histogram"]["RR"], 1)
        self.assertEqual(parsed["top_priority_threads"][0]["priority"], 30)

        scoped = filter_threads_for_process(parsed, proc_name="qpulse_ipc_bench")
        self.assertEqual(scoped["matched_pids"], [1470485])
        self.assertEqual(scoped["thread_count"], 3)
        self.assertEqual(scoped["priority_range"], {"min": 12, "max": 30})

    def test_parse_slog2info(self) -> None:
        slog = "Dec 05 15:06:27 devb-eide INFO ready\nDec 05 15:07:01 io-sock ERROR link down\n"
        parsed = parse_slog2info(slog)
        self.assertEqual(parsed["error_count"], 1)
        self.assertEqual(parsed["warning_count"], 0)

    def test_diagnose_priority_inversion_bug(self) -> None:
        bug = json.loads((FIXTURES / "qnx8_fixed_inversion.json").read_text(encoding="utf-8"))
        diag = diagnose_report(bug)
        self.assertEqual(diag["status"], "CRITICAL")
        rule_ids = {f["rule_id"] for f in diag["findings"]}
        self.assertIn("QNX-PI-001", rule_ids)
        self.assertIn("QNX-DL-002", rule_ids)

    def test_diagnose_native_inheritance_healthy(self) -> None:
        ok = json.loads((FIXTURES / "qnx8_inherit_baseline.json").read_text(encoding="utf-8"))
        diag = diagnose_report(ok)
        self.assertEqual(diag["status"], "HEALTHY")
        self.assertEqual(diag["health_score"], 100)
        self.assertEqual(diag["findings"][0]["rule_id"], "QNX-HEALTHY")

    def test_diagnose_trace_dispatch_starvation(self) -> None:
        raw = (FIXTURES / "sample_traceprinter.txt").read_text(encoding="utf-8")
        trace = parse_traceprinter_output(raw, cycles_per_sec=1_000_000_000)
        diag = diagnose_report(trace)
        self.assertEqual(diag["status"], "CRITICAL")
        self.assertEqual(diag["findings"][0]["rule_id"], "QNX-SCHED-004")
        self.assertIn("qp_srv_low", diag["findings"][0]["evidence"])

    def test_ci_regression_gate_fail_and_pass(self) -> None:
        baseline = json.loads((FIXTURES / "qnx8_inherit_baseline.json").read_text(encoding="utf-8"))
        regressed = json.loads((FIXTURES / "qnx8_fixed_inversion.json").read_text(encoding="utf-8"))

        fail_res = compare_regression(baseline, regressed, p99_threshold_pct=20.0, max_miss_rate_pct=0.0)
        self.assertEqual(fail_res["verdict"], "FAIL")
        self.assertGreaterEqual(fail_res["failed_gate_count"], 2)
        self.assertEqual(fail_res["current_diagnosis"]["status"], "CRITICAL")

        pass_res = compare_regression(baseline, baseline, p99_threshold_pct=20.0, max_miss_rate_pct=0.0)
        self.assertEqual(pass_res["verdict"], "PASS")
        self.assertEqual(pass_res["failed_gate_count"], 0)

    def test_ci_regression_invalid_inputs_raise(self) -> None:
        with self.assertRaises(ValueError):
            compare_regression({}, {})

    def test_render_regression_markdown_and_junit_xml(self) -> None:
        baseline = json.loads((FIXTURES / "qnx8_inherit_baseline.json").read_text(encoding="utf-8"))
        regressed = json.loads((FIXTURES / "qnx8_fixed_inversion.json").read_text(encoding="utf-8"))

        fail_res = compare_regression(baseline, regressed)
        md_fail = render_regression_markdown(fail_res, title="QNX 8.0 Gate")
        self.assertIn("## QNX 8.0 Gate", md_fail)
        self.assertIn("FAIL (2 gate breaches)", md_fail)
        self.assertIn("QNX-PI-001", md_fail)
        self.assertIn("ChannelCreate(0)", md_fail)

        xml_fail = render_regression_junit_xml(fail_res)
        root_fail = ET.fromstring(xml_fail)
        self.assertEqual(root_fail.tag, "testsuite")
        self.assertEqual(root_fail.attrib["failures"], "2")
        self.assertEqual(len(root_fail.findall(".//failure")), 2)

        pass_res = compare_regression(baseline, baseline)
        md_pass = render_regression_markdown(pass_res)
        self.assertIn("`PASS`", md_pass)
        root_pass = ET.fromstring(render_regression_junit_xml(pass_res))
        self.assertEqual(root_pass.attrib["failures"], "0")


if __name__ == "__main__":
    unittest.main()
