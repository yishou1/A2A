"""从独立客户端通过算法库 HTTP 接口验证服务端推理，保存实际请求与响应。""" # 本脚本不加载模型、不在客户端计算预测。
import argparse # 支持自定义服务器地址和请求文件。
from datetime import datetime # 为每次检查建立独立记录目录。
import json # 序列化请求并核验服务端返回的 JSON。
import math # 拒绝非有限的数值结果。
from pathlib import Path # 从脚本路径定位系统目录。
import platform # 在报告中记录客户端操作系统。
import time # 记录 HTTP 调用耗时。
import urllib.error # 区分 HTTP 拒绝与网络错误。
import urllib.parse # 核对接口地址格式。
import urllib.request # 使用随包 Python 标准库发送真实 HTTP 请求。
import uuid # 为每次请求分配可追踪标识。

ROOT = Path(__file__).resolve().parents[1] # tools 的上一级就是部署根目录。
MAX_BODY = 8 * 1024 * 1024 # 限制诊断客户端一次接收的响应大小。

def write_json(path, value): # 使用 Win7 文本编辑器可识别的 UTF-8 编码保存材料。
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8-sig') # 文件可直接在记事本中查看。

def http_call(opener, url, payload, timeout): # 所有算法都经过同一个公开 HTTP 入口。
    encoded = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8') # 请求正文使用无 BOM 的 UTF-8 JSON。
    request = urllib.request.Request(url, data=encoded, headers={'Content-Type': 'application/json; charset=utf-8', 'User-Agent': 'A2A-Algorithm-API-Check/1.0'}, method='GET' if payload is None else 'POST') # 不直接访问算法子服务。
    try: # HTTP 4xx 也需要保留正文，以便验证错误处理。
        response = opener.open(request, timeout=timeout) # 发起真实网络调用。
    except urllib.error.HTTPError as error: # HTTP 拒绝和连接失败属于不同的检查结果。
        response = error # 后续按同样方式读取错误响应。
    with response: # 无论成功还是失败都关闭 HTTP 连接。
        raw = response.read(MAX_BODY + 1) # 限制客户端内存占用。
        status = response.status # 保存算法库实际返回的 HTTP 状态。
    if len(raw) > MAX_BODY: # 超出上限不继续当作正常推理结果。
        raise ValueError('HTTP response exceeds 8 MiB') # 明确指出客户端接收限制。
    return status, raw # 同时保留状态和原始响应正文。

def require(condition, message): # 任何验证条件不满足都将检查标为失败。
    if not condition: # 不把 HTTP 200 自动当作推理成功。
        raise ValueError(message) # 向报告写入具体缺失项。

def invalid_json_constant(name): # JSON 标准不允许 NaN 和 Infinity。
    raise ValueError('response contains an invalid JSON constant: ' + name) # 避免非有限数值破坏诊断报告写入。

def probability_row(row): # 核验模型返回的一组类别概率。
    values = list(row.values()) if isinstance(row, dict) else row # 两类模型分别返回字典或数组。
    require(isinstance(values, list) and len(values) >= 2, 'class probabilities must contain at least two classes') # 防止空输出通过。
    require(all(isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 1 for value in values), 'class probabilities contain invalid values') # 核对概率值域。
    require(abs(sum(values) - 1.0) < 0.0001, 'class probabilities do not sum to one') # 核对概率归一性。

def verify_result(kind, request, status, response): # 按实际调用类型检查推理证据。
    require(isinstance(response, dict), 'response must be a JSON object') # 所有算法均使用统一对象信封。
    if kind == 'rejection': # 错误输入应由算法库明确拒绝。
        require(400 <= status < 500 and response.get('ok') is False, 'expected HTTP 4xx and ok=false') # 服务异常 5xx 不算正确的输入拒绝。
        return # 预期拒绝已经验证完成。
    require(200 <= status < 300 and response.get('ok') is True, 'expected HTTP 2xx and ok=true; server error=' + str(response.get('error') or response.get('message') or '')) # 核对应用层成功状态。
    outputs = response.get('outputs') # 后续只读取服务端实际输出。
    require(isinstance(outputs, dict) and bool(outputs), 'outputs must be a nonempty object') # 防止空响应通过。
    if kind == 'onnx': # 验证算法库进程内的 ONNX CPU 推理。
        usage = response.get('usage') or {} # 使用服务端提供的执行后端证据。
        require(usage.get('session_backend') == 'onnxruntime' and usage.get('execution_provider') == 'cpu', 'server did not confirm ONNX Runtime CPU inference') # 不接受占位后端结果。
        count = len(request['inputs']['features']) # 根据发送的样本数核对输出。
        probabilities = outputs.get('class_probabilities') or [] # 每个样本应返回一行类别概率。
        indices = outputs.get('predicted_class_indices') or [] # 每个样本应返回类别索引。
        require(len(probabilities) == count and len(indices) == count, 'ONNX output batch size differs from request') # 确认两条输入都被处理。
        for row, index in zip(probabilities, indices): # 逐个核对服务端推理结果。
            probability_row(row) # 检查概率数值。
            require(isinstance(index, int) and 0 <= index < len(row), 'predicted class index is invalid') # 核对类别索引合法性。
    elif kind == 'python': # 验证算法库调度 Python 模型服务。
        runtime = outputs.get('model_runtime') or {} # 读取模型工件与执行标志。
        require(runtime.get('used') is True and bool(runtime.get('artifact_sha256')), 'Python service did not confirm a model artifact was used') # 不接受仅返回示例的占位结果。
        observations = request['inputs']['observations'] # 读取本次发送的观测标识。
        rows = outputs.get('predictions') or [] # 服务端应返回对应的预测行。
        require(outputs.get('observation_count') == len(observations) and len(rows) == len(observations), 'Python prediction count differs from request') # 核对批量处理结果。
        require({row.get('observation_id') for row in rows} == {row['observation_id'] for row in observations}, 'observation identifiers were not preserved') # 核对请求和输出对应关系。
        for row in rows: # 逐个检查模型类别概率。
            probability_row(row.get('posterior_probabilities')) # 概率必须完整且归一。
    elif kind == 'solver': # 验证已集成求解服务的实际计算返回。
        require(outputs.get('algorithm') == 'Weapon-Strike-GA' and outputs.get('policy_variant') == 'genetic_algorithm', 'unexpected solver implementation') # 核对调用的实现。
        implementation = outputs.get('solver_implementation') or {} # 检查真实执行程序，而不是只匹配旧算法名称。
        require(implementation.get('engine') == 'native_cpp14' and implementation.get('release') == '2026-10-27-structured-network-native', 'current native attack solver was not executed') # 防止仍在调用旧 Python 核心却报告通过。
        require(bool(implementation.get('source_sha256')) and bool(implementation.get('executable_sha256')), 'solver provenance is missing') # 报告必须能够关联当前部署源码和二进制程序。
        stats = outputs.get('solver_stats') or {} # 求解器会报告实际计算次数。
        require(isinstance(stats.get('evaluations'), int) and stats['evaluations'] > 0, 'solver did not report any evaluations') # 确认实际执行求解。
        count = outputs.get('weapon_count') # 返回方案应包含合法数量。
        stock = sum(int(row.get('available_count', 1)) for row in request['inputs']['weapons']) # 示例使用服务接口的库存字段。
        require(isinstance(count, int) and 0 < count <= stock, 'solver returned an invalid quantity') # 核对样例库存约束。
        selected = outputs.get('selected_weapons') or {} # 读取返回的数量向量。
        require(sum(selected.values()) == count, 'selected quantities do not match weapon_count') # 核对输出内部一致性。
        probability = outputs.get('total_hit_probability') # 方案概率应为有效数值。
        require(isinstance(probability, (int, float)) and math.isfinite(probability) and 0 <= probability <= 1, 'solver returned an invalid probability') # 检查返回结果的值域。
        require(isinstance(outputs.get('score'), (int, float)) and math.isfinite(outputs['score']), 'solver score is not finite') # 只检查接口返回的数值合法性，不评价最优率。

def cases_from_examples(): # 构建三个有效调用和两个预期拒绝用例。
    folder = ROOT / 'api-tests' # 用户可以直接查看这些请求文件。
    onnx = json.loads((folder / 'onnx.request.json').read_text(encoding='utf-8-sig')) # 第一条是原生 ONNX 模型。
    python = json.loads((folder / 'python.request.json').read_text(encoding='utf-8-sig')) # 第二条是 Python 模型服务。
    solver = json.loads((folder / 'solver.request.json').read_text(encoding='utf-8-sig')) # 第三条是已集成求解器。
    missing = {**onnx, 'algorithm_id': 'api_check_algorithm_does_not_exist'} # 使用合法格式但不存在的算法标识，验证算法查找失败。
    invalid = {**onnx, 'inputs': {'features': [[0.2, 0.3]]}} # 五维模型不能接受两维输入。
    return [('onnx', onnx, 'onnx'), ('python_model', python, 'python'), ('solver', solver, 'solver'), ('unknown_algorithm', missing, 'rejection'), ('invalid_input', invalid, 'rejection')] # 预期拒绝也明确列在报告中。

def main(): # 由双击 CMD 或命令行启动。
    parser = argparse.ArgumentParser(description=__doc__) # 默认检查本机完整调用链。
    parser.add_argument('--base-url', default='http://127.0.0.1:8088') # 允许开发人员指定另一个实际算法库地址。
    parser.add_argument('--request', type=Path) # 可改为仅发送一个自定义 JSON 请求。
    parser.add_argument('--attack-only', action='store_true') # 专门验证本次更新的攻击方案接口及实现来源。
    parser.add_argument('--timeout', type=float, default=90.0) # 为每个算法调用设置等待上限。
    args = parser.parse_args() # 读取本次验证参数。
    base = args.base_url.rstrip('/') # 统一接口前缀。
    parsed = urllib.parse.urlsplit(base) # 核对地址是否为 HTTP 接口。
    require(parsed.scheme in {'http', 'https'} and bool(parsed.netloc) and args.timeout > 0, 'use an HTTP base URL and positive timeout') # 拒绝无效连接参数。
    identifier = 'api-check-' + uuid.uuid4().hex # 请求和报告共享一个独立标识。
    folder = ROOT / 'data/algorithm-api-tests' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + identifier[-8:]) # 多次验证保留各自的结果。
    folder.mkdir(parents=True, exist_ok=False) # 不覆盖既有检查记录。
    report = {'run_id': identifier, 'client_host': platform.platform(), 'base_url': base, 'transport': 'HTTP POST /run', 'client_executes_inference': False, 'checks': [], 'ok': False} # 明确客户端只负责发请求和核验结果。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) # 本机接口调用不经过系统代理。
    try: # 即使网络失败也尽量保存诊断报告。
        status, raw = http_call(opener, base + '/health', None, min(5.0, args.timeout)) # 先检查算法库是否已启动。
        require(status == 200, 'algorithm library health request failed: HTTP ' + str(status)) # 健康检查本身不算推理成功。
        report['health_http_status'] = status # 保存服务连通状态。
        require(not (args.request and args.attack_only), 'request and attack-only cannot be combined') # 避免忽略调用者选择的自定义输入。
        if args.attack_only: # 重点验收时只调用真实攻击方案生成算法。
            tests = [row for row in cases_from_examples() if row[2] == 'solver'] # 同样检查原生程序版本、库存、实际评估次数与结果合法性。
        elif args.request: # 自定义模式按统一信封检查该请求。
            payload = json.loads(args.request.read_text(encoding='utf-8-sig')) # 输入文件允许带 UTF-8 BOM。
            tests = [('custom_request', payload, 'custom')] # 自定义请求不冒充内置模型证据检查。
        else: # 默认执行完整的五项接口验证。
            tests = cases_from_examples() # 不运行研判工作流或调用语言模型。
        for name, payload, kind in tests: # 每项都发送到算法库公开的 /run 入口。
            item = {'name': name, 'expected': 'rejected' if kind == 'rejection' else 'successful execution', 'ok': False} # 记录期望行为。
            began = time.monotonic() # 计算本次 HTTP 调用耗时。
            try: # 单个算法失败仍继续检查其他用例。
                require(isinstance(payload, dict), 'request JSON must be an object') # 统一信封必须是对象。
                request = {**payload, 'request_id': identifier + '-' + name, 'trace_id': identifier} # 强制使用新的调用标识，便于关联服务器执行记录。
                write_json(folder / (name + '.request.json'), request) # 保存真正发出的完整输入。
                status, raw = http_call(opener, base + '/run', request, args.timeout) # 在服务端执行算法或模型推理。
                (folder / (name + '.response.json')).write_bytes(raw) # 保存未经客户端改写的原始响应。
                response = json.loads(raw.decode('utf-8-sig'), parse_constant=invalid_json_constant) # 在客户端严格解析统一响应。
                write_json(folder / (name + '.response.pretty.json'), response) # 另存带 BOM 的排版版本，方便 Win7 记事本直接阅读中文。
                item.update(http_status=status, response=response) # 在汇总报告中同时保留实际结果。
                verify_result(kind, request, status, response) # 核验执行后端、输出和预期拒绝。
                item['ok'] = True # 全部检查满足后才标记通过。
                if kind != 'rejection': # 在控制台展示实际算法输出。
                    print('outputs[' + name + ']: ' + json.dumps(response['outputs'], ensure_ascii=True), flush=True) # 原始 UTF-8 结果另存于响应文件。
            except Exception as error: # 网络、JSON 或结果校验失败都属于真实失败。
                item['error'] = type(error).__name__ + ': ' + str(error) # 保留具体失败原因。
            item['seconds'] = round(time.monotonic() - began, 3) # 汇报完整请求耗时。
            report['checks'].append(item) # 保存当前用例结果。
            print(('PASS ' if item['ok'] else 'FAIL ') + name + ' HTTP=' + str(item.get('http_status', '-')) + ' time=' + str(item['seconds']) + 's' + (' ' + item['error'] if item.get('error') else ''), flush=True) # Win7 控制台用 ASCII 展示状态。
        report['ok'] = bool(report['checks']) and all(row['ok'] for row in report['checks']) # 空用例或任一失败都不能整体通过。
    except Exception as error: # 库未启动或样例缺失时也给出清晰失败。
        report['error'] = type(error).__name__ + ': ' + str(error) # 将启动前的错误写入报告。
        print('FAIL: ' + report['error'] + '; check Start.cmd and the algorithm library service.', flush=True) # 不把连接失败当成算法计算结果。
    write_json(folder / 'report.json', report) # 保存可交给其他开发人员复核的汇总。
    print(('PASSED' if report['ok'] else 'FAILED') + ': ' + str(sum(row['ok'] for row in report['checks'])) + '/' + str(len(report['checks'])), flush=True) # 控制台给出明确最终结论。
    print('Report: ' + str(folder / 'report.json'), flush=True) # 显示完整材料位置。
    return 0 if report['ok'] else 1 # CMD 退出码也可用于其他程序自动检查。

if __name__ == '__main__': # 直接运行时才发送验证请求。
    raise SystemExit(main()) # 将验证结果传给 CMD。
