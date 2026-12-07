"""Controlled fault injection exercises the real lease watcher and gate."""
import os
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from commander_agent.main import CommanderAgent
from commander_agent.workflow_manager import WorkflowManager
from observability import append_trace
from commander_agent.agent_leases import AgentLeaseManager
from a2a_protocol.messages import build_task_response
from scripts.demo_agent_failover_reassignment import DemoRegistry


def test_recovery_evidence_survives_normal_trace_eviction():
    context = {}
    append_trace(context, "agent_call_attempt", workflow_id="wf", work_item="a", target="primary")
    assert not context.get("recovery_events")
    append_trace(context, "agent_heartbeat_lost", workflow_id="wf", work_item="a", target="primary")
    append_trace(context, "agent_call_attempt", workflow_id="wf", work_item="a", target="backup")
    for _ in range(505):
        append_trace(context, "other")
    assert len(context["trace"]) == 500
    assert [e["event_type"] for e in context["recovery_events"]] == ["agent_heartbeat_lost", "agent_call_attempt"]


def test_injection_gate_target_scope_and_one_shot():
    with tempfile.TemporaryDirectory() as directory:
        manager = WorkflowManager(mode="local", state_dir=directory)
        try:
            manager.mode = "remote"
            commander = SimpleNamespace(lease_heartbeat_check_interval=0.01,
                                        _demo_fault_lock=threading.Lock(), _demo_faults=set())
            manager._active_commanders["wf"] = commander
            manager._jobs["wf"] = {"workflow_id": "wf", "status": "running"}
            manager.list_agent_leases = lambda: [{"workflow_id": "wf", "instance_key": "primary",
                                                 "work_item": "a", "role": "recon"}]
            with patch.dict(os.environ, {"A2A_AGENT_FAULT_DEMO": "0"}):
                assert not manager.get_workflow_brief("wf")["fault_demo"]["enabled"]
                with pytest.raises(ValueError):
                    manager.inject_agent_fault("wf", "primary", "a")
            with patch.dict(os.environ, {"A2A_AGENT_FAULT_DEMO": "1"}):
                with pytest.raises(ValueError):
                    manager.inject_agent_fault("wf", "primary", "other-activity")
                assert manager.inject_agent_fault("wf", "primary", "a")["accepted"]
                with pytest.raises(ValueError):
                    manager.inject_agent_fault("wf", "primary", "a")
                assert commander._demo_faults == {("primary", "a")}
        finally:
            manager.shutdown()


def test_injected_failure_releases_lease_and_rejects_late_result():
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"ENABLE_LLM": "false"}):
        commander = CommanderAgent(mode="local", state_dir=directory)
        commander.lease_heartbeat_check_interval = 0.01
        commander._demo_fault_lock = threading.Lock()
        commander._demo_faults = {("primary:1", "activity")}
        finished = threading.Event()
        unblock = threading.Event()
        lease = SimpleNamespace(instance_key="primary:1", work_item="activity", target={"ip": "primary", "port": 1})
        commander.lease_manager = Mock()
        commander.lease_manager.is_current.return_value = True
        late = []

        def candidate(*args, **kwargs):
            unblock.wait(2)
            late.append(commander._lease_allows_response(lease, "primary:1", "activity", "recon"))
            finished.set()
            return True, None

        commander._delegate_remote_candidate = candidate
        commander._release_agent_lease = lambda *args, **kwargs: setattr(commander.lease_manager.is_current, "return_value", False)
        try:
            success, error = commander._delegate_leased_candidate(lease, "recon", {"work_item": "activity"})
            assert not success and "demo injected" in str(error)
            assert not commander._demo_faults
        finally:
            unblock.set()
            assert finished.wait(2)
        assert late == [False]
        events = commander.workflow_context["recovery_events"]
        assert events[0]["event_type"] == "agent_heartbeat_lost"
        assert events[0]["demo_injected"] is True
        assert events[-1]["event_type"] == "agent_late_response_ignored"


def test_controlled_fault_switches_to_backup_and_applies_its_result():
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"ENABLE_LLM": "false"}):
        commander = CommanderAgent(mode="local", workflow_id="wf-demo", state_dir=directory)
        registry = DemoRegistry()
        registry.heartbeat_grace_seconds = 60
        commander.mode = "remote"
        commander.registry = registry
        commander.lease_manager = AgentLeaseManager(registry)
        commander.lease_heartbeat_check_interval = 0.01
        commander._demo_fault_lock = threading.Lock()
        commander._demo_faults = {("10.0.0.11:8012", "activity")}
        unblock, finished = threading.Event(), threading.Event()
        observed = []
        commander.recovery_observer = lambda events: observed.append([row["event_type"] for row in events])

        def candidate(role, target, payload, stream=False, lease=None):
            label = commander._candidate_label(target)
            commander._trace("agent_call_attempt", role=role, work_item="activity", target=label)
            if target["ip"] == "10.0.0.11":
                unblock.wait(2)
                assert not commander._lease_allows_response(lease, label, "activity", role)
                finished.set()
                return False, RuntimeError("late")
            response = build_task_response(workflow_id="wf-demo", work_item="activity", role="recon",
                                           agent="backup", status="completed", output={"recon_report": "backup report"})
            commander._remember_task_response("activity", response, role=role, target=label)
            commander._trace("agent_call_completed", role=role, work_item="activity", target=label)
            return True, None

        commander._delegate_remote_candidate = candidate
        try:
            assert commander.delegate_task("recon", {"workflow_id": "wf-demo", "work_item": "activity"})
            commander.apply_agent_result("recon", True, commander.workflow_context, work_item="activity", output_key="recon_report")
        finally:
            unblock.set()
            assert finished.wait(2)
        events = commander.workflow_context["recovery_events"]
        applied = next(row for row in events if row["event_type"] == "agent_result_applied")
        assert applied["target"] == "10.0.0.12:8012"
        assert "agent_failover_reassigning" in observed[-1]
        assert "agent_late_response_ignored" in observed[-1]


def test_archived_recovery_events_are_cached_by_checkpoint_version():
    with tempfile.TemporaryDirectory() as directory:
        manager = WorkflowManager(mode="local", state_dir=directory)
        try:
            manager.state_store.save("archived", {"context": {"recovery_events": [{"event_type": "agent_heartbeat_lost"}]}})
            with patch.object(manager, "get_checkpoint", wraps=manager.get_checkpoint) as load:
                first = manager.get_workflow_brief("archived")
                first["recovery_events"].clear()
                assert manager.get_workflow_brief("archived")["recovery_events"]
                assert load.call_count == 1
                manager.state_store.save("archived", {"context": {"recovery_events": []}})
                assert manager.get_workflow_brief("archived")["recovery_events"] == []
                assert load.call_count == 2
        finally:
            manager.shutdown()
