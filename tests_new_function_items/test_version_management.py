from pathlib import Path
from unittest.mock import Mock

from tests_new_function_items import run_new_function_item_tests as probe


def test_registration_conflict_never_removes_an_existing_asset(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "start_temp_algorithm_service", lambda *_: (Mock(), 1234))
    monkeypatch.setattr(probe, "prepare_temp_algorithm", lambda *_: tmp_path)
    request = Mock(return_value={"status_code": 409, "response": {"ok": False}})
    monkeypatch.setattr(probe, "http_call", request)
    rows, ok = probe.run_version_management()
    assert not ok
    assert [row["step"] for row in rows] == ["register"]
    assert request.call_count == 1


def test_only_verified_creation_is_cleaned_and_cleanup_failure_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "start_temp_algorithm_service", lambda *_: (Mock(), 1234))
    monkeypatch.setattr(probe, "prepare_temp_algorithm", lambda aid, version, _: tmp_path / aid / version)
    deletes = []

    def request(_, method, url, **kwargs):
        if method == "DELETE":
            deletes.append(url)
            return {"status_code": 503, "response": {"ok": False}}
        package = Path(kwargs["json_body"]["package_or_card_path"])
        # The second response claims an unrelated asset even though HTTP says 201.
        aid = package.parent.name if package.name == "1.0.0" else "unrelated"
        return {"status_code": 201, "response": {"ok": True, "algorithm_id": aid,
                "version": package.name, "backend_type": "python_http_service", "status": "validated"}}

    monkeypatch.setattr(probe, "http_call", request)
    rows, ok = probe.run_version_management()
    assert not ok
    assert [row["ok"] for row in rows] == [True, False, False]
    assert len(deletes) == 1 and deletes[0].endswith("/1.0.0/python_http_service")
