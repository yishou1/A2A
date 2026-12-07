"""Evidence aggregation checks using fixture process output and no live services."""

import csv
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from tests_new_function_items import run_new_function_item_tests as items
from tests_srs_gap import run_srs_gap_tests as gaps


@pytest.mark.parametrize("returncode,output,round_status,status", [
    (0, "[PASS] All natural heartbeat checks passed", "BLOCKED_MISSING_TIMELINE", "BLOCKED"),
    (1, "No idle real_heartbeat agent discovered", "BLOCKED_NO_IDLE_BACKUP_DISCOVERED", "BLOCKED"),
    (9, "collector error", "FAIL", "FAIL"),
])
def test_gap_report_retains_missing_time_evidence(tmp_path, monkeypatch, returncode, output, round_status, status):
    monkeypatch.setattr(gaps, "OUT_ROOT", tmp_path)
    monkeypatch.setattr(gaps, "LOG_DIR", tmp_path)
    monkeypatch.setattr(gaps, "get_nacos_hosts", lambda _: [])
    monkeypatch.setattr(gaps.subprocess, "run", Mock(return_value=CompletedProcess([], returncode, output, "")))

    result = gaps.run_srs03()
    with (tmp_path / "TEST-SRS-03" / "failover_timeline.csv").open(encoding="utf-8-sig") as fp:
        rows = list(csv.DictReader(fp))
    assert len(rows) == 3
    assert {row["status"] for row in rows} == {round_status}
    assert result["status"] == status
    assert result["checks"]["three_failover_rounds_passed"] is False
    assert result["checks"]["max_detection_cycles"] is None
    assert result["checks"]["max_recovery_cycles"] is None


@pytest.mark.parametrize("output,demo_completed", [
    ("backup discovery pending", False),
    ("[PASS] All natural heartbeat checks passed", True),
])
def test_item_summary_requires_more_than_process_success(tmp_path, monkeypatch, output, demo_completed):
    monkeypatch.setattr(items, "OUT", tmp_path)
    monkeypatch.setattr(items, "LOG_DIR", tmp_path)
    monkeypatch.setattr(items.subprocess, "run", Mock(return_value=CompletedProcess([], 0, output, "")))
    monkeypatch.setattr(items, "health_snapshot", lambda: {"sample": {"ok": True}})
    monkeypatch.setattr(items, "http_call", lambda *a, **kw: {})
    agents = [{"agent_id": str(i), "skills": ["read"]} for i in range(5)]
    monkeypatch.setattr(items, "extract_agent_data", lambda _: agents)
    monkeypatch.setattr(items, "agent_card_for", lambda agent: agent)
    monkeypatch.setattr(items, "run_commander_workflow", lambda: ({"workflow_id": "sample"}, True))
    monkeypatch.setattr(items, "run_restart_recovery", lambda: ({}, [], True, False))

    result = items.run_commander()
    checks = result["checks"]
    assert checks["agents_online_at_least_5"] and checks["skills_discovered_at_least_5"]
    assert checks["failover_demo_completion_reported"] is demo_completed
    assert checks["failover_timing_status"] == "BLOCKED"
    assert checks["real_primary_backup_failover_success"] is False
    assert result["status"] == "PARTIAL_PASS"
