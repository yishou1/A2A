"""Inspect only the resource declarations of versioned algorithm cards."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from math import isfinite
from pathlib import Path
from typing import Any


def _number(value: Any) -> bool:
    return (type(value) is int or (type(value) is float and isfinite(value))) and value >= 0


def _evidence(value: Any) -> Any:
    # YAML also accepts dates, nonfinite numbers and nested objects.
    if value is None or isinstance(value, (bool, str, int)) or (type(value) is float and isfinite(value)):
        return value
    return repr(value)


def _field(section: dict, key: str) -> dict:
    value = section.get(key)
    note = section.get(key + "_text")
    note = note.strip() if isinstance(note, str) else ""
    marker, _, reason = note.partition(":")
    marker = marker.strip().lower()
    reason = reason.strip()
    is_count = key in ("parameter_count", "flops")

    if key not in section and not note:
        status = "missing"
    elif marker in ("not_applicable", "n/a"):
        explained = reason.lower() not in ("", "unknown", "unavailable", "n/a", "tbd")
        no_quantity = value is None or (_number(value) and value == 0)
        status = "not_applicable" if explained and no_quantity else "unknown"
    elif (not _number(value) or (is_count and type(value) is not int)
          or value == 0 or marker.startswith(("unavailable", "unknown", "not_reported"))):
        status = "unknown"
    else:
        status = "declared"
    return {"status": status, "value": _evidence(value), "note": note, "key": key}


def _compute(resources: dict) -> dict:
    # A memory size alone does not identify a suitable processor.
    keys = ("min_cpu_cores", "min_gpu_count", "gpu_type", "min_memory_mb", "min_vram_mb")
    values = {k: resources[k] for k in keys if k in resources}
    processors = [values[k] for k in ("min_cpu_cores", "min_gpu_count") if k in values]
    note = resources.get("compute_resource_text")
    if isinstance(note, str) and note.strip():
        marker = note.partition(":")[0].strip().lower()
        annotation = _field(resources, "compute_resource")
        if marker in {"not_applicable", "n/a"} or marker.startswith(("unknown", "unavailable", "not_reported")):
            if values:
                annotation["status"] = "unknown"
            annotation["value"] = {k: _evidence(v) for k, v in values.items()}
            return annotation
    if not values:
        status = "unknown" if note else "missing"
    elif (all(_number(v) for k, v in values.items() if k != "gpu_type")
          and any(v > 0 for v in processors)):
        status = "declared"
    else:
        status = "unknown"
    return {"status": status, "value": {k: _evidence(v) for k, v in values.items()},
            "note": note if isinstance(note, str) else ""}


def resource_fields(card: dict) -> dict:
    profile = card.get("model_profile")
    resources = card.get("resource_requirements")
    profile = profile if isinstance(profile, dict) else {}
    resources = resources if isinstance(resources, dict) else {}
    # The Mbps suffix is the unit of a declared requirement, never payload size.
    bandwidth_key = ("min_bandwidth_mbps" if "min_bandwidth_mbps" in resources
                     or "min_bandwidth_mbps_text" in resources else "bandwidth_mbps")
    return {
        "params": _field(profile, "parameter_count"),
        "flops": _field(profile, "flops"),
        "bandwidth_requirement": {**_field(resources, bandwidth_key), "unit": "Mbps"},
        "compute_resource": _compute(resources),
    }


def _column_value(field: dict) -> Any:
    if field["status"] == "not_applicable":
        return field["note"]
    if field["status"] != "declared":
        return ""
    value = field["value"]
    if "unit" in field:
        return f"{value} {field['unit']}"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value


def resource_columns(card: dict) -> dict:
    return {name: _column_value(field) for name, field in resource_fields(card).items()}


def bandwidth_declaration(card: dict) -> str:
    return _column_value(resource_fields(card)["bandwidth_requirement"])


def write_resource_audit(packages: list, root: Path, report_dir: Path, requested_ids=()) -> int:
    rows = []
    counts: dict[str, Counter] = {}
    identity_issues = defaultdict(list)
    present_ids = set()
    for package, card in packages:
        fields = resource_fields(card)
        issues = []
        for field, record in fields.items():
            status = record["status"]
            counts.setdefault(field, Counter())[status] += 1
            if status in ("missing", "unknown"):
                issues.append(field)
        if card.get("_load_error"):
            issues.append(card["_load_error"])
        version, backend = card.get("version"), card.get("backend_type")
        if not isinstance(version, str) or version != package.name:
            issues.append("card version missing or differs from directory")
        valid_backend = isinstance(backend, str) and bool(backend.strip())
        if not valid_backend:
            issues.append("missing or invalid backend_type")
        aid = card.get("algorithm_id")
        if not isinstance(aid, str) or not aid.strip():
            issues.append("missing or invalid algorithm_id")
        else:
            present_ids.add(aid)
            if aid != package.parent.name:
                issues.append("card algorithm_id differs from directory")
            if isinstance(version, str) and valid_backend:
                identity_issues[(aid, version, backend)].append(issues)
        rows.append({
            "card": (package.relative_to(root) / "algorithm_card.yaml").as_posix(),
            "algorithm_id": _evidence(card.get("algorithm_id")), "version": _evidence(card.get("version")),
            "backend_type": _evidence(card.get("backend_type")),
            "card_status": _evidence(card.get("status")), "fields": fields, "issues": issues,
        })

    for matches in identity_issues.values():
        if len(matches) > 1:
            for issues in matches:
                issues.append("duplicate card identity")
    gaps = sum(bool(row["issues"]) for row in rows)
    missing_ids = sorted(set(requested_ids) - present_ids)
    report_dir.mkdir(parents=True, exist_ok=True)
    target = report_dir / "resource_audit.json"
    status = "no_matching_packages" if not rows else ("gaps" if gaps or missing_ids else "complete")
    payload = {"status": status, "scope": "Declarations in package cards; active registration and measured "
                        "values require separate evidence.",
               "packages": len(rows), "packages_with_gaps": gaps, "missing_requested_ids": missing_ids,
               "field_counts": counts, "cards": rows}
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Audited {len(rows)} cards; {gaps} with resource or identity gaps. Report: {target}")
    if not rows:
        return 2
    return int(bool(gaps or missing_ids))
