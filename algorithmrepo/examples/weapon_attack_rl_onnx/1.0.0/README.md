# Weapon Attack RL ONNX（武器攻击决策，PPO 强化学习）

平台武器攻击决策算法：对已分配的"平台-目标"对，由 PPO 策略网络选择
**武器型号、发射数量、攻击模式（齐射/连射/齐射+连射）**，再由确定性规则
展开为完整攻击事件卡（事件窗口、时间宽度、导弹通道）。

## 两种调用方式

### 方式一：本地 C++ SDK 内置管线（推荐，输入输出即业务语义）

SDK（v1.2.0 及以上）内置管线 `weapon_attack_rl_v1`，输入精简交战 JSON，
输出攻击事件信封，全程本地 CPU 推理，契约见 `input.schema.slim.json` /
`output.schema.slim.json`：

```json
{
  "assignments": [{"platform_id": "P1", "target_id": "T1"}],
  "targets":    [{"target_id": "T1", "speed_mps": 250.0,
                   "lon": 116.45, "lat": 39.93, "alt": 3000.0}],
  "platforms":  [{"platform_id": "P1", "lon": 116.40, "lat": 39.90, "alt": 0.0,
                   "speed_mps": 10.0, "heading_deg": 45.0,
                   "weapons": [{"weapon_model": "长矛", "inventory": 6}]}]
}
```

输出（每个分配对一张事件卡，见 `output.schema.slim.json`）：

| 字段 | 含义 |
|---|---|
| weapon_model / rounds | 选用的武器型号与发数 |
| mode / mode_name | 攻击模式（salvo=齐射 / ripple=连射 / salvo_ripple=齐射+连射） |
| t_start_s / t_end_s / width_s | 攻击事件窗口（首末发离管时刻）与时间宽度 |
| channels / launch_times_s | 每发弹的通道号与离管时刻 |
| expected_pk / score | 预期毁伤把握 / 决策评分 |
| assessment | 距离、接近速度、紧迫度、目标价值等评估中间量 |

### 方式二：obs 级适配路径

直接喂 10 维观测（`input.schema.json`），取 24 维动作 logits
（`output.schema.json`），观测构造与解码由调用方负责。

## 约束与说明

- CPU 推理；确定性解码（合法动作中取策略 logits 最大者），无随机采样。
- v1 逐"分配对"独立决策：一个平台对多个目标时，各目标独立出事件卡，
  平台内联合库存仲裁为后续版本能力。
- 导弹通道当前为虚拟通道号（按配置的同时发射通道数轮转分配）。
- 攻击事件窗口指"开始攻击到结束攻击"（首末发离管时刻），非命中窗口。
- `golden_cases/` 提供 obs 级 golden 用例（case_001），供集成自测。
