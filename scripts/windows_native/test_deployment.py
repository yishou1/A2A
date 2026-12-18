"""Release control checks; no application services or external network used."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = load("native_launcher", "launcher.py")
builder = load("native_builder", "build_bundle.py")


class DeploymentChecks(unittest.TestCase):
    def test_environment_does_not_leak_developer_settings(self):
        with patch.dict(os.environ, {"AZURE_OPENAI_API_KEY": "secret", "HTTPS_PROXY": "bad",
                                     "PYTHONPATH": "bad", "ENABLE_LLM": "false"}):
            env = launcher.environment({"tia_use_mock": True})
        for name in ("AZURE_OPENAI_API_KEY", "HTTPS_PROXY", "PYTHONPATH"):
            self.assertNotIn(name, env)
        self.assertEqual(env["ENABLE_LLM"], "true")
        self.assertEqual(env["HF_HUB_OFFLINE"], "1")
        self.assertEqual(env["ALGOLIB_FALLBACK_LOCAL"], "false")

    def test_corrupted_release_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, "ROOT", Path(directory)):
            path = Path(directory) / "sample.dll"
            path.write_bytes(b"original")
            launcher.write_json(Path(directory) / "manifest.json", {"schema_version": 1, "files": [
                {"path": "sample.dll", "size": 8, "sha256": launcher.digest(path)}]})
            launcher.verify_manifest()
            path.write_bytes(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "damaged"):
                launcher.verify_manifest()

    def test_environment_preserves_windows_architecture(self):
        with patch.dict(os.environ, {"PROCESSOR_ARCHITECTURE": "AMD64"}):
            env = launcher.environment({"tia_use_mock": True})
        self.assertEqual(env["PROCESSOR_ARCHITECTURE"], "AMD64")

    def test_manifest_cannot_escape_package(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, "ROOT", Path(directory)):
            launcher.write_json(Path(directory) / "manifest.json", {"schema_version": 1, "files": [
                {"path": "../outside", "size": 0, "sha256": "unused"}]})
            with self.assertRaisesRegex(RuntimeError, "Invalid path"):
                launcher.verify_manifest()

    def test_linux_binary_cannot_be_sealed_as_windows_exe(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "algolib.exe"
            path.write_bytes(b"\x7fELF" + b"0" * 100)
            with self.assertRaisesRegex(RuntimeError, "Not a Windows"):
                builder.assert_windows_pe(path)

    def test_pe_architecture_must_be_x64(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "algolib.exe"
            payload = bytearray(128)
            payload[:2] = b"MZ"
            payload[0x3C:0x40] = (64).to_bytes(4, "little")
            payload[64:70] = b"PE\0\0\x4c\x01"  # i386, not AMD64
            path.write_bytes(payload)
            with self.assertRaisesRegex(RuntimeError, "Not an AMD64"):
                builder.assert_windows_pe(path)
            payload[68:70] = b"\x64\x86"
            path.write_bytes(payload)
            builder.assert_windows_pe(path)

    def test_reused_pid_is_not_owned(self):
        import psutil
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, "ROOT", Path(directory)):
            current = psutil.Process()
            launcher.write_json(launcher.state_path("test"), {"pid": current.pid,
                                "create_time": current.create_time() - 20, "executable": current.exe()})
            self.assertIsNone(launcher.owned_process("test"))

    def test_unrelated_port_is_never_adopted(self):
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            with self.assertRaisesRegex(RuntimeError, "occupied"):
                launcher.ensure_port_available(sock.getsockname()[1])

    def test_unowned_process_is_not_stopped(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, "ROOT", Path(directory)):
            launcher.write_json(launcher.state_path("foreign"), {"pid": 1})
            with patch.object(launcher, "owned_process", return_value=None):
                launcher.stop_one("foreign")
            self.assertFalse(launcher.state_path("foreign").exists())

    def test_startup_rollback_preserves_preexisting_services(self):
        for preexisting in (False, True):
            with self.subTest(preexisting=preexisting), patch.object(launcher, "config", return_value={"tia_use_mock": True}), \
                 patch.object(launcher, "read_json", return_value={"version": "test", "root": str(launcher.ROOT)}), \
                 patch.object(launcher, "preflight", return_value={"errors": []}), \
                 patch.object(launcher, "services", return_value=[{"name": "one"}, {"name": "two"}]), \
                 patch.object(launcher, "owned_process", return_value=None), \
                 patch.object(launcher, "start_one", side_effect=[not preexisting, RuntimeError("broken")]), \
                 patch.object(launcher, "stop_one") as stop:
                with self.assertRaisesRegex(RuntimeError, "broken"):
                    launcher.start_system(open_browser=False)
                if preexisting:
                    stop.assert_not_called()
                else:
                    stop.assert_called_once_with("one")

    def test_stop_continues_after_one_service_error(self):
        with patch.object(launcher, "services", return_value=[{"name": "one"}, {"name": "two"}]), \
             patch.object(launcher, "stop_one", side_effect=[RuntimeError("denied"), None]) as stop:
            with self.assertRaisesRegex(RuntimeError, "two: denied"):
                launcher.stop_all()
            self.assertEqual([call.args[0] for call in stop.call_args_list], ["two", "one"])

    def test_low_available_memory_prevents_complete_startup(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, "ROOT", Path(directory)), \
             patch.object(launcher, "config", return_value={"tia_use_mock": True, "minimum_memory_gib": 15,
                              "minimum_free_gib": 0, "minimum_available_memory_gib": 8}), \
             patch("psutil.virtual_memory", return_value=SimpleNamespace(total=32*2**30, available=2*2**30)):
            report = launcher.preflight(check_assets=False, enforce_available=True)
            self.assertTrue(any("available RAM" in error for error in report["errors"]))

    def test_running_stack_is_reused_without_cold_start_memory_check(self):
        with patch.object(launcher, "config", return_value={"tia_use_mock": True}), \
             patch.object(launcher, "read_json", return_value={"root": str(launcher.ROOT)}), \
             patch.object(launcher, "services", return_value=[{"name": "one"}]), \
             patch.object(launcher, "owned_process", return_value=object()), \
             patch.object(launcher, "url_ready", return_value=True), \
             patch.object(launcher, "preflight") as preflight, \
             patch.object(launcher, "start_one") as start, \
             patch.object(launcher, "self_test") as check:
            launcher.start_system(open_browser=False)
            preflight.assert_not_called()
            start.assert_not_called()
            check.assert_called_once_with(verbose=False)

    def test_algorithm_services_use_canonical_library_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            card = root / "app/algorithmrepo/examples/sample/1.0.0/algorithm_card.yaml"
            card.parent.mkdir(parents=True)
            card.write_text('algorithm_id: sample\nversion: 1.0.0\nbackend_type: python_http_service\nmachine_spec:\n  runtime:\n    health_endpoint: http://127.0.0.1:9035/health\n')
            entry = root / "app/algorithmrepo/services/sample/app/main.py"
            entry.parent.mkdir(parents=True)
            entry.write_text("# canonical algorithm runtime\n")
            cfg = builder.service_config(root)
            service = next(s for s in cfg["services"] if s["name"] == "algorithm-sample")
            self.assertEqual(service["cwd"], "{root}/app/algorithmrepo")
            self.assertIn("/algorithmrepo/services/sample/app/main.py", service["command"][-1])

    def test_reference_restore_matches_original_hash_without_editing_metadata(self):
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "app/algorithmrepo"
            (lib / "models").mkdir(parents=True)
            wanted = b"reference\r\nvalue\r\n"
            metadata = {name: {"path": filename, "sha256": hashlib.sha256(wanted).hexdigest()}
                        for name, filename in [("dataset", "data.csv"), ("final_global_weights", "weights.json")]}
            path = lib / "models/federated_fedavg_reference.metadata.json"
            path.write_text(json.dumps(metadata))
            original = path.read_bytes()
            for name in ("data.csv", "weights.json"):
                (lib / name).write_bytes(wanted.replace(b"\r\n", b"\n"))
            builder.prepare_reference_assets(root)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual((lib / "data.csv").read_bytes(), wanted)


if __name__ == "__main__":
    unittest.main()
