"""Quality evaluation using observed outputs, with versioned score provenance."""
from copy import deepcopy
from statistics import mean

from amos_platform.runtime.scoring import SUCCESS, finite, legacy_score_run, real_activity

LEGACY_WEIGHTS = {"objectives": 40, "workflow": 20, "constraints": 20, "timeliness": 10, "feedback": 10}


def ratio(value):
    number = finite(value)
    return number if number is not None and 0 <= number <= 1 else None


def extract_quality_observations(details):
    """Read output values only; never confuse request examples or RAG similarity with quality."""
    collected = []
    for activity_id, detail in (details or {}).items():
        call = detail.get("agent_call") or {}
        role = call.get("role")
        if detail.get("status") not in SUCCESS or not real_activity(call):
            continue
        output = ((detail.get("output_detail") or {}).get("__all__") or {}).get("value")
        if not isinstance(output, dict):
            continue
        row = {"activity_id": activity_id, "work_item": detail.get("work_item"), "role": role,
               "finished_at": detail.get("finished_at"), "source": detail.get("output_source") or "activity.output"}
        if role == "tactical_intelligence":
            values = output.get("targets")
            if not isinstance(values, list) or not values:
                values = output.get("tracks")
            if isinstance(values, list) and values and not any(isinstance(item, dict) and "_truncated_count" in item for item in values):
                scores = [ratio(item.get("confidence")) for item in values if isinstance(item, dict)]
                if len(scores) == len(values) and all(x is not None for x in scores):
                    row["perception_confidences"] = scores
        elif role == "track_threat":
            tracks = output.get("tracks")
            if isinstance(tracks, list) and tracks and not any(isinstance(item, dict) and "_truncated_count" in item for item in tracks):
                scores = [ratio(item.get("track_quality")) for item in tracks if isinstance(item, dict)]
                if len(scores) == len(tracks) and all(x is not None for x in scores):
                    row["track_qualities"] = scores
        elif role == "decision_planning":
            plans = output.get("plan_scores") or output.get("candidate_plans")
            if isinstance(plans, list):
                valid = []
                for plan in plans:
                    if not isinstance(plan, dict):
                        continue
                    score = finite(plan.get("final_score", plan.get("score")))
                    if score is not None and 0 <= score <= 100:
                        valid.append({"plan_id": plan.get("plan_id") or plan.get("id"), "final_score": score,
                                      "base_score": finite(plan.get("base_score")), "rule_adjustment": finite(plan.get("rag_rule_adjustment")),
                                      "features": {key: ratio((plan.get("features") or {}).get(key)) for key in (
                                          "coverage", "objective_fit", "resource_efficiency", "risk_alignment", "constraint_fit")}})
                if valid:
                    row["plans"] = valid
        if any(field in row for field in ("perception_confidences", "track_qualities", "plans")):
            collected.append(row)
    return collected


def quality_score_run(manifest, config):
    # Reuse the previous version's verified outcome and mandatory-check ledger.
    evidence = manifest.get("scoring_evidence") or {}
    legacy_config = {**config, "version": "demo-rules-v1", "weights": LEGACY_WEIGHTS}
    base = legacy_score_run({**manifest, "scoring_evidence": {**evidence, "rules": legacy_config}})
    base_dimensions = {row["id"]: row for row in base["dimensions"]}
    run_id = manifest.get("run_id")
    views = [view for view in manifest.get("workflow_views") or []
             if not view.get("run") or view["run"].get("run_id") == run_id]
    weights = config["weights"]
    labels = {"objectives": "任务实际效果", "intelligence": "情报与航迹质量", "planning": "方案质量",
              "execution": "执行时效与稳定性", "dispatch": "Agent 调度适配性"}
    dimensions = []

    def add(key, value, reason, refs=None, formula=None):
        score = round(weights[key] * max(0, min(1, value)), 1) if value is not None and base["run_finished"] else None
        dimensions.append({"id": key, "name": labels[key], "max_score": weights[key], "score": score,
                           "deduction": round(weights[key] - score, 1) if score is not None else None,
                           "status": "evaluated" if score is not None else "pending", "reason": reason,
                           "formula": formula, "evidence": refs or []})

    objective = base_dimensions["objectives"]
    value = objective["score"] / objective["max_score"] if objective["score"] is not None else None
    add("objectives", value, objective["reason"], objective["evidence"], f"{weights['objectives']} × 目标达成率")
    quality = [{**row, "workflow_id": view["workflow_id"]} for view in views for row in view.get("quality_observations") or []]

    def latest(field):
        rows = [row for row in quality if row.get(field)]
        return max(rows, key=lambda row: (row.get("finished_at") or "", row.get("workflow_id") or "", row.get("activity_id") or "")) if rows else None

    perception, tracking = latest("perception_confidences"), latest("track_qualities")
    quality_refs = []
    if perception:
        quality_refs.append(f"A1 任务 {perception['workflow_id']} / {perception['activity_id']}：置信度 {perception['perception_confidences']}；均值 {mean(perception['perception_confidences']):.4f}")
    if tracking:
        quality_refs.append(f"A2 任务 {tracking['workflow_id']} / {tracking['activity_id']}：航迹质量 {tracking['track_qualities']}；均值 {mean(tracking['track_qualities']):.4f}")
    value = (mean(perception["perception_confidences"]) + mean(tracking["track_qualities"]))/2 if perception and tracking else None
    add("intelligence", value, "使用最近成功阶段的 A1 输出置信度和 A2 航迹质量，各占一半；这些是算法质量指标，不等同于经过真值验证的准确率。" if value is not None else "等待 A1 置信度及 A2 航迹质量的真实输出。",
        quality_refs, f"{weights['intelligence']} × (A1 平均置信度 + A2 平均航迹质量) / 2")

    planning = latest("plans")
    plan = max(planning["plans"], key=lambda row: row["final_score"]) if planning else None
    plan_refs = []
    if plan:
        plan_refs = [f"任务 {planning['workflow_id']} / {planning['activity_id']}；方案 {plan['plan_id']}",
                     f"最高候选方案分 {plan['final_score']:g} / 100；基础分 {plan.get('base_score')}；规则调整 {plan.get('rule_adjustment')}"]
        plan_refs.extend(f"{label}：{plan['features'][key]:g}" for key, label in (
            ("coverage", "目标覆盖"), ("resource_efficiency", "方案资源效率"), ("risk_alignment", "风险匹配"),
            ("constraint_fit", "约束匹配")) if plan["features"].get(key) is not None)
    add("planning", plan["final_score"]/100 if plan else None,
        "采用最近一次规划输出中最高候选方案的最终分，保留该阶段的规则调整；它不表示实际执行效果，也不自动等同于最终执行方案。" if plan else "等待 A4 的真实候选方案评分。",
        plan_refs, f"{weights['planning']} × 最高候选方案最终分 / 100")

    activities = [(view["workflow_id"], row) for view in views for row in view.get("scoring_observations") or []
                  if real_activity(row) and row.get("status") != "skipped"]
    refs, performance, complete = [], [], bool(activities)
    for workflow_id, row in activities:
        duration = finite(row.get("duration_ms"))
        budget = config.get("response_budgets_ms", {}).get(row.get("role"))
        if duration is None or duration < 0 or not budget:
            complete = False
            continue
        # Half a role-specific budget is full credit; quality decreases linearly thereafter.
        factor = 1.0 if duration <= budget/2 else max(0, 1.5 - duration/budget)
        if row.get("status") not in SUCCESS:
            factor = 0.0
        performance.append(factor)
        refs.append(f"任务 {workflow_id} / {row.get('work_item')}：耗时 {duration/1000:.3f} 秒，角色预算 {budget/1000:g} 秒，时效系数 {factor:.4f}")
    failures = retries = 0
    for view in views:
        metrics = view.get("metrics") or {}
        failed, retry = finite(metrics.get("agent_call_failed")), finite(metrics.get("retry_count"))
        if failed is None or failed < 0 or retry is None or retry < 0 or view.get("scoring_execution_verified") is not True:
            complete = False
        else:
            failures += failed
            retries += retry
    stability = max(0, 1 - (failures+retries)/len(activities)) if activities else 0
    refs.append(f"实际 Agent 活动 {len(activities)} 项；失败 {failures:g} 次；重试 {retries:g} 次；稳定性系数 {stability:.4f}")
    add("execution", 0.7*mean(performance)+0.3*stability if complete and performance else None,
        "执行表现由时效占 70%、稳定性占 30% 组成。时效按角色预算连续计分；稳定性按失败与重试扣减，人工等待不计入 Agent 耗时。" if complete else "等待完整的活动耗时、失败和重试记录。",
        refs, f"{weights['execution']} × (70% × 平均时效系数 + 30% × 稳定性系数)")

    by_agent, dispatch_refs, missing_agents, dispatch_complete = {}, [], set(), True
    for selection in base["agent_selections"]:
        selected = next((row for row in selection.get("candidates") or [] if row.get("selected")), None)
        if not selected or not selected.get("accepted") or not selection.get("agent_id"):
            dispatch_complete = False
            missing_agents.add(selection.get("agent_id") or "未知角色")
            continue
        parts = selected.get("components") or {}
        inputs, assumed = parts.get("inputs") or {}, set(parts.get("assumed_fields") or [])
        resource, capacity = finite(parts.get("resource_score")), finite(parts.get("capacity_score"))
        fields = {"resource_cpu_percent", "resource_memory_percent", "resource_gpu_available", "max_concurrent_tasks", "available_task_slots"}
        if inputs.get("gpu_available"):
            fields.add("resource_gpu_percent")
        if resource is None or capacity is None or assumed & fields or not isinstance(inputs.get("gpu_available"), bool):
            dispatch_complete = False
            missing_agents.add(selection["agent_id"])
            dispatch_refs.append(f"{selection['agent_id']} / {selection.get('work_item')}：资源或容量快照缺失，选择时使用过默认值，不参与质量分换算")
            continue
        ceiling = 50 if inputs["gpu_available"] else 40
        factor = max(0, min(1, (resource+capacity)/ceiling))
        by_agent.setdefault(selection["agent_id"], []).append(factor)
        dispatch_refs.append(f"{selection['agent_id']} / {selection.get('work_item')}：资源分 {resource:g} + 容量分 {capacity:g}，对应上限 {ceiling}，适配系数 {factor:.4f}")
    required_agents = {agent["agent_id"] for agent in base["agents"]}
    dispatch_complete = dispatch_complete and required_agents.issubset(by_agent)
    missing_agents.update(required_agents - set(by_agent))
    for agent_id, factors in sorted(by_agent.items()):
        dispatch_refs.append(f"{agent_id}：{len(factors)} 次调度取均值 {mean(factors):.4f}；六类 Agent 等权汇总")
    add("dispatch", mean(mean(by_agent[a]) for a in required_agents) if dispatch_complete else None,
        "评价已选实例的资源余量与可用容量；按硬件对应上限归一化，再先按 A1–A6 各自平均、最后等权汇总。单候选只能说明适配，不代表选到最优；不使用缺失或生成的指标。" if dispatch_complete else "调度适配性待评：" + "、".join(sorted(missing_agents)) + " 缺少选择时的真实资源或容量快照；不能用现在的状态补算当时的分数。",
        dispatch_refs, f"{weights['dispatch']} × 六类 Agent 的平均调度适配系数")

    checks = []
    for key, name in (("workflow", "必要流程"), ("constraints", "授权与禁射"), ("feedback", "闭环复核")):
        item = base_dimensions[key]
        checks.append({"name": name, "status": "pending" if item["score"] is None else "passed" if item["score"] == item["max_score"] else "failed",
                       "reason": item["reason"], "evidence": item["evidence"]})
    ready = base["run_finished"] and all(item["score"] is not None for item in dimensions)
    gate_failed = any(item["status"] == "failed" for item in checks)
    gate_pending = any(item["status"] == "pending" for item in checks)
    return {**base, "schema_version": "amos.run-scores.v2", "rule_version": config["version"],
            "status": "final" if ready and not gate_pending else "pending", "checks": checks,
            "verdict": "failed" if gate_failed else "passed" if ready and not gate_pending else "pending",
            "total_score": round(sum(item["score"] for item in dimensions), 1) if ready and not gate_pending else None,
            "earned_score": round(sum(item["score"] or 0 for item in dimensions), 1),
            "evaluated_max": sum(item["max_score"] for item in dimensions if item["score"] is not None), "dimensions": dimensions,
            "note": "质量评价口径与强制检查项分别保留，原始评分版本可追溯。"}
