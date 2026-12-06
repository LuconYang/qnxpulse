"""Unit tests for QNX 8.0 traceprinter event stream parser."""

import unittest
from pathlib import Path

from qnxpulse.trace_parser import parse_traceprinter_output, summarize_latencies

FIXTURES = Path(__file__).parent / "fixtures"


class TestTraceParser(unittest.TestCase):
    def test_parse_sample_traceprinter_dispatch_and_names(self) -> None:
        raw = (FIXTURES / "sample_traceprinter.txt").read_text(encoding="utf-8")
        # Use 1,000,000,000 cycles/sec (1 GHz -> 1 cycle = 1 ns) for exact arithmetic verification.
        parsed = parse_traceprinter_output(raw, cycles_per_sec=1_000_000_000)

        self.assertEqual(parsed["header"]["version"], "2.01")
        self.assertEqual(parsed["header"]["cycles_per_sec"], 1_000_000_000)
        self.assertEqual(parsed["header"]["cycles_per_sec_source"], "target_syspage")

        sm = parsed["summary"]
        self.assertEqual(sm["total_events"], 14)
        self.assertEqual(sm["interrupt_events"], 1)
        self.assertEqual(sm["ipi_events"], 1)
        self.assertEqual(sm["ipc_events"], 2)
        self.assertEqual(sm["cpu_switches"], {"CPU:01": 3})

        # Two paired THREADY -> THRUNNING samples:
        # 1) tid:2 (qp_srv_low): 0x400000 - 0x1000 = 0x3FF000 = 4,190,208 cycles -> 4190.208 us
        # 2) tid:1 (qp_cli_high): 0x405700 - 0x405000 = 0x700 = 1,792 cycles -> 1.792 us
        dl = parsed["dispatch_latency_us"]
        self.assertEqual(dl["samples"], 2)
        self.assertAlmostEqual(dl["min"], 1.792, places=3)
        self.assertAlmostEqual(dl["max"], 4190.208, places=3)

        top = parsed["top_dispatch_threads"]
        self.assertEqual(top[0]["proc_name"], "qpulse_ipc_bench")
        self.assertEqual(top[0]["thread_name"], "qp_srv_low")
        self.assertAlmostEqual(top[0]["max_us"], 4190.208, places=3)

        # Verify process name resolution in IPC hotspots
        self.assertEqual(parsed["top_ipc_processes"][0]["proc_name"], "qpulse_ipc_bench")
        self.assertEqual(parsed["top_ipc_processes"][0]["ipc_events"], 2)

    def test_empty_and_malformed_input(self) -> None:
        parsed = parse_traceprinter_output("not a trace\nt:badline\n")
        self.assertEqual(parsed["summary"]["total_events"], 0)
        self.assertEqual(parsed["dispatch_latency_us"]["samples"], 0)
        self.assertEqual(parsed["top_dispatch_threads"], [])

    def test_summarize_latencies_empty(self) -> None:
        self.assertEqual(summarize_latencies([])["samples"], 0)

    def test_excludes_kernel_idle_threads_from_dispatch_latency(self) -> None:
        raw = "\n".join(
            [
                "t:0x000100 CPU:00 PROCESS         :PROCCREATE_NAME    ppid:0 pid:1 name:/proc/boot/procnto-smp-instr",
                "t:0x000200 CPU:00 PROCESS         :PROCTHREAD_NAME    pid:1 tid:1 name:idle_cpu_0",
                "t:0x001000 CPU:00 THREAD          :THREADY            pid:1 tid:1",
                "t:0x900000 CPU:00 THREAD          :THRUNNING          pid:1 tid:1",
            ]
        )
        parsed = parse_traceprinter_output(raw, cycles_per_sec=1_000_000_000)
        self.assertEqual(parsed["dispatch_latency_us"]["samples"], 0)
        self.assertEqual(parsed["top_dispatch_threads"], [])

    def test_filter_trace_by_process_substring(self) -> None:
        raw = (FIXTURES / "sample_traceprinter.txt").read_text(encoding="utf-8")
        scoped = parse_traceprinter_output(
            raw, cycles_per_sec=1_000_000_000, filter_proc_substr="qpulse_ipc_bench"
        )
        self.assertEqual(scoped["filter"]["matched_pids"], [1470485])
        self.assertEqual(scoped["dispatch_latency_us"]["samples"], 2)

        none_matched = parse_traceprinter_output(
            raw, cycles_per_sec=1_000_000_000, filter_proc_substr="nonexistent_proc"
        )
        self.assertEqual(none_matched["filter"]["matched_pids"], [])
        self.assertEqual(none_matched["dispatch_latency_us"]["samples"], 0)


if __name__ == "__main__":
    unittest.main()
