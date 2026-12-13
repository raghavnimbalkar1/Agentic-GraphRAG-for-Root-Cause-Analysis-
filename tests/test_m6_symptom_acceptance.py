"""Symptom-first evaluation controls never interact with the provider or runtime."""

import json

import pytest

from eval.m6_symptom_acceptance import prepare
from eval.shadow_campaign import check_campaign
from eval.shadow_replay import _read_json, load_inputs


@pytest.fixture(scope="module")
def frozen(tmp_path_factory):
    output = tmp_path_factory.mktemp("symptom-campaign") / "preflight"
    result = prepare(output)
    _, plan = check_campaign(output / "campaign")
    return output, result, {case.case_id: case for case in plan.cases}


def test_all_offline_controls_pass_without_claiming_model_acceptance(frozen):
    output, result, _ = frozen
    assessment = _read_json(output / "offline-assessment.json")
    assert result["fixed_preflights_passed"]
    assert len(result["cases"]) == 6 and sum(len(row["epoch_controls_passed"]) for row in result["cases"]) == 8
    assert all(row["candidate_lifecycle_matches"] for row in result["cases"])
    assert result["planned_model_trials"] == result["model_trials_not_run"] == 12
    assert result["proposed_call_ceiling"] == 64 and result["new_model_calls"] == 0
    assert not any(result[field] for field in ("execution_authorized", "model_trial_authorized", "held_out_independently_verified"))
    assert not assessment["all_planned_trials_passed"]
    assert {trial["status"] for trial in assessment["trials"]} == {"not_run"}


def test_only_symptom_and_fresh_collected_context_pass_to_the_policy(frozen):
    output, _, cases = frozen
    for case in cases.values():
        for path in case.inputs:
            value = load_inputs(output / "campaign" / path)
            assert not any(label in json.dumps(value.wire_dump()) for label in ("expected", "clue_service", "root_cause"))
            trigger = next(row.payload for row in value.records if row.payload["evidence_id"] == value.symptom_evidence_id)
            assert trigger["service_id"] == "frontend"
            assert len([step for step in trigger["steps"] if not step["success"]]) == 1


@pytest.mark.parametrize("name,root", [("cart-resource-to-readiness", "cartservice"), ("cart-observation-lost", None)])
def test_later_epoch_retires_old_candidate_even_if_no_replacement(frozen, name, root):
    output, _, cases = frozen
    case = cases[name]
    first, second = (load_inputs(output / "campaign" / path) for path in case.inputs)
    assert first.symptom_evidence_id != second.symptom_evidence_id
    assert second.as_of.timestamp() - first.as_of.timestamp() == 5
    assert all(row in second.records for row in first.records)
    baseline = _read_json(output / "campaign" / name / "fixed.json")
    retired = baseline["candidates"][0]
    assert retired["state"] == "superseded" and retired["proposal"]["service_id"] == "redis-cart"
    assert retired["retired_at_cutoff"] == second.as_of.isoformat()
    if root is None:
        assert baseline["current_candidate"] is None
        assert baseline["epochs"][-1]["report"]["result"]["reason"] == "insufficient_evidence"
    else:
        assert baseline["current_candidate"]["proposal"]["service_id"] == root
        assert baseline["current_candidate"]["epoch"] == 2


def test_repreparation_keeps_input_digests_and_cannot_overwrite(frozen, tmp_path):
    output, _, original = frozen
    with pytest.raises(FileExistsError):
        prepare(output)
    other = tmp_path / "other-campaign"
    prepare(other)
    _, copy = check_campaign(other / "campaign")
    assert {case.case_id: case.controls for case in copy.cases} == {key: case.controls for key, case in original.items()}


def test_focused_development_freeze_keeps_same_inputs_and_one_repeat(frozen, tmp_path):
    _, _, original = frozen
    names = ("unrelated-fault-distractor", "cart-observation-lost", "unsupported-cache-condition")
    output = tmp_path / "regression"
    result = prepare(output, case_ids=names)
    body, plan = check_campaign(output / "campaign")
    assert plan.repetitions == 1 and len(body["schedule"]) == 3
    assert result["proposed_call_ceiling"] == 16 and result["new_model_calls"] == 0
    assert {case.case_id for case in plan.cases} == set(names)
    assert all(case.controls == original[case.case_id].controls and case.cohort == "development" for case in plan.cases)
    for invalid in (("nonsense",), (names[0], names[0])):
        with pytest.raises(ValueError, match="known symptom cases"):
            prepare(tmp_path / "invalid", case_ids=invalid)
        assert not (tmp_path / "invalid").exists()
