from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest
import yaml

# The integrated tree contains several script directories with the same name.
sys.path.append(str(Path(__file__).resolve().parents[3]))
from algorithmrepo.scripts import accept_all_algorithms as acceptance
from algorithmrepo.scripts.card_resource_audit import bandwidth_declaration, resource_fields
from tests_nfr_acceptance import run_nfr_acceptance as nfr


def test_byte_limit_is_not_a_bandwidth_requirement():
    card = {"constraints": {"max_request_bytes": 4096}}
    assert resource_fields(card)["bandwidth_requirement"]["status"] == "missing"
    assert bandwidth_declaration(card) == ""


@pytest.mark.parametrize(("resources", "status", "display"), [
    ({"min_bandwidth_mbps": 2.5}, "declared", "2.5 Mbps"),
    ({"bandwidth_mbps": True}, "unknown", ""),
    ({"bandwidth_mbps": 0}, "unknown", ""),
    ({"bandwidth_mbps": float("nan")}, "unknown", ""),
    ({"bandwidth_mbps": None}, "unknown", ""),
    ({"bandwidth_mbps_text": "not_applicable: "}, "unknown", ""),
    ({"bandwidth_mbps_text": "not_applicable: local file input"}, "not_applicable",
     "not_applicable: local file input"),
])
def test_bandwidth_requires_a_quantity_or_an_explained_exception(resources, status, display):
    card = {"resource_requirements": resources}
    assert resource_fields(card)["bandwidth_requirement"]["status"] == status
    assert bandwidth_declaration(card) == display


def test_model_and_compute_fields_keep_exceptions_and_unknowns_separate():
    fields = resource_fields({
        "model_profile": {"parameter_count": 0, "parameter_count_text": "unavailable: model not pinned",
                          "flops": 0, "flops_text": "not_applicable: lookup table"},
        "resource_requirements": {"min_memory_mb": 512},
    })
    assert fields["params"]["status"] == "unknown"
    assert fields["flops"]["status"] == "not_applicable"
    assert fields["compute_resource"]["status"] == "unknown"


def test_explicit_unknown_compute_requirement_keeps_numeric_placeholder_unverified():
    card = {"resource_requirements": {"min_cpu_cores": 1, "compute_resource_text": "unknown: pending verification"}}
    assert resource_fields(card)["compute_resource"]["status"] == "unknown"


def test_resource_audit_checks_duplicate_misfiled_and_missing_requested_ids(tmp_path, monkeypatch):
    examples = tmp_path / "examples"
    output = tmp_path / "report"
    card = {"algorithm_id": "sample", "version": "1.0.0", "backend_type": "onnx",
            "model_profile": {"parameter_count": 1, "flops": 10},
            "resource_requirements": {"min_cpu_cores": 1, "min_bandwidth_mbps": 1}}
    for dirname in ["sample", "alias"]:
        folder = examples / dirname / "1.0.0"
        folder.mkdir(parents=True)
        (folder / "algorithm_card.yaml").write_text(yaml.safe_dump(card), encoding="utf-8")
    monkeypatch.setattr(acceptance, "ROOT", tmp_path)
    monkeypatch.setattr(acceptance, "EXAMPLES", examples)
    monkeypatch.setattr(sys, "argv", ["audit", "--resource-audit", "--algorithm", "sample",
                                      "--algorithm", "absent", "--report-dir", str(output)])
    assert acceptance.main() == 1
    report = json.loads((output / "resource_audit.json").read_bytes())
    assert report["missing_requested_ids"] == ["absent"]
    assert report["packages_with_gaps"] == 2
    by_file = {row["card"]: row["issues"] for row in report["cards"]}
    assert by_file["examples/sample/1.0.0/algorithm_card.yaml"] == ["duplicate card identity"]
    assert set(by_file["examples/alias/1.0.0/algorithm_card.yaml"]) == {
        "card algorithm_id differs from directory", "duplicate card identity"}
    (examples / "alias/1.0.0/algorithm_card.yaml").unlink()
    assert acceptance.main() == 1  # The remaining card is complete, but a requested asset is absent.


def test_registry_report_binds_resource_values_to_exact_version_and_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(nfr, "ROOT", tmp_path)
    monkeypatch.setattr(nfr, "OUT", tmp_path / "report")
    monkeypatch.setattr(nfr, "REQUIRED_FUNCTION_POINTS", [])
    monkeypatch.setattr(nfr, "FUNCTION_POINT_HINTS", {})
    first = {
        "algorithm_id": "sample", "version": "1.0.0", "backend_type": "offline",
        "status": "validated", "model_profile": {"parameter_count": 16, "flops": 32},
        "resource_requirements": {"min_cpu_cores": 1, "min_bandwidth_mbps": 2},
    }
    newer = {**first, "version": "2.0.0", "resource_requirements": {"min_memory_mb": 128},
             "model_profile": {"parameter_count_text": "unknown", "flops": 0}}
    another_backend = {**newer, "backend_type": "alternate", "status": "active"}
    key = {name: first[name] for name in ("algorithm_id", "version", "backend_type")}
    registry = [
        {"card": first, "key": key, "status": "active"},
        {"card": newer, "active": False},
        another_backend,
        {"card": newer, "key": key, "status": "active"},
    ]
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"entries": registry}), encoding="utf-8")
    result = nfr.nfr01(registry, registry_path)["measurements"]
    assert result["unique_algorithm_count"] == 1
    assert result["registry_key_count"] == 3
    assert result["confirmed_active_key_count"] == result["unknown_registration_key_count"] == 1
    assert len(result["registry_identity_issues"]) == 1
    assert [r["version"] for r in result["missing_model_attributes"]] == ["2.0.0", "2.0.0"]
    with (nfr.OUT / "NFR-01_model_catalog.csv").open(encoding="utf-8-sig", newline="") as stream:
        old, updated, alternate = csv.DictReader(stream)
    assert [row["active"] for row in (old, updated, alternate)] == ["active", "inactive", "unknown"]
    assert old["compute_resource"] == '{"min_cpu_cores": 1}'
    assert old["bandwidth_requirement"] == "2 Mbps"
    assert all(updated[k] == "" for k in ("params", "flops", "compute_resource", "bandwidth_requirement"))
    assert alternate["backend_type"] == "alternate"
    assert all(row["evidence_file"] == "registry.json" for row in (old, updated, alternate))


def test_card_path_does_not_substitute_a_different_version(tmp_path, monkeypatch):
    monkeypatch.setattr(nfr, "ROOT", tmp_path)
    package = tmp_path / "algorithmrepo" / "examples" / "sample" / "1.0.0"
    package.mkdir(parents=True)
    (package / "algorithm_card.yaml").touch()
    assert nfr.evidence_path_for_card({"algorithm_id": "sample", "version": "2.0.0"}, None) == ""
    assert nfr.evidence_path_for_card({"algorithm_id": "sample"}, None) == ""
    assert nfr.evidence_path_for_card({"algorithm_id": "sample", "version": "1.0.0"}, None) == str(
        (package / "algorithm_card.yaml").relative_to(tmp_path)
    )


def test_offline_entry_point_reports_both_versions_without_touching_runtime(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    examples = root / "examples"
    card = {"algorithm_id": "sample", "backend_type": "onnx", "model_profile": {"parameter_count": 10, "flops": 20},
            "resource_requirements": {"min_cpu_cores": 1, "min_bandwidth_mbps": 2}}
    for version in ("1.0.0", "1.1.0"):
        path = examples / "sample" / version / "algorithm_card.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(yaml.safe_dump(dict(card, version=version)), encoding="utf-8")
    bad = examples / "broken" / "1.0.0" / "algorithm_card.yaml"
    bad.parent.mkdir(parents=True)
    bad.write_text("[", encoding="utf-8")

    output = tmp_path / "output"
    output.mkdir()
    registry = output / "registry.json"
    registry.write_text("existing", encoding="utf-8")
    monkeypatch.setattr(acceptance, "ROOT", root)
    monkeypatch.setattr(acceptance, "EXAMPLES", examples)
    monkeypatch.setattr(sys, "argv", ["accept_all_algorithms.py", "--resource-audit",
                                     "--report-dir", str(output)])
    assert acceptance.main() == 1
    result = json.loads((output / "resource_audit.json").read_text(encoding="utf-8"))
    assert result["packages"] == 3
    assert result["packages_with_gaps"] == 1
    assert result["field_counts"]["bandwidth_requirement"] == {"declared": 2, "missing": 1}
    assert [row["version"] for row in result["cards"] if row["algorithm_id"] == "sample"] == ["1.0.0", "1.1.0"]
    assert registry.read_text(encoding="utf-8") == "existing"
    monkeypatch.setattr(sys, "argv", sys.argv + ["--algorithm", "sample"])
    assert acceptance.main() == 0
    first = examples / "sample" / "1.0.0" / "algorithm_card.yaml"
    first.write_text(yaml.safe_dump(dict(card, version="1.0.0", backend_type=[])), encoding="utf-8")
    assert acceptance.main() == 1
    invalid = json.loads((output / "resource_audit.json").read_text(encoding="utf-8"))
    assert invalid["cards"][0]["issues"] == ["missing or invalid backend_type"]


def test_unusual_yaml_values_still_produce_strict_json(tmp_path, monkeypatch):
    root = tmp_path / "catalog"
    package = root / "examples" / "sample" / "1.0.0"
    package.mkdir(parents=True)
    (package / "algorithm_card.yaml").write_text(
        "algorithm_id: sample\nversion: 1.0.0\nstatus: 2026-12-07\n"
        "model_profile: {parameter_count: .nan, flops: 2026-12-07}\n"
        "resource_requirements: {min_bandwidth_mbps: .inf, min_cpu_cores: 2026-12-07}\n",
        encoding="utf-8",
    )
    output = tmp_path / "report"
    monkeypatch.setattr(acceptance, "ROOT", root)
    monkeypatch.setattr(acceptance, "EXAMPLES", root / "examples")
    monkeypatch.setattr(sys, "argv", ["accept_all_algorithms.py", "--resource-audit",
                                     "--report-dir", str(output)])
    assert acceptance.main() == 1

    def reject_nonfinite(token):
        raise AssertionError(token)

    report = json.loads((output / "resource_audit.json").read_text(encoding="utf-8"),
                        parse_constant=reject_nonfinite)
    row = report["cards"][0]
    assert row["card_status"] == "datetime.date(2026, 12, 7)"
    assert all(item["status"] == "unknown" for item in row["fields"].values())
    monkeypatch.setattr(sys, "argv", sys.argv + ["--algorithm", "no-such-fixture"])
    assert acceptance.main() == 2
    empty = json.loads((output / "resource_audit.json").read_text(encoding="utf-8"))
    assert empty["status"] == "no_matching_packages"
    assert empty["cards"] == [] and empty["missing_requested_ids"] == ["no-such-fixture"]
