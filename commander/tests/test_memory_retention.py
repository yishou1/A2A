from __future__ import annotations

import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from a2a_protocol.server import A2ABaseAgent
from bounded_cache import BoundedLRUCache
from commander_gateway.store import FileGatewayStore
from idempotency_store import IdempotencyStore
from workflow_state_store import WorkflowStateStore


def test_bounded_lru_enforces_count_and_recency() -> None:
    cache = BoundedLRUCache(max_items=2, max_bytes=10_000)
    cache["first"] = {"value": 1}
    cache["second"] = {"value": 2}
    assert cache.get("first") == {"value": 1}

    cache["third"] = {"value": 3}

    assert cache.get("second") is None
    assert list(cache) == ["first", "third"]
    assert cache.stats()["evictions"] == 1


def test_bounded_lru_enforces_byte_budget() -> None:
    cache = BoundedLRUCache(max_items=10, max_bytes=80)
    cache["first"] = {"blob": "a" * 50}
    cache["second"] = {"blob": "b" * 50}

    assert cache.get("first") is None
    assert cache.get("second") is not None
    assert cache.stats()["bytes"] <= 80


def test_agent_cleanup_releases_workflow_scoped_memory() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        agent = A2ABaseAgent(
            name="Memory_Test_Agent",
            description="memory test",
            role="recon",
            port=19022,
            idempotency_db_path=str(Path(temp_dir) / "agent.db"),
        )
        agent._workflow_work_lists["wf-1"] = [{"activity_id": "a"}]
        agent._task_response_cache["wf-1:a"] = {
            "workflow_id": "wf-1", "status": "completed"
        }
        agent._stream_response_cache["wf-1:a"] = ["event"]

        result = agent.cleanup_workflow("wf-1")

        assert result["removed"] == 3
        assert agent.get_work_list("wf-1") == []
        assert agent.cache_metrics()["task_responses"]["items"] == 0


def test_checkpoint_store_prunes_oldest_records() -> None:
    with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
        os.environ,
        {
            "A2A_CHECKPOINT_RETENTION_COUNT": "2",
            "A2A_CHECKPOINT_RETENTION_BYTES": "1000000",
        },
    ):
        store = WorkflowStateStore(temp_dir)
        for index in range(3):
            store.save(f"wf-{index}", {"status": "completed", "value": index})

        assert not store.exists("wf-0")
        assert store.exists("wf-1")
        assert store.exists("wf-2")
        assert store.stats()["items"] == 2


def test_checkpoint_store_prunes_existing_records_on_open() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        with patch.dict(os.environ, {
            "A2A_CHECKPOINT_RETENTION_COUNT": "3",
            "A2A_CHECKPOINT_RETENTION_BYTES": "1000000",
        }):
            store = WorkflowStateStore(temp_dir)
            for index in range(3):
                store.save(f"wf-{index}", {"status": "completed", "value": index})
        with patch.dict(os.environ, {
            "A2A_CHECKPOINT_RETENTION_COUNT": "2",
            "A2A_CHECKPOINT_RETENTION_BYTES": "1000000",
        }):
            reopened = WorkflowStateStore(temp_dir)

        assert reopened.stats()["items"] == 2
        assert not reopened.exists("wf-0")


def test_idempotency_store_prunes_oldest_records() -> None:
    with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
        os.environ,
        {
            "A2A_IDEMPOTENCY_RETENTION_COUNT": "2",
            "A2A_IDEMPOTENCY_RETENTION_BYTES": "1000000",
            "A2A_IDEMPOTENCY_RETENTION_DAYS": "30",
        },
    ):
        store = IdempotencyStore(Path(temp_dir) / "agent.db", "agent")
        for index in range(3):
            store.put(f"wf:{index}", {"status": "completed", "value": index})

        assert store.get("wf:0") is None
        assert store.get("wf:2")["value"] == 2
        assert store.stats()["items"] == 2


def test_idempotency_store_prunes_existing_records_on_open() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        database_path = Path(temp_dir) / "agent.db"
        with patch.dict(os.environ, {
            "A2A_IDEMPOTENCY_RETENTION_COUNT": "3",
            "A2A_IDEMPOTENCY_RETENTION_BYTES": "1000000",
            "A2A_IDEMPOTENCY_RETENTION_DAYS": "30",
        }):
            store = IdempotencyStore(database_path, "agent")
            for index in range(3):
                store.put(f"wf:{index}", {"status": "completed", "value": index})
        with patch.dict(os.environ, {
            "A2A_IDEMPOTENCY_RETENTION_COUNT": "2",
            "A2A_IDEMPOTENCY_RETENTION_BYTES": "1000000",
            "A2A_IDEMPOTENCY_RETENTION_DAYS": "30",
        }):
            reopened = IdempotencyStore(database_path, "agent")

        assert reopened.stats()["items"] == 2
        assert reopened.get("wf:0") is None


def test_gateway_file_store_prunes_all_record_families() -> None:
    with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
        os.environ,
        {
            "GATEWAY_PACKAGE_RETENTION_COUNT": "2",
            "GATEWAY_PACKAGE_RETENTION_BYTES": "1000000",
            "GATEWAY_WORKFLOW_RETENTION_COUNT": "2",
            "GATEWAY_WORKFLOW_RETENTION_BYTES": "1000000",
            "GATEWAY_IDEMPOTENCY_RETENTION_COUNT": "2",
        },
    ):
        store = FileGatewayStore(temp_dir)
        for index in range(3):
            store.save_package({"index": index})
            store.save_workflow(f"wf-{index}", {"index": index})
            store.save_idempotency(f"digest-{index}", {"index": index})

        stats = store.stats()
        assert stats["packages"]["items"] == 2
        assert stats["workflows"]["items"] == 2
        assert stats["idempotency"]["items"] == 2


def test_partial_package_write_does_not_evict_previous_document(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_PACKAGE_RETENTION_COUNT", "1")
    store = FileGatewayStore(tmp_path)
    package_id, checksum, original = store.save_package({"document": "saved"})
    atomic_write = store._atomic_write

    def interrupt(path, payload):
        atomic_write(path, payload)
        raise OSError("file published, then interrupted")

    with patch.object(store, "_atomic_write", side_effect=interrupt), pytest.raises(OSError):
        store.save_package({"document": "interrupted"})
    assert FileGatewayStore(tmp_path).read_package(package_id) == (original, checksum)
    assert {p.stem for p in store.packages_dir.iterdir()} == {package_id}


def test_reopen_prefers_published_packages_over_legacy_partial_writes(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_PACKAGE_RETENTION_COUNT", "1")
    store = FileGatewayStore(tmp_path)
    package_id, checksum, original = store.save_package({"document": "saved"})
    legacy = store.packages_dir / "newer-unpublished.json"
    legacy.write_text('{"document":"partial"}', encoding="utf-8")
    original_time = (store.packages_dir / f"{package_id}.json").stat().st_mtime_ns
    os.utime(legacy, ns=(original_time + 1_000_000, original_time + 1_000_000))
    (store.packages_dir / "other-unpublished.sha256").write_text("0" * 64, encoding="ascii")

    assert FileGatewayStore(tmp_path).read_package(package_id) == (original, checksum)
    assert {p.stem for p in store.packages_dir.iterdir()} == {package_id}


def test_gateway_file_store_prunes_existing_records_on_open() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        with patch.dict(os.environ, {
            "GATEWAY_PACKAGE_RETENTION_COUNT": "3",
            "GATEWAY_PACKAGE_RETENTION_BYTES": "1000000",
            "GATEWAY_WORKFLOW_RETENTION_COUNT": "3",
            "GATEWAY_WORKFLOW_RETENTION_BYTES": "1000000",
            "GATEWAY_IDEMPOTENCY_RETENTION_COUNT": "3",
        }):
            store = FileGatewayStore(temp_dir)
            for index in range(3):
                store.save_package({"index": index})
                store.save_workflow(f"wf-{index}", {"index": index})
                store.save_idempotency(f"digest-{index}", {"index": index})
        with patch.dict(os.environ, {
            "GATEWAY_PACKAGE_RETENTION_COUNT": "2",
            "GATEWAY_PACKAGE_RETENTION_BYTES": "1000000",
            "GATEWAY_WORKFLOW_RETENTION_COUNT": "2",
            "GATEWAY_WORKFLOW_RETENTION_BYTES": "1000000",
            "GATEWAY_IDEMPOTENCY_RETENTION_COUNT": "2",
        }):
            reopened = FileGatewayStore(temp_dir)

        stats = reopened.stats()
        assert stats["packages"]["items"] == 2
        assert stats["workflows"]["items"] == 2
        assert stats["idempotency"]["items"] == 2


@pytest.mark.parametrize("limit_count,limit_bytes", [(2, 10000), (99, 320)])
@pytest.mark.parametrize("apply_on_reopen", [False, True])
def test_gateway_reserves_capacity_for_older_active_records(
    tmp_path, monkeypatch, limit_count, limit_bytes, apply_on_reopen
) -> None:
    def set_limits(count, size):
        monkeypatch.setenv("GATEWAY_WORKFLOW_RETENTION_COUNT", str(count))
        monkeypatch.setenv("GATEWAY_WORKFLOW_RETENTION_BYTES", str(size))

    if apply_on_reopen:
        set_limits(99, 10000)
    else:
        set_limits(limit_count, limit_bytes)
    store = FileGatewayStore(tmp_path)
    for i, (key, status) in enumerate([
        ("draft", "running"), ("note-a", "completed"), ("note-b", "completed")
    ]):
        store.save_workflow(key, {"request_key": key, "projection": {"status": status}, "document": "x" * 80})
        os.utime(store.workflows_dir / f"{key}.json", (100 + i, 100 + i))
    if apply_on_reopen:
        set_limits(limit_count, limit_bytes)
        store = FileGatewayStore(tmp_path)

    stats = store.stats()["workflows"]
    assert stats["items"] == 2
    assert stats["bytes"] <= limit_bytes
    assert store.find_workflow_by_request_key("draft") is not None
    assert store.find_workflow_by_request_key("note-b") is not None
    assert store.find_workflow_by_request_key("note-a") is None


def test_gateway_pruning_recovers_interrupted_active_record(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GATEWAY_WORKFLOW_RETENTION_COUNT", "1")
    store = FileGatewayStore(tmp_path)
    write = store._atomic_write
    active = {"request_key": "draft", "projection": {"status": "running"}}

    def interrupt_after_replace(path, body):
        write(path, body)
        raise OSError("simulated interruption after replacing the document")

    with patch.object(store, "_atomic_write", side_effect=interrupt_after_replace):
        with pytest.raises(OSError, match="simulated interruption"):
            store.save_workflow("draft", active)

    store.save_workflow("note", {"request_key": "note", "projection": {"status": "completed"}})
    assert store.read_workflow("draft") == active
    reopened = FileGatewayStore(tmp_path)
    assert reopened.find_workflow_by_request_key("draft") == ("draft", active)
    assert reopened.find_workflow_by_request_key("note") is None


def test_second_store_waits_for_inflight_write_before_recovery(tmp_path) -> None:
    writer = FileGatewayStore(tmp_path)
    reader = FileGatewayStore(tmp_path)
    record = {"request_key": "note-A", "document": "local receipt"}
    write = writer._atomic_write
    paused = threading.Event()
    release = threading.Event()
    reading = threading.Event()
    finished = threading.Event()

    def interrupt(path, body):
        paused.set()
        assert release.wait(5)
        write(path, body)
        raise OSError("interrupted after replacing the document")

    def lookup():
        reading.set()
        try:
            return reader.find_workflow_by_request_key("note-A")
        finally:
            finished.set()

    with patch.object(writer, "_atomic_write", side_effect=interrupt), ThreadPoolExecutor(2) as pool:
        saving = pool.submit(writer.save_workflow, "draft", record)
        assert paused.wait(5)
        resolving = pool.submit(lookup)
        try:
            assert reading.wait(5)
            assert not finished.wait(0.2)
        finally:
            release.set()
        with pytest.raises(OSError, match="interrupted"):
            saving.result(timeout=5)
        assert resolving.result(timeout=5) == ("draft", record)
    assert FileGatewayStore(tmp_path).find_workflow_by_request_key("note-A") == ("draft", record)
