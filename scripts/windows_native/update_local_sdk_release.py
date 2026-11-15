"""Update an existing stopped fixed release, preserving its application repairs and data.

Only the ONNX delivery feature and its build inputs are copied. This does not
replace the release's scenario/workflow sources with the older source checkout.
Builds and packages artifacts; does not run services, models or tests.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import zipfile
from pathlib import Path

from package_local_sdk import package_sdk

REPO = Path(__file__).resolve().parents[2]


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def update(bundle: Path, build: Path, cache: Path) -> dict:
    process_dir = bundle / "data/processes"
    if process_dir.exists() and any(process_dir.iterdir()):
        raise RuntimeError("Run Stop.cmd before updating this installation")
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    before = {x["path"]: x for x in manifest["files"]}
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = bundle / "data/local-sdk-updates" / stamp
    backup.mkdir(parents=True)
    paths = []
    relative_sources = []
    for component in ("algorithmrepo", "commander"):
        relative_sources += [f"{component}/CMakeLists.txt", f"{component}/src/server/http_server.cpp",
            f"{component}/include/algolib/server/http_server.h",
            f"{component}/include/algolib/runtime/portable_package.h",
            f"{component}/src/runtime/portable_package.cpp"]
        for folder in ("src/local", "include/algolib/local"):
            relative_sources.extend(p.relative_to(REPO).as_posix()
                for p in (REPO / component / folder).rglob("*") if p.is_file())
    relative_sources += ["algorithmrepo/web/src/api/client.ts",
        "algorithmrepo/web/src/features/algorithms/AlgorithmDetailPage.tsx",
        "amos-platform/src/amos_platform/api/algolib_console.py", "docs/onnx-local-sdk.md",
        "docs/onnx-offline-delivery-proposal.md", "scripts/windows_native/build_bundle.py",
        "scripts/windows_native/package_local_sdk.py", "scripts/windows_native/update_local_sdk_release.py",
        "scripts/windows_native/payload/sdk/BuildLocalExample.cmd"]
    mapping = {"app/" + name: REPO / name for name in relative_sources}
    mapping.update({"app/algorithmrepo/web/dist/" + p.relative_to(REPO / "algorithmrepo/web/dist").as_posix(): p
        for p in (REPO / "algorithmrepo/web/dist").rglob("*") if p.is_file()})
    for name in ("algolib.exe", "algolib_server.exe"):
        mapping["runtime/algolib/" + name] = build / name

    def save(name: str) -> None:
        target = bundle / name
        paths.append((name, target.exists()))
        if target.exists():
            dest = backup / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, dest)

    try:
        for name, source in mapping.items():
            save(name)
            target = bundle / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        for name in ("manifest.json", "build-status.json", "config/deployment.json", "修复版本说明.md", "README.txt"):
            save(name)
        cfg = json.loads((bundle / "config/deployment.json").read_text(encoding="utf-8-sig"))
        service = next(s for s in cfg["services"] if s["name"] == "algolib")
        service.setdefault("env", {})["ALGOLIB_LOCAL_SDK_ZIP"] = "{root}/sdk/algolib-local-windows-x64.zip"
        cfg["required_files"] = sorted(set(cfg["required_files"]) | {
            "sdk/algolib-local-windows-x64.zip", "sdk/local-onnx/algolib_local.dll",
            "sdk/local-onnx/local_model.exe"})
        write_json(bundle / "config/deployment.json", cfg)
        sdk_before = [p for p in (bundle / "sdk/local-onnx").rglob("*") if p.is_file()]
        sdk_archive = bundle / "sdk/algolib-local-windows-x64.zip"
        if sdk_archive.exists(): sdk_before.append(sdk_archive)
        for path in sdk_before:
            save(path.relative_to(bundle).as_posix())
        archive = package_sdk(bundle, build, cache)
        saved_names = {name for name, _ in paths}
        for path in [archive, *(p for p in (bundle / "sdk/local-onnx").rglob("*") if p.is_file())]:
            name = path.relative_to(bundle).as_posix()
            if name not in saved_names: paths.append((name, False))
        notes = (bundle / "修复版本说明.md").read_text(encoding="utf-8-sig")
        addition = """

## 2026-10-16：ONNX 下载与 C++ 本地 SDK v1

- 新增 ONNX 完整模型 ZIP 下载与包清单接口。
- 新增 Windows x64 CPU C ABI/C++ 本地 SDK、导入库、命令行和接入说明。
- 算法详情页提供模型包和 SDK 下载按钮。
- SDK 包内包含 ONNX Runtime 与 app-local VC 运行库；无需安装完整算法库。
- SDK 和前端构建已完成，本次未执行自动化测试或断网运行验收。
- 原 2026-10-15 场景修复继续保留；原验证记录对应此前版本。

甲方接入说明：sdk/local-onnx/README.md。
可单独交付：sdk/algolib-local-windows-x64.zip。
"""
        if "ONNX 下载与 C++ 本地 SDK v1" not in notes:
            (bundle / "修复版本说明.md").write_text(notes + addition, encoding="utf-8")
        readme = (bundle / "README.txt").read_text(encoding="utf-8-sig")
        if "sdk/local-onnx/README.md" not in readme:
            (bundle / "README.txt").write_text(readme + "\nONNX 本地 SDK：sdk/local-onnx/README.md\n"
                "模型下载与本地运行：算法详情页的两个下载按钮。\n", encoding="utf-8")
        status = json.loads((bundle / "build-status.json").read_text(encoding="utf-8-sig"))
        status["local_onnx_sdk"] = {"version": "1.0.0", "build": "passed", "runtime_acceptance": "not_run"}
        write_json(bundle / "build-status.json", status)
        names = set(before) | set(mapping) | {"config/deployment.json", "修复版本说明.md", "README.txt"}
        names.update(p.relative_to(bundle).as_posix() for p in (bundle / "sdk/local-onnx").rglob("*") if p.is_file())
        names.add(archive.relative_to(bundle).as_posix())
        after = dict(before)
        for name in sorted(names - set(before) | set(mapping) | {"config/deployment.json", "修复版本说明.md", "README.txt"}):
            path = bundle / name
            after[name] = {"path": name, "size": path.stat().st_size, "sha256": digest(path)}
        # SDK files may be regenerated on a repeat update; refresh all of them.
        for path in [archive, *(p for p in (bundle / "sdk/local-onnx").rglob("*") if p.is_file())]:
            name = path.relative_to(bundle).as_posix()
            after[name] = {"path": name, "size": path.stat().st_size, "sha256": digest(path)}
        changes = [{"path": name, "original_sha256": before.get(name, {}).get("sha256"),
                    "patched_sha256": row["sha256"]}
                   for name, row in sorted(after.items()) if before.get(name, {}).get("sha256") != row["sha256"]]
        manifest["files"] = [after[name] for name in sorted(after)]
        manifest["release_id"] = "windows-native-cpu-fixed-20261016-onnx-v1"
        manifest["repackaged_at_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        manifest.setdefault("local_repairs", []).append({"at_utc": manifest["repackaged_at_utc"],
            "reason": "Portable ONNX model download and Windows C++ local SDK v1; built, runtime acceptance pending",
            "changes": changes})
        write_json(manifest_path, manifest)
        write_json(backup / "update.json", {"release_id": manifest["release_id"], "changes": changes,
            "runtime_acceptance": "not_run", "rollback_files": paths})
        return manifest
    except Exception:
        for name, existed in reversed(paths):
            target = bundle / name
            if existed: shutil.copy2(backup / name, target)
            else: target.unlink(missing_ok=True)
        raise


def archive_release(bundle: Path, destination: Path, manifest: dict) -> None:
    if destination.exists():
        raise RuntimeError("Archive already exists; choose a new destination")
    partial = destination.with_suffix(destination.suffix + ".partial")
    names = sorted([x["path"] for x in manifest["files"]] + ["manifest.json", "build-status.json"])
    expected = {x["path"]: x["sha256"] for x in manifest["files"]}
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as z:
            for name in names:
                relative = Path(name)
                if relative.is_absolute() or ".." in relative.parts or relative.parts[0] == "data":
                    raise RuntimeError("Unsafe release manifest path")
                path = bundle / relative
                # Check bytes while packaging, so a modified installation cannot
                # silently publish stale manifest hashes or local runtime records.
                h = hashlib.sha256()
                with path.open("rb") as source, z.open(destination.stem + "/" + name, "w", force_zip64=True) as target:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        h.update(block); target.write(block)
                if name in expected and h.hexdigest() != expected[name]:
                    raise RuntimeError("Release payload changed outside this update: " + name)
        partial.replace(destination)
        checksum = digest(destination)
        destination.with_suffix(".zip.sha256").write_text(f"{checksum}  {destination.name}\n", encoding="ascii")
        print(json.dumps({"archive": str(destination), "size": destination.stat().st_size,
                          "sha256": checksum}, ensure_ascii=False), flush=True)
    except Exception:
        partial.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    manifest = update(bundle, args.build.resolve(), args.cache.resolve())
    print(json.dumps({"updated": str(bundle), "release_id": manifest["release_id"]}, ensure_ascii=False), flush=True)
    if args.archive:
        archive_release(bundle, args.archive.resolve(), manifest)
