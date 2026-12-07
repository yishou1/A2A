import pytest

import run_nfr_online_update as acceptance


@pytest.mark.parametrize(
    ("ordinary_ms", "retrieval_ms", "retrieval_ok", "inference_mode", "active_version", "expected"),
    [
        (1000, 30000, True, "real", "1.0.0", "PASS"),
        (1001, 1000, True, "real", "1.0.0", "FAIL"),
        (1000, 30001, True, "real", "1.0.0", "FAIL"),
        (1000, 2000, False, "real", "1.0.0", "FAIL"),
        (None, 2000, True, "real", "1.0.0", "FAIL"),
        (1000, 2000, True, "mock", "1.0.0", "FAIL"),
        (1000, 2000, True, None, "1.0.0", "FAIL"),
        (1000, 2000, True, "real", "2.0.0", "BLOCKED"),
    ],
)
def test_skill_acceptance_requires_the_pinned_real_retriever(
    monkeypatch, ordinary_ms, retrieval_ms, retrieval_ok, inference_mode, active_version, expected,
):
    results = {}
    fixture = {"algorithm_id": "fixture_retrieval", "version": "1.0.0", "backend_type": "python_http_service"}
    retrieval_calls = []

    def sample(url, payload, *args, **kwargs):
        retrieval = url.endswith("/run")
        if retrieval:
            retrieval_calls.append(payload)
        return {
            "http_status": 200,
            "latency_ms": retrieval_ms if retrieval else ordinary_ms,
            "response_bytes": 160 * 1024,
            "body": {"ok": retrieval_ok, "usage": {"inference_mode": inference_mode}}
            if retrieval else {"status": "completed"},
        }

    cards = {role: {"skills": [{"id": f"skill-{index}"}]} for index, role in enumerate(acceptance.AGENTS)}
    monkeypatch.setattr(acceptance, "load_sample", lambda _path: fixture)
    monkeypatch.setattr(acceptance, "http_get_json", lambda _url: (
        200, {"algorithms": [{**fixture, "version": active_version}]},
    ))
    monkeypatch.setattr(acceptance, "payload_for", lambda *args, **kwargs: {})
    monkeypatch.setattr(acceptance, "post_json", sample)
    monkeypatch.setattr(acceptance, "write_csv", lambda *args: None)
    monkeypatch.setattr(acceptance, "write_json", lambda *args: None)
    monkeypatch.setattr(acceptance, "update_result", lambda case, status, *args: results.update({case: status}))

    acceptance.run_skill_registry_and_perf(cards)

    assert results == {"NFR-08": expected}
    assert retrieval_calls == ([fixture] * 5 if active_version == "1.0.0" else [])


def test_error_response_cannot_contribute_throughput():
    sample = acceptance.skill_performance_sample(
        {"http_status": 503, "latency_ms": 25, "response_bytes": 10000,
         "body": {"error": {"code": "dependency_unavailable"}}}, business_ok=True,
    )
    assert sample["throughput_kb_s"] is None
    assert sample["http_status"] == 503
    assert sample["business_error_code"] == "dependency_unavailable"
    assert not acceptance.skill_performance_passes([sample], 1000)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"fallback_used": False, "note": "fallback is disabled"}, "false"),
        ({"note": "fallback is disabled"}, "unknown"),
        ({"fallback_used": False, "trace": [{"mode": "local_fallback"}]}, "true"),
        ({"fallback_reason": ""}, "unknown"),
    ],
)
def test_fallback_is_classified_from_response_fields(body, expected):
    assert acceptance.fallback_evidence(body) == expected


def test_concurrency_rejects_missing_evidence_and_excludes_failed_traffic():
    rows = [
        {"agent_role": f"client-{index}", "http_status": 200, "business_status": "completed",
         "latency_ms": 1000, "request_bytes": 512, "response_bytes": 512, "fallback": "false"}
        for index in range(5)
    ]
    result = acceptance.summarize_concurrency(rows, elapsed=1, expected_clients=5)
    assert result["status"] == "PASS"
    assert result["aggregate_throughput_kb_s"] == 5

    rows[0].update(http_status=503, response_bytes=65536)
    rows[1].update(fallback="unknown", response_bytes=65536)
    result = acceptance.summarize_concurrency(rows, elapsed=1, expected_clients=5)
    assert result["status"] == "FAIL"
    assert result["aggregate_throughput_kb_s"] == 3
    assert result["verified_clients"] == 3
    assert result["unknown_fallback_count"] == 1
