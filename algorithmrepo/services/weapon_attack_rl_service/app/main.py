#!/usr/bin/env python3
"""武器攻击决策在线服务（torch-free：onnxruntime + 纯逻辑运行时）。

契约与 C++ SDK 内置管线 weapon_attack_rl_v1 完全同构：
  输入  精简交战 JSON（assignments / targets / platforms）
  输出  attack_event_v1 信封（attack_events 攻击事件数组）
业务数字全部来自 models/model.metadata.json 的 weapon_attack_config（包驱动）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent            # .../weapon_attack_rl_service/app
SVC = HERE.parent                                 # .../services/weapon_attack_rl_service
sys.path.insert(0, str(SVC / "wa"))               # 纯逻辑运行时（平铺模块）

import numpy as np
import onnxruntime as ort

import config
import envelope
from data_types import (PlatformMotion, PlatformResource, Scenario,
                        TargetAssignment, TargetInfo, WeaponLoad)

ALGORITHM_ID = "weapon_attack_rl_service"
VERSION = "1.0.0"
PORT = int(os.environ.get("PORT", "9051"))

_METADATA = json.loads((SVC / "models" / "model.metadata.json").read_text(encoding="utf-8"))
_CFG = _METADATA["weapon_attack_config"]


def _apply_config():
    """把包元数据里的业务数字写进 config 模块——包驱动配置，代码不写死。

    （judge/obs/expander/envelope 都在运行时读 config.X 属性，
    启动期赋值即可全链路生效，与 C++ 管线读元数据是同一策略。）"""
    config.WEAPON_SINGLE_PK = dict(_CFG["single_pk"])
    config.DEFAULT_SINGLE_PK = _CFG["single_pk_default"]
    config.RIPPLE_INTERVAL_S = _CFG["ripple_interval_s"]
    config.WAVE_INTERVAL_S = _CFG["wave_interval_s"]
    config.SIMUL_CHANNELS = _CFG["simul_channels"]
    config.COMMAND_DELAY_S = _CFG["command_delay_s"]
    config.ASSUME_TARGET_APPROACHING = _CFG["assume_target_approaching"]
    config.W_SPEED = _CFG["value_weights"]["speed"]
    config.W_DIST = _CFG["value_weights"]["dist"]
    config.W_CLOSING = _CFG["value_weights"]["closing"]
    config.SPEED_REF = _CFG["speed_ref_mps"]
    config.DIST_REF = _CFG["dist_ref_m"]
    config.URGENCY_REF = _CFG["urgency_ref_s"]
    config.INVENTORY_REF = _CFG["inventory_ref"]
    config.MAX_WEAPON_MODELS = _CFG["max_weapon_models"]
    config.QUANTITY_TIERS = list(_CFG["quantity_tiers"])
    config.REWARD_VALUE_GAIN = _CFG["reward"]["value_gain"]
    config.REWARD_AMMO_COST = _CFG["reward"]["ammo_cost"]
    config.REWARD_MODE_BONUS = _CFG["reward"]["mode_bonus"]
    config.URGENCY_TIGHT_S = _CFG["doctrine"]["urgency_tight_s"]
    config.URGENCY_RELAXED_S = _CFG["doctrine"]["urgency_relaxed_s"]
    config.REWARD_ILLEGAL_PENALTY = 1.0


_apply_config()

_SESSION = ort.InferenceSession(str(SVC / "models" / "weapon_attack.onnx"),
                                providers=["CPUExecutionProvider"])


def _logits_provider(obs, mask):
    """策略核：obs[10] -> logits[24]（屏蔽前原始输出，CPU 推理）"""
    blob = np.ascontiguousarray(obs, dtype=np.float32).reshape(1, -1)
    return _SESSION.run(["logits"], {"obs": blob})[0][0]


def _parse_slim(inputs):
    """精简交战 JSON -> Scenario（内部数据结构）"""
    try:
        platforms = {}
        for p in inputs["platforms"]:
            platforms[p["platform_id"]] = PlatformMotion(
                platform_id=p["platform_id"], lon=p["lon"], lat=p["lat"],
                alt=p["alt"], speed_mps=p["speed_mps"], heading_deg=p["heading_deg"])
        resources = {}
        for p in inputs["platforms"]:
            resources[p["platform_id"]] = PlatformResource(
                platform_id=p["platform_id"],
                weapons=[WeaponLoad(weapon_model=w["weapon_model"],
                                    inventory=int(w["inventory"]))
                         for w in p["weapons"]])
        targets = {}
        for t in inputs["targets"]:
            targets[t["target_id"]] = TargetInfo(
                target_id=t["target_id"], speed_mps=t["speed_mps"],
                lon=t["lon"], lat=t["lat"], alt=t["alt"])
        assignments = [TargetAssignment(platform_id=a["platform_id"],
                                        target_id=a["target_id"])
                       for a in inputs["assignments"]]
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid slim engagement input: missing field %s" % exc) from exc
    return Scenario(assignments=assignments, targets=targets,
                    platforms_motion=platforms, platforms_resource=resources)


def predict_weapon_attack(inputs, params):
    """业务入口：精简交战 JSON -> 攻击事件信封（attack_event_v1）"""
    if not isinstance(inputs, dict):
        raise ValueError("inputs must be a JSON object")
    scenario = _parse_slim(inputs)
    out = envelope.plan_envelope(scenario, _logits_provider)
    return {"algorithm": "Weapon-Attack-RL", "policy_variant": "ppo", **out}


from a2a_algorithms_common.http_service import create_algorithm_app  # noqa: E402

app = create_algorithm_app(
    ALGORITHM_ID,
    VERSION,
    "planning",
    predict_weapon_attack,
    model_loaded_callable=lambda: True,
    extra_metadata={
        "algorithm_class": "reinforcement_learning",
        "implementations": ["ppo"],
        "owner_scope": "algorithm_library",
        "local_pipeline": "weapon_attack_rl_v1",
    },
)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT)
