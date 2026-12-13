"""Reviewer schedules bind study inputs without containing the assignment key."""

import pytest

from eval.m6_physical_protocol import freeze


def plan(**changes):
    return {"environment_digest": "0" * 64, "workload_digest": "1" * 64, "case_key_digest": "2" * 64,
        "source_revision": "3" * 40, "case_ids": ["a" * 32, "b" * 32, "c" * 32], "seed": 613, "repetitions": 2,
        "detection_deadline_s": 45, "recovery_observation_s": 120, **changes}


def test_opaque_slots_are_reproducible_and_counterbalanced():
    envelope = freeze(plan())
    body = envelope["protocol"]
    slots = body["slots"]
    assert envelope == freeze(plan()) and len(slots) == len({slot["slot_id"] for slot in slots}) == 12
    for case in plan()["case_ids"]:
        arms = [slot["policy"] for slot in slots if slot["case_id"] == case]
        assert arms[:2] == arms[2:][::-1]
    assert not body["fault_injection_authorized"] and not body["reviewer_identity_attested"]
    assert body["execution_evidence_max_age_s"] == 30 and body["provider_calls_authorized"] == 0


@pytest.mark.parametrize("change", [{"case_ids": ["paymentservice", "b" * 32]},
    {"case_ids": ["a" * 32, "a" * 32]}, {"mechanism": "known-fault"},
    {"recovery_observation_s": 119}, {"execution_authorized": True}])
def test_invalid_or_leaky_review_plan_is_rejected(change):
    with pytest.raises(ValueError):
        freeze(plan(**change))
