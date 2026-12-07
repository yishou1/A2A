import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "release/win7-overlay/tools/verify_win7_machine.py"


@pytest.fixture
def verifier(monkeypatch):
    # Host inventory runs without the application launcher.
    monkeypatch.setitem(sys.modules, "launcher", ModuleType("launcher"))
    spec = importlib.util.spec_from_file_location("win_verifier", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("version,build,product,expected", [
    ((6, 1, 7601), 7601, 1, "Windows 7"),
    ((6, 1, 7601), 7601, 3, "Windows Server"),
    ((10, 0, 19041), 19045, 1, "Windows 10"),
    ((10, 0, 22621), 22631, 1, "Windows 11"),
    ((10, 0, 20348), 20348, 3, "Windows Server"),
])
def test_workstation_and_server_versions(verifier, version, build, product, expected):
    info = SimpleNamespace(platform_version=version, product_type=product)
    assert verifier.workstation_family(info, build) == expected


@pytest.mark.parametrize("product,service_pack,process_bits,expected", [
    (1, 1, 64, True), (3, 1, 64, False), (1, 0, 64, False), (1, 1, 32, False),
])
def test_win7_target_requires_sp1_x64_workstation(verifier, monkeypatch, product,
                                                  service_pack, process_bits, expected):
    def missing_key(*args):
        raise FileNotFoundError

    registry = SimpleNamespace(OpenKey=missing_key, HKEY_LOCAL_MACHINE=0, KEY_READ=1,
                               KEY_WOW64_32KEY=2, KEY_WOW64_64KEY=4)
    monkeypatch.setitem(sys.modules, "winreg", registry)
    version = SimpleNamespace(platform_version=(6, 1, 7601), service_pack_major=service_pack,
                              product_type=product)
    monkeypatch.setattr(verifier, "sys", SimpleNamespace(platform="win32", getwindowsversion=lambda: version))
    monkeypatch.setattr(verifier, "platform", SimpleNamespace(system=lambda: "Windows", machine=lambda: "AMD64"))
    monkeypatch.setattr(verifier, "ctypes", SimpleNamespace(c_void_p=None, sizeof=lambda _: process_bits // 8))
    assert verifier.host_inventory()["is_windows7_sp1_x64"] is expected


def test_inventory_only_keeps_execution_unverified(verifier, monkeypatch, tmp_path):
    def unexpected(*args):
        pytest.fail("Host inventory ran a functional check")

    output = tmp_path / "inventory.json"
    monkeypatch.setattr(verifier, "check", unexpected)
    monkeypatch.setattr(verifier, "host_inventory", lambda: {"is_windows7_sp1_x64": True})
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--host-only", "--report", str(output)])
    assert verifier.main() == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["is_windows7_sp1_x64"] is True
    assert report["windows7_execution_verified"] is False
    assert report["scope"] == "host inventory only"
    assert report["checks"] == []
