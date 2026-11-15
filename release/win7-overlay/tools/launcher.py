"""Native Windows lifecycle manager. All application requests stay on loopback.

Copied into <bundle>/tools/launcher.py. No system Python, pip, Docker, WSL,
PowerShell modules, registry edits or machine-wide PATH modifications are needed.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import platform
import shutil
import socket
import struct
import subprocess
import sys
import time
import traceback # 在运行时依赖检查失败时保留完整导入链，便于定位 Win7 缺失的入口。
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODELS = ("qwen3:1.7b", "qwen3-embedding:0.6b")
TRACK_MOUNTED = {"multimodal_feature_fuser", "target_type_classifier",
                 "track_state_updater", "trajectory_predictor", "graph_relation_reasoner"}
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def read_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def request(url: str, body=None, timeout=10):
    encoded = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=encoded,
                                 headers={"Content-Type": "application/json"})
    with OPENER.open(req, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def config() -> dict:
    value = read_json(ROOT / "config" / "deployment.json")
    if not value:
        raise RuntimeError("Missing config/deployment.json; this is not an assembled release.")
    return value


def environment(cfg: dict) -> dict[str, str]:
    app = ROOT / "app"
    state = ROOT / "data"
    # Deliberately do not inherit provider keys, proxies, Python paths or GPU
    # options from the operator's development environment.
    keep = {"SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PATHEXT", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432", "PROCESSOR_IDENTIFIER",
            "SYSTEMDRIVE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({
        "PATH": os.pathsep.join([str(ROOT / "runtime/python"), str(ROOT / "runtime/algolib"),
                                 str(ROOT / "runtime/jre/bin"),
                                 str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32")]),
        "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1", "TIA_OFFLINE": "1",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False",
        "ANONYMIZED_TELEMETRY": "False", "TOKENIZERS_PARALLELISM": "false",
        "OMP_NUM_THREADS": "2", "MKL_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2", "NUMEXPR_MAX_THREADS": "2",
        "TIKTOKEN_CACHE_DIR": str(ROOT / "models/tiktoken"),
        "CUSTOM_TIKTOKEN_CACHE_DIR": str(ROOT / "models/tiktoken"),
        "YOLO_CONFIG_DIR": str(state / "ultralytics"), "MPLCONFIGDIR": str(state / "matplotlib"),
        "HF_HOME": str(ROOT / "models/huggingface"),
        "SENTENCE_TRANSFORMERS_HOME": str(ROOT / "models/huggingface/hub"),
        "CUDA_VISIBLE_DEVICES": "-1", "ROCR_VISIBLE_DEVICES": "-1",
        "OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_MODELS": str(ROOT / "models/ollama"),
        "OLLAMA_KEEP_ALIVE": "-1", "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_MAX_LOADED_MODELS": "2",
        "JAVA_HOME": str(ROOT / "runtime/jre"), "NACOS_HOME": str(ROOT / "runtime/nacos"),
        "NACOS_ADDR": "127.0.0.1:8848", "NACOS_SERVER": "127.0.0.1:8848",
        "NACOS_PORT": "8848", "NACOS_ENABLED": "true", "NACOS_ENABLE": "true",
        "A2A_SERVICE_IP": "127.0.0.1", "SERVICE_IP": "127.0.0.1", "A2A_HEARTBEAT_INTERVAL": "5",
        "HEARTBEAT_INTERVAL": "5", "A2A_AUTH_SERVER_BASE": "http://127.0.0.1:8080",
        "A2A_AUTH_MOCK_HOST": "127.0.0.1", "TIA_USE_MOCK": "1" if cfg["tia_use_mock"] else "0",
        "LLM_PROFILE": "local-qwen", "LLM_PROVIDER": "openai_compatible", "API_KEY": "ollama",
        "ENABLE_LLM": "true", "ALGOLIB_ENABLE_LLM": "true", "A2A_ACT_AGENT_LLM": "true",
        "A2A_LLM_STRICT": "true", "TOOL_LLM_REQUIRED": "true",
        "LOCAL_QWEN_BASE_URL": "http://127.0.0.1:11434/v1", "LOCAL_QWEN_MODEL_NAME": MODELS[0],
        "TOOL_LLM_URL": "http://127.0.0.1:11434/v1", "TOOL_LLM_NAME": MODELS[0],
        "LLM_JSON_MODE": "true", "LLM_STRIP_THINKING": "true", "LLM_REASONING_EFFORT": "none",
        "LLM_TIMEOUT_SECONDS": "600", "LLM_MAX_TOKENS": "1024", # 为基础 CPU 后端的长提示推理提供十分钟等待预算。
        "A2A_LOCAL_MODEL_TIMEOUT_SECONDS": "660", # 模型代理的内部等待略大于调用方，避免代理提前切断请求。
        "ALGOLIB_LLM_TIMEOUT_SECONDS": "180", "ALGOLIB_LLM_CONNECT_RETRIES": "2",
        "A2A_REQUEST_TIMEOUT": "1800", "A2A_HEARTBEAT_GRACE_SECONDS": "360", # 外层研判等待覆盖两次计划校验尝试及后续算法处理；心跳间隔机制保持原值。
        "A2A_LEASE_HEARTBEAT_GRACE_SECONDS": "360", "A2A_ACCEPT_STALE_SUCCESS_RESPONSE": "true",
        "ALGOLIB_BASE_URL": "http://127.0.0.1:8088", "ALGOLIB_API_URL": "http://127.0.0.1:8088",
        "ALGOLIB_TRANSPORT": "gateway", "ALGOLIB_TIMEOUT_SECONDS": "90", "ALGOLIB_PROXY_TIMEOUT": "300",
        "ALGOLIB_REGISTRY_PATH": str(state / "algolib/registry.json"),
        "ALGOLIB_EXECUTION_LOG_PATH": str(state / "algolib/executions.jsonl"),
        "ALGOLIB_FUNCTION_CATALOG_PATH": str(app / "commander/config/operational_function_catalog.yaml"),
        "ALGOLIB_FALLBACK_LOCAL": "false", "ALGORITHM_LIBRARY_ENABLED": "true",
        "ALGORITHM_LIBRARY_REQUIRED": "true", "A2A_FORCE_ALGOLIB_FIRST": "1",
        "A2A_ALGORITHM_BACKEND": "algolib", "TASK_SCHEDULING_BACKEND": "algolib",
        "DECISION_AGENT_BACKEND": "algolib", "EXECUTION_CONTROL_BACKEND": "algolib",
        "CLOSED_LOOP_BACKEND": "algolib", "CLOSED_LOOP_FEATURE_MODE": "strict",
        "TIA_ALGOLIB_CALL_MODE": "run", "TIA_ALGORITHM_PLANNER": "llm",
        "TASK_SCHEDULING_ALGORITHM_PLANNER": "llm", "TASK_SCHEDULING_USE_ALGOLIB": "true",
        "DECISION_AGENT_ALGOLIB_LLM": "false", "RAG_BACKEND": "synapserag",
        "SYNAPSERAG_BASE_URL": "http://127.0.0.1:8000", "SYNAPSERAG_TRANSPORT": "direct",
        "SYNAPSERAG_TIMEOUT_SECONDS": "60", "SYNAPSERAG_TRACE_ENABLED": "true",
        "SYNAPSERAG_TRACE_LEVEL": "detailed",
        "SYNAPSERAG_SAVE_DIR": str(app / "algorithmrepo/knowledge_bases/newport_roe_handbook_2022"),
        "SYNAPSERAG_INDEX_ID": "newport-roe-handbook-2022-v1",
        "SYNAPSERAG_EMBEDDING_MODEL": MODELS[1],
        "SYNAPSERAG_EMBEDDING_BASE_URL": "http://127.0.0.1:11434/v1",
        "SYNAPSERAG_EMBEDDING_API_KEY": "ollama", "SYNAPSERAG_QA_MODEL": MODELS[0],
        "SYNAPSERAG_QA_BASE_URL": "http://127.0.0.1:11434/v1", "SYNAPSERAG_QA_API_KEY": "ollama",
        "SYNAPSERAG_OPENIE_API_KEY": "ollama",
        "A2A_BACKEND_MODE": "gateway", "A2A_GATEWAY_URL": "http://127.0.0.1:8030",
        "A2A_COMMANDER_URL": "http://127.0.0.1:8021", "COMMANDER_BASE_URL": "http://127.0.0.1:8021",
        "GATEWAY_PUBLIC_BASE_URL": "http://127.0.0.1:8030", "GATEWAY_REQUEST_TIMEOUT_SEC": "60",
        "GATEWAY_STATE_DIR": str(state / "gateway"), "AMOS_BASE_URL": "http://127.0.0.1:5000",
        "AMOS_RUN_DB": str(state / "amos/amos_runs.sqlite3"),
        "TRACK_THREAT_STATE_PATH": str(state / "track-threat/state.json"),
        "AMOS_PUBLIC_BASE_URL": "http://127.0.0.1:5000/",
        "AMOS_BROWSER_BASE_URL": "http://127.0.0.1:5000/",
        "LLM_AUDIT_PATH": str(state / "llm_audit.jsonl"), "NO_PROXY": "*", "no_proxy": "*",
    })
    return env


def services() -> list[dict]:
    cfg = config()
    result = cfg["services"]
    if len({s["name"] for s in result}) != len(result):
        raise RuntimeError("Duplicate service names.")
    return result


@contextlib.contextmanager
def lifecycle_lock():
    (ROOT / "data").mkdir(exist_ok=True)
    with (ROOT / "data/lifecycle.lock").open("a+b") as handle:
        handle.seek(0)
        handle.write(b"0")
        handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("Another install/start/stop operation is running.") from exc
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def verify_manifest() -> None:
    manifest = read_json(ROOT / "manifest.json")
    if not manifest or manifest.get("schema_version") != 1:
        raise RuntimeError("Missing or unsupported release manifest.")
    total = len(manifest["files"])
    print(f"[verify] Checking {total} release files...", flush=True)
    for number, item in enumerate(manifest["files"], start=1):
        path = (ROOT / item["path"]).resolve()
        if not path.is_relative_to(ROOT.resolve()):
            raise RuntimeError("Invalid path in release manifest.")
        if not path.is_file() or path.stat().st_size != item["size"] or digest(path) != item["sha256"]:
            raise RuntimeError(f"Release file missing or damaged: {item['path']}")
        if number % 5000 == 0:
            print(f"[verify] {number}/{total}", flush=True)
    print(f"[OK] {len(manifest['files'])} release files verified.", flush=True)


def preflight(check_assets=True, enforce_available=False) -> dict:
    import psutil
    cfg = config()
    machine = platform.machine()
    if os.name == "nt":
        native_info = ctypes.create_string_buffer(64)
        ctypes.windll.kernel32.GetNativeSystemInfo(ctypes.byref(native_info))
        architecture = ctypes.cast(native_info, ctypes.POINTER(ctypes.c_ushort))[0]
        machine = {9: "AMD64", 12: "ARM64", 0: "x86"}.get(architecture, f"unknown-{architecture}")
    report = {"system": platform.platform(), "machine": machine,
              "process_bits": struct.calcsize("P") * 8,
              "memory_gib": round(psutil.virtual_memory().total / 2**30, 1),
              "available_memory_gib": round(psutil.virtual_memory().available / 2**30, 1),
              "disk_free_gib": round(shutil.disk_usage(ROOT).free / 2**30, 1),
              "tia_use_mock": cfg["tia_use_mock"], "errors": [], "warnings": []}
    if os.name != "nt":
        report["errors"].append("This package requires 64-bit Windows; the deployment target is Windows 7 SP1 x64.")
    else:
        windows = sys.getwindowsversion()
        if (windows.major, windows.minor) < (6, 1) or (windows.major == 6 and windows.minor == 1 and windows.build < 7601):
            report["errors"].append("Windows 7 SP1 (build 7601) or newer is required.")
    if report["process_bits"] != 64 or machine.upper() not in {"AMD64", "X86_64"}:
        report["errors"].append("Windows x86_64 and a 64-bit runtime are required.")
    if not str(ROOT).isascii():
        report["errors"].append("Use an ASCII installation path for this first release, for example D:\\A2A.")
    if report["memory_gib"] < cfg["minimum_memory_gib"]:
        report["errors"].append(f"At least {cfg['minimum_memory_gib']} GiB RAM is required.")
    if report["available_memory_gib"] < cfg.get("minimum_available_memory_gib", 8):
        message = f"At least {cfg.get('minimum_available_memory_gib', 8)} GiB available RAM is required to start the complete system; close other applications."
        report["warnings"].append(message)
        if enforce_available:
            report["errors"].append(message)
    if report["disk_free_gib"] < cfg["minimum_free_gib"]:
        report["errors"].append(f"At least {cfg['minimum_free_gib']} GiB free space is required after unpacking.")
    if check_assets:
        for relative in cfg["required_files"]:
            if not (ROOT / relative).is_file():
                report["errors"].append(f"Missing bundled dependency: {relative}")
        for model in MODELS:
            model_path = ROOT / "models/ollama/manifests/registry.ollama.ai/library" / model.replace(":", "/")
            if not model_path.is_file():
                report["errors"].append(f"Missing Ollama model: {model}")
                continue
            manifest = read_json(model_path)
            for layer in [manifest["config"], *manifest["layers"]]:
                blob = ROOT / "models/ollama/blobs" / layer["digest"].replace(":", "-")
                if not blob.is_file() or blob.stat().st_size != layer["size"]:
                    report["errors"].append(f"Missing/incomplete model blob: {blob.name}")
    write_json(ROOT / "data/preflight.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return report


def assert_runtime() -> None:
    # Imports load native DLLs too, catching missing VC runtimes and wrong CPU/
    # architecture before any background processes are created.
    import importlib
    for name in ("psutil", "torch", "torchvision", "onnxruntime", "sklearn", "pandas", "flask",
                 "waitress", "fastapi", "uvicorn", "nacos", "igraph", "pyarrow", "fitz",
                 "sentence_transformers", "litellm"):
        print(f"[runtime] importing {name}", flush=True)
        importlib.import_module(name)
    import torch
    import onnxruntime
    from sentence_transformers import SentenceTransformer
    encoder = SentenceTransformer("sentence-transformers/paraphrase-MiniLM-L6-v2", device="cpu", local_files_only=True)
    vector = encoder.encode(["offline runtime verification"])
    if vector.shape != (1, 384):
        raise RuntimeError(f"Unexpected offline MiniLM output shape: {vector.shape}")
    import tiktoken
    for name in ("cl100k_base", "o200k_base"):
        tiktoken.get_encoding(name)
    print(f"[OK] Python {platform.python_version()}, torch {torch.__version__}, "
          f"ONNX providers={onnxruntime.get_available_providers()}", flush=True)


def state_path(name: str) -> Path:
    return ROOT / "data/processes" / (name + ".json")


def owned_process(name: str):
    import psutil
    record = read_json(state_path(name))
    if not record:
        return None
    try:
        process = psutil.Process(record["pid"])
        if abs(process.create_time() - record["create_time"]) > 0.01:
            return None
        if os.path.normcase(process.exe()) != os.path.normcase(record["executable"]):
            return None
        return process
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def stop_one(name: str) -> None:
    import psutil
    process = owned_process(name)
    if process:
        children = process.children(recursive=True)
        # Each service owns a private hidden console. Deliver Ctrl+C there so
        # Python/Java can close SQLite files and flush state before forced stop.
        signaled = False
        if os.name == "nt":
            try:
                signal = subprocess.run([str(ROOT / "runtime/python/python.exe"), "-X", "utf8", "-B",
                    str(ROOT / "tools/launcher.py"), "signal-stop", "--service", name],
                    capture_output=True, timeout=10)
                signaled = signal.returncode == 0
                if not signaled:
                    with (ROOT / "data/logs/shutdown.log").open("ab") as handle:
                        handle.write(name.encode() + b": " + signal.stderr + b"\n")
            except subprocess.TimeoutExpired:
                pass
        _, alive = psutil.wait_procs([*children, process], timeout=15 if signaled else 0)
        for child in alive:
            with contextlib.suppress(psutil.NoSuchProcess):
                child.kill()
        psutil.wait_procs(alive, timeout=5)
        print(f"[stopped] {name}", flush=True)
    state_path(name).unlink(missing_ok=True)


def signal_stop(name: str) -> bool:
    process = owned_process(name)
    if os.name != "nt" or process is None:
        print("No matching owned Windows process.", file=sys.stderr)
        return False
    kernel = ctypes.windll.kernel32
    kernel.FreeConsole()
    if not kernel.AttachConsole(process.pid):
        print(f"AttachConsole failed: {kernel.GetLastError()}", file=sys.stderr)
        return False
    try:
        kernel.SetConsoleCtrlHandler(None, True)
        if not kernel.GenerateConsoleCtrlEvent(0, 0):  # only this service's private console
            print(f"GenerateConsoleCtrlEvent failed: {kernel.GetLastError()}", file=sys.stderr)
            return False
        time.sleep(0.2)
        return True
    finally:
        kernel.FreeConsole()


def stop_all() -> None:
    # Only stop processes whose PID, creation time and executable all match.
    errors = []
    for service in reversed(services()):
        try:
            stop_one(service["name"])
        except Exception as exc:
            errors.append(f"{service['name']}: {exc}")
    if errors:
        raise RuntimeError("Some processes could not be stopped: " + "; ".join(errors))


def url_ready(service: dict) -> bool:
    try:
        with OPENER.open(service["health"], timeout=3) as response:
            if response.status != 200:
                return False
            body = response.read()
        if service.get("indexed"):
            parsed = json.loads(body)
            return parsed.get("status") == "ok" and parsed.get("indexed") is True
        return True
    except (OSError, ValueError, urllib.error.URLError):
        return False


def ensure_port_available(port: int) -> None:
    with socket.socket() as sock:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            raise RuntimeError(f"Port {port} is unavailable (occupied or reserved). Existing unowned services will not be reused or stopped.") from exc


def expand(value: str) -> str:
    return value.replace("{root}", str(ROOT)).replace("{python}", str(ROOT / "runtime/python/python.exe"))


def start_one(service: dict, env: dict, *, force_baseline: bool = False) -> bool: # 允许模型进程在非法指令退出后回退一次基础后端。
    import psutil
    name = service["name"]
    existing = owned_process(name)
    if existing:
        if url_ready(service):
            return False
        raise RuntimeError(f"Managed service {name} is alive but unhealthy; inspect logs or stop the system first.")
    for port in service.get("ports", []):
        ensure_port_available(port)
    from model_cpu_runtime import select_service, model_error_mode # 将模型的指令能力选择与通用服务启动分开处理。
    original_service = service # 保留配置中的基础服务，便于发生非法指令时重新启动。
    service = select_service(service, ROOT, force_baseline=force_baseline) # 仅在 CPU 与操作系统同时支持时选择隔离的 AVX2 后端。
    command = [expand(arg) for arg in service["command"]]
    child_env = {**env, **{k: expand(v) for k, v in service.get("env", {}).items()}}
    logs = ROOT / "data/logs"
    logs.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
    startup = None
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
    with (logs / (name + ".log")).open("ab") as log:
        with model_error_mode(service): # 模型崩溃通过退出码上报，避免系统弹窗阻塞后端回退。
            child = subprocess.Popen(command, cwd=expand(service["cwd"]), env=child_env,
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     creationflags=flags, startupinfo=startup)
    def exited_child(): # 同时处理写入管理记录前退出和健康检查期间退出的进程。
        native_code = child.returncode & 0xffffffff # 保留 Windows 异常的完整 32 位编码。
        if native_code == 0xc000001d and service.get("_model_backend") == "avx2" and not force_baseline: # 非法指令只允许向基础后端回退一次。
            state_path(name).unlink(missing_ok=True) # 清理已退出模型的旧管理记录。
            print(f"[model-cpu] {name}: AVX2 startup rejected (0xC000001D); retrying baseline", flush=True) # 输出明确的兼容回退原因。
            return start_one(original_service, env, force_baseline=True) # 用同一模型和端口启动基础后端。
        detail = " (illegal CPU instruction; inspect the CPU backend)" if native_code == 0xc000001d else "" # 标明非法指令，其余退出码原样保留。
        raise RuntimeError(f"{name} exited with code {child.returncode} (0x{native_code:08X}){detail}; see data/logs/{name}.log") # 原生进程没有日志时仍可诊断。
    try:
        try: # 原生 DLL 可能在管理记录写入前就发生异常。
            proc = psutil.Process(child.pid)
            write_json(state_path(name), {"pid": child.pid, "create_time": proc.create_time(),
                                         "executable": proc.exe(), "command": command})
        except psutil.NoSuchProcess: # 极早退出也需要进入相同的异常判断与回退路径。
            child.wait(timeout=2) # 从本次创建的进程句柄读取真实退出码。
            return exited_child() # 避免只报告无进程而丢失非法指令原因。
        deadline = time.monotonic() + service.get("timeout", 180)
        while time.monotonic() < deadline:
            if child.poll() is not None:
                return exited_child() # 统一处理健康检查期间的异常退出。
            if url_ready(service):
                print(f"[started] {name}", flush=True)
                return True
            time.sleep(0.5)
        raise RuntimeError(f"{name} health check timed out; see data/logs/{name}.log")
    except BaseException:
        if owned_process(name):
            stop_one(name)
        elif child.poll() is None:
            # The PID record itself may have failed to write (e.g. full disk).
            # Popen still owns the Windows process handle created above.
            child.terminate()
            child.wait(timeout=10)
        raise


def cli(args: list[str], env: dict) -> dict:
    completed = subprocess.run([str(ROOT / "runtime/algolib/algolib.exe"), *args],
                               cwd=ROOT / "app/commander", env=env, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=120)
    if completed.returncode:
        raise RuntimeError(f"AlgoLib {' '.join(args[:4])}: {completed.stderr[-2000:]} {completed.stdout[-2000:]}")
    return json.loads(completed.stdout)


def register_algorithms(env: dict) -> None:
    import yaml
    report = []
    # 交付清单限定本版本实际提供的算法，避免混入未部署的实验服务版本。
    catalog = read_json(ROOT / "config/bundled-algorithms.json")
    expected = {(row["algorithm_id"], row["version"], row["backend_type"]) for row in catalog} if catalog else None
    # 合并两处算法目录及全部版本；同一标识优先使用实际算法仓库的卡片。
    bundled_cards = {}
    for repository in ("commander", "algorithmrepo"):
        for path in sorted((ROOT / "app" / repository / "examples").glob("*/*/algorithm_card.yaml")):
            card = yaml.safe_load(path.read_text(encoding="utf-8"))
            identity = (card["algorithm_id"], card["version"], card["backend_type"])
            if expected is not None and identity not in expected:
                continue
            bundled_cards[identity] = (path, card)
    for identity in sorted(bundled_cards):
        path, card = bundled_cards[identity]
        algorithm_id, version, backend = card["algorithm_id"], card["version"], card["backend_type"]
        key = [algorithm_id, version, backend]
        if backend == "python_http_service" and algorithm_id not in TRACK_MOUNTED:
            if not any((ROOT / "app" / repository / "services" / path.parents[1].name / "app/main.py").is_file()
                       for repository in ("algorithmrepo", "commander")):
                report.append({"algorithm_id": algorithm_id, "status": "unavailable", "reason": "no bundled service"})
                continue
        try:
            existing = cli(["show-card", *key], env)
        except RuntimeError:
            existing = None
        if existing and existing.get("entry", {}).get("status") in {"disabled", "deleted"}:
            report.append({"algorithm_id": algorithm_id, "status": "preserved_disabled"})
            continue
        try:
            registered = existing is not None
            for attempt in range(3):
                try:
                    if not registered:
                        cli(["register", str(path)], env)
                        registered = True
                    cli(["validate", *key], env)
                    cli(["activate", *key], env)
                    break
                except RuntimeError as registration_error:
                    # 首次推理可能仍在加载模型；仅重试临时连接或超时错误。
                    transient = any(code in str(registration_error) for code in ("SERVICE_TIMEOUT", "SERVICE_UNAVAILABLE"))
                    if not transient or attempt == 2:
                        raise
                    print(f"[warmup-retry] {algorithm_id} {version}: {attempt + 1}/2", flush=True)
                    time.sleep(1)
            report.append({"algorithm_id": algorithm_id, "backend": backend, "status": "active"})
        except RuntimeError as exc:
            # A broken active entry must not remain advertised as runnable.
            if existing and existing.get("entry", {}).get("status") == "active":
                cli(["disable", *key], env)
            report.append({"algorithm_id": algorithm_id, "backend": backend,
                           "status": "unavailable", "reason": str(exc)})
    write_json(ROOT / "data/algorithm-status.json", report)
    active = [item for item in report if item["status"] == "active"]
    print(f"[algorithms] {len(active)} active; full availability in data/algorithm-status.json", flush=True)
    if not active:
        raise RuntimeError("No algorithms could be activated.")
    active_ids = {item["algorithm_id"] for item in active}
    missing = set(config()["required_algorithms"]) - active_ids
    if missing:
        raise RuntimeError(f"Required acceptance algorithms are unavailable: {sorted(missing)}")


def probe_models(env: dict) -> None:
    probe_env = {**env, "OLLAMA_BASE_URL": "http://127.0.0.1:11434", "OLLAMA_MODELS": ",".join(MODELS),
                 "OLLAMA_PULL_MISSING": "false"}
    subprocess.run([str(ROOT / "runtime/python/python.exe"), "-X", "utf8", "-u", "-B", str(ROOT / "app/scripts/docker/qwen_init.py")],
                   env=probe_env, cwd=ROOT / "app", check=True, timeout=600)


def open_local_page(url: str) -> None:
    """使用随包 Firefox ESR 打开本地界面，避免 Win7 默认 IE 的兼容性问题。"""
    browser = ROOT / "runtime/browser/firefox.exe"
    profile = ROOT / "data/browser"
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(browser), "--no-remote", "--profile", str(profile), "--new-window", url],
                     cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_system(open_browser=True) -> None:
    cfg = config()
    installed = read_json(ROOT / "data/installed.json")
    if not installed:
        raise RuntimeError("Run Install.cmd before starting this release.")
    if os.path.normcase(os.path.normpath(installed["root"])) != os.path.normcase(str(ROOT)):
        raise RuntimeError("The initialized installation has moved. Keep its original path, or deploy a fresh package; existing data was not modified.")
    if all(owned_process(s["name"]) is not None and url_ready(s) for s in services()):
        self_test(verbose=False)
        print("[running] Ready: http://127.0.0.1:5000/ | AlgoLib: http://127.0.0.1:5000/algolib/", flush=True)
        if open_browser:
            open_local_page("http://127.0.0.1:5000/")
        return
    report = preflight(enforce_available=True)
    if report["errors"]:
        raise RuntimeError("Environment preflight failed.")
    env = environment(cfg)
    for service in services():
        if owned_process(service["name"]) is None:
            for port in service.get("ports", []):
                ensure_port_available(port)
    started = []
    try:
        for service in services():
            if service["name"] == "algolib":
                register_algorithms(env)
            if start_one(service, env):
                started.append(service["name"])
            if service["name"] == "ollama":
                probe_models(env)
        self_test(verbose=False)
    except BaseException:
        for name in reversed(started):
            stop_one(name)
        raise
    print("Ready: http://127.0.0.1:5000/\nAlgoLib UI: http://127.0.0.1:5000/algolib/\nAlgoLib API: http://127.0.0.1:8088/run", flush=True)
    if open_browser:
        open_local_page("http://127.0.0.1:5000/")


def self_test(verbose=True) -> dict:
    report = {"checks": [], "tia_use_mock": config()["tia_use_mock"],
              "note": "Model calls and synthetic-reference algorithm checks do not validate domain accuracy."}
    for service in services():
        ok = owned_process(service["name"]) is not None and url_ready(service)
        report["checks"].append({"name": service["name"], "ok": ok})
    for path in ("/", "/algolib/", "/algolib-api/health"):
        try:
            with OPENER.open("http://127.0.0.1:5000" + path, timeout=15) as response:
                ok = response.status == 200
        except OSError:
            ok = False
        report["checks"].append({"name": path, "ok": ok})
    payload = {"algorithm_id": "intent_gaussian_naive_bayes_onnx", "version": "1.0.0",
               "backend_type": "onnx", "inputs": {"features": [[0.2, 0.3, 0.8, 0.1, 0.4]]}}
    try:
        result = request("http://127.0.0.1:8088/run", payload, timeout=30)
        # A successful stub result is not an acceptance pass.
        ok = result.get("ok") is True and result.get("usage", {}).get("session_backend") == "onnxruntime"
        report["checks"].append({"name": "native_onnx_inference", "ok": ok, "result": result})
    except Exception as exc:
        report["checks"].append({"name": "native_onnx_inference", "ok": False, "error": str(exc)})
    try:
        python_payload = {"algorithm_id": "intent_gaussian_naive_bayes", "version": "1.0.0",
            "backend_type": "python_http_service", "inputs": {"observations": [{"observation_id": "offline-self-test",
            "radar_activity": 0.2, "communication_intensity": 0.3, "movement_consistency": 0.8,
            "weapon_signature": 0.1, "proximity_score": 0.4}]}}
        result = request("http://127.0.0.1:8088/run", python_payload, timeout=30)
        ok = result.get("ok") is True and result.get("outputs", {}).get("model_runtime", {}).get("used") is True
        report["checks"].append({"name": "python_algorithm_inference", "ok": ok, "result": result})
        example = subprocess.run([str(ROOT / "sdk/call_algorithm.exe")], capture_output=True,
                                 text=True, encoding="utf-8", timeout=45)
        report["checks"].append({"name": "cpp_client", "ok": example.returncode == 0,
                                 "stdout": example.stdout, "stderr": example.stderr})
    except Exception as exc:
        report["checks"].append({"name": "python_and_cpp_client", "ok": False, "error": str(exc)})
    report["ok"] = all(item["ok"] for item in report["checks"])
    write_json(ROOT / "data/self-test.json", report)
    if verbose:
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    else:
        print(f"[self-test] {'passed' if report['ok'] else 'FAILED'}: {len(report['checks'])} checks; see data/self-test.json", flush=True)
    if not report["ok"]:
        raise RuntimeError("Self-test failed; see data/self-test.json")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "start", "stop", "status", "doctor", "verify", "self-test", "check-runtime", "signal-stop"])
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--service")
    args = parser.parse_args()
    try:
        safe_env = environment(config())
        os.environ.clear()
        os.environ.update(safe_env)
        if args.action == "signal-stop":
            return 0 if args.service and signal_stop(args.service) else 1
        if args.action == "verify":
            verify_manifest()
        elif args.action == "doctor":
            return int(bool(preflight()["errors"]))
        elif args.action == "check-runtime":
            assert_runtime()
        elif args.action == "self-test":
            self_test()
        elif args.action == "status":
            for service in services():
                print(service["name"], "healthy" if owned_process(service["name"]) and url_ready(service) else "stopped/unhealthy")
        else:
            with lifecycle_lock():
                if args.action == "install":
                    if any(owned_process(s["name"]) for s in services()):
                        raise RuntimeError("Stop this system before installing/verifying its files.")
                    existing = read_json(ROOT / "data/installed.json")
                    if (existing and os.path.normcase(os.path.normpath(existing["root"])) != os.path.normcase(str(ROOT))
                            and (ROOT / "data/algolib/registry.json").exists()):
                        raise RuntimeError("Initialized algorithm paths belong to another installation directory; use a fresh deployment or restore the original path.")
                    verify_manifest()
                    if preflight()["errors"]:
                        return 1
                    subprocess.run([str(ROOT / "runtime/python/python.exe"), "-X", "utf8", "-u", "-B",
                                    str(ROOT / "tools/launcher.py"), "check-runtime"],
                                   env=environment(config()), check=True, timeout=180)
                    write_json(ROOT / "data/installed.json", {"version": config()["version"], "root": str(ROOT)})
                    print("Installed in place. Run Start.cmd. No system PATH was changed.")
                elif args.action == "start":
                    start_system(not args.no_browser)
                elif args.action == "stop":
                    stop_all()
        return 0
    except Exception as exc:
        if args.action == "check-runtime": # 运行时检查失败需要显示具体依赖文件及调用位置。
            traceback.print_exc() # 输出原始异常堆栈，不隐藏底层 DLL 加载错误。
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
