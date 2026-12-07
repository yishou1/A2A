from copy import deepcopy
from types import SimpleNamespace
from threading import RLock

import pytest
from flask import Blueprint, Flask

from amos_platform.runtime.scoring import capture_evidence, rules, score_run, selection_observations, workflow_observations
from amos_platform.runtime.run_manifest import RunManifestStore, render_html_report, render_markdown_report


def completed_run():
    config = deepcopy(rules())
    config["version"] = "demo-rules-v1"
    config["weights"] = {"objectives": 40, "workflow": 20, "constraints": 20, "timeliness": 10, "feedback": 10}
    config["scenarios"] = {"test": {"target_ids": ["T1", "T2"]}}
    events = []
    weapons = []
    for index, target in enumerate(["T1", "T2"]):
        wid = f"W{index}"
        events.extend([
            {"type": "authorized_fire_command", "weapon_id": wid, "target_threat_id": target, "command_source": "operator", "sim_time": 10},
            {"type": "damage_assessment_confirmed", "target_threat_id": target, "damage_state": "destroyed", "sim_time": 20},
        ])
        weapons.append({"id": wid, "target_threat_id": target, "launch_time": 10})
    view = {"workflow_id": "wf", "status": "completed", "scoring_execution_verified": True, "run": {"run_id": "run-1", "current": True}, "scoring_observations": [
        {"role": "tactical_intelligence", "work_item": "observe", "status": "completed", "duration_ms": 2500, "execution_mode": "remote_agent"},
        {"role": "closed_loop", "work_item": "close", "status": "completed", "duration_ms": 3000, "execution_mode": "algolib"},
    ]}
    return {"run_id": "run-1", "workflow_views": [view], "director": {"status": "completed", "checkpoints": [
        {"checkpoint_id": "CP1", "submission": {"workflow_id": "wf"}},
    ]}, "scoring_evidence": {"run_id": "run-1", "ledger_complete": True, "rules": config, "target_ids": ["T1", "T2"],
        "protected_ids": ["CIVILIAN"], "lifecycle": "completed", "checkpoints": [{"checkpoint_id": "CP1", "submit_analysis": True}],
        "events": events, "weapons": weapons}}


def by_id(result, key):
    return next(row for row in result["dimensions"] if row["id"] == key)


def test_full_score_is_sum_of_evidenced_dimensions_and_deductions_are_exact():
    manifest = completed_run()
    result = score_run(manifest)
    assert result["total_score"] == 100
    assert result["status"] == "final"
    manifest["scoring_evidence"]["events"][-1]["damage_state"] = "damaged"
    result = score_run(manifest)
    assert result["total_score"] == 80
    assert by_id(result, "objectives")["deduction"] == 20
    assert by_id(result, "feedback")["score"] == 10, "damage observation is distinct from achieving destruction"


def test_hit_without_post_impact_assessment_does_not_satisfy_objective():
    manifest = completed_run()
    manifest["scoring_evidence"]["events"] = [e for e in manifest["scoring_evidence"]["events"] if e["type"] != "damage_assessment_confirmed"]
    manifest["scoring_evidence"]["events"].append({"type": "weapon_hit", "target_threat_id": "T1"})
    result = score_run(manifest)
    assert by_id(result, "objectives")["score"] == 0
    assert by_id(result, "feedback")["score"] == 5


@pytest.mark.parametrize("change", ["time", "target", "source"])
def test_authorization_must_match_weapon_target_source_and_launch_time(change):
    manifest = completed_run()
    event = manifest["scoring_evidence"]["events"][0]
    event.update({"time": {"sim_time": 12}, "target": {"target_threat_id": "T2"}, "source": {"command_source": "autonomous"}}[change])
    result = score_run(manifest)
    assert by_id(result, "constraints")["score"] == 15


def test_protected_target_execution_is_deducted_even_with_authorization():
    manifest = completed_run()
    manifest["scoring_evidence"]["protected_ids"] = ["T1"]
    assert by_id(score_run(manifest), "constraints")["score"] == 15


def test_unknown_duration_is_pending_and_never_renormalized_to_100():
    manifest = completed_run()
    del manifest["workflow_views"][0]["scoring_observations"][0]["duration_ms"]
    result = score_run(manifest)
    assert result["total_score"] is None
    assert result["earned_score"] == result["evaluated_max"] == 90
    assert by_id(result, "timeliness")["status"] == "pending"


def test_late_and_failed_responses_do_not_earn_timeliness_credit():
    manifest = completed_run()
    activities = manifest["workflow_views"][0]["scoring_observations"]
    activities[0]["duration_ms"] = 120001
    assert by_id(score_run(manifest), "timeliness")["score"] == 5
    activities[1]["status"] = "failed"
    assert by_id(score_run(manifest), "timeliness")["score"] == 0


def test_reached_checkpoint_needs_successful_backend_and_non_mock_observations():
    manifest = completed_run()
    manifest["workflow_views"][0]["status"] = "failed"
    assert by_id(score_run(manifest), "workflow")["score"] == 0
    assert workflow_observations([{"role": "closed_loop", "is_mock": True, "status": "completed"}]) == []


def test_live_and_foreign_run_cannot_publish_final_score_or_foreign_choices():
    manifest = completed_run()
    manifest["director"]["status"] = "running"
    manifest["scoring_evidence"]["lifecycle"] = "paused"
    assert score_run(manifest)["total_score"] is None
    manifest["scoring_evidence"]["lifecycle"] = "completed"
    manifest["workflow_views"][0]["run"]["run_id"] = "other"
    manifest["workflow_views"][0]["agent_selections"] = [{"agent_id": "A1"}]
    result = score_run(manifest)
    assert result["agent_selections"] == []
    assert result["total_score"] is None
    manifest["scoring_evidence"]["run_id"] = "other"
    assert not score_run(manifest)["run_finished"]


def test_old_archive_has_no_fabricated_score():
    result = score_run({"run_id": "old", "lifecycle": {"status": "completed"}})
    assert result["total_score"] is None
    assert result["agent_selections"] == []


def test_selection_ledger_is_not_truncated_and_nonfinite_rejections_are_json_safe():
    trace = [{"event_type": "agent_selection_decided", "role": "tactical_intelligence", "work_item": "identify", "target": "one", "selected_at": "2026-11-30T10:00:00Z", "candidates": [
        {"instance_key": "one", "score": 80.4, "accepted": True, "components": {"resource_score": 24}},
        {"instance_key": "two", "score": float("-inf"), "accepted": False},
    ]}] + [{"event_type": "poll"} for _ in range(600)]
    rows = selection_observations(trace + trace[:1])
    assert len(rows) == 1
    assert rows[0]["agent_id"] == "A1"
    assert rows[0]["candidates"][0]["selected"]
    assert rows[0]["candidates"][1]["score"] is None


def test_snapshot_omits_positions_and_rules_survive_archive_reload(tmp_path):
    manifest = completed_run()
    engine = SimpleNamespace(clock={"run_id": "run-1", "scenario_id": "test", "lifecycle": "completed"},
        events=manifest["scoring_evidence"]["events"], weapons={w["id"]: {**w, "lat": 20, "lng": 30} for w in manifest["scoring_evidence"]["weapons"]})
    config = manifest["scoring_evidence"]["rules"]
    snapshot = capture_evidence(engine, {"demo_checkpoints": [{"checkpoint_id": "CP1", "submit_analysis": True}], "engagement_policy": {}}, frozen_rules=config)
    assert "lat" not in snapshot["weapons"][0]
    store = RunManifestStore(tmp_path / "runs.sqlite")
    store.begin_run({"run_id": "run-1"})
    store.record_director_state("run-1", {"director_status": "completed", "reached_checkpoints": manifest["director"]["checkpoints"]})
    store.record_scoring_evidence("run-1", snapshot)
    store.record_workflow_view("run-1", manifest["workflow_views"][0])
    archived = RunManifestStore(tmp_path / "runs.sqlite").get("run-1")
    assert archived["scores"]["total_score"] == 100
    assert "任务评分与 Agent 选择依据" in render_markdown_report(archived)
    assert "任务评分与 Agent 选择依据" in render_html_report(archived)
    with pytest.raises(ValueError):
        store.record_scoring_evidence("other", snapshot)


def test_score_route_has_no_store_cache_and_handles_missing_run(monkeypatch):
    import amos_platform.api.routes.run_routes as routes
    monkeypatch.setattr(routes, "get_runtime", lambda: SimpleNamespace(get_run_scores=lambda run_id: score_run(completed_run()) if run_id == "run-1" else None))
    app = Flask(__name__)
    blueprint = Blueprint("scores", __name__)
    routes.register_run_routes(blueprint)
    app.register_blueprint(blueprint)
    response = app.test_client().get("/api/v1/runs/run-1/scores")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json["data"]["total_score"] == 100
    assert app.test_client().get("/api/v1/runs/missing/scores").status_code == 404
