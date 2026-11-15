# MARL Coordinated Strike Service

协同打击（时差齐射）MARL 决策服务：PPO / A3C / DQN 三套策略，`algo` 参数切换。

启动（仓库根目录，使用随包 Python 运行时）：

```text
runtime\python\python.exe services\marl_coordinated_strike_service\app\main.py
```

服务默认监听 `127.0.0.1:9050`，可用 `PORT` 覆盖。接口：`GET /health`、`GET /metadata`、
`POST /predict`（完整 AlgorithmRequest 信封）。

输入为精简态势契约（`situation` + 可选 `deterministic` / `call_and_response` / `algo`），
输出为 compact 结果（方案 / 呼应报文 / 应答 / 主打仲裁 / 奖励），与本地 C++ SDK 内置管线
`coordinated_strike_ma_v1` 同一契约；对拍基线见 ONNX 包 `golden_cases/e2e/`。

实现为 torch-free：策略核走 onnxruntime（`models/{ppo,a3c,dqn}.onnx`），观测构造、仲裁、
报文与时差规则在随服务打包的 `agent/` 纯逻辑运行时内，仅支持确定性解码。
