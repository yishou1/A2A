"""检查实际部署电脑的运行环境及真实推理，并区分 Win7 验收和构建机联调。"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import urllib.request

import launcher


ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "data/validation/win7-machine-check.json"
report = {"timestamp_utc": datetime.now(timezone.utc).isoformat(), "host": platform.platform(),
          "architecture": platform.machine(), "python": sys.version, "root": str(ROOT), "checks": []}


def save() -> None:
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    DESTINATION.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def workstation_family(version, build):
    if version.product_type != 1:  # VER_NT_WORKSTATION
        return "Windows Server"
    major, minor, _ = version.platform_version
    if (major, minor) == (6, 1):
        return "Windows 7"
    if (major, minor) == (10, 0):
        if build >= 22000:
            return "Windows 11"
        if build >= 10240:
            return "Windows 10"
    return "other Windows"


def host_inventory():
    host = {"system": platform.system(), "machine": platform.machine(),
            "process_bits": ctypes.sizeof(ctypes.c_void_p) * 8,
            "is_windows7_sp1_x64": False}
    if sys.platform != "win32":
        return host
    import winreg

    version = sys.getwindowsversion()
    build = version.platform_version[2]
    # Windows 10 enablement packages can have a newer registered build than kernel32.dll.
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            build = int(winreg.QueryValueEx(key, "CurrentBuildNumber")[0])
    except (OSError, ValueError, TypeError):
        pass
    family = workstation_family(version, build)
    host.update(family=family, build=build, platform_version=list(version.platform_version),
                product_type=version.product_type, service_pack_major=version.service_pack_major)
    host["is_windows7_sp1_x64"] = (family == "Windows 7" and build == 7601 and
                                   version.service_pack_major >= 1 and host["process_bits"] == 64 and
                                   host["machine"].lower() in {"amd64", "x86_64"})
    sdk_roots = set()
    registry_errors = []
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
                                0, winreg.KEY_READ | view) as key:
                sdk_roots.add(Path(winreg.QueryValueEx(key, "KitsRoot81")[0]))
        except FileNotFoundError:
            continue
        except OSError as exc:
            registry_errors.append({"view": view, "error": str(exc)})
    program_files = os.environ.get("ProgramFiles(x86)") or os.environ.get("ProgramFiles")
    if program_files:
        sdk_roots.add(Path(program_files) / "Windows Kits" / "8.1")
    host["sdk81_files"] = [
        {"root": str(root), "um_header": (root / "Include/um/Windows.h").is_file(),
         "x64_import_library": (root / "Lib/winv6.3/um/x64/kernel32.lib").is_file()}
        for root in sorted(sdk_roots)
    ]
    if registry_errors:
        host["sdk81_registry_errors"] = registry_errors
    return host


def check(name, operation):
    print("检查：" + name, flush=True)
    try:
        value = operation()
        if value is False:
            raise RuntimeError("检查返回失败")
        entry = {"name": name, "ok": True, "detail": value}
    except Exception as error:
        entry = {"name": name, "ok": False, "error": str(error)}
    report["checks"].append(entry)
    save()
    print("  " + ("通过" if entry["ok"] else "失败：" + entry["error"]), flush=True)


def post(url: str, body: dict, timeout: int = 180):
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def runtime_imports():
    completed = subprocess.run([sys.executable, "-X", "utf8", "-u", "-B", str(ROOT / "tools/launcher.py"), "check-runtime"],
                               cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)
    output = completed.stdout.decode("utf-8", errors="replace")
    if completed.returncode:
        raise RuntimeError("运行库检查进程退出 %s：%s" % (completed.returncode, output[-5000:]))
    return output[-5000:]


def private_fallbacks():
    completed = subprocess.run([sys.executable, "-X", "utf8", "-u", "-B",
                                str(ROOT / "compatibility/tests/verify_win7_fallbacks.py")],
                               cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)
    output = completed.stdout.decode("utf-8", errors="replace")
    if completed.returncode:
        raise RuntimeError("兼容分支检查进程退出 %s：%s" % (completed.returncode, output[-5000:]))
    return output[-5000:]


def bcrypt_fallbacks(): # 检查本次 Arrow 兼容补丁及其实际数据处理结果。
    completed = subprocess.run([sys.executable, "-X", "utf8", "-u", "-B", str(ROOT / "compatibility/tests/verify_win7_bcrypt.py")], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240) # 子进程隔离组件加载状态。
    output = completed.stdout.decode("utf-8", errors="replace") # 保留组件测试输出。
    if completed.returncode: # 任何一项摘要或数值检查失败都不能通过验收。
        raise RuntimeError("Arrow 哈希兼容检查失败：" + output[-5000:]) # 记录可用于诊断的具体失败信息。
    return output[-5000:] # 保存实际运行证据。


def model_cpu_backends(): # 核对模型进程只加载经过能力检查的单一 CPU 后端。
    from model_cpu_runtime import safe_avx2 # 复用启动时的 CPU 与操作系统能力判定。
    rows = [] # 分别保存对话与嵌入服务的加载信息。
    for name in ("local-model-chat", "local-model-embedding"): # 两个服务均需验证。
        process = launcher.owned_process(name) # 只读取本部署实际管理的进程。
        if process is None: # 进程不存在时不能通过验证。
            raise RuntimeError("模型服务未运行：" + name) # 明确指出未启动的服务。
        backends = sorted({Path(item.path).name.lower() for item in process.memory_maps() if Path(item.path).name.lower().startswith("ggml-cpu-")}) # 读取实际已加载的模块，而非只检查目录文件名。
        if backends != ["ggml-cpu-x64.dll"] and not (backends == ["ggml-cpu-haswell.dll"] and safe_avx2(ROOT)): # AVX2 后端必须与当前主机实际启用的能力一致。
            raise RuntimeError(name + " 的 CPU 后端不符合 Win7 指令能力配置：" + str(backends)) # 禁止混入 icelake 等 AVX-512 变体。
        rows.append({"service": name, "backends": backends}) # 记录通过验证的进程信息。
    return rows # 将检查证据保存到真机报告。


def tia_planning(): # 验证本次故障涉及的真实业务规划提示，而不只测试简短对话。
    completed = subprocess.run([sys.executable, "-X", "utf8", "-u", "-B", str(ROOT / "tools/verify_tia_planning.py")], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1260) # 覆盖最多两次有效计划校验请求的等待预算。
    output = completed.stdout.decode("utf-8", errors="replace") # 保存真实规划调用的输出。
    if completed.returncode: # 模型、目录或参数校验失败均不能通过。
        raise RuntimeError("研判业务规划检查失败：" + output[-5000:]) # 保留具体底层异常供定位。
    return output[-5000:] # 将模型完成时间和算法选择证据纳入整机报告。


def local_chat():
    result = post("http://127.0.0.1:11434/v1/chat/completions", {
        "model": "qwen3:1.7b", "messages": [{"role": "user", "content": "Return exactly one JSON object: {\"ok\": true}."}],
        "temperature": 0, "max_tokens": 64, "stream": False,
        "response_format": {"type": "json_object"}, "reasoning_effort": "none"})
    if result.get("model") != "qwen3:1.7b" or json.loads(result["choices"][0]["message"]["content"]).get("ok") is not True:
        raise RuntimeError("本机 Qwen 没有返回预期的 JSON 对象")
    return {"model": result["model"], "usage": result.get("usage")}


def local_embedding():
    result = post("http://127.0.0.1:11434/v1/embeddings", {"model": "qwen3-embedding:0.6b", "input": ["A2A offline validation"]})
    vector = result["data"][0]["embedding"]
    if len(vector) != 1024 or not any(vector):
        raise RuntimeError("本机嵌入模型没有返回 1024 维有效向量")
    return {"dimensions": len(vector)}


def weapon_algorithm():
    result = post("http://127.0.0.1:8088/run", {
        "algorithm_id": "weapon_strike_ga_service", "version": "1.0.0", "backend_type": "python_http_service",
        "inputs": {"target_id": "WIN7-VALIDATION", "weapons": [{"weapon_id": 1, "weapon_model": "SIM-CHECK",
            "hit_probability": 0.85, "tnt_kg": 80, "precision_m": 20,
            "min_range_m": 0, "max_range_m": 30000, "available_count": 5}]},
        "params": {"seed": 7}})
    if result.get("ok") is not True or not isinstance(result.get("outputs"), dict):
        raise RuntimeError("武器攻击方案算法调用失败：" + json.dumps(result, ensure_ascii=False))
    if result["outputs"].get("solver_implementation", {}).get("engine") != "native_cpp14":  # 目标机必须实际执行本次更新的正式核心。
        raise RuntimeError("攻击方案接口尚未切换到最新原生算法，请检查部署目录与启动进程")  # 不把旧服务的成功返回当作新版本验收通过。
    return result["outputs"]


def scenario_catalogs():
    from amos_platform.data.scenario_repository import get_scenario, WEAPON_CATALOG
    rows = []
    for scenario_id in ["maritime-convoy-air-defense", "coastal-joint-recon-strike", "air-space-sea-carrier-strike"]:
        scenario = get_scenario(scenario_id)
        stock = scenario.get("asset_ammo") or {}
        if not stock or any(not isinstance(values, dict) or any(int(count) < 0 for count in values.values()) for values in stock.values()):
            raise RuntimeError("剧本库存配置无效：" + scenario_id)
        rows.append({"scenario_id": scenario_id, "inventory": stock})
    if not all(spec.tnt_equivalent_kg > 0 and spec.precision_m > 0 for spec in WEAPON_CATALOG.values()):
        raise RuntimeError("仿真武器目录的当量或精度参数无效")
    return rows


def local_cpp_sdk():
    parent = ROOT / "data/validation"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sdk-check-", dir=parent) as temporary:
        folder = Path(temporary).resolve()
        assert folder.is_relative_to(parent.resolve())
        model = folder / "model"
        executable = ROOT / "sdk/local-onnx/local_model.exe"
        install = subprocess.run([str(executable), "install", str(ROOT / "sdk/local-onnx/numeric-identity-demo.zip"), str(model)],
                                 cwd=ROOT, capture_output=True, timeout=60)
        if install.returncode:
            raise RuntimeError("SDK 模型安装失败：" + install.stderr.decode("utf-8", errors="replace"))
        result = subprocess.run([str(executable), "run", str(model), str(ROOT / "sdk/local-onnx/inputs.json")],
                                cwd=ROOT, capture_output=True, timeout=60)
        if result.returncode:
            raise RuntimeError("SDK 本机推理失败：" + result.stderr.decode("utf-8", errors="replace"))
        output = json.loads(result.stdout.decode("utf-8"))
        if output.get("ok") is not True or output.get("outputs", {}).get("result") != [[1.0, 2.0, 3.0]]:
            raise RuntimeError("SDK 本机推理结果不符：" + str(output))
        return output


def management_page():
    with urllib.request.urlopen("http://127.0.0.1:5000/algolib/algorithms", timeout=15) as response:
        if response.status != 200:
            raise RuntimeError("算法库管理页没有正常响应")
    with urllib.request.urlopen("http://127.0.0.1:5000/algolib-api/algorithms?active_only=false", timeout=15) as response:
        payload = json.load(response)
    rows = payload.get("algorithms", []) if isinstance(payload, dict) else payload
    if not any(row.get("algorithm_id") == "weapon_strike_ga_service" for row in rows):
        raise RuntimeError("算法目录缺少 weapon_strike_ga_service")
    expected = json.loads((ROOT / "config/bundled-algorithms.json").read_text(encoding="utf-8"))
    observed = {(row.get("algorithm_id"), row.get("version"), row.get("backend_type")) for row in rows}
    missing = [row for row in expected if (row["algorithm_id"], row["version"], row["backend_type"]) not in observed]
    if missing:
        raise RuntimeError("算法目录缺少交付版本：" + json.dumps(missing, ensure_ascii=False))
    return {"algorithm_present": True, "expected_entries": len(expected), "observed_entries": len(rows)}


def main() -> int:
    global DESTINATION
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-host", action="store_true")
    parser.add_argument("--host-only", action="store_true",
                        help="Write machine and SDK inventory without running any application checks.")
    parser.add_argument("--report", type=Path, help="Override the JSON output path.")
    args = parser.parse_args()
    default_name = "host-inventory.json" if args.host_only else "win7-machine-check.json"
    DESTINATION = args.report or ROOT / "data/validation" / default_name
    host = host_inventory()
    target = host["is_windows7_sp1_x64"]
    report["is_windows7_sp1_x64"] = target
    report["host_inventory"] = host
    report["windows7_execution_verified"] = False
    if args.host_only or sys.platform != "win32":
        report["scope"] = "host inventory only"
        save()
        print(str(DESTINATION), flush=True)
        return 0 if args.host_only else 1
    save()
    check("Python、原生推理依赖及运行库加载", runtime_imports)
    check("私有兼容库及真实 CPU 模型推理", private_fallbacks)
    check("Arrow 哈希兼容、数据处理与 sklearn 推理", bcrypt_fallbacks) # 真机验收包含本次新增的兼容接口。
    check("本机模型兼容 CPU 后端", model_cpu_backends) # 验证自动选择及基础回退后的实际加载结果。
    check("全套服务、原生 ONNX 与 C++ 调用", lambda: launcher.self_test(verbose=False))
    check("C++ SDK 本进程离线推理", local_cpp_sdk)
    check("本机 Qwen JSON 对话", local_chat)
    check("研判真实模型算法规划", tia_planning) # 覆盖普通短对话无法发现的长提示等待问题。
    check("本机 Qwen 嵌入模型", local_embedding)
    check("算法库管理页及新算法注册", management_page)
    check("武器攻击方案算法实际调用", weapon_algorithm)
    check("三个剧本及武器参数、库存", scenario_catalogs)
    report["functional_checks_passed"] = all(row["ok"] for row in report["checks"])
    report["windows7_execution_verified"] = target and report["functional_checks_passed"]
    report["scope"] = "Windows 7 machine verification" if target else "build-host integration only; not Windows 7 verification"
    save()
    if report["windows7_execution_verified"]:
        print("Win7 SP1 x64 实机检查通过。", flush=True)
    elif report["functional_checks_passed"]:
        print("功能联调通过；当前电脑不是 Win7，本结果不能作为 Win7 实机验收。", flush=True)
    else:
        print("有检查未通过，请查看 JSON 报告与 data/logs。", flush=True)
    print("检查报告：" + str(DESTINATION), flush=True)
    return 0 if report["functional_checks_passed"] and (target or args.build_host) else 1


if __name__ == "__main__":
    raise SystemExit(main())
