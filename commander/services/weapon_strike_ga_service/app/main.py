"""攻击方案在线服务：Python HTTP 接入，正式 C++ 核心求解。"""  # 保留算法库统一协议。
import os  # 读取部署参数。
import sys  # 配置服务模块路径。
from pathlib import Path  # 支持任意部署目录。
SERVICE = Path(__file__).resolve().parents[1]  # 定位当前算法服务。
sys.path.insert(0, str(SERVICE))  # 加载随服务部署的桥接模块。
import native_bridge  # 只调用最新原生核心，不使用旧 Python 求解器。
from strike import config  # 保留原配置加载规则。
from a2a_algorithms_common.http_service import create_algorithm_app  # 保留统一健康检查、元数据和响应信封。
CFG, WARNINGS = config.load_config(os.environ.get('WEAPON_STRIKE_CONFIG', str(SERVICE / 'config.default.json')))  # 内置默认与部署配置继续生效。
def predict_weapon_strike(inputs, params):  # 原服务调用签名保持不变。
    return native_bridge.solve(inputs, params, CFG, WARNINGS)  # 真正执行本次输入对应的原生搜索。
app = create_algorithm_app('weapon_strike_ga_service', '1.0.0', 'planning', predict_weapon_strike, model_loaded_callable=native_bridge.available, extra_metadata={'algorithm_class': 'reinforcement_learning', 'implementations': ['structured_conditional_network', 'genetic_algorithm', 'native_cpp14'], 'owner_scope': 'algorithm_library', 'native_build': native_bridge.BUILD})  # 原注册编号和版本保留；补充可核查实现来源。
if __name__ == '__main__':  # 保持可由现有启动器独立启动。
    import uvicorn  # 使用随部署包提供的 HTTP 服务运行时。
    uvicorn.run(app, host='127.0.0.1', port=int(os.environ.get('PORT', '9052')))  # 原端口无需修改调用系统。
