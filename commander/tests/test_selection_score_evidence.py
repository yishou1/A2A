from types import SimpleNamespace
from copy import deepcopy
import json

from commander_agent.scheduling_policy import SchedulingPolicy
from commander_agent.agent_leases import AgentLeaseManager
from commander_agent.main import CommanderAgent
from observability import append_trace
from test_agent_leases import FakeRegistry


def test_candidate_snapshots_keep_defaults_rejections_and_dispatch_inputs():
    policy = SchedulingPolicy(resource_limits={"cpu_percent": 80})
    good = {"ip": "one", "metadata": {"resource_cpu_percent": 20}}
    bad = {"ip": "two", "metadata": {"resource_cpu_percent": 90}}
    selected = policy.rank([good, bad], instance_key=lambda row: row["ip"])[0]
    candidates = selected["_scheduling_candidates"]
    assert candidates[0]["components"]["inputs"]["cpu_percent"] == 20
    assert "resource_memory_percent" in candidates[0]["components"]["assumed_fields"]
    assert "feedback_history" in candidates[0]["components"]["assumed_fields"]
    assert candidates[1]["score"] is None
    json.dumps(candidates, allow_nan=False)
    good["metadata"]["resource_cpu_percent"] = 70
    assert candidates[0]["components"]["inputs"]["cpu_percent"] == 20


def test_real_lease_dispatch_emits_frozen_decision_and_ledger_survives_trace_rotation():
    manager = AgentLeaseManager(FakeRegistry())
    lease = manager.acquire_one("recon", "wf", "work")
    context = {}
    commander = SimpleNamespace(lease_heartbeat_check_interval=0,
        _trace=lambda event, **fields: append_trace(context, event, **fields),
        _required_skills_from_payload=lambda role, payload: ["recon_skill"],
        _delegate_remote_candidate=lambda *args, **kwargs: (True, None),
        _release_agent_lease=lambda *args, **kwargs: None)
    assert CommanderAgent._delegate_leased_candidate(commander, lease, "recon", {}) == (True, None)
    snapshot = deepcopy(context["selection_events"][0])
    for _ in range(550):
        append_trace(context, "poll")
    assert len(context["trace"]) == 500
    assert context["selection_events"] == [snapshot]
    assert snapshot["target"] == lease.instance_key
    assert len(snapshot["candidates"]) == 2
