from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
import json
import re
from typing import Iterable, Optional

from commander_agent.distributed_lock import DistributedLockHandle
from commander_agent.scheduling_policy import SchedulingPolicy
from model_registry import instance_has_model
from workflow_state_store import utc_now_iso


@dataclass(frozen=True)
class AgentLease:
    # A lease is the immutable hand-off record shared by scheduling, tracing,
    # and cleanup. The target still carries the latest registry snapshot.
    instance_key: str
    service_name: str
    role: str
    workflow_id: str
    work_item: str
    acquired_at: str
    target: dict
    slot_id: int = 0
    lock_handle: Optional[DistributedLockHandle] = None

    @property
    def slot_key(self) -> str:
        # Slot identity allows one Agent process to serve several concurrent
        # tasks without confusing release of one task with another.
        return f"{self.instance_key}:slot:{self.slot_id}"

    def snapshot(self) -> dict:
        # Evidence must be JSON-safe, so expose lock ownership as fields rather
        # than serializing the lock implementation itself.
        snapshot = asdict(self)
        handle = snapshot.pop("lock_handle", None)
        snapshot["distributed_lock"] = bool(handle)
        snapshot["slot_key"] = self.slot_key
        if handle:
            snapshot["distributed_lock_key"] = handle["key"]
        return snapshot


class AgentLeaseManager:
    """Coordinates exclusive Agent use for Commanders in one manager process."""

    def __init__(
        self,
        registry,
        service_name: str = "A2A-Agent",
        circuit_breaker=None,
        distributed_lock=None,
        resource_aware: bool = True,
        resource_limits: Optional[dict] = None,
        scheduling_policy: Optional[SchedulingPolicy] = None,
    ):
        # The manager keeps only short-lived local coordination state; Nacos
        # metadata remains the cross-process source of truth.
        self.registry = registry
        self.service_name = service_name
        self.circuit_breaker = circuit_breaker
        self.distributed_lock = distributed_lock
        self.resource_aware = bool(resource_aware)
        self.resource_limits = dict(resource_limits or {})
        self.scheduling_policy = scheduling_policy or SchedulingPolicy(
            resource_aware=self.resource_aware,
            resource_limits=self.resource_limits,
        )
        self._lock = threading.RLock()
        self._leases: dict[str, AgentLease] = {}
        self._workflow_targets: dict[str, dict[str, dict]] = {}

    @staticmethod
    def instance_key(target: dict) -> str:
        # IP and port distinguish same-role instances for ranking and evidence.
        return f"{target.get('ip')}:{target.get('port')}"

    def acquire_one(
        self,
        role: str,
        workflow_id: str,
        work_item: str,
        exclude_keys: Optional[Iterable[str]] = None,
        required_skill: Optional[str] = None,
        required_skills: Optional[Iterable[str]] = None,
        required_model: Optional[str] = None,
    ) -> Optional[AgentLease]:
        # Candidates arrive already ranked; acquire_one tries them in order and
        # records skipped instances so the UI can explain the selection.
        with self._lock:
            excluded = set(exclude_keys or [])
            skipped = []
            for target in self._discover_idle(
                role,
                required_skill=required_skill,
                required_skills=required_skills,
                required_model=required_model,
            ):
                key = self.instance_key(target)
                if (
                    key in excluded
                    or not self._has_available_capacity(target)
                ):
                    # Exclusion and capacity are hard constraints, not score
                    # penalties, because dispatch must never overbook a slot.
                    skipped.append(key)
                    continue
                lease = self._acquire(target, role, workflow_id, work_item)
                if lease is not None:
                    # Preserve the alternatives for the Agent ranking panel.
                    lease.target["_selection_skipped"] = list(skipped)
                    return lease
                skipped.append(key)
        return None

    def acquire_all(
        self,
        role: str,
        workflow_id: str,
        work_item: str,
        limit: Optional[int] = None,
        required_skill: Optional[str] = None,
        required_skills: Optional[Iterable[str]] = None,
        required_model: Optional[str] = None,
    ) -> list[AgentLease]:
        # acquire_all is used by fan-out workflows; it still applies the same
        # ranked candidate order and per-instance capacity checks.
        leases = []
        with self._lock:
            for target in self._discover_idle(
                role,
                required_skill=required_skill,
                required_skills=required_skills,
                required_model=required_model,
            ):
                key = self.instance_key(target)
                if not self._has_available_capacity(target):
                    # A healthy instance may still be full, so continue rather
                    # than treating it as a failed candidate.
                    continue
                lease = self._acquire(target, role, workflow_id, work_item)
                if lease is None:
                    continue
                leases.append(lease)
                if limit is not None and len(leases) >= limit:
                    # The caller controls fan-out size; stop after the requested
                    # number without probing lower-ranked instances.
                    break
        return leases

    def release(
        self,
        lease: AgentLease,
        *,
        status: str = "idle",
        metadata_updates: Optional[dict] = None,
        remove_keys: Optional[Iterable[str]] = None,
    ) -> None:
        # Release recomputes the aggregate state for this instance so a second
        # slot remains busy until its own lease is released.
        with self._lock:
            current = self._leases.get(lease.slot_key)
            if current != lease:
                # An old callback must not release a newer lease for the same
                # slot after a retry or failover.
                return
            metadata = lease.target.get("metadata", {}) or {}
            active_before = max(
                self._as_int(metadata.get("active_tasks"), 0),
                self._local_active_count(lease.instance_key),
            )
            self._leases.pop(lease.slot_key, None)
            if lease.lock_handle and not self.distributed_lock.is_owned(lease.lock_handle):
                # A lost distributed lock is fail-closed; do not publish a
                # misleading idle state that another process could reuse.
                return
            active_after = max(
                self._local_active_count(lease.instance_key),
                active_before - 1,
            )
            remaining_leases = [
                item
                for item in self._leases.values()
                if item.instance_key == lease.instance_key
            ]
            max_concurrent = self._max_concurrent_tasks(lease.target)
            if status == "idle" and active_after > 0:
                status = "busy"
            execution_status = self._execution_status(active_after, max_concurrent, status)
            updates = {
                "status": status,
                "active_tasks": str(active_after),
                "available_task_slots": str(max(0, max_concurrent - active_after)),
                "task_execution_status": execution_status,
            }
            if remaining_leases and status != "unavailable":
                # Keep one representative lease in Nacos for operators while
                # the local map retains the full per-slot detail.
                representative = remaining_leases[-1]
                updates.update(
                    {
                        "lease_workflow_id": representative.workflow_id,
                        "lease_work_item": representative.work_item,
                        "lease_acquired_at": representative.acquired_at,
                        "lease_slot_id": str(representative.slot_id),
                        "lease_lock_backend": (
                            "redis" if representative.lock_handle else "process"
                        ),
                    }
                )
                if representative.lock_handle:
                    updates["lease_lock_key"] = representative.lock_handle.key
            updates.update(metadata_updates or {})
            cleanup_keys = []
            if not remaining_leases or status == "unavailable":
                # Remove lease fields only when no task still owns the Agent.
                cleanup_keys.extend(
                    [
                        "lease_workflow_id",
                        "lease_work_item",
                        "lease_acquired_at",
                        "lease_lock_backend",
                        "lease_lock_key",
                        "lease_slot_id",
                    ]
                )
            elif not remaining_leases[-1].lock_handle:
                cleanup_keys.append("lease_lock_key")
            if status == "idle" and active_after == 0:
                # Clear prior failure context after a clean return to idle.
                cleanup_keys.extend(
                    [
                        "unavailable_workflow_id",
                        "unavailable_work_item",
                        "unavailable_at",
                        "unavailable_reason",
                        "unavailable_error_code",
                        "unavailable_error_category",
                    ]
                )
            cleanup_keys.extend(remove_keys or [])
            try:
                # Registry metadata is the observable hand-off between the
                # scheduler, failover monitor, and frontend.
                self.registry.update_instance_metadata(
                    lease.service_name,
                    lease.target,
                    metadata_updates=updates,
                    remove_keys=cleanup_keys,
                )
            finally:
                if lease.lock_handle:
                    # Always release distributed ownership, including when the
                    # registry update itself fails.
                    self.distributed_lock.release(lease.lock_handle)

    def release_workflow(self, workflow_id: str, *, cleanup_agents: bool = False) -> None:
        # Workflow cleanup is idempotent: collect matching leases first, then
        # release them through the same per-slot path used by normal completion.
        with self._lock:
            leases = [
                lease
                for lease in self._leases.values()
                if lease.workflow_id == workflow_id
            ]
        for lease in leases:
            self.release(lease)
        with self._lock:
            targets = list(self._workflow_targets.pop(workflow_id, {}).values())
        if cleanup_agents:
            # Remote cleanup is optional because a terminal Agent may already
            # have disappeared during a failover demonstration.
            for target in targets:
                try:
                    from a2a_protocol.client import A2AClient

                    A2AClient(
                        target.get("ip"), target.get("port"), timeout=1
                    ).cleanup_workflow(workflow_id)
                except Exception:
                    # Cleanup is best-effort; LRU limits still prevent growth
                    # if an Agent disappears before the terminal callback.
                    continue

    def is_current(self, lease: AgentLease) -> bool:
        # Callbacks use this guard to reject stale completion events after a
        # slot has been reassigned.
        with self._lock:
            if self._leases.get(lease.slot_key) != lease:
                return False
            if lease.lock_handle:
                return self.distributed_lock.is_owned(lease.lock_handle)
            return True

    def latest_instance(self, lease: AgentLease) -> Optional[dict]:
        # Read the latest registry snapshot before freshness checks; the lease
        # target is only a fallback for lightweight test doubles.
        finder = getattr(self.registry, "find_instance", None)
        if finder is None:
            return lease.target
        return finder(lease.service_name, lease.target)

    def is_lease_fresh(self, lease: AgentLease) -> bool:
        # Freshness combines local ownership with the registry heartbeat state.
        if not self.is_current(lease):
            return False

        checker = (
            getattr(self.registry, "is_instance_fresh", None)
            or getattr(self.registry, "_is_instance_fresh", None)
        )
        if checker is None:
            return True

        latest = self.latest_instance(lease)
        if latest is None:
            return False
        return bool(checker(latest))

    def list_leases(self) -> list[dict]:
        with self._lock:
            return [lease.snapshot() for lease in self._leases.values()]

    def has_matching_lease(self, role, *, required_skill=None, required_skills=None,
                           exclude_keys=()) -> bool:
        """Distinguish a shared worker occupied by another task from a missing worker."""
        # A matching lease is useful for diagnostics: it separates contention
        # from discovery failure without changing scheduling behavior.
        requirements = self._skill_requirements(required_skill, required_skills)
        with self._lock:
            return any(
                lease.instance_key not in exclude_keys
                and (self._instance_has_skills(lease.target, requirements)
                     if requirements else lease.role == role)
                for lease in self._leases.values()
            )

    def close(self):
        # Close releases all local leases before closing the distributed lock
        # backend, preserving the lock-release ordering guarantee.
        with self._lock:
            leases = list(self._leases.values())
        for lease in leases:
            self.release(lease)
        if self.distributed_lock is not None:
            self.distributed_lock.close()

    def _discover_idle(
        self,
        role: str,
        required_skill: Optional[str] = None,
        required_skills: Optional[Iterable[str]] = None,
        required_model: Optional[str] = None,
    ) -> list[dict]:
        # Discovery is intentionally layered: capacity first, stale-busy
        # recovery second, circuit-open candidates last.
        skill_requirements = self._skill_requirements(required_skill, required_skills)
        idle = self._discover_capacity_candidates(role, skill_requirements)
        if self.distributed_lock is not None:
            # A Redis lock with no owner is evidence that a busy registry row is
            # stale and can be returned to the candidate pool safely.
            idle.extend(
                self._recover_stale_busy_instances(
                    role,
                    required_skill=required_skill,
                    required_skills=skill_requirements,
                )
            )
        if self.circuit_breaker is None:
            # Without a breaker there is no unavailable pool to merge.
            return self._apply_selection_filters(idle, required_model)

        unavailable_tags = (
            {"status": "unavailable"}
            if skill_requirements
            else {"role": role, "status": "unavailable"}
        )
        unavailable = self.registry.discover_service(
            self.service_name,
            unavailable_tags,
        )
        if skill_requirements:
            unavailable = self._filter_by_skill(unavailable, skill_requirements)
        candidates = []
        seen = set()
        for target in [*idle, *unavailable]:
            key = self.instance_key(target)
            if key in seen:
                # The same instance can appear in idle and unavailable views;
                # retain one copy so ranking and evidence stay deterministic.
                continue
            seen.add(key)
            candidates.append(target)
        return self._apply_selection_filters(candidates, required_model)

    def _discover_capacity_candidates(self, role: str, skill_requirements: list[str]) -> list[dict]:
        # Query both idle and busy rows because a busy instance may still have
        # an unused concurrent slot.
        statuses = ("idle", "busy")
        candidates = []
        seen = set()
        for status in statuses:
            tags = {"status": status} if skill_requirements else {"role": role, "status": status}
            for target in self.registry.discover_service(self.service_name, tags):
                key = self.instance_key(target)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(target)
        if skill_requirements:
            # Skills are filtered after discovery because Nacos tags are stored
            # as flexible JSON/string metadata across Agent versions.
            candidates = self._filter_by_skill(candidates, skill_requirements)
        return [
            target
            for target in candidates
            if self._has_available_capacity(target)
        ]

    def _apply_selection_filters(
        self,
        candidates: list[dict],
        required_model: Optional[str] = None,
    ) -> list[dict]:
        """Apply hard constraints and rank candidates by scheduling policy."""
        # Required models are a hard filter; the scheduling policy then ranks
        # all remaining same-role instances for the frontend comparison table.
        result = list(candidates)
        if required_model:
            # Model matching uses normalized metadata so versioned cards can be
            # selected without exposing implementation details in the UI.
            result = [
                target
                for target in result
                if instance_has_model(target.get("metadata", {}) or {}, required_model)
            ]
        return self.scheduling_policy.rank(
            result,
            instance_key=self.instance_key,
        )

    def record_feedback(
        self,
        lease: AgentLease,
        *,
        success: bool,
        latency_ms: Optional[float] = None,
        error_code: Optional[str] = None,
    ) -> dict:
        # Feedback is keyed by stable instance identity so future rankings can
        # compare same-role replicas across workflows.
        feedback = self.scheduling_policy.record_feedback(
            lease.instance_key,
            success=success,
            latency_ms=latency_ms,
            error_code=error_code,
        )
        return feedback.snapshot()

    def feedback_snapshot(self) -> dict:
        # Expose a serializable view for evidence and UI ranking panels.
        return self.scheduling_policy.feedback_snapshot()

    @staticmethod
    def _as_float(value, default=None):
        # Registry metadata is stringly typed; tolerant conversion keeps one
        # malformed optional metric from breaking dispatch.
        if value in (None, ""):
            return default
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _as_int(value, default=0):
        # Capacity counters may arrive as JSON numbers or numeric strings.
        if value in (None, ""):
            return default
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    def _max_concurrent_tasks(self, target: dict) -> int:
        # Never allow a zero/negative configured limit to make an Agent appear
        # available while its slot list is empty.
        metadata = target.get("metadata", {}) or {}
        return max(1, self._as_int(metadata.get("max_concurrent_tasks"), 1))

    def _local_active_count(self, instance_key: str) -> int:
        # Local leases complement registry active_tasks during propagation lag.
        return sum(1 for lease in self._leases.values() if lease.instance_key == instance_key)

    def _active_task_count(self, target: dict) -> int:
        # Use the larger observed count so a just-acquired local lease cannot
        # be overwritten by an older registry snapshot.
        metadata = target.get("metadata", {}) or {}
        return max(
            self._as_int(metadata.get("active_tasks"), 0),
            self._local_active_count(self.instance_key(target)),
        )

    def _has_available_capacity(self, target: dict) -> bool:
        # Readiness and saturation are hard gates before score comparison.
        metadata = target.get("metadata", {}) or {}
        if str(metadata.get("agent_run_state", "ready")).lower() in {"not_ready", "unavailable"}:
            return False
        if str(metadata.get("task_execution_status", "")).lower() == "saturated":
            return False
        return self._active_task_count(target) < self._max_concurrent_tasks(target)

    @staticmethod
    def _execution_status(active_tasks: int, max_concurrent_tasks: int, status: str) -> str:
        # Keep status vocabulary aligned with registry metadata and UI badges.
        if status == "unavailable":
            return "unavailable"
        if active_tasks <= 0:
            return "idle"
        if active_tasks >= max_concurrent_tasks:
            return "saturated"
        return "busy"

    def _recover_stale_busy_instances(
        self,
        role: str,
        required_skill: Optional[str] = None,
        required_skills: Optional[Iterable[str]] = None,
    ) -> list[dict]:
        # Reclaim only when every possible lock is free; uncertainty never
        # results in automatic reuse of a potentially active Agent.
        recovered = []
        skill_requirements = self._skill_requirements(required_skill, required_skills)
        tags = {"status": "busy"} if skill_requirements else {"role": role, "status": "busy"}
        busy_instances = self.registry.discover_service(
            self.service_name,
            tags,
        )
        if skill_requirements:
            busy_instances = self._filter_by_skill(busy_instances, skill_requirements)
        for target in busy_instances:
            # Check legacy and per-slot keys because older Agents used one lock
            # while newer Agents support concurrent slot leases.
            metadata = target.get("metadata", {}) or {}
            lock_keys = []
            legacy_lock_key = metadata.get("lease_lock_key")
            if legacy_lock_key:
                lock_keys.append(legacy_lock_key)
            max_concurrent = self._max_concurrent_tasks(target)
            key = self.instance_key(target)
            for slot_id in range(max_concurrent):
                lock_keys.append(
                    self.distributed_lock.resource_key(
                        self._lock_resource_name(key, slot_id)
                    )
                )
            if not lock_keys:
                continue
            try:
                if any(self.distributed_lock.is_key_locked(lock_key) for lock_key in lock_keys):
                    # A live lock is definitive evidence that the busy state is
                    # still owned by another process.
                    continue
            except Exception:
                # Redis uncertainty is fail-closed: never reclaim the Agent.
                continue
            self.registry.update_instance_metadata(
                # Only after all locks are free do we publish the idle state.
                self.service_name,
                target,
                metadata_updates={
                    "status": "idle",
                    "active_tasks": "0",
                    "available_task_slots": str(max_concurrent),
                    "task_execution_status": "idle",
                },
                remove_keys=[
                    "lease_workflow_id",
                    "lease_work_item",
                    "lease_acquired_at",
                    "lease_lock_backend",
                    "lease_lock_key",
                    "lease_slot_id",
                ],
            )
            recovered.append(target)
        return recovered

    @classmethod
    def _filter_by_skill(
        cls,
        instances: list[dict],
        required_skills,
    ) -> list[dict]:
        # Apply the complete skill set as an AND condition; partial matches are
        # not safe substitutes for a workflow's required capabilities.
        requirements = cls._skill_requirements(None, required_skills)
        return [
            instance
            for instance in instances
            if cls._instance_has_skills(instance, requirements)
        ]

    @classmethod
    def _instance_has_skill(cls, instance: dict, required_skill: str) -> bool:
        # Prefer canonical skill_ids but retain legacy skills/capabilities keys
        # for agents registered before the metadata schema was unified.
        required = cls._normalize_token(required_skill)
        if not required:
            return False
        metadata = instance.get("metadata", {}) or {}
        for token in cls._skill_ids_from_metadata(metadata):
            normalized = cls._normalize_token(token)
            if normalized == required:
                return True
        return False

    @classmethod
    def _skill_ids_from_metadata(cls, metadata: dict) -> list[str]:
        # IDs are used for exact dispatch matching; display names are handled by
        # the broader token parser below.
        explicit = metadata.get("skill_ids")
        if explicit:
            return cls._split_metadata_values(explicit, ids_only=True)
        values = []
        for key in ("skills", "skill", "capabilities", "capability"):
            value = metadata.get(key)
            if value:
                values.extend(cls._split_metadata_values(value, ids_only=True))
        return values

    @classmethod
    def _split_metadata_values(cls, value, *, ids_only: bool = False) -> list[str]:
        # Accept JSON arrays and comma/semicolon/whitespace-separated legacy
        # strings so all deployed Agent versions remain discoverable.
        if not value:
            return []
        if isinstance(value, (list, tuple, set)):
            items = list(value)
        else:
            text = str(value)
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = None
            items = parsed if isinstance(parsed, list) else re.split(r"[,;\s]+", text)
        result = []
        for item in items:
            if isinstance(item, dict):
                if item.get("id"):
                    result.append(str(item["id"]))
            elif item not in (None, ""):
                result.append(str(item))
        return result

    @classmethod
    def _instance_has_skills(cls, instance: dict, required_skills: Iterable[str]) -> bool:
        # Every requested skill must be present on the same instance; skills
        # cannot be composed across two Agents during one lease.
        requirements = cls._skill_requirements(None, required_skills)
        if not requirements:
            return False
        return all(cls._instance_has_skill(instance, skill) for skill in requirements)

    @classmethod
    def _skill_tokens_from_metadata(cls, metadata: dict) -> list[str]:
        # Build searchable tokens from IDs, names, descriptions, and tags for
        # compatibility with human-readable registration metadata.
        raw_values = []
        for key in ("skills", "skill", "capabilities", "capability"):
            value = metadata.get(key)
            if value:
                raw_values.append(value)

        tokens = []
        for value in raw_values:
            if isinstance(value, (list, tuple, set)):
                tokens.extend(str(item) for item in value)
                continue
            text = str(value)
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict):
                        tokens.extend(
                            str(part)
                            for part in [
                                item.get("id"),
                                item.get("name"),
                                item.get("description"),
                                *(item.get("tags") or []),
                            ]
                            if part
                        )
                    else:
                        tokens.append(str(item))
                continue
            tokens.extend(part for part in re.split(r"[,;\s]+", text) if part)
        return tokens

    @staticmethod
    def _normalize_token(value: str) -> str:
        # Ignore punctuation differences when comparing names from YAML cards
        # and runtime metadata.
        return re.sub(r"[\s_\-]+", "", str(value or "").strip().lower())

    @staticmethod
    def _skill_requirements(
        required_skill: Optional[str],
        required_skills: Optional[Iterable[str]],
    ) -> list[str]:
        # Normalize one required_skill plus an optional iterable into one stable
        # ordered list, preserving the primary requirement first.
        if isinstance(required_skills, str):
            values = [part.strip() for part in re.split(r"[,;\s]+", required_skills) if part.strip()]
        else:
            values = [str(skill) for skill in (required_skills or []) if skill]
        if required_skill and required_skill not in values:
            values.insert(0, required_skill)
        return values

    def _circuit_allows(self, target: dict) -> bool:
        # Circuit state is another hard gate: a high resource score cannot
        # override a known failing endpoint.
        if self.circuit_breaker is None:
            return True
        return self.circuit_breaker.allow_request(target)

    def _acquire(
        self,
        target: dict,
        role: str,
        workflow_id: str,
        work_item: str,
    ) -> Optional[AgentLease]:
        # Acquire the first free slot, then publish busy metadata only after
        # local/distributed ownership has been secured.
        key = self.instance_key(target)
        slot_id = None
        lock_handle = None
        for candidate_slot in self._available_slot_ids(target):
            # Redis locking coordinates multiple Commander processes; the
            # in-process path still uses the same slot semantics for tests.
            if self.distributed_lock is None:
                slot_id = candidate_slot
                break
            lock_handle = self.distributed_lock.acquire(
                self._lock_resource_name(key, candidate_slot)
            )
            if lock_handle is not None:
                slot_id = candidate_slot
                break
        if slot_id is None:
            # All slots were occupied between discovery and acquisition.
            return None
        if not self._circuit_allows(target):
            # Release a lock taken speculatively when the breaker rejects the
            # endpoint just before lease publication.
            if lock_handle:
                self.distributed_lock.release(lock_handle)
            return None
        acquired_at = utc_now_iso()
        lease = AgentLease(
            instance_key=key,
            service_name=self.service_name,
            role=role,
            workflow_id=workflow_id,
            work_item=work_item,
            acquired_at=acquired_at,
            target=target,
            slot_id=slot_id,
            lock_handle=lock_handle,
        )
        self._leases[lease.slot_key] = lease
        try:
            # Store score/reasons with the lease so the evidence view can show
            # why this replica won without recomputing historical state.
            circuit_metadata = (
                self.circuit_breaker.metadata(key)
                if self.circuit_breaker is not None
                else {}
            )
            lock_metadata = {"lease_lock_backend": "process"}
            if lock_handle:
                lock_metadata = {
                    "lease_lock_backend": "redis",
                    "lease_lock_key": lock_handle.key,
                }
            active_tasks = self._active_task_count(target)
            max_concurrent = self._max_concurrent_tasks(target)
            scheduling_decision = target.get("_scheduling_decision") or {}
            self.registry.update_instance_metadata(
                self.service_name,
                target,
                metadata_updates={
                    "status": "busy",
                    "active_tasks": str(active_tasks),
                    "max_concurrent_tasks": str(max_concurrent),
                    "available_task_slots": str(max(0, max_concurrent - active_tasks)),
                    "task_execution_status": self._execution_status(
                        active_tasks,
                        max_concurrent,
                        "busy",
                    ),
                    "lease_workflow_id": workflow_id,
                    "lease_work_item": work_item,
                    "lease_slot_id": str(slot_id),
                    "lease_acquired_at": acquired_at,
                    "scheduling_score": str(scheduling_decision.get("score", "")),
                    "scheduling_reason": ",".join(scheduling_decision.get("reasons", [])),
                    **lock_metadata,
                    **circuit_metadata,
                },
            )
            self._workflow_targets.setdefault(workflow_id, {})[key] = {
                "ip": target.get("ip"),
                "port": target.get("port"),
            }
        except Exception:
            # Roll back both local and distributed ownership if registry
            # publication fails, preventing phantom busy slots.
            self._leases.pop(lease.slot_key, None)
            if lock_handle:
                self.distributed_lock.release(lock_handle)
            raise
        return lease

    def _available_slot_ids(self, target: dict) -> list[int]:
        # Return deterministic lowest-numbered free slots for stable evidence.
        max_concurrent = self._max_concurrent_tasks(target)
        key = self.instance_key(target)
        occupied = {
            lease.slot_id
            for lease in self._leases.values()
            if lease.instance_key == key
        }
        return [
            slot_id
            for slot_id in range(max_concurrent)
            if slot_id not in occupied
        ]

    def _lock_resource_name(self, instance_key: str, slot_id: int) -> str:
        # Include service, endpoint, and slot so separate services never share
        # a distributed lock by accident.
        return f"{self.service_name}:{instance_key}:slot:{slot_id}"
