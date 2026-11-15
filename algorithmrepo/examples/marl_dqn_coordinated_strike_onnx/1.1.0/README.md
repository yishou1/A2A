# MARL-DQN Coordinated Strike ONNX

单智能体 Q 网络。输入 `obs[1,120]`，输出 `target_q[1,7]` 和 `role_q[1,3]`。

动作取 argmax。角色顺序 idle / primary / support。演示里的概率条是对 Q 做 softmax，不在本图内。
本包 v1.1.0 声明内置推理管线 coordinated_strike_ma_v1，本地 C++ SDK（v1.1.0+）可从精简态势
JSON 直接产出端到端结果；对拍用例见 golden_cases/e2e/。
