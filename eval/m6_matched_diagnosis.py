"""Freeze and run a bounded, paired synthetic diagnosis comparison."""

import argparse
import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic

from agent.shadow import Usage
from agent.shadow_budget import epoch_limits
from agent.shadow_protocol import EVIDENCE_BOUND_PROTOCOL, ProviderFailure
from eval.baselines.investigation import FixedProbePolicy
from eval.shadow_campaign import (
    _candidate_lifecycle_matches,
    _control_score,
    _digest,
    _frozen_evidence_checks,
    assess_campaign,
    check_campaign,
)
from eval.shadow_replan import ReplanningInvestigation
from eval.shadow_replay import _read_json, _write_new, load_inputs

MODEL = "openai/gpt-oss-120b"
MAX_CALLS = 64
RESERVATION_LIMIT = 8000
STOP_CATEGORIES = {"provider_rate_limited", "provider_admission_exhausted", "reported_token_limit",
                   "input_estimate_exceeded", "token_estimate_unavailable", "usage_unknown"}
ROOT = Path(__file__).resolve().parents[1]


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _study(campaign: Path):
    body, plan = check_campaign(campaign)
    if not all(row["passed"] for row in body["fixed_preflights"]) or body["proposed_call_ceiling"] > MAX_CALLS:
        raise ValueError("The matched comparison requires a passed preflight and a bounded schedule")
    schedule = []
    for index, trial in enumerate(body["schedule"]):
        # Alternate the starting arm across both cases and repeats.
        starting = (index % len(plan.cases) + trial["repetition"] - 1) % 2
        arms = ["fixed", "groq"] if not starting else ["groq", "fixed"]
        schedule.append({**trial, "arms": arms})
    return {"schema_version": 1, "kind": "m6-matched-diagnosis-v1", "campaign_digest": _digest(body),
        "run_sources": {path: sha256((ROOT / path).read_bytes()).hexdigest() for path in (
            "eval/m6_matched_diagnosis.py", "agent/nodes/reasoner.py", "core/config.py")},
        "schedule": schedule, "model": MODEL, "investigation_protocol": plan.investigation_protocol,
        "maximum_calls": body["proposed_call_ceiling"], "sdk_retries": 0, "cache": False,
        "max_reservation_tokens": RESERVATION_LIMIT, "execution_authorized": False,
        "source_kind": "synthetic", "independently_blinded": False,
        "primary_unit": "paired-trial", "repeated_trials_are_independent": False}, plan


def freeze(campaign: Path, output: Path):
    manifest, _ = _study(campaign)
    envelope = {"sha256": _digest(manifest), "study": manifest}
    _write_new(output, envelope)
    return envelope


class _BatchDriver:
    kind = "model"
    structured_decisions = True

    def __init__(self, driver, output, max_calls):
        self.driver, self.output, self.max_calls = driver, output, max_calls
        self.attempts, self.epoch_calls, self.stop_reason = 0, 0, None
        self.trial_id, self.epoch = None, None

    def start_epoch(self, trial_id, epoch):
        self.trial_id, self.epoch, self.epoch_calls = trial_id, epoch, 0

    def estimate_input_tokens(self, messages):
        return self.driver.estimate_input_tokens(messages)

    def wait_for_admission(self, **limits):
        if self.stop_reason or self.attempts >= self.max_calls or self.epoch_calls >= 4:
            return False
        if limits["estimated_input_tokens"] + limits["output_tokens"] > RESERVATION_LIMIT:
            return False
        wait = getattr(self.driver, "wait_for_admission", None)
        try:
            return True if wait is None else wait(**limits)
        except ProviderFailure as error:
            self.stop_reason = error.category
            raise

    def complete(self, messages, **limits):
        if self.stop_reason or self.attempts >= self.max_calls or self.epoch_calls >= 4:
            raise ProviderFailure("campaign_call_ceiling", {})
        number = self.attempts + 1
        stem = self.output / "calls" / f"{number:03}"
        prompt_json = json.dumps(messages)
        prompt_sha256 = sha256(prompt_json.encode()).hexdigest()
        _write_new(stem.with_suffix(".admitted.json"), {"trial_id": self.trial_id, "epoch": self.epoch,
            "number": number, "epoch_call": self.epoch_calls + 1, "prompt_json": prompt_json,
            "prompt_sha256": prompt_sha256, "limits": limits, "admitted_at": _utc_now()}, bounded=True)
        self.attempts, self.epoch_calls = number, self.epoch_calls + 1
        try:
            reply = self.driver.complete(messages, **limits)
        except BaseException as error:
            self.stop_reason = error.category if isinstance(error, ProviderFailure) else "provider_unavailable"
            _write_new(stem.with_suffix(".settled.json"), {"outcome": self.stop_reason, "usage": None,
                "settled_at": _utc_now()})
            raise
        try:
            usage = Usage.model_validate(reply.usage).model_dump()
        except (ValueError, TypeError):
            self.stop_reason, usage = "usage_unknown", None
        try:
            _write_new(stem.with_suffix(".settled.json"), {"outcome": "returned", "usage": usage,
                "content": reply.content, "finish_reason": reply.finish_reason, "settled_at": _utc_now()}, bounded=True)
        except (OSError, ValueError, TypeError):
            self.stop_reason = "receipt_unavailable"
            raise
        return reply


def _run_arm(trial_id, values, driver, investigation_protocol):
    controller = ReplanningInvestigation(values[0], profile="two-epoch-v1",
        evidence_layout="time-indexed-v1", investigation_protocol=investigation_protocol)
    elapsed = []
    for epoch, value in enumerate(values, 1):
        if driver.kind == "model":
            if driver.stop_reason:
                break
            driver.start_epoch(trial_id, epoch)
        started = monotonic()
        event = controller.run_epoch(value, driver, approve_external=driver.kind == "model")
        elapsed.append(round(monotonic() - started, 6))
        if driver.kind == "model" and event["reason"] in STOP_CATEGORIES:
            driver.stop_reason = driver.stop_reason or event["reason"]
    return controller.snapshot(), elapsed


def _reconcile(output, snapshots, count):
    attempts = {(trial_id, event["epoch"], attempt["number"]): attempt
        for trial_id, snapshot in snapshots.items() for event in snapshot["epochs"]
        for attempt in (event.get("report") or {}).get("attempts", [])}
    for number in range(1, count + 1):
        stem = output / "calls" / f"{number:03}"
        admission = _read_json(stem.with_suffix(".admitted.json"))
        settlement = _read_json(stem.with_suffix(".settled.json"))
        key = (admission["trial_id"], admission["epoch"], admission["epoch_call"])
        attempt = attempts.pop(key, {})
        if (admission["number"] != number or admission["prompt_sha256"] != attempt.get("prompt_sha256")
                or admission["prompt_sha256"] != sha256(admission["prompt_json"].encode()).hexdigest()
                or admission["limits"]["max_output_tokens"] != attempt.get("max_output_tokens")
                or settlement["usage"] != attempt.get("usage")):
            return False
    files = list((output / "calls").glob("*.json"))
    return not attempts and len(files) == 2 * count


def _arm_metrics(snapshot, controls, elapsed):
    limits, _ = epoch_limits("two-epoch-v1")
    rows = []
    for index, control in enumerate(controls):
        event = snapshot["epochs"][index] if index < len(snapshot["epochs"]) else None
        report = (event or {}).get("report")
        usage_known = bool(report and report["usage_complete"] and report["provider_attempts"] > 0)
        result = report["result"] if report else {}
        proposal = result.get("proposal") or {}
        rows.append({"epoch": index + 1, "expected_outcome": control.expected.outcome,
            "recorded_outcome": result.get("outcome"), "abstention_reason": result.get("reason") if result.get("outcome") == "abstained" else None,
            "proposed_service": proposal.get("service_id"), "proposed_condition": proposal.get("condition"),
            "termination": event["reason"] if event else "not_run",
            "wall_seconds": elapsed[index] if event else None,
            "component_and_other_reads": report["session"]["calls_used"] if report else None,
            "decision_limit": snapshot["shadow_limits"]["max_decisions"], "read_limit": limits.max_tool_calls,
            "provider_attempts": report["provider_attempts"] if report else 0,
            "provider_tokens": report["known_reported_tokens"] if usage_known else None})
    return rows


def _with_reason_provenance(metrics, score):
    keys = ("terminal_reason_origin", "admissible_abstention_reasons")
    provenance = {row["epoch"]: {key: row[key] for key in keys if key in row}
                  for row in score.get("epochs", [])}
    return [{**row, **provenance.get(row["epoch"], {})} for row in metrics]


def _run(campaign, envelope, output, *, approve_digest, driver_factory, mock):
    manifest, plan = _study(campaign)
    if envelope != {"sha256": _digest(manifest), "study": manifest} or approve_digest != envelope["sha256"]:
        raise ValueError("Approval must identify the exact frozen study")
    cases = {case.case_id: case for case in plan.cases}
    values = {name: [load_inputs(campaign / path) for path in case.inputs] for name, case in cases.items()}
    if any(value.source_kind != "synthetic" or value.schema_version != 1 or value.trace_records
           or any(row.kind not in {"component", "symptom"} for row in value.records)
           for epochs in values.values() for value in epochs):
        raise ValueError("Only synthetic component and transaction observations may be dispatched")
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    if not mock:
        _write_new(campaign / f"matched-{approve_digest}.claimed.json",
                   {"study_digest": approve_digest, "claimed_at": _utc_now()})
    _write_new(output / "start.json", {"study_digest": approve_digest, "started_at": _utc_now(), "mock": mock})
    guarded = _BatchDriver(None, output, manifest["maximum_calls"])
    reports, snapshots, rows = {}, {}, []
    evidence_limits, _ = epoch_limits("two-epoch-v1")
    try:
        try:
            guarded.driver = driver_factory()
        except (ImportError, OSError, ValueError):
            guarded.stop_reason = "provider_preflight_failed"
        for trial in manifest["schedule"]:
            name = trial["trial_id"]
            case = cases[trial["case_id"]]
            inputs = values[case.case_id]
            recorded = {"fixed": {"status": "not_run"}, "groq": {"status": "not_run"}}
            rows.append({**trial, "results": recorded})
            for arm in trial["arms"]:
                if arm == "groq" and guarded.stop_reason:
                    continue
                driver = guarded if arm == "groq" else FixedProbePolicy()
                snapshot, elapsed = _run_arm(name, inputs, driver, plan.investigation_protocol)
                path = output / name / f"{arm}.json"
                _write_new(path, snapshot, bounded=True)
                recorded[arm] = {"status": "recorded", "snapshot_sha256": _digest(snapshot),
                    "epochs": _arm_metrics(snapshot, case.controls, elapsed)}
                if arm == "groq":
                    reports[name], snapshots[name] = path, snapshot
                else:
                    controls = [event["report"] for event in snapshot["epochs"]]
                    recorded[arm]["passed"] = all(
                        report and _control_score(report, control)["control_passed"] and
                        all(_frozen_evidence_checks(value, report, evidence_limits))
                        for value, control, report in zip(inputs, case.controls, controls, strict=True)
                    ) and _candidate_lifecycle_matches(snapshot, inputs)
    finally:
        _write_new(output / "acquisition-end.json", {"closed": True, "attempts": guarded.attempts,
            "stop_reason": guarded.stop_reason, "ended_at": _utc_now()})
    assessment = assess_campaign(campaign, reports)
    _write_new(output / "campaign-assessment.json", assessment)
    for row, score in zip(rows, assessment["trials"], strict=True):
        groq = row["results"]["groq"]
        groq.update(passed=score["passed"], assessment_status=score["status"], assessment_reason=score["reason"])
        if plan.investigation_protocol == EVIDENCE_BOUND_PROTOCOL and groq["status"] == "recorded":
            groq["epochs"] = _with_reason_provenance(groq["epochs"], score)
    pair_counts = {"both_pass": 0, "fixed_only": 0, "groq_only": 0, "neither_pass": 0, "incomplete": 0}
    for row in rows:
        fixed, groq = (row["results"][arm] for arm in ("fixed", "groq"))
        complete = (fixed["status"] == groq["status"] == "recorded"
                    and all(epoch["termination"] != "not_run" for epoch in groq["epochs"]))
        pair = "incomplete" if not complete else {
            (True, True): "both_pass", (True, False): "fixed_only", (False, True): "groq_only",
            (False, False): "neither_pass"}[fixed["passed"], groq["passed"]]
        row["pair_outcome"] = pair
        pair_counts[pair] += 1
    try:
        receipts_match = _reconcile(output, snapshots, guarded.attempts)
    except (OSError, ValueError, KeyError, TypeError):
        receipts_match = False
    summary = {"schema_version": 1, "kind": "matched-synthetic-diagnosis-result", "study_digest": approve_digest,
        "model": manifest["model"], "mock": mock, "pairs": rows, "pair_counts": pair_counts,
        "investigation_protocol": plan.investigation_protocol,
        "scenarios": len(plan.cases), "repetitions": plan.repetitions,
        "epochs_are_not_independent": True, "independent_holdout": False,
        "all_pairs_passed": pair_counts["both_pass"] == len(rows) and receipts_match,
        "dispatch_ceiling": manifest["maximum_calls"], "provider_attempts": guarded.attempts,
        "receipts_reconciled": receipts_match, "stop_reason": guarded.stop_reason,
        "physical_recovery_measured": False, "execution_authorized": False}
    _write_new(output / "comparison.json", summary)
    return summary


def _configured_driver(campaign):
    from langchain_core.globals import get_llm_cache

    from agent.shadow_provider import configured_groq_driver

    driver = configured_groq_driver(structured=True)
    model = driver.model
    if (model.model_name != MODEL or model.max_retries != 0 or model.temperature != 0 or get_llm_cache() is not None
            or model.extra_body != {"reasoning_effort": "low", "include_reasoning": False}):
        raise ValueError("The configured model does not match the frozen study")
    model.cache = False
    _, limits = epoch_limits("two-epoch-v1")
    for path in campaign.glob("*/fixed-prompts.json"):
        for messages in _read_json(path):
            if driver.estimate_input_tokens(messages) + limits.max_output_tokens > RESERVATION_LIMIT:
                raise ValueError("Fixed prompts do not fit the local rate preflight")
    return driver


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("freeze", help="Prepare the matched schedule without creating a provider")
    run = commands.add_parser("run", help="One external run with explicit approval of the frozen digest")
    for command in (prepare, run):
        command.add_argument("--campaign", required=True, type=Path)
        command.add_argument("--manifest", required=True, type=Path)
    run.add_argument("--approve-digest", required=True)
    run.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "freeze":
        envelope = freeze(args.campaign, args.manifest)
        print(json.dumps({"study_digest": envelope["sha256"], "planned_model_calls": envelope["study"]["maximum_calls"],
                          "new_model_calls": 0, "model_trial_authorized": False}))
        return 0
    summary = _run(args.campaign, _read_json(args.manifest), args.output, approve_digest=args.approve_digest,
                   driver_factory=lambda: _configured_driver(args.campaign), mock=False)
    print(json.dumps({key: summary[key] for key in ("pair_counts", "provider_attempts", "receipts_reconciled", "stop_reason")}))
    return 0 if summary["all_pairs_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
