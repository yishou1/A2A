"""Route previews on a fixed set of fictional grids."""

from __future__ import annotations

import json
from heapq import heappop, heappush
from math import inf, sqrt
from pathlib import Path

Point = tuple[int, int]
Grid = tuple[str, ...]
Rules = dict[tuple[str, str], frozenset[Point]]
VEHICLE_TYPES = ("aircraft", "vessel")
DIAGONAL_COST = sqrt(2)
MOVES = (
    (-1, 0), (0, -1), (0, 1), (1, 0),
    (-1, -1), (-1, 1), (1, -1), (1, 1),
)
MAPS: dict[str, Grid] = {
    "open": ("........",) * 6,
    "detour": (
        "...#....",
        "...#....",
        "...#....",
        "...#....",
        "...#....",
        "........",
    ),
    "separated": ("...#....",) * 6,
}


def _inside(grid: Grid, point: Point) -> bool:
    row, col = point
    return 0 <= row < len(grid) and 0 <= col < len(grid[0])


def _walkable(grid: Grid, point: Point) -> bool:
    return _inside(grid, point) and grid[point[0]][point[1]] == "."


def _octile(first: Point, second: Point) -> float:
    rows = abs(first[0] - second[0])
    cols = abs(first[1] - second[1])
    return max(rows, cols) + (DIAGONAL_COST - 1) * min(rows, cols)


def _search(grid: Grid, start: Point, goal: Point) -> tuple[list[Point], float] | None:
    costs = {start: 0.0}
    parents: dict[Point, Point] = {}
    pending = [(_octile(start, goal), 0.0, start)]
    while pending:
        _, cost, current = heappop(pending)
        if cost != costs[current]:
            continue
        if current == goal:
            path = [goal]
            while path[-1] != start:
                path.append(parents[path[-1]])
            return list(reversed(path)), cost
        row, col = current
        for dr, dc in MOVES:
            next_cell = (row + dr, col + dc)
            if not _walkable(grid, next_cell):
                continue
            diagonal = bool(dr and dc)
            if diagonal and (
                not _walkable(grid, (row + dr, col))
                or not _walkable(grid, (row, col + dc))
            ):
                continue
            next_cost = cost + (DIAGONAL_COST if diagonal else 1.0)
            if next_cost < costs.get(next_cell, inf):
                costs[next_cell] = next_cost
                parents[next_cell] = current
                heappush(pending, (next_cost + _octile(next_cell, goal), next_cost, next_cell))
    return None


def _point(value: object) -> Point:
    if (
        not isinstance(value, dict)
        or set(value) != {"row", "col"}
        or type(value["row"]) is not int
        or type(value["col"]) is not int
    ):
        raise ValueError("Each point must contain integer row and col values.")
    return value["row"], value["col"]


class RuleConfigurationError(ValueError):
    """An explicit rule file is unreadable or invalid."""


def load_rules(path: Path) -> Rules:
    try:
        entries = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuleConfigurationError(
            "CIVIL_GRID_RULES_PATH must point to a readable UTF-8 JSON file."
        ) from exc
    if not isinstance(entries, list):
        raise RuleConfigurationError("The rule file must contain a JSON array.")

    rules: Rules = {}
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict) or set(entry) != {"map_id", "vehicle_type", "blocked_cells"}:
            raise RuleConfigurationError(f"Rule {index} must contain map_id, vehicle_type and blocked_cells.")
        map_id, vehicle_type = entry["map_id"], entry["vehicle_type"]
        if not isinstance(map_id, str) or map_id not in MAPS or vehicle_type not in VEHICLE_TYPES:
            raise RuleConfigurationError(f"Rule {index} must select a built-in fictional map and vehicle type.")
        key = (map_id, vehicle_type)
        if key in rules:
            raise RuleConfigurationError(f"Rule {index} duplicates a map and vehicle type.")
        cells = entry["blocked_cells"]
        if not isinstance(cells, list):
            raise RuleConfigurationError(f"Rule {index} blocked_cells must be an array.")
        try:
            blocked = frozenset(_point(cell) for cell in cells)
        except ValueError as exc:
            raise RuleConfigurationError(f"Rule {index} contains an invalid grid cell.") from exc
        if any(not _inside(MAPS[map_id], cell) for cell in blocked):
            raise RuleConfigurationError(f"Rule {index} contains a cell outside its fictional map.")
        rules[key] = blocked
    return rules


def grid_for(map_id: str, vehicle_type: str | None, rules: Rules | None) -> tuple[Grid, bool]:
    grid = MAPS[map_id]
    cells = rules.get((map_id, vehicle_type)) if rules and vehicle_type is not None else None
    if cells is None:
        return grid, False
    return tuple(
        "".join("#" if (r, c) in cells else cell for c, cell in enumerate(row))
        for r, row in enumerate(grid)
    ), True


def plan_route(inputs: dict, _params: dict, *, rules: Rules | None = None) -> dict:
    required = {"map_id", "start", "goal"}
    if not required <= inputs.keys() or inputs.keys() - required - {"vehicle_type"}:
        raise ValueError("Expected map_id, start, goal and an optional vehicle_type.")
    map_id = inputs["map_id"]
    if not isinstance(map_id, str) or map_id not in MAPS:
        raise ValueError("Select one of the bundled fictional maps.")
    vehicle_type = inputs.get("vehicle_type")
    if "vehicle_type" in inputs and vehicle_type not in VEHICLE_TYPES:
        raise ValueError("vehicle_type must be aircraft or vessel.")
    grid, rules_applied = grid_for(map_id, vehicle_type, rules)
    start, goal = _point(inputs["start"]), _point(inputs["goal"])
    result = {
        "map_id": map_id,
        "rules_applied": rules_applied,
        "waypoints": [],
        "length_cells": None,
        "grid_cost_cells": None,
    }
    for name, point in (("start", start), ("goal", goal)):
        if not _inside(grid, point):
            return dict(result, status="invalid_endpoint", reason=f"{name}_out_of_bounds")
        if not _walkable(grid, point):
            return dict(result, status="invalid_endpoint", reason=f"{name}_blocked")
    route = _search(grid, start, goal)
    if route is None:
        return dict(result, status="no_path", reason="disconnected")
    path, cost = route
    length = round(cost, 6)
    return dict(
        result,
        status="ok",
        reason=None,
        waypoints=[{"row": row, "col": col} for row, col in path],
        length_cells=length,
        grid_cost_cells=length,
    )
