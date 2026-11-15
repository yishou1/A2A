"""TIA 算法规划 Prompt。"""

from __future__ import annotations

import json
from typing import Any

ALGOLIB_SYSTEM_PROMPT = """You are the tactical_intelligence_agent algorithm planner. Return one compact JSON object only.
Choose active catalog algorithms; copy each algorithm_id, version and backend_type exactly.
The first three calls MUST be battlefield_rtdetr_detector, edl_evidential_verifier,
motr_neural_kalman_tracker, in that order. Preserve perception -> cognition -> communication order.
Add optional calls only when justified by the supplied context. Skip damage without a reference
frame and RAG without a knowledge base. Scheduling belongs to another agent: never choose
marl_ppo_task_scheduler. Do not invent detections, tracks, boxes, URIs or outputs.
Return keys intent, algorithm_calls, missing_fields, explanation. Each algorithm_calls item
must contain algorithm_id, version, backend_type; omit empty inputs, params and reason.
Nonempty params may contain only algorithm tuning knobs. Keep intent and explanation short.
""" # 缩短重复示例和空字段要求，保留白名单、必选顺序及真实算法调用约束。


def algolib_user_prompt(
    *,
    algorithms: list[dict[str, Any]],
    batch_summary: dict[str, Any],
    modalities: list[str],
) -> str:
    return (
        "Agent name: tactical_intelligence_agent\n\n"
        "Active algorithms:\n"
        f"{json.dumps(algorithms, ensure_ascii=False, separators=(',', ':'))}\n\n" # 只压缩排版空白，完整保留算法目录内容。
        "Batch context summary (no raw images):\n"
        f"{json.dumps(batch_summary, ensure_ascii=False, separators=(',', ':'))}\n\n" # 完整保留场景摘要，减少 CPU 模型需要处理的字符。
        f"Frame modalities: {modalities}\n"
        "The three required algorithms listed in the system prompt must all appear before optional ones.\n"
    )


def validation_retry_prompt(*, required_algorithms: list[dict[str, Any]], error: str) -> str:
    """Ask the model to regenerate a valid minimal plan after a rejected response."""
    return (
        f"The previous plan was rejected: {error}\n"
        "Generate a new JSON plan with exactly the three required algorithm_calls below, "
        "in the listed order. Copy each version and backend_type from the active catalog. "
        "Do not omit, rename, or add any algorithm. Return only the JSON object with "
        "intent, algorithm_calls, missing_fields, and explanation.\n"
        f"Required active catalog:\n{json.dumps(required_algorithms, ensure_ascii=False, indent=2)}\n"
    )
