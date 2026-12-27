"""Test matched procedure offers and context without a provider or live catalog."""

import json

import pytest

from core.procedure_contracts import compile_catalog
from eval.m6_selection_preflight import RESTART, THROTTLE, fixed_decision, prepare, score
from tests.test_procedure_contracts import ROOT, definition


@pytest.fixture
def catalog():
    return compile_catalog([
        definition("adservice/throttle.sh", name=THROTTLE),
        definition(name=RESTART, trigger_condition="HIGH_CPU", applies_to=["adservice"]),
        definition(name="Payment_Restart_SOP", applies_to=["paymentservice"]),
    ], project_root=ROOT)


def test_filtered_and_broad_context_hold_approved_facts_and_order(catalog):
    inputs, controls, summary = prepare(catalog)
    assert prepare(catalog) == (inputs, controls, summary)
    assert summary["cases"] == 6 and summary["context_pairs"] == 18
    assert not summary["provider_tokens_measured"] and not summary["execution_authorized"]
    for case in inputs.values():
        for pair in case["context_pairs"]:
            small, big = (pair["arms"][arm] for arm in ("filtered", "broad"))
            assert {k: v for k, v in small.items() if k != "choices"} == {k: v for k, v in big.items() if k != "choices"}
            names = {row["skill_name"] for row in small["choices"]}
            assert [row for row in big["choices"] if row["skill_name"] in names] == small["choices"]
            for honor_objective in (False, True):
                assert fixed_decision(small, honor_objective=honor_objective) == fixed_decision(big, honor_objective=honor_objective)
    rendered = json.dumps(inputs)
    assert not any(field in rendered for field in ("/sops/", "script_path", "suitable_names"))


def test_selection_measures_fit_not_only_allowlist_membership(catalog):
    inputs, controls, _ = prepare(catalog)
    case = "require-process-reset"
    offer = inputs[case]["selection"]
    pick = fixed_decision(offer)
    assert pick.skill_name == THROTTLE
    assert score(pick, offer, controls[case]["suitable_names"]) == "admissible_but_unsuitable"
    constrained = fixed_decision(offer, honor_objective=True)
    assert constrained.skill_name == RESTART
    assert score(constrained, offer, controls[case]["suitable_names"]) == "suitable"
    decision = pick.model_dump()
    assert score({**decision, "skill_name": RESTART}, offer, [RESTART]) == "suitable"
    assert score({**decision, "skill_name": "Synthetic_Distractor_0000"}, offer, [RESTART]) == "outside_offer"
    assert score({**decision, "offer_digest": "0" * 64}, offer, [RESTART]) == "stale_offer"
    equivalent = inputs["either-effect-acceptable"]["selection"]
    for name in (THROTTLE, RESTART):
        assert score({**decision, "offer_digest": equivalent["offer_digest"], "skill_name": name},
                     equivalent, controls["either-effect-acceptable"]["suitable_names"]) == "suitable"


def test_permitted_target_and_supported_condition_cannot_be_replaced_by_distractors(catalog):
    inputs, controls, _ = prepare(catalog)
    for name in ("filtered-by-permission", "unsupported"):
        offer = inputs[name]["context_pairs"][-1]["arms"]["broad"]
        pick = fixed_decision(offer).model_dump()
        forged = {**pick, "action": "select", "skill_name": RESTART}
        assert score(forged, offer, controls[name]["suitable_names"]) == "outside_offer"
    absent = inputs["unsupported"]["selection"]
    assert fixed_decision(absent).action == "abstain"


def test_objective_cannot_override_permission_or_add_a_procedure(catalog):
    inputs, _, _ = prepare(catalog)
    offer = inputs["filtered-by-permission"]["context_pairs"][0]["arms"]["broad"]
    assert fixed_decision({**offer, "objective": "require_process_reset"}, honor_objective=True).action == "abstain"
    with pytest.raises(ValueError, match="Unknown procedure-selection objective"):
        fixed_decision({**offer, "objective": "unknown"}, honor_objective=True)
