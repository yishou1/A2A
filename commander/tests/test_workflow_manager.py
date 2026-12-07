from __future__ import annotations

import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from commander_agent.workflow_manager import CommanderWorkflowManager
from workflow_state_store import WorkflowStateStore


class FakeCommander:
    lock = threading.Lock()
    active = 0
    max_active = 0
    init_kwargs = {}

    @classmethod
    def reset(cls):
        with cls.lock:
            cls.active = 0
            cls.max_active = 0
            cls.init_kwargs = {}

    def __init__(self, **kwargs):
        self.workflow_id = kwargs["workflow_id"]
        self.state_store = WorkflowStateStore(kwargs["state_dir"])
        self.attachments = []
        type(self).init_kwargs[self.workflow_id] = dict(kwargs)

    def merge_external_attachments(self, attachments):
        self.attachments = attachments

    def run_bpel_workflow(self):
        with self.lock:
            type(self).active += 1
            type(self).max_active = max(type(self).max_active, type(self).active)
        try:
            time.sleep(0.15)
            context = {
                "workflow_id": self.workflow_id,
                "workflow_status": "completed",
                "attachments": self.attachments,
            }
            self.state_store.save(
                self.workflow_id,
                {
                    "workflow": "bpel",
                    "status": "completed",
                    "context": context,
                },
            )
            return context
        finally:
            with self.lock:
                type(self).active -= 1

    def run_dynamic_battle_scenario(self, max_steps=10):
        return self.run_bpel_workflow()


class CommanderWorkflowManagerTest(unittest.TestCase):
    def test_restored_brief_uses_authoritative_database_even_without_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = CommanderWorkflowManager(mode="local", state_dir=temp_dir)
            try:
                manager.state_store.save("wf-restored", {"status": "completed", "context": {}})
                manager.state_store.state_path("wf-restored").unlink()
                first = manager.get_workflow_brief("wf-restored")
                self.assertEqual(first["status"], "checkpoint_only")
                self.assertTrue(first["checkpoint_version"].startswith("db:"))
                manager.state_store.save("wf-restored", {"status": "running", "context": {}})
                self.assertNotEqual(first["checkpoint_version"], manager.get_workflow_brief("wf-restored")["checkpoint_version"])
            finally:
                manager.shutdown()

    def test_health_remains_local_while_service_discovery_is_blocked(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = CommanderWorkflowManager(mode="local", state_dir=temp_dir)

            def slow_discovery():
                started.set()
                release.wait(2)
                finished.set()
                return []

            try:
                with patch.object(manager, "list_agents", side_effect=slow_discovery), patch.object(manager, "list_workflows", side_effect=AssertionError("full job copies")):
                    first = manager.health_snapshot()
                    self.assertEqual(first["status"], "ok")
                    self.assertTrue(started.wait(1))
                    second = manager.health_snapshot()
                    self.assertEqual(second["workflow_count"], 0)
                    self.assertFalse(finished.is_set())
                    self.assertEqual(second["discovery"]["status"], "unknown")
                    release.set()
                    self.assertTrue(finished.wait(1))
            finally:
                release.set()
                manager.shutdown()

    def test_health_discovery_reports_only_heartbeat_observation_fields(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = CommanderWorkflowManager(mode="local", state_dir=temp_dir)
            try:
                agents = [
                    {"ip": "127.0.0.1", "port": 8081, "healthy": True,
                     "metadata": {"role": "task_scheduling", "heartbeat_ts": "1796620000", "endpoint": "internal"}},
                    {"ip": "127.0.0.1", "port": 8082, "healthy": False,
                     "metadata": {"role": "task_scheduling", "heartbeat_ts": "nan"}},
                ]
                with patch.object(manager, "list_agents", return_value=agents):
                    manager._refresh_health_discovery()
                    discovery = manager.health_snapshot()["discovery"]
                self.assertEqual(discovery["agent_count"], 2)
                self.assertEqual(discovery["instances"], [
                    {"role": "task_scheduling", "instance_key": "127.0.0.1:8081",
                     "registry_healthy": True, "heartbeat_ts": 1796620000.0},
                    {"role": "task_scheduling", "instance_key": "127.0.0.1:8082",
                     "registry_healthy": False, "heartbeat_ts": None},
                ])
            finally:
                manager.shutdown()

    def test_health_uses_confirmed_heartbeat_for_configured_local_instances(self):
        candidates = [
            {"ip": "127.0.0.1", "port": 10201, "healthy": True,
             "metadata": {"role": "task_scheduling", "heartbeat_ts": "100"}},
            {"ip": "192.0.2.1", "port": 10201, "healthy": True,
             "metadata": {"role": "task_scheduling", "heartbeat_ts": "101"}},
        ]
        with patch("commander_agent.workflow_manager._local_agent_heartbeat", return_value=200.0) as probe:
            rows = CommanderWorkflowManager._heartbeat_instances(candidates)
        probe.assert_called_once_with("task_scheduling", 10201)
        self.assertEqual(rows[0]["heartbeat_ts"], 200.0)
        self.assertEqual(rows[0]["heartbeat_source"], "agent_health")
        self.assertEqual(rows[1]["heartbeat_ts"], 101.0)

    def test_thread_pool_limits_concurrency_and_checkpoints_are_independent(self):
        FakeCommander.reset()
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = CommanderWorkflowManager(
                mode="local",
                state_dir=temp_dir,
                max_workflows=2,
                commander_factory=FakeCommander,
            )
            try:
                ids = ["wf-one", "wf-two", "wf-three"]
                for workflow_id in ids:
                    manager.submit_workflow(
                        workflow_id=workflow_id,
                        workflow_file="quick_strike_workflow",
                    )

                for workflow_id in ids:
                    result = manager.wait_for_workflow(workflow_id, timeout=2)
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(
                        result["checkpoint"]["context"]["workflow_id"],
                        workflow_id,
                    )

                self.assertEqual(FakeCommander.max_active, 2)
                self.assertEqual(len(manager.list_workflows()), 3)
                self.assertTrue(
                    all(manager.state_store.exists(workflow_id) for workflow_id in ids)
                )
            finally:
                manager.shutdown()

    def test_split_worker_limits_are_passed_to_commander(self):
        FakeCommander.reset()
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = CommanderWorkflowManager(
                mode="local",
                state_dir=temp_dir,
                max_workflows=1,
                commander_factory=FakeCommander,
            )
            try:
                manager.submit_workflow(
                    workflow_id="wf-workers",
                    workflow_file="quick_strike_workflow",
                    max_activity_workers=2,
                    max_agent_workers=7,
                )
                manager.wait_for_workflow("wf-workers", timeout=2)
                kwargs = FakeCommander.init_kwargs["wf-workers"]
                self.assertEqual(kwargs["max_activity_workers"], 2)
                self.assertEqual(kwargs["max_agent_workers"], 7)
                self.assertIsNone(kwargs["max_workers"])
            finally:
                manager.shutdown()

    def test_duplicate_active_workflow_is_rejected(self):
        FakeCommander.reset()
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = CommanderWorkflowManager(
                mode="local",
                state_dir=temp_dir,
                max_workflows=1,
                commander_factory=FakeCommander,
            )
            try:
                manager.submit_workflow(workflow_id="wf-duplicate")
                with self.assertRaisesRegex(ValueError, "already active"):
                    manager.submit_workflow(workflow_id="wf-duplicate")
            finally:
                manager.shutdown()

    def test_task_goal_can_be_auto_decomposed_into_generated_bpel(self):
        FakeCommander.reset()
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = CommanderWorkflowManager(
                mode="local",
                state_dir=temp_dir,
                max_workflows=1,
                commander_factory=FakeCommander,
            )
            try:
                submitted = manager.submit_workflow(
                    workflow_id="wf-auto-plan",
                    task_goal="coordinate recon strike evaluation and assault",
                    auto_decompose=True,
                )
                self.assertEqual(submitted["workflow"], "bpel")
                self.assertIsNotNone(submitted["generated_workflow_file"])

                manager.wait_for_workflow("wf-auto-plan", timeout=2)
                kwargs = FakeCommander.init_kwargs["wf-auto-plan"]
                self.assertTrue(kwargs["workflow_file"].endswith("wf-auto-plan.bpel"))
            finally:
                manager.shutdown()


if __name__ == "__main__":
    unittest.main()
