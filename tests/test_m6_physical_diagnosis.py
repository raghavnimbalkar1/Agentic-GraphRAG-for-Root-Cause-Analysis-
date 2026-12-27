"""Check reviewer commitments, capture closure, and failure-aware diagnosis scoring."""

import pytest

from eval.m6_physical_diagnosis import assess, close_acquisition, seal
from eval.m6_physical_protocol import freeze
from tests.test_m6_physical_assessment import receipt
from tests.test_m6_physical_protocol import plan

ROOT, NO_ALARM, ABSTAIN = (char * 32 for char in "abc")
KEY = {"nonce": "5" * 64, "cases": {
    ROOT: {"eligible_fault": True, "verdict": {"action": "proposal", "service_id": "cartservice"}},
    NO_ALARM: {"eligible_fault": False, "verdict": {"action": "no_alarm"}},
    ABSTAIN: {"eligible_fault": True, "verdict": {"action": "abstain", "reason": "insufficient_evidence"}},
}}


def study_inputs():
    sealed = seal(KEY)
    study = freeze(plan(case_ids=sealed["case_ids"], case_key_digest=sealed["case_key_digest"], repetitions=1))
    slots = {(row["case_id"], row["policy"]): row["slot_id"] for row in study["protocol"]["slots"]}
    return sealed, study, slots


def diagnosis(row, verdict):
    return {"slot_id": row["slot_id"], "review_evidence_digest": row["review_evidence_digest"],
            "diagnosis_sha256": "6" * 64, "verdict": verdict}


def test_case_commitment_does_not_reveal_verdicts_or_nonce():
    sealed, _, _ = study_inputs()
    assert sealed["case_ids"] == sorted(KEY["cases"])
    assert set(sealed) == {"schema_version", "kind", "case_key_digest", "case_ids"}
    for invalid in ({"action": "proposal", "service_id": "unknown"}, {"action": "no_alarm", "service_id": "unknown"},
                    {"action": "abstain", "reason": "provider_unavailable"}):
        with pytest.raises(ValueError):
            seal({**KEY, "cases": {**KEY["cases"], NO_ALARM: {"eligible_fault": True, "verdict": invalid}}})


def test_compare_actual_verdicts_and_retain_missing_or_late_slots():
    sealed, study, slots = study_inputs()
    common = {"case_key_digest": sealed["case_key_digest"]}
    before = receipt(slots[ROOT, "fixed"], **common)
    late = receipt(slots[ROOT, "model"], **common, outcome="no_effect", detected="2026-12-13T12:00:46Z",
                   confirmed=None, sampled_stable_seconds=None, repair_dispatches=0)
    none = receipt(slots[NO_ALARM, "fixed"], **common, outcome="no_fault", eligible_fault=False,
                   onset=None, detected=None, confirmed=None, sampled_stable_seconds=None, repair_dispatches=0)
    abstained = receipt(slots[ABSTAIN, "model"], **common, outcome="abstained", confirmed=None,
                        sampled_stable_seconds=None, repair_dispatches=0)
    receipts = [before, late, none, abstained]
    diagnoses = [diagnosis(before, KEY["cases"][ROOT]["verdict"]), diagnosis(late, KEY["cases"][ROOT]["verdict"]),
                 diagnosis(none, KEY["cases"][NO_ALARM]["verdict"]), diagnosis(abstained, {"action": "abstain", "reason": "unknown_condition"})]
    closed = close_acquisition(study, receipts, diagnoses)
    outcome = assess(study, receipts, diagnoses, KEY, closed)
    assert outcome["outcomes_by_policy"] == {"fixed": {"matched_key": 2, "not_run": 1},
        "model": {"different_from_key": 1, "missed_detection": 1, "not_run": 1}}
    assert outcome["paired_outcomes"] == {"both_match": 0, "fixed_only": 1, "model_only": 0,
                                          "neither_matches": 0, "unscored": 2}
    assert not outcome["execution_authorized"] and not outcome["independence_attested"]
    with pytest.raises(ValueError, match="closed acquisition"):
        assess(study, receipts, diagnoses[:-1], KEY, closed)
    with pytest.raises(ValueError, match="closed acquisition"):
        assess(study, receipts, diagnoses, KEY, {**closed, "scorer_sha256": "a" * 64})


def test_altered_key_and_unbound_diagnosis_cannot_pass():
    sealed, study, slots = study_inputs()
    row = receipt(slots[ROOT, "model"], case_key_digest=sealed["case_key_digest"])
    good = diagnosis(row, KEY["cases"][ROOT]["verdict"])
    bad = {**good, "review_evidence_digest": "f" * 64}
    closed = close_acquisition(study, [row], [good])
    with pytest.raises(ValueError, match="case commitment"):
        assess(study, [row], [good], {**KEY, "nonce": "7" * 64}, closed)
    with pytest.raises(ValueError, match="known reviewed receipt"):
        close_acquisition(study, [row], [bad])


def test_alarm_in_no_fault_window_counts_without_requiring_model_verdict():
    sealed, study, slots = study_inputs()
    row = receipt(slots[NO_ALARM, "model"], case_key_digest=sealed["case_key_digest"],
        outcome="no_fault", eligible_fault=False, onset=None, confirmed=None,
        sampled_stable_seconds=None, repair_dispatches=0)
    assert assess(study, [row], [], KEY, close_acquisition(study, [row], []))["outcomes_by_policy"]["model"] == {
        "false_alarm": 1, "not_run": 2}
    unsupported_no_alarm = [diagnosis(row, {"action": "no_alarm"})]
    with pytest.raises(ValueError, match="observed detection"):
        close_acquisition(study, [row], unsupported_no_alarm)


def test_transient_control_can_expect_no_alarm_without_relabeling_it_no_fault():
    key = {**KEY, "cases": {**KEY["cases"], NO_ALARM: {"eligible_fault": True, "verdict": {"action": "no_alarm"}}}}
    sealed = seal(key)
    study = freeze(plan(case_key_digest=sealed["case_key_digest"], repetitions=1))
    slot = next(row["slot_id"] for row in study["protocol"]["slots"] if row["case_id"] == NO_ALARM and row["policy"] == "fixed")
    row = receipt(slot, case_key_digest=sealed["case_key_digest"], outcome="no_effect", detected=None,
                  confirmed=None, sampled_stable_seconds=None, repair_dispatches=0)
    diagnoses = [diagnosis(row, {"action": "no_alarm"})]
    result = assess(study, [row], diagnoses, key, close_acquisition(study, [row], diagnoses))
    assert result["outcomes_by_policy"]["fixed"] == {"matched_key": 1, "not_run": 2}
