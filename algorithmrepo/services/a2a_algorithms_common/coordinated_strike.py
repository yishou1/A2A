"""协同打击 MARL 服务推理入口（torch-free：onnxruntime + numpy + 纯逻辑环境）。

输入为精简态势契约（与本地 C++ SDK 管线同一份 slim 契约）：
    {"situation": {...}, "deterministic": true, "call_and_response": true, "algo": "ppo"}
输出为 compact_result（与服务端 Python runtime / 本地 C++ 管线同构）。

策略核经 ONNX Runtime 推理；观测构造 / 主打仲裁 / 呼应协议 / 时差规则 / 奖励
复用随服务打包的 agent/ 运行时（Python 规格实现）。确定性解码的行为由
agent/inference 仓库 golden_cases/e2e 锁定。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

import numpy as np

_SERVICE_ROOT = Path(__file__).resolve().parents[1] / "marl_coordinated_strike_service"
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from agent.inference.coordinated_strike_io import (  # noqa: E402
    compact_result,
    expand_slim_request,
)
from agent.inference.models.coordinated_strike_runtime import run_coordinated_strike  # noqa: E402
from agent.training.coordinated_strike_env import situation_from_dict  # noqa: E402

ALGORITHM_NAMES = {
    "ppo": "MARL-PPO-Coordinated-Strike",
    "a3c": "MARL-A3C-Coordinated-Strike",
    "dqn": "MARL-DQN-Coordinated-Strike",
}
ROLE_NAMES = ("idle", "primary", "support")
_MODELS_DIR = _SERVICE_ROOT / "models"
_SESSIONS: dict[str, Any] = {}
_SESSION_LOCK = threading.Lock()


def _softmax32(values: np.ndarray) -> np.ndarray:
    """float32 softmax（减最大值），与 torch softmax / C++ 管线同算法。"""
    x = np.asarray(values, dtype=np.float32)
    exp = np.exp(x - x.max())
    return (exp / exp.sum()).astype(np.float32)


class OnnxStrikePolicy:
    """StrikePolicy 协议的 ONNX 实现（仅确定性解码；采样依赖 torch RNG，不支持）。"""

    def __init__(self, variant: str) -> None:
        import onnxruntime as ort

        path = _MODELS_DIR / f"{variant}.onnx"
        if not path.exists():
            raise FileNotFoundError(f"policy model missing: {path}")
        self._session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        self._variant = variant
        self._dqn = variant == "dqn"

    def act_detail(self, obs: np.ndarray, *, deterministic: bool = True) -> dict[str, Any]:
        if not deterministic:
            raise ValueError("stochastic decode is not supported by the ONNX policy adapter")
        outputs = self._session.run(None, {"obs": obs.reshape(1, -1).astype(np.float32)})
        if self._dqn:
            target_raw = np.asarray(outputs[0][0], dtype=np.float32)
            role_raw = np.asarray(outputs[1][0], dtype=np.float32)
            value = 0.5 * (float(target_raw.max()) + float(role_raw.max()))
            value_label = "Qmax"
        else:
            target_raw = np.asarray(outputs[0][0], dtype=np.float32)
            role_raw = np.asarray(outputs[1][0], dtype=np.float32)
            value = float(np.asarray(outputs[2][0], dtype=np.float32).reshape(-1)[0])
            value_label = "V(s)"
        target_probs = _softmax32(target_raw)
        role_probs = _softmax32(role_raw)
        target_action = int(target_probs.argmax())
        role_action = int(role_probs.argmax())
        log_prob = float(np.log(np.float32(target_probs[target_action]) + 1e-8)
                         + np.log(np.float32(role_probs[role_action]) + 1e-8))
        entropy = float(
            -(target_probs * np.log(target_probs + 1e-8)).sum()
            - (role_probs * np.log(role_probs + 1e-8)).sum()
        )
        return {
            "target_action": target_action,
            "role_action": role_action,
            "value": value,
            "log_prob_scalar": log_prob,
            "target_probs": [float(p) for p in target_probs],
            "role_probs": [float(p) for p in role_probs],
            "role_name": ROLE_NAMES[role_action] if 0 <= role_action < 3 else "idle",
            "entropy": entropy,
            "value_label": value_label,
        }


def _get_policy(variant: str) -> OnnxStrikePolicy:
    with _SESSION_LOCK:
        policy = _SESSIONS.get(variant)
        if policy is None:
            policy = OnnxStrikePolicy(variant)
            _SESSIONS[variant] = policy
        return policy


def predict_marl_coordinated_strike(inputs: dict, params: dict) -> dict:
    if not isinstance(inputs, dict) or not isinstance(inputs.get("situation"), dict):
        raise ValueError("inputs.situation is required")
    request = {
        "algo": inputs.get("algo") or params.get("algo") or "ppo",
        "deterministic": inputs.get("deterministic",
                                    params.get("deterministic", True)),
        "call_and_response": inputs.get("call_and_response",
                                        params.get("call_and_response", True)),
        "situation": inputs.get("situation"),
    }
    if not bool(request["deterministic"]):
        raise ValueError("stochastic decode is not supported; deterministic=true only")
    variant = str(request["algo"])
    if variant not in ALGORITHM_NAMES:
        raise ValueError(f"unknown algo '{variant}' (expected ppo | a3c | dqn)")
    expanded = expand_slim_request(request)
    situation = situation_from_dict(expanded["situation"])
    result = run_coordinated_strike(
        _get_policy(variant),
        situation,
        algorithm=ALGORITHM_NAMES[variant],
        deterministic=True,
        call_and_response=bool(request["call_and_response"]),
    )
    return compact_result(result)
