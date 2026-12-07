"""AMOS analysis routes backed by the configured A2A transport."""

from __future__ import annotations

import os
from typing import Any

from flask import request

from amos_platform.agents.a2a.workflow_submission import (
    WorkflowSubmissionError,
    normalize_upstream_error,
    submit_current_workflow,
)
from amos_platform.api.dependencies import get_bridge, get_engine, get_runtime, get_scenario_support
from amos_platform.api.responses import err, ok

# Compatibility for focused route tests and downstream diagnostic imports.
_upstream_error = normalize_upstream_error


def _browser_media_urls(value: Any) -> Any:
    """Translate AMOS container media references in browser-facing workflow views."""
    internal = os.environ.get("AMOS_PUBLIC_BASE_URL", "").rstrip("/") + "/"
    browser = os.environ.get("AMOS_BROWSER_BASE_URL", "").rstrip("/") + "/"
    if not internal.strip("/") or not browser.strip("/"):
        return value
    if isinstance(value, str):
        return browser + value[len(internal):] if value.startswith(internal) else value
    if isinstance(value, list):
        return [_browser_media_urls(item) for item in value]
    if isinstance(value, dict):
        return {key: _browser_media_urls(item) for key, item in value.items()}
    return value


def register_a2a_routes(bp: Any) -> None:
    """Register the stable browser-facing analysis endpoints."""

    @bp.route("/api/v1/a2a/backend/health", methods=["GET"])
    def a2a_backend_health():
        """Report the configured integration boundary and upstream state."""
        return ok(get_bridge().health())

    @bp.route("/api/v1/a2a/algorithms", methods=["GET"])
    def a2a_runtime_algorithms():
        """Return active algorithms verified against their runtime health endpoints."""
        return ok(get_bridge().algorithm_catalog())

    @bp.route("/api/v1/a2a/agent-toolboxes", methods=["GET"])
    def agent_toolboxes():
        return ok(get_bridge().get_agent_toolboxes())

    @bp.route("/api/v1/a2a/agents/<agent_id>/algorithms/<algorithm_id>/run", methods=["POST"])
    def run_agent_tool(agent_id: str, algorithm_id: str):
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("inputs"), dict):
            return err(400, "算法调用需要 inputs 对象"), 400
        if not isinstance(data.get("params", {}), dict):
            return err(400, "算法 params 必须为对象"), 400
        allowed = {key: data[key] for key in ("inputs", "params", "version", "backend_type") if key in data}
        result = get_bridge().run_agent_tool(agent_id, algorithm_id, allowed)
        if result.get("error"):
            status, message = normalize_upstream_error(result, "共享算法调用失败")
            return err(status, message), status
        return ok(result)

    @bp.route("/api/v1/a2a/workflows/submit", methods=["POST"])
    def a2a_workflow_submit():
        """Submit the current causal snapshot to the configured A2A backend.

        Request body can override bounded workflow parameters such as workflow,
        max_steps and max_workers. The workflow file is server-controlled.

        ``sim_context: true`` freezes the current AMOS input for audit. Gateway
        mode sends the run/chain reference; diagnostic direct mode sends the
        compatible mission attachment structure.
        """
        data = request.get_json(silent=True) or {}
        try:
            result = submit_current_workflow(
                data,
                engine=get_engine(),
                bridge=get_bridge(),
                scenario_support=get_scenario_support(),
                run_manifest_store=get_runtime().get_run_manifest_store(),
            )
        except WorkflowSubmissionError as exc:
            return err(
                exc.status_code,
                exc.message,
                exc.details,
            ), exc.status_code
        return ok(result)

    @bp.route("/api/v1/a2a/workflows/<workflow_id>/view", methods=["GET"])
    def a2a_workflow_view(workflow_id: str):
        """Return the stable AMOS workflow-display contract."""
        return ok(_browser_media_urls(get_runtime().get_workflow_view(workflow_id)))

    @bp.route("/api/v1/a2a/workflows/<workflow_id>/brief", methods=["GET"])
    def a2a_workflow_brief(workflow_id: str):
        return ok(get_runtime().get_workflow_brief_view(workflow_id))

    @bp.route("/api/v1/a2a/workflows/<workflow_id>/resume", methods=["POST"])
    def a2a_workflow_resume(workflow_id: str):
        """Resume a paused/failed workflow."""
        data = request.get_json(silent=True) or {}
        result = get_runtime().resume_workflow(workflow_id, **data)
        if result.get("error"):
            status, message = normalize_upstream_error(result, "分析任务恢复失败")
            return err(status, message, {"backend": result}), status
        return ok(result)

    @bp.route("/api/v1/a2a/workflows/<workflow_id>/agent-fault", methods=["POST"])
    def a2a_agent_fault(workflow_id: str):
        runtime = get_runtime()
        brief = runtime.get_workflow_brief_view(workflow_id)
        if brief.get("error") or not brief.get("agent_recovery", {}).get("current"):
            return err(409, "当前任务不可演练或属于上一轮仿真"), 409
        demo = brief.get("fault_demo") or {}
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return err(400, "故障演练参数必须为对象"), 400
        target = {key: str(data.get(key) or "") for key in ("instance_key", "work_item")}
        if not demo.get("enabled") or not any(
            all(row.get(key) == value for key, value in target.items())
            for row in demo.get("targets", [])
        ):
            return err(409, "故障演练未开启或所选实例已不在执行该活动"), 409
        result = runtime.get_bridge().inject_agent_fault(workflow_id, target)
        if result.get("error"):
            status, message = normalize_upstream_error(result, "故障注入失败")
            return err(status, message), status
        return ok(result), 202
