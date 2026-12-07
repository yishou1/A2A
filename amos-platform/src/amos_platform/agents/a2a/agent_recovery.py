"""Project real Agent failover events without inferring process resurrection."""
from datetime import datetime
from hashlib import sha256
import json

LABELS = {
    "agent_heartbeat_lost": "检测到心跳丢失",
    "agent_marked_unavailable": "故障实例已隔离",
    "agent_failover_reassigning": "任务正在重新指派",
    "agent_call_attempt": "接管实例开始调用",
    "agent_call_completed": "接管实例调用完成",
    "agent_result_applied": "有效结果已应用",
    "agent_late_response_ignored": "迟到结果已忽略",
}
START = {"agent_heartbeat_lost", "agent_marked_unavailable", "agent_failover_reassigning"}


def _elapsed(start, end):
    try:
        seconds = (datetime.fromisoformat(end.replace("Z", "+00:00")) -
                   datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()
        return round(seconds * 1000) if seconds >= 0 else None
    except (ValueError, TypeError, AttributeError):
        return None


def build_agent_recovery(events, *, workflow_id, status="running", run_id=None, current=True):
    """Keep separate work-item episodes; a call completion alone is not recovery."""
    if isinstance(events, dict):
        events = events.get("trace", [])
    episodes, active = [], {}
    seen = set()
    for row in events or []:
        if not isinstance(row, dict) or row.get("workflow_id") not in (None, workflow_id):
            continue
        event = row.get("event_type") or row.get("event")
        work_item = row.get("work_item") or row.get("activity_id")
        if event not in LABELS or not work_item:
            continue
        digest = sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()[:20]
        if digest in seen:
            continue
        seen.add(digest)
        key = str(work_item)
        episode = active.get(key)
        if event in START and (episode is None or episode["state"] == "recovered"):
            episode = {
                "id": digest, "work_item": key, "role": row.get("role"),
                "failed_agents": [], "replacement_agent": None,
                "completed_agent": None,
                "state": "detected", "started_at": row.get("ts") or row.get("timestamp"),
                "takeover_ms": None, "recovery_ms": None, "events": [], "demo": False,
            }
            active[key] = episode
            episodes.append(episode)
        if episode is None:
            continue
        target = row.get("failed_target") or row.get("target") or row.get("agent")
        timestamp = row.get("ts") or row.get("timestamp") or row.get("time")
        episode["demo"] = episode["demo"] or bool(row.get("demo_injected"))
        if event in START:
            if target and target not in episode["failed_agents"]:
                episode["failed_agents"].append(target)
            episode["replacement_agent"] = None
            episode["completed_agent"] = None
            episode["state"] = "reassigning" if event == "agent_failover_reassigning" else "detected"
        elif event == "agent_call_attempt":
            if not target or target in episode["failed_agents"]:
                continue
            episode["replacement_agent"] = target
            episode["state"] = "executing"
            episode["takeover_ms"] = _elapsed(episode["started_at"], timestamp)
        elif event == "agent_result_applied":
            # Error envelopes and old responses must never count as recovery.
            if (not episode["replacement_agent"] or episode["completed_agent"] != episode["replacement_agent"]
                    or (target and target != episode["replacement_agent"]) or row.get("error")
                    or row.get("status") not in ("completed", "success", "succeeded")):
                continue
            episode["state"] = "recovered"
            episode["recovery_ms"] = _elapsed(episode["started_at"], timestamp)
        elif event == "agent_call_completed":
            if target != episode["replacement_agent"]:
                continue
            episode["completed_agent"] = target
        episode["events"].append({
            "id": digest, "event": event, "label": LABELS[event],
            "timestamp": timestamp, "agent": target, "message": row.get("error"),
        })
    terminal_failure = status in {"failed", "error", "cancelled", "paused", "completed", "checkpoint_only"}
    for episode in episodes:
        if terminal_failure and episode["state"] != "recovered":
            episode["state"] = "failed"
    states = [e["state"] for e in episodes]
    overall = ("failed" if "failed" in states else
               next((s for s in reversed(states) if s != "recovered"), "recovered")) if states else "normal"
    return {
        "workflow_id": workflow_id, "run_id": run_id, "current": current,
        "state": overall, "episodes": episodes,
        "version": sha256(json.dumps(episodes, sort_keys=True, default=str).encode()).hexdigest()[:20],
    }
