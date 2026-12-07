import csv
import json

from tests_nfr_acceptance import run_nfr_acceptance as offline
from tests_nfr_acceptance import run_nfr_online_update as online


def test_quality_scan_distinguishes_paths_from_text_escapes(tmp_path, monkeypatch):
    for directory in ("commander", "algorithmrepo", "amos-platform", "scripts", "release/win7-overlay"):
        (tmp_path / directory).mkdir(parents=True)
    sample = tmp_path / "scripts/example.py"
    sample.write_text(
        'print("Results:\\n")\n'
        'path = r"D:\\some directory\\input"\n'
        'folder = "D:/inputs"\n'
        'folder = "/home/example/corpus"\n'
        'log.info("%s:\\n%s", header, detail)\n',
        encoding="utf-8",
    )
    out = tmp_path / "results"
    monkeypatch.setattr(offline, "ROOT", tmp_path)
    monkeypatch.setattr(offline, "OUT", out)
    summary = offline.nfr09([])["measurements"]
    assert summary["scanned_files"] == 1
    assert summary["modules_reviewed"] == 0
    assert summary["unreadable"] == []
    with (out / "NFR-09_hardcoded_dependency_findings.csv").open(encoding="utf-8-sig") as handle:
        assert [row["line"] for row in csv.DictReader(handle)] == ["2", "3", "4"]


def test_quality_scan_checks_windows_entrypoints_and_reports_decoding_errors(tmp_path, monkeypatch):
    for directory in ("commander", "algorithmrepo", "amos-platform", "scripts", "release/win7-overlay"):
        (tmp_path / directory).mkdir(parents=True)
    overlay = tmp_path / "release/win7-overlay"
    (overlay / "Open.cmd").write_bytes('@echo off\r\nset "INPUT=D:/文档"'.encode("utf-16"))
    (tmp_path / "scripts/reader.BAT").write_bytes('set "INPUT=F:/资料"'.encode("gbk"))
    (tmp_path / "scripts/invalid.json").write_bytes(b'"broken\xff"')
    output = tmp_path / "results"
    monkeypatch.setattr(offline, "ROOT", tmp_path)
    monkeypatch.setattr(offline, "OUT", output)

    metrics = offline.nfr09([])["measurements"]
    assert metrics["scanned_files"] == 2
    assert metrics["unreadable"] == ["scripts/invalid.json"]
    with (output / "NFR-09_hardcoded_dependency_findings.csv").open(encoding="utf-8-sig") as f:
        locations = {(r["file"], r["line"]) for r in csv.DictReader(f)}
    assert locations == {("release/win7-overlay/Open.cmd", "2"), ("scripts/reader.BAT", "1")}
    reuse = json.loads((output / "NFR-09_reuse_portability_test.json").read_text(encoding="utf-8"))
    assert reuse["copy_to_temp_registry"] == "not_tested"
    assert reuse["core_scheduler_modified"] is None


def test_reuse_report_requires_scan_and_keeps_manual_review_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "OUT", tmp_path)
    result = tmp_path / "NFR-09_result.json"
    result.write_text(json.dumps({"measurements": {
        "scanned_files": 4, "hardcoded_path_like_findings": 0, "unreadable": [],
    }}), encoding="utf-8")
    findings = tmp_path / "NFR-09_hardcoded_dependency_findings.csv"

    def status():
        return json.loads(result.read_text(encoding="utf-8"))["status"]

    online.record_module_review([{"ok": True}])
    assert status() == "BLOCKED"
    findings.write_text("file,line,pattern\na.py,3,absolute_path_like\n", encoding="utf-8")
    for _ in range(2):
        online.record_module_review([{"ok": True}])
        assert status() == "BLOCKED"
    findings.write_text("file,line,pattern\n", encoding="utf-8")
    online.record_module_review([{"ok": True}])
    assert status() == "PARTIAL"
    online.record_module_review([{"ok": False}])
    assert status() == "FAIL"
