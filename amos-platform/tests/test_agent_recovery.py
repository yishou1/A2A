from amos_platform.agents.a2a.agent_recovery import build_agent_recovery
from amos_platform.agents.a2a.workflow_view import build_workflow_view


def event(kind, seconds, target=None, work_item="activity-a", **extra):
    return {"event_type": kind, "ts": f"2026-11-30T10:00:{seconds:02d}+00:00",
            "workflow_id": "wf", "work_item": work_item, "target": target, **extra}


def recovery(events, **kwargs):
    return build_agent_recovery(events, workflow_id="wf", **kwargs)


def test_recovery_requires_applied_valid_result_and_keeps_real_durations():
    events = [event("agent_heartbeat_lost", 0, "primary", demo_injected=True),
              event("agent_failover_reassigning", 1, failed_target="primary"),
              event("agent_call_attempt", 2, "backup"),
              event("agent_call_completed", 4, "backup")]
    result = recovery(events)
    assert result["state"] == "executing"
    assert result["episodes"][0]["takeover_ms"] == 2000
    assert result["episodes"][0]["recovery_ms"] is None
    events.append(event("agent_result_applied", 5, status="failed", error="bad"))
    assert recovery(events)["state"] == "executing"
    events.append(event("agent_result_applied", 6, status="completed"))
    episode = recovery(events)["episodes"][0]
    assert episode["state"] == "recovered"
    assert episode["recovery_ms"] == 6000
    assert episode["failed_agents"] == ["primary"]
    assert episode["demo"] is True


def test_concurrent_same_role_work_items_and_other_workflows_do_not_mix():
    events = [event("agent_heartbeat_lost", 0, "primary"),
              event("agent_call_attempt", 1, "unrelated", work_item="activity-b"),
              event("agent_result_applied", 2, status="completed", work_item="activity-b"),
              event("agent_call_attempt", 3, "backup", workflow_id="different")]
    assert recovery(events)["state"] == "detected"
    assert recovery(events, status="paused")["state"] == "failed"


def test_multiple_failovers_late_response_and_normal_calls():
    events = [event("agent_call_attempt", 0, "primary")]
    assert recovery(events)["state"] == "normal"
    events += [event("agent_heartbeat_lost", 1, "primary"),
               event("agent_call_attempt", 2, "backup"),
               event("agent_heartbeat_lost", 3, "backup"),
               event("agent_call_attempt", 4, "third"),
               event("agent_call_completed", 5, "third"),
               event("agent_result_applied", 5, status="completed"),
               event("agent_late_response_ignored", 6, "primary")]
    episode = recovery(events)["episodes"][0]
    assert episode["state"] == "recovered"
    assert episode["failed_agents"] == ["primary", "backup"]
    assert episode["replacement_agent"] == "third"


def test_events_older_than_display_trace_tail_and_stale_run_survive():
    events = [event("agent_heartbeat_lost", 0, "primary")]
    events += [{"event_type": "unrelated", "ts": str(index)} for index in range(50)]
    result = build_workflow_view(
        {"workflow_id": "wf", "status": "running", "run_id": "old"},
        trace=events, current_run_id="new")
    assert len(result["orchestration"]["trace"]) == 30
    assert result["agent_recovery"]["episodes"][0]["failed_agents"] == ["primary"]
    assert result["agent_recovery"]["current"] is False


def test_malformed_times_duplicate_events_and_error_envelopes():
    first = event("agent_heartbeat_lost", 0, "primary", ts="bad-time")
    events = [None, first, first, event("agent_call_attempt", 2, "backup")]
    result = recovery(events)
    assert len(result["episodes"][0]["events"]) == 2
    assert result["episodes"][0]["takeover_ms"] is None
    assert recovery({"error": True})["episodes"] == []


def test_fault_route_checks_current_run_and_exact_active_target(monkeypatch):
    from flask import Flask, Blueprint
    from types import SimpleNamespace
    from unittest.mock import Mock
    from amos_platform.api.routes import a2a_routes
    app = Flask(__name__)
    bp = Blueprint("recovery-test", __name__)
    a2a_routes.register_a2a_routes(bp)
    app.register_blueprint(bp)
    target = {"instance_key": "primary:1", "work_item": "a"}
    payload = {"agent_recovery": {"current": True}, "fault_demo": {"enabled": True, "targets": [target]}}
    inject = Mock(return_value={"accepted": True})
    runtime = SimpleNamespace(get_workflow_brief_view=lambda _id: payload,
                              get_bridge=lambda: SimpleNamespace(inject_agent_fault=inject))
    monkeypatch.setattr(a2a_routes, "get_runtime", lambda: runtime)
    client = app.test_client()
    url = "/api/v1/a2a/workflows/wf/agent-fault"
    assert client.post(url, json={**target, "work_item": "other"}).status_code == 409
    payload["agent_recovery"]["current"] = False
    assert client.post(url, json=target).status_code == 409
    inject.assert_not_called()
    payload["agent_recovery"]["current"] = True
    assert client.post(url, json=target).status_code == 202
    inject.assert_called_once_with("wf", target)


def test_late_old_target_cannot_claim_recovery():
    events = [event("agent_heartbeat_lost", 0, "primary"),
              event("agent_call_attempt", 1, "backup"),
              event("agent_call_completed", 2, "backup"),
              event("agent_result_applied", 3, "primary", status="completed")]
    assert recovery(events)["state"] == "executing"
