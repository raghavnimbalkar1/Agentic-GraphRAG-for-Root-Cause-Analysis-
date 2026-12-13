"""Physical-study scoring preserves censoring, missing slots and comparable inputs."""

import pytest

from eval.m6_physical_assessment import assess
from eval.m6_physical_protocol import freeze
from tests.test_m6_physical_protocol import plan


def receipt(slot, **changes):
    inputs = plan()
    return {**{key: inputs[key] for key in ("environment_digest", "workload_digest", "case_key_digest", "source_revision")},
        "slot_id": slot, "review_evidence_digest": "4" * 64, "outcome": "verified_window", "eligible_fault": True,
        "onset": "2026-12-13T12:00:00Z", "detected": "2026-12-13T12:00:07Z", "confirmed": "2026-12-13T12:00:35Z",
        "follow_up_until": "2026-12-13T12:02:40Z", "sampled_stable_seconds": 120, "repair_dispatches": 1,
        "guardian_changed_runtime": False, **changes}


def test_assessment_retains_unrun_missed_and_censored_trials():
    study = freeze(plan())
    first, second, third = (row["slot_id"] for row in study["protocol"]["slots"][:3])
    rows = [receipt(first), receipt(second, outcome="mitigation_only"),
            receipt(third, outcome="missed_detection", detected=None, confirmed=None, repair_dispatches=0, sampled_stable_seconds=None)]
    result = assess(study, rows)
    a, b, c = result["trials"][:3]
    assert a["confirmed_recovery_seconds"] == 35 and a["detection_seconds"] == 7 and not a["censored_recovery"]
    assert b["confirmed_recovery_seconds"] is None and b["censored_recovery"]
    assert c["detection_seconds"] is None and c["follow_up_seconds"] == 160
    assert sum(row["status"] == "not_run" for row in result["trials"]) == 9
    assert not result["independent_review_attested_by_tool"]


@pytest.mark.parametrize("change", [{"environment_digest": "f" * 64}, {"guardian_changed_runtime": True},
    {"workload_digest": "f" * 64}, {"sampled_stable_seconds": 119}, {"follow_up_until": "2026-12-13T12:01:35Z"},
    {"confirmed": "2026-12-13T11:59:55Z"}, {"outcome": "no_fault"}])
def test_noncomparable_or_unwitnessed_receipts_are_rejected(change):
    study = freeze(plan())
    slot = study["protocol"]["slots"][0]["slot_id"]
    with pytest.raises(ValueError):
        assess(study, [receipt(slot, **change)])


def test_duplicate_receipt_and_changed_schedule_are_rejected():
    study = freeze(plan())
    row = receipt(study["protocol"]["slots"][0]["slot_id"])
    with pytest.raises(ValueError, match="duplicated"):
        assess(study, [row, row])
    study["protocol"]["slots"].pop()
    with pytest.raises(ValueError, match="no longer matches"):
        assess(study, [row])
