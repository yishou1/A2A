"""Opt-in loopback service and preview for the fictional grid algorithm."""

from __future__ import annotations

import json
import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import FileResponse, JSONResponse

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from a2a_algorithms_common.http_service import create_algorithm_app
from civil_grid_route_preview.planner import (
    MAPS,
    RuleConfigurationError,
    Rules,
    grid_for,
    load_rules,
    plan_route,
)

ALGORITHM_ID = "civil_grid_route_preview"
VERSION = "1.0.0"
PORT = int(os.environ.get("CIVIL_GRID_PREVIEW_PORT", "9079"))
GATEWAY_PORT = int(os.environ.get("CIVIL_GRID_ALGOLIB_PORT", "18088"))
GATEWAY = build_opener(ProxyHandler({}))


@lru_cache(maxsize=1)
def _rules_for_path(path: str) -> Rules:
    return load_rules(Path(path)) if path else {}


def _configured_rules() -> Rules:
    return _rules_for_path(os.environ.get("CIVIL_GRID_RULES_PATH", ""))


def _predict_route(inputs: dict, params: dict) -> dict:
    return plan_route(inputs, params, rules=_configured_rules())


app = create_algorithm_app(
    ALGORITHM_ID,
    VERSION,
    "route_preview",
    _predict_route,
    model_loaded_callable=lambda: True,
    input_schema_path=str(ROOT / "examples" / ALGORITHM_ID / VERSION / "input.schema.json"),
    extra_metadata={"inference_mode": "deterministic"},
)


@app.get("/preview", include_in_schema=False)
def preview():
    return FileResponse(Path(__file__).with_name("preview.html"))


@app.get("/preview/maps", include_in_schema=False)
def preview_maps(vehicle_type: Literal["aircraft", "vessel"] | None = None):
    try:
        rules = _configured_rules()
    except RuleConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {map_id: grid_for(map_id, vehicle_type, rules)[0] for map_id in MAPS}


@app.post("/preview/run", include_in_schema=False)
def preview_run(inputs: dict):
    request_id = uuid4().hex
    payload = {
        "algorithm_id": ALGORITHM_ID,
        "version": VERSION,
        "backend_type": "python_http_service",
        "request_id": request_id,
        "trace_id": request_id,
        "inputs": inputs,
    }
    request = Request(
        f"http://127.0.0.1:{GATEWAY_PORT}/run",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with GATEWAY.open(request, timeout=5) as response:
            return JSONResponse(json.load(response), status_code=response.status)
    except HTTPError as exc:
        with exc:
            try:
                return JSONResponse(json.load(exc), status_code=exc.code)
            except (ValueError, UnicodeError):
                return JSONResponse({"ok": False, "error": "算法库返回了无法读取的错误。"}, status_code=502)
    except (URLError, TimeoutError, ValueError):
        return JSONResponse({"ok": False, "error": "无法读取本机算法库。请检查演示服务和注册状态。"}, status_code=502)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT)
