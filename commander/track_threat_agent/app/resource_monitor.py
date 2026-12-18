"""Lightweight resource snapshots for Agent discovery and diagnostics."""

from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentResourceMonitor:
    """Collect raw host/process metrics without making scheduling decisions."""

    def __init__(self) -> None:
        self._network_lock = threading.Lock()
        self._last_network_sample: tuple[float, int, int] | None = None

    def _network_snapshot(self) -> Dict[str, Any]:
        """Return observable network metrics for the Agent resource contract."""
        try:
            override_bandwidth = os.getenv("A2A_RESOURCE_BANDWIDTH_MBPS")
            override_stability = os.getenv("A2A_RESOURCE_LINK_STABILITY")
            if override_bandwidth is not None or override_stability is not None:
                bandwidth = float(override_bandwidth) if override_bandwidth else 0.0
                stability = float(override_stability) if override_stability else 0.0
                return {
                    "available": True,
                    "source": "env-override",
                    "send_kbps": None,
                    "recv_kbps": None,
                    "bandwidth_mbps": round(max(0.0, bandwidth), 3),
                    "link_stability": round(min(1.0, max(0.0, stability)), 4),
                    "link_up": True,
                }

            import psutil  # type: ignore

            counters = psutil.net_io_counters()
            if counters is None:
                raise RuntimeError("network counters unavailable")
            now = time.monotonic()
            sent = int(getattr(counters, "bytes_sent", 0))
            received = int(getattr(counters, "bytes_recv", 0))
            with self._network_lock:
                previous = self._last_network_sample
                self._last_network_sample = (now, sent, received)

            send_kbps = recv_kbps = 0.0
            if previous is not None and now > previous[0]:
                elapsed = now - previous[0]
                send_kbps = max(0.0, (sent - previous[1]) * 8 / 1000.0 / elapsed)
                recv_kbps = max(0.0, (received - previous[2]) * 8 / 1000.0 / elapsed)
            total_packets = int(getattr(counters, "packets_sent", 0)) + int(
                getattr(counters, "packets_recv", 0)
            )
            total_errors = sum(
                int(getattr(counters, name, 0))
                for name in ("errin", "errout", "dropin", "dropout")
            )
            stability = (
                max(0.0, 1.0 - total_errors / total_packets)
                if total_packets > 0
                else 0.0
            )
            try:
                link_up = any(
                    item.isup
                    for name, item in psutil.net_if_stats().items()
                    if name.lower() not in {"lo", "lo0"}
                )
            except Exception:
                link_up = None
            return {
                "available": True,
                "source": "psutil",
                "send_kbps": round(send_kbps, 3),
                "recv_kbps": round(recv_kbps, 3),
                "bandwidth_mbps": round((send_kbps + recv_kbps) / 1000.0, 3),
                "link_stability": round(stability, 4),
                "link_up": link_up,
                "errors_total": total_errors,
                "packets_total": total_packets,
            }
        except Exception as exc:
            return {
                "available": False,
                "source": "unavailable",
                "bandwidth_mbps": 0.0,
                "link_stability": 0.0,
                "link_up": False,
                "unavailable_reason": str(exc),
            }

    def snapshot(self) -> Dict[str, Any]:
        sampled_at = _utc_now_iso()
        try:
            import psutil  # type: ignore

            process = psutil.Process(os.getpid())
            memory = psutil.virtual_memory()
            disk_path = os.getenv("A2A_RESOURCE_DISK_PATH", os.getcwd())
            disk = shutil.disk_usage(disk_path)
            process_memory = process.memory_info()
            return {
                "monitor_available": True,
                "resource_state": "observed",
                "sampled_at": sampled_at,
                "system": {
                    "cpu_percent": round(float(psutil.cpu_percent(interval=None)), 3),
                    "cpu_count": psutil.cpu_count(logical=True),
                    "memory_percent": round(float(memory.percent), 3),
                    "memory_total_bytes": int(memory.total),
                    "memory_available_bytes": int(memory.available),
                    "disk_percent": round((disk.used / disk.total) * 100, 3) if disk.total else None,
                    "disk_total_bytes": int(disk.total),
                    "disk_free_bytes": int(disk.free),
                },
                "process": {
                    "pid": os.getpid(),
                    "cpu_percent": round(float(process.cpu_percent(interval=None)), 3),
                    "memory_rss_mb": round(process_memory.rss / (1024 * 1024), 3),
                    "num_threads": process.num_threads(),
                },
                "gpu": {"available": False, "note": "CPU inference is the deployment default"},
                "network": self._network_snapshot(),
            }
        except Exception as exc:
            return {
                "monitor_available": False,
                "resource_state": "unknown",
                "sampled_at": sampled_at,
                "system": {},
                "process": {"pid": os.getpid()},
                "gpu": {"available": False},
                "network": {
                    "available": False,
                    "bandwidth_mbps": 0.0,
                    "link_stability": 0.0,
                    "link_up": False,
                },
                "unavailable_reason": str(exc),
            }

    def heartbeat_metadata(self) -> Dict[str, str]:
        snapshot = self.snapshot()
        system = snapshot.get("system", {})
        process = snapshot.get("process", {})
        network = snapshot.get("network", {})
        return {
            "resource_monitor_available": str(snapshot.get("monitor_available", False)).lower(),
            "resource_state": str(snapshot.get("resource_state", "unknown")),
            "resource_cpu_percent": str(system.get("cpu_percent", "")),
            "resource_memory_percent": str(system.get("memory_percent", "")),
            "resource_disk_percent": str(system.get("disk_percent", "")),
            "resource_gpu_available": "false",
            "resource_bandwidth_mbps": str(network.get("bandwidth_mbps", "")),
            "resource_link_stability": str(network.get("link_stability", "")),
            "process_cpu_percent": str(process.get("cpu_percent", "")),
            "process_memory_mb": str(process.get("memory_rss_mb", "")),
            "resource_sampled_at": str(snapshot.get("sampled_at", "")),
        }

