import pytest

from audit_dispatch_evidence import audit_dispatch_evidence


def test_display_candidates_do_not_count_as_dispatch_evidence():
    selected = {"instance_key": "worker-1", "score": 85, "accepted": True, "selected": True}
    fixture = {"instance_key": "preview", "score": 90, "accepted": True, "comparison_only": True}
    manifest = {
        "run_id": "archive",
        "workflow_views": [{
            "agent_selections": [{
                "role": "document_review", "work_item": "review-1", "selected_instance": "worker-1",
                "candidates": [selected, fixture],
            }],
            "scoring_observations": [
                {"role": "document_review", "work_item": "review-1", "status": "completed"},
            ],
        }],
        "scores": {"agent_selections": [{"comparison_candidates": [selected, fixture]}]},
    }

    result = audit_dispatch_evidence({"data": manifest})

    assert result["status"] == "INSUFFICIENT_COMPARISONS"
    assert result["counts"]["single_rankable_candidate"] == 1
    assert result["counts"]["multiple_rankable_candidates"] == 0
    assert result["counts"]["display_only_candidates"] == 1
    assert result["counts"]["decisions_with_completed_activity"] == 1
    assert result["formal_acceptance"] == "not_evaluated"


def test_old_archive_does_not_count_unrelated_run_or_unusable_candidates():
    reference = {"instance_key": "worker", "score": 85, "accepted": True, "selected": True}
    result = audit_dispatch_evidence({
        "run_id": "current",
        "workflow_views": [
            {"run": {"run_id": "other"}, "agent_selections": [{"candidates": [reference]}]},
            {"agent_selections": [{"candidates": [{**reference, "skipped": True},
                                                {**reference, "score": None}]}]},
        ],
    })

    assert result["counts"]["decisions"] == 1
    assert result["counts"]["no_rankable_candidates"] == 1
    assert result["counts"]["consistent_selection_records"] == 0
    with pytest.raises(ValueError, match="workflow_views"):
        audit_dispatch_evidence({"scores": {}})
