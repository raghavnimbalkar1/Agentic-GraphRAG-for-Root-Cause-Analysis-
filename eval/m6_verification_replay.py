"""Compare recovery rules on the same retained samples, without probes or repairs."""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from core.schemas import ObservationRecord, SymptomObservation
from eval.shadow_campaign import _digest
from eval.shadow_replay import _read_json, _write_new

PASS = {"verified_recovery_window", "verified_mitigation"}
FINAL_PHASES = ["initial_confirmation"] * 2 + ["final_confirmation"] * 2


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Replay timestamps must include their timezone")
    return stamp


def _fresh_complete_round(row, scope, after):
    if not row.get("completed_at"):
        return None
    started, finished = _stamp(row["started_at"]), _stamp(row["completed_at"])
    evidence = [ObservationRecord.model_validate(item) for item in row["evidence"]]
    names = [item.service_id for item in evidence]
    if (not after <= started <= finished or not evidence or set(names) != scope or len(names) != len(scope)
            or any(item.quality != "observed" or item.status == "UNKNOWN" or not item.instance_id
                or not started <= item.measured_at <= item.collected_at <= finished
                or (finished - item.measured_at).total_seconds() >= 30 for item in evidence)):
        return None
    return all(item.status == "HEALTHY" for item in evidence)


def compare(report):
    """Score software verdicts, not physical truth or a production error rate."""
    if report["policy_version"] != "recovery-window-v1":
        raise ValueError("Unsupported recovery evidence protocol")
    started = _stamp(report["started_at"])
    scope = set(report["scope"])
    rounds = report["component_rounds"]
    status = [_fresh_complete_round(row, scope, started) for row in rounds]
    if any(row.get("healthy") is not healthy for row, healthy in zip(rounds, status, strict=True)):
        raise ValueError("Retained component verdict disagrees with its evidence")
    baseline_index = next((index for index, (row, ready) in enumerate(zip(rounds, status, strict=True))
                           if ready and row["phase"] == "settling"), None)
    baseline_at = _stamp(rounds[baseline_index]["completed_at"]) if baseline_index is not None else None
    transactions = []
    for row in report["transactions"]:
        if not row.get("measured_at"):
            transactions.append((row["phase"], "unknown", None))
            continue
        item = SymptomObservation.model_validate({key: value for key, value in row.items() if key != "phase"})
        if item.started_at < started:
            raise ValueError("A pre-verification transaction cannot witness recovery")
        healthy = item.outcome == "healthy" and all(step.marker_found is True for step in item.steps
                                                    if step.step in {"add_cart", "read_cart", "checkout"})
        outcome = "healthy" if healthy else "failed" if item.outcome == "failed" else "unknown"
        transactions.append((row["phase"], outcome, item.measured_at))
    failures = [at for _, outcome, at in transactions if outcome == "failed" and at is not None]
    outcomes = [outcome for _, outcome, _ in transactions]
    if report["outcome"] in PASS:
        completed = _stamp(report["finished_at"])
        confirmation = _stamp(report["initial_confirmation_at"])
        final_check = report["context_checks"][-1]
        graph = final_check.get("graph", {})
        sample_window = timedelta(seconds=max(120, report["policy"]["soak_seconds"]))
        if (baseline_at is None or report["policy"]["soak_seconds"] < 120
                or report["soak_observed_seconds"] < sample_window.total_seconds()
                or outcomes != ["healthy"] * 4 or [phase for phase, _, _ in transactions] != FINAL_PHASES
                or not started <= transactions[0][2] <= transactions[1][2] <= confirmation
                <= confirmation + sample_window <= transactions[2][2] <= transactions[3][2] <= completed
                or set(graph) != scope or any(row["status"] != "HEALTHY" or not 0 <= row["age_seconds"] < 30
                                                for row in graph.values())
                or any(ready is not True for row, ready in zip(rounds, status, strict=True)
                       if row["phase"] in {"soak", "final_confirmation"})
                or not any(row["phase"] == "soak" and ready for row, ready in zip(rounds, status, strict=True))):
            raise ValueError("A verified verdict lacks matched supporting recovery evidence")
    observed_contradiction = baseline_at is not None and any(at >= baseline_at for at in failures)
    return {"schema_version": 1, "kind": "m6-verification-replay", "source_sha256": _digest(report),
            "component_only_rule": "first-fresh-complete-healthy-settling-round",
            "component_only_would_confirm": baseline_at is not None,
            "component_only_seconds_from_verification_start": (baseline_at - started).total_seconds() if baseline_at else None,
            "transaction_aware_outcome": report["outcome"], "sampled_window_verified": report["outcome"] in PASS,
            "observed_transaction_failed_after_component_readiness": observed_contradiction,
            "same_receipt": True, "scope_size": len(scope), "transaction_outcomes": outcomes,
            "measurement_origin": "supplied-retained-report-not-attested", "independent_physical_ground_truth": False,
            "physical_false_recovery_rate_measured": False, "mttr_measured": False, "execution_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recovery-report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(_read_json(args.recovery_report))
    _write_new(args.output, result)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
