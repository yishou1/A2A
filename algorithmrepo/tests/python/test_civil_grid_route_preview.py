import json
import sys
from math import sqrt
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services"))

from civil_grid_route_preview.app.main import app
from civil_grid_route_preview.planner import MAPS, _search, plan_route


def request(map_id, start=(1, 1), goal=(1, 6)):
    return {
        "map_id": map_id,
        "start": dict(zip(("row", "col"), start)),
        "goal": dict(zip(("row", "col"), goal)),
    }


def assert_grid_waypoints(result, payload):
    points = result["waypoints"]
    grid = MAPS[payload["map_id"]]
    assert points[0] == payload["start"]
    assert points[-1] == payload["goal"]
    length = 0.0
    for first, second in zip(points, points[1:]):
        r1, c1 = first["row"], first["col"]
        r2, c2 = second["row"], second["col"]
        dr, dc = abs(r2 - r1), abs(c2 - c1)
        assert max(dr, dc) == 1, "Every adjacent route cell must be returned."
        assert grid[r2][c2] == "."
        if dr and dc:
            assert grid[r1][c2] == grid[r2][c1] == "."
        length += sqrt(dr + dc)
    assert result["length_cells"] == result["grid_cost_cells"]
    assert result["length_cells"] == pytest.approx(length, abs=1e-6)


def test_open_map_preserves_every_grid_step():
    payload = request("open", (1, 1), (4, 6))
    result = plan_route(payload, {})
    assert result["status"] == "ok"
    assert len(result["waypoints"]) == 6
    assert_grid_waypoints(result, payload)
    assert result["grid_cost_cells"] == pytest.approx(2 + 3 * sqrt(2), abs=1e-6)


def test_detour_preserves_every_grid_step_through_the_only_gap():
    payload = request("detour")
    result = plan_route(payload, {})
    assert result["status"] == "ok"
    assert len(result["waypoints"]) == 11
    assert {"row": 5, "col": 3} in result["waypoints"]
    assert_grid_waypoints(result, payload)
    assert result["grid_cost_cells"] == pytest.approx(7 + 3 * sqrt(2), abs=1e-6)


def test_disconnected_map_reports_no_path():
    result = plan_route(request("separated"), {})
    assert result["status"] == "no_path"
    assert result["waypoints"] == []
    assert result["length_cells"] is None


@pytest.mark.parametrize(
    ("start", "goal", "reason"),
    [((-1, 1), (1, 6), "start_out_of_bounds"), ((1, 1), (1, 3), "goal_blocked")],
)
def test_invalid_endpoints_have_a_distinct_result(start, goal, reason):
    result = plan_route(request("detour", start, goal), {})
    assert result["status"] == "invalid_endpoint"
    assert result["reason"] == reason
    assert result["waypoints"] == []


def test_same_cell_is_a_zero_length_route():
    payload = request("detour", (2, 2), (2, 2))
    result = plan_route(payload, {})
    assert result["waypoints"] == [payload["start"]]
    assert result["length_cells"] == result["grid_cost_cells"] == 0


def test_search_rejects_a_diagonal_that_touches_a_blocked_corner():
    assert _search((".#", ".."), (0, 0), (1, 1)) == ([(0, 0), (1, 0), (1, 1)], 2.0)


def test_service_schema_rejects_external_maps_and_unrecognized_fields(monkeypatch):
    monkeypatch.delenv("CIVIL_GRID_RULES_PATH", raising=False)
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["input_schema_checked"]
        for payload in (
            request("custom"),
            dict(request("open"), grid=["..."]),
            dict(request("open"), vehicle_type="other"),
        ):
            response = client.post("/predict", json={"inputs": payload})
            assert response.status_code == 422
        response = client.post("/predict", json={"inputs": request("detour")})
        assert response.json()["outputs"]["status"] == "ok"
        assert response.json()["outputs"]["rules_applied"] is False
        assert client.get("/preview").status_code == 200
        assert set(client.get("/preview/maps").json()) == {"open", "detour", "separated"}


def test_no_rules_preserves_the_default_route(monkeypatch):
    monkeypatch.delenv("CIVIL_GRID_RULES_PATH", raising=False)
    with TestClient(app) as client:
        payload = request("open")
        baseline = client.post("/predict", json={"inputs": payload}).json()["outputs"]
        assert baseline["rules_applied"] is False
        for vehicle_type in ("aircraft", "vessel"):
            response = client.post("/predict", json={"inputs": dict(payload, vehicle_type=vehicle_type)})
            assert response.json()["outputs"] == baseline


def test_rules_apply_only_to_the_matching_map_and_vehicle_type(monkeypatch, tmp_path):
    rules = tmp_path / "rules.json"
    blocked_cell = {"row": 1, "col": 3}
    rules.write_text(json.dumps([
        {"map_id": "open", "vehicle_type": "vessel", "blocked_cells": [blocked_cell]},
    ]))
    monkeypatch.setenv("CIVIL_GRID_RULES_PATH", str(rules))

    with TestClient(app) as client:
        payload = request("open")
        for vehicle_type in (None, "aircraft", "vessel"):
            inputs = dict(payload, vehicle_type=vehicle_type) if vehicle_type else payload
            result = client.post("/predict", json={"inputs": inputs}).json()["outputs"]
            maps_path = f"/preview/maps?vehicle_type={vehicle_type}" if vehicle_type else "/preview/maps"
            grid = client.get(maps_path).json()["open"]
            assert result["status"] == "ok"
            if vehicle_type == "vessel":
                assert result["rules_applied"] is True
                assert blocked_cell not in result["waypoints"]
                assert result["length_cells"] > 5
                assert grid[1][3] == "#"
            else:
                assert result["rules_applied"] is False
                assert blocked_cell in result["waypoints"]
                assert result["length_cells"] == 5
                assert grid[1][3] == "."
        result = client.post("/predict", json={
            "inputs": dict(request("detour"), vehicle_type="vessel"),
        }).json()["outputs"]
        assert result["status"] == "ok"
        assert result["rules_applied"] is False


@pytest.mark.parametrize(
    "contents",
    [None, "{", '[{"map_id":"open","vehicle_type":"vessel","blocked_cells":[{"row":6,"col":3}]}]'],
    ids=["missing-file", "malformed-json", "out-of-bounds-cell"],
)
def test_explicit_rule_errors_do_not_fall_back(monkeypatch, tmp_path, contents):
    rules = tmp_path / "rules.json"
    if contents is not None:
        rules.write_text(contents)
    monkeypatch.setenv("CIVIL_GRID_RULES_PATH", str(rules))
    with TestClient(app) as client:
        payload = dict(request("open"), vehicle_type="vessel")
        response = client.post("/predict", json={"inputs": payload})
        assert response.status_code == 200
        assert response.json()["ok"] is False
        assert response.json()["error"]["code"] == "RuleConfigurationError"
        response = client.get("/preview/maps?vehicle_type=vessel")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "HTTP_503"
        assert response.json()["error"]["message"]
