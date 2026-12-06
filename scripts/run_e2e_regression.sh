#!/usr/bin/env bash
# QNXPulse end-to-end verification script.
# Modes:
#   ./scripts/run_e2e_regression.sh --offline   (runs anywhere with Python 3.9+, zero QNX SDP needed)
#   ./scripts/run_e2e_regression.sh --live      (builds target binaries via qcc, runs on live QNX 8.0 QEMU)
set -euo pipefail

MODE="${1:---offline}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${ROOT_DIR}/.tmp/e2e-artifacts"
mkdir -p "$OUT_DIR"

export PYTHONPATH="${ROOT_DIR}/host"

run_offline() {
  echo "=== [1/4] Running full unit & integration test suite ==="
  (cd "$ROOT_DIR" && python3 -m unittest discover -s tests -v)

  echo "=== [2/4] Verifying offline QNX .kev traceprinter parser ==="
  python3 -m qnxpulse trace \
    --file "${ROOT_DIR}/tests/fixtures/sample_traceprinter.txt" \
    --cycles-per-sec 1000000000 \
    --out "${OUT_DIR}/trace_offline.json"

  echo "=== [3/4] Verifying CI regression gate (expect FAIL=1 on bug, PASS=0 on baseline) ==="
  set +e
  python3 -m qnxpulse diff \
    "${ROOT_DIR}/tests/fixtures/qnx8_inherit_baseline.json" \
    "${ROOT_DIR}/tests/fixtures/qnx8_fixed_inversion.json" \
    --out "${OUT_DIR}/diff_fail.json"
  RC_FAIL=$?
  set -e
  if [ "$RC_FAIL" -ne 1 ]; then
    echo "[ERROR] Expected exit code 1 for regressed priority-inversion run, got ${RC_FAIL}" >&2
    exit 1
  fi
  python3 -m qnxpulse diff \
    "${ROOT_DIR}/tests/fixtures/qnx8_inherit_baseline.json" \
    "${ROOT_DIR}/tests/fixtures/qnx8_inherit_baseline.json" \
    --out "${OUT_DIR}/diff_pass.json"

  echo "=== [4/4] Verifying stdio MCP Server JSON-RPC 2.0 roundtrip ==="
  printf '%s\n%s\n%s\n' \
    '{"jsonrpc":"2.0","id":1,"method":"initialize"}' \
    '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
    '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"qnx_run_priority_inversion_demo","arguments":{}}}' \
    | python3 -m qnxpulse mcp --offline > "${OUT_DIR}/mcp_roundtrip.jsonl"
  python3 -c '
import json, sys
lines = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
assert len(lines) == 3, f"expected 3 responses, got {len(lines)}"
assert lines[0]["result"]["serverInfo"]["name"] == "qnxpulse"
assert len(lines[1]["result"]["tools"]) == 6
payload = json.loads(lines[2]["result"]["content"][0]["text"])
assert payload["impact"]["p99_reduction_factor"] > 5.0
print("[OK] MCP Server verified: 6 tools, P99 reduction factor =", payload["impact"]["p99_reduction_factor"])
' "${OUT_DIR}/mcp_roundtrip.jsonl"

  echo "=== [SUCCESS] Offline E2E verification passed. Artifacts saved in ${OUT_DIR} ==="
}

run_live() {
  if ! command -v qcc >/dev/null 2>&1; then
    if [ -f "$HOME/qnx800/qnxsdp-env.sh" ]; then
      # shellcheck disable=SC1091
      source "$HOME/qnx800/qnxsdp-env.sh"
    else
      echo "[ERROR] qcc not found. Source ~/qnx800/qnxsdp-env.sh first." >&2
      exit 1
    fi
  fi

  SSH_KEY="${QNX_TARGET_SSH_KEY:-$HOME/.ssh/id_ed25519_qnx_target}"
  SSH_PORT="${QNX_SSH_PORT:-2222}"
  QCONN_PORT="${QNX_QCONN_PORT:-8000}"

  echo "=== [1/6] Cross-compiling QNX 8.0 target tools for x86_64 & aarch64le ==="
  (cd "$ROOT_DIR" && make target-all)

  echo "=== [2/6] Ensuring KVM-accelerated QNX 8.0 QEMU target is running ==="
  "${ROOT_DIR}/scripts/setup_qemu_target.sh" start

  echo "=== [3/6] Deploying x86_64 QNX 8.0 binaries to target /tmp/qpulse ==="
  ssh -i "$SSH_KEY" -p "$SSH_PORT" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    root@127.0.0.1 "mkdir -p /tmp/qpulse"
  scp -q -i "$SSH_KEY" -P "$SSH_PORT" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    "${ROOT_DIR}/target/build/x86_64/qpulse_ipc_bench" \
    "${ROOT_DIR}/target/build/x86_64/qpulse_resmgr" \
    "${ROOT_DIR}/target/build/x86_64/qpulse_jitter_load" \
    root@127.0.0.1:/tmp/qpulse/

  echo "=== [4/6] Collecting live target health (SSH + qconn + pidin) ==="
  python3 -m qnxpulse status --ssh-port "$SSH_PORT" --qconn-port "$QCONN_PORT" --key "$SSH_KEY" \
    --out "${OUT_DIR}/live_status.json"

  echo "=== [5/6] Running live Priority Inversion (+ crime-scene .kev) + /dev/qpulse + arbitrary process watch ==="
  python3 -m qnxpulse bench --mode compare --raw-samples --with-trace \
    --ssh-port "$SSH_PORT" --qconn-port "$QCONN_PORT" --key "$SSH_KEY" \
    --out "${OUT_DIR}/live_compare.json"
  python3 -m qnxpulse bench --resmgr --mode inherit --interference \
    --ssh-port "$SSH_PORT" --qconn-port "$QCONN_PORT" --key "$SSH_KEY" \
    --out "${OUT_DIR}/live_resmgr_inherit.json"
  python3 -m qnxpulse watch --proc io-sock-diag \
    --ssh-port "$SSH_PORT" --qconn-port "$QCONN_PORT" --key "$SSH_KEY" \
    --out "${OUT_DIR}/live_watch_iosock.json"

  echo "=== [6/6] Running CI regression gate against live captured JSON ==="
  python3 -c '
import json, sys
comp = json.load(open(sys.argv[1]))
json.dump(comp["native_inheritance_fix"], open(sys.argv[2], "w"), indent=2)
json.dump(comp["fixed_priority_bug"], open(sys.argv[3], "w"), indent=2)
' "${OUT_DIR}/live_compare.json" "${OUT_DIR}/live_baseline.json" "${OUT_DIR}/live_bug.json"

  set +e
  python3 -m qnxpulse diff "${OUT_DIR}/live_baseline.json" "${OUT_DIR}/live_bug.json" \
    --out "${OUT_DIR}/live_diff.json"
  RC_LIVE=$?
  set -e
  if [ "$RC_LIVE" -ne 1 ]; then
    echo "[ERROR] Expected live CI regression gate to return exit code 1, got ${RC_LIVE}" >&2
    exit 1
  fi
  echo "=== [SUCCESS] Full live QNX 8.0 E2E regression passed! Artifacts in ${OUT_DIR} ==="
}

case "$MODE" in
  --offline) run_offline ;;
  --live)    run_live ;;
  *)
    echo "Usage: $0 [--offline | --live]" >&2
    exit 2
    ;;
esac
