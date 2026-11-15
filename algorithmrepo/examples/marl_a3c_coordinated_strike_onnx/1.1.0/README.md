# MARL-A3C Coordinated Strike ONNX

单智能体策略核，张量接口与 PPO 包相同。输入 `obs[1,120]`，输出目标 logits、角色 logits 和 V(s)。

权重来自 A3C 多 worker 训练。本包 v1.1.0 声明内置推理管线 coordinated_strike_ma_v1，
本地 C++ SDK（v1.1.0+）可从精简态势 JSON 直接产出端到端结果；对拍用例见 golden_cases/e2e/。
