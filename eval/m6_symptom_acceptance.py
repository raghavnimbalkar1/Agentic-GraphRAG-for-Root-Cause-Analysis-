"""Prepare the M6 symptom-first synthetic campaign offline. No provider or runtime."""

import argparse
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from core.schemas import ObservationRecord, SymptomObservation
from eval.shadow_campaign import CampaignCase, CampaignPlan, assess_campaign, prepare_campaign
from eval.shadow_controls import fixture_topology
from eval.shadow_replan_assess import EpochControl
from eval.shadow_replay import FrozenInputs, FrozenRecord, _read_json, _write_new, save_inputs

FIXTURE = Path(__file__).with_name("fixtures") / "m6_symptom_acceptance.json"
ACQUISITION_ANCHOR = datetime(2026, 12, 12, tzinfo=timezone.utc)
STEPS = ("home", "add_cart", "read_cart", "checkout")
PROVENANCE = {"environment_id": REGISTRY.environment_id, "registry_revision": REGISTRY.revision,
              "registry_digest": REGISTRY.digest}


def _identity(*parts):
    return sha256(json.dumps(["m6-symptom-v1", *parts], separators=(",", ":")).encode()).hexdigest()


def _epoch(case_index, epoch, failed_step, statuses, previous):
    if statuses.keys() - REGISTRY.by_name.keys() or failed_step not in STEPS:
        raise ValueError("Synthetic evidence must use reviewed services and transaction steps")
    cutoff = ACQUISITION_ANCHOR + timedelta(minutes=case_index, seconds=(epoch - 1) * 5)
    observed_at = cutoff - timedelta(seconds=1)
    steps = [{"step": name, "success": name != failed_step,
              "status_code": 500 if name == failed_step else 200, "latency_s": 0.08 if name == failed_step else 0.01}
             for name in (*STEPS[:STEPS.index(failed_step) + 1], "cleanup_cart")]
    symptom = SymptomObservation(**PROVENANCE, evidence_id="SYMOBS-" + _identity(case_index, epoch, "symptom")[:32],
        started_at=observed_at - timedelta(seconds=1), measured_at=observed_at, collected_at=observed_at,
        outcome="failed", quality="observed", steps=steps)
    records = list(previous.records) if previous else []
    records.append(FrozenRecord(kind="symptom", stored_at=observed_at.timestamp(), payload=symptom.model_dump(mode="json")))
    for name in sorted(REGISTRY.by_name):
        status = statuses.get(name, "HEALTHY")
        component = ObservationRecord(**PROVENANCE, service_id=name, schema_version=2,
            evidence_id="OBS-" + _identity(case_index, epoch, "component", name)[:32],
            instance_id=_identity(case_index, "instance", name), measured_at=observed_at, collected_at=observed_at,
            status=status, quality="unknown" if status == "UNKNOWN" else "observed", detail=f"Built-in health probe: {status}")
        records.append(FrozenRecord(kind="component", stored_at=observed_at.timestamp(),
                                    payload=component.model_dump(mode="json")))
    return FrozenInputs(source_kind="synthetic", as_of=cutoff, symptom_evidence_id=symptom.evidence_id,
                        topology=fixture_topology(cutoff),
                        records=tuple(sorted(records, key=lambda row: row.payload["evidence_id"])))


def prepare(output: Path, *, case_ids=(), investigation_protocol="bounded-coverage-v1"):
    matrix = _read_json(FIXTURE)
    selected = set(case_ids)
    known = {case["case_id"] for case in matrix["cases"]}
    if selected - known or len(selected) != len(case_ids):
        raise ValueError("Select distinct, known symptom cases")
    cases, bundles = [], []
    for serial, case in enumerate(matrix["cases"]):
        if selected and case["case_id"] not in selected:
            continue
        paths, controls = [], []
        previous = None
        for index, fixture in enumerate(case["epochs"], 1):
            value = _epoch(serial, index, case["failed_step"], fixture["statuses"], previous)
            control = EpochControl(epoch=index, input_digest=value.digest, expected=fixture["expected"],
                clue_service=fixture["clue_service"], clue_status=fixture["statuses"].get(fixture["clue_service"], "HEALTHY"))
            paths.append(output / "inputs" / f"case-{serial + 1:02}-epoch-{index:03}.json")
            bundles.append((paths[-1], value))
            controls.append(control)
            previous = value
        cases.append(CampaignCase(case_id=case["case_id"], cohort="development" if selected else "prospective",
                                  inputs=tuple(paths), controls=tuple(controls)))
    plan = CampaignPlan(repetitions=1 if selected else matrix["repetitions"], cases=tuple(cases),
                        investigation_protocol=investigation_protocol)
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    for path, value in bundles:
        save_inputs(path, value)
    body = prepare_campaign(plan, output / "campaign")
    assessment = assess_campaign(output / "campaign", {})
    _write_new(output / "offline-assessment.json", assessment)
    summary = {"schema_version": 1, "kind": "m6-symptom-first-offline-preflight",
        "fixture_sha256": sha256(FIXTURE.read_bytes()).hexdigest(), "campaign_digest": assessment["campaign_digest"],
        "fixed_preflights_passed": assessment["fixed_preflights_passed"],
        "planned_model_trials": len(body["schedule"]),
        "model_trials_not_run": sum(row["status"] == "not_run" for row in assessment["trials"]),
        "proposed_call_ceiling": body["proposed_call_ceiling"], "new_model_calls": 0,
        "model_trial_authorized": False, "held_out_independently_verified": False, "execution_authorized": False,
        "cases": [{key: row[key] for key in ("case_id", "epoch_controls_passed", "candidate_lifecycle_matches", "passed")}
                  for row in body["fixed_preflights"]]}
    _write_new(output / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New private directory; refuses to overwrite")
    parser.add_argument("--case", action="append", default=[], help="Known development case; selecting cases uses one repeat")
    parser.add_argument("--investigation-protocol", choices=("bounded-coverage-v1", "evidence-bound-abstention-v1"),
                        default="bounded-coverage-v1")
    args = parser.parse_args()
    result = prepare(args.output, case_ids=args.case, investigation_protocol=args.investigation_protocol)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["fixed_preflights_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
