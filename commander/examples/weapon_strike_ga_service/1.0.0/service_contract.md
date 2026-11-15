# weapon_strike_ga_service 服务契约（v1.0.0）

## 端点

- `POST http://127.0.0.1:9052/predict`
- `GET  http://127.0.0.1:9052/health`
- `GET  http://127.0.0.1:9052/metadata`

## 请求（/predict）

```json
{
  "request_id": "可选",
  "trace_id": "可选",
  "inputs": {
    "target_id": "T-01",
    "weapons": [
      {"weapon_id": 101, "weapon_model": "A型",
        "hit_probability": 0.62, "tnt_kg": 180.0, "precision_m": 8.0,
        "min_range_m": 300, "max_range_m": 15000, "available_count": 6}
    ]
  },
  "params": {"salvo_ratio": 0.5, "seed": 4201}
}
```

- `weapons[]`：可用武器列表；字段见 input.schema.json
  （weapon_id 为无符号整数；available_count 为该型可用数量，逐型独立，
  未携带时按部署配置 default_available_count 兜底；非空 weapon_model 相同的记录
  在求解中合并库存）；
- `params`：任务级覆盖白名单（salvo_ratio / weights / seed），
  未知键忽略并在响应 ignored_params 回显。

## 响应

统一信封 `ok / request_id / trace_id / algorithm_id / version / outputs / usage`。
`outputs` 七项输出：weapon_count、mode/mode_name（1齐射/2连射/3混合）、
total_hit_probability（含甲方累乘口径对照列）、total_time_s、total_tnt_kg、
weapon_ids + selected_weapons + selection_summary、score（含 score_breakdown）；
另带 effective_params / overridden_params / ignored_params / warnings /
solver_stats。

## 评分

总分由命中收益、时间收益、线性发数惩罚和齐射集中惩罚组成：

`score = 0.50 × min(P, 0.99) / 0.99 + 0.25 / (1 + T / 1s) - 0.15 × n / 100 - 0.10 × K_peak / 100`

`P` 为多发命中概率合成值，`T` 为方案释放时间，`n` 为总发数。`K_peak` 按攻击模式和齐射占比计算：齐射取总发数，连射取 1，混合模式取齐射段发数；不模拟通道占用。四项权重可在部署配置中调整，请求 `weights` 支持 `hit_prob`、`time`、`resource`、`concentration` 四个键。时间、发数和集中度参考值分别为 1 秒、100 发和 100 发。

## 参数配置

三层：内置默认 < config.default.json（部署级）< 请求 params（任务级），
详见《甲方部署与调用说明.md》与算法提案第五节。
