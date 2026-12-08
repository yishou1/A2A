#!/usr/bin/env python3
"""生成 marl_coordinated_strike_service 的算法包（examples/marl_coordinated_strike_service/1.0.0）。

golden case 从 Joint Strike e2e golden（Python runtime 真值）派生：
  case_001 demo_showcase__ppo       主路径
  case_002 val_01_baseline_volley__dqn  时差齐射基线（DQN）
  case_003 edge_all_unfit__a3c      全员不可用 → 无人主打分支（A3C）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = Path(r"D:\a2a\Joint Strike")
E2E = JS / "data" / "output" / "parity" / "e2e_golden"
OUT = ROOT / "examples" / "marl_coordinated_strike_service" / "1.0.0"

ALGORITHM_ID = "marl_coordinated_strike_service"
VERSION = "1.0.0"
PORT = 9050

CASES = [
    ("case_001", "demo_showcase__ppo", "coord-demo-001", "trace-coord-demo"),
    ("case_002", "val_01_baseline_volley__dqn", "coord-val-002", "trace-coord-val"),
    ("case_003", "edge_all_unfit__a3c", "coord-edge-003", "trace-coord-edge"),
]

CARD = f"""algorithm_id: {ALGORITHM_ID}
version: {VERSION}
display_name: MARL Coordinated Strike Service
backend_type: python_http_service
status: validated

task_family: planning
modalities:
  input:
    - structured_json
  output:
    - structured_json

capabilities:
  - coordinated_strike
  - marl_ppo
  - marl_a3c
  - marl_dqn
  - timing_sync_volley

agent_card:
  summary: >
    End-to-end coordinated-strike planning (primary arbitration, COORD_CALL /
    COORD_RESPOND, timing-sync volley, rewards) from a slim situation, with
    PPO / A3C / DQN policies switchable via the algo field.
  when_to_use:
    - A strike situation needs target assignment, a single primary, supports,
      and delay-to-sync-fire decisions in one call.
  when_not_to_use:
    - Stochastic (sampling) decode is required; deterministic decode only.
    - Single-agent policy scores without coordination are enough; prefer the
      marl_*_coordinated_strike_onnx packages.
  input_description: >
    Slim situation with targets (1-6) and strike assets (1-10); optional
    deterministic / call_and_response flags and algo in ppo | a3c | dqn.
  output_description: >
    Compact result: strike plan, COORD_CALL with responses, primary arbitration
    scores, marl intents, and per-agent rewards.

machine_spec:
  input_schema_ref: input.schema.json
  output_schema_ref: output.schema.json
  runtime:
    backend_type: python_http_service
    endpoint: http://127.0.0.1:{PORT}/predict
    health_endpoint: http://127.0.0.1:{PORT}/health
    metadata_endpoint: http://127.0.0.1:{PORT}/metadata
    timeout_ms: 15000

constraints:
  max_input_chars: 2000000
  max_request_bytes: 4194304
  batch_supported: false
  streaming_supported: false

performance:
  latency_ms_p50: 40
  latency_ms_p95: 200
  primary_metric: golden_case_correctness
  primary_score: 1.0
  time_complexity: O(n_agents x n_targets)
  space_complexity: O(n_agents)
  complexity_variable: up to 10 strike assets and 6 targets per call
  performance_notes: >
    Policy core runs through ONNX Runtime; observation building, arbitration,
    call-and-response, and timing rules are pure Python runtime logic shared
    with the local C++ SDK pipeline contract.

resource_requirements:
  min_cpu_cores: 1
  recommended_cpu_cores: 2
  min_memory_mb: 512
  recommended_memory_mb: 1024
  min_gpu_count: 0
  gpu_type: none
  min_vram_mb: 0
  recommended_vram_mb: 0
  min_bandwidth_mbps: 1
  recommended_bandwidth_mbps: 5
  bandwidth_basis: "structured control payload baseline"
  disk_mb: 64

model_profile:
  parameter_count: 41611
  parameter_count_text: 41611 parameters (largest policy head, PPO/A3C)
  flops: 0
  flops_text: shared encoder + dual discrete heads per policy core
  flops_input_shape: [1, 120]
  model_size_mb: 1
  precision: fp32

safety:
  risk_level: medium
  requires_human_review: true
"""

INPUT_SCHEMA = {
    "title": "MARL Coordinated Strike Service Input",
    "type": "object",
    "required": ["situation"],
    "properties": {
        "situation": {
            "type": "object",
            "required": ["targets", "strike_assets"],
            "properties": {
                "phase": {"type": "string", "enum": ["recon", "contact", "bda", "jammed"]},
                "jamming_level": {"type": "number", "minimum": 0, "maximum": 1},
                "base_lat": {"type": "number"},
                "base_lon": {"type": "number"},
                "targets": {
                    "type": "array", "minItems": 1, "maxItems": 6,
                    "items": {
                        "type": "object",
                        "required": ["target_id", "threat_score", "lat", "lon"],
                        "properties": {
                            "target_id": {"type": "string"},
                            "threat_score": {"type": "number", "minimum": 0, "maximum": 1},
                            "damage_score": {"type": "number", "minimum": 0, "maximum": 1},
                            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                            "lat": {"type": "number"},
                            "lon": {"type": "number"},
                            "class_name": {"type": "string"},
                            "needs_reattack": {"type": "boolean"},
                        },
                        "additionalProperties": False,
                    },
                },
                "strike_assets": {
                    "type": "array", "minItems": 1, "maxItems": 10,
                    "items": {
                        "type": "object",
                        "required": ["asset_id", "strike_time"],
                        "properties": {
                            "asset_id": {"type": "string"},
                            "asset_type": {"type": "string",
                                           "enum": ["missile", "artillery", "mlrs", "atgm"]},
                            "strike_time": {"type": "number", "minimum": 0},
                            "available": {"type": "boolean"},
                            "remaining_ammo": {"type": "number", "minimum": 0, "maximum": 1},
                            "lat": {"type": "number"},
                            "lon": {"type": "number"},
                        },
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        },
        "deterministic": {"type": "boolean", "default": True},
        "call_and_response": {"type": "boolean", "default": True},
        "algo": {"type": "string", "enum": ["ppo", "a3c", "dqn"]},
    },
    "additionalProperties": False,
}

OUTPUT_SCHEMA = {
    "title": "MARL Coordinated Strike Service Output",
    "type": "object",
    "required": ["algorithm", "protocol", "plan", "call", "responses", "marl_intents",
                 "primary_arbitration", "rewards", "info", "done"],
    "properties": {
        "algorithm": {"type": "string"},
        "protocol": {"type": "string", "enum": ["call_and_response", "implicit"]},
        "plan": {"type": ["object", "null"]},
        "call": {"type": ["object", "null"]},
        "responses": {"type": "array"},
        "marl_intents": {"type": "array"},
        "primary_arbitration": {"type": ["object", "null"]},
        "rewards": {"type": "array", "items": {"type": "number"}},
        "info": {"type": "object"},
        "done": {"type": "boolean"},
    },
    "additionalProperties": False,
}

SERVICE_CONTRACT = f"""# Service Contract — {ALGORITHM_ID}

- Endpoint: http://127.0.0.1:{PORT}/predict (POST, 完整 AlgorithmRequest 信封)
- Health: http://127.0.0.1:{PORT}/health
- Metadata: http://127.0.0.1:{PORT}/metadata
- 启动: `runtime\\python\\python.exe services\\marl_coordinated_strike_service\\app\\main.py`（PORT 可覆盖）
- 输入: 精简态势契约（见 input.schema.json）；`algo` ∈ ppo | a3c | dqn，默认 ppo
- 输出: compact 结果（见 output.schema.json），与本地 C++ SDK 管线
  `coordinated_strike_ma_v1` 同一契约
- 边界: 仅确定性解码（`deterministic=false` 明确报错）；单次请求内完成全部
  仲裁/报文/时序计算，无跨请求状态
"""


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    (OUT / "golden_cases").mkdir(parents=True, exist_ok=True)
    (OUT / "algorithm_card.yaml").write_text(CARD, encoding="utf-8")
    write_json(OUT / "input.schema.json", INPUT_SCHEMA)
    write_json(OUT / "output.schema.json", OUTPUT_SCHEMA)
    (OUT / "service_contract.md").write_text(SERVICE_CONTRACT, encoding="utf-8")

    for case_id, source, request_id, trace_id in CASES:
        case_dir = E2E / source
        slim_input = json.loads((case_dir / "input.json").read_text(encoding="utf-8"))
        expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
        # 服务为三算法共用入口，请求必须显式携带 algo（e2e 输入是单算法包契约，不带该字段）
        slim_input["algo"] = source.rsplit("__", 1)[1]
        request = {
            "request_id": request_id,
            "trace_id": trace_id,
            "algorithm_id": ALGORITHM_ID,
            "version": VERSION,
            "backend_type": "python_http_service",
            "inputs": slim_input,
            "params": {},
        }
        response = {
            "ok": True,
            "request_id": request_id,
            "trace_id": trace_id,
            "algorithm_id": ALGORITHM_ID,
            "version": VERSION,
            "outputs": expected["outputs"],
            "usage": {"latency_ms": 0},
            "error": None,
        }
        write_json(OUT / "golden_cases" / f"{case_id}_request.json", request)
        write_json(OUT / "golden_cases" / f"{case_id}_response.json", response)
    print(f"[ok] {ALGORITHM_ID} package -> {OUT} (3 golden cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
