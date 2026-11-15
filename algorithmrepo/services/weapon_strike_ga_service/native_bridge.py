"""Python HTTP 服务与正式 C++14 求解器之间的 JSON 适配层。"""  # 算法计算全部交给同源原生核心。
import copy  # 为每次请求复制配置，避免请求间相互污染。
import hashlib  # 将实际执行文件摘要加入可核对的结果来源。
import json  # 使用标准 JSON 协议连接两种语言。
import subprocess  # 运行随包交付的独立原生程序。
import tempfile  # 为并发请求创建互不共享的工作目录。
from pathlib import Path  # 正确处理包含中文的部署路径。
SERVICE = Path(__file__).resolve().parent  # 当前算法服务目录。
EXECUTABLE = SERVICE / 'native' / 'weapon_strike_native.exe'  # 已编译程序不要求目标机安装 C++ 环境。
BUILD = json.loads((SERVICE / 'native' / 'build-info.json').read_text(encoding='utf-8'))  # 记录编译工具和实际源码版本。
EXECUTABLE_HASH = hashlib.sha256(EXECUTABLE.read_bytes()).hexdigest() if EXECUTABLE.is_file() else ''  # 启动时核对实际可执行文件。
def available():  # 健康检查必须反映求解器实际可用状态。
    return EXECUTABLE.is_file() and EXECUTABLE_HASH == BUILD['executable_sha256']  # 缺少或替换程序时不报告就绪。
def solve(inputs, params, config, config_warnings):  # 保持原服务的输入和参数形态。
    if not available():  # 丢失二进制文件不得静默切换到旧算法。
        raise RuntimeError('原生求解器缺失或摘要不匹配，请重新部署完整算法服务')  # 将部署错误返回给调用方。
    if not isinstance(inputs, dict) or not isinstance(params, dict):  # 请求必须使用标准对象结构。
        raise ValueError('inputs 和 params 必须是 JSON 对象')  # 拒绝不明确的参数类型。
    effective = copy.deepcopy(config)  # 部署参数与每次请求隔离。
    weights = dict(effective['scoring']['weights'])  # 读取四项部署默认权重。
    overridden, ignored = {}, {}  # 维持历史服务参数回显。
    for key, value in params.items():  # 只允许原接口已约定的覆盖参数。
        if key in ('seed', 'salvo_ratio'):  # 数值合法性由正式 C++ 解析器统一判断。
            overridden[key] = value  # 不通过 int 或 float 转换掩盖非法类型。
        elif key == 'weights':  # 允许部分权重覆盖，其他权重保持部署默认。
            if not isinstance(value, dict) or set(value) - set(weights):  # 避免权重名称拼错却悄悄失效。
                raise ValueError('weights 仅支持 hit_prob、time、resource、concentration')  # 返回可定位的中文原因。
            weights.update(value)  # 原样交给原生解析器校验。
            overridden[key] = dict(weights)  # 记录本次实际参与求解的全部权重。
        else:  # 未知参数按原接口约定忽略并回显。
            ignored[key] = value  # 不将未知键用于算法决策。
    task = {'weights': weights, 'salvo_ratio': params.get('salvo_ratio', effective['mode']['salvo_ratio'])}  # 组合部署默认和本次明确覆盖。
    seed = params.get('seed', effective['solver'].get('seed'))  # 省略种子沿用部署设置。
    if seed is not None:  # 未设置种子时让正式核心生成随机种子。
        task['seed'] = seed  # 固定种子的结果可跨接口复核。
    if effective.get('ripple_order') == 'by_input_order':  # 兼容旧 Python 配置的输入顺序拼写。
        effective['ripple_order'] = 'input_order'  # 转换为正式 C++ 配置层使用的枚举文本。
    reference_tnt = effective['scoring']['reference_tnt_kg']  # 保留原服务的参考当量展示口径。
    if reference_tnt == 'max_single':  # 原生配置以非正数表达自动取最大单发当量。
        effective['scoring']['reference_tnt_kg'] = 0.0  # 只转换配置表达，不改变真实评分或输入属性。
    with tempfile.TemporaryDirectory(prefix='a2a-strike-') as directory:  # 每次请求拥有独立文件和工作目录。
        folder = Path(directory)  # 工作目录可以位于任意本机临时路径。
        (folder / 'request.json').write_text(json.dumps({'inputs': inputs, 'params': task}, ensure_ascii=False, allow_nan=False), encoding='utf-8')  # 使用 UTF-8 并拒绝 NaN 等非标准数字。
        (folder / 'config.json').write_text(json.dumps(effective, ensure_ascii=False, allow_nan=False), encoding='utf-8')  # 相对文件名避免旧 Windows 窄字符文件接口的中文路径问题。
        try:  # 运行时间受控，异常时关闭子进程。
            result = subprocess.run([str(EXECUTABLE)], cwd=directory, capture_output=True, timeout=12, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))  # 标准库启动已编译程序，Win7 无需编译器。
        except subprocess.TimeoutExpired as error:  # 超时必须返回失败，不能继续使用旧结果。
            raise RuntimeError('攻击方案求解超时（12 秒），请检查输入规模和本机负载') from error  # 保留异常链以便诊断。
    try:  # 正常和业务错误均使用 UTF-8 JSON。
        card = json.loads(result.stdout.decode('utf-8'))  # 不依赖控制台当前代码页。
    except (UnicodeError, ValueError) as error:  # 崩溃或错误输出不能冒充有效方案。
        raise RuntimeError('原生求解器没有返回有效 JSON，退出码=%s' % result.returncode) from error  # 明确指出实际故障边界。
    if result.returncode or not isinstance(card, dict) or 'error' in card:  # 业务校验失败沿用服务的错误信封。
        raise ValueError(card.get('error', '原生求解失败') if isinstance(card, dict) else '原生结果格式错误')  # 不返回空成功卡。
    card['algorithm'] = 'Weapon-Strike-GA'  # 保持原服务算法名称字段兼容。
    card['policy_variant'] = 'genetic_algorithm'  # 保持已有调用者识别值。
    card['overridden_params'], card['ignored_params'] = overridden, ignored  # 保留既有参数审计信息。
    card['warnings'] = list(config_warnings or []) + card.get('warnings', [])  # 合并部署提示与正式算法的回退提示。
    card['effective_params'].update({'ripple_interval_s': effective['mode']['ripple_interval_s'], 'mode_switch_delay_s': effective['mode']['mode_switch_delay_s'], 'p_saturation': effective['scoring']['p_saturation'], 'time_reference_s': effective['scoring']['time_reference_s'], 'round_reference': effective['scoring']['round_reference'], 'concentration_reference': effective['scoring']['concentration_reference'], 'reference_tnt_kg': reference_tnt, 'ripple_order': effective['ripple_order']})  # 完整回显服务原有配置字段。
    card['solver_implementation'] = {'engine': 'native_cpp14', 'release': BUILD['release'], 'source_sha256': BUILD['source_sha256'], 'executable_sha256': EXECUTABLE_HASH, 'initialization': 'genetic_fallback' if any('未启用网络初始化' in str(w) for w in card['warnings']) else 'structured_conditional_network'}  # 调用方可核查当前实际执行的算法版本和初始化路径。
    return card  # HTTP 框架继续包装原来的统一响应信封。
