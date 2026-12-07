"""Check the evidence available for SRS-MOD-003 in an exported run archive."""

import argparse
import json
import math
from pathlib import Path
import sys


def audit_dispatch_evidence(document):
    manifest = document.get("data", document)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("workflow_views"), list):
        raise ValueError("A run archive with workflow_views is required")

    counts = {
        "decisions": 0,
        "multiple_rankable_candidates": 0,
        "single_rankable_candidate": 0,
        "no_rankable_candidates": 0,
        "consistent_selection_records": 0,
        "decisions_with_resource_inputs": 0,
        "decisions_with_link_inputs": 0,
        "decisions_with_completed_activity": 0,
        "display_only_candidates": 0,
    }
    run_id = manifest.get("run_id")
    for view in manifest["workflow_views"]:
        view_run_id = (view.get("run") or {}).get("run_id")
        if view_run_id and view_run_id != run_id:
            continue
        completed_items = {
            (row.get("role"), row.get("work_item"))
            for row in view.get("scoring_observations", [])
            if row.get("work_item")
            and row.get("status") in {"completed", "done", "success", "succeeded"}
            and not row.get("is_mock") and not row.get("is_stub")
        }
        for decision in view.get("agent_selections", []):
            counts["decisions"] += 1
            rankable = {
                row["instance_key"]: row for row in decision.get("candidates", [])
                if row.get("instance_key") and row.get("accepted") is True
                and not row.get("skipped") and not row.get("comparison_only")
                and type(row.get("score")) in (int, float) and math.isfinite(row["score"])
            }
            size = len(rankable)
            category = ("multiple_rankable_candidates" if size > 1 else
                        "single_rankable_candidate" if size else "no_rankable_candidates")
            counts[category] += 1
            selected = [key for key, row in rankable.items() if row.get("selected") is True]
            consistent_selection = bool(decision.get("selected_instance")) and selected == [decision["selected_instance"]]
            if consistent_selection:
                counts["consistent_selection_records"] += 1
            selected_row = rankable[selected[0]] if consistent_selection else {}
            components = selected_row.get("components") or {}
            inputs = components.get("inputs") or {}
            assumed = set(components.get("assumed_fields") or [])
            if (inputs.get("cpu_percent") is not None and inputs.get("memory_percent") is not None
                    and not assumed.intersection({"resource_cpu_percent", "resource_memory_percent"})):
                counts["decisions_with_resource_inputs"] += 1
            if any(inputs.get(key) is not None and key not in assumed and f"resource_{key}" not in assumed
                   for key in ("bandwidth_mbps", "link_stability", "link_up")):
                counts["decisions_with_link_inputs"] += 1
            if (decision.get("role"), decision.get("work_item")) in completed_items:
                counts["decisions_with_completed_activity"] += 1

    scores = manifest.get("scores") or {}
    counts["display_only_candidates"] = sum(
        row.get("comparison_only") is True
        for decision in scores.get("agent_selections", [])
        for row in decision.get("comparison_candidates", [])
    )
    if counts["multiple_rankable_candidates"] < 2:
        status = "INSUFFICIENT_COMPARISONS"
    else:
        status = "REVIEW_REQUIRED"
    return {
        "requirement": "SRS-MOD-003",
        "run_id": run_id,
        "status": status,
        "counts": counts,
        "formal_acceptance": "not_evaluated",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", help="Exported JSON archive, or '-' to read standard input")
    parser.add_argument("--output", type=Path, help="Write the report to a new file")
    args = parser.parse_args()
    source = sys.stdin.read() if args.archive == "-" else Path(args.archive).read_text(encoding="utf-8-sig")
    try:
        result = audit_dispatch_evidence(json.loads(source))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    report = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(report)
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
