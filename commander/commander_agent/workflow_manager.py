from __future__ import annotations

import math
import os
import threading
import time

from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from copy import deepcopy
from typing import Callable, Optional

import requests

from commander_agent.agent_leases import AgentLeaseManager
from commander_agent.main import CommanderAgent, PROJECT_ROOT
from commander_agent.scheduling_policy import JsonSchedulerFeedbackStore, SchedulingPolicy
from commander_agent.task_decomposer import TaskDecomposer
from commander_agent.distributed_lock import RedisDistributedLock
from registry.nacos_manager import NacosRegistry
from telemetry import traced_method
from workflow_payloads import normalize_attachments
from workflow_state_store import WorkflowStateStore, new_workflow_id, utc_now_iso
from bounded_cache import env_positive_int, process_rss_bytes


# Only the fixed, local deployment endpoints are eligible for this UI telemetry query.
LOCAL_HEARTBEAT_PORTS = {
    "track_threat": 8102, "tactical_intelligence": 10200, "task_scheduling": 10201,
    "decision_planning": 10202, "compliance_authorization": 10203, "simulation_execution": 10204,
    "closed_loop": 10205,
}


def _local_agent_heartbeat(role: str, port: int) -> float | None:
    try:
        with requests.Session() as session:
            session.trust_env = False
            path = "/health" if role == "track_threat" else "/health/heartbeat"
            response = session.get(f"http://127.0.0.1:{port}{path}", timeout=1.2, allow_redirects=False)
            if response.status_code != 200:
                return None
            health = response.json()
        if health.get("role") != role:
            return None
        observation = health.get("heartbeat") or {}
        raw = observation.get("last_success_at") if role != "track_threat" else (
            (health.get("nacos") or {}).get("last_heartbeat_success_at")
        )
        return NacosRegistry._parse_heartbeat_ts({"heartbeat_ts": raw})
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        return None


class WorkflowManager:
    def __init__(
        self,
        *,
        mode: str = "local",
        state_dir: str | None = None,
        max_workflows: int = 4,
        commander_factory: Callable[..., CommanderAgent] = CommanderAgent,
        registry=None,
        lease_manager=None,
    ):
        self.mode = mode
        default_state_dir = f"{PROJECT_ROOT}/.a2a_state/workflows"
        self.state_dir = state_dir or default_state_dir
        self.max_workflows = max(1, int(max_workflows))
        self.state_store = WorkflowStateStore(self.state_dir)
        self.commander_factory = commander_factory
        self.registry = registry if registry is not None else (
            None if mode == "local" else NacosRegistry()
        )
        self.feedback_store = JsonSchedulerFeedbackStore(
            os.path.join(self.state_dir, "scheduling_feedback.json")
        )
        self.scheduling_policy = SchedulingPolicy(feedback_store=self.feedback_store)
        self.lease_manager = lease_manager if lease_manager is not None else (
            AgentLeaseManager(
                self.registry,
                distributed_lock=RedisDistributedLock.from_env(),
                scheduling_policy=self.scheduling_policy,
            )
            if self.registry is not None
            else None
        )
        self.task_decomposer = TaskDecomposer()
        self._executor = ThreadPoolExecutor(max_workers=self.max_workflows)
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._active_commanders: dict[str, CommanderAgent] = {}
        self._recovery_archive = OrderedDict()
        self.max_terminal_history = env_positive_int(
            "A2A_MANAGER_TERMINAL_HISTORY", 32
        )
        self._closed = False
        self._health_lock = threading.Lock()
        self._health_refreshing = False
        self._health_refreshed_at = 0.0
        self._health_discovery = {"status": "unknown", "agent_count": None, "active_leases": None, "checked_at": None}

    def health_snapshot(self) -> dict:
        """Local liveness plus separately refreshed discovery diagnostics."""
        with self._lock:
            workflow_count = len(self._jobs)
        with self._health_lock:
            if not self._closed and not self._health_refreshing and time.monotonic() - self._health_refreshed_at >= 5:
                self._health_refreshing = True
                threading.Thread(target=self._refresh_health_discovery, name="commander-health-discovery", daemon=True).start()
            discovery = dict(self._health_discovery)
            age = time.monotonic() - self._health_refreshed_at if self._health_refreshed_at else None
        return {
            "status": "ok", "mode": self.mode, "max_workflows": self.max_workflows,
            "workflow_count": workflow_count,
            "active_leases": discovery.get("active_leases"),
            "agent_count": discovery.get("agent_count"),
            "discovery": {**discovery, "age_sec": age},
        }

    def _refresh_health_discovery(self) -> None:
        try:
            agents = self.list_agents()
            instances = self._heartbeat_instances(agents)
            discovery = {
                "status": "ok" if self.registry is None or agents else "unavailable",
                "agent_count": len(agents), "active_leases": len(self.list_agent_leases()),
                "checked_at": utc_now_iso(),
                "instances": instances,
            }
        except Exception as exc:
            discovery = {"status": "unavailable", "error": str(exc), "checked_at": utc_now_iso()}
        finally:
            with self._health_lock:
                self._health_discovery = discovery
                self._health_refreshed_at = time.monotonic()
                self._health_refreshing = False

    @staticmethod
    def _heartbeat_instances(agents: list[dict]) -> list[dict]:
        """Add successful heartbeat receipts without modifying registry or scheduler state."""
        instances = []
        local = {}
        for agent in agents:
            metadata = agent.get("metadata") or {}
            role = metadata.get("role")
            host, port = agent.get("ip"), agent.get("port")
            if not role or not host or not port:
                continue
            timestamp = NacosRegistry._parse_heartbeat_ts(metadata)
            observation = {
                "role": role,
                "instance_key": f"{host}:{port}",
                "registry_healthy": agent.get("healthy") is True,
                "heartbeat_ts": timestamp if timestamp is not None and math.isfinite(timestamp) else None,
            }
            instances.append(observation)
            local_port = LOCAL_HEARTBEAT_PORTS.get(role)
            if host == "127.0.0.1" and local_port is not None and str(port) == str(local_port):
                local[role] = observation
        if local:
            with ThreadPoolExecutor(max_workers=len(local)) as probes:
                pending = {role: probes.submit(_local_agent_heartbeat, role, LOCAL_HEARTBEAT_PORTS[role]) for role in local}
                for role, future in pending.items():
                    timestamp = future.result()
                    if timestamp is not None and math.isfinite(timestamp):
                        local[role].update(heartbeat_ts=timestamp, heartbeat_source="agent_health")
        return instances

    def submit_workflow(self, **kwargs) -> dict:
        workflow_id = kwargs.get("workflow_id")
        with self._lock:
            if self._closed:
                raise RuntimeError("workflow manager is already shut down")
            if workflow_id:
                existing = self._jobs.get(workflow_id)
                if existing and existing.get("status") in {"queued", "running"}:
                    raise ValueError(f"workflow {workflow_id} is already active")
        if kwargs.get("resume") and workflow_id and not self.state_store.exists(workflow_id):
            raise FileNotFoundError(f"Workflow checkpoint not found: {workflow_id}")
        return self.start_workflow(**kwargs)

    def resume_workflow(self, workflow_id: str, **kwargs) -> dict:
        return self.submit_workflow(workflow_id=workflow_id, resume=True, **kwargs)

    def start_workflow(
        self,
        *,
        workflow: str = "bpel",
        workflow_file: str | None = None,
        workflow_id: str | None = None,
        resume: bool = False,
        max_steps: int = 10,
        max_workers: Optional[int] = None,
        max_activity_workers: Optional[int] = None,
        max_agent_workers: Optional[int] = None,
        max_retries: int = 1,
        retry_backoff: float = 0.2,
        request_timeout: float = 5.0,
        mock_eval_score: Optional[int] = None,
        mock_decision: Optional[str] = None,
        initial_context: dict | None = None,
        attachments: Optional[list[dict]] = None,
        task_goal: Optional[str] = None,
        required_skills: Optional[list[str]] = None,
        auto_decompose: bool = False,
    ) -> dict:
        workflow_id = workflow_id or new_workflow_id()
        generated_workflow_file = None
        if task_goal and (auto_decompose or not workflow_file):
            generated_workflow_file = self.task_decomposer.write_bpel(
                task_goal,
                output_dir=os.path.join(self.state_dir, "generated_workflows"),
                workflow_id=workflow_id,
                required_skills=required_skills,
            )
            workflow = "bpel"
            workflow_file = str(generated_workflow_file)
        attachments = normalize_attachments(attachments or [])
        with self._lock:
            if self._closed:
                raise RuntimeError("workflow manager is already shut down")
            existing = self._jobs.get(workflow_id)
            if existing and existing["status"] in {"queued", "running"}:
                raise ValueError(f"Workflow is already active: {workflow_id}")
            if resume and not self.state_store.exists(workflow_id):
                raise FileNotFoundError(f"Workflow checkpoint not found: {workflow_id}")

            now = utc_now_iso()
            job = {
                "workflow_id": workflow_id,
                "workflow": workflow,
                "workflow_file": workflow_file,
                "mode": self.mode,
                "status": "queued",
                "submitted_at": now,
                "started_at": None,
                "finished_at": None,
                "last_error": None,
                "state_path": str(self.state_store.state_path(workflow_id)),
                "attachments": deepcopy(attachments),
                "task_goal": task_goal,
                "generated_workflow_file": str(generated_workflow_file) if generated_workflow_file else None,
            }
            self._jobs[workflow_id] = job
        future = self._executor.submit(
            self._run_workflow,
            workflow_id,
            workflow,
            workflow_file,
            resume,
            max_steps,
            max_workers,
            max_activity_workers,
            max_agent_workers,
            max_retries,
            retry_backoff,
            request_timeout,
            mock_eval_score,
            mock_decision,
            deepcopy(initial_context or {}),
            attachments,
        )
        with self._lock:
            self._jobs[workflow_id]["future"] = future
        future.add_done_callback(
            lambda _future, finished_id=workflow_id: self._finalize_job(finished_id)
        )
        return self.get_workflow(workflow_id)

    def list_workflows(self) -> list[dict]:
        with self._lock:
            jobs = [dict(job) for job in self._jobs.values()]
        return [self._job_snapshot(job) for job in jobs]

    def workflow_count(self) -> int:
        """Return the workflow count without copying workflow result payloads."""
        with self._lock:
            return len(self._jobs)

    def memory_metrics(self) -> dict:
        with self._lock:
            statuses: dict[str, int] = {}
            for job in self._jobs.values():
                status = str(job.get("status") or "unknown")
                statuses[status] = statuses.get(status, 0) + 1
            jobs = len(self._jobs)
        checkpoint_stats = getattr(self.state_store, "stats", lambda: {})()
        return {
            "process_rss_bytes": process_rss_bytes(),
            "retained_jobs": jobs,
            "max_terminal_history": self.max_terminal_history,
            "jobs_by_status": statuses,
            "checkpoint_store": checkpoint_stats,
        }

    def get_workflow(self, workflow_id: str, include_checkpoint: bool = False) -> dict:
        with self._lock:
            job = self._jobs.get(workflow_id)
            if job is not None:
                result = dict(job)
            else:
                result = None
        if result is None:
            if not self.state_store.exists(workflow_id):
                raise KeyError(workflow_id)
            result = {"workflow_id": workflow_id, "status": "checkpoint_only", "state_path": str(self.state_store.state_path(workflow_id))}
        # Job updates replace values; expensive artifact copies do not need to
        # hold the lifecycle lock used by health and brief status readers.
        result = self._job_snapshot(result)
        if include_checkpoint and self.state_store.exists(workflow_id):
            result["checkpoint"] = self.state_store.load(workflow_id)
        return result

    def get_workflow_brief(self, workflow_id: str) -> dict:
        """Status-only snapshot (hundreds of bytes) for fast pollers.

        ``get_workflow`` deep-copies the whole job context — with the full
        result artifacts and (when requested) the multi-MB checkpoint file —
        so serving it at 20 Hz serializes the single-threaded commander and
        delays every consumer. Pollers that only need the lifecycle state
        (the AMOS Director checkpoint monitor) must use this instead."""
        brief_keys = (
            "workflow_id",
            "workflow",
            "workflow_file",
            "mode",
            "status",
            "submitted_at",
            "started_at",
            "finished_at",
            "current_activatity",
            "current_activity",
            "run_id",
            "last_error",
            "recovery_events",
        )
        with self._lock:
            job = self._jobs.get(workflow_id)
            if job is not None:
                result = {key: deepcopy(job[key]) for key in brief_keys if key in job}
                commander = self._active_commanders.get(workflow_id)
                enabled = (os.environ.get("A2A_AGENT_FAULT_DEMO") == "1" and self.mode == "remote"
                           and commander is not None and commander.lease_heartbeat_check_interval > 0)
                result["fault_demo"] = {"enabled": enabled, "targets": [
                    {key: lease[key] for key in ("instance_key", "work_item", "role")}
                    for lease in self.list_agent_leases() if lease["workflow_id"] == workflow_id
                ] if enabled else []}
                return result
        metadata = self.state_store.brief_metadata(workflow_id)
        if metadata is not None:
            cache_key = (workflow_id, metadata.get("checkpoint_version"))
            with self._lock:
                events = self._recovery_archive.get(cache_key)
            if events is None:
                context = self.get_checkpoint(workflow_id).get("context", {})
                events = context.get("recovery_events", [])
                with self._lock:
                    self._recovery_archive[cache_key] = deepcopy(events)
                    while len(self._recovery_archive) > 32:
                        self._recovery_archive.popitem(last=False)
            return {"workflow_id": workflow_id, "status": "checkpoint_only", **metadata,
                    "recovery_events": deepcopy(events)}
        raise KeyError(workflow_id)

    def list_agent_leases(self) -> list[dict]:
        if self.lease_manager is None:
            return []
        return self.lease_manager.list_leases()

    def inject_agent_fault(self, workflow_id: str, instance_key: str, work_item: str) -> dict:
        """One-shot lease failure, gated for rehearsals; never kill a process."""
        if os.environ.get("A2A_AGENT_FAULT_DEMO") != "1" or self.mode != "remote":
            raise ValueError("Agent 故障演练未开启，需设置 A2A_AGENT_FAULT_DEMO=1 并使用 remote 模式")
        with self._lock:
            commander = self._active_commanders.get(workflow_id)
            if commander is None or commander.lease_heartbeat_check_interval <= 0:
                raise ValueError("当前工作流没有可演练的运行实例")
            matching = any(lease["workflow_id"] == workflow_id and
                           lease["instance_key"] == instance_key and lease["work_item"] == work_item
                           for lease in self.list_agent_leases())
            if not matching:
                raise ValueError("所选实例已不在执行该活动，请刷新后重试")
            with commander._demo_fault_lock:
                key = (instance_key, work_item)
                if key in commander._demo_faults:
                    raise ValueError("该实例的故障注入正在处理中")
                commander._demo_faults.add(key)
        return {"accepted": True, "workflow_id": workflow_id, "instance_key": instance_key,
                "work_item": work_item, "kind": "injected_lease_failure"}

    def list_agents(self) -> list[dict]:
        if self.registry is None:
            return []
        return self.registry.discover_service("A2A-Agent")

    def get_checkpoint(self, workflow_id: str) -> dict:
        if not self.state_store.exists(workflow_id):
            raise KeyError(f"Workflow checkpoint not found: {workflow_id}")
        return self.state_store.load(workflow_id)

    def get_work_list(self, workflow_id: str) -> list[dict]:
        return self.get_checkpoint(workflow_id).get("context", {}).get("work_list", [])

    def get_trace(self, workflow_id: str) -> list[dict]:
        context = self.get_checkpoint(workflow_id).get("context", {})
        ledger = context.get("selection_events", [])
        if not ledger:
            return context.get("trace", [])
        return ledger + [row for row in context.get("trace", [])
                         if row.get("event_type") != "agent_selection_decided"]

    def wait_for_workflow(self, workflow_id: str, timeout: float | None = None) -> dict:
        with self._lock:
            if workflow_id not in self._jobs:
                raise KeyError(workflow_id)
            future = self._jobs[workflow_id].get("future")
        if future is not None:
            future.result(timeout=timeout)
        result = self.get_workflow(workflow_id)
        if self.state_store.exists(workflow_id):
            result["checkpoint"] = self.state_store.load(workflow_id)
        return result

    def shutdown(self, wait: bool = True) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._executor.shutdown(wait=wait)
        if self.lease_manager is not None:
            close = getattr(self.lease_manager, "close", None)
            if callable(close):
                close()
        if self.registry is not None:
            close = getattr(self.registry, "close", None)
            if callable(close):
                close()

    @traced_method(
        "a2a.workflow.run",
        lambda self, workflow_id, workflow, *args, **kwargs: {
            "a2a.workflow_id": str(workflow_id),
            "a2a.workflow_type": str(workflow),
            "a2a.mode": str(self.mode),
        },
    )
    def _run_workflow(
        self,
        workflow_id: str,
        workflow: str,
        workflow_file: str | None,
        resume: bool,
        max_steps: int,
        max_workers: Optional[int],
        max_activity_workers: Optional[int],
        max_agent_workers: Optional[int],
        max_retries: int,
        retry_backoff: float,
        request_timeout: float,
        mock_eval_score: Optional[int],
        mock_decision: Optional[str],
        initial_context: dict,
        attachments: list[dict],
    ) -> None:
        self._update_job(workflow_id, status="running", started_at=utc_now_iso())
        try:
            commander = self.commander_factory(
                mode=self.mode,
                workflow=workflow,
                workflow_file=workflow_file,
                workflow_id=workflow_id,
                state_dir=self.state_dir,
                resume=resume,
                mock_eval_score=mock_eval_score,
                mock_decision=mock_decision,
                max_workers=max_workers,
                max_activity_workers=max_activity_workers,
                max_agent_workers=max_agent_workers,
                max_retries=max_retries,
                retry_backoff=retry_backoff,
                request_timeout=request_timeout,
                initial_context=initial_context,
                registry=self.registry,
                lease_manager=self.lease_manager,
            )
            commander.recovery_observer = lambda events: self._update_job(
                workflow_id, recovery_events=deepcopy(events)
            )
            commander._demo_fault_lock = threading.Lock()
            commander._demo_faults = set()
            with self._lock:
                self._active_commanders[workflow_id] = commander
            if attachments:
                commander.merge_external_attachments(attachments)
            if workflow == "bpel":
                context = commander.run_bpel_workflow()
            else:
                context = commander.run_dynamic_battle_scenario(max_steps=max_steps)
            self._update_job(
                workflow_id,
                status=context.get("workflow_status", "completed"),
                finished_at=utc_now_iso(),
                current_activity=context.get("current_activity") or context.get("current_activatity"),
                last_error=context.get("last_error"),
                trace_count=len(context.get("trace", [])),
                recovery_events=deepcopy(context.get("recovery_events", [])),
            )
        except Exception as exc:
            self._update_job(
                workflow_id,
                status="failed",
                finished_at=utc_now_iso(),
                last_error=str(exc),
            )
            raise
        finally:
            with self._lock:
                self._active_commanders.pop(workflow_id, None)
            if self.lease_manager is not None:
                self.lease_manager.release_workflow(
                    workflow_id, cleanup_agents=True
                )

    def _update_job(self, workflow_id: str, **updates) -> None:
        with self._lock:
            self._jobs[workflow_id].update(updates)

    def _finalize_job(self, workflow_id: str) -> None:
        """Drop heavy terminal references and retain bounded metadata only."""
        terminal_states = {"completed", "failed", "error", "cancelled", "paused"}
        with self._lock:
            job = self._jobs.get(workflow_id)
            if job is None:
                return
            job.pop("future", None)
            job.pop("result", None)
            job.pop("attachments", None)
            terminal_ids = [
                key
                for key, value in self._jobs.items()
                if str(value.get("status") or "").lower() in terminal_states
            ]
            while len(terminal_ids) > self.max_terminal_history:
                expired = terminal_ids.pop(0)
                if expired != workflow_id:
                    self._jobs.pop(expired, None)

    @staticmethod
    def _job_snapshot(job: dict) -> dict:
        """Return manager metadata only.

        Terminal ``result`` values can be several megabytes.  Status, list and
        health endpoints never need that payload; consumers retrieve the
        persisted checkpoint exactly once when they need terminal evidence.
        """
        return {
            key: deepcopy(value)
            for key, value in job.items()
            if key not in {"future", "result"}
        }


CommanderWorkflowManager = WorkflowManager
