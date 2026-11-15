"""Bridge helpers between A2A workflow payloads and decision-agent schemas."""

from __future__ import annotations

import json
from copy import deepcopy

from typing import Any

from a2a_protocol.messages import build_task_error_response, build_task_response
from decision_support.schemas import AgentResponse


AGENT_REQUEST_FIELDS = {
    "request_id",
    "agent_profile",
    "algorithm_id",
    "algorithm_params",
    "risk_assessments",
    "scheduled_tasks",
    "resources",
    "target_histories",
    "planning_objectives",
    "candidate_plans",
    "constraints",
    "authorization",
}

NESTED_REQUEST_FIELDS = (
    "planning_input",
    "task_scheduling_result",
    "decision_planning_result",
    "compliance_authorization_result",
    "threat_assessment_result",
    "execution_simulation_result",
)


def build_agent_request_payload(agent_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    explicit_request = _find_agent_request(payload)
    request_payload: dict[str, Any] = {}
    if explicit_request is not None:
        _merge_request_fields(request_payload, explicit_request, allow_empty=True)
    context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
    input_payload = payload.get("input") if isinstance(payload.get("input"), dict) else {}

    _merge_request_fields(request_payload, context)
    _merge_previous_agent_outputs(request_payload, context)
    _merge_nested_request_fields(request_payload, context)
    _merge_request_fields(request_payload, input_payload)
    _merge_nested_request_fields(request_payload, input_payload)
    _merge_request_fields(request_payload, payload)
    _merge_nested_request_fields(request_payload, payload)

    if agent_name == "decision_planning_agent":  # 调度输出不能丢失原任务中已生成的真实攻击组合。
        mission = context.get("mission_input") if isinstance(context.get("mission_input"), dict) else {}  # Commander原上下文仍携带Gateway核验后的任务输入。
        native_candidates = [row for row in mission.get("candidate_plans") or [] if isinstance(row, dict) and str(row.get("id") or "").startswith("native-strike-")]  # 只合并本次明确标记的求解器候选，不改变其他任务的合并策略。
        if native_candidates:  # 当前任务确实调用了攻击组合算法时才补入后续决策。
            ids = {row["id"] for row in native_candidates}  # 相同候选采用原始求解结果，避免调度层改写数量。
            request_payload["candidate_plans"] = deepcopy(native_candidates) + [row for row in request_payload.get("candidate_plans") or [] if isinstance(row, dict) and row.get("id") not in ids]  # 保留其他来源候选并按编号去重。

    workflow_id = payload.get("workflow_id") or context.get("workflow_id")
    if workflow_id and "request_id" not in request_payload:
        request_payload["request_id"] = str(workflow_id)
    return request_payload


def run_agent_payload(algorithm_agent, agent_name: str, payload: dict[str, Any]) -> AgentResponse:
    request_payload = build_agent_request_payload(agent_name, payload)
    return algorithm_agent.handle_query(json.dumps(request_payload, ensure_ascii=False))


def agent_response_to_a2a_response(
    *,
    payload: dict[str, Any],
    response: AgentResponse,
    agent_name: str,
    work_list_size: int,
) -> dict[str, Any]:
    response_payload = response.model_dump(mode="json")
    output = agent_response_to_output(response)
    work_item = payload.get("work_item") or payload.get("task_id", "work-item-001")
    extra = {
        "selected_algorithms": list(response.selected_algorithms),
        "result": response.result,
        "rag_evidence": response.rag_evidence,
        "warnings": response.warnings,
        "agent_response": response_payload,
    }
    if response.status == "completed":
        return build_task_response(
            workflow_id=payload.get("workflow_id"),
            work_item=work_item,
            agent=agent_name,
            role=payload.get("activatity_role") or payload.get("role") or agent_role(agent_name),
            command=payload.get("command"),
            status="completed",
            output=output,
            message=response.summary,
            work_list_size=work_list_size,
            extra=extra,
        )
    return build_task_error_response(
        workflow_id=payload.get("workflow_id"),
        work_item=work_item,
        agent=agent_name,
        role=payload.get("activatity_role") or payload.get("role") or agent_role(agent_name),
        command=payload.get("command"),
        error=response.summary or response.status,
        error_code=response.error_code or "AGENT_BUSINESS_ERROR",
        output=output,
        metrics={},
    ) | extra


def agent_role(agent_name: str) -> str:
    return agent_name.removesuffix("_agent")


def agent_response_to_output(response: AgentResponse) -> dict[str, Any]:
    output = {
        "decision_planning_result": {},
        "compliance_authorization_result": {},
        "agent_response": response.model_dump(mode="json"),
        "selected_algorithms": list(response.selected_algorithms),
        "warnings": list(response.warnings),
        "rag_evidence": list(response.rag_evidence),
    }
    if response.agent == "decision_planning_agent":
        output["decision_planning_result"] = response.result
    elif response.agent == "compliance_authorization_agent":
        output["compliance_authorization_result"] = response.result
    return output


def _find_agent_request(payload: dict[str, Any]) -> dict[str, Any] | None:
    for candidate in (
        payload,
        payload.get("input") if isinstance(payload.get("input"), dict) else {},
        payload.get("context") if isinstance(payload.get("context"), dict) else {},
    ):
        agent_request = candidate.get("agent_request")
        if isinstance(agent_request, dict):
            return agent_request
    return None


def _merge_request_fields(
    target: dict[str, Any],
    source: dict[str, Any],
    *,
    allow_empty: bool = False,
) -> None:
    if not isinstance(source, dict):
        return
    for field in AGENT_REQUEST_FIELDS:
        if field in source and source[field] is not None:
            if field == "constraints":
                normalized = deepcopy(source[field])
            else:
                normalized = _unwrap_context_value(source[field])
            if not allow_empty and normalized in ([], {}):
                continue
            target[field] = normalized


def _merge_previous_agent_outputs(target: dict[str, Any], context: dict[str, Any]) -> None:
    planning_result = _result_from_context(context, "decision_planning")
    if planning_result and planning_result.get("candidate_plans"):
        target["candidate_plans"] = planning_result["candidate_plans"]
    if planning_result and planning_result.get("authorization"):
        target["authorization"] = planning_result["authorization"]


def _merge_nested_request_fields(target: dict[str, Any], source: dict[str, Any]) -> None:
    if not isinstance(source, dict):
        return
    for field in NESTED_REQUEST_FIELDS:
        if field not in source or source[field] is None:
            continue
        nested = _unwrap_context_value(source[field])
        nested_items = nested if isinstance(nested, list) else [nested]
        for item in nested_items:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("result"), dict):
                item = item["result"]
            _merge_request_fields(target, item)


def _result_from_context(context: dict[str, Any], role: str) -> dict[str, Any]:
    direct = context.get(f"{role}_result")
    if isinstance(direct, dict):
        return direct

    outputs = context.get("agent_outputs")
    if isinstance(outputs, dict):
        output = outputs.get(role) or outputs.get(f"{role}_agent")
        if isinstance(output, dict):
            result = output.get("result")
            if isinstance(result, dict):
                return result
            agent_response = output.get("agent_response")
            if isinstance(agent_response, dict) and isinstance(agent_response.get("result"), dict):
                return agent_response["result"]
    return {}


def _unwrap_context_value(value: Any) -> Any:
    if isinstance(value, list):
        return [_unwrap_context_value(item) for item in value]
    if isinstance(value, dict) and "value" in value:
        return _unwrap_context_value(value["value"])
    return value
