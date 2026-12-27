"""Seal an independent case key and score physical diagnosis only after acquisition."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from eval.m6_physical_assessment import Receipt
from eval.m6_physical_assessment import assess as assess_recovery
from eval.m6_physical_protocol import ARMS
from eval.shadow_campaign import _digest
from eval.shadow_replay import _read_json, _write_new

ID = r"^[a-f0-9]{32}$"
DIGEST = r"^[a-f0-9]{64}$"
ABSTENTION = Literal["insufficient_evidence", "unknown_condition", "unresolved_alternatives"]
UNSCORED = {"not_run", "setup_failed"}


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["proposal", "abstain", "no_alarm"]
    service_id: str | None = None
    reason: ABSTENTION | None = None

    @model_validator(mode="after")
    def fields_match_action(self):
        if ((self.action == "proposal" and self.service_id not in REGISTRY.by_name)
                or (self.action != "proposal" and self.service_id is not None)
                or (self.action == "abstain") != (self.reason is not None)):
            raise ValueError("Use one registered service for a proposal or one reason for an abstention")
        return self


class CaseReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    eligible_fault: bool = Field(strict=True)
    verdict: Verdict

    @model_validator(mode="after")
    def fault_eligibility(self):
        if not self.eligible_fault and self.verdict.action != "no_alarm":
            raise ValueError("A no-fault control must expect no alarm")
        return self


class CaseKey(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    nonce: str = Field(pattern=DIGEST)
    cases: dict[str, CaseReference] = Field(min_length=2, max_length=12)

    @field_validator("cases")
    @classmethod
    def opaque_cases(cls, cases):
        if any(len(name) != 32 or set(name) - set("0123456789abcdef") for name in cases):
            raise ValueError("The private key must use opaque case IDs")
        return cases


class RetainedDiagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slot_id: str = Field(pattern=ID)
    review_evidence_digest: str = Field(pattern=DIGEST)
    diagnosis_sha256: str = Field(pattern=DIGEST)
    verdict: Verdict | None


def seal(payload):
    key = CaseKey.model_validate(payload)
    return {"schema_version": 1, "kind": "m6-physical-diagnosis-key-commitment",
            "case_key_digest": _digest(key.model_dump(mode="json")), "case_ids": sorted(key.cases)}


def _closure(recovery, diagnoses):
    return {"kind": "m6-physical-diagnosis-acquisition-closed", "protocol_sha256": recovery["protocol_sha256"],
            "scorer_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "receipts_sha256": recovery["receipts_sha256"], "diagnoses_sha256": _digest(diagnoses),
            "recorded_slots": recovery["recorded_slots"], "planned_slots": recovery["planned_slots"]}


def _paired_counts(rows):
    pairs = {}
    for row in rows:
        pairs.setdefault((row["case_id"], row["repetition"]), {})[row["policy"]] = row["outcome"]
    counts = dict.fromkeys(("both_match", "fixed_only", "model_only", "neither_matches", "unscored"), 0)
    for arms in pairs.values():
        fixed, model = (arms[arm] for arm in ARMS)
        category = "unscored" if fixed in UNSCORED or model in UNSCORED else {
            (True, True): "both_match", (True, False): "fixed_only", (False, True): "model_only",
            (False, False): "neither_matches"}[fixed == "matched_key", model == "matched_key"]
        counts[category] += 1
    return counts


def _index_diagnoses(recovery, receipts, diagnoses):
    known = {row["slot_id"]: row for row in recovery["trials"] if row["status"] != "not_run"}
    actual = {item.slot_id: item for item in map(Receipt.model_validate, receipts)}
    indexed = {}
    for raw in diagnoses:
        item = RetainedDiagnosis.model_validate(raw)
        row = known.get(item.slot_id)
        if (row is None or item.slot_id in indexed or item.review_evidence_digest != row["review_evidence_digest"]):
            raise ValueError("Diagnosis must bind one known reviewed receipt exactly once")
        observed_alarm = actual[item.slot_id].detected is not None
        if item.verdict is not None and (row["status"] == "setup_failed"
                or (item.verdict.action != "no_alarm") != observed_alarm):
            raise ValueError("Diagnosis contradicts the reviewed setup or observed detection")
        indexed[item.slot_id] = item
    return indexed, actual


def close_acquisition(envelope, receipts, diagnoses):
    recovery = assess_recovery(envelope, receipts)
    _index_diagnoses(recovery, receipts, diagnoses)
    return _closure(recovery, diagnoses)


def assess(envelope, receipts, diagnoses, private_key, closure):
    recovery = assess_recovery(envelope, receipts)
    if closure != _closure(recovery, diagnoses):
        raise ValueError("Receipts or diagnoses differ from the closed acquisition")
    commitment = seal(private_key)
    plan = envelope["protocol"]["plan"]
    if (commitment["case_key_digest"] != plan["case_key_digest"]
            or commitment["case_ids"] != sorted(plan["case_ids"])):
        raise ValueError("The revealed key does not match the frozen case commitment")
    key = CaseKey.model_validate(private_key).cases
    indexed, actual = _index_diagnoses(recovery, receipts, diagnoses)
    rows = []
    for row in recovery["trials"]:
        expected = key[row["case_id"]]
        diagnosis = indexed.get(row["slot_id"])
        if row["status"] == "not_run":
            outcome = "not_run"
        elif row["status"] == "setup_failed":
            outcome = "setup_failed"
        elif row["eligible_fault"] is not expected.eligible_fault:
            raise ValueError("Reviewed fault eligibility contradicts the committed case")
        elif expected.verdict.action != "no_alarm" and not row["detected_within_deadline"]:
            outcome = "missed_detection"
        elif expected.verdict.action == "no_alarm" and actual[row["slot_id"]].detected is not None:
            outcome = "false_alarm" if not row["eligible_fault"] else "unexpected_alarm"
        elif diagnosis is None or diagnosis.verdict is None:
            outcome = "missing_verdict"
        else:
            outcome = "matched_key" if diagnosis.verdict == expected.verdict else "different_from_key"
        rows.append({**{k: row[k] for k in ("slot_id", "case_id", "policy", "repetition")},
                     "expected_action": expected.verdict.action, "eligible_fault": expected.eligible_fault, "outcome": outcome,
                     "diagnosis_sha256": diagnosis.diagnosis_sha256 if diagnosis else None})
    return {"schema_version": 1, "kind": "m6-physical-diagnosis-assessment", "protocol_sha256": envelope["sha256"],
            "case_key_digest": commitment["case_key_digest"], "reviewed_receipts_sha256": recovery["receipts_sha256"],
            "planned_slots": len(rows), "paired_outcomes": _paired_counts(rows), "outcomes_by_policy": {
                arm: dict(Counter(row["outcome"] for row in rows if row["policy"] == arm)) for arm in ARMS},
            "independence_attested": False, "execution_authorized": False, "trials": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("seal", "close", "assess"):
        command = actions.add_parser(action)
        command.add_argument("--output", type=Path, required=True)
        if action != "close":
            command.add_argument("--private-key", type=Path, required=True)
        if action != "seal":
            for field in ("protocol", "receipts", "diagnoses"):
                command.add_argument(f"--{field}", type=Path, required=True)
        if action == "assess":
            command.add_argument("--closure", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "seal":
        result = seal(_read_json(args.private_key))
    else:
        inputs = (_read_json(args.protocol), _read_json(args.receipts), _read_json(args.diagnoses))
        result = close_acquisition(*inputs) if args.action == "close" else assess(
            *inputs, _read_json(args.private_key), _read_json(args.closure))
    _write_new(args.output, result)
    print(json.dumps({k: v for k, v in result.items() if k != "trials"}))


if __name__ == "__main__":
    main()
