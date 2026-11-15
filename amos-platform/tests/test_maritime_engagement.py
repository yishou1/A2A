from __future__ import annotations

from amos_platform.api.app_factory import create_app
from amos_platform.data.scenario_repository import get_scenario
from amos_platform.simulation.engine import SimEngine


SCENARIO_ID = "maritime-convoy-air-defense"


def test_maritime_sensor_evidence_reaches_backend_confirmation_before_authorization():
    from amos_platform.agents.a2a.commander_projection import apply_commander_assessments

    scenario = get_scenario(SCENARIO_ID)
    engine = SimEngine(seed=scenario["default_seed"])
    engine.load_scenario(scenario)
    for _ in range(70):
        engine._tick(30)
    assert all(t.classification == "UNKNOWN" for t in engine.sensor_fusion.tracks.values())
    for _ in range(27):
        engine._tick(30)
    tracks = {engine._truth_target_for_track(t): t for t in engine.sensor_fusion.tracks.values()}
    hostile = tracks["CONTACT-HOSTILE-01"]
    fishing = tracks["CONTACT-FISHING-01"]
    assert hostile.classification == "FAST_ATTACK_CRAFT"
    assert fishing.classification == "FISHING_VESSEL"
    assert hostile.agent_assessment["status"] == "pending"
    assert not engine.engagement_eligibility(hostile.id, asset_id="ESCORT-01", weapon_name="舰载反舰导弹")["eligible"]
    backend_tracks = [
        {"track_id": t.id, "object_type": "ship", "metadata": {"source_class": t.classification.lower()}}
        for t in tracks.values()
    ]
    result = apply_commander_assessments(engine, {
        "workflow_id": "wf-confirm-evidence", "status": "completed",
        "result": {"outputs": {"tracking_result": {"tracks": backend_tracks}}},
    })
    assert result["applied_count"] == 2
    assert engine.engagement_eligibility(hostile.id, asset_id="ESCORT-01", weapon_name="舰载反舰导弹")["eligible"]
    assert not engine.engagement_eligibility(fishing.id, asset_id="ESCORT-01", weapon_name="舰载反舰导弹")["eligible"]


def _identified_tracks() -> tuple[SimEngine, object, object]:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock.update({"run_id": "run-engagement", "scenario_id": SCENARIO_ID})
    engine._tick(990)
    assert len(engine.sensor_fusion.tracks) == 2

    by_truth = {
        engine._truth_target_for_track(track): track
        for track in engine.sensor_fusion.tracks.values()
    }
    hostile = by_truth["CONTACT-HOSTILE-01"]
    fishing = by_truth["CONTACT-FISHING-01"]

    hostile.classification = "FAST_ATTACK_CRAFT"
    hostile.threat_level = "HIGH"
    hostile.kill_chain_phase = "TARGET"
    hostile.agent_assessment = {
        "status": "confirmed",
        "label": "高风险",
        "source": "A2A 后端工作流",
    }
    fishing.classification = "FISHING_VESSEL"
    fishing.threat_level = "HIGH"
    fishing.kill_chain_phase = "TARGET"
    fishing.agent_assessment = {
        "status": "confirmed",
        "label": "渔船",
        "source": "A2A 后端工作流",
    }
    return engine, hostile, fishing


def _issue_warning_and_wait(engine: SimEngine, track: object) -> dict:
    warning = engine.issue_warning_at_track(track.id, authorized=True)
    assert warning["status"] == "issued"
    engine._tick(float(warning["delay_sec"]))
    return warning


def test_fire_command_requires_identification_and_explicit_authorization() -> None:
    engine, hostile, _ = _identified_tracks()

    rejected = engine.fire_weapon_at_track(
        hostile.id,
        asset_id="ESCORT-01",
        weapon_name="舰载反舰导弹",
        authorized=False,
    )
    before_warning = engine.fire_weapon_at_track(
        hostile.id,
        asset_id="ESCORT-01",
        weapon_name="舰载反舰导弹",
        authorized=True,
    )
    warning = engine.issue_warning_at_track(hostile.id, authorized=True)
    warning_alert = engine.get_operator_state()["alerts"][-1]
    during_wait = engine.fire_weapon_at_track(
        hostile.id,
        asset_id="ESCORT-01",
        weapon_name="舰载反舰导弹",
        authorized=True,
    )
    engine._tick(float(warning["delay_sec"]))
    launched = engine.fire_weapon_at_track(
        hostile.id,
        asset_id="ESCORT-01",
        weapon_name="舰载反舰导弹",
        authorized=True,
    )

    assert "error" in rejected
    assert before_warning == {"error": "必须先向目标发出警告"}
    assert "还需等待 120 个仿真秒" in during_wait["error"]
    assert warning["fire_not_before_sec"] - warning["issued_at_sec"] == 120
    assert "海面接触 " in warning_alert["msg"]
    assert "高速攻击艇" in warning_alert["msg"]
    assert "TRK-" not in warning_alert["msg"]
    assert launched["status"] == "launched"
    assert launched["track_id"] == hostile.id
    assert launched["authorization"] == "operator_confirmed"
    assert "threat_id" not in launched
    assert hostile.kill_chain_phase == "ENGAGE"

    public_weapon = engine.get_operator_state()["weapons"][0]
    assert public_weapon["target_track_id"] == hostile.id
    assert "target_threat_id" not in public_weapon
    assert "p_kill" not in public_weapon
    launch_alert = engine.get_operator_state()["alerts"][-1]
    assert "海面接触 " in launch_alert["msg"]
    assert "高速攻击艇" in launch_alert["msg"]
    assert "待识别接触" not in launch_alert["msg"]


def test_weapon_impact_is_detected_when_director_uses_large_steps() -> None:
    engine, hostile, _ = _identified_tracks()
    _issue_warning_and_wait(engine, hostile)
    launched = engine.fire_weapon_at_track(
        hostile.id,
        asset_id="ESCORT-01",
        weapon_name="舰载反舰导弹",
        authorized=True,
    )
    engine.weapons[launched["weapon_id"]]["p_kill"] = 0.0

    for _ in range(4):
        engine._tick(30.0)
        if engine.weapons[launched["weapon_id"]]["status"] != "in_flight":
            break

    weapon = engine.weapons[launched["weapon_id"]]
    assert weapon["status"] == "hit"
    assert weapon["damage_state"] == "impact_pending"
    assert weapon["impact_sim_time"] == engine.clock["elapsed_sec"]

    public_state = engine.get_operator_state()
    public_weapon = next(row for row in public_state["weapons"] if row["id"] == launched["weapon_id"])
    public_track = next(row for row in public_state["fused_tracks"] if row["id"] == hostile.id)
    assert public_weapon["launch_sim_time"] == weapon["launch_time"]
    assert public_weapon["impact_sim_time"] == weapon["impact_sim_time"]
    assert public_weapon["damage_state"] == "impact_pending"
    assert public_track["agent_assessment"]["damage_state"] == "impact_pending"
    assert public_track["agent_assessment"]["behavior_label"] == "导弹命中 · 待毁伤评估"
    public_impact = next(
        row for row in public_state["kill_chain_events"]
        if row.get("type") == "weapon_hit"
    )
    assert public_impact["target_track_id"] == hostile.id
    assert public_impact["position"]["lat"] is not None
    assert public_impact["position"]["lng"] is not None

    engine._tick(120.0)
    public_state = engine.get_operator_state()
    public_weapon = next(row for row in public_state["weapons"] if row["id"] == launched["weapon_id"])
    public_track = next(row for row in public_state["fused_tracks"] if row["id"] == hostile.id)
    assert public_weapon["damage_state"] == "destroyed"
    assert public_weapon["assessed_sim_time"] == weapon["assessed_sim_time"]
    assert public_track["agent_assessment"]["damage_state"] == "destroyed"
    assert public_track["agent_assessment"]["behavior_label"] == "已击毁，威胁解除"
    assert any(
        row.get("type") == "damage_assessment_confirmed"
        and row.get("target_track_id") == hostile.id
        for row in public_state["kill_chain_events"]
    )

    engine.sensor_fusion.current_sim_time = float(
        engine.scenario_story["demo_controls"]["duration_sec"]
    )
    final_tracks = engine.get_operator_state()["fused_tracks"]
    assert any(
        row["id"] == hostile.id
        and row["agent_assessment"].get("damage_state") == "destroyed"
        for row in final_tracks
    )


def test_post_strike_capture_observes_destroyed_target_without_recreating_track() -> None:
    engine, hostile, _ = _identified_tracks()
    engine._tick(3630.0 - float(engine.clock["elapsed_sec"]))
    by_truth = {
        engine._truth_target_for_track(track): track
        for track in engine.sensor_fusion.tracks.values()
    }
    hostile = by_truth["CONTACT-HOSTILE-01"]
    hostile.classification = "FAST_ATTACK_CRAFT"
    hostile.threat_level = "HIGH"
    hostile.kill_chain_phase = "TARGET"
    hostile.agent_assessment = {
        "status": "confirmed",
        "label": "高风险",
        "source": "test",
    }
    truth_id = engine._truth_target_for_track(hostile)
    assert truth_id is not None
    engine._tick(1)
    assert engine.get_operator_state()["follow_launch_prompt"]["track_id"] == hostile.id
    authorized = engine.authorize_follow_asset(
        "UAV-CONFIRM-01",
        hostile.id,
        authorized=True,
    )
    assert authorized["status"] == "authorized"
    engine._tick(4560.0 - float(engine.clock["elapsed_sec"]))
    assert "MAR-MEDIA-07" not in engine.media_capture.captured_media_ids

    engine._apply_damage(engine.threats[truth_id], "destroyed")
    engine.events.append({"type": "damage_assessment_confirmed", "target_threat_id": truth_id})
    engine.sensor_fusion.tracks.pop(hostile.id, None)
    engine._tick(1.0)

    assert "MAR-MEDIA-07" in engine.media_capture.captured_media_ids
    assert hostile.id not in engine.sensor_fusion.tracks


def test_fishing_vessel_remains_no_strike_even_if_risk_is_overstated() -> None:
    engine, _, fishing = _identified_tracks()

    result = engine.fire_weapon_at_track(
        fishing.id,
        asset_id="ESCORT-01",
        weapon_name="舰载反舰导弹",
        authorized=True,
    )

    assert result == {"error": "目标身份未知或属于民用禁射类别"}
    assert engine.weapons == {}


def test_confirmed_fishing_vessel_changes_course_and_departs() -> None:
    engine, _, fishing = _identified_tracks()

    engine._tick(1.0)

    truth_id = engine._truth_target_for_track(fishing)
    assert truth_id == "CONTACT-FISHING-01"
    truth = engine.threats[truth_id]
    assert truth["_confirmed_behavior_applied"] is True
    assert truth["_behavior_phase"] is None
    assert truth["_behavior_phase_name"] == "驶离护航航线"
    assert truth["_commanded_heading"] == 225.0
    assert truth["speed_kts"] == 11.0
    assert [row["label"] for row in truth["_flight_route"]] == [
        "驶离转向点", "外海安全航线",
    ]
    assert truth["_hold_when_route_complete"] is True

    public_track = next(
        row for row in engine.get_operator_state()["fused_tracks"]
        if row["id"] == fishing.id
    )
    assert public_track["agent_assessment"]["status"] == "cleared"
    assert public_track["agent_assessment"]["behavior_state"] == "departing"
    assert public_track["agent_assessment"]["behavior_label"] == "驶离护航航线"


def test_operator_projection_exposes_only_safe_engagement_fields() -> None:
    engine, hostile, fishing = _identified_tracks()

    tracks = {
        item["id"]: item
        for item in engine.get_operator_state()["fused_tracks"]
    }
    hostile_public = tracks[hostile.id]
    fishing_public = tracks[fishing.id]

    assert hostile_public["assessment_level"] == "HIGH"
    assert hostile_public["display_label"].startswith("海面接触 ")
    assert hostile_public["kill_chain_phase"] == "TARGET"
    assert hostile_public["engagement_eligible"] is True
    assert fishing_public["assessment_level"] == "LOW"
    assert fishing_public["engagement_eligible"] is False
    assert fishing_public["engagement_block_reason"] == "目标身份未知或属于民用禁射类别"
    assert "threat_level" not in hostile_public
    assert "kill_chain" not in hostile_public


def test_damage_alert_uses_the_same_operator_contact_label_as_the_map() -> None:
    engine, hostile, _ = _identified_tracks()
    truth_id = engine._truth_target_for_track(hostile)
    assert truth_id is not None
    public_track = next(
        item for item in engine.get_operator_state()["fused_tracks"]
        if item["id"] == hostile.id
    )

    engine._apply_damage(engine.threats[truth_id], "destroyed")
    public_alert = engine.get_operator_state()["alerts"][-1]

    assert public_track["display_label"] in public_alert["msg"]
    assert "高速攻击艇" in public_alert["msg"]
    assert "待识别接触" not in public_alert["msg"]
    assert public_alert["target_track_id"] == hostile.id


def test_operator_contact_labels_remain_stable_when_another_track_disappears() -> None:
    engine, hostile, fishing = _identified_tracks()
    initial = {
        track["id"]: track["display_label"]
        for track in engine.get_operator_state()["fused_tracks"]
    }

    engine.sensor_fusion.tracks.pop(hostile.id)
    remaining = {
        track["id"]: track["display_label"]
        for track in engine.get_operator_state()["fused_tracks"]
    }

    assert remaining[fishing.id] == initial[fishing.id]


def test_confirm_uav_launches_from_escort_and_follows_confirmed_high_threat() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)

    escort_pos = engine.assets["ESCORT-01"]["position"]
    uav_pos = engine.assets["UAV-CONFIRM-01"]["position"]
    assert (uav_pos["lat"], uav_pos["lng"]) == (escort_pos["lat"], escort_pos["lng"])
    assert engine.assets["UAV-CONFIRM-01"]["status"] == "staged"
    assert not any(
        asset["id"] == "UAV-CONFIRM-01"
        for asset in engine.get_operator_state()["assets"]
    )

    engine._tick(2160)
    assert engine.assets["UAV-CONFIRM-01"]["status"] == "staged"
    by_truth = {
        engine._truth_target_for_track(track): track
        for track in engine.sensor_fusion.tracks.values()
    }
    hostile = by_truth["CONTACT-HOSTILE-01"]
    hostile.classification = "FAST_ATTACK_CRAFT"
    hostile.threat_level = "HIGH"
    hostile.agent_assessment = {"status": "confirmed", "source": "test"}
    engine.set_speed(8)

    engine._tick(1)

    prompt_state = engine.get_operator_state()
    prompt = prompt_state["follow_launch_prompt"]
    assert prompt["prompt_type"] == "launch_follow_uav"
    assert prompt["asset_id"] == "UAV-CONFIRM-01"
    assert prompt["track_id"] == hostile.id
    # The confirmation dialog must not force 1x playback: the
    # operator-selected speed keeps running while the dialog is pending.
    assert prompt_state["clock"]["speed"] == 8
    assert "speed_locked_reason" not in prompt_state["clock"]
    assert "speed_resume_value" not in prompt_state["clock"]
    engine.set_speed(32)
    assert engine.clock["speed"] == 32
    assert engine.assets["UAV-CONFIRM-01"]["status"] == "staged"
    assert not any(
        asset["id"] == "UAV-CONFIRM-01"
        for asset in prompt_state["assets"]
    )

    escort_before_launch = dict(engine.assets["ESCORT-01"]["position"])
    authorized = engine.authorize_follow_asset(
        "UAV-CONFIRM-01",
        hostile.id,
        authorized=True,
    )
    assert authorized["status"] == "authorized"
    assert engine.clock["speed"] == 32
    assert "speed_locked_reason" not in engine.clock

    uav = engine.assets["UAV-CONFIRM-01"]
    launch_distance_nm = engine.waypoint_nav._haversine(
        escort_before_launch["lat"],
        escort_before_launch["lng"],
        uav["position"]["lat"],
        uav["position"]["lng"],
    )
    route = engine.waypoint_nav.get_route("UAV-CONFIRM-01")
    assert uav["status"] == "active"
    assert launch_distance_nm < 0.1
    assert uav["_follow_track_id"] == hostile.id
    assert route and route[0]["label"] == "FOLLOW"
    station_bearing = engine.waypoint_nav._bearing(
        hostile.lat, hostile.lng, route[0]["lat"], route[0]["lng"],
    )
    expected_bearing = ((hostile.heading_deg or station_bearing) + 180.0) % 360.0
    assert abs((station_bearing - expected_bearing + 180.0) % 360.0 - 180.0) < 1.0
    assert any(
        asset["id"] == "UAV-CONFIRM-01"
        for asset in engine.get_operator_state()["assets"]
    )

    uav["status"] = "holding"
    engine._tick(1)
    assert uav["status"] == "active"
    assert engine.waypoint_nav.get_route("UAV-CONFIRM-01")[0]["label"] == "FOLLOW"


def test_follow_uav_keeps_a_stable_trailing_station_and_slows_near_it() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine._tick(2160)
    hostile = {
        engine._truth_target_for_track(track): track
        for track in engine.sensor_fusion.tracks.values()
    }["CONTACT-HOSTILE-01"]
    hostile.classification = "FAST_ATTACK_CRAFT"
    hostile.threat_level = "HIGH"
    hostile.heading_deg = 90.0
    hostile.agent_assessment = {"status": "confirmed", "source": "test"}
    engine._tick(1)
    engine.authorize_follow_asset("UAV-CONFIRM-01", hostile.id, authorized=True)

    first_station = engine.waypoint_nav.get_route("UAV-CONFIRM-01")[0]
    uav = engine.assets["UAV-CONFIRM-01"]
    uav["position"].update({"lat": hostile.lat, "lng": hostile.lng + 0.02})
    engine._update_asset_follow_tasks()
    second_station = engine.waypoint_nav.get_route("UAV-CONFIRM-01")[0]

    assert engine.waypoint_nav._haversine(
        first_station["lat"], first_station["lng"],
        second_station["lat"], second_station["lng"],
    ) < 0.05
    uav["position"].update({"lat": second_station["lat"], "lng": second_station["lng"]})
    engine._update_asset_follow_tasks()
    assert 1.0 <= uav["speed_kts"] < uav["_cruise_speed_kts"]


def test_confirm_uav_captures_damage_evidence_and_returns_immediately() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock.update({"run_id": "run-engagement", "scenario_id": SCENARIO_ID})
    engine._tick(2160)
    by_truth = {
        engine._truth_target_for_track(track): track
        for track in engine.sensor_fusion.tracks.values()
    }
    hostile = by_truth["CONTACT-HOSTILE-01"]
    hostile.classification = "FAST_ATTACK_CRAFT"
    hostile.threat_level = "HIGH"
    hostile.kill_chain_phase = "TARGET"
    hostile.agent_assessment = {
        "status": "confirmed",
        "label": "high",
        "source": "test",
    }
    escort_before_launch = dict(engine.assets["ESCORT-01"]["position"])
    engine._tick(1)
    assert engine.get_operator_state()["follow_launch_prompt"]["track_id"] == hostile.id
    authorized = engine.authorize_follow_asset(
        "UAV-CONFIRM-01",
        hostile.id,
        authorized=True,
    )
    assert authorized["status"] == "authorized"
    uav = engine.assets["UAV-CONFIRM-01"]
    assert uav.get("_operator_follow_visible") is True

    _issue_warning_and_wait(engine, hostile)
    launched = engine.fire_weapon_at_track(
        hostile.id,
        asset_id="ESCORT-01",
        weapon_name="舰载反舰导弹",
        authorized=True,
    )
    story_at_fire = engine.clock["scenario_elapsed_sec"]
    engine.set_director_story_hold(True)
    for _ in range(6):
        engine._tick(30.0)
        if engine.weapons[launched["weapon_id"]]["status"] != "in_flight":
            break

    assert engine.weapons[launched["weapon_id"]]["damage_state"] == "impact_pending"
    engine._tick(120.0)
    assert engine.weapons[launched["weapon_id"]]["damage_state"] == "destroyed"
    assert engine.clock["scenario_elapsed_sec"] == story_at_fire
    assert "MAR-MEDIA-07" in engine.media_capture.captured_media_ids
    assert uav.get("_follow_returning_home") is True
    assert uav.get("_operator_follow_visible") is True
    assert engine.waypoint_nav.get_route("UAV-CONFIRM-01")[0]["label"] == "RETURN"
    engine.set_director_story_hold(False)

    engine._tick(max(0.0, 4560.0 - float(engine.clock["elapsed_sec"])))

    assert "MAR-MEDIA-07" in engine.media_capture.captured_media_ids

    duration_sec = float(scenario["demo_controls"]["duration_sec"])
    while engine.clock["elapsed_sec"] < duration_sec and uav["status"] != "staged":
        engine._tick(min(30.0, duration_sec - float(engine.clock["elapsed_sec"])))

    assert uav["status"] == "staged"
    assert engine.clock["elapsed_sec"] <= duration_sec
    assert uav.get("_operator_follow_visible") is False
    assert not any(
        asset["id"] == "UAV-CONFIRM-01"
        for asset in engine.get_operator_state()["assets"]
    )


def test_fire_command_api_applies_the_same_server_side_gates(monkeypatch) -> None:
    from amos_platform.api.routes import sim_routes

    engine, hostile, fishing = _identified_tracks()
    monkeypatch.setattr(sim_routes, "get_engine", lambda: engine)
    app = create_app()
    app.testing = True
    client = app.test_client()

    denied = client.post("/api/v1/sim/commands", json={
        "command_type": "fire",
        "params": {
            "track_id": fishing.id,
            "asset_id": "ESCORT-01",
            "weapon_name": "舰载反舰导弹",
        },
        "authorization": {"approved": True},
    })
    warning = client.post("/api/v1/sim/commands", json={
        "command_type": "warn",
        "params": {"track_id": hostile.id},
        "authorization": {"approved": True},
    })
    too_early = client.post("/api/v1/sim/commands", json={
        "command_type": "fire",
        "params": {
            "track_id": hostile.id,
            "asset_id": "ESCORT-01",
            "weapon_name": "舰载反舰导弹",
        },
        "authorization": {"approved": True},
    })
    engine._tick(float(warning.get_json()["data"]["result"]["delay_sec"]))
    accepted = client.post("/api/v1/sim/commands", json={
        "command_type": "fire",
        "params": {
            "track_id": hostile.id,
            "asset_id": "ESCORT-01",
            "weapon_name": "舰载反舰导弹",
        },
        "authorization": {"approved": True},
    })

    assert denied.status_code == 409
    assert warning.status_code == 200
    assert too_early.status_code == 409
    assert accepted.status_code == 200
    result = accepted.get_json()["data"]["result"]
    assert result["track_id"] == hostile.id
    assert result["authorization"] == "operator_confirmed"


def test_launch_follow_uav_command_authorizes_backend_follow_task(monkeypatch) -> None:
    from amos_platform.api.routes import sim_routes

    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine._tick(2160)
    by_truth = {
        engine._truth_target_for_track(track): track
        for track in engine.sensor_fusion.tracks.values()
    }
    hostile = by_truth["CONTACT-HOSTILE-01"]
    hostile.classification = "FAST_ATTACK_CRAFT"
    hostile.threat_level = "HIGH"
    hostile.agent_assessment = {"status": "confirmed", "source": "test"}
    engine._tick(1)
    assert engine.get_operator_state()["follow_launch_prompt"]["track_id"] == hostile.id
    monkeypatch.setattr(sim_routes, "get_engine", lambda: engine)

    app = create_app()
    app.testing = True
    accepted = app.test_client().post("/api/v1/sim/commands", json={
        "command_type": "launch_follow_uav",
        "params": {
            "track_id": hostile.id,
            "asset_id": "UAV-CONFIRM-01",
        },
        "authorization": {"approved": True},
    })

    assert accepted.status_code == 200
    result = accepted.get_json()["data"]["result"]
    assert result["track_id"] == hostile.id
    assert result["asset_id"] == "UAV-CONFIRM-01"
    assert engine.assets["UAV-CONFIRM-01"]["status"] == "active"
    assert engine.waypoint_nav.get_route("UAV-CONFIRM-01")[0]["label"] == "FOLLOW"


def test_public_scenario_does_not_reveal_private_no_strike_truth_ids() -> None:
    app = create_app()
    app.testing = True
    payload = app.test_client().get(f"/api/v1/scenarios/{SCENARIO_ID}").get_json()["data"]

    assert "engagement_policy" not in payload
    assert "protected_truth_ids" not in str(payload)
    assert "CONTACT-FISHING-01" not in str(payload)
    schedule = payload["function_point_schedule"]
    cue_03 = [row for row in schedule if row["cue_id"] == "MAR-CUE-03"]
    cue_08 = [row for row in schedule if row["cue_id"] == "MAR-CUE-08"]
    assert [row["function_ids"][0] for row in cue_03] == [
        "KC-05", "KC-06", "KC-07", "KC-09", "KC-10", "KC-11",
    ]
    assert cue_03[-1]["at_sec"] < 1470
    assert cue_08[-1]["at_sec"] < 4590
    assert payload["function_runtime_triggers"]["KC-22"]["event"] == "authorized_fire_command"
    assert payload["function_runtime_triggers"]["KC-28"]["event"] == "damage_assessment_confirmed"
