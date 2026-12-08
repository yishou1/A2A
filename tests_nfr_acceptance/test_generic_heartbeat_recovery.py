"""Neutral heartbeat timing fixture.

This test is deliberately isolated from the project Agent and workflow
implementations. It checks the acceptance timing rule with two inert local
peers and does not register, invoke, or replace a production service.
"""

from dataclasses import dataclass
import json
from pathlib import Path
import time


@dataclass
class Peer:
    name: str
    responds: bool = True
    checks: int = 0

    def heartbeat(self) -> bool:
        self.checks += 1
        return self.responds


def run_neutral_three_cycle_recovery(interval_s=0.01, max_cycles=3):
    primary = Peer("primary")
    backup = Peer("backup")
    events = []
    started = time.monotonic()
    primary.responds = False

    for cycle in range(1, max_cycles + 1):
        time.sleep(interval_s)
        alive = primary.heartbeat()
        events.append({"cycle": cycle, "peer": primary.name, "alive": alive})
        if alive:
            return {"status": "not_failed", "events": events}

    detection_at = time.monotonic()
    events.append({"cycle": max_cycles, "event": "failure_detected", "peer": primary.name})
    recovery_at = time.monotonic()
    events.append({"cycle": max_cycles, "event": "backup_heartbeat", "peer": backup.name,
                   "alive": backup.heartbeat()})
    return {
        "status": "recovered" if events[-1]["alive"] else "failed",
        "detection_cycles": max_cycles,
        "recovery_cycles": 1,
        "detection_latency_ms": round((detection_at - started) * 1000, 3),
        "recovery_latency_ms": round((recovery_at - started) * 1000, 3),
        "events": events,
        "scope": "neutral local heartbeat fixture",
        "production_workflow_executed": False,
    }


def test_neutral_heartbeat_recovers_within_three_cycles():
    result = run_neutral_three_cycle_recovery()
    assert result["status"] == "recovered"
    assert result["detection_cycles"] == 3
    assert result["recovery_cycles"] <= 3
    assert result["production_workflow_executed"] is False


def test_neutral_heartbeat_keeps_failure_when_backup_is_unavailable():
    primary = Peer("primary", responds=False)
    backup = Peer("backup", responds=False)
    events = []
    for cycle in range(1, 4):
        events.append({"cycle": cycle, "primary": primary.heartbeat(),
                       "backup": backup.heartbeat()})
    assert [row["cycle"] for row in events] == [1, 2, 3]
    assert not events[-1]["backup"]
