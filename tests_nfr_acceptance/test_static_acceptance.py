from pathlib import Path

import run_nfr_acceptance as acceptance
from scripts.audit_algorithm_readiness import function_mapping_coverage


def test_environment_collection_observes_existing_services(monkeypatch, tmp_path):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return {"returncode": 0, "output": "", "elapsed_s": 0}

    monkeypatch.setattr(acceptance, "run", run)
    monkeypatch.setattr(acceptance, "OUT", tmp_path)
    monkeypatch.setattr(acceptance, "LOGS", tmp_path / "logs")
    report = acceptance.collect_environment()

    assert all(isinstance(command, list) for command in commands)
    assert ["bash", "scripts/status.sh"] in commands
    assert all("start.sh" not in " ".join(command) for command in commands)
    assert report["start_attempt"]["returncode"] is None


def test_catalog_does_not_count_request_size_as_bandwidth(monkeypatch):
    rows = {}
    monkeypatch.setattr(acceptance, "write_csv", lambda path, data, fields: rows.update({path.name: data}))
    monkeypatch.setattr(acceptance, "write_json", lambda *args: None)
    acceptance.nfr01([
        {"card": {"algorithm_id": "fixture", "constraints": {"max_request_bytes": 8192},
                  "model_profile": {"parameter_count": 0, "flops": 0},
                  "resource_requirements": {"min_cpu_cores": 1, "min_gpu_count": 0}}},
        {"card": {"algorithm_id": "fixture-with-bandwidth",
                  "resource_requirements": {"min_bandwidth_mbps": 12}}},
    ], None)
    missing, declared = rows["NFR-01_model_catalog.csv"]
    assert missing["params"] == 0
    assert missing["max_request_bytes"] == 8192
    assert missing["bandwidth_requirement"] == ""
    assert missing["compute_complete"] is False
    assert declared["bandwidth_requirement"] == "12 Mbps"


def test_path_scan_reports_source_and_fixture_separately(tmp_path: Path):
    files = {
        "scripts/settings.py": '# example D:/sample\nfolder = "D:/sample"\nurl = "https://example.org/home/page"\n',
        "commander/tests/test_fixture.py": 'folder = "/home/fixture/data"\n',
        "algorithmrepo/web/node_modules/module/data.json": '{"folder": "D:/sample"}\n',
        "algorithmrepo/demo/demo_output.json": '{"folder": "/home/sample/output"}\n',
        "commander/demo/pool_registry.json": '{"folder": "/home/sample/demo"}\n',
    }
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")

    findings = acceptance.find_absolute_path_literals(tmp_path)
    assert [(row["file"], row["line"], row["context"]) for row in findings] == [
        ("commander/demo/pool_registry.json", 1, "demo_configuration"),
        ("commander/tests/test_fixture.py", 1, "test_or_fixture"),
        ("algorithmrepo/demo/demo_output.json", 1, "generated_evidence"),
        ("scripts/settings.py", 1, "comment"),
        ("scripts/settings.py", 2, "source_to_review"),
    ]


def test_mapping_audit_counts_only_valid_declarations():
    functions = [
        {"function_id": "F1", "function_code": "write_report", "function_name": "Write Report"},
        {"function_id": "F2", "function_code": "read_report", "function_name": "Read Report"},
    ]
    report = function_mapping_coverage(functions, [
        ("a.yaml", {"operational_functions": [functions[0], functions[0]]}),
        ("b.yaml", {"operational_functions": [{**functions[1], "function_name": "Wrong name"}]}),
    ])
    assert report["covered_count"] == 1
    assert report["missing_ids"] == ["F2"]
    assert report["invalid_declarations"] == [{"path": "b.yaml", "function_id": "F2"}]
