import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("algorithmrepo", "commander")
METADATA = Path("models/federated_fedavg_reference.metadata.json")
IMPLEMENTATION = Path("services/a2a_algorithms_common/federated_fedavg.py")
GENERATOR = Path("scripts/run_federated_fedavg_reference.py")


def lf_bytes(path):
    return path.read_bytes().replace(b"\r\n", b"\n")


def load_implementation(package):
    spec = importlib.util.spec_from_file_location(f"fedavg_reference_{package}", ROOT / package / IMPLEMENTATION)
    implementation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(implementation)
    return implementation


def test_public_fedavg_copies_share_verified_reference_metadata():
    left, right = (ROOT / name for name in PACKAGES)
    for relative in (IMPLEMENTATION, GENERATOR):
        assert lf_bytes(left / relative) == lf_bytes(right / relative)
    first = json.loads((left / METADATA).read_bytes())
    second = json.loads((right / METADATA).read_bytes())
    assert first == second
    assert first["implementation_sha256"] == hashlib.sha256(lf_bytes(left / IMPLEMENTATION)).hexdigest()
    assert first["experiment_script_sha256"] == hashlib.sha256(lf_bytes(left / GENERATOR)).hexdigest()


@pytest.mark.parametrize("package", PACKAGES)
@pytest.mark.parametrize("line_ending", (b"\n", b"\r\n"), ids=("lf", "crlf"))
def test_public_fedavg_integrity_preserves_content_checks(package, line_ending, monkeypatch, tmp_path):
    packaged_root = ROOT / package
    implementation = load_implementation(package)
    assert implementation.implementation_loaded()

    metadata = json.loads((packaged_root / METADATA).read_bytes())
    artifacts = {}
    for field in ("dataset", "final_global_weights"):
        relative = metadata[field]["path"]
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        content = lf_bytes(packaged_root / relative).replace(b"\n", line_ending)
        target.write_bytes(content)
        artifacts[field] = (target, content)

    (tmp_path / METADATA).write_text(json.dumps(metadata), encoding="utf-8")
    monkeypatch.setattr(implementation, "_root", lambda: tmp_path)
    implementation.load_reference_metadata.cache_clear()
    assert implementation.implementation_loaded()

    for target, content in artifacts.values():
        target.write_bytes(content + b" ")
        assert not implementation.implementation_loaded()
        target.write_bytes(content)
    assert implementation.implementation_loaded()

    # Legacy manifests describe the exact original byte sequence.
    for field, (_, content) in artifacts.items():
        metadata[field].pop("sha256_format")
        metadata[field]["sha256"] = hashlib.sha256(content).hexdigest()
    (tmp_path / METADATA).write_text(json.dumps(metadata), encoding="utf-8")
    implementation.load_reference_metadata.cache_clear()
    assert implementation.implementation_loaded()
    dataset, content = artifacts["dataset"]
    different = b"\r\n" if line_ending == b"\n" else b"\n"
    dataset.write_bytes(content.replace(line_ending, different))
    assert not implementation.implementation_loaded()
