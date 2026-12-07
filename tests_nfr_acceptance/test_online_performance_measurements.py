import csv
import json
from itertools import count
from types import SimpleNamespace

import pytest

from tests_nfr_acceptance import run_nfr_online_update as audit


def response(ms=1000, size=5120, http=200):
    return {
        "latency_ms": ms, "response_bytes": size, "http_status": http, "request_bytes": 12,
        "body": {"status": "completed", "ok": True, "text": "Public library index"},
    }


@pytest.mark.parametrize(("session_backend", "fallback"), [("stub", True), ("onnxruntime", False)])
def test_native_session_backend_is_checked_even_with_a_completed_receipt(session_backend, fallback):
    payload = {"usage": {"session_backend": session_backend}, "algorithm_invocations": [
        {"algorithm_id": "public_text", "call_id": "sample-1", "ok": True}]}
    assert audit._execution_evidence(payload) == (fallback, True)


@pytest.mark.parametrize(("ms", "size", "status", "completed", "limit", "passed"), [
    (1000, 5000, 200, True, 1000, True),
    (1000, 4999, 200, True, 1000, False),
    (1001, 10000, 200, True, 1000, False),
    (30000, 150000, 200, True, 30000, True),
    (30001, 160000, 200, True, 30000, False),
    (None, 65536, 200, True, 1000, False),
    (0, 65536, 200, True, 1000, False),
    (float("nan"), 65536, 200, True, 1000, False),
    (3, 65536, 500, True, 1000, False),
    (3, 65536, 200, False, 1000, False),
])
def test_complete_response_thresholds(ms, size, status, completed, limit, passed):
    measured = audit._response_metrics(response(ms, size, status), completed, limit)
    assert measured["sample_pass"] is passed


def test_duration_threshold_uses_unrounded_observation(monkeypatch):
    clock = iter((0.0, 1.0000004))
    monkeypatch.setattr(audit.time, "perf_counter", lambda: next(clock))
    fake = SimpleNamespace(status_code=200, content=b"x" * 9000, json=lambda: {})
    monkeypatch.setattr(audit.requests, "post", lambda *_a, **_kw: fake)
    measured = audit._response_metrics(audit.post_json("http://unused", {}), True, 1000)
    assert measured["latency_ms"] > 1000
    assert measured["sample_pass"] is False


def test_fallback_and_successful_receipt_evidence_are_independent():
    selected = {"selected_algorithms": ["library-search"], "fallback_used": False,
                "message": "fallback disabled"}
    assert audit._execution_evidence(selected) == (False, False)
    invocation = {"algorithm_id": "library-search", "call_id": "r1", "ok": True}
    assert audit._execution_evidence({"algorithm_calls": [invocation]}) == (False, True)
    invocation.update(ok=False, fallback_used=True)
    assert audit._execution_evidence({"algorithm_calls": [invocation]}) == (True, False)


def test_concurrent_report_preserves_failures_hidden_by_round_average(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    monkeypatch.setattr(audit, "payload_for", lambda *_a, **_kw: {"text": "Library search"})
    serial = count()

    def stored_response(*_a, **_kw):
        index = next(serial)
        item = response(size=1024 if index == 0 else 20000)
        item["body"]["output"] = {"fallback_used": False, "algorithm_invocations": [
            {"algorithm_id": "public-search", "call_id": f"receipt-{index}", "ok": True},
        ]}
        if index == 5:
            item["body"]["output"] = {"selected_algorithms": ["public-search"]}
        return item

    monkeypatch.setattr(audit, "post_json", stored_response)
    audit.run_concurrency()
    with (tmp_path / "NFR-07_algolib_concurrency_summary.csv").open(encoding="utf-8-sig") as stream:
        reports = list(csv.DictReader(stream))
    assert len(reports) == 5
    assert reports[0]["status"] == "FAIL" and reports[0]["five_client_receipts"] == "True"
    assert reports[1]["status"] == "FAIL" and reports[1]["per_request_limits_met"] == "True"
    assert all(row["status"] == "PASS" for row in reports[2:])
    assert json.loads((tmp_path / "NFR-07_result.json").read_bytes())["status"] == "FAIL"

    monkeypatch.setattr(audit, "post_json", lambda *_a, **_kw: response(None, 0, None))
    audit.run_concurrency()
    with (tmp_path / "NFR-07_algolib_concurrency_summary.csv").open(encoding="utf-8-sig") as stream:
        assert all(row["aggregate_throughput_kb_s"] == "" for row in csv.DictReader(stream))


def test_skill_report_applies_separate_limits_and_handles_total_outage(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    monkeypatch.setattr(audit, "payload_for", lambda *_a, **_kw: {"text": "short lookup"})
    monkeypatch.setattr(audit, "load_sample", lambda *_: {"text": "long lookup"})
    cards = {role: {"skills": [{"id": meta["required_skill"]}]} for role, meta in audit.AGENTS.items()}
    retrieval = response(30000, 180000)
    page = {"text": "书" * 50000}
    retrieval["body"]["outputs"] = {"retrieved_pages": [page], "agent_notes": "x" * 20000}
    monkeypatch.setattr(audit, "post_json", lambda _url, payload, **_: (
        retrieval if payload["text"] == "long lookup" else response()
    ))
    audit.run_skill_registry_and_perf(cards)
    path = tmp_path / "NFR-08_result.json"
    passed = json.loads(path.read_bytes())
    assert passed["status"] == "PASS"
    assert passed["measurements"]["max_latency_ms"] == 30000
    assert passed["measurements"]["throughput_unit"] == "KB/s (1000 B/s)"
    with (tmp_path / "NFR-08_complex_retrieval_performance.csv").open(encoding="utf-8-sig") as stream:
        row = next(csv.DictReader(stream))
        assert int(row["retrieved_text_bytes"]) == 150000 and float(row["throughput_kb_s"]) == 5

    page["text"] = " "
    audit.run_skill_registry_and_perf(cards)
    empty = json.loads(path.read_bytes())
    assert empty["status"] == "FAIL" and empty["measurements"]["complex_limits_met"] is False
    assert empty["measurements"]["min_throughput_kb_s"] == 0
    monkeypatch.setattr(audit, "post_json", lambda *_a, **_kw: response(None, 0, None))
    audit.run_skill_registry_and_perf(cards)
    outage = json.loads(path.read_bytes())
    assert outage["status"] == "FAIL"
    assert outage["measurements"]["min_throughput_kb_s"] is None
