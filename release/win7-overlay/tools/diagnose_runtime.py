"""逐个隔离导入运行时，保存完整异常和相关 DLL 入口检查；不启动业务服务。""" # 说明诊断范围。
from __future__ import annotations # 保持类型标注兼容随包 Python。
import argparse # 解析内部子进程诊断参数。
import ctypes # 查询当前系统实际提供的 DLL 入口。
import importlib # 按模块名称执行真实导入。
import json # 输出便于开发人员读取的检查报告。
import platform # 记录操作系统信息。
from pathlib import Path # 用脚本位置解析安装目录。
import subprocess # 隔离依赖导入，避免前一个失败影响后续检查。
import sys # 使用同一套随包 Python。
import traceback # 保留完整的失败调用链。

ROOT = Path(__file__).resolve().parents[1] # tools 的父目录是部署根目录。
MODULES = ('numpy', 'scipy', 'pyarrow', 'pandas', 'sklearn', 'torch', 'torchvision', 'onnxruntime') # 覆盖数值依赖及当前失败链。

def child(name): # 每个依赖在全新的进程里检查。
    try: # 同时捕获导入失败和版本信息读取失败。
        module = importlib.import_module(name) # 执行真实导入，不跳过不可用组件。
        print(json.dumps({'module': name, 'version': getattr(module, '__version__', ''), 'file': getattr(module, '__file__', '')}), flush=True) # 记录实际使用的依赖。
        return 0 # 用退出码表示检查成功。
    except Exception: # 保留底层异常，不只输出最后一行。
        traceback.print_exc() # 输出原始完整堆栈。
        return 1 # 用退出码表示检查失败。

def main(): # 诊断入口不会启动任何业务服务。
    parser = argparse.ArgumentParser(description=__doc__) # 支持独立模块子进程。
    parser.add_argument('--module', choices=MODULES) # 限定诊断模块，避免任意模块名称。
    args = parser.parse_args() # 读取本次诊断参数。
    if args.module: # 子进程只执行指定模块检查。
        return child(args.module) # 返回该模块的检查结果。
    output = ROOT / 'data/validation' # 报告写入可变状态目录。
    output.mkdir(parents=True, exist_ok=True) # 首次安装未完成时也能保存报告。
    report = {'system': platform.platform(), 'python': sys.version, 'checks': [], 'system_symbols': {}} # 记录基础信息和逐项结果。
    log = [] # 收集模块输出，便于通过文本传递完整异常。
    kernel = ctypes.WinDLL('kernel32', use_last_error=True) # 使用目标电脑的实际系统接口。
    kernel.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p] # 正确传递 64 位模块句柄。
    kernel.GetProcAddress.restype = ctypes.c_void_p # 避免把 64 位地址截断。
    for dll_name, names in [('bcrypt.dll', ['BCryptHash', 'BCryptCreateHash', 'BCryptHashData', 'BCryptFinishHash', 'BCryptDestroyHash']), ('kernel32.dll', ['AddDllDirectory'])]: # 核对当前兼容补丁涉及的系统接口。
        provider = ctypes.WinDLL(dll_name, use_last_error=True) # 加载系统提供的依赖。
        report['system_symbols'][dll_name] = {name: bool(kernel.GetProcAddress(provider._handle, name.encode('ascii'))) for name in names} # 缺少 BCryptHash 在原版 Win7 中属于预期情况。
    for name in MODULES: # 即使一个依赖失败，也继续检查其他依赖。
        print('[diagnose] importing ' + name, flush=True) # 显示检查进度。
        try: # 隔离超时和进程异常退出。
            result = subprocess.run([sys.executable, '-X', 'utf8', '-u', '-B', str(Path(__file__).resolve()), '--module', name], cwd=str(ROOT), capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180) # 使用本部署的 Python 和离线依赖。
            item = {'module': name, 'ok': result.returncode == 0, 'exit_code': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr} # 保存完整输出。
        except subprocess.TimeoutExpired as exc: # 超时也记录到同一个报告中。
            item = {'module': name, 'ok': False, 'error': str(exc)} # 明确标记未完成的检查。
        report['checks'].append(item) # 保留当前模块的结果。
        log.append('===== ' + name + ' =====\n' + item.get('stdout', '') + item.get('stderr', '') + item.get('error', '')) # 不截断错误堆栈。
        print('[diagnose] ' + name + ': ' + ('OK' if item['ok'] else 'FAILED'), flush=True) # 汇报当前模块是否通过。
    report['ok'] = all(item['ok'] for item in report['checks']) # 仅全部实际导入成功才返回通过。
    (output / 'runtime-diagnostic.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8') # 保存结构化诊断结果。
    (output / 'runtime-diagnostic.log').write_text('\n\n'.join(log), encoding='utf-8-sig') # 生成 Win7 文本编辑器可识别的日志。
    print('Reports: ' + str(output / 'runtime-diagnostic.json'), flush=True) # 显示完整报告位置。
    print('Tracebacks: ' + str(output / 'runtime-diagnostic.log'), flush=True) # 显示完整错误堆栈位置。
    return 0 if report['ok'] else 1 # 让批处理入口保留真实诊断结果。

if __name__ == '__main__': # 仅在直接运行时执行诊断。
    raise SystemExit(main()) # 将诊断结果传递给调用方。
