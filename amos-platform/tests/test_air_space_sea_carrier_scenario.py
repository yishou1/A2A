from __future__ import annotations

import hashlib
import math
from pathlib import Path

from amos_platform.agents.a2a.commander_projection import apply_commander_assessments
from amos_platform.data.scenario_repository import get_scenario
from amos_platform.domain.policies.visibility import find_truth_leaks
from amos_platform.simulation.engine import SimEngine


SCENARIO_ID = "air-space-sea-carrier-strike"
ROOT = Path(__file__).resolve().parents[1]
CLASSIFICATIONS = {
    "COASTAL-AIRFIELD-01": "airfield_runway",
    "MOBILE-COASTAL-AD-01": "mobile_coastal_air_defense",
    "CIVILIAN-PORT-01": "civilian_port",
}
DEFAULT_TURN_RATE_DPS = {"air": 4.0, "maritime": 0.8, "space": 0.2}


def _advance(engine: SimEngine, elapsed_sec: float) -> None:
    while float(engine.clock["elapsed_sec"]) < elapsed_sec:
        engine._tick(min(30, elapsed_sec - float(engine.clock["elapsed_sec"])))


def _nm(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    return math.hypot(
        (lat1 - lat2) * 60.0,
        (lng1 - lng2) * 60.0 * math.cos(math.radians(lat1)),
    )


def _position(engine: SimEngine, asset_id: str) -> tuple[float, float]:
    pos = engine.assets[asset_id].get("position") or {}
    return float(pos.get("lat", 0) or 0), float(pos.get("lng", 0) or 0)


def _watch_motion(
    engine: SimEngine, asset_ids: list[str], until_sec: float,
) -> dict[str, list[tuple[float, float]]]:
    """Tick to ``until_sec`` and reject motion no platform could perform.

    ``WaypointNav.set_route`` replaces the entire route and resets the pending
    index, so a second writer for a route a platform is already flying shows up
    here as a teleport or a heading reversal rather than as a quiet no-op.

    Returns:
        Every sampled position per asset, for distance assertions on the path
        actually flown rather than only on the final position.
    """
    samples: dict[str, list[tuple[float, float]]] = {a: [] for a in asset_ids}
    previous: dict[str, dict[str, float]] = {}
    while float(engine.clock["elapsed_sec"]) < until_sec:
        step = min(30.0, until_sec - float(engine.clock["elapsed_sec"]))
        engine._tick(step)
        for asset_id in asset_ids:
            asset = engine.assets[asset_id]
            lat, lng = _position(engine, asset_id)
            heading = float(asset.get("heading_deg", 0) or 0)
            speed = float(asset.get("speed_kts", 0) or 0)
            samples[asset_id].append((lat, lng))
            old = previous.get(asset_id)
            if old is not None:
                moved = _nm(lat, lng, old["lat"], old["lng"])
                reach = max(speed, old["speed"]) * step / 3600.0
                assert moved <= reach * 1.6 + 0.05, (
                    f"{asset_id} moved {moved:.2f}nm in {step:.0f}s at t="
                    f"{engine.clock['elapsed_sec']:.0f} (reach {reach:.2f}nm)"
                )
                if speed > 5.0 and old["speed"] > 5.0:
                    rate = float(asset.get(
                        "max_turn_rate_dps",
                        DEFAULT_TURN_RATE_DPS.get(str(asset.get("domain")), 4.0),
                    ))
                    turned = abs((heading - old["heading"] + 180.0) % 360.0 - 180.0)
                    assert turned <= rate * step + 6.0, (
                        f"{asset_id} turned {turned:.1f}deg in {step:.0f}s at t="
                        f"{engine.clock['elapsed_sec']:.0f} (limit {rate * step:.1f})"
                    )
            previous[asset_id] = {
                "lat": lat, "lng": lng, "heading": heading, "speed": speed,
            }
    return samples


def _authorize_wave_one(engine: SimEngine) -> None:
    track = _track_by_truth(engine, "COASTAL-AIRFIELD-01")
    action = track["engagement_action"]
    result = engine.fire_weapon_at_track(
        track["id"], asset_id=action["asset_id"],
        weapon_name=action["weapon_name"], authorized=True,
    )
    assert result["status"] == "launched"


def _visible_from(scenario: dict, asset_id: str) -> float:
    """When the operator first sees an asset.

    Its placement at that instant is a launch-origin question, not a flight
    path, so the motion invariant is only meaningful from here on.
    """
    window = scenario["asset_visibility_windows"][asset_id]
    return float(window.get("visible_from_sec", 0) or 0)


def _apply_airfield_assessments(engine: SimEngine) -> None:
    workflow_id = f"wf-asc-test-{int(float(engine.clock['elapsed_sec']))}"
    tracking_rows = []
    threat_rows = []
    for track in engine.sensor_fusion.tracks.values():
        truth_id = engine._truth_target_for_track(track)
        assert truth_id in CLASSIFICATIONS
        tracking_rows.append({
            "track_id": track.id,
            "object_type": "ground_installation",
            "metadata": {
                "source_class": CLASSIFICATIONS[truth_id],
                "label": "civilian" if truth_id == "CIVILIAN-PORT-01" else "hostile",
                "affiliation": "neutral" if truth_id == "CIVILIAN-PORT-01" else "red",
                "threat_level": "low" if truth_id == "CIVILIAN-PORT-01" else "high",
            },
            "lat": track.lat,
            "lon": track.lng,
        })
        threat_rows.append({"track_id": track.id, "score": 0.1 if truth_id == "CIVILIAN-PORT-01" else 0.94, "level": "low" if truth_id == "CIVILIAN-PORT-01" else "high"})
    projection = apply_commander_assessments(
        engine,
        {
            "workflow_id": workflow_id,
            "status": "completed",
            "result": {
                "outputs": {
                    "tracking_result": [{"value": {"tracks": tracking_rows}}],
                    "threat_assessment_result": [{"value": {"threats": threat_rows}}],
                },
                "summary": {"verification": "airfield backend fixture"},
            },
        },
        submission={
            "run_id": str(engine.clock.get("run_id") or "run-asc-test"),
            "transport": "gateway",
            "package": {"package_id": "pkg-asc", "verified": True},
            "snapshot_sequence": int(
                engine.sensor_fusion.last_observation_batch.get("tick_id", 0) or 0
            ),
            "simulation_time_sec": float(engine.clock["elapsed_sec"]),
        },
    )
    assert projection["status"] == "completed"
    assert projection["applied_count"] == 3


def _track_by_truth(engine: SimEngine, truth_id: str) -> dict:
    state = engine.get_operator_state()
    return next(
        track for track in state["fused_tracks"]
        if engine._truth_target_for_track(
            engine.sensor_fusion.tracks[str(track.get("id") or track.get("track_id"))]
        ) == truth_id
    )


def test_carrier_scenario_uses_individual_resources_and_complete_offline_media() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    asset_ids = {item["asset_id"] for item in scenario["assets"]}
    assert asset_ids == {
        "SAT-A2S-01", "SAT-A2S-02", "SAT-COM-A2S-01", "CV-01", "DDG-01", "FFG-01", "AEW-01", "UAV-ONEWAY-01", "UAV-ISR-01", "UAV-STRIKE-01",
    }
    assert {item["threat_id"] for item in scenario["threats"]} == set(CLASSIFICATIONS)
    assert all(int(item.get("member_count", 1) or 1) == 1 for item in scenario["asset_profiles"])
    assert len(scenario["media_cues"]) == 11
    assert scenario["map_display"]["space_visual_speed_factor"] == 0.035
    assert scenario["map_display"]["default_layers"]["coordination"] is True
    assert scenario["map_display"]["coordination_link_types"] == ["weapon"]
    assert scenario["map_display"]["trail_window_sec"] == 240
    assert scenario["map_display"]["track_trail_window_sec"] == 360
    assert "SAT-A2S-01" not in scenario["map_display"]["trail_asset_ids"]
    assert scenario["map_display"]["label_asset_ids"] == [
        "SAT-A2S-01", "SAT-A2S-02", "SAT-COM-A2S-01", "CV-01", "DDG-01",
        "FFG-01", "AEW-01", "UAV-ONEWAY-01", "UAV-ISR-01", "UAV-STRIKE-01",
    ]
    assert scenario["map_display"]["asset_label_aliases"]["UAV-ONEWAY-01"] == "自杀无人机 OW-01"
    assert scenario["map_display"]["asset_label_aliases"]["UAV-STRIKE-01"] == (
        "攻击无人机 STRIKE-01（群符号）"
    )
    assert scenario["map_display"]["asset_icon_kinds"] == {
        "UAV-STRIKE-01": "uavSwarm",
    }
    assert scenario["map_display"]["asset_icon_sizes"] == {
        "UAV-STRIKE-01": 32,
    }
    assert len(scenario["map_display"]["space_ground_tracks"]) == 2
    for track in scenario["map_display"]["space_ground_tracks"]:
        assert max(point["lat"] for point in track["points"]) - min(
            point["lat"] for point in track["points"]
        ) >= 2.8
        assert max(point["lng"] for point in track["points"]) - min(
            point["lng"] for point in track["points"]
        ) >= 3.6
    assert scenario["map_display"]["space_node_asset_ids"] == ["SAT-COM-A2S-01"]
    assert len(scenario["space_operations"]["passes"]) == 2
    assert scenario["space_operations"]["intelligence_products"][1]["product_id"] == (
        "ASC-MEDIA-07"
    )
    assert scenario["concept_maturity"] == "public-capability-inspired_near-future_exercise"
    assert scenario["asset_motion_windows"]["UAV-ONEWAY-01"]["launch_from_asset"] == "CV-01"
    roles = {item["asset_id"]: item["role"] for item in scenario["assets"]}
    assert "有人预警指挥机" in roles["AEW-01"]
    assert "自杀式无人机" in roles["UAV-ONEWAY-01"]
    assert "导弹攻击无人机" in roles["UAV-STRIKE-01"]
    assert len(scenario["flight_deck_cycle"]) == 7
    assert {item["mime_type"] for item in scenario["media_cues"]} == {
        "image/png", "image/svg+xml",
    }
    for item in scenario["media_cues"]:
        path = ROOT / item["uri"].removeprefix("/")
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["checksum"]
        assert "authorization" not in path.name.lower()
        if path.suffix == ".svg":
            svg = path.read_text(encoding="utf-8")
            assert "授权执行（操作员）" not in svg
            assert "拒绝 / 返回重规划" not in svg

    assert all(
        (item.get("capture_parameters") or {}).get("renderer_type")
        != "authorization_state"
        for item in scenario["capture_plans"]
    )

    assignments = scenario["engagement_policy"]["target_engagements"]
    assert set(assignments) == {
        "COASTAL-AIRFIELD-01", "MOBILE-COASTAL-AD-01",
    }
    assert len({item["asset_id"] for item in assignments.values()}) == 2
    assert {item["wave"] for item in assignments.values()} == {1, 2}
    assert {item["asset_id"] for item in assignments["COASTAL-AIRFIELD-01"]["participants"]} == {"CV-01", "UAV-ONEWAY-01"}
    assert assignments["COASTAL-AIRFIELD-01"]["participants"][1]["expend_source_asset"] is True
    assert assignments["MOBILE-COASTAL-AD-01"]["asset_id"] == "UAV-STRIKE-01"
    assert scenario["engagement_policy"]["maximum_track_age_sec"] == 600
    assert scenario["engagement_policy"]["maximum_assessment_age_sec"] == 3000
    assert scenario["engagement_policy"]["minimum_comms_strength"] == 60
    assert scenario["engagement_policy"]["maximum_assessment_age_sec"] == 3000
    checkpoints = {
        item["checkpoint_id"]: item for item in scenario["demo_checkpoints"]
    }
    assert checkpoints["ASC-CP-WAVE2"]["min_elapsed_sec"] == 4560
    assert checkpoints["ASC-CP-WAVE2"]["conditions"]["weapon_hit_target_ids"] == [
        "COASTAL-AIRFIELD-01"
    ]
    assert checkpoints["ASC-CP-WAVE2"]["conditions"]["damage_assessment_target_ids"] == [
        "COASTAL-AIRFIELD-01"
    ]
    assert checkpoints["ASC-CP-WAVE1"]["engagement_wave"] == 1
    assert checkpoints["ASC-CP-WAVE1"]["conditions"]["media_ids_released"] == [
        "ASC-MEDIA-06"
    ]
    assert checkpoints["ASC-CP-WAVE1"]["submit_analysis"] is True
    assert checkpoints["ASC-CP-WAVE2"]["engagement_wave"] == 2
    assert checkpoints["ASC-CP-WAVE2"]["submit_analysis"] is True
    assert checkpoints["ASC-CP-CLOSE"].get("requires_operator_action") is not True
    assert "operator_action_type" not in checkpoints["ASC-CP-CLOSE"]
    assert checkpoints["ASC-CP-CLOSE"]["pause"] is False
    assert checkpoints["ASC-CP-CLOSE"]["submit_analysis"] is False
    assert checkpoints["ASC-CP-CLOSE"]["conditions"]["weapon_hit_target_ids"] == [
        "COASTAL-AIRFIELD-01", "MOBILE-COASTAL-AD-01",
    ]
    assert checkpoints["ASC-CP-CLOSE"]["conditions"]["damage_assessment_target_ids"] == [
        "COASTAL-AIRFIELD-01", "MOBILE-COASTAL-AD-01",
    ]
    capture_by_media = {
        item["media_id"]: item for item in scenario["capture_plans"]
    }
    assert capture_by_media["ASC-MEDIA-10"]["target_refs"] == [
        "MOBILE-COASTAL-AD-01"
    ]
    assert capture_by_media["ASC-MEDIA-10"]["capture_parameters"][
        "required_weapon_hit_target_ids"
    ] == ["MOBILE-COASTAL-AD-01"]
    assert capture_by_media["ASC-MEDIA-10"]["capture_parameters"][
        "required_damage_assessment_target_ids"
    ] == ["MOBILE-COASTAL-AD-01"]
    assert capture_by_media["ASC-MEDIA-09"]["capture_parameters"][
        "required_damage_assessment_target_ids"
    ] == ["COASTAL-AIRFIELD-01", "MOBILE-COASTAL-AD-01"]


def test_satellites_traverse_the_complete_local_ground_track_during_access() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    initial = _position(engine, "SAT-A2S-01")

    _advance(engine, 240)
    assert _nm(*initial, *_position(engine, "SAT-A2S-01")) < 0.01

    _advance(engine, 360)
    capture_position = _position(engine, "SAT-A2S-01")
    target = next(
        item["position"] for item in scenario["threats"]
        if item["threat_id"] == "COASTAL-AIRFIELD-01"
    )
    assert _nm(*capture_position, target["lat"], target["lng"]) < 35

    _advance(engine, 599)
    final_point = scenario["asset_routes"]["SAT-A2S-01"][-1]
    assert _nm(*_position(engine, "SAT-A2S-01"), final_point["lat"], final_point["lng"]) < 0.5


def test_carrier_scenario_has_clear_east_to_west_sea_land_geometry() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    assert "北吕宋东岸" in scenario["theater"]["name"]

    target_longitudes = [item["position"]["lng"] for item in scenario["threats"]]
    carrier_route = scenario["asset_routes"]["CV-01"]
    carrier_longitudes = [item["lng"] for item in carrier_route]
    assert max(target_longitudes) <= 121.97
    assert min(carrier_longitudes) >= 122.68
    assert min(carrier_longitudes) - max(target_longitudes) >= 0.65

    initial = {item["asset_id"]: item["position"] for item in scenario["assets"]}
    assert initial["DDG-01"]["lat"] - initial["CV-01"]["lat"] >= 0.20
    assert initial["CV-01"]["lat"] - initial["FFG-01"]["lat"] >= 0.20


def test_carrier_sensor_evidence_classifies_military_and_protected_ground_contacts() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    _advance(engine, 2220)

    classifications_by_truth: dict[str, set[str]] = {}
    for track in engine.sensor_fusion.tracks.values():
        truth_id = engine._truth_target_for_track(track)
        classifications_by_truth.setdefault(str(truth_id), set()).add(track.classification)

    assert classifications_by_truth == {
        "COASTAL-AIRFIELD-01": {"AIRFIELD_RUNWAY"},
        "MOBILE-COASTAL-AD-01": {"MOBILE_COASTAL_AIR_DEFENSE"},
        "CIVILIAN-PORT-01": {"CIVILIAN_PORT"},
    }


def test_carrier_launch_visibility_and_all_air_assets_keep_moving() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)

    assert {item["id"] for item in engine.get_operator_state()["assets"]} == {
        "SAT-COM-A2S-01", "CV-01", "DDG-01", "FFG-01",
    }
    _advance(engine, 240)
    assert "SAT-A2S-01" in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }
    _advance(engine, 600)
    assert "SAT-A2S-01" not in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }
    _advance(engine, 840)
    assert "AEW-01" in (
        {item["id"] for item in engine.get_operator_state()["assets"]}
    )
    assert {"UAV-ISR-01", "UAV-ONEWAY-01", "UAV-STRIKE-01"}.isdisjoint({
        item["id"] for item in engine.get_operator_state()["assets"]
    })
    _advance(engine, 960)
    assert "UAV-ISR-01" in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }
    _advance(engine, 1680)
    assert "SAT-A2S-02" in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }
    _advance(engine, 2040)
    assert "SAT-A2S-02" not in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }
    _advance(engine, 2399)
    assert {"UAV-ONEWAY-01", "UAV-STRIKE-01"}.isdisjoint({
        item["id"] for item in engine.get_operator_state()["assets"]
    })
    _advance(engine, 2400)
    assert "UAV-STRIKE-01" in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }
    assert "UAV-ONEWAY-01" not in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }
    _advance(engine, 2880)
    visible = {item["id"] for item in engine.get_operator_state()["assets"]}
    assert len(visible) == 8
    assert {"UAV-ONEWAY-01", "UAV-STRIKE-01"}.issubset(visible)
    assert all(
        engine.assets[asset_id]["status"] == "active"
        and float(engine.assets[asset_id]["speed_kts"]) > 0
        and engine.waypoint_nav.get_route(asset_id)
        for asset_id in visible
        if asset_id != "SAT-COM-A2S-01"
    )
    _advance(engine, 3600)
    assert "UAV-STRIKE-01" in {
        item["id"] for item in engine.get_operator_state()["assets"]
    }


def test_target_specific_weapons_wave_gate_and_one_way_asset_conversion() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock["run_id"] = "run-asc-test"
    _advance(engine, 3400)
    _apply_airfield_assessments(engine)

    airfield = _track_by_truth(engine, "COASTAL-AIRFIELD-01")
    assert airfield["engagement_action"]["coordinated"] is True
    assert {item["asset_id"] for item in airfield["engagement_action"]["participants"]} == {
        "CV-01", "UAV-ONEWAY-01",
    }
    assert airfield["engagement_eligible"] is True
    mobile = _track_by_truth(engine, "MOBILE-COASTAL-AD-01")
    assert mobile["engagement_action"]["asset_id"] == "UAV-STRIKE-01"
    assert mobile["engagement_action"]["weapon_name"] == "舰载无人机空地导弹"
    assert mobile["engagement_action"]["coordinated"] is False
    assert mobile["engagement_eligible"] is False

    civilian = _track_by_truth(engine, "CIVILIAN-PORT-01")
    assert civilian["engagement_eligible"] is False

    track = airfield
    action = airfield["engagement_action"]
    result = engine.fire_weapon_at_track(
        track["id"], asset_id=action["asset_id"],
        weapon_name=action["weapon_name"], authorized=True,
    )
    assert result["status"] == "launched"
    assert result["coordinated"] is True
    assert len(result["participants"]) == 2
    assert {item["asset_id"] for item in result["participants"]} == {"CV-01", "UAV-ONEWAY-01"}
    assert engine.assets["UAV-ONEWAY-01"]["status"] == "expended"
    assert engine.assets["UAV-ONEWAY-01"]["_ammo"]["自杀式无人机战斗部"] == 0
    assert find_truth_leaks(result) == []

    _advance(engine, 4570)
    assert any(
        event.get("type") == "damage_assessment_confirmed"
        for event in engine.events
    )
    assert "ASC-MEDIA-08" in engine.media_capture.captured_media_ids
    _apply_airfield_assessments(engine)
    mobile_track = _track_by_truth(engine, "MOBILE-COASTAL-AD-01")
    assert mobile_track["engagement_eligible"] is True
    action = mobile_track["engagement_action"]
    result = engine.fire_weapon_at_track(
        mobile_track["id"], asset_id=action["asset_id"],
        weapon_name=action["weapon_name"], authorized=True,
    )
    assert result["status"] == "launched"
    assert result["coordinated"] is False
    assert len(result["participants"]) == 1
    assert result["participants"][0]["asset_id"] == "UAV-STRIKE-01"
    assert engine.assets["UAV-STRIKE-01"]["_ammo"]["舰载无人机空地导弹"] == 0
    _advance(engine, 5400)
    assert {event.get("target_threat_id") for event in engine.events if event.get("type") == "weapon_hit"} == {
        "COASTAL-AIRFIELD-01", "MOBILE-COASTAL-AD-01",
    }
    engine.scenario_story["agent_analysis"] = {
        "source": "commander_workflow",
        "status": "completed",
    }
    _advance(engine, 5760)
    assessed_targets = {
        event.get("target_threat_id")
        for event in engine.events
        if event.get("type") == "damage_assessment_confirmed"
    }
    assert assessed_targets == {
        "COASTAL-AIRFIELD-01", "MOBILE-COASTAL-AD-01",
    }
    assert "ASC-MEDIA-10" in engine.media_capture.captured_media_ids
    assert "ASC-MEDIA-09" in engine.media_capture.captured_media_ids
    assert engine.assets["UAV-STRIKE-01"]["_current_behavior"] == (
        "post_launch_carrier_recovery"
    )
    assert engine.assets["UAV-ISR-01"]["_current_behavior"] == "carrier_recovery"
    assert engine.assets["AEW-01"]["_current_behavior"] == "carrier_recovery"


def test_wave_one_remains_authorizable_after_real_backend_checkpoint_delay() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock["run_id"] = "run-asc-assessment-age"

    _advance(engine, 2193)
    _apply_airfield_assessments(engine)
    _advance(engine, 3920)

    airfield = _track_by_truth(engine, "COASTAL-AIRFIELD-01")
    assert airfield["engagement_eligible"] is True
    assert airfield["engagement_action"]["wave"] == 1


def test_bda_media_never_appears_before_a_real_weapon_hit() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock["run_id"] = "run-asc-test"

    _advance(engine, 4800)

    assert "ASC-MEDIA-08" not in engine.media_capture.captured_media_ids
    assert "ASC-MEDIA-10" not in engine.media_capture.captured_media_ids
    assert "ASC-MEDIA-09" not in engine.media_capture.captured_media_ids


def test_withheld_first_wave_keeps_one_way_uav_armed_and_off_target() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock["run_id"] = "run-asc-test"
    _advance(engine, _visible_from(scenario, "UAV-ONEWAY-01"))
    flown = _watch_motion(engine, ["UAV-ONEWAY-01"], 5400)["UAV-ONEWAY-01"]
    asset = engine.assets["UAV-ONEWAY-01"]
    assert asset["_current_behavior"] == "wave1_terminal_hold"
    assert asset["status"] == "active"
    assert asset["_ammo"]["自杀式无人机战斗部"] == 1
    assert not [
        event for event in engine.events
        if event.get("type") == "one_way_asset_committed"
    ]
    assert not [
        weapon for weapon in engine.weapons.values()
        if weapon.get("source_asset_id") == "UAV-ONEWAY-01"
    ]
    threat = engine.threats["COASTAL-AIRFIELD-01"]
    port = engine.threats["CIVILIAN-PORT-01"]
    closest_target = min(
        _nm(lat, lng, float(threat["lat"]), float(threat["lng"]))
        for lat, lng in flown
    )
    closest_port = min(
        _nm(lat, lng, float(port["lat"]), float(port["lng"]))
        for lat, lng in flown
    )
    assert closest_target >= 5.0, closest_target
    assert closest_port > float(
        scenario["engagement_policy"]["protected_asset_buffer_nm"]
    ), closest_port


def test_second_wave_release_route_is_written_only_by_radar_fire_command() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    standoff = next(
        phase for phase in scenario["asset_behavior_phases"]["UAV-STRIKE-01"]
        if phase["behavior"] == "standoff_weapon_hold"
    )
    standoff_labels = {point["label"] for point in standoff["route"]}
    return_labels = {
        point["label"]
        for point in scenario["engagement_policy"]["post_launch_routes"]["UAV-STRIKE-01"]
    }
    # The two routes must be tellable apart, or this test proves nothing.
    assert not (standoff_labels & return_labels)

    def fly(fire: bool) -> tuple[SimEngine, set[str], str]:
        engine = SimEngine(seed=int(scenario["default_seed"]))
        engine.load_scenario(scenario)
        engine.clock["run_id"] = "run-asc-test"
        _advance(engine, 3400)
        _apply_airfield_assessments(engine)
        _authorize_wave_one(engine)
        _advance(engine, 4570)
        if fire:
            _apply_airfield_assessments(engine)
            track = _track_by_truth(engine, "MOBILE-COASTAL-AD-01")
            action = track["engagement_action"]
            result = engine.fire_weapon_at_track(
                track["id"], asset_id=action["asset_id"],
                weapon_name=action["weapon_name"], authorized=True,
            )
            assert result["status"] == "launched"
        _advance(engine, 4800)
        asset = engine.assets["UAV-STRIKE-01"]
        return engine, {
            point["label"] for point in engine.waypoint_nav.get_route("UAV-STRIKE-01")
        }, asset["_current_behavior"]

    withheld, labels, behavior = fly(fire=False)
    assert labels <= standoff_labels, labels
    assert behavior == "standoff_weapon_hold"
    assert withheld.assets["UAV-STRIKE-01"]["_ammo"]["舰载无人机空地导弹"] == 1

    released, labels, behavior = fly(fire=True)
    assert labels <= return_labels, labels
    assert behavior == "post_launch_carrier_recovery"
    assert released.assets["UAV-STRIKE-01"]["position"]["alt_ft"] == 7000
    assert released.assets["UAV-STRIKE-01"]["_ammo"]["舰载无人机空地导弹"] == 0


def test_delayed_second_wave_still_attacks_radar_with_missile_uav() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock["run_id"] = "run-asc-test"

    _advance(engine, 3400)
    _apply_airfield_assessments(engine)
    _authorize_wave_one(engine)

    _advance(engine, 5000)
    _apply_airfield_assessments(engine)
    asset = engine.assets["UAV-STRIKE-01"]
    assert asset["status"] == "active"
    assert asset["_ammo"]["舰载无人机空地导弹"] == 1
    track = _track_by_truth(engine, "MOBILE-COASTAL-AD-01")
    assert track["engagement_eligible"] is True
    action = track["engagement_action"]
    result = engine.fire_weapon_at_track(
        track["id"], asset_id=action["asset_id"],
        weapon_name=action["weapon_name"], authorized=True,
    )
    assert result["status"] == "launched"

    released = [
        weapon for weapon in engine.weapons.values()
        if weapon.get("source_asset_id") == "UAV-STRIKE-01"
    ]
    assert len(released) == 1
    assert released[0]["launch_time"] >= 5000
    assert engine.assets["UAV-STRIKE-01"]["_ammo"]["舰载无人机空地导弹"] == 0

    _advance(engine, 5600)
    assert any(
        event.get("type") == "weapon_hit"
        and event.get("weapon_id") == released[0]["id"]
        and event.get("target_threat_id") == "MOBILE-COASTAL-AD-01"
        for event in engine.events
    )


def test_first_wave_bda_keeps_isr_on_station_until_the_second_target_bda() -> None:
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock["run_id"] = "run-asc-test"

    _advance(engine, 3400)
    _apply_airfield_assessments(engine)
    _authorize_wave_one(engine)
    _advance(engine, 4380)

    assert any(
        event.get("type") == "damage_assessment_confirmed"
        for event in engine.events
    )
    assert engine.assets["UAV-ISR-01"]["_current_behavior"] == "post_strike_bda_orbit"
    _advance(engine, 5600)
    assert engine.assets["UAV-ISR-01"]["_current_behavior"] == "post_strike_bda_orbit"
    assert engine.assets["AEW-01"]["_current_behavior"] == "wave2_condition_assessment"


def test_scenario_stays_consistent_when_no_backend_assessment_ever_arrives() -> None:
    """No classification, no strike — and no asset placed on a stale assumption.

    Nothing in the choreography may be calibrated to a backend response that
    might be late or missing: with the assessment fixture never applied, every
    platform must simply fly its declared timeline and both attack platforms
    must retain their unspent weapons.
    """
    scenario = get_scenario(SCENARIO_ID)
    assert scenario is not None
    engine = SimEngine(seed=int(scenario["default_seed"]))
    engine.load_scenario(scenario)
    engine.clock["run_id"] = "run-asc-test"
    duration = float(scenario["demo_controls"]["duration_sec"])

    _advance(engine, max(
        _visible_from(scenario, "UAV-ONEWAY-01"),
        _visible_from(scenario, "UAV-STRIKE-01"),
    ))
    samples = _watch_motion(engine, ["UAV-ONEWAY-01", "UAV-STRIKE-01"], duration)

    assert engine.weapons == {}
    assert not [
        event for event in engine.events
        if event.get("type") in {"one_way_asset_committed", "weapon_hit"}
    ]

    payload = engine.assets["UAV-ONEWAY-01"]
    assert payload["_current_behavior"] == "wave1_terminal_hold"
    assert payload["status"] == "active"
    assert payload["_ammo"]["自杀式无人机战斗部"] == 1
    # Without a second-wave fire command there is no artificial clock-driven
    # return: the armed platform remains in its declared safe standoff hold.
    assert engine.assets["UAV-STRIKE-01"]["_current_behavior"] == "standoff_weapon_hold"

    threat = engine.threats["MOBILE-COASTAL-AD-01"]
    closest = min(
        _nm(lat, lng, float(threat["lat"]), float(threat["lng"]))
        for lat, lng in samples["UAV-ONEWAY-01"]
    )
    assert closest >= 5.0, closest
