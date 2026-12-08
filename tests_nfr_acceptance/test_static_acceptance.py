import hashlib
from pathlib import Path

import run_nfr_acceptance as acceptance
from scripts.audit_algorithm_readiness import (
    audit_active_profiles,
    audit_resource_baseline,
    function_mapping_coverage,
    resource_profile_gaps,
    shared_contract_audit,
    training_script_check,
)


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
        "scripts/settings.py": '# example D:/sample\nfolder = "D:/sample"\nurl = "https://example.org/home/page"\n'
        'logger.info("%s:\\n%s", header, result)\n',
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


def test_path_scan_detects_windows_shares_and_distinguishes_docstrings(tmp_path):
    path = tmp_path / "scripts" / "portable.py"
    path.parent.mkdir()
    path.write_text(
        '"""Example: D:/sample."""\n'
        'share = r"\\\\fileserver\\datasets\\sample.json"\n'
        'def setup():\n'
        '    """示例 /home/sample"""; folder = "D:/runtime"\n'
        '    return folder\n'
        'relative = ".\\\\build\\\\Release\\\\tool.exe"\n'
        'root_relative = "\\\\temp\\\\reports"\n',
        encoding="utf-8-sig",
    )
    json_path = tmp_path / "scripts" / "settings.json"
    json_path.write_text(r'{"directory": "\\\\server\\share\\data"}', encoding="utf-8")

    findings = acceptance.find_absolute_path_literals(tmp_path)

    assert [(row["file"], row["line"], row["context"]) for row in findings] == [
        ("scripts/portable.py", 1, "docstring"),
        ("scripts/portable.py", 2, "source_to_review"),
        ("scripts/portable.py", 4, "source_to_review"),
        ("scripts/settings.json", 1, "source_to_review"),
    ]


def test_path_only_mode_preserves_an_existing_acceptance_report(tmp_path, monkeypatch):
    previous = tmp_path / "test_results_nfr"
    previous.mkdir()
    sentinel = previous / "report.txt"
    sentinel.write_text("previous evidence", encoding="utf-8")
    monkeypatch.setattr(acceptance, "ROOT", tmp_path)
    monkeypatch.setattr(acceptance, "OUT", previous)
    output = tmp_path / "path audit" / "findings.csv"

    assert acceptance.main(["--path-audit", str(output)]) == 0
    assert output.read_text(encoding="utf-8-sig").splitlines() == ["file,line,pattern,context,snippet"]
    assert sentinel.read_text(encoding="utf-8") == "previous evidence"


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


def test_training_script_audit_diagnoses_crlf_without_passing_the_digest(tmp_path):
    script = tmp_path / "train_fixture.py"
    original = b"print(1)\n"
    metadata = {"training_script": script.name, "training_script_sha256": hashlib.sha256(original).hexdigest()}
    script.write_bytes(original.replace(b"\n", b"\r\n"))

    result = training_script_check(tmp_path, tmp_path, metadata)
    assert result["sha256_matches"] is False
    assert result["lf_variant_matches"] is True

    script.write_bytes(b"print(2)\r\n")
    assert training_script_check(tmp_path, tmp_path, metadata)["lf_variant_matches"] is False
    script.write_bytes(original)
    assert training_script_check(tmp_path, tmp_path, metadata)["sha256_matches"] is True


def test_resource_audit_distinguishes_nonparametric_explanations_and_false_values():
    card = {
        "model_profile": {"parameter_count": 0, "parameter_count_text": "Nonparametric",
                          "flops_text": "Depends on input size"},
        "resource_requirements": {"min_cpu_cores": 1, "min_gpu_count": 0, "min_memory_mb": 128,
                                  "min_bandwidth_mbps": 4.5},
    }
    assert resource_profile_gaps(card) == []
    card["resource_requirements"].update(min_cpu_cores=True, min_bandwidth_mbps="unknown")
    assert resource_profile_gaps(card) == [
        "resource_requirements.min_cpu_cores",
        "resource_requirements.min_bandwidth_mbps",
    ]


def test_active_resource_audit_matches_exact_version_and_backend():
    entry = {"algorithm_id": "text_fixture", "version": "1.0.0", "backend_type": "onnx"}
    report = audit_active_profiles(
        {"algorithms": [entry, {**entry, "algorithm_id": "remote_only"}]},
        [
            {**entry, "path": "correct.yaml"},
            {**entry, "version": "2.0.0", "path": "other-version.yaml"},
            {**entry, "backend_type": "python_http_service", "path": "other-backend.yaml"},
        ],
    )
    assert report["active_count"] == 2
    assert report["entries_without_local_card"] == 1
    assert report["entries_with_gaps"] == 2
    assert report["entries"][0]["source_cards"] == []
    assert report["entries"][1]["source_cards"] == ["correct.yaml"]


def test_resource_baseline_keeps_candidate_versions_and_unobserved_registry_separate():
    baseline = {"assets": {"text_fixture": ["bandwidth_requirement", "compute_resource"],
                           "missing_fixture": ["params"]}}
    bandwidth = "resource_requirements.min_bandwidth_mbps"
    memory = "resource_requirements.min_memory_mb"
    first = {"algorithm_id": "text_fixture", "version": "1.0.0", "backend_type": "onnx"}
    second = {**first, "version": "2.0.0"}
    local = [
        {**first, "path": "v1.yaml", "resource_profile_gaps": [bandwidth]},
        {**second, "path": "v2.yaml", "resource_profile_gaps": [memory]},
    ]
    active = audit_active_profiles({"algorithms": [second]}, local)
    report = audit_resource_baseline(baseline, local, active)

    assert report["historical_asset_count"] == 2
    assert report["historical_gap_count"] == 3
    assert report["asset_ids_without_local_card"] == ["missing_fixture"]
    assert report["asset_ids_without_active_entry"] == ["missing_fixture"]
    asset = report["assets"][0]
    assert [candidate["baseline_field_gaps"] for candidate in asset["local_candidates"]] == [
        {"bandwidth_requirement": [bandwidth], "compute_resource": []},
        {"bandwidth_requirement": [], "compute_resource": [memory]},
    ]
    assert asset["active_candidates"][0]["source_cards"] == ["v2.yaml"]
    assert asset["active_candidates"][0]["baseline_field_gaps"]["bandwidth_requirement"] == [bandwidth]
    assert audit_resource_baseline(baseline, local)["assets"][0]["active_candidates"] is None


def test_shared_contract_audit_reports_drift_without_mutating_sources(tmp_path):
    for package in ("algorithmrepo", "commander"):
        target = tmp_path / package / "services/a2a_algorithms_common"
        target.mkdir(parents=True)
        (target / "clustering.py").write_text("same\n", encoding="utf-8")
        (target / "federated_fedavg.py").write_text("same\n", encoding="utf-8")
        (target / "http_service.py").write_text("same\n", encoding="utf-8")
        (target / "service_predictors.py").write_text(package + "\n", encoding="utf-8")

    report = shared_contract_audit(tmp_path)
    assert report["drift_count"] == 1
    assert [entry["status"] for entry in report["entries"]] == ["MATCH", "MATCH", "MATCH", "DRIFT"]
