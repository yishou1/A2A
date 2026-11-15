"""Assemble the standalone Windows SDK using already-built binaries (no inference)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


def _extract_cab(archive: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/expand.exe"),
                        str(archive), "-F:*", str(target)], check=True, stdout=subprocess.DEVNULL)
    else:
        subprocess.run(["bsdtar", "-xf", str(archive), "-C", str(target)], check=True)


def _crt(cache: Path) -> tuple[Path, Path]:
    """Extract Microsoft's app-local redistributables from the cached official installer."""
    work = cache / "local-sdk-mscrt"
    minimum = work / "minimum"
    license_file = work / "Microsoft-Visual-C++-license.rtf"
    if (minimum / "msvcp140_1.dll_amd64").is_file() and license_file.is_file():
        return minimum, license_file
    raw = (cache / "vc_redist.x64.exe").read_bytes()
    work.mkdir(parents=True, exist_ok=True)
    cabinets = []
    start = 0
    while True:
        offset = raw.find(b"MSCF", start)
        if offset < 0:
            break
        start = offset + 4
        if offset + 12 > len(raw):
            continue
        size = struct.unpack_from("<I", raw, offset + 8)[0]
        if 36 <= size <= len(raw) - offset:
            cab = work / f"embedded-{len(cabinets)}.cab"
            cab.write_bytes(raw[offset:offset + size])
            cabinets.append(cab)
    if len(cabinets) != 2:
        raise RuntimeError("Unsupported VC redistributable container layout")
    ux, payload = work / "ux", work / "payload"
    _extract_cab(cabinets[0], ux)
    _extract_cab(cabinets[1], payload)
    manifest = ET.parse(ux / "0")
    source = None
    for node in manifest.iter():
        if not node.tag.endswith("Payload"):
            continue
        name = node.get("FilePath", "").replace("\\", "/").lower()
        if name.endswith("vcruntimeminimum_amd64/cab1.cab"):
            source = node.get("SourcePath")
        if name == "license.rtf":
            shutil.copy2(ux / node.attrib["SourcePath"], license_file)
    if not source or not license_file.is_file():
        raise RuntimeError("VC runtime files or redistribution license not found")
    _extract_cab(payload / source, minimum)
    return minimum, license_file


def _sample(sdk: Path, source: Path) -> None:
    """Include a transparent numeric Identity example, not a trained business model."""
    files = {
        "model.onnx": (source / "algorithmrepo/tests/fixtures/onnx_float_mapping_identity.onnx").read_bytes(),
        "algorithm_card.yaml": b"""algorithm_id: numeric_identity_demo
version: 1.0.0
display_name: Numeric Identity SDK Example
backend_type: onnx
status: draft
task_family: numeric_example
modalities: {input: [numeric], output: [numeric]}
capabilities: [numeric_identity]
agent_card:
  summary: Identity demonstration; returns the three input values unchanged.
  when_to_use: [Learning the local SDK]
  when_not_to_use: [A trained prediction model is required]
  input_description: Three numeric values.
  output_description: The same three values.
machine_spec:
  input_schema_ref: input.schema.json
  output_schema_ref: output.schema.json
  tensor_contract_ref: tensor_contract.yaml
  runtime: {backend_type: onnx, model_uri: model.onnx, execution_provider: cpu}
  preprocess: {config_uri: preprocess.yaml}
  postprocess: {config_uri: postprocess.yaml}
""",
        "tensor_contract.yaml": b"inputs:\n  - {name: features, dtype: float32, shape: [1, 3]}\noutputs:\n  - {name: echo, dtype: float32, shape: [1, 3]}\n",
        "preprocess.yaml": b"type: json_to_tensor_map\nmappings:\n  - {json_path: $.features, tensor_name: features}\n",
        "postprocess.yaml": b"type: raw_tensor_to_json\noutputs:\n  - {tensor_name: echo, json_path: $.result}\n",
    }
    for filename, key in [("input.schema.json", "features"), ("output.schema.json", "result")]:
        values = {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}}
        if key == "result":
            values = {"type": "array", "minItems": 1, "maxItems": 1, "items": values}
        files[filename] = json.dumps({"type": "object", "required": [key], "additionalProperties": False,
            "properties": {key: values}}).encode()
    manifest = {"format": "algolib.onnx-package.v1", "algorithm_id": "numeric_identity_demo",
        "version": "1.0.0", "backend_type": "onnx", "execution_provider": "cpu",
        "runtime": {"sdk_abi": 1, "onnxruntime_build": "1.20.1"}, "card": "algorithm_card.yaml",
        "files": [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                  for name, data in sorted(files.items())]}
    files["portable-manifest.json"] = json.dumps(manifest, indent=2).encode()
    # Match the portable reader's deliberately small ZIP profile: stored UTF-8 entries.
    # zipfile omits the UTF-8 flag for ASCII names, so write the matching headers directly.
    import binascii
    body, central = bytearray(), bytearray()
    for name, data in sorted(files.items()):
        encoded = name.encode(); crc = binascii.crc32(data); size = len(data); offset = len(body)
        body += struct.pack("<I5H3I2H", 0x04034B50, 20, 0x800, 0, 0, 33, crc, size, size, len(encoded), 0)
        body += encoded + data
        central += struct.pack("<I6H3I5H2I", 0x02014B50, 20, 20, 0x800, 0, 0, 33, crc, size, size,
                               len(encoded), 0, 0, 0, 0, 0, offset) + encoded
    offset = len(body); body += central
    body += struct.pack("<I4H2IH", 0x06054B50, 0, 0, len(files), len(files), len(central), offset, 0)
    (sdk / "numeric-identity-demo.zip").write_bytes(body)
    (sdk / "inputs.json").write_text('{"features":[1,2,3]}\n', encoding="utf-8")


def package_sdk(bundle: Path, build: Path, cache: Path, source_root: Path | None = None) -> Path:
    source = source_root or Path(__file__).resolve().parents[2]
    sdk = bundle / "sdk/local-onnx"
    sdk.mkdir(parents=True, exist_ok=True)
    for name in ("algolib_local.dll", "local_model.exe"):
        shutil.copy2(build / name, sdk / name)
    for name in ("onnxruntime.dll", "onnxruntime_providers_shared.dll"):
        shutil.copy2(bundle / "runtime/algolib" / name, sdk / name)
    for name in ("algolib_local.h", "algolib_local.hpp"):
        shutil.copy2(source / "algorithmrepo/include/algolib/local" / name, sdk / name)
    shutil.copy2(source / "algorithmrepo/src/local/local_example.cpp", sdk / "local_example.cpp")
    shutil.copy2(source / "docs/onnx-local-sdk.md", sdk / "README.md")
    shutil.copy2(source / "scripts/windows_native/payload/sdk/BuildLocalExample.cmd", sdk / "BuildLocalExample.cmd")
    exports = ["alm_sdk_version", "alm_download_model", "alm_install_model", "alm_open_model",
               "alm_predict_json", "alm_close_model", "alm_free_string"]
    definition = sdk / "algolib_local.def"
    definition.write_text("LIBRARY algolib_local.dll\nEXPORTS\n" + "\n".join(exports) + "\n", encoding="ascii")
    suffix = ".exe" if os.name == "nt" else ""
    dlltool = next((cache / "compiler").glob(f"llvm-mingw-*/bin/llvm-dlltool{suffix}"))
    subprocess.run([str(dlltool), "-m", "i386:x86-64", "-d", str(definition),
                    "-l", str(sdk / "algolib_local.lib")], check=True)
    mingw_lib = build / "libalgolib_local.dll.a"
    if mingw_lib.exists():
        shutil.copy2(mingw_lib, sdk / mingw_lib.name)
    licenses = sdk / "licenses"
    licenses.mkdir(exist_ok=True)
    compiler_license = next((cache / "compiler").glob("llvm-mingw-*/LICENSE.TXT"))
    shutil.copy2(compiler_license, licenses / "llvm-mingw-LICENSE.TXT")
    ort = cache / "ort/onnxruntime-win-x64-1.20.1"
    for name in ("LICENSE", "ThirdPartyNotices.txt"):
        shutil.copy2(ort / name, licenses / f"ONNXRuntime-{name}")
    for dep in ("nlohmann_json", "yaml-cpp", "cpp_httplib"):
        dep_source = build / "_deps" / (dep + "-src")
        if not dep_source.exists():
            dep_source = cache / "algolib-build/_deps" / (dep + "-src")
        for path in dep_source.glob("LICENSE*"):
            shutil.copy2(path, licenses / f"{dep}-{path.name}")
    crt, license_file = _crt(cache)
    for path in crt.glob("*.dll_amd64"):
        shutil.copy2(path, sdk / path.name.removesuffix("_amd64"))
    shutil.copy2(license_file, licenses / license_file.name)
    _sample(sdk, source)
    files = [{"path": p.relative_to(sdk).as_posix(), "size": p.stat().st_size,
              "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
             for p in sorted(sdk.rglob("*")) if p.is_file() and p.name != "sdk-manifest.json"]
    (sdk / "sdk-manifest.json").write_text(json.dumps({"version": "1.0.0", "abi": 1,
        "platform": "windows-x64-cpu", "onnxruntime": "1.20.1", "files": files}, indent=2), encoding="utf-8")
    archive = bundle / "sdk/algolib-local-windows-x64.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(sdk.rglob("*")):
            if path.is_file(): z.write(path, path.relative_to(sdk).as_posix())
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    print(package_sdk(args.bundle.resolve(), args.build.resolve(), args.cache.resolve()))
