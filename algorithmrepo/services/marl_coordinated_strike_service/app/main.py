#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from a2a_algorithms_common.coordinated_strike import predict_marl_coordinated_strike
from a2a_algorithms_common.http_service import create_algorithm_app

ALGORITHM_ID = "marl_coordinated_strike_service"
VERSION = "1.0.0"
PORT = int(os.environ.get("PORT", "9050"))


app = create_algorithm_app(
    ALGORITHM_ID,
    VERSION,
    "planning",
    predict_marl_coordinated_strike,
    model_loaded_callable=lambda: True,
    extra_metadata={
        "algorithm_class": "M15",
        "algorithm_class_name": "reinforcement_learning",
        "implementations": ["marl_ppo", "marl_a3c", "marl_dqn"],
        "owner_scope": "algorithm_library",
        "local_pipeline": "coordinated_strike_ma_v1",
    },
)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT)
