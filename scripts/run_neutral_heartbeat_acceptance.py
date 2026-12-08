"""Run an isolated two-process heartbeat timing check.

The child processes expose only a local /health endpoint. They do not import
project services, contact a registry, or execute a workflow.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import urlopen


CHILD = r"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps({"ok": True, "status": "ready"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *_):
        pass

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def healthy(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=0.2) as response:
            return response.status == 200 and json.load(response).get("ok") is True
    except Exception:
        return False


def wait_until_healthy(port, deadline):
    while time.monotonic() < deadline:
        if healthy(port):
            return True
        time.sleep(0.01)
    return False


def timing_result(fault_at, detection_at, recovery_at, interval_ns, max_cycles):
    detection_ns = detection_at - fault_at if detection_at is not None else None
    recovery_ns = (
        recovery_at - detection_at
        if detection_at is not None and recovery_at is not None
        else None
    )
    budget_ns = interval_ns * max_cycles
    passed = all(
        elapsed is not None and 0 <= elapsed <= budget_ns
        for elapsed in (detection_ns, recovery_ns)
    )
    return {
        "status": "PASS" if passed else "FAIL",
        "max_cycles_per_phase": max_cycles,
        "phase_budget_ms": budget_ns / 1_000_000,
        "detection_cycles": (
            (detection_ns + interval_ns - 1) // interval_ns if detection_ns is not None else None
        ),
        "recovery_cycles": (
            (recovery_ns + interval_ns - 1) // interval_ns if recovery_ns is not None else None
        ),
        "detection_latency_ms": round(detection_ns / 1_000_000, 3) if detection_ns is not None else None,
        "recovery_latency_ms": round(recovery_ns / 1_000_000, 3) if recovery_ns is not None else None,
        "total_latency_ms": (
            round((recovery_at - fault_at) / 1_000_000, 3) if recovery_at is not None else None
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval-seconds", type=float, default=0.05)
    parser.add_argument("--max-cycles", type=int, default=3)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not math.isfinite(args.interval_seconds) or args.interval_seconds < 1e-9 or args.max_cycles < 1:
        parser.error("interval-seconds must be finite and at least 1 ns; max-cycles must be at least one")
    interval_ns = round(args.interval_seconds * 1_000_000_000)

    primary_port, backup_port = free_port(), free_port()
    primary = subprocess.Popen([sys.executable, "-u", "-c", CHILD, str(primary_port)])
    backup = subprocess.Popen([sys.executable, "-u", "-c", CHILD, str(backup_port)])
    started = time.monotonic()
    try:
        deadline = started + 5
        if not wait_until_healthy(primary_port, deadline) or not wait_until_healthy(backup_port, deadline):
            raise RuntimeError("isolated heartbeat children did not become healthy")
        fault_at = time.monotonic_ns()
        primary.terminate()
        primary.wait(timeout=2)
        events = []
        detection_at = None
        for cycle in range(1, args.max_cycles + 1):
            time.sleep(args.interval_seconds)
            alive = healthy(primary_port)
            checked_at = time.monotonic_ns()
            events.append({"cycle": cycle, "primary_alive": alive,
                           "since_fault_ms": round((checked_at - fault_at) / 1_000_000, 3)})
            if not alive and detection_at is None:
                detection_at = checked_at
        recovery_at = None
        if detection_at is not None:
            backup_alive = healthy(backup_port)
            checked_at = time.monotonic_ns()
            if backup_alive:
                recovery_at = checked_at
            events.append({"backup_alive": backup_alive,
                           "since_fault_ms": round((checked_at - fault_at) / 1_000_000, 3)})
        result = {
            **timing_result(fault_at, detection_at, recovery_at, interval_ns, args.max_cycles),
            "scope": "isolated local child processes",
            "production_workflow_executed": False,
            "heartbeat_interval_s": args.interval_seconds,
            "events": events,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        if primary.poll() is None:
            primary.terminate()
        if backup.poll() is None:
            backup.terminate()
        primary.wait(timeout=2)
        backup.wait(timeout=2)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
