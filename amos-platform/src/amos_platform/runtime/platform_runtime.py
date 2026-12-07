"""Shared single-process runtime for the simulation platform."""

from __future__ import annotations

from dataclasses import dataclass, field
from collections import OrderedDict
from copy import deepcopy
import threading
from typing import Any

from amos_platform.config import run_database_path
from amos_platform.runtime.mode import read_platform_mode
from amos_platform.runtime.run_context import RunContext


@dataclass
class PlatformRuntime:
    """Own the process-local simulation engine and analysis adapter."""

    context: RunContext = field(default_factory=lambda: RunContext(
        platform_mode=read_platform_mode(),
    ))
    _engine: Any = None
    _bridge: Any = None
    _director: Any = None
    _run_manifest_store: Any = None
    _workflow_locks: Any = field(default_factory=lambda: [threading.RLock() for _ in range(32)], repr=False)
    _workflow_cache_lock: Any = field(default_factory=threading.RLock, repr=False)
    _score_locks: Any = field(default_factory=lambda: [threading.RLock() for _ in range(32)], repr=False)
    _workflow_views: Any = field(default_factory=OrderedDict, repr=False)
    _workflow_projections: Any = field(default_factory=dict, repr=False)

    def invalidate_workflow_view(self, workflow_id: str) -> None:
        with self._workflow_locks[hash(workflow_id) % len(self._workflow_locks)]:
            with self._workflow_cache_lock:
                for cache in (self._workflow_views, self._workflow_projections):
                    for key in list(cache):
                        if key[1] == workflow_id:
                            del cache[key]

    def get_workflow_brief_view(self, workflow_id: str) -> dict[str, Any]:
        """Browser lifecycle poll; terminal result verification stays in full view."""
        payload = self.get_bridge().get_workflow_brief(workflow_id)
        from amos_platform.agents.a2a.agent_recovery import build_agent_recovery
        from amos_platform.agents.a2a.workflow_run_store import get_workflow_run_store
        submission = get_workflow_run_store().get(workflow_id) or {}
        run_id = submission.get("run_id") or payload.get("run_id")
        current_run_id = self.get_engine().clock.get("run_id")
        recovery = build_agent_recovery(
            payload.get("recovery_events", []), workflow_id=workflow_id,
            status=payload.get("status"), run_id=run_id,
            current=bool(run_id and current_run_id and run_id == current_run_id),
        )
        return {**{k: v for k, v in payload.items() if k != "recovery_events"},
                "workflow_id": workflow_id, "agent_recovery": recovery}

    def resume_workflow(self, workflow_id: str, **options: Any) -> dict[str, Any]:
        with self._workflow_locks[hash(workflow_id) % len(self._workflow_locks)]:
            self.invalidate_workflow_view(workflow_id)
            try:
                return self.get_bridge().resume_workflow(workflow_id, **options)
            finally:
                self.invalidate_workflow_view(workflow_id)

    def get_engine(self) -> Any:
        """Lazy-init and return the simulation engine."""
        if self._engine is None:
            from amos_platform.simulation.engine import SimEngine
            from amos_platform.data.scenario_repository import get_scenario

            self._engine = SimEngine()
            self._engine.lifecycle_callback = self._on_engine_lifecycle
            scenario = get_scenario(self.context.scenario_id)
            if scenario:
                self.context.seed = int(scenario.get("default_seed", self.context.seed))
                self._engine.load_scenario(scenario, seed=self.context.seed)
                self._engine.clock["scenario_id"] = self.context.scenario_id
                self._engine.clock["run_id"] = self.context.run_id
                self._engine.evaluate_media_captures()
        return self._engine

    def get_bridge(self) -> Any:
        """Lazy-init and return the configured A2A analysis adapter."""
        if self._bridge is None:
            from amos_platform.agents.commander_bridge import CommanderBridge

            self._bridge = CommanderBridge()
            self.context.agent_backend = self._bridge.mode
        return self._bridge

    def get_director(self) -> Any:
        """Lazy-init and return the server-side demonstration director."""
        if self._director is None:
            from amos_platform.agents.a2a.workflow_submission import submit_current_workflow
            from amos_platform.simulation.director import DirectorService

            def submit_checkpoint(context: dict[str, Any]) -> dict[str, Any]:
                return submit_current_workflow(
                    {
                        "scenario_id": context["scenario_id"],
                        "sim_context": True,
                        "options": {
                            "director_checkpoint_id": context.get("checkpoint_id"),
                        },
                    },
                    engine=self.get_engine(),
                    bridge=self.get_bridge(),
                    scenario_support=self.get_scenario_support(),
                    run_manifest_store=self.get_run_manifest_store(),
                    on_snapshot_captured=context.get("on_snapshot_captured"),
                )

            self._director = DirectorService(
                self,
                checkpoint_callback=submit_checkpoint,
                workflow_state_callback=self.get_workflow_status_view,
            )
        return self._director

    def get_workflow_status_view(self, workflow_id: str, light: bool = False) -> dict[str, Any]:
        """Status-first view for the Director checkpoint poller.

        The full view (``get_workflow_view``) performs three backend
        round-trips (status + work-list + trace) and builds the complete UI
        projection. The running-state poll only needs ``status``/``terminal``
        until the workflow ends, so poll the tiny brief payload while the
        workflow is live (the commander brief endpoint serves a few hundred
        bytes instead of the multi-MB full snapshot) and pay the full cost
        exactly once at the terminal poll.
        """
        from amos_platform.agents.a2a.workflow_view import TERMINAL_STATES

        if not light:
            return self.get_workflow_view(workflow_id)
        bridge = self.get_bridge()
        brief = getattr(bridge, "get_workflow_brief", None)
        if brief is not None:
            payload = brief(workflow_id)
            state = str(payload.get("status") or "unknown").lower()
            # Commander reports a workflow with a failed activity as
            # ``paused`` so it can be inspected or resumed.  The brief view
            # does not include activity counts, therefore a paused workflow
            # must be expanded once to distinguish a real failure from a
            # live/operator pause.  The full workflow view marks failed
            # activities terminal and lets the Director leave
            # ``awaiting_analysis`` instead of polling forever.
            if state in TERMINAL_STATES or state == "paused":
                return self.get_workflow_view(workflow_id)
            if payload.get("error"):
                return {
                    "workflow_id": workflow_id,
                    "status": state or "unknown",
                    "terminal": False,
                    "error": payload.get("error"),
                }
            return {
                "workflow_id": workflow_id,
                "status": state,
                "terminal": False,
            }
        status = bridge.get_workflow(workflow_id)
        status.setdefault("workflow_id", workflow_id)
        state = str(status.get("status") or "unknown").lower()
        if state in TERMINAL_STATES or state == "paused" or status.get("error"):
            return self.get_workflow_view(workflow_id)
        return {
            "workflow_id": workflow_id,
            "status": state,
            "terminal": False,
        }

    def get_workflow_view(self, workflow_id: str) -> dict[str, Any]:
        with self._workflow_locks[hash(workflow_id) % len(self._workflow_locks)]:
            return self._get_workflow_view_locked(workflow_id)

    def _get_workflow_view_locked(self, workflow_id: str) -> dict[str, Any]:
        """Read one backend workflow and project verified terminal output."""
        from amos_platform.agents.a2a.commander_projection import apply_commander_assessments
        from amos_platform.agents.a2a.workflow_run_store import get_workflow_run_store
        from amos_platform.agents.a2a.workflow_view import build_workflow_view

        bridge = self.get_bridge()
        status = bridge.get_workflow(workflow_id)
        status.setdefault("workflow_id", workflow_id)
        current_run_id = str(self.get_engine().clock.get("run_id") or "")
        cache_key = (current_run_id, workflow_id, status.get("run_id"), status.get("package_checksum"), status.get("updated_at"), status.get("finished_at"))
        completed = str(status.get("status") or "").lower() == "completed" and not status.get("error")
        with self._workflow_cache_lock:
            # Keep only the current engine run; never reuse a previous run's view.
            for cache in (self._workflow_views, self._workflow_projections):
                for key in list(cache):
                    if key[0] != current_run_id:
                        del cache[key]
            cached = self._workflow_views.get(cache_key) if completed else None
            if cached is not None:
                self._workflow_views.move_to_end(cache_key)
                return deepcopy(cached)
        submission = get_workflow_run_store().get(workflow_id)
        if not submission:
            run_id = str(status.get("run_id") or "")
            manifest = self.get_run_manifest_store().get(run_id) if run_id else None
            if manifest:
                archived = next((
                    row.get("snapshot")
                    for row in manifest.get("submissions") or []
                    if str(row.get("workflow_id") or "") == str(workflow_id)
                    and isinstance(row.get("snapshot"), dict)
                ), None)
                if archived:
                    submission = archived
                    get_workflow_run_store().put(workflow_id, submission)
        projection: dict[str, Any] = {}
        work_list: Any = {}
        trace: Any = {}
        if not status.get("error"):
            embedded_work_list = status.get("work_list")
            embedded_trace = status.get("trace")
            work_list = embedded_work_list if isinstance(embedded_work_list, (dict, list)) else bridge.get_work_list(workflow_id)
            trace = embedded_trace if isinstance(embedded_trace, (dict, list)) else bridge.get_workflow_trace(workflow_id)
            if completed:
                with self._workflow_cache_lock:
                    projection = deepcopy(self._workflow_projections.get(cache_key) or {})
                if not projection:
                    projection = apply_commander_assessments(self.get_engine(), status, submission=submission)
                    if projection.get("status") == "completed" and status.get("result"):
                        with self._workflow_cache_lock:
                            self._workflow_projections[cache_key] = deepcopy(projection)
        view = build_workflow_view(
            status,
            work_list={} if isinstance(work_list, dict) and work_list.get("error") else work_list,
            trace={} if isinstance(trace, dict) and trace.get("error") else trace,
            submission=submission,
            projection=projection,
            backend_transport=bridge.mode,
            current_run_id=current_run_id,
            algorithm_catalog=bridge.algorithm_catalog() if hasattr(bridge, "algorithm_catalog") else None,
        )
        if hasattr(bridge, "get_workflow_brief"):
            brief = self.get_workflow_brief_view(workflow_id)
            if not brief.get("error") and brief.get("agent_recovery", {}).get("episodes"):
                view["agent_recovery"] = brief["agent_recovery"]
            view["fault_demo"] = brief.get("fault_demo", {"enabled": False, "targets": []})
        self.record_workflow_view(view)
        if completed and status.get("result") and projection.get("status") == "completed":
            with self._workflow_cache_lock:
                self._workflow_views[cache_key] = deepcopy(view)
                self._workflow_views.move_to_end(cache_key)
                while len(self._workflow_views) > 16:
                    self._workflow_views.popitem(last=False)
        return view

    def get_scenario_support(self) -> dict[str, Any]:
        """Return the small display catalog required by the active scenario."""
        from amos_platform.data.scenario_support import get_scenario_support

        return get_scenario_support()

    def get_run_manifest_store(self) -> Any:
        """Return the SQLite archive configured for the current environment."""
        from amos_platform.runtime.run_manifest import RunManifestStore

        configured_path = run_database_path().expanduser().resolve()
        if (
            self._run_manifest_store is None
            or self._run_manifest_store.db_path != configured_path
        ):
            self._run_manifest_store = RunManifestStore(configured_path)
        return self._run_manifest_store

    def begin_run(self, scenario_id: str, *, seed: int | None = None) -> RunContext:
        """Record a new active run context."""
        self.context.platform_mode = read_platform_mode()
        self.context.reset(scenario_id, seed=seed)
        from amos_platform.data.scenario_repository import get_scenario

        scenario = get_scenario(scenario_id) or {}
        self.get_run_manifest_store().begin_run(
            self.context.to_dict(),
            scenario_name=str(scenario.get("name") or "") or None,
            mode="integration",
            branch=str(scenario.get("default_branch") or "standard"),
        )
        return self.context

    def _on_engine_lifecycle(self, status: str) -> None:
        """Receive lifecycle transitions, including background completion."""
        self.record_engine_state(status=status)

    def capture_run_scoring_evidence(self) -> None:
        from amos_platform.data.scenario_repository import get_scenario
        from amos_platform.runtime.scoring import capture_evidence
        engine = self.get_engine()
        if not all(hasattr(engine, key) for key in ("_lock", "events", "weapons")):
            return
        with engine._lock:
            run_id = str(engine.clock.get("run_id") or "")
            if not run_id:
                return
            existing = self.get_run_manifest_store().get(run_id)
            if not existing:
                scenario = get_scenario(str(engine.clock.get("scenario_id") or "")) or {}
                existing = self.get_run_manifest_store().begin_run(
                    {**self.context.to_dict(), "run_id": run_id, "scenario_id": engine.clock.get("scenario_id")},
                    scenario_name=scenario.get("name"), lifecycle_status=engine.clock.get("lifecycle") or "ready",
                )
            frozen = (existing.get("scoring_evidence") or {}).get("rules")
            snapshot = capture_evidence(engine, get_scenario(str(engine.clock.get("scenario_id") or "")) or {}, frozen_rules=frozen)
        self.get_run_manifest_store().record_scoring_evidence(run_id, snapshot)

    def get_run_scores(self, run_id: str) -> dict[str, Any] | None:
        if str(self.get_engine().clock.get("run_id") or "") == str(run_id):
            self.capture_run_scoring_evidence()
        with self._score_locks[hash(run_id) % len(self._score_locks)]:
            from amos_platform.agents.a2a.workflow_view import build_workflow_view
            from amos_platform.runtime.scoring import rules
            store = self.get_run_manifest_store()
            manifest = store.get(run_id)
            if not manifest:
                return None
            if manifest.get("mode") == "dispatch_diagnostic":
                return manifest["scores"]
            config = rules()
            if config.get("version") == "demo-quality-v2":
                if not manifest.get("quality_evaluation"):
                    store.activate_quality_evaluation(run_id, config)
                # Backfill scalar quality evidence from stored upstream outputs, never run an Agent again.
                for view in manifest.get("workflow_views") or []:
                    if view.get("quality_observations_collected") or view.get("status") != "completed":
                        continue
                    roles = {row.get("role") for row in view.get("scoring_observations") or []}
                    if not roles.intersection({"tactical_intelligence", "track_threat", "decision_planning"}):
                        continue
                    try:
                        bridge = self.get_bridge()
                        status = bridge.get_workflow(view["workflow_id"])
                        if status.get("error") or status.get("status") != "completed":
                            continue
                        projected = build_workflow_view(
                            status, work_list=status.get("work_list") or bridge.get_work_list(view["workflow_id"]),
                            trace=status.get("trace") or [], submission={"run_id": run_id}, current_run_id=run_id,
                        )
                        store.record_workflow_quality(run_id, view["workflow_id"], projected["quality_observations"])
                    except (RuntimeError, ValueError, OSError, KeyError):
                        # Missing historical upstream evidence remains pending and can be retried.
                        continue
                manifest = store.get(run_id)
            return manifest.get("scores")

    def record_engine_state(self, *, status: str | None = None) -> dict[str, Any] | None:
        """Update lifecycle and operator-safe alerts for the active engine run."""
        if self._engine is None:
            return None
        run_id = str(self._engine.clock.get("run_id") or "")
        if not run_id:
            return None
        store = self.get_run_manifest_store()
        if store.get(run_id) is None:
            return None
        result = store.record_lifecycle(
            run_id,
            status or str(self._engine.clock.get("lifecycle") or "unknown"),
            alerts=self._engine.get_operator_state().get("alerts") or [],
        )
        self.capture_run_scoring_evidence()
        return result

    def record_director_state(self, state: dict[str, Any]) -> dict[str, Any] | None:
        run_id = str(state.get("run_id") or "")
        if not run_id:
            return None
        return self.get_run_manifest_store().record_director_state(run_id, state)

    def record_workflow_view(self, view: dict[str, Any]) -> dict[str, Any] | None:
        run_id = str((view.get("run") or {}).get("run_id") or "")
        if not run_id:
            return None
        return self.get_run_manifest_store().record_workflow_view(run_id, view)


_PLATFORM_RUNTIME = PlatformRuntime()


def get_platform_runtime() -> PlatformRuntime:
    """Return the process-local platform runtime singleton."""
    return _PLATFORM_RUNTIME
