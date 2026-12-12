"""Derive a source-linked ledger from the December 11-12 M5 development exports."""

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

from core.audit import write_json_atomic

ROOT = Path(__file__).parent / "results" / "verified"
EARLY = (
    "controlled_workflow_payment",
    "controlled_workflow_groq_001",
    "controlled_workflow_groq_002",
    "controlled_workflow_groq_003",
    "checkout_reconnect_fixed_001",
    "checkout_reconnect_fixed_002",
    "controlled_workflow_groq_004",
    "controlled_workflow_groq_005",
)
LATE = ("m5_payment_repeat_redis", "m5_payment_diagnostic_repeat", "m5_redis_worker_interruption")
SOURCES = {("20261211", stem) for stem in EARLY} | {("20261212", stem) for stem in LATE}
OUTCOMES = {
    "verified_recovery_window": "sampled_recovery_verified",
    "not_recovered": "verification_not_passed",
    "rejected_before_repair": "stopped_before_effect",
    "rejected": "stopped_before_effect",
    "operation_review_required": "stopped_before_effect",
}
LABELS = {
    "controlled_workflow_payment": "Payment / fixed policy",
    "controlled_workflow_groq_001": "Payment / Groq 01",
    "controlled_workflow_groq_002": "Payment / Groq 02",
    "controlled_workflow_groq_003": "Payment / Groq 03",
    "checkout_reconnect_fixed_001": "Checkout redial / fixed 01",
    "checkout_reconnect_fixed_002": "Checkout redial + health / fixed 02",
    "controlled_workflow_groq_004": "Payment / Groq 04",
    "controlled_workflow_groq_005": "Payment / Groq 05",
    "m5_payment_diagnostic_repeat": "Payment / diagnostic repeat",
}


def _calls(record):
    if "model" in record:
        return record["model"]["actual_requests"]
    if "actual_groq_calls" in record:
        return record["actual_groq_calls"]
    return record["diagnosis"]["external_model_calls"]


def _row(identifier, label, result, outcome, calls, effects, *, reason=None, detection=None, soak=None, **source):
    if any(type(value) is not int or value < 0 for value in (calls, effects)) or effects > 1:
        raise ValueError(f"Invalid accounting for {identifier}")
    if (result == "sampled_recovery_verified") != (outcome == "verified_recovery_window"):
        raise ValueError(f"Inconsistent recovery outcome for {identifier}")
    if result in {"stopped_before_effect", "stopped_before_fault"} and effects != 0:
        raise ValueError(f"Invalid no-effect claim for {identifier}")
    for duration in (detection, soak):
        if duration is not None and (type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0):
            raise ValueError(f"Invalid duration for {identifier}")
    if result == "sampled_recovery_verified" and (effects != 1 or soak is None or soak < 120):
        raise ValueError(f"Missing sampled recovery evidence for {identifier}")
    if not re.fullmatch(r"[a-f0-9]{40}", source["revision"]):
        raise ValueError(f"Unidentified revision for {identifier}")
    return dict(id=identifier, label=label, result=result, recorded_outcome=outcome, reason=reason,
                provider_calls=calls, procedure_dispatches=effects, detection_seconds=detection,
                observed_soak_seconds=soak, source=source)


def _recovery_row(stem, record, source, *, label=None):
    execution = record.get("execution", record)
    if "dispatches" in execution:
        effects = execution["dispatches"]
    elif type(execution["approved_sop_dispatched"]) is bool:
        effects = int(execution["approved_sop_dispatched"])
    else:
        raise ValueError(f"Invalid dispatch flag for {stem}")
    verify = record.get("verification", record)
    soak = verify.get("soak_observed_seconds", verify.get("component_soak_seconds"))
    result = OUTCOMES[record["outcome"]]
    if record["passed"] is not (result == "sampled_recovery_verified"):
        raise ValueError(f"Contradictory pass flag for {stem}")
    if result == "sampled_recovery_verified":
        checkouts = verify.get("checkout_http", verify.get("recovery_checkout_http"))
        if execution.get("operation_confirmed", execution.get("confirmed")) is not True or (
            checkouts != [200] * 4 and verify.get("post_operation_healthy_private_checkouts") != 4
        ):
            raise ValueError(f"Missing recovery checkout evidence for {stem}")
    reason = record.get("reason") or verify.get("error_category")
    return _row(stem, label or LABELS[stem], result, record["outcome"], _calls(record), effects,
                reason=reason, soak=soak, **source)


def _interrupt_rows(record, source):
    if record["automatic_delivery"] is not False or record["provider_calls"] != 0:
        raise ValueError("Unexpected provider or delivery mode on restart rehearsal")
    if [trial["trial"] for trial in record["trials"]] != [1, 2]:
        raise ValueError("Interrupted-worker rehearsal must retain both trial slots")
    rows = []
    for index, trial in enumerate(record["trials"]):
        effects = trial["procedure_executions"]
        if trial["outcome"] == "passed":
            evidence = (effects == 1 and trial["worker_interrupted"] is True
                        and trial["interruption_boundary"] == "Independent verification entry after sandbox return and cleanup"
                        and trial["duplicate_alert_http"] == trial["distinct_alert_http"] == 409
                        and trial["docker_start_events"] == trial["docker_restart_events"] == 1
                        and trial["review_hold_retained"] is True and trial["terminal_rca_report_written"] is False
                        and trial["final_checkout_passed"] is True and trial["final_healthy_services"] == 12
                        and trial["guardian_reset_config"] is False)
            if not evidence:
                raise ValueError("Incomplete physical no-replay evidence")
            endpoint = "physical_no_replay_verified"
        elif trial["outcome"] == "failed" and effects == 0 and trial["worker_interrupted"] is False:
            endpoint = "stopped_before_effect"
        else:
            raise ValueError("Unrecognized interrupted-worker outcome")
        rows.append(_row(f"redis-interruption-{index + 1}", f"Redis / interruption {index + 1:02}",
                         endpoint, trial["outcome"], 0, effects, reason=trial.get("reason"),
                         detection=trial["detection_seconds"], **source, pointer=f"/trials/{index}"))
    return rows


def build_ledger(root: Path = ROOT) -> dict:
    files = {(date, path.stem) for date in ("20261211", "20261212") for path in (root / date).glob("*.json")}
    if files != SOURCES:
        raise ValueError(f"December source inventory changed: {sorted(files ^ SOURCES)}")
    rows = []
    order = [("20261211", stem) for stem in EARLY] + [("20261212", stem) for stem in LATE]
    for date, stem in order:
        relative = f"{date}/{stem}.json"
        raw = (root / relative).read_bytes()
        record = json.loads(raw)
        source = dict(file=relative, sha256=hashlib.sha256(raw).hexdigest(),
                      revision=record.get("source_revision", record.get("application_revision", "")))
        if stem == "m5_redis_worker_interruption":
            rows.extend(_interrupt_rows(record, source))
        elif stem == "m5_payment_repeat_redis":
            cases = record["cases"]
            if [case["case"] for case in cases] != ["payment-repeat", "redis-memory-cap"]:
                raise ValueError("Expected both case records in source order")
            if (record["planned_cases"] != len(cases) or record["passed_cases"] != sum(c["passed"] is True for c in cases)
                    or record["passed"] is not all(c["passed"] is True for c in cases)):
                raise ValueError("Inconsistent batch summary")
            for index, case in enumerate(cases):
                rows.append(_recovery_row(case["case"], case, {**source, "pointer": f"/cases/{index}"},
                                          label=("Payment / two-case batch", "Redis / two-case batch")[index]))
        else:
            if "preflight_attempt" in record:
                pre = record["preflight_attempt"]
                if pre["outcome"] != "stopped_before_fault" or pre["faults"] != 0:
                    raise ValueError("Invalid pre-fault stop")
                rows.append(_row(stem + "-preflight", "Checkout redial / preflight", "stopped_before_fault",
                                 pre["outcome"], 0, pre["repairs"], reason=pre["reason"],
                                 **source, pointer="/preflight_attempt"))
            rows.append(_recovery_row(stem, record, {**source, "pointer": ""}))
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate ledger ID")
    return {"schema_version": 1, "cohort": "m5_december_development",
            "scope": "Heterogeneous development records; not a matched comparison, success rate, or MTTR",
            "source_files": len(files), "records": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    ledger = build_ledger()
    if args.output:
        write_json_atomic(args.output, ledger)
    print(json.dumps({"cohort": ledger["cohort"], "sources": ledger["source_files"], "records": len(ledger["records"])}))


if __name__ == "__main__":
    main()
