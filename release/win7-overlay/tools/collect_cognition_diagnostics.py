"""只读采集研判失败的服务日志和工作流异常，不重置场景、不调用模型。""" # 说明采集范围。
from datetime import datetime # 为诊断文件生成本机时间标记。
import json # 解析工作流检查点及部署设置。
from pathlib import Path # 通过脚本路径定位部署目录。
import platform # 记录目标操作系统及 Python 位数。
import sqlite3 # 以只读方式提取工作流异常。
import sys # 使用随包 Python 的版本信息。
import urllib.request # 只检查本机健康接口。
import zipfile # 将诊断材料保存在本机 ZIP 中。

ROOT = Path(__file__).resolve().parents[1] # 脚本位于部署根目录的 tools 下。
LOGS = ['commander', 'agent-tactical-intelligence', 'agent-track-threat', 'gateway', 'amos', 'synapserag', 'ollama', 'local-model-chat', 'local-model-embedding'] # 仅采集相关服务。

def recent_errors(value, path='root', depth=0): # 提取异常和调度状态，不导出整个场景数据。
    found = [] # 保存当前节点下的错误证据。
    if depth > 10: # 限制递归深度，避免异常数据结构拖慢采集。
        return found # 停止继续向下遍历。
    if isinstance(value, dict): # 检查工作流状态对象。
        for key, child in value.items(): # 逐项查看可能包含的错误记录。
            location = path + '.' + str(key) # 保留错误在状态中的位置。
            if key in {'last_error', 'last_error_details'} and child: # 原始错误是优先证据。
                found.append({'path': location, 'value': child}) # 原样保留错误和异常堆栈。
            elif key == 'trace' and isinstance(child, list): # 从执行跟踪中选择失败事件。
                failed = [row for row in child if isinstance(row, dict) and (row.get('error') or any(word in str(row.get('event_type', '')).lower() for word in ['failed', 'exception', 'unavailable', 'discovery_retry']))] # 保留失败原因和服务发现信息。
                found.append({'path': location, 'value': failed[-25:]}) # 只保存最近的相关事件。
            elif key == 'work_list' and isinstance(child, list): # 工作项可关联具体失败活动。
                failed = [{field: row.get(field) for field in ('activatity_id', 'role', 'status', 'error', 'last_error', 'message')} for row in child if isinstance(row, dict) and row.get('status') in {'failed', 'running', 'paused'}] # 不导出工作项的业务输入。
                found.append({'path': location, 'value': failed}) # 保存尚未完成或已失败的活动。
            elif isinstance(child, (dict, list)) and key not in {'trace', 'work_list', 'attachments', 'agent_results', 'input', 'output'}: # 避免重复导出大量业务数据。
                found.extend(recent_errors(child, location, depth + 1)) # 查找嵌套的工作流上下文。
    elif isinstance(value, list): # 状态对象也可能按列表保存。
        for index, child in enumerate(value[-20:]): # 仅查看列表末尾的有限记录。
            found.extend(recent_errors(child, path + '[' + str(index) + ']', depth + 1)) # 保留子节点路径。
    return found # 返回提取后的异常列表。

def collect(): # 可从测试目录调用，不要求业务服务正在运行。
    report = {'host': platform.platform(), 'python': sys.version, 'root': str(ROOT), 'missing_logs': [], 'workflows': [], 'health': []} # 创建诊断摘要。
    texts = {} # 保存 ZIP 中的文本材料。
    highlights = [] # 汇总方便直接查看的失败行。
    for name in LOGS: # 读取每个相关服务的日志末尾。
        path = ROOT / 'data/logs' / (name + '.log') # 使用启动器的真实日志路径。
        if not path.is_file(): # 没有日志时记录缺失，不中止采集。
            report['missing_logs'].append(name) # 便于识别未启动的服务。
            continue # 继续检查其他服务。
        with path.open('rb') as handle: # 只读打开日志，不清空或修改日志。
            handle.seek(max(0, path.stat().st_size - 512 * 1024)) # 每个服务最多读取末尾 512 KiB。
            text = handle.read().decode('utf-8', errors='replace') # 保留可解码的完整错误内容。
        texts['logs/' + name + '.log'] = text # 保存原始日志尾部。
        errors = [line for line in text.splitlines() if any(word in line.lower() for word in ['[error]', '[warn]', 'traceback', 'timeout', 'timed out', 'failed', 'exception', 'unavailable'])] # 仅筛出诊断重点。
        highlights.append('===== ' + name + ' =====\n' + '\n'.join(errors[-25:])) # 为人工查看保留服务名称。
    status = ROOT / 'data/algorithm-status.json' # 启动后的算法可用性也会影响认知活动。
    if status.is_file(): # 首次启动未成功时该文件可能不存在。
        texts['algorithm-status.json'] = status.read_text(encoding='utf-8-sig') # 保存实际算法状态。
    database = ROOT / 'data/workflows/workflow_state.db' # 工作流检查点保存在 SQLite 中。
    if database.is_file(): # 只对已有数据库发起只读查询。
        try: # 数据库忙或结构不匹配时保留失败原因。
            connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=3) # 不创建数据库，也不改变日志模式。
            try: # 无论查询是否成功都关闭连接。
                rows = connection.execute('SELECT workflow_id, state_json, updated_at FROM workflow_checkpoints ORDER BY updated_at DESC LIMIT 5').fetchall() # 提取最近五个工作流。
                for identifier, payload, updated in rows: # 逐个解析已有检查点。
                    report['workflows'].append({'workflow_id': identifier, 'updated_at': updated, 'failures': recent_errors(json.loads(payload))}) # 只保存错误及调度摘要。
            finally: # 避免诊断占用数据库连接。
                connection.close() # 释放只读连接。
        except Exception as error: # 采集异常不能影响运行中的系统。
            report['workflow_read_error'] = str(error) # 记录原因供后续判断。
    else: # 当前部署可能尚未创建工作流。
        report['workflow_database_missing'] = True # 明确记录缺失状态。
    settings_path = ROOT / 'config/deployment.json' # 从部署设置读取实际健康地址。
    settings = json.loads(settings_path.read_text(encoding='utf-8')) if settings_path.is_file() else {} # 缺少配置时仍然可以收集日志。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) # 本机检查不经过代理。
    for service in settings.get('services', []): # 只探测相关服务，不发起推理。
        if service['name'] not in LOGS: # 忽略其他业务模块。
            continue # 保持采集过程轻量。
        item = {'service': service['name']} # 保存对应服务名称。
        try: # 服务不可用也应形成可读报告。
            with opener.open(service['health'], timeout=2) as response: # 仅发起健康 GET 请求。
                item['status'] = response.status # 记录实际 HTTP 状态。
        except Exception as error: # 包含连接失败及健康接口超时。
            item['error'] = str(error) # 不据此直接认定是性能或程序错误。
        report['health'].append(item) # 保留每个服务的检查结果。
    texts['report.json'] = json.dumps(report, ensure_ascii=False, indent=2) # 保存结构化诊断摘要。
    texts['summary.txt'] = '\n\n'.join(highlights) + '\n\n===== workflow failures =====\n' + json.dumps(report['workflows'], ensure_ascii=False, indent=2) # 便于直接复制失败信息。
    return texts # 将材料交给主函数写入本机。

def main(): # 双击批处理后执行的入口。
    print('Collecting existing logs and workflow errors; no model inference or scene reset...', flush=True) # 说明不会重新执行场景。
    texts = collect() # 读取已有异常和当前健康状态。
    folder = ROOT / 'data/diagnostics' # 所有输出位于可变数据目录。
    folder.mkdir(parents=True, exist_ok=True) # 支持首次运行采集工具。
    name = 'cognition-diagnostics-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') # 避免多次采集覆盖旧结果。
    archive_path = folder / (name + '.zip') # 生成可整体传递的诊断材料。
    with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as archive: # 压缩文本诊断记录。
        for relative, text in texts.items(): # 每种材料保存在独立文件中。
            archive.writestr(relative, text.encode('utf-8-sig')) # 使用带 BOM 的 UTF-8 方便 Win7 编辑器查看。
    summary_path = folder / (name + '.txt') # 同时提供无需解压的错误摘要。
    summary_path.write_text(texts['summary.txt'], encoding='utf-8-sig') # 保留完整关键行及工作流错误。
    print('Summary: ' + str(summary_path), flush=True) # 显示摘要位置。
    print('Archive: ' + str(archive_path), flush=True) # 显示压缩包位置。
    return 0 # 采集完成并不表示系统本身验证通过。

if __name__ == '__main__': # 仅在直接运行时进行采集。
    raise SystemExit(main()) # 返回采集工具退出码。
