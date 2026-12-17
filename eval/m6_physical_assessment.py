"""Join independently reviewed physical receipts to a frozen study schedule offline."""

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from eval.m6_physical_protocol import ARMS, freeze
from eval.shadow_campaign import _digest
from eval.shadow_replay import _read_json, _write_new

Outcome = Literal["setup_failed", "no_fault", "missed_detection", "abstained", "no_effect",
                  "verified_window", "mitigation_only", "recurrent", "unresolved", "cleanup_failed"]


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slot_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    environment_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    workload_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    case_key_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    review_evidence_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    recovery_report_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    outcome: Outcome
    eligible_fault: bool = Field(strict=True)
    onset: AwareDatetime | None
    detected: AwareDatetime | None
    confirmed: AwareDatetime | None
    follow_up_until: AwareDatetime
    sampled_stable_seconds: float | None = Field(ge=0, allow_inf_nan=False)
    repair_dispatches: int = Field(strict=True, ge=0, le=1)
    guardian_changed_runtime: bool = Field(strict=True)

    @model_validator(mode="after")
    def timeline(self):
        if self.eligible_fault is not (self.onset is not None):
            raise ValueError("An eligible fault requires a measured onset")
        readings = [item for item in (self.onset, self.detected, self.confirmed, self.follow_up_until) if item is not None]
        if readings != sorted(readings):
            raise ValueError("The receipt timestamps are out of order")
        verified = self.outcome in {"verified_window", "mitigation_only"}
        if verified != (self.confirmed is not None):
            raise ValueError("Confirmed recovery and mitigation need an explicit witnessed endpoint")
        if verified and (not self.eligible_fault or self.detected is None or self.repair_dispatches != 1
                         or self.guardian_changed_runtime or self.sampled_stable_seconds is None):
            raise ValueError("An operator reset or missing effect cannot be confirmed recovery")
        if self.outcome in {"setup_failed", "no_fault"} and (self.eligible_fault or self.repair_dispatches):
            raise ValueError("No-fault or setup results cannot conceal fault recovery or an effect")
        if self.outcome == "missed_detection" and (not self.eligible_fault or self.detected is not None or self.repair_dispatches):
            raise ValueError("A missed detection cannot retain a detection timestamp or effect")
        if self.outcome in {"abstained", "no_effect"} and self.repair_dispatches:
            raise ValueError("No-effect verdict cannot contain an effect dispatch")
        if self.recovery_report_sha256 is not None and not (
            self.eligible_fault and self.detected is not None and self.repair_dispatches == 1
        ):
            raise ValueError("A recovery report requires an eligible fault, detection and one dispatch")
        return self


def assess(envelope, rows):
    protocol = envelope["protocol"]
    if envelope != freeze(protocol["plan"]):
        raise ValueError("The physical study or source no longer matches its freeze")
    plan = protocol["plan"]
    indexed = {}
    slot_ids = {slot["slot_id"] for slot in protocol["slots"]}
    for row in rows:
        receipt = Receipt.model_validate(row)
        if receipt.slot_id in indexed or receipt.slot_id not in slot_ids:
            raise ValueError("Receipt slot is duplicated or not part of this study")
        if any(getattr(receipt, key) != plan[key] for key in (
            "environment_digest", "workload_digest", "case_key_digest", "source_revision"
        )):
            raise ValueError("Receipt comes from a different environment, workload, key or source")
        if receipt.outcome in {"verified_window", "mitigation_only"} and (
            receipt.sampled_stable_seconds < plan["recovery_observation_s"]  # required by Receipt.timeline
            or (receipt.follow_up_until - receipt.confirmed).total_seconds() < plan["recovery_observation_s"]
        ):
            raise ValueError("The sampled recovery or mitigation window does not meet the frozen duration")
        indexed[receipt.slot_id] = receipt
    result = []
    for slot in protocol["slots"]:
        row = indexed.get(slot["slot_id"])
        if row is None:
            result.append({**slot, "status": "not_run", "eligible_fault": None})
            continue
        def duration(moment):
            return (moment - row.onset).total_seconds() if row.onset and moment else None

        detection = duration(row.detected)
        result.append({**slot, "status": row.outcome, "eligible_fault": row.eligible_fault,
            "review_evidence_digest": row.review_evidence_digest, "repair_dispatches": row.repair_dispatches,
            "detection_seconds": detection, "detected_within_deadline": detection <= plan["detection_deadline_s"] if detection is not None else False,
            "confirmed_recovery_seconds": duration(row.confirmed) if row.outcome == "verified_window" else None,
            "follow_up_seconds": duration(row.follow_up_until), "censored_recovery": row.eligible_fault and row.outcome != "verified_window",
            "guardian_changed_runtime": row.guardian_changed_runtime})
    return {"schema_version": 1, "kind": "m6-physical-study-assessment", "protocol_sha256": envelope["sha256"],
        "receipts_sha256": _digest(rows), "planned_slots": len(result), "recorded_slots": len(indexed),
        "outcomes_by_policy": {arm: dict(Counter(row["status"] for row in result if row["policy"] == arm)) for arm in ARMS},
        "trials": result, "independent_review_attested_by_tool": False, "execution_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = assess(_read_json(args.protocol), _read_json(args.receipts))
    _write_new(args.output, result)
    print(json.dumps({key: result[key] for key in ("planned_slots", "recorded_slots", "outcomes_by_policy")}))


if __name__ == "__main__":
    main()
