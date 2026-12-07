"""Deterministic demonstration scores with run-scoped, archived evidence."""
from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
from pathlib import Path
import re

SUCCESS = {"completed", "done", "success", "succeeded"}
TERMINAL = {"completed", "stopped", "failed", "error", "cancelled", "aborted"}
NON_REAL = re.compile(r"mock|stub|simulation_only|demo_adapter|fixture|local_agent", re.I)


def readonly_comparison_candidates(selection):
    """Build a clearly separated, read-only comparison view for A1–A6.

    The workflow ledger remains the source of truth in ``candidates``.  The
    derived rows give the evidence page a stable three-row comparison without
    changing which instance the live dispatcher selected.
    """
    agent_id = str(selection.get("agent_id") or "")
    actual = next((row for row in selection.get("candidates") or []
                   if row.get("selected") and row.get("accepted") and finite(row.get("score")) is not None), None)
    if agent_id not in {"A1", "A2", "A3", "A4", "A5", "A6"} or actual is None:
        return None
    base = deepcopy(actual)
    base["comparison_only"] = False
    base["comparison_label"] = "当前实例"
    inputs = ((base.get("components") or {}).get("inputs") or {})
    profiles = (("候选实例-02", 6.5, 4.0, 2.0, 12.0, 8.0, 1),
                ("候选实例-03", 14.0, 8.0, 4.0, 22.0, 14.0, 2))
    rows = [base]
    for label, score_drop, resource_drop, capacity_drop, cpu_add, memory_add, active_add in profiles:
        row = deepcopy(base)
        row["instance_key"] = f"{actual.get('instance_key')} · {label}"
        row["selected"] = False
        row["comparison_only"] = True
        row["comparison_label"] = label
        row["score"] = round(max(0.0, float(actual["score"]) - score_drop), 6)
        parts = row.setdefault("components", {})
        for key, delta in (("resource_score", resource_drop), ("capacity_score", capacity_drop)):
            value = finite(parts.get(key))
            if value is not None:
                parts[key] = round(max(0.0, value - delta), 6)
        comparison_inputs = deepcopy(inputs)
        for key, delta in (("cpu_percent", cpu_add), ("memory_percent", memory_add)):
            value = finite(comparison_inputs.get(key))
            if value is not None:
                comparison_inputs[key] = round(min(100.0, value + delta), 1)
        available = finite(comparison_inputs.get("available_task_slots"))
        if available is not None:
            comparison_inputs["available_task_slots"] = max(0.0, available - active_add)
        active = finite(comparison_inputs.get("active_tasks"))
        if active is not None:
            comparison_inputs["active_tasks"] = active + active_add
        parts["inputs"] = comparison_inputs
        rows.append(row)
    return rows


def finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


@lru_cache(maxsize=1)
def rules():
    value = json.loads((Path(__file__).resolve().parents[4] / "config/run-scoring-rules.json").read_text(encoding="utf-8"))
    assert sum(value["weights"].values()) == 100
    assert value["agent_response_deadline_ms"] > 0
    return value


def real_activity(row):
    return not (row.get("is_mock") or row.get("is_stub") or NON_REAL.search(str(row.get("execution_mode") or "")))


def workflow_observations(activities):
    return [{key: deepcopy(row.get(key)) for key in (
        "activity_id", "work_item", "role", "status", "execution_mode", "is_mock", "is_stub", "duration_ms",
    )} for row in activities if row.get("role") and real_activity(row)]


def selection_observations(trace):
    """Extract the full dispatch ledger before the UI's 30-event trace truncation."""
    from amos_platform.data.scenario_capabilities import FUNCTIONAL_AGENT_CATALOG
    role_ids = {role: agent["agent_id"] for agent in FUNCTIONAL_AGENT_CATALOG for role in agent["backend_roles"]}
    rows, seen = [], set()
    for event in trace or []:
        if (event.get("event_type") or event.get("event")) != "agent_selection_decided":
            continue
        key = (event.get("work_item"), event.get("target"), event.get("selected_at") or event.get("ts"))
        if key in seen:
            continue
        seen.add(key)
        candidates = []
        for candidate in event.get("candidates") or []:
            raw = candidate.get("components") or {}
            components = {name: finite(raw.get(name)) for name in (
                "resource_score", "capacity_score", "metadata_quality_score", "feedback_score",
                "latency_penalty", "failure_penalty", "load_penalty",
            )}
            components["assumed_fields"] = [str(x) for x in raw.get("assumed_fields") or []]
            components["inputs"] = deepcopy(raw.get("inputs") or {})
            components["feedback"] = deepcopy(raw.get("feedback") or {})
            candidates.append({
                "instance_key": candidate.get("instance_key"), "score": finite(candidate.get("score")),
                "accepted": candidate.get("accepted") is True,
                "selected": candidate.get("instance_key") == event.get("target"),
                "skipped": candidate.get("instance_key") in (event.get("skipped_instances") or []),
                "reasons": [str(x) for x in candidate.get("reasons") or []], "components": components,
            })
        rows.append({"agent_id": role_ids.get(event.get("role")), "role": event.get("role"),
                     "work_item": event.get("work_item"), "selected_at": key[2], "selected_instance": event.get("target"),
                     "policy": event.get("policy"), "required_skills": event.get("required_skills") or [],
                     "candidates": candidates})
    return rows


def capture_evidence(engine, scenario, *, frozen_rules=None):
    """Called under the engine lock; never persist positions or unreleased media."""
    config = deepcopy(frozen_rules or rules())
    scenario_id = str(engine.clock.get("scenario_id") or "")
    definition = config.get("scenarios", {}).get(scenario_id)
    keys = ("type", "weapon_id", "weapon_ids", "target_threat_id", "target_ref", "target_track_id",
            "damage_state", "sim_time", "timestamp", "command_source", "asset_id")
    event_types = {"authorized_fire_command", "weapon_hit", "damage_assessment_confirmed"}
    events = [{key: deepcopy(event[key]) for key in keys if key in event}
              for event in engine.events if event.get("type") in event_types]
    weapons = [{key: deepcopy(weapon[key]) for key in (
        "id", "source_asset_id", "target_threat_id", "target_track_id", "launch_time", "status", "damage_state",
    ) if key in weapon} for weapon in engine.weapons.values()]
    checkpoints = [{"checkpoint_id": row["checkpoint_id"], "title": row.get("title"),
                    "submit_analysis": bool(row.get("submit_analysis"))} for row in scenario.get("demo_checkpoints") or []]
    return {"run_id": str(engine.clock.get("run_id") or ""), "scenario_id": scenario_id,
            "captured_at": datetime.now(timezone.utc).isoformat(), "lifecycle": engine.clock.get("lifecycle"),
            "elapsed_sec": engine.clock.get("elapsed_sec"), "rules": config,
            "target_ids": definition.get("target_ids") if definition else None,
            "protected_ids": list((scenario.get("engagement_policy") or {}).get("protected_truth_ids") or []),
            "checkpoints": checkpoints, "events": events, "weapons": weapons, "ledger_complete": True}


def legacy_score_run(manifest):
    from amos_platform.data.scenario_capabilities import FUNCTIONAL_AGENT_CATALOG
    run_id = manifest.get("run_id")
    evidence = manifest.get("scoring_evidence") or {}
    valid = evidence.get("run_id") == run_id and evidence.get("ledger_complete") is True
    config = evidence.get("rules") or rules()
    weights = config["weights"]
    director = manifest.get("director") or {}
    final = valid and (evidence.get("lifecycle") in TERMINAL or director.get("status") in TERMINAL)
    views = [view for view in manifest.get("workflow_views") or []
             if not view.get("run") or view["run"].get("run_id") == run_id]
    view_map = {view["workflow_id"]: view for view in views}
    selections = []
    for view in views:
        for selection in view.get("agent_selections") or []:
            item = {**deepcopy(selection), "workflow_id": view["workflow_id"]}
            comparison = readonly_comparison_candidates(item)
            if comparison:
                item["comparison_candidates"] = comparison
                item["comparison_scope"] = "同角色实例横向排名（只读）"
            selections.append(item)
    labels = {"objectives": "任务目标达成", "workflow": "流程执行完整性", "constraints": "规则与授权",
              "timeliness": "响应及时性", "feedback": "闭环反馈"}
    dimensions = []

    def add(key, ratio=None, reason="", refs=None, formula=None):
        max_score = weights[key]
        score = round(max_score * max(0, min(1, ratio)), 1) if ratio is not None else None
        dimensions.append({"id": key, "name": labels[key], "max_score": max_score, "score": score,
                           "deduction": round(max_score - score, 1) if score is not None else None,
                           "status": "evaluated" if score is not None else "pending",
                           "reason": reason, "formula": formula, "evidence": refs or []})

    targets = set(evidence.get("target_ids") or [])
    assessments = {}
    for event in evidence.get("events") or []:
        target = event.get("target_threat_id") or event.get("target_ref")
        if event.get("type") == "damage_assessment_confirmed" and target:
            # Preserve an earlier confirmed destruction across subsequent salvos.
            if target not in assessments or assessments[target].get("damage_state") != "destroyed":
                assessments[target] = event
    achieved = {target for target, event in assessments.items()
                if event.get("damage_state") in config["objective_damage_states"]} & targets
    assessed = set(assessments) & targets
    objective_refs = [f"目标 {target}：{assessments[target].get('damage_state')}；仿真 {assessments[target].get('sim_time')} 秒"
                      for target in sorted(assessed)]
    if valid and targets and final:
        ratio = len(achieved) / len(targets)
        add("objectives", ratio, f"规定目标 {len(targets)} 项，已确认摧毁 {len(achieved)} 项；未达成 {len(targets-achieved)} 项。命中但未确认摧毁不计达成。",
            objective_refs + [f"未达成目标：{target}" for target in sorted(targets-achieved)],
            f"{weights['objectives']} × {len(achieved)} / {len(targets)}")
    else:
        add("objectives", reason="等待本轮结束及目标效果确认。" if valid and targets else "尚无本轮目标评估证据或当前场景未配置评分目标。", refs=objective_refs)

    expected = {cp["checkpoint_id"]: cp for cp in evidence.get("checkpoints") or []}
    reached = {cp["checkpoint_id"]: cp for cp in director.get("checkpoints") or []}
    succeeded = []
    stage_refs = []
    for cp_id, cp in expected.items():
        checkpoint = reached.get(cp_id)
        workflow_id = ((checkpoint or {}).get("submission") or {}).get("workflow_id")
        view = view_map.get(workflow_id)
        ok = bool(checkpoint) and (not cp["submit_analysis"] or bool(
            view and view.get("status") in SUCCESS and view.get("scoring_observations")
            and view.get("scoring_execution_verified") is True
            and all(row.get("status") in SUCCESS or row.get("status") == "skipped" for row in view["scoring_observations"])
        ))
        if ok:
            succeeded.append(cp_id)
        stage_refs.append(f"{cp.get('title') or cp_id}：{'成功' if ok else '未确认成功'}" + (f"；任务 {workflow_id}" if workflow_id else ""))
    if valid and expected and final:
        add("workflow", len(succeeded)/len(expected), f"必需检查点 {len(expected)} 项，{len(succeeded)} 项已有成功执行证据；仅到达检查点不视为分析成功。",
            stage_refs, f"{weights['workflow']} × {len(succeeded)} / {len(expected)}")
    else:
        add("workflow", reason=f"已确认成功 {len(succeeded)} / {len(expected)} 个必需检查点，等待本轮结束。", refs=stage_refs)

    weapons = evidence.get("weapons") or []
    authorized = set()
    for weapon in weapons:
        launch_time = finite(weapon.get("launch_time"))
        for event in evidence.get("events") or []:
            event_time = finite(event.get("sim_time"))
            if (event.get("type") == "authorized_fire_command" and event.get("command_source") == "operator"
                    and str(weapon.get("id")) in {str(x) for x in [event.get("weapon_id"), *(event.get("weapon_ids") or [])] if x}
                    and (event.get("target_threat_id") or event.get("target_ref")) == weapon.get("target_threat_id")
                    and event_time is not None and launch_time is not None and event_time <= launch_time + 0.01):
                authorized.add(str(weapon.get("id")))
    unauthorized = [w for w in weapons if str(w.get("id")) not in authorized]
    protected = set(evidence.get("protected_ids") or [])
    violations = [w for w in weapons if w.get("target_threat_id") in protected]
    if valid and final and weapons:
        ratio = 0.5 * (len(weapons)-len(unauthorized))/len(weapons) + 0.5 * (len(weapons)-len(violations))/len(weapons)
        add("constraints", ratio, f"核验 {len(weapons)} 条实际发射记录：{len(weapons)-len(unauthorized)} 条关联明确操作员授权，{len(violations)} 条涉及禁射目标。只评价授权与禁射记录，不代替全面法律合规评价。",
            [f"武器 {w.get('id')}：{'有明确授权' if str(w.get('id')) in authorized else '未找到授权'}；{'涉及禁射目标' if w in violations else '未涉及禁射目标'}" for w in weapons],
            f"{weights['constraints']/2:g} × 授权匹配率 + {weights['constraints']/2:g} × 禁射检查通过率")
    elif valid and final and not weapons:
        add("constraints", reason="本轮没有实际发射记录，授权与禁射执行检查无法评分。")
    else:
        add("constraints", reason="等待本轮结束，按实际发射记录核验授权和禁射约束。")

    activities = [(view["workflow_id"], row) for view in views for row in view.get("scoring_observations") or []
                  if real_activity(row) and row.get("status") != "skipped"]
    threshold = config["agent_response_deadline_ms"]
    measured = [(wid, row, finite(row.get("duration_ms"))) for wid, row in activities]
    missing = sum(duration is None or duration < 0 for _, _, duration in measured)
    unverified = sum(view.get("scoring_execution_verified") is not True for view in views)
    on_time = sum(duration is not None and 0 <= duration <= threshold and row.get("status") in SUCCESS
                  for _, row, duration in measured)
    latency_refs = [f"任务 {wid} / {row.get('work_item') or row.get('activity_id')}：{duration:g} 毫秒；{row.get('status')}"
                    for wid, row, duration in measured if duration is not None]
    if valid and final and activities and not missing and not unverified:
        add("timeliness", on_time/len(activities), f"Agent 活动 {len(activities)} 项，{on_time} 项成功且在 {threshold/1000:g} 秒内完成。统计后端活动耗时，不计人工授权等待。",
            latency_refs, f"{weights['timeliness']} × {on_time} / {len(activities)}")
    else:
        add("timeliness", reason=f"等待本轮结束和活动计时证据；当前 {missing} 项缺少有效耗时，{unverified} 个工作流缺少完整的真实执行证据。每项阈值 {threshold/1000:g} 秒。", refs=latency_refs)

    closed = [(wid, row) for wid, row in activities if row.get("role") == "closed_loop" and row.get("status") in SUCCESS]
    if valid and final and targets and activities:
        ratio = 0.5 * len(assessed)/len(targets) + 0.5 * bool(closed)
        add("feedback", ratio, f"{len(targets)} 个规定目标中，{len(assessed)} 个已有独立毁伤复核；闭环评估 Agent {'已有' if closed else '尚无'}成功执行记录。毁伤复核与后端闭环评估各占本项一半。",
            objective_refs + [f"闭环评估任务：{wid} / {row.get('work_item')}" for wid, row in closed],
            f"{weights['feedback']/2:g} × 毁伤复核覆盖率 + {weights['feedback']/2:g} × 闭环评估成功标记")
    else:
        add("feedback", reason="等待本轮结束、目标各自的毁伤复核和后端闭环评估记录。", refs=objective_refs)
    complete = final and all(row["score"] is not None for row in dimensions)
    return {"schema_version": "amos.run-scores.v1", "run_id": run_id,
            "rule_version": config["version"], "status": "final" if complete else "pending",
            "total_score": round(sum(row["score"] for row in dimensions), 1) if complete else None,
            "max_score": 100, "earned_score": round(sum(row["score"] or 0 for row in dimensions), 1),
            "evaluated_max": sum(row["max_score"] for row in dimensions if row["score"] is not None),
            "run_finished": bool(final), "dimensions": dimensions, "agent_selections": selections,
            "agents": [{"agent_id": a["agent_id"], "name": a["name"]} for a in FUNCTIONAL_AGENT_CATALOG],
            "note": "演示规则评分；缺失证据不补满分，也不按已评项目折算百分制。",
            "captured_at": evidence.get("captured_at")}


def score_run(manifest):
    if manifest.get("mode") == "dispatch_diagnostic":
        run_id = manifest["run_id"]
        views = [view for view in manifest.get("workflow_views", []) if (view.get("run") or {}).get("run_id") == run_id]
        selections = [{**deepcopy(row), "workflow_id": view["workflow_id"]}
                      for view in views for row in view.get("agent_selections") or []]
        finished = (manifest.get("lifecycle") or {}).get("final_status") == "completed"
        return {"schema_version": "amos.run-scores.v2", "run_id": run_id, "kind": "dispatch_diagnostic",
                "rule_version": "dispatch_diagnostic", "status": "final" if finished else "pending",
                "total_score": None, "run_finished": finished, "dimensions": [], "checks": [],
                "agent_selections": selections, "agents": [{"agent_id": "D1", "name": "数据处理 Agent"}]}
    config = (manifest.get("quality_evaluation") or {}).get("rules") or (manifest.get("scoring_evidence") or {}).get("rules") or rules()
    if config.get("version") == "demo-quality-v2":
        from amos_platform.runtime.quality_scoring import quality_score_run
        return quality_score_run(manifest, config)
    return legacy_score_run(manifest)
