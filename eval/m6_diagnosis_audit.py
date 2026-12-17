"""Reconcile retained M6 diagnosis evidence without dispatching any requests."""

import argparse
import json
from pathlib import Path

from agent.shadow_budget import epoch_limits
from agent.shadow_protocol import EVIDENCE_BOUND_PROTOCOL
from eval.m6_matched_diagnosis import _arm_metrics, _reconcile, _study, _with_reason_provenance
from eval.shadow_campaign import (
    _candidate_lifecycle_matches,
    _control_score,
    _digest,
    _frozen_evidence_checks,
    assess_campaign,
)
from eval.shadow_replay import _read_json, _write_new, load_inputs


def audit(campaign, envelope, run):
    study, plan = _study(campaign)
    digest = _digest(study)
    start, end = (_read_json(run / name) for name in ("start.json", "acquisition-end.json"))
    comparison = _read_json(run / "comparison.json")
    if (envelope != {"sha256": digest, "study": study} or start["study_digest"] != digest
            or end["closed"] is not True or end["attempts"] != comparison["provider_attempts"]
            or comparison["study_digest"] != digest or comparison["mock"] is not start["mock"]
            or comparison["investigation_protocol"] != plan.investigation_protocol
            or comparison["dispatch_ceiling"] != study["maximum_calls"]
            or type(end["attempts"]) is not int or not 0 <= end["attempts"] <= study["maximum_calls"]):
        raise ValueError("Study, start, call bounds or closure receipt mismatch")
    reports, snapshots, model_metrics = {}, {}, {}
    evidence_bound = plan.investigation_protocol == EVIDENCE_BOUND_PROTOCOL
    paths = set(run.glob("*/groq.json"))
    cases = {case.case_id: case for case in plan.cases}
    inputs = {case.case_id: [load_inputs(campaign / path) for path in case.inputs] for case in plan.cases}
    limits, _ = epoch_limits("two-epoch-v1")
    for trial, record in zip(study["schedule"], comparison["pairs"], strict=True):
        case = cases[trial["case_id"]]
        values = inputs[case.case_id]
        if any(record[key] != value for key, value in trial.items()):
            raise ValueError("Retained pair differs from its frozen slot")
        for arm in trial["arms"]:
            path = run / trial["trial_id"] / f"{arm}.json"
            retained = record["results"][arm]
            if retained["status"] == "recorded":
                snapshot = _read_json(path)
                if _digest(snapshot) != retained["snapshot_sha256"]:
                    raise ValueError("Retained snapshot differs from its recorded digest")
                duration = [row["wall_seconds"] for row in retained["epochs"] if row["wall_seconds"] is not None]
                if any(type(value) not in (float, int) or value < 0 for value in duration):
                    raise ValueError("Invalid recorded duration")
                metrics = _arm_metrics(snapshot, case.controls, duration)
                if arm == "groq" and evidence_bound:
                    model_metrics[trial["trial_id"]] = metrics
                elif metrics != retained["epochs"]:
                    raise ValueError("Recorded arm measurements disagree with the snapshot")
                if arm == "groq":
                    reports[trial["trial_id"]], snapshots[trial["trial_id"]] = path, snapshot
                else:
                    passed = all(
                        (report := event.get("report")) and report["driver_kind"] == "deterministic"
                        and _control_score(report, control)["control_passed"]
                        and all(_frozen_evidence_checks(value, report, limits))
                        for value, control, event in zip(values, case.controls, snapshot["epochs"], strict=True)
                    ) and _candidate_lifecycle_matches(snapshot, values)
                    if retained["passed"] is not passed:
                        raise ValueError("Paired outcome does not match the fixed-policy acceptance score")
            elif path.exists() or retained["status"] != "not_run":
                raise ValueError("Inconsistent retained arm state")
    if set(reports.values()) != paths:
        raise ValueError("Unexpected or omitted model transcripts")
    assessment = assess_campaign(campaign, reports)
    if assessment != _read_json(run / "campaign-assessment.json"):
        raise ValueError("Recomputed assessment differs from the retained score")
    pair_counts = dict.fromkeys(("both_pass", "fixed_only", "groq_only", "neither_pass", "incomplete"), 0)
    for trial, report in zip(comparison["pairs"], assessment["trials"], strict=True):
        fixed, groq = (trial["results"][arm] for arm in ("fixed", "groq"))
        if evidence_bound and groq["status"] == "recorded" and (
            _with_reason_provenance(model_metrics[trial["trial_id"]], report) != groq["epochs"]
        ):
            raise ValueError("Recorded model measurements or reason provenance disagree with the assessment")
        complete = (fixed["status"] == groq["status"] == "recorded"
                    and all(epoch["termination"] != "not_run" for epoch in groq["epochs"]))
        pair = "incomplete" if not complete else {
            (True, True): "both_pass", (True, False): "fixed_only", (False, True): "groq_only",
            (False, False): "neither_pass"}[fixed["passed"], report["passed"]]
        if groq["passed"] is not report["passed"] or trial["pair_outcome"] != pair:
            raise ValueError("Paired outcome does not match the model acceptance score")
        pair_counts[pair] += 1
    if pair_counts != comparison["pair_counts"]:
        raise ValueError("Paired counts differ from audited trial outcomes")
    reconciled = _reconcile(run, snapshots, end["attempts"])
    if not reconciled or comparison["receipts_reconciled"] is not True:
        raise ValueError("Could not reconcile dispatches to provider receipts")
    return {"schema_version": 1, "kind": "m6-diagnosis-acquisition-audit", "study_digest": digest,
        "comparison_sha256": _digest(comparison), "assessment_sha256": _digest(assessment),
        "model_source": "mock" if comparison["mock"] else "retained-configured-provider-run",
        "planned_model_trials": len(assessment["trials"]), "recorded_model_trials": len(reports),
        "passed_model_trials": sum(row["passed"] for row in assessment["trials"]),
        "pair_counts": pair_counts,
        "provider_attempts": end["attempts"], "known_provider_tokens": assessment["known_reported_tokens"],
        "all_planned_usage_complete": assessment["usage_complete"], "stop_reason": end["stop_reason"],
        "receipts_reconciled": True, "new_provider_calls": 0, "independent_provider_attestation": False,
        "independent_physical_holdout": False, "execution_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.campaign, _read_json(args.manifest), args.run)
    _write_new(args.output, result)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
