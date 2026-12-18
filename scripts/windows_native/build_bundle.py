#!/usr/bin/env python3
"""Build a self-contained Windows x64 CPU bundle on an ONLINE build machine.

Supports Linux cross-building and Windows building using LLVM-MinGW. This file
is never invoked on the offline customer machine. Download/build caches are
external to the package. Windows 7 is explicitly not a supported target.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
MODEL_NAMES = ("qwen3:1.7b", "qwen3-embedding:0.6b")
PYTHON_VERSION = "3.11.9"
COMPILER_VERSION = "20250613"
ORT_VERSION = "1.20.1"
OLLAMA_VERSION = "0.11.4"
TRACK = {"multimodal_feature_fuser", "target_type_classifier", "track_state_updater",
         "trajectory_predictor", "graph_relation_reasoner"}


def run(args, cwd=None, **kwargs):
    print("[run]", subprocess.list2cmdline([str(a) for a in args]), flush=True)
    return subprocess.run([str(a) for a in args], cwd=cwd, check=True, **kwargs)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def download(url, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        print(f"[cached] {dest.name}", flush=True)
        return dest
    print(f"[download] {url}", flush=True)
    partial = dest.with_suffix(dest.suffix + ".partial")
    for attempt in range(3):
        offset = partial.stat().st_size if partial.exists() else 0
        headers = {"User-Agent": "A2A-Windows-Offline-Builder/1"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as response:
                resumed = response.status == 206 and offset > 0
                expected = response.headers.get("Content-Length")
                initial = offset if resumed else 0
                with partial.open("ab" if resumed else "wb") as handle:
                    shutil.copyfileobj(response, handle, length=1024 * 1024)
            if expected and partial.stat().st_size - initial != int(expected):
                raise RuntimeError(f"Incomplete download: {dest.name}")
            partial.replace(dest)
            break
        except Exception:
            if attempt == 2:
                raise
            print(f"[retry {attempt + 1}/3] {dest.name}", flush=True)
            time.sleep(2)
    return dest


def extract(archive, dest):
    dest.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as handle:
            for name in handle.namelist():
                if not (dest / name).resolve().is_relative_to(dest.resolve()):
                    raise RuntimeError(f"Unsafe archive member: {name}")
            handle.extractall(dest)
    else:
        with tarfile.open(archive) as handle:
            handle.extractall(dest, filter="data")


def tree(source, target, ignore=None):
    if not Path(source).is_dir():
        raise RuntimeError(f"Missing asset directory: {source}")
    shutil.copytree(source, target, dirs_exist_ok=True, symlinks=False, ignore=ignore)


def snapshot(output):
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO).decode().split("\0")
    names = {Path(name) for name in tracked if name}
    names.update(path.relative_to(REPO) for path in HERE.rglob("*") if path.is_file())
    for component in ("algorithmrepo", "commander"):
        for folder in (REPO / component / "include/algolib/local", REPO / component / "src/local"):
            names.update(path.relative_to(REPO) for path in folder.rglob("*") if path.is_file())
        for name in ("include/algolib/runtime/portable_package.h", "src/runtime/portable_package.cpp"):
            names.add(Path(component) / name)
    for extra in (REPO / "docs/windows-native-offline.md", REPO / "docs/onnx-local-sdk.md",
                  REPO / "algorithmrepo/include/algolib/runtime/portable_package.h",
                  REPO / "algorithmrepo/src/runtime/portable_package.cpp"):
        if extra.is_file():
            names.add(extra.relative_to(REPO))
    for relative in sorted(names):
        if any(part in {"__pycache__", ".pytest_cache", "node_modules", ".git", "records"} for part in relative.parts):
            continue
        if relative.name.startswith(".env") and relative.name != ".env.example":
            continue
        source = REPO / relative
        if not source.is_file() or relative.suffix in {".pyc", ".log"}:
            continue
        target = output / "app" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    tree(HERE / "payload", output)
    shutil.copy2(HERE / "launcher.py", output / "tools/launcher.py")
    prepare_reference_assets(output)
    print("[snapshot] copied source and clean index; local records, secrets and old bundles excluded", flush=True)


def prepare_reference_assets(output):
    """Restore only representations that exactly match published asset hashes.

    Git normalizes some reference CSV/JSON files from CRLF to LF, while their
    training metadata records the original Windows byte hashes. Do not change
    metadata or weaken the algorithm's integrity checks.
    """
    root = output / "app/algorithmrepo"
    metadata = json.loads((root / "models/federated_fedavg_reference.metadata.json").read_text(encoding="utf-8"))
    records = []
    for key in ("dataset", "final_global_weights"):
        item = metadata[key]
        path = (root / item["path"]).resolve()
        if not path.is_relative_to(root.resolve()):
            raise RuntimeError("Invalid reference asset path.")
        original = sha256(path)
        if original != item["sha256"]:
            data = path.read_bytes().replace(b"\r\n", b"\n")
            candidate = next((value for value in (data, data.replace(b"\n", b"\r\n"))
                              if hashlib.sha256(value).hexdigest() == item["sha256"]), None)
            if candidate is None:
                raise RuntimeError(f"Reference artifact does not match its recorded hash: {path}")
            path.write_bytes(candidate)
        records.append({"path": path.relative_to(output).as_posix(), "source_sha256": original,
                        "delivered_sha256": sha256(path), "recorded_sha256": item["sha256"],
                        "operation": "restore recorded newline representation" if original != item["sha256"] else "verified"})
    write_json(output / "config/reference-assets.json", records)


def service_config(output):
    # PyYAML is only needed on the online builder. It is included in the bundle.
    import yaml
    app = "{root}/app"
    py = "{python}"
    services = []

    def add(name, command, health, ports, cwd=app, env=None, timeout=240, **extra):
        services.append({"name": name, "command": command, "health": health, "ports": ports,
                         "cwd": cwd, "env": env or {}, "timeout": timeout, **extra})

    add("nacos", ["{root}/runtime/jre/bin/java.exe", "-Xms256m", "-Xmx512m", "-Xmn128m",
                  "-Dnacos.standalone=true", "-Dnacos.home={root}/runtime/nacos",
                  "-Dloader.path={root}/runtime/nacos/plugins",
                  "-jar", "{root}/runtime/nacos/target/nacos-server.jar",
                  "--server.port=8848", "--server.address=127.0.0.1",
                  "--spring.config.additional-location=file:{root}/runtime/nacos/conf/",
                  "--logging.config={root}/runtime/nacos/conf/nacos-logback.xml"],
        "http://127.0.0.1:8848/nacos/v1/console/health/readiness", [8848, 9848, 9849],
        cwd="{root}/runtime/nacos")
    add("auth-mock", [py, "-u", "-B", app + "/commander/scripts/auth_mock_server.py"],
        "http://127.0.0.1:8080/health", [8080])
    add("ollama", ["{root}/runtime/ollama/ollama.exe", "serve"],
        "http://127.0.0.1:11434/api/tags", [11434], cwd="{root}/runtime/ollama", timeout=180)
    add("synapserag", [py, "-u", "-B", "-m", "uvicorn", "api_server:app", "--host", "127.0.0.1", "--port", "8000"],
        "http://127.0.0.1:8000/api/health", [8000],
        cwd=app + "/algorithmrepo/services/synapserag", indexed=True, timeout=600)
    mounted = False
    for path in sorted((output / "app/algorithmrepo/examples").glob("*/1.0.0/algorithm_card.yaml")):
        card = yaml.safe_load(path.read_text(encoding="utf-8"))
        if card["backend_type"] != "python_http_service":
            continue
        algorithm_id = card["algorithm_id"]
        runtime = card["machine_spec"]["runtime"]
        from urllib.parse import urlparse
        health = runtime.get("health_endpoint", "")
        parsed = urlparse(health)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or not parsed.port:
            raise RuntimeError(f"Non-local algorithm endpoint: {algorithm_id}: {health}")
        if algorithm_id in TRACK:
            if mounted:
                continue
            mounted = True
            relative = "services/track_threat_algorithms/app/main.py"
            name = "algorithm-track-threat"
        else:
            relative = f"services/{path.parents[1].name}/app/main.py"
            name = "algorithm-" + algorithm_id
        service_root = "algorithmrepo" if (output / "app/algorithmrepo" / relative).is_file() else "commander"
        if not (output / "app" / service_root / relative).is_file():
            continue
        add(name, [py, "-u", "-B", app + f"/{service_root}/" + relative], health,
            [parsed.port], cwd=app + f"/{service_root}", env={"PORT": str(parsed.port)})
    add("algolib", ["{root}/runtime/algolib/algolib_server.exe", "--host", "127.0.0.1", "--port", "8088",
                    "--registry", "{root}/data/algolib/registry.json", "--execution-log", "{root}/data/algolib/executions.jsonl",
                    "--function-catalog", app + "/commander/config/operational_function_catalog.yaml"],
        "http://127.0.0.1:8088/health", [8088], cwd=app + "/commander",
        env={"ALGOLIB_LOCAL_SDK_ZIP": "{root}/sdk/algolib-local-windows-x64.zip"})
    agents = [
        ("tactical-intelligence", "tactical_intelligence_agent.main", 10200, {"TIA_PORT": "10200", "TIA_NACOS_REGISTER": "1"}),
        ("track-threat", None, 8102, {"SERVICE_PORT": "8102", "SERVICE_NAME": "A2A-Agent", "AGENT_ROLE": "track_threat"}),
        ("task-scheduling", "task_scheduling_agent.main", 10201, {"TASK_SCHEDULING_AGENT_PORT": "10201"}),
        ("decision-planning", "decision_planning_agent.main", 10202, {"DECISION_PLANNING_AGENT_PORT": "10202"}),
        ("compliance", "compliance_authorization_agent.main", 10203, {"COMPLIANCE_AUTHORIZATION_AGENT_PORT": "10203"}),
        ("simulation-execution", "execution_control_agent.main", 10204,
         {"EXECUTION_CONTROL_AGENT_ROLE": "simulation_execution", "SIMULATION_EXECUTION_AGENT_PORT": "10204"}),
        ("closed-loop", "closed_loop_agent.main", 10205, {"CLOSED_LOOP_AGENT_PORT": "10205"}),
    ]
    for name, module, port, env in agents:
        command = [py, "-u", "-B", "-m", module] if module else [py, "-u", "-B", "-m", "uvicorn",
                    "track_threat_agent.app.main:app", "--host", "127.0.0.1", "--port", str(port)]
        add("agent-" + name, command, f"http://127.0.0.1:{port}/health", [port], cwd=app + "/commander", env=env)
    add("commander", [py, "-u", "-B", app + "/commander/commander_agent/main.py", "--mode", "remote",
                      "--workflow", "bpel", "--serve-workflow-manager", "--manager-host", "127.0.0.1",
                      "--manager-port", "8021", "--state-dir", "{root}/data/workflows"],
        "http://127.0.0.1:8021/health", [8021], cwd=app + "/commander")
    add("amos", [py, "-u", "-B", "-m", "amos_platform.api.app_factory", "--host", "127.0.0.1", "--port", "5000"],
        "http://127.0.0.1:5000/api/v1/scenarios", [5000], cwd=app + "/amos-platform")
    add("gateway", [py, "-u", "-B", "-m", "commander_gateway", "--host", "127.0.0.1", "--port", "8030"],
        "http://127.0.0.1:8030/gateway/v1/ready", [8030], cwd=app + "/commander")
    for service in services:
        if service["command"][0] == py:
            service["command"][1:1] = ["-X", "utf8"]
    required = ["runtime/python/python.exe", "runtime/jre/bin/java.exe", "runtime/nacos/target/nacos-server.jar",
                "runtime/ollama/ollama.exe", "runtime/algolib/algolib.exe", "runtime/algolib/algolib_server.exe",
                "runtime/algolib/onnxruntime.dll", "app/algorithmrepo/web/dist/index.html",
                "app/algorithmrepo/examples/intent_gaussian_naive_bayes_onnx/1.0.0/model.onnx", "sdk/call_algorithm.exe"]
    # Build and run use the exact same snapshot. Preserve all algorithm cards,
    # while reporting packages that lack runtime services as unavailable.
    ports = [port for service in services for port in service["ports"]]
    if len(ports) != len(set(ports)):
        raise RuntimeError("Duplicate port in generated native service graph.")
    cfg = {"version": "windows-native-cpu-v1", "target": "windows-amd64", "minimum_memory_gib": 15,
           "minimum_available_memory_gib": 8,
           "minimum_free_gib": 5, "tia_use_mock": True,
           "required_algorithms": ["intent_gaussian_naive_bayes_onnx", "intent_gaussian_naive_bayes",
               "conditional_tabular_gan", "federated_fedavg_aggregator", "graph_relation_reasoner", "mission_completion_scorer"],
           "required_files": required, "services": services,
           "limitations": ["Windows 7 is not supported.", "TIA perception mock mode is explicit; Qwen calls remain real.",
                           "Domain accuracy is not established by the synthetic reference models."]}
    write_json(output / "config/deployment.json", cfg)
    return cfg


def make_frontend(output):
    web = output / "app/algorithmrepo/web"
    run(["npm.cmd" if os.name == "nt" else "npm", "ci"], cwd=web)
    run(["npm.cmd" if os.name == "nt" else "npm", "run", "build"], cwd=web)
    shutil.rmtree(web / "node_modules")


def prepare_python(output, cache):
    archive = download(f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip",
                       cache / f"python-{PYTHON_VERSION}-embed-amd64.zip")
    target = output / "runtime/python"
    extract(archive, target)
    if os.name != "nt":
        (target / "python.exe").chmod(0o755)  # WSL interop needs the executable bit.
    (target / "python311._pth").write_text("\n".join([
        "python311.zip", ".", "Lib/site-packages", "../../tools", "../../app/commander",
        "../../app/algorithmrepo/services", "../../app/commander/services", "../../app/amos-platform/src",
        "../../app/algorithmrepo/services/synapserag", "../../app/algorithmrepo/services/synapserag/src",
        "import site", "",
    ]), encoding="utf-8")
    site = target / "Lib/site-packages"
    site.mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "sitecustomize.py", site / "sitecustomize.py")
    wheels = cache / "wheels"
    wheels.mkdir(exist_ok=True)
    profile = cache / ("requirements-" + sha256(HERE / "requirements.txt")[:12] + ".txt")
    shutil.copy2(HERE / "requirements.txt", profile)
    # pip's --platform does not change every PEP 508 environment marker.
    # Resolving Windows wheels under a Linux interpreter can incorrectly pull
    # Linux-only CUDA dependencies. Always resolve with the bundled Windows
    # interpreter (directly on Windows, or via WSL interop on the build host).
    if os.name != "nt" and not Path("/mnt/c/Windows/System32/cmd.exe").is_file():
        raise RuntimeError("Python dependency resolution needs a Windows build machine or WSL Windows interop; --platform alone is insufficient.")
    def winpath(value):
        if not isinstance(value, Path) or os.name == "nt":
            return str(value)
        return subprocess.check_output(["wslpath", "-w", str(value)], text=True).strip()
    def windows_pip(*args):
        return run([target / "python.exe", "-X", "utf8", "-u", "-B", "-m", "pip", "--isolated", *[winpath(arg) for arg in args]])
    run([sys.executable, "-m", "pip", "download", "--no-deps", "--dest", wheels, "pip==25.1.1"])
    extract(next(wheels.glob("pip-25.1.1-*.whl")), site)
    # filterpy only publishes an sdist; build its pure Python wheel on the build
    # machine rather than requiring a compiler/pip on the customer computer.
    run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", wheels, "filterpy==1.4.5"])
    common = ["--only-binary=:all:", "--find-links", wheels]
    if (HERE / "constraints.txt").is_file():
        common += ["--constraint", HERE / "constraints.txt"]
    windows_pip("download", *common, "--no-deps", "--dest", wheels,
                "--index-url", "https://download.pytorch.org/whl/cpu", "torch==2.6.0+cpu", "torchvision==0.21.0+cpu")
    windows_pip("download", *common, "--dest", wheels,
                "-r", profile, "torch==2.6.0+cpu", "torchvision==0.21.0+cpu")
    report_path = cache / "python-install-report.json"
    # Under WSL, pip's per-file move from Windows TEMP to a UNC share is very
    # slow. Install locally on Windows, then transfer a single archive and
    # extract it on the build filesystem. Customer installation never uses WSL.
    staging = None
    install_target = site
    if os.name != "nt":
        staging = subprocess.check_output([str(target / "python.exe"), "-c",
            "import tempfile; print(tempfile.mkdtemp(prefix='a2a-native-build-'))"], text=True).strip()
        install_target = staging + r"\site"
    windows_pip("install", *common, "--no-index", "--no-compile", "--upgrade", "--target", install_target,
                "--report", report_path, "-r", profile, "torch==2.6.0+cpu", "torchvision==0.21.0+cpu")
    if staging:
        archive = staging + r"\site.zip"
        script = ("from pathlib import Path;import sys,zipfile;root=Path(sys.argv[1]);"
                  "z=zipfile.ZipFile(sys.argv[2],'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True);"
                  "[(z.write(p,p.relative_to(root))) for p in root.rglob('*') if p.is_file()];z.close()")
        run([target / "python.exe", "-c", script, install_target, archive])
        local_archive = Path(subprocess.check_output(["wslpath", "-u", archive], text=True).strip())
        extract(local_archive, site)
    windows_pip("check")
    record_python_wheels(output, cache, profile)
    if staging:
        run([target / "python.exe", "-c", "import shutil,sys;shutil.rmtree(sys.argv[1])", staging])


def record_python_wheels(output, cache, profile):
    from packaging.utils import canonicalize_name, parse_wheel_filename
    from packaging.requirements import Requirement
    import email
    installed = {}
    for metadata in (output / "runtime/python/Lib/site-packages").glob("*.dist-info/METADATA"):
        parsed = email.message_from_string(metadata.read_text(encoding="utf-8"))
        installed[canonicalize_name(parsed["Name"])] = parsed["Version"]
    requested = [line.strip() for line in profile.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
    requested += ["torch==2.6.0+cpu", "torchvision==0.21.0+cpu"]
    missing = []
    for line in requested:
        req = Requirement(line)
        version = installed.get(canonicalize_name(req.name))
        if version is None or not req.specifier.contains(version):
            missing.append(line)
    if missing:
        raise RuntimeError(f"Python payload installation is incomplete: {missing}")
    wheels = cache / "wheels"
    chosen = installed
    records = []
    for path in sorted(wheels.glob("*.whl")):
        name, version, _, _ = parse_wheel_filename(path.name)
        if chosen.get(name) == str(version):
            records.append({"file": path.name, "sha256": sha256(path), "size": path.stat().st_size})
    write_json(output / "config/python-wheels.json", records)
    recorded = {parse_wheel_filename(item["file"])[0] for item in records}
    if set(chosen) - recorded:
        raise RuntimeError(f"Runtime distributions without recorded wheels: {sorted(set(chosen) - recorded)}")
    (output / "config/requirements-resolved.txt").write_text(
        "\n".join(f"{name}=={version}" for name, version in sorted(chosen.items())) + "\n", encoding="utf-8")
    shutil.copy2(profile, output / "config/requirements-profile.txt")


def prepare_java_nacos(output, cache):
    java_zip = download("https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.15%2B6/"
                        "OpenJDK17U-jre_x64_windows_hotspot_17.0.15_6.zip", cache / "jre17-windows.zip")
    extract(java_zip, cache / "jre17")
    tree(next((cache / "jre17").glob("jdk*")), output / "runtime/jre")
    nacos_zip = download("https://github.com/alibaba/nacos/releases/download/2.4.3/nacos-server-2.4.3.zip", cache / "nacos-2.4.3.zip")
    extract(nacos_zip, cache / "nacos-extracted")
    tree(cache / "nacos-extracted/nacos", output / "runtime/nacos")
    conf = output / "runtime/nacos/conf/application.properties"
    with conf.open("a", encoding="utf-8") as handle:
        handle.write("\n# A2A native offline loopback-only demonstration profile\n"
                     "server.address=127.0.0.1\nnacos.core.auth.enabled=false\n")
    vc = download("https://aka.ms/vs/17/release/vc_redist.x64.exe", cache / "vc_redist.x64.exe")
    (output / "prerequisites").mkdir(exist_ok=True)
    shutil.copy2(vc, output / "prerequisites/vc_redist.x64.exe")


def prepare_cpp(output, cache):
    ort_zip = download(f"https://github.com/microsoft/onnxruntime/releases/download/v{ORT_VERSION}/"
                      f"onnxruntime-win-x64-{ORT_VERSION}.zip", cache / f"onnxruntime-{ORT_VERSION}.zip")
    extract(ort_zip, cache / "ort")
    ort = cache / "ort" / f"onnxruntime-win-x64-{ORT_VERSION}"
    flavor = "x86_64.zip" if os.name == "nt" else "ubuntu-22.04-x86_64.tar.xz"
    archive_name = f"llvm-mingw-{COMPILER_VERSION}-ucrt-{flavor}"
    compiler_zip = download(f"https://github.com/mstorsjo/llvm-mingw/releases/download/{COMPILER_VERSION}/{archive_name}",
                            cache / archive_name)
    extract(compiler_zip, cache / "compiler")
    compiler = next((cache / "compiler").glob("llvm-mingw-*"))
    suffix = ".exe" if os.name == "nt" else ""
    toolchain = cache / "windows-toolchain.cmake"
    def cm_path(path):
        return str(path).replace("\\", "/")
    toolchain.write_text(
        "set(CMAKE_SYSTEM_NAME Windows)\nset(CMAKE_SYSTEM_PROCESSOR AMD64)\n"
        f'set(CMAKE_C_COMPILER "{cm_path(compiler / "bin" / ("x86_64-w64-mingw32-clang" + suffix))}")\n'
        f'set(CMAKE_CXX_COMPILER "{cm_path(compiler / "bin" / ("x86_64-w64-mingw32-clang++" + suffix))}")\n'
        f'set(CMAKE_RC_COMPILER "{cm_path(compiler / "bin" / ("x86_64-w64-mingw32-windres" + suffix))}")\n'
        "set(CMAKE_EXE_LINKER_FLAGS_INIT \"-static\")\n", encoding="utf-8")
    # A CMake cache belongs to its source snapshot; do not reuse the old
    # build directory or a cache for another output root.
    build = cache / ("algolib-build-" + hashlib.sha256(str(output).encode()).hexdigest()[:12])
    run(["cmake", "-S", output / "app/commander", "-B", build, "-G", "Ninja",
         f"-DCMAKE_TOOLCHAIN_FILE={toolchain}", "-DCMAKE_BUILD_TYPE=Release", "-DALGOLIB_BUILD_TESTS=OFF",
         "-DALGOLIB_WITH_ONNXRUNTIME=ON", f"-DALGOLIB_ONNXRUNTIME_ROOT={ort}",
         f"-DALGOLIB_ONNXRUNTIME_LIBRARY={ort / 'lib/onnxruntime.lib'}",
         "-DYAML_CPP_BUILD_TESTS=OFF", "-DYAML_CPP_BUILD_TOOLS=OFF", "-DYAML_BUILD_SHARED_LIBS=OFF",
         "-DHTTPLIB_USE_OPENSSL_IF_AVAILABLE=OFF", "-DHTTPLIB_USE_ZLIB_IF_AVAILABLE=OFF",
         "-DHTTPLIB_USE_BROTLI_IF_AVAILABLE=OFF"])
    run(["cmake", "--build", build, "--target", "algolib_cli", "algolib_server", "algolib_local", "local_model", "-j", "2"])
    target = output / "runtime/algolib"
    target.mkdir(parents=True, exist_ok=True)
    for name in ("algolib.exe", "algolib_server.exe"):
        shutil.copy2(build / name, target / name)
    for path in (ort / "lib").glob("*.dll"):
        shutil.copy2(path, target / path.name)
    sdk = output / "sdk"
    sdk.mkdir(exist_ok=True)
    for sample in ("call_algorithm", "external_cpp_client"):
        shutil.copy2(HERE / f"payload/sdk/{sample}.cpp", sdk / f"{sample}.cpp")
        run([compiler / "bin" / ("x86_64-w64-mingw32-clang++" + suffix), "-std=c++17", "-O2", "-static",
             sdk / f"{sample}.cpp", "-lwinhttp", "-municode" if sample == "external_cpp_client" else "-mconsole",
             "-o", sdk / f"{sample}.exe"])
    tree(ort / "include", output / "sdk/onnxruntime-headers")
    from package_local_sdk import package_sdk
    package_sdk(output, build, cache, source_root=output / "app")
    for name in ("LICENSE", "ThirdPartyNotices.txt"):
        if (ort / name).exists():
            shutil.copy2(ort / name, target / name)
    licenses = output / "licenses"
    licenses.mkdir(exist_ok=True)
    for name in ("nlohmann_json", "yaml-cpp", "cpp_httplib"):
        for path in (build / "_deps" / (name + "-src")).glob("LICENSE*"):
            if path.is_file():
                shutil.copy2(path, licenses / (name + "-" + path.name))
    if (compiler / "LICENSE.TXT").exists():
        shutil.copy2(compiler / "LICENSE.TXT", licenses / "llvm-mingw-LICENSE.TXT")


def prepare_ollama(output, cache, supplied):
    if supplied:
        source = supplied
    else:
        archive = download(f"https://github.com/ollama/ollama/releases/download/v{OLLAMA_VERSION}/ollama-windows-amd64.zip",
                           cache / f"ollama-{OLLAMA_VERSION}-windows.zip")
        extract(archive, cache / "ollama")
        source = cache / "ollama"
    def ignore(directory, names):
        return [name for name in names if name.startswith(("cuda", "rocm")) or name in {"vulkan", "unins000.exe", "ollama app.exe"}]
    tree(source, output / "runtime/ollama", ignore=ignore)
    if not (output / "runtime/ollama/ollama.exe").is_file():
        raise RuntimeError("Ollama archive does not contain ollama.exe at its root.")


def prepare_hf(output, supplied):
    target = output / "models/huggingface/hub"
    if supplied:
        source = supplied / "models--sentence-transformers--paraphrase-MiniLM-L6-v2"
        tree(source, target / source.name)
    else:
        from huggingface_hub import snapshot_download
        snapshot_download("sentence-transformers/paraphrase-MiniLM-L6-v2", cache_dir=str(target),
                          ignore_patterns=["onnx/*", "openvino/*", "*.h5", "*.ot", "*.msgpack"])
    model_dir = target / "models--sentence-transformers--paraphrase-MiniLM-L6-v2"
    if not list(model_dir.glob("snapshots/*/config.json")):
        raise RuntimeError("Missing MiniLM snapshot/config.json")
    compact_hf(output)
    import tiktoken
    # Token-counting also has downloadable assets, independent of HF/Ollama.
    previous = os.environ.get("TIKTOKEN_CACHE_DIR")
    os.environ["TIKTOKEN_CACHE_DIR"] = str(output / "models/tiktoken")
    try:
        for name in ("cl100k_base", "o200k_base"):
            tiktoken.get_encoding(name)
    finally:
        if previous is None:
            os.environ.pop("TIKTOKEN_CACHE_DIR", None)
        else:
            os.environ["TIKTOKEN_CACHE_DIR"] = previous


def compact_hf(output):
    model_dir = output / "models/huggingface/hub/models--sentence-transformers--paraphrase-MiniLM-L6-v2"
    # Windows cache layout also supports physical files in snapshots. Avoid
    # Linux symlinks and duplicate blob+snapshot copies inside a ZIP archive.
    for path in (model_dir / "snapshots").rglob("*"):
        if path.is_symlink():
            temporary = path.with_name(path.name + ".materialized")
            shutil.copyfile(path, temporary)
            path.unlink()
            temporary.replace(path)
    for safe in (model_dir / "snapshots").glob("*/model.safetensors"):
        (safe.parent / "pytorch_model.bin").unlink(missing_ok=True)
    shutil.rmtree(model_dir / "blobs", ignore_errors=True)


def copy_ollama_models(source, output):
    target = output / "models/ollama"
    for model in MODEL_NAMES:
        relative = Path("manifests/registry.ollama.ai/library") / model.replace(":", "/")
        manifest_path = source / relative
        if not manifest_path.is_file():
            raise RuntimeError(f"Missing {model}; prefetch it on the build machine first.")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for layer in [manifest["config"], *manifest["layers"]]:
            blob = Path("blobs") / layer["digest"].replace(":", "-")
            path = source / blob
            if not path.is_file() or path.stat().st_size != layer["size"] or sha256(path) != layer["digest"].split(":")[1]:
                raise RuntimeError(f"Missing/corrupt {model} blob: {blob}")
            (target / blob).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target / blob)
        (target / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(manifest_path, target / relative)


def assert_windows_pe(path):
    with path.open("rb") as handle:
        if handle.read(2) != b"MZ":
            raise RuntimeError(f"Not a Windows executable: {path}")
        handle.seek(0x3C)
        offset = int.from_bytes(handle.read(4), "little")
        handle.seek(offset)
        if handle.read(4) != b"PE\0\0" or handle.read(2) != b"\x64\x86":
            raise RuntimeError(f"Not an AMD64 PE image: {path}")


def seal(output):
    if (output / "data/installed.json").exists():
        raise RuntimeError("Seal a clean publisher directory, not a used customer/test installation.")
    cfg = json.loads((output / "config/deployment.json").read_text(encoding="utf-8"))
    hf = output / "models/huggingface/hub/models--sentence-transformers--paraphrase-MiniLM-L6-v2"
    reference = hf / "refs/main"
    if not reference.is_file():
        raise RuntimeError("Cannot seal without the offline MiniLM revision reference.")
    revision = reference.read_text(encoding="utf-8").strip()
    if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
        raise RuntimeError("Invalid MiniLM revision reference.")
    snapshot_dir = hf / "snapshots" / revision
    model_file = "model.safetensors" if (snapshot_dir / "model.safetensors").is_file() else "pytorch_model.bin"
    model_files = [reference, *[snapshot_dir / name for name in (
        "config.json", "modules.json", "tokenizer.json", "tokenizer_config.json",
        "sentence_bert_config.json", "1_Pooling/config.json", model_file)]]
    for encoding in ("cl100k_base", "o200k_base"):
        url = f"https://openaipublic.blob.core.windows.net/encodings/{encoding}.tiktoken"
        model_files.append(output / "models/tiktoken" / hashlib.sha1(url.encode()).hexdigest())
    cfg["required_files"] = sorted(set(cfg["required_files"]) | {p.relative_to(output).as_posix() for p in model_files})
    write_json(output / "config/deployment.json", cfg)
    for relative in cfg["required_files"]:
        if not (output / relative).is_file():
            raise RuntimeError(f"Cannot seal an incomplete package: {relative}")
        if Path(relative).suffix in {".exe", ".dll"}:
            assert_windows_pe(output / relative)
    # Verify the model blobs as well, including after a USB/disk copy.
    for model in MODEL_NAMES:
        path = output / "models/ollama/manifests/registry.ollama.ai/library" / model.replace(":", "/")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        for layer in [manifest["config"], *manifest["layers"]]:
            blob = output / "models/ollama/blobs" / layer["digest"].replace(":", "-")
            if sha256(blob) != layer["digest"].split(":")[1]:
                raise RuntimeError(f"Invalid model blob: {blob}")
    records = []
    for path in sorted(output.rglob("*")):
        relative = path.relative_to(output)
        if (not path.is_file() or relative.parts[0] == "data" or "__pycache__" in relative.parts
                or path.suffix in {".pyc", ".pyo"} or relative.name in {"manifest.json", "build-status.json"}):
            continue
        records.append({"path": relative.as_posix(), "size": path.stat().st_size, "sha256": sha256(path)})
    write_json(output / "manifest.json", {"schema_version": 1, "target": "windows-amd64",
               "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
               "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip(),
               "files": records})
    write_json(output / "build-status.json", {"assembled": True, "windows_acceptance": "pending",
               "note": "Run Install.cmd and Start.cmd on a clean disconnected Windows PC before customer acceptance."})
    print(f"[assembled] {output} ({len(records)} verified payload files). Windows acceptance is still required.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "build", "assemble", "seal", "zip"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=REPO / ".windows-build")
    parser.add_argument("--ollama-runtime", type=Path)
    parser.add_argument("--ollama-models", type=Path)
    parser.add_argument("--hf-hub-cache", type=Path)
    args = parser.parse_args()
    output, cache = args.output.resolve(), args.cache.resolve()
    if output == REPO or output in REPO.parents or REPO.is_relative_to(output):
        parser.error("Output must not contain the source repository.")
    if args.action in {"prepare", "build"}:
        if output.exists():
            parser.error("Output already exists; choose a fresh directory to preserve previous builds.")
        output.mkdir(parents=True)
        cache.mkdir(parents=True, exist_ok=True)
        snapshot(output)
        service_config(output)
        make_frontend(output)
        write_json(output / "build-status.json", {"assembled": False, "windows_acceptance": "pending"})
    if args.action in {"build", "assemble"}:
        if not (output / "config/deployment.json").is_file():
            raise RuntimeError("Run prepare first; assemble only resumes an existing prepared package.")
        prepare_python(output, cache)
        prepare_java_nacos(output, cache)
        prepare_cpp(output, cache)
        prepare_ollama(output, cache, args.ollama_runtime)
        prepare_hf(output, args.hf_hub_cache)
        if not args.ollama_models:
            raise RuntimeError("Pass --ollama-models with a prepopulated model store; see tools/prefetch_models.py.")
        copy_ollama_models(args.ollama_models, output)
        seal(output)
    if args.action == "seal":
        seal(output)
    if args.action == "zip":
        if not (output / "manifest.json").is_file():
            raise RuntimeError("Refusing to archive an unsealed/incomplete release.")
        archive = output.with_suffix(".zip")
        if archive.exists():
            raise RuntimeError(f"Archive already exists: {archive}")
        if (output / "data/installed.json").exists():
            raise RuntimeError("Archive a clean publisher directory, not a used installation.")
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        names = [item["path"] for item in manifest["files"]] + ["manifest.json", "build-status.json"]
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as handle:
            for name in sorted(names):
                relative = Path(name)
                path = (output / relative).resolve()
                if not path.is_relative_to(output) or relative.parts[0] == "data":
                    raise RuntimeError(f"Invalid release manifest path: {name}")
                handle.write(path, Path(output.name) / relative)
        checksum = sha256(archive)
        archive.with_suffix(".zip.sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
        print(f"[archive] {archive}\nSHA256: {checksum}", flush=True)


if __name__ == "__main__":
    main()
