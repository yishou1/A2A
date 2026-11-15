# weapon_attack_rl_service

武器攻击决策在线服务：精简交战 JSON 进、攻击事件卡出。
torch-free（onnxruntime 策略核 + wa/ 纯逻辑运行时），与 C++ SDK 管线
weapon_attack_rl_v1 契约同构。

- 启动：由系统部署配置自动拉起（端口 9051），或手动
  `python app/main.py`（可用环境变量 PORT 覆盖）
- 契约：见 examples/weapon_attack_rl_service/1.0.0/service_contract.md
- 运行时来源：wa/ 下模块与 weapon_attack_rl 训练仓逐字同源，
  改训练仓逻辑后重跑 bootstrap 脚本同步
