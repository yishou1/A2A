"""按 CPU 与操作系统能力选择单一模型后端，不扫描 AVX-512 变体。""" # 限定后端选择范围。
from contextlib import contextmanager # 临时设置原生进程的错误报告方式。
from copy import deepcopy # 保留原始部署配置，便于回退。
import ctypes # 调用基础指令探测库。
import os # 判断系统与逻辑处理器数量。
from pathlib import Path # 定位独立运行目录。

def safe_avx2(root): # 探测失败时使用基础后端。
    try: # 兼容缺少探测库或系统不允许加载的情况。
        kernel = ctypes.WinDLL('kernel32', use_last_error=True) # 使用 Win7 SP1 已有的系统能力查询入口。
        kernel.GetEnabledXStateFeatures.argtypes = [] # 查询当前系统已启用的扩展寄存器状态。
        kernel.GetEnabledXStateFeatures.restype = ctypes.c_uint64 # 完整读取 64 位状态掩码。
        if kernel.GetEnabledXStateFeatures() & 6 != 6: # 系统未启用 SSE 和 AVX 状态时不执行后续高级能力探测。
            return False # CPU 宣称支持 AVX2 也不能绕过操作系统限制。
        library = ctypes.WinDLL(str(root / 'runtime/llama-win7-x64/a2acpu.dll')) # 探测库本身只使用基础 x64 指令。
        library.A2AHasSafeAvx2.argtypes = [] # 此入口不接收业务数据。
        library.A2AHasSafeAvx2.restype = ctypes.c_int # 以整数返回是否完全支持。
        return bool(library.A2AHasSafeAvx2()) # CPU 特性与 XCR0 状态必须同时通过。
    except (OSError, AttributeError): # 无法可靠确认能力时不尝试高级指令。
        return False # 基础后端始终保留。

def select_service(service, root, force_baseline=False): # 仅修改两个本地模型服务的内部执行路径。
    if service['name'] not in {'local-model-chat', 'local-model-embedding'}: # 其他服务保持既有启动方式。
        return service # 不影响算法和业务服务接口。
    result = deepcopy(service) # 避免回退时污染原始服务配置。
    use_avx2 = not force_baseline and safe_avx2(root) # 必须明确通过 CPU 与操作系统能力检查。
    folder = root / ('runtime/llama-win7-avx2' if use_avx2 else 'runtime/llama-win7-x64') # 每个目录只有一种 CPU 后端。
    backend = 'ggml-cpu-haswell.dll' if use_avx2 else 'ggml-cpu-x64.dll' # AVX2 模式不包含任何 AVX-512 后端。
    if not (folder / 'llama-server.exe').is_file() or not (folder / backend).is_file(): # 不完整的优化运行目录回退到完整基础目录。
        folder, backend, use_avx2 = root / 'runtime/llama-win7-x64', 'ggml-cpu-x64.dll', False # 保留可运行的基础路径。
    if sorted(path.name for path in folder.glob('ggml-cpu-*.dll')) != [backend]: # 避免旧补丁或手动复制把高级变体混入自动扫描目录。
        raise RuntimeError('Model runtime contains unexpected CPU backends: ' + str(folder)) # 明确报告目录不符合隔离要求。
    result['command'][0] = str(folder / 'llama-server.exe') # 只替换模型可执行文件位置。
    result['cwd'] = str(folder) # 保证当前目录也不会引入其他 CPU 变体。
    result['_model_backend'] = 'avx2' if use_avx2 else 'baseline' # 记录可供失败回退识别的内部状态。
    if '--threads' in result['command']: # 根据目标机实际可用 CPU 缩小线程数。
        import psutil # 随包依赖已在安装时验证。
        try: # 虚拟机或受限进程可能只允许使用部分逻辑 CPU。
            available = len(psutil.Process().cpu_affinity()) # 优先依据进程实际可用的处理器集合。
        except (AttributeError, OSError, psutil.Error): # 无法读取亲和性时采用系统报告值。
            available = os.cpu_count() or 1 # 始终至少使用一个线程。
        result['command'][result['command'].index('--threads') + 1] = str(max(1, min(4, available))) # 不向双核虚拟机固定分配四个推理线程。
    print('[model-cpu] ' + service['name'] + ': ' + result['_model_backend'], flush=True) # 启动日志显示实际选择，便于复核。
    return result # 外部端口、模型文件和协议不变。

@contextmanager # 只在模型子进程创建时暂时改变父进程错误模式。
def model_error_mode(service): # 崩溃应转为可诊断退出码，避免弹窗阻塞自动回退。
    if os.name != 'nt' or service['name'] not in {'local-model-chat', 'local-model-embedding'}: # 仅对 Windows 本地模型进程生效。
        yield # 其他服务直接按原方式启动。
        return # 不修改其他进程的错误报告方式。
    kernel = ctypes.WinDLL('kernel32', use_last_error=True) # 使用 Win7 已有的系统接口。
    kernel.SetErrorMode.argtypes = [ctypes.c_uint] # 设置进程的原生错误报告标志。
    kernel.SetErrorMode.restype = ctypes.c_uint # 保存并恢复原先的标志。
    previous = kernel.SetErrorMode(0x8003) # 关闭模型子进程继承的文件错误和崩溃弹窗。
    kernel.SetErrorMode(previous | 0x8003) # 同时保留父进程已有的其他错误模式标志。
    try: # 确保创建子进程异常时也能恢复父进程。
        yield # 子进程继承本次设置，异常仍通过退出码和日志上报。
    finally: # 父进程后续服务不继续受本次临时设置影响。
        kernel.SetErrorMode(previous) # 恢复原来的错误模式。
