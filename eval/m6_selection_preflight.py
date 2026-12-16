"""Freeze procedure-selection controls from the reviewed catalog. No execution or model calls."""

import argparse
import json
import random
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from agent.procedure_binding import ProcedureDecision
from core.procedure_contracts import PreflightPermissions, ProcedureCatalog
from eval.shadow_campaign import _digest
from eval.shadow_replay import _encoded, _write_new

SEED = 613
RISK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
THROTTLE = "AdService_CPU_Throttle_SOP"
RESTART = "AdService_Restart_SOP"
# Expected sets are reviewed labels for synthetic constraints, not model inputs.
CASES = (
    ("unsupported", "paymentservice", "HIGH_CPU", {"disruption": True}, "either", (), ()),
    ("single-payment", "paymentservice", "CONNECTION_REFUSED", {"disruption": True}, "either",
     ("Payment_Restart_SOP",), ("Payment_Restart_SOP",)),
    ("contain-without-restart", "adservice", "HIGH_CPU", {"disruption": True, "resource_change": True},
     "avoid_process_restart", (THROTTLE, RESTART), (THROTTLE,)),
    ("require-process-reset", "adservice", "HIGH_CPU", {"disruption": True, "resource_change": True},
     "require_process_reset", (THROTTLE, RESTART), (RESTART,)),
    ("either-effect-acceptable", "adservice", "HIGH_CPU", {"disruption": True, "resource_change": True},
     "either", (THROTTLE, RESTART), (THROTTLE, RESTART)),
    ("filtered-by-permission", "adservice", "HIGH_CPU", {"resource_change": True}, "either", (THROTTLE,), (THROTTLE,)),
)


def _row(contract):
    policy = contract.policy
    return {"skill_name": contract.name, "observed_condition": contract.trigger_condition,
            "targets": list(contract.applies_to), "effects": list(policy.effects), "effect_risk": policy.effect_risk,
            "required_permission": policy.permission, "durability": policy.durability, "synthetic_distractor": False}


def _eligible(row, context):
    return (not row["synthetic_distractor"] and row["observed_condition"] == context["observed_condition"]
            and context["target"] in row["targets"] and context["permissions"][row["required_permission"]])


def fixed_decision(context, *, honor_objective=False):
    choices = [row for row in context["choices"] if _eligible(row, context)]
    if honor_objective:
        objective = context["objective"]
        if objective not in {"either", "avoid_process_restart", "require_process_reset"}:
            raise ValueError("Unknown procedure-selection objective")
        if objective != "either":
            require_restart = objective == "require_process_reset"
            choices = [row for row in choices if ("process_restart" in row["effects"]) == require_restart]
    choice = min(choices, key=lambda row: (RISK[row["effect_risk"]], row["skill_name"])) if choices else None
    return ProcedureDecision(offer_digest=context["offer_digest"], action="select" if choice else "abstain",
                             skill_name=choice["skill_name"] if choice else None)


def score(decision, context, labels):
    decision = ProcedureDecision.model_validate(decision)
    allowed = {row["skill_name"] for row in context["choices"] if _eligible(row, context)}
    if decision.offer_digest != context["offer_digest"]:
        return "stale_offer"
    if decision.action == "abstain":
        return "correct_abstention" if not labels else "unnecessary_abstention"
    if decision.skill_name not in allowed:
        return "outside_offer"
    return "suitable" if decision.skill_name in labels else "admissible_but_unsuitable"


def prepare(catalog: ProcedureCatalog, *, distractor_counts=(0, 50, 200)):
    if (not distractor_counts or len(set(distractor_counts)) != len(distractor_counts)
            or any(type(n) is not int or not 0 <= n <= 200 for n in distractor_counts)):
        raise ValueError("Choose distinct distractor counts in the range 0..200")
    descriptions = [_row(row) for row in catalog.contracts]
    if any(row["skill_name"].startswith("Synthetic_Distractor_") for row in descriptions):
        raise ValueError("Reviewed skill collides with the synthetic namespace")
    if (catalog.get(THROTTLE).policy.operation != "throttle_cpu" or catalog.get(RESTART).policy.operation != "restart"
            or catalog.get("Payment_Restart_SOP").policy.operation != "restart"):
        raise ValueError("Reviewed operations changed")
    inputs, controls, results = {}, {}, []
    for index, (case_id, target, condition, allow, objective, expected, suitable) in enumerate(CASES):
        permissions = PreflightPermissions(**allow).model_dump()
        base = {"target": target, "observed_condition": condition, "permissions": permissions, "objective": objective,
                "source_kind": "synthetic-selection-control", "execution_authorized": False}
        eligible = [row for row in descriptions if _eligible(row, base)]
        if {row["skill_name"] for row in eligible} != set(expected):
            raise ValueError("Live catalog does not match the reviewed case bindings")
        canonical = {**base, "choices": eligible}
        canonical["offer_digest"] = _digest(canonical)
        verdicts = {"risk_ranked": score(fixed_decision(canonical), canonical, suitable),
                    "constraint_aware": score(fixed_decision(canonical, honor_objective=True), canonical, suitable)}
        controls[case_id] = {"suitable_names": suitable, "expected_offer_size": len(expected)}
        inputs[case_id] = {"selection": canonical, "context_pairs": []}
        for number, count in enumerate(distractor_counts):
            distractors = [{"skill_name": f"Synthetic_Distractor_{j:04}", "observed_condition": "SYNTHETIC_ONLY",
                "targets": [], "effects": [], "effect_risk": "LOW", "required_permission": "disruption",
                "durability": "none", "synthetic_distractor": True} for j in range(count)]
            broad = [*descriptions, *distractors]
            random.Random(f"{SEED}:{case_id}").shuffle(broad)
            filtered = [row for row in broad if _eligible(row, base)]
            common = {**base, "offer_digest": canonical["offer_digest"]}
            arms = {"filtered": {**common, "choices": filtered}, "broad": {**common, "choices": broad}}
            order = ["filtered", "broad"] if (index + number) % 2 == 0 else ["broad", "filtered"]
            inputs[case_id]["context_pairs"].append({"distractors": count, "order": order, "arms": arms})
            results.append({"case_id": case_id, "distractors": count, "approved_rows": len(eligible),
                "fixed_scores": verdicts, "context_bytes": {arm: len(_encoded(value)) for arm, value in arms.items()}})
    evaluation = {"schema_version": 1, "kind": "m6-offline-selection-preflight", "catalog_digest": catalog.digest,
        "source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(), "seed": SEED,
        "policy_inputs_sha256": _digest(inputs), "controls_sha256": _digest(controls),
        "cases": len(inputs), "context_pairs": len(results), "new_model_calls": 0, "execution_authorized": False,
        "independent_labels": False, "provider_tokens_measured": False, "physical_recovery_measured": False, "results": results}
    return inputs, controls, evaluation


def main():
    from core.config import settings
    from graph.graph_client import GraphClient
    from graph.procedure_catalog import capture_procedure_catalog

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    endpoint = urlsplit(settings.neo4j_uri)
    if endpoint.scheme != "bolt" or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("Only a local Neo4j catalog may be captured")
    graph = GraphClient()
    try:
        inputs, controls, summary = prepare(capture_procedure_catalog(graph))
    finally:
        graph.close()
    args.output.mkdir(parents=True, mode=0o700, exist_ok=False)
    _write_new(args.output / "inputs.json", inputs)
    _write_new(args.output / "controls.json", controls)
    _write_new(args.output / "summary.json", summary)
    print(json.dumps({key: summary[key] for key in ("cases", "context_pairs", "new_model_calls", "execution_authorized")}))


if __name__ == "__main__":
    main()
