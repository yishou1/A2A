"""使用本机实际算法目录和真实模型验证研判规划调用，不执行后续攻击流程。""" # 说明检查范围。
import json # 输出规划结果摘要。
import os # 使用与系统服务一致的离线环境。
from pathlib import Path # 定位本部署目录。
import platform # 保存实际验收主机信息。
import sys # 将应用源码加入导入路径。
import time # 记录完整规划调用耗时。
import launcher # 复用系统部署的实际模型与服务配置。

ROOT = Path(__file__).resolve().parents[1] # tools 的父目录为系统根目录。

def main(): # 可在系统启动后单独运行本检查。
    environment = launcher.environment(launcher.config()) # 采用本部署真实的等待预算和模型地址。
    os.environ.clear() # 清除开发机代理和模型设置对检查的干扰。
    os.environ.update(environment) # 与业务服务使用相同的离线参数。
    sys.path.insert(0, str(ROOT / 'app/commander')) # 导入实际研判规划实现。
    from agent.models.schemas import SensorBatch # 使用真实规划输入类型。
    from agent.algorithm_library.planner_runtime import plan_algorithms # 调用业务中的同一个规划入口。
    began = time.monotonic() # 从业务规划开始计时。
    batch = SensorBatch(mission_id='win7-tia-planning-check', frames=[], context={'command': 'process_intelligence', 'subscriber_agents': ['commander']}) # 使用轻量测试上下文，模型仍自行选择真实活跃算法。
    plan = plan_algorithms(batch, config={'tool_llm': {'enable': True}}) # 读取实际算法库并请求真实本机模型，不启用固定规划降级。
    report = {'host': platform.platform(), 'scope': 'Business TIA planner against active local algorithm library and real local model', 'ok': plan.mode == 'llm' and not plan.fallback_reason, 'seconds': round(time.monotonic() - began, 2), 'mode': plan.mode, 'algorithm_ids': [call.algorithm_id for call in plan.algorithm_calls], 'catalog_source': plan.catalog_source, 'llm_call': plan.llm_call} # 保存模型证据及校验后的算法标识。
    destination = ROOT / 'data/validation/tia-planning-machine-check.json' # 组件结果与整机验收报告分别保存。
    destination.parent.mkdir(parents=True, exist_ok=True) # 支持首次执行独立检查。
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8') # 保存可复核的实际结果。
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True) # 在控制台显示规划耗时和结果。
    return 0 if report['ok'] else 1 # 失败时返回非零，不能把固定结果当作模型成功。

if __name__ == '__main__': # 仅在直接运行时请求规划。
    raise SystemExit(main()) # 将实际检查结果传回调用方。
