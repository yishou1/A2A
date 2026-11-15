# 攻击方案生成服务

服务保留 `weapon_strike_ga_service` / `1.0.0`，默认端口 9052。外部调用与演示统一使用算法库 `POST http://127.0.0.1:8088/run`，由算法库转发至本服务。

Python 仅负责 HTTP 和 JSON 适配。实际求解调用随包提供的 `native/weapon_strike_native.exe`，由当前正式 `native` 源码以 VS2017、C++14、/MT 和 Win7 子系统 6.01 编译。包含结构化条件网络引导遗传搜索、类型资源惩罚、同型号聚合和原记录结果映射。没有调用旧 Python 求解器；程序缺失、校验失败或超时会明确返回失败。

输入 `inputs.weapons` 保持兼容。每条记录默认一发；旧 `available_count` 仍支持显式库存。`weapon_type` 为整数 0～4；0 为未指定类型的兼容值，不从旧字符串 `type` 推断。服务返回原结果卡，额外的 `solver_implementation` 用于核对执行版本。配置文件和任务权重保持原有覆盖层级。

目标电脑不需要编译器。`native/build-info.json` 保存程序及每个核心文件摘要；随包源码供复核。Win7 真机运行仍需目标机验收。新评分下的近似最优率尚未重新评测，不沿用历史最优率结论。
