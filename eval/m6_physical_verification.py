"""Compare both recovery rules against the same reviewed slot evidence, offline."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from eval.m6_physical_assessment import Receipt, assess
from eval.m6_physical_protocol import ARMS
from eval.m6_verification_replay import _stamp, compare
from eval.shadow_campaign import _digest
from eval.shadow_replay import _read_json, _write_new

CLAIMED_WINDOW = {"verified_window": "verified_recovery_window", "mitigation_only": "verified_mitigation"}


def _score_report(receipt, report, minimum_window):
    if _digest(report) != receipt.recovery_report_sha256:
        raise ValueError("Raw recovery report differs from its reviewed receipt digest")
    replay = compare(report)
    started, finished = (_stamp(report[key]) for key in ("started_at", "finished_at"))
    if not receipt.detected <= started <= finished <= receipt.follow_up_until:
        raise ValueError("Recovery samples fall outside the reviewed detection and follow-up window")
    observed_window = receipt.outcome in CLAIMED_WINDOW
    if observed_window:
        confirmation = _stamp(report["initial_confirmation_at"]) if report.get("initial_confirmation_at") else None
        if (report["outcome"] != CLAIMED_WINDOW[receipt.outcome] or not replay["sampled_window_verified"]
                or confirmation != receipt.confirmed or report["policy"]["soak_seconds"] < minimum_window
                or report["soak_observed_seconds"] < receipt.sampled_stable_seconds):
            raise ValueError("Raw samples do not support the reviewed recovery or mitigation claim")
    ready_elapsed = replay["component_only_seconds_from_verification_start"]
    if replay["observed_transaction_failed_after_component_readiness"]:
        comparison = "component_ready_transaction_failed"
    elif replay["sampled_window_verified"]:
        comparison = "both_report_ready" if observed_window else "sampled_window_not_credited"
    elif replay["component_only_would_confirm"]:
        comparison = "component_ready_window_unverified"
    else:
        comparison = "no_component_confirmation"
    return {"comparison": comparison, "recovery_report_sha256": replay["source_sha256"],
            "transaction_aware_outcome": replay["transaction_aware_outcome"],
            "component_ready_seconds_from_onset": ((started - receipt.onset).total_seconds() + ready_elapsed
                                                     if ready_elapsed is not None else None),
            "verified_window_finished_seconds_from_onset": ((finished - receipt.onset).total_seconds()
                                                             if observed_window else None)}


def compare_study(protocol, receipts, reports):
    reviewed = assess(protocol, receipts)
    indexed = {row.slot_id: row for row in map(Receipt.model_validate, receipts)}
    required = {slot for slot, row in indexed.items() if row.recovery_report_sha256 is not None}
    if not isinstance(reports, dict) or set(reports) != required:
        raise ValueError("Supply exactly the raw reports committed by the reviewed receipts")
    if len({indexed[slot].recovery_report_sha256 for slot in required}) != len(required):
        raise ValueError("The same raw recovery report cannot witness different slots")
    minimum_window = protocol["protocol"]["plan"]["recovery_observation_s"]
    rows = []
    for slot in reviewed["trials"]:
        slot_id = slot["slot_id"]
        receipt = indexed.get(slot_id)
        if slot_id in reports:
            metrics = _score_report(receipt, reports[slot_id], minimum_window)
        else:
            if receipt and receipt.outcome in CLAIMED_WINDOW:
                raise ValueError("A reviewed recovery or mitigation claim needs its committed raw report")
            comparison = ("not_run" if receipt is None else "missing_after_dispatch" if receipt.repair_dispatches
                          else "not_applicable_no_dispatch")
            metrics = dict(comparison=comparison, recovery_report_sha256=None, transaction_aware_outcome=None,
                           component_ready_seconds_from_onset=None, verified_window_finished_seconds_from_onset=None)
        rows.append({"slot_id": slot_id, "policy": slot["policy"], "reviewed_outcome": slot["status"],
                     "guardian_changed_runtime": slot.get("guardian_changed_runtime"),
                     "first_recovery_confirmation_seconds_from_onset": slot.get("confirmed_recovery_seconds"), **metrics})
    return {"schema_version": 1, "kind": "m6-physical-verification-comparison", "protocol_sha256": reviewed["protocol_sha256"],
            "receipts_sha256": reviewed["receipts_sha256"], "raw_reports_sha256": _digest(reports),
            "planned_slots": len(rows), "recorded_slots": reviewed["recorded_slots"], "compared_slots": len(required),
            "outcomes_by_policy": {arm: dict(Counter(row["comparison"] for row in rows if row["policy"] == arm)) for arm in ARMS},
            "trials": rows, "independent_review_attested_by_tool": False, "physical_false_recovery_rate_measured": False,
            "execution_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("protocol", "receipts", "reports-dir", "output"):
        parser.add_argument(f"--{field}", type=Path, required=True)
    args = parser.parse_args()
    protocol, receipts = _read_json(args.protocol), _read_json(args.receipts)
    reviewed = {Receipt.model_validate(row).slot_id for row in receipts if row.get("recovery_report_sha256") is not None}
    paths = sorted(args.reports_dir.iterdir())
    if len(paths) != len(reviewed) or any(path.is_symlink() or not path.is_file()
            or not re.fullmatch(r"[a-f0-9]{32}\.json", path.name) or path.stem not in reviewed for path in paths):
        raise ValueError("The reports directory must contain only committed slot-ID JSON files")
    result = compare_study(protocol, receipts, {path.stem: _read_json(path) for path in paths})
    _write_new(args.output, result, bounded=True)
    print(json.dumps({key: result[key] for key in ("planned_slots", "recorded_slots", "compared_slots", "outcomes_by_policy")}))


if __name__ == "__main__":
    main()
