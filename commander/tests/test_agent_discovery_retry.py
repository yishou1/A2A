from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from commander_agent.agent_leases import AgentLease
from commander_agent.agent_leases import AgentLeaseManager
from commander_agent.main import CommanderAgent
from test_agent_leases import FakeRegistry


class EventuallyAvailableLeaseManager:
    def __init__(self, lease: AgentLease):
        self.lease = lease
        self.calls = 0

    def acquire_one(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return None
        return self.lease


class AgentDiscoveryRetryTest(unittest.TestCase):
    def test_busy_worker_is_queued_until_the_other_workflow_releases_it(self):
        registry = FakeRegistry()
        registry.instances = registry.instances[:1]
        registry.instances[0]["metadata"].update({"role": "track_threat", "skill_ids": "trajectory_tracking"})
        manager = AgentLeaseManager(registry, resource_aware=False)
        busy = manager.acquire_one("track_threat", "wf-first", "tracking", required_skill="trajectory_tracking")
        with tempfile.TemporaryDirectory() as state_dir:
            commander = CommanderAgent(mode="local", workflow_id="wf-next", state_dir=state_dir)
            commander.lease_manager = manager
            commander.agent_discovery_retries = 0
            commander.request_timeout = 30
            commander._delegate_leased_candidate = lambda *args, **kwargs: (True, None)
            sleeps = []

            def release_after_delay(seconds):
                sleeps.append(seconds)
                if len(sleeps) == 6:
                    manager.release(busy)

            with patch("commander_agent.main.time.sleep", side_effect=release_after_delay):
                success = commander._delegate_task_with_lease(
                    "track_threat", {"required_skill": "trajectory_tracking"},
                )
            self.assertTrue(success)
            self.assertEqual(len(sleeps), 6)
            self.assertFalse(manager.has_matching_lease("unrelated-role"))
            self.assertFalse(manager.has_matching_lease("track_threat", required_skill="missing-skill"))
        manager.close()

    def test_busy_worker_wait_has_a_deadline(self):
        registry = FakeRegistry()
        registry.instances = registry.instances[:1]
        manager = AgentLeaseManager(registry, resource_aware=False)
        manager.acquire_one("recon", "wf-first", "recon")
        with tempfile.TemporaryDirectory() as state_dir:
            commander = CommanderAgent(mode="local", state_dir=state_dir)
            commander.lease_manager = manager
            commander.agent_discovery_retries = 0
            commander.request_timeout = 0
            with patch("commander_agent.main.time.sleep") as sleep:
                self.assertFalse(commander._delegate_task_with_lease("recon", {}))
            sleep.assert_not_called()
        manager.close()

    def test_single_dispatch_retries_nacos_discovery_before_failing(self):
        target = {
            "ip": "127.0.0.1",
            "port": 10200,
            "metadata": {"role": "track_threat", "status": "idle"},
        }
        lease = AgentLease(
            instance_key="127.0.0.1:10200",
            service_name="A2A-Agent",
            role="track_threat",
            workflow_id="wf-retry",
            work_item="wf-retry:threat",
            acquired_at="2026-08-16T00:00:00Z",
            target=target,
        )

        with tempfile.TemporaryDirectory() as state_dir:
            commander = CommanderAgent(
                mode="local",
                workflow_id="wf-retry",
                state_dir=state_dir,
            )
            lease_manager = EventuallyAvailableLeaseManager(lease)
            commander.lease_manager = lease_manager
            commander.agent_discovery_retries = 2
            commander.agent_discovery_retry_interval = 0.25
            commander._delegate_leased_candidate = lambda *args, **kwargs: (True, None)

            with patch("commander_agent.main.time.sleep") as sleep:
                success = commander._delegate_task_with_lease(
                    "track_threat",
                    {"work_item": "wf-retry:threat", "required_skill": "threat_ranking"},
                )

        self.assertTrue(success)
        self.assertEqual(lease_manager.calls, 2)
        sleep.assert_called_once_with(0.25)
        retry_events = [
            event
            for event in commander.workflow_context["trace"]
            if event["event_type"] == "agent_discovery_retry"
        ]
        self.assertEqual(len(retry_events), 1)
        self.assertEqual(retry_events[0]["role"], "track_threat")


if __name__ == "__main__":
    unittest.main()
