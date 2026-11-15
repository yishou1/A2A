# weapon_attack_rl_service 服务契约（v1.0.0）

## 端点

- `POST http://127.0.0.1:9051/predict`
- `GET  http://127.0.0.1:9051/health`
- `GET  http://127.0.0.1:9051/metadata`

## 请求（/predict）

```json
{
  "request_id": "可选",
  "trace_id": "可选",
  "algorithm_id": "weapon_attack_rl_service",
  "version": "1.0.0",
  "inputs": {
    "assignments": [{"platform_id": "P1", "target_id": "T1"}],
    "targets": [{"target_id": "T1", "speed_mps": 250.0,
                  "lon": 116.45, "lat": 39.93, "alt": 3000.0}],
    "platforms": [{"platform_id": "P1", "lon": 116.40, "lat": 39.90, "alt": 0.0,
                    "speed_mps": 10.0, "heading_deg": 45.0,
                    "weapons": [{"weapon_model": "长矛", "inventory": 6}]}]
  },
  "params": {}
}
```

字段定义见 `input.schema.json`；三类条目均不允许额外字段。

## 响应

统一信封 `ok / request_id / trace_id / algorithm_id / version / outputs / usage`。
`outputs` 含 `algorithm`、`policy_variant` 与 `attack_events` 数组，
每张事件卡字段：`weapon_model / rounds`（型号与数量）、`mode / mode_name`
（齐射/连射/齐射+连射）、`t_start_s / t_end_s / width_s`（事件窗口与时宽）、
`channels / launch_times_s`（通道与各发时刻）、`expected_pk / score`
（预期毁伤与评分）、`assessment`（距离/接近速度/紧迫度/价值）。

## 契约对齐

本服务与 C++ SDK 内置管线 `weapon_attack_rl_v1`（SDK v1.2.0+）业务契约同构：
同一份输入在两条链路产出一致的攻击事件卡（数值容差内）。
业务数字（效能表/间隔/通道数/权重）来自模型包元数据 `weapon_attack_config`。
