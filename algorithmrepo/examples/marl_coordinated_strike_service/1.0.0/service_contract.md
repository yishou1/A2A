# Service Contract — marl_coordinated_strike_service

- Endpoint: http://127.0.0.1:9050/predict (POST, 完整 AlgorithmRequest 信封)
- Health: http://127.0.0.1:9050/health
- Metadata: http://127.0.0.1:9050/metadata
- 启动: `runtime\python\python.exe services\marl_coordinated_strike_service\app\main.py`（PORT 可覆盖）
- 输入: 精简态势契约（见 input.schema.json）；`algo` ∈ ppo | a3c | dqn，默认 ppo
- 输出: compact 结果（见 output.schema.json），与本地 C++ SDK 管线
  `coordinated_strike_ma_v1` 同一契约
- 边界: 仅确定性解码（`deterministic=false` 明确报错）；单次请求内完成全部
  仲裁/报文/时序计算，无跨请求状态
