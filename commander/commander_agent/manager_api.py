from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from commander_agent.workflow_manager import CommanderWorkflowManager
from commander_agent.task_decomposer import TaskDecomposer
from monitoring import SUPERVISOR_HTML, SupervisorMonitor
from algolib_bridge.agent_tools import AgentAlgorithmTools
from algolib_bridge.client import AlgorithmLibraryError


class WorkflowSubmitRequest(BaseModel):
    workflow: Literal["bpel", "dynamic"] = "bpel"
    workflow_file: Optional[str] = None
    workflow_id: Optional[str] = None
    resume: bool = False
    max_steps: int = Field(default=10, ge=1)
    max_workers: Optional[int] = Field(default=None, ge=1)
    max_activity_workers: Optional[int] = Field(default=None, ge=1)
    max_agent_workers: Optional[int] = Field(default=None, ge=1)
    max_retries: int = Field(default=1, ge=0)
    retry_backoff: float = Field(default=0.2, ge=0)
    request_timeout: float = Field(default=5.0, gt=0)
    mock_eval_score: Optional[int] = None
    mock_decision: Optional[Literal["ASSAULT", "RE-PLAN"]] = None
    initial_context: Dict[str, Any] = Field(default_factory=dict)
    attachments: list[Dict[str, Any]] = Field(default_factory=list)
    task_goal: Optional[str] = None
    required_skills: list[str] = Field(default_factory=list)
    auto_decompose: bool = False


class TaskDecomposeRequest(BaseModel):
    task_goal: str
    required_skills: list[str] = Field(default_factory=list)
    workflow_name: Optional[str] = None
    evaluation_threshold: Optional[int] = None
    strike_coordinates: str = "120.5E, 35.1N"


class AgentToolRequest(BaseModel):
    inputs: Dict[str, Any]
    params: Dict[str, Any] = Field(default_factory=dict)
    version: Optional[str] = None
    backend_type: Optional[str] = None


def _request_payload(request: BaseModel) -> dict:
    if hasattr(request, "model_dump"):
        return request.model_dump()
    return request.dict()


def build_workflow_manager_app(
    *,
    mode: str = "remote",
    state_dir: Optional[str] = None,
    max_workflows: int = 4,
    manager: Optional[CommanderWorkflowManager] = None,
) -> FastAPI:
    app = FastAPI(title="A2A Commander Workflow Manager")
    app.state.workflow_manager = manager or CommanderWorkflowManager(
        mode=mode,
        state_dir=state_dir,
        max_workflows=max_workflows,
    )
    app.state.supervisor_monitor = SupervisorMonitor()
    app.state.agent_algorithm_tools = AgentAlgorithmTools()

    @app.get("/agent-toolboxes")
    def agent_toolboxes():
        return app.state.agent_algorithm_tools.describe()

    @app.post("/agents/{agent_id}/algorithms/{algorithm_id}/run")
    def run_agent_tool(agent_id: str, algorithm_id: str, payload: AgentToolRequest):
        try:
            return app.state.agent_algorithm_tools.run(agent_id, algorithm_id, **_request_payload(payload))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except AlgorithmLibraryError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.on_event("shutdown")
    async def shutdown_manager():
        app.state.workflow_manager.shutdown()

    @app.get("/health")
    def health():
        workflow_manager = app.state.workflow_manager
        return {
            **workflow_manager.health_snapshot(),
            "memory": workflow_manager.memory_metrics(),
        }

    @app.get("/supervisor", response_class=HTMLResponse)
    def supervisor_dashboard():
        return SUPERVISOR_HTML

    @app.get("/supervisor/snapshot")
    def supervisor_snapshot():
        return app.state.supervisor_monitor.snapshot(app.state.workflow_manager)

    @app.get("/alerts")
    def active_alerts():
        return app.state.supervisor_monitor.snapshot(app.state.workflow_manager)["alerts"]

    @app.get("/metrics")
    def prometheus_metrics():
        payload = app.state.supervisor_monitor.prometheus(app.state.workflow_manager)
        return Response(payload, media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.get("/workflows")
    def list_workflows():
        return app.state.workflow_manager.list_workflows()

    @app.post("/workflows", status_code=202)
    def submit_workflow(request: WorkflowSubmitRequest):
        try:
            return app.state.workflow_manager.submit_workflow(**_request_payload(request))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/planning/decompose")
    def decompose_task(request: TaskDecomposeRequest):
        try:
            plan = TaskDecomposer().decompose(
                request.task_goal,
                required_skills=request.required_skills,
                workflow_name=request.workflow_name,
                evaluation_threshold=request.evaluation_threshold,
                strike_coordinates=request.strike_coordinates,
            )
            return plan.snapshot()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/workflows/{workflow_id}")
    def get_workflow(workflow_id: str, checkpoint: bool = False):
        try:
            return app.state.workflow_manager.get_workflow(
                workflow_id,
                include_checkpoint=checkpoint,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/workflows/{workflow_id}/brief")
    def get_workflow_brief(workflow_id: str):
        """Status-only payload for the Director checkpoint poller."""
        try:
            return app.state.workflow_manager.get_workflow_brief(workflow_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/workflows/{workflow_id}/resume", status_code=202)
    def resume_workflow(workflow_id: str, request: WorkflowSubmitRequest):
        payload = _request_payload(request)
        payload.pop("workflow_id", None)
        payload.pop("resume", None)
        try:
            return app.state.workflow_manager.resume_workflow(workflow_id, **payload)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/leases")
    def list_agent_leases():
        return app.state.workflow_manager.list_agent_leases()

    @app.post("/workflows/{workflow_id}/agent-fault", status_code=202)
    def inject_agent_fault(workflow_id: str, payload: Dict[str, str]):
        try:
            return app.state.workflow_manager.inject_agent_fault(
                workflow_id, payload.get("instance_key", ""), payload.get("work_item", "")
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/scheduling/feedback")
    def scheduling_feedback():
        lease_manager = app.state.workflow_manager.lease_manager
        return lease_manager.feedback_snapshot() if lease_manager is not None else {}

    @app.get("/agents")
    def list_agents():
        return app.state.workflow_manager.list_agents()

    @app.get("/workflows/{workflow_id}/checkpoint")
    def get_checkpoint(workflow_id: str):
        try:
            return app.state.workflow_manager.get_checkpoint(workflow_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/workflows/{workflow_id}/work-list")
    def get_work_list(workflow_id: str):
        try:
            return {
                "workflow_id": workflow_id,
                "work_list": app.state.workflow_manager.get_work_list(workflow_id),
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/workflows/{workflow_id}/trace")
    def get_trace(workflow_id: str):
        try:
            return {
                "workflow_id": workflow_id,
                "trace": app.state.workflow_manager.get_trace(workflow_id),
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return app
