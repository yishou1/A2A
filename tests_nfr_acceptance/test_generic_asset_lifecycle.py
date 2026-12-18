"""Exercise the published AlgoLib lifecycle with a local text-only fixture."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
ALGORITHM_ID = "onnx_text_classifier"
FIXTURE = ROOT / "algorithmrepo/examples" / ALGORITHM_ID / "1.0.0"


@contextmanager
def start_isolated_server(workspace):
    binary = os.getenv("A2A_TEST_ALGOLIB_SERVER")
    if not binary:
        pytest.skip("Set A2A_TEST_ALGOLIB_SERVER to an ONNX-enabled test binary")
    binary = str(Path(binary).resolve(strict=True))
    workspace.mkdir(parents=True, exist_ok=True)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    opener = build_opener(ProxyHandler({}))

    base_url = f"http://127.0.0.1:{port}"

    def request(path, payload=None, *, method=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        outgoing = Request(
            f"{base_url}{path}", method=method, data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            with opener.open(outgoing, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    with (workspace / "server.log").open("wb") as log:
        process = subprocess.Popen(
            [binary, "--host", "127.0.0.1", "--port", str(port),
             "--registry", str(workspace / "registry.json"),
             "--execution-log", str(workspace / "execution.jsonl")],
            cwd=workspace, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    if request("/health")[0] == 200:
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                pytest.fail(f"Isolated AlgoLib failed to start. See {log.name}")
            assert request("/algorithms?active_only=false")[1]["count"] == 0
            yield base_url, request
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


@pytest.fixture
def isolated_server(tmp_path):
    with start_isolated_server(tmp_path) as (_, request):
        yield request


def test_resource_bandwidth_is_validated_and_returned(isolated_server, tmp_path):
    request = isolated_server
    package = shutil.copytree(FIXTURE, tmp_path / "resource-fixture")
    card_path = package / "algorithm_card.yaml"
    card = yaml.safe_load(card_path.read_text(encoding="utf-8"))
    resources = card.setdefault("resource_requirements", {})
    for invalid in (0, -1, "12.5", float("inf"), None, True):
        resources["min_bandwidth_mbps"] = invalid
        card_path.write_text(yaml.safe_dump(card, sort_keys=False), encoding="utf-8")
        status, body = request("/algorithms/register", {"package_or_card_path": str(package)})
        assert status == 400, body
        assert "resource_requirements.min_bandwidth_mbps" in json.dumps(body), body

    resources["min_bandwidth_mbps"] = 12.5
    card_path.write_text(yaml.safe_dump(card, sort_keys=False), encoding="utf-8")
    status, body = request("/algorithms/register", {"package_or_card_path": str(package)})
    assert status == 201, body

    route = f"/algorithms/{ALGORITHM_ID}/1.0.0/onnx"
    status, body = request(f"{route}/activate", {})
    assert status == 200 and body["status"] == "active", body
    status, body = request(route)
    assert status == 200, body
    assert body["entry"]["card"]["resource_requirements"]["min_bandwidth_mbps"] == 12.5
    status, body = request("/algorithms?active_only=true")
    assert status == 200, body
    assert body["algorithms"][0]["resource_requirements"]["min_bandwidth_mbps"] == 12.5


def test_two_versions_can_be_registered_switched_and_removed(isolated_server, tmp_path):
    request = isolated_server
    versions = ("1.0.0", "1.0.1")
    for version in versions:
        package = shutil.copytree(FIXTURE, tmp_path / version)
        card_path = package / "algorithm_card.yaml"
        card = yaml.safe_load(card_path.read_text(encoding="utf-8"))
        card["version"] = version
        card_path.write_text(yaml.safe_dump(card, sort_keys=False), encoding="utf-8")
        status, body = request("/algorithms/register", {"package_or_card_path": str(package)})
        assert status == 201, body
        assert body["status"] == "validated"

    def activate_and_load(version):
        route = f"/algorithms/{ALGORITHM_ID}/{version}/onnx"
        status, body = request(f"{route}/activate", {})
        assert status == 200 and body["status"] == "active", body
        deploy_id = f"fixture-{version}"
        status, body = request(f"{route}/deployments", {"deploy_id": deploy_id, "node_id": "fixture"})
        assert status == 201, body
        key = {"algorithm_id": ALGORITHM_ID, "version": version, "backend_type": "onnx", "deploy_id": deploy_id}
        status, body = request("/load", key)
        assert status == 200 and body["load_status"] == "loaded" and body["health"]["ok"], body
        return key

    def run_fixture(key, request_id):
        return request("/run", {
            **key, "request_id": request_id, "inputs": {"text": "Classify this document."},
        })

    original = activate_and_load(versions[0])
    status, body = run_fixture(original, "fixture-initial")
    assert status == 200 and body["ok"] is True and body["version"] == versions[0], body

    status, body = run_fixture({**original, "version": versions[1], "deploy_id": ""}, "fixture-unavailable")
    assert body.get("ok") is False, body
    status, body = run_fixture(original, "fixture-after-rejection")
    assert status == 200 and body["ok"] is True and body["version"] == versions[0], body

    next_version = activate_and_load(versions[1])
    for key in (next_version, original):
        version = key["version"]
        status, body = run_fixture(key, f"fixture-loaded-{version}")
        assert status == 200 and body["ok"] is True and body["version"] == version, body
        status, body = request("/unload", key)
        assert status == 200 and body["ok"] is True, body
        route = f"/algorithms/{ALGORITHM_ID}/{version}/onnx"
        status, body = request(route, method="DELETE")
        assert status == 200 and body["status"] == "deleted", body

    assert request("/algorithms?active_only=false")[1]["count"] == 0


def test_cross_node_transfer_recovers_after_source_unavailability(tmp_path):
    version = "1.0.0"
    route = f"/algorithms/{ALGORITHM_ID}/{version}/onnx"
    with start_isolated_server(tmp_path / "source") as (source_url, source):
        with start_isolated_server(tmp_path / "target") as (target_url, target):
            for node, request in (("source", source), ("target", target)):
                package = shutil.copytree(FIXTURE, tmp_path / node / "registered-package")
                if node == "source":
                    (package / "notes").mkdir()
                    (package / "notes" / "fixture.txt").write_text("Fixture documentation", encoding="utf-8")
                status, body = request("/algorithms/register", {"package_or_card_path": str(package)})
                assert status == 201, body
                status, body = request(f"{route}/activate", {})
                assert status == 200 and body["status"] == "active", body

            for deploy_id in ("previous", "replacement"):
                status, body = target(f"{route}/deployments", {
                    "deploy_id": deploy_id, "node_id": "target", "endpoint": target_url,
                })
                assert status == 201, body

            key = {"algorithm_id": ALGORITHM_ID, "version": version, "backend_type": "onnx"}
            previous = {**key, "deploy_id": "previous"}
            replacement = {**key, "deploy_id": "replacement"}
            status, body = target("/load", previous)
            assert status == 200 and body["ok"] is True, body

            download_dir = tmp_path / "downloads"
            transfer = {**replacement, "transfer_mode": "http_pull", "target_local_dir": str(download_dir)}
            with socket.socket() as unavailable:
                unavailable.bind(("127.0.0.1", 0))
                unavailable_url = f"http://127.0.0.1:{unavailable.getsockname()[1]}"
                _, body = target("/load", {**transfer, "source_base_url": unavailable_url})
                assert body.get("ok") is False, body
                assert not list(download_dir.iterdir())

                existing_file = download_dir / "model.onnx"
                previous_contents = b"previous complete fixture file"
                existing_file.write_bytes(previous_contents)
                _, body = target("/load", {**transfer, "source_base_url": unavailable_url})
                assert body.get("ok") is False, body
                assert existing_file.read_bytes() == previous_contents
                assert list(download_dir.iterdir()) == [existing_file]

            incomplete = {
                **transfer, "source_base_url": source_url,
                "files_to_pull": ["model.onnx", "missing-fixture-companion.json"],
            }
            _, body = target("/load", incomplete)
            assert body.get("ok") is False and "missing-fixture-companion.json" in body["message"], body
            assert existing_file.read_bytes() == previous_contents
            assert list(download_dir.iterdir()) == [existing_file]

            empty_destination = tmp_path / "new-downloads"
            _, body = target("/load", {**incomplete, "target_local_dir": str(empty_destination)})
            assert body.get("ok") is False, body
            assert not list(empty_destination.iterdir())

            conflicting_destination = download_dir / "input.schema.json"
            conflicting_destination.mkdir()
            _, body = target("/load", {**transfer, "source_base_url": source_url})
            assert body.get("ok") is False and "Invalid package destination" in body["message"], body
            assert existing_file.read_bytes() == previous_contents
            assert conflicting_destination.is_dir()
            conflicting_destination.rmdir()

            if os.name == "posix" and os.geteuid() != 0:
                protected_dir = download_dir / "notes"
                protected_dir.mkdir()
                protected_dir.chmod(0o555)
                try:
                    _, body = target("/load", {
                        **transfer, "source_base_url": source_url,
                        "files_to_pull": ["model.onnx", "notes/fixture.txt"],
                    })
                    assert body.get("ok") is False and "Cannot publish package file" in body["message"], body
                    assert existing_file.read_bytes() == previous_contents
                    assert not list(protected_dir.iterdir())
                    assert set(download_dir.iterdir()) == {existing_file, protected_dir}
                finally:
                    protected_dir.chmod(0o755)
                    protected_dir.rmdir()

            source_model = tmp_path / "source" / "registered-package" / "model.onnx"
            valid_model = source_model.read_bytes()
            try:
                source_model.write_bytes(b"invalid ONNX fixture")
                for destination in (download_dir, empty_destination):
                    _, body = target("/load", {
                        **transfer, "source_base_url": source_url, "target_local_dir": str(destination),
                    })
                    assert body.get("ok") is False and "onnx" in body["message"].lower(), body
                assert existing_file.read_bytes() == previous_contents
                assert list(download_dir.iterdir()) == [existing_file]
                assert not list(empty_destination.iterdir())
            finally:
                source_model.write_bytes(valid_model)

            status, body = target(route)
            assert status == 200, body
            deployments = {row["deploy_id"]: row for row in body["entry"]["deployments"]}
            assert deployments["previous"]["deploy_status"] == "ready"
            assert deployments["replacement"]["deploy_status"] == "error"
            assert not deployments["replacement"].get("local_model_path")

            status, body = target("/run", {
                **previous, "request_id": "previous-remains-ready", "inputs": {"text": "Classify this document."},
            })
            assert status == 200 and body["ok"] is True, body

            status, body = target("/load", {**transfer, "source_base_url": source_url})
            assert status == 200 and body["load_status"] == "loaded" and body["health"]["ok"], body
            assert hashlib.sha256((download_dir / "model.onnx").read_bytes()).digest() == (
                hashlib.sha256((FIXTURE / "model.onnx").read_bytes()).digest()
            )
            status, body = target(route)
            assert status == 200, body
            completed = next(row for row in body["entry"]["deployments"] if row["deploy_id"] == "replacement")
            assert completed["deploy_status"] == "ready"
            assert Path(completed["local_model_path"]) == existing_file
            status, body = target("/run", {
                **replacement, "request_id": "replacement-now-ready", "inputs": {"text": "Classify this document."},
            })
            assert status == 200 and body["ok"] is True, body
            for deployment in (replacement, previous):
                status, body = target("/unload", deployment)
                assert status == 200 and body["ok"] is True, body
