# MARL-PPO Coordinated Strike ONNX

单智能体策略核。输入 `obs[1,120]`，输出目标 logits、角色 logits 和 V(s)。

- target_logits：7 维，argmax 后 0=不分配，1 起对应 targets 槽位
- role_logits：3 维，顺序 idle / primary / support
- 本包 v1.1.0 声明内置推理管线 coordinated_strike_ma_v1：本地 C++ SDK（v1.1.0+）
  从精简态势 JSON 直接产出端到端结果（观测构造 / 主打仲裁 / 呼应报文 / 时差齐射 / 奖励），
  与 Python runtime 的对拍用例见 golden_cases/e2e/；obs 级适配路径保持兼容
