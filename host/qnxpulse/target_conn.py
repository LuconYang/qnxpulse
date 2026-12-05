"""Dual-channel (SSH + qconn) target connectivity for QNX 8.0 QEMU / hardware targets."""

from __future__ import annotations

import os
import socket
import subprocess
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TargetConfig:
    """Connection parameters for a QNX 8.0 target."""

    host: str = "127.0.0.1"
    ssh_port: int = 2222
    qconn_port: int = 8000
    user: str = "root"
    key_path: str = "~/.ssh/id_ed25519_qnx_target"
    remote_bin_dir: str = "/tmp/qpulse"
    timeout_sec: int = 30

    def expanded_key_path(self) -> str:
        return os.path.expanduser(self.key_path)


class TargetConnectionError(RuntimeError):
    """Raised when SSH, SCP, or qconn communication with the QNX target fails."""


class TargetConnection:
    """Manages SSH command execution, SCP file transfer, and qconn TCP health probes."""

    def __init__(self, config: TargetConfig) -> None:
        self.config = config

    def _ssh_base_cmd(self) -> list[str]:
        cmd = [
            "ssh",
            "-p",
            str(self.config.ssh_port),
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "LogLevel=ERROR",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
        ]
        key = self.config.expanded_key_path()
        if key and os.path.exists(key):
            cmd.extend(["-i", key])
        cmd.append(f"{self.config.user}@{self.config.host}")
        return cmd

    def _scp_base_cmd(self) -> list[str]:
        cmd = [
            "scp",
            "-q",
            "-P",
            str(self.config.ssh_port),
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "LogLevel=ERROR",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
        ]
        key = self.config.expanded_key_path()
        if key and os.path.exists(key):
            cmd.extend(["-i", key])
        return cmd

    def run_ssh(self, remote_cmd: str, timeout: int | None = None) -> str:
        """Execute a command on the QNX 8.0 target via SSH and return stdout."""
        eff_timeout = timeout or self.config.timeout_sec
        cmd = self._ssh_base_cmd() + [remote_cmd]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=eff_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TargetConnectionError(
                f"SSH command timed out after {eff_timeout}s: {remote_cmd}"
            ) from exc
        except OSError as exc:
            raise TargetConnectionError(f"Failed to invoke ssh: {exc}") from exc

        if proc.returncode != 0:
            stderr = proc.stderr.strip() or proc.stdout.strip()
            raise TargetConnectionError(
                f"SSH command failed (rc={proc.returncode}): {remote_cmd}\n{stderr}"
            )
        return proc.stdout

    def scp_from(self, remote_path: str, local_path: str, timeout: int | None = None) -> None:
        """Copy a file from the QNX 8.0 target to the host."""
        eff_timeout = timeout or self.config.timeout_sec
        cmd = self._scp_base_cmd() + [
            f"{self.config.user}@{self.config.host}:{remote_path}",
            local_path,
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=eff_timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise TargetConnectionError(
                f"SCP download timed out after {eff_timeout}s: {remote_path}"
            ) from exc
        if proc.returncode != 0:
            raise TargetConnectionError(
                f"SCP download failed (rc={proc.returncode}): {proc.stderr.strip()}"
            )

    def scp_to(self, local_path: str, remote_path: str, timeout: int | None = None) -> None:
        """Upload a local file (e.g. qcc binary) to the QNX 8.0 target."""
        eff_timeout = timeout or self.config.timeout_sec
        cmd = self._scp_base_cmd() + [
            local_path,
            f"{self.config.user}@{self.config.host}:{remote_path}",
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=eff_timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise TargetConnectionError(
                f"SCP upload timed out after {eff_timeout}s: {local_path}"
            ) from exc
        if proc.returncode != 0:
            raise TargetConnectionError(
                f"SCP upload failed (rc={proc.returncode}): {proc.stderr.strip()}"
            )

    def probe_qconn(self, timeout: float = 2.5) -> dict[str, Any]:
        """Probe the QNX native qconn daemon on TCP port 8000 for its handshake banner."""
        t0 = time.perf_counter()
        try:
            with socket.create_connection(
                (self.config.host, self.config.qconn_port), timeout=timeout
            ) as sock:
                sock.settimeout(timeout)
                raw = sock.recv(128)
                first_line = raw.decode("ascii", errors="ignore").splitlines()
                banner = first_line[0].strip() if first_line else ""
            rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "reachable": True,
                "host": self.config.host,
                "port": self.config.qconn_port,
                "banner": banner,
                "valid_qconn": "QCONN" in banner.upper(),
                "rtt_ms": rtt_ms,
                "error": None,
            }
        except OSError as exc:
            rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "reachable": False,
                "host": self.config.host,
                "port": self.config.qconn_port,
                "banner": "",
                "valid_qconn": False,
                "rtt_ms": rtt_ms,
                "error": str(exc),
            }
