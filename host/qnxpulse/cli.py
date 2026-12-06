"""Unified CLI for QNXPulse (QNX 8.0 Real-Time Microkernel Host Tool)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .analyzer import (
    compare_regression,
    diagnose_report,
    render_regression_junit_xml,
    render_regression_markdown,
)
from .collectors import (
    capture_and_parse_trace,
    collect_system_status,
    run_ipc_bench,
    run_ipc_bench_with_trace,
    run_priority_inversion_comparison,
    run_resmgr_experiment,
    watch_process,
)
from .mcp_server import QNXPulseMCPServer
from .target_conn import TargetConfig, TargetConnection, TargetConnectionError
from .trace_parser import parse_traceprinter_output
from .web_server import create_server


def _write_json(path: str | None, data: dict[str, Any]) -> None:
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _add_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default="127.0.0.1", help="QNX target host (default: 127.0.0.1)")
    parser.add_argument("--ssh-port", type=int, default=2222, help="Target SSH port (default: 2222)")
    parser.add_argument("--qconn-port", type=int, default=8000, help="Target qconn port (default: 8000)")
    parser.add_argument("--user", default="root", help="Target SSH username (default: root)")
    parser.add_argument(
        "--key", default="~/.ssh/id_ed25519_qnx_target", help="SSH private key path"
    )
    parser.add_argument(
        "--remote-bin-dir", default="/tmp/qpulse", help="Directory containing qpulse target binaries"
    )


def _conn_from_args(args: argparse.Namespace) -> TargetConnection:
    cfg = TargetConfig(
        host=args.host,
        ssh_port=args.ssh_port,
        qconn_port=args.qconn_port,
        user=args.user,
        key_path=args.key,
        remote_bin_dir=args.remote_bin_dir,
    )
    return TargetConnection(cfg)


def _print_diagnosis(diag: dict[str, Any]) -> None:
    print(f"\nDiagnosis: {diag['status']} (score={diag['health_score']}/100)")
    for f in diag["findings"]:
        print(f"  [{f['severity']}] {f['rule_id']} -- {f['title']}")
        print(f"    Evidence : {f['evidence']}")
        print(f"    Fix      : {f['qnx_fix']}")


def cmd_status(args: argparse.Namespace) -> int:
    conn = _conn_from_args(args)
    data = collect_system_status(conn)
    diag = diagnose_report(data)
    data["diagnosis"] = diag
    _write_json(args.out, data)

    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    sys_info = data["system"]
    qc = data["qconn"]
    print(f"QNX Target  : {data['uname']}")
    print(
        f"qconn       : {'OK' if qc['valid_qconn'] else 'UNREACHABLE'} "
        f"({qc['host']}:{qc['port']}, rtt={qc['rtt_ms']}ms, banner={qc['banner']!r})"
    )
    print(
        f"System      : CPU={sys_info['cpu_arch']} Release={sys_info['qnx_release']} "
        f"Mem={sys_info['free_mem_mb']}/{sys_info['total_mem_mb']}MB free "
        f"Procs={sys_info['processes']} Threads={sys_info['threads']}"
    )
    print(f"States      : {data['threads']['state_histogram']}")
    if data["resmgr_dev_qpulse"]:
        rm = data["resmgr_dev_qpulse"]
        print(
            f"/dev/qpulse : ACTIVE pid={rm['pid']} mode={rm['channel_mode']} "
            f"devctl={rm['devctl_count']} avg_svc={rm['avg_service_us']}us"
        )
    else:
        print("/dev/qpulse : not mounted")
    _print_diagnosis(diag)
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    conn = _conn_from_args(args)
    report = collect_system_status(conn)
    bench = run_ipc_bench(
        conn,
        mode=args.mode,
        iterations=args.iterations,
        work_us=args.work_us,
        period_us=args.period_us,
        interference=args.interference,
        cpu=args.cpu,
        deadline_us=args.deadline_us,
        raw_samples=args.raw_samples,
    )
    report["ipc_bench"] = bench
    if args.trace:
        report["kernel_trace"] = capture_and_parse_trace(
            conn, buffers=args.buffers, cycles_per_sec=bench.get("cycles_per_sec")
        )
    report["diagnosis"] = diagnose_report(report)
    _write_json(args.out, report)

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    lat = bench["latency_us"]
    pr = bench["priorities"]
    print(
        f"QNX {bench['release']} IPC Bench ({bench['mode']}, interference={bench['interference']}): "
        f"prio {pr['server_base']}->{pr['server_observed_max']} (client={pr['client_high']})"
    )
    print(
        f"  Latency (us): min={lat['min']:.2f}  p50={lat['p50']:.2f}  "
        f"p95={lat['p95']:.2f}  p99={lat['p99']:.2f}  max={lat['max']:.2f}"
    )
    print(
        f"  Deadline    : {bench['deadline_misses']}/{bench['config']['iterations']} misses "
        f"({bench['deadline_miss_rate_pct']:.2f}%, limit={bench['config']['deadline_us']} us)"
    )
    if "kernel_trace" in report:
        kt = report["kernel_trace"]
        dl = kt["dispatch_latency_us"]
        print(
            f"  Kernel Trace: {kt['summary']['total_events']} events, "
            f"dispatch p50={dl['p50']:.2f}us p99={dl['p99']:.2f}us max={dl['max']:.2f}us"
        )
    _print_diagnosis(report["diagnosis"])
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    conn = _conn_from_args(args)
    if args.resmgr:
        res = run_resmgr_experiment(
            conn,
            fixed_priority=(args.mode == "fixed"),
            interference=args.interference,
            iterations=args.iterations,
            work_us=args.work_us,
            period_us=args.period_us,
            cpu=args.cpu,
            deadline_us=args.deadline_us,
        )
        res["diagnosis"] = diagnose_report(res)
        _write_json(args.out, res)
        if args.json:
            print(json.dumps(res, indent=2))
            return 0
        cb = res["client_bench"]
        lat = cb["latency_us"]
        print(
            f"/dev/qpulse ({res['mode']}, interference={res['interference']}): "
            f"prio {cb['server_base_prio']}->{cb['server_observed_cur_prio_max']} | "
            f"p50={lat['p50']:.2f}us p99={lat['p99']:.2f}us miss={cb['deadline_miss_rate_pct']:.2f}%"
        )
        _print_diagnosis(res["diagnosis"])
        return 0

    if args.mode == "compare":
        comp = run_priority_inversion_comparison(
            conn,
            iterations=args.iterations,
            work_us=args.work_us,
            period_us=args.period_us,
            deadline_us=args.deadline_us,
            cpu=args.cpu,
            raw_samples=args.raw_samples,
            with_trace=args.with_trace,
        )
        bug_payload = dict(comp["fixed_priority_bug"])
        if "kernel_trace" in comp:
            bug_payload = {"ipc_bench": comp["fixed_priority_bug"], "kernel_trace": comp["kernel_trace"]}
        comp["diagnosis_fixed"] = diagnose_report(bug_payload)
        comp["diagnosis_inherit"] = diagnose_report(comp["native_inheritance_fix"])
        _write_json(args.out, comp)
        if args.json:
            print(json.dumps(comp, indent=2))
            return 0
        fb = comp["fixed_priority_bug"]
        ib = comp["native_inheritance_fix"]
        imp = comp["impact"]
        print("=== QNX 8.0 Priority Inversion vs Native Inheritance Comparison ===")
        print(
            f"  [FIXED BUG]   prio {fb['priorities']['server_base']}->{fb['priorities']['server_observed_max']} | "
            f"p50={fb['latency_us']['p50']:.2f}us  p99={fb['latency_us']['p99']:.2f}us  "
            f"miss={fb['deadline_miss_rate_pct']:.2f}%"
        )
        print(
            f"  [INHERIT FIX] prio {ib['priorities']['server_base']}->{ib['priorities']['server_observed_max']} | "
            f"p50={ib['latency_us']['p50']:.2f}us  p99={ib['latency_us']['p99']:.2f}us  "
            f"miss={ib['deadline_miss_rate_pct']:.2f}%"
        )
        print(
            f"  Impact      : P99 reduced {imp['p99_reduction_factor']}x "
            f"(saved {imp['p99_saved_us']:.2f} us), "
            f"deadline miss {imp['miss_rate_before_pct']:.2f}% -> {imp['miss_rate_after_pct']:.2f}%"
        )
        if "kernel_trace" in comp:
            kt = comp["kernel_trace"]
            dl = kt["dispatch_latency_us"]
            print(
                f"  Crime .kev  : {kt['summary']['total_events']} events, "
                f"filtered dispatch n={dl['samples']} p50={dl['p50']:.2f}us p99={dl['p99']:.2f}us max={dl['max']:.2f}us"
            )
        _print_diagnosis(comp["diagnosis_fixed"])
        return 0

    if args.with_trace:
        paired = run_ipc_bench_with_trace(
            conn,
            mode=args.mode,
            iterations=args.iterations,
            work_us=args.work_us,
            period_us=args.period_us,
            interference=args.interference,
            cpu=args.cpu,
            deadline_us=args.deadline_us,
            raw_samples=args.raw_samples,
        )
        paired["diagnosis"] = diagnose_report(paired)
        _write_json(args.out, paired)
        if args.json:
            print(json.dumps(paired, indent=2))
            return 0
        lat = paired["ipc_bench"]["latency_us"]
        dl = paired["kernel_trace"]["dispatch_latency_us"]
        print(
            f"IPC Bench + Crime .kev ({args.mode}, interference={args.interference}): "
            f"p50={lat['p50']:.2f}us p99={lat['p99']:.2f}us | "
            f"dispatch p99={dl['p99']:.2f}us max={dl['max']:.2f}us (n={dl['samples']})"
        )
        _print_diagnosis(paired["diagnosis"])
        return 0

    res = run_ipc_bench(
        conn,
        mode=args.mode,
        iterations=args.iterations,
        work_us=args.work_us,
        period_us=args.period_us,
        interference=args.interference,
        cpu=args.cpu,
        deadline_us=args.deadline_us,
        raw_samples=args.raw_samples,
    )
    res["diagnosis"] = diagnose_report(res)
    _write_json(args.out, res)
    if args.json:
        print(json.dumps(res, indent=2))
        return 0
    lat = res["latency_us"]
    print(
        f"IPC Bench ({res['mode']}, interference={res['interference']}): "
        f"p50={lat['p50']:.2f}us p95={lat['p95']:.2f}us p99={lat['p99']:.2f}us "
        f"max={lat['max']:.2f}us miss={res['deadline_miss_rate_pct']:.2f}%"
    )
    _print_diagnosis(res["diagnosis"])
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8", errors="replace")
        parsed = parse_traceprinter_output(text, cycles_per_sec=args.cycles_per_sec)
    else:
        conn = _conn_from_args(args)
        parsed = capture_and_parse_trace(
            conn, buffers=args.buffers, cycles_per_sec=args.cycles_per_sec
        )

    parsed["diagnosis"] = diagnose_report(parsed)
    _write_json(args.out, parsed)

    if args.json:
        print(json.dumps(parsed, indent=2))
        return 0

    sm = parsed["summary"]
    dl = parsed["dispatch_latency_us"]
    print(
        f"QNX Kernel Trace: {sm['total_events']} events over {sm['trace_duration_ms']:.2f} ms "
        f"(CPU switches={sm['cpu_switches']}, INTR={sm['interrupt_events']}, IPI={sm['ipi_events']}, IPC={sm['ipc_events']})"
    )
    print(
        f"Dispatch Latency (THREADY->THRUNNING, n={dl['samples']}): "
        f"min={dl['min']:.2f}us  p50={dl['p50']:.2f}us  p95={dl['p95']:.2f}us  "
        f"p99={dl['p99']:.2f}us  max={dl['max']:.2f}us"
    )
    if parsed["top_dispatch_threads"]:
        print("Top Dispatch Latency Threads:")
        for t in parsed["top_dispatch_threads"][:5]:
            print(
                f"  - {t['proc_name']}/{t['thread_name']} (pid={t['pid']}, tid={t['tid']}): "
                f"p50={t['p50_us']:.2f}us p99={t['p99_us']:.2f}us max={t['max_us']:.2f}us (n={t['samples']})"
            )
    _print_diagnosis(parsed["diagnosis"])
    return 0


def _write_text(path: str | None, content: str, append: bool = False) -> None:
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with p.open(mode, encoding="utf-8") as fh:
        if append and p.exists() and p.stat().st_size > 0:
            fh.write("\n")
        fh.write(content)


def cmd_diff(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    current = json.loads(Path(args.current).read_text(encoding="utf-8"))
    result = compare_regression(
        baseline,
        current,
        p99_threshold_pct=args.p99_threshold,
        max_miss_rate_pct=args.max_miss_rate,
        dispatch_p99_threshold_pct=args.dispatch_p99_threshold,
    )
    _write_json(args.out, result)
    if args.markdown_out:
        md = render_regression_markdown(result, title=args.title)
        _write_text(args.markdown_out, md, append=args.markdown_append)
    if args.junit_out:
        junit_xml = render_regression_junit_xml(result)
        _write_text(args.junit_out, junit_xml, append=False)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"=== QNXPulse CI Regression Gate: {result['verdict']} ===")
        for chk in result["checks"]:
            tag = "PASS" if chk["passed"] else "FAIL"
            gate_lbl = "GATE" if chk["gate"] else "INFO"
            print(
                f"  [{tag}][{gate_lbl}] {chk['metric']:26s} "
                f"base={chk['baseline']:9.2f}  cur={chk['current']:9.2f}  "
                f"delta={chk['delta_pct']:+7.2f}%  ({chk['limit']})"
            )
        _print_diagnosis(result["current_diagnosis"])

    return 0 if result["verdict"] == "PASS" else 1


def cmd_serve(args: argparse.Namespace) -> int:
    cfg = TargetConfig(
        host=args.host,
        ssh_port=args.ssh_port,
        qconn_port=args.qconn_port,
        user=args.user,
        key_path=args.key,
        remote_bin_dir=args.remote_bin_dir,
    )
    server, _ = create_server(cfg, bind=args.bind, port=args.port, offline=args.offline)
    mode_lbl = "offline replay (verified QNX 8.0 captures)" if args.offline else f"live target {args.host}:{args.ssh_port}"
    print(f"QNXPulse Dashboard listening on http://{args.bind}:{args.port} [{mode_lbl}]")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down QNXPulse Dashboard.")
    finally:
        server.server_close()
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    if not args.proc and args.pid is None:
        raise ValueError("Provide --proc <name> or --pid <pid> to watch a QNX process.")

    if args.trace_file:
        text = Path(args.trace_file).read_text(encoding="utf-8", errors="replace")
        filter_pids = {args.pid} if args.pid is not None else None
        trace = parse_traceprinter_output(
            text,
            cycles_per_sec=args.cycles_per_sec,
            filter_pids=filter_pids,
            filter_proc_substr=args.proc,
        )
        data: dict[str, Any] = {
            "mode": "offline_trace_watch",
            "process": {
                "query": {"proc_name": args.proc, "pid": args.pid},
                "matched_pids": trace.get("filter", {}).get("matched_pids", []),
                "thread_count": len(trace.get("top_dispatch_threads", [])),
            },
            "kernel_trace": trace,
        }
    else:
        conn = _conn_from_args(args)
        data = watch_process(
            conn,
            proc_name=args.proc,
            pid=args.pid,
            capture_trace=not args.no_trace,
            buffers=args.buffers,
        )

    data["diagnosis"] = diagnose_report(data)
    _write_json(args.out, data)

    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    pv = data["process"]
    print(
        f"Watched Process: query={pv['query']} matched_pids={pv['matched_pids']} "
        f"threads={pv['thread_count']}"
    )
    if pv.get("state_histogram"):
        print(
            f"  States={pv['state_histogram']} Policies={pv.get('policy_histogram')} "
            f"PrioRange={pv.get('priority_range')}"
        )
    if "kernel_trace" in data:
        kt = data["kernel_trace"]
        dl = kt["dispatch_latency_us"]
        print(
            f"  Scoped Dispatch (THREADY->THRUNNING, n={dl['samples']}): "
            f"p50={dl['p50']:.2f}us p99={dl['p99']:.2f}us max={dl['max']:.2f}us"
        )
        for t in kt["top_dispatch_threads"][:5]:
            print(
                f"    - {t['proc_name']}/{t['thread_name']} (pid={t['pid']}, tid={t['tid']}): "
                f"p50={t['p50_us']:.2f}us p99={t['p99_us']:.2f}us max={t['max_us']:.2f}us (n={t['samples']})"
            )
    _print_diagnosis(data["diagnosis"])
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    cfg = TargetConfig(
        host=args.host,
        ssh_port=args.ssh_port,
        qconn_port=args.qconn_port,
        user=args.user,
        key_path=args.key,
        remote_bin_dir=args.remote_bin_dir,
    )
    server = QNXPulseMCPServer(cfg, offline=args.offline)
    return server.serve_stdio()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qnxpulse",
        description="QNXPulse -- Real-Time Microkernel Telemetry, Trace Profiler & Regression Gate for QNX 8.0",
    )
    parser.add_argument("--version", action="version", version=f"qnxpulse {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # status
    p_st = sub.add_parser("status", help="Inspect live QNX 8.0 target health (SSH + qconn + pidin)")
    _add_target_args(p_st)
    p_st.add_argument("--out", help="Write JSON output to file")
    p_st.add_argument("--json", action="store_true", help="Print JSON to stdout")
    p_st.set_defaults(func=cmd_status)

    # collect
    p_co = sub.add_parser("collect", help="Collect full telemetry + IPC benchmark + optional .kev trace")
    _add_target_args(p_co)
    p_co.add_argument("--mode", choices=["inherit", "fixed"], default="inherit")
    p_co.add_argument("--iterations", type=int, default=150)
    p_co.add_argument("--work-us", type=int, default=150)
    p_co.add_argument("--period-us", type=int, default=600)
    p_co.add_argument("--cpu", type=int, default=1)
    p_co.add_argument("--deadline-us", type=float, default=500.0)
    p_co.add_argument("--interference", action="store_true")
    p_co.add_argument("--raw-samples", action="store_true")
    p_co.add_argument("--trace", action="store_true", help="Also capture tracelogger .kev trace")
    p_co.add_argument("--buffers", type=int, default=1)
    p_co.add_argument("--out", help="Write JSON report to file")
    p_co.add_argument("--json", action="store_true")
    p_co.set_defaults(func=cmd_collect)

    # bench
    p_bn = sub.add_parser("bench", help="Run QNX 8.0 IPC / priority-inversion or /dev/qpulse benchmarks")
    _add_target_args(p_bn)
    p_bn.add_argument("--mode", choices=["inherit", "fixed", "compare"], default="compare")
    p_bn.add_argument("--resmgr", action="store_true", help="Benchmark /dev/qpulse resource manager devctl")
    p_bn.add_argument("--iterations", type=int, default=150)
    p_bn.add_argument("--work-us", type=int, default=150)
    p_bn.add_argument("--period-us", type=int, default=600)
    p_bn.add_argument("--cpu", type=int, default=1)
    p_bn.add_argument("--deadline-us", type=float, default=500.0)
    p_bn.add_argument("--interference", action="store_true")
    p_bn.add_argument("--raw-samples", action="store_true")
    p_bn.add_argument(
        "--with-trace",
        action="store_true",
        help="Capture concurrent tracelogger .kev during the fixed-priority benchmark to record the preemption crime scene",
    )
    p_bn.add_argument("--out", help="Write JSON report to file")
    p_bn.add_argument("--json", action="store_true")
    p_bn.set_defaults(func=cmd_bench)

    # trace
    p_tr = sub.add_parser("trace", help="Capture live QNX .kev trace or parse offline traceprinter text")
    _add_target_args(p_tr)
    p_tr.add_argument("--file", help="Parse an offline `traceprinter -n -v` text file")
    p_tr.add_argument("--buffers", type=int, default=1, help="tracelogger buffer count")
    p_tr.add_argument("--cycles-per-sec", type=int, default=None, help="Override target cycles_per_sec")
    p_tr.add_argument("--out", help="Write parsed JSON to file")
    p_tr.add_argument("--json", action="store_true")
    p_tr.set_defaults(func=cmd_trace)

    # diff
    p_df = sub.add_parser("diff", help="CI latency regression gate comparing baseline vs current JSON")
    p_df.add_argument("baseline", help="Path to baseline JSON report")
    p_df.add_argument("current", help="Path to current JSON report")
    p_df.add_argument("--p99-threshold", type=float, default=20.0, help="Max allowed P99 regression %%")
    p_df.add_argument("--max-miss-rate", type=float, default=0.0, help="Max allowed deadline miss rate %%")
    p_df.add_argument("--dispatch-p99-threshold", type=float, default=30.0)
    p_df.add_argument("--out", help="Write diff JSON to file")
    p_df.add_argument(
        "--markdown-out",
        help="Write GitHub Flavored Markdown summary (e.g. $GITHUB_STEP_SUMMARY)",
    )
    p_df.add_argument(
        "--markdown-append",
        action="store_true",
        help="Append to --markdown-out instead of overwriting",
    )
    p_df.add_argument("--junit-out", help="Write standard JUnit XML report for CI test viewers")
    p_df.add_argument(
        "--title",
        default="QNXPulse CI Latency Regression Gate",
        help="Heading title used in --markdown-out",
    )
    p_df.add_argument("--json", action="store_true")
    p_df.set_defaults(func=cmd_diff)

    # serve
    p_sv = sub.add_parser("serve", help="Start built-in real-time HTTP + SSE diagnostic web dashboard")
    _add_target_args(p_sv)
    p_sv.add_argument("--bind", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_sv.add_argument("--port", type=int, default=8765, help="HTTP port (default: 8765)")
    p_sv.add_argument(
        "--offline",
        action="store_true",
        help="Replay verified QNX 8.0 KVM capture snapshots without a live target",
    )
    p_sv.set_defaults(func=cmd_serve)

    # watch (zero-instrumentation arbitrary QNX 8.0 process profiling)
    p_wa = sub.add_parser(
        "watch", help="Zero-instrumentation profiling of any running QNX 8.0 process by name or PID"
    )
    _add_target_args(p_wa)
    p_wa.add_argument("--proc", help="Process name substring (e.g. io-sock-diag, devb-eide, qpulse_resmgr)")
    p_wa.add_argument("--pid", type=int, default=None, help="Specific target PID")
    p_wa.add_argument("--no-trace", action="store_true", help="Skip tracelogger .kev capture")
    p_wa.add_argument("--buffers", type=int, default=1)
    p_wa.add_argument("--trace-file", help="Optional offline traceprinter text dump to filter by process")
    p_wa.add_argument("--cycles-per-sec", type=int, default=None)
    p_wa.add_argument("--out", help="Write JSON report to file")
    p_wa.add_argument("--json", action="store_true")
    p_wa.set_defaults(func=cmd_watch)

    # mcp
    p_mcp = sub.add_parser("mcp", help="Run zero-dependency stdio MCP Server for AI coding assistants")
    _add_target_args(p_mcp)
    p_mcp.add_argument(
        "--offline",
        action="store_true",
        help="Serve verified QNX 8.0 snapshots offline without requiring a live target",
    )
    p_mcp.set_defaults(func=cmd_mcp)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except TargetConnectionError as exc:
        print(f"[ERROR] Target connection failed: {exc}", file=sys.stderr)
        return 2
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
