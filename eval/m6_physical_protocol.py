"""Freeze the public schedule for a reviewer-owned physical pilot; never run it."""

import argparse
import json
import random
from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from eval.shadow_campaign import _digest
from eval.shadow_replay import _read_json, _write_new

ARMS = ("fixed", "model")


class PhysicalPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    environment_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    workload_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    case_key_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    case_ids: tuple[str, ...] = Field(min_length=2, max_length=12)
    seed: int = Field(strict=True, ge=0, le=2**32 - 1)
    repetitions: int = Field(strict=True, ge=1, le=3)
    detection_deadline_s: int = Field(strict=True, ge=30, le=180)
    recovery_observation_s: int = Field(strict=True, ge=120, le=300)

    @model_validator(mode="after")
    def opaque_cases(self):
        alphabet = set("0123456789abcdef")
        if len(set(self.case_ids)) != len(self.case_ids) or any(
            len(case_id) != 32 or set(case_id) - alphabet for case_id in self.case_ids
        ):
            raise ValueError("Each case requires a distinct opaque 32-character hexadecimal ID")
        return self


def freeze(value):
    plan = PhysicalPlan.model_validate(value)
    rng = random.Random(plan.seed)
    shuffled = sorted(plan.case_ids)
    rng.shuffle(shuffled)
    slots = []
    for repeat in range(1, plan.repetitions + 1):
        order = shuffled[:]
        if repeat > 1:
            rng.shuffle(order)
        for case in order:
            arms = ARMS if (shuffled.index(case) + repeat) % 2 else ARMS[::-1]
            for arm in arms:
                slot_id = _digest([plan.case_key_digest, case, repeat, arm])[:32]
                slots.append({"slot_id": slot_id, "case_id": case, "repetition": repeat, "policy": arm})
    body = {"schema_version": 1, "kind": "m6-physical-study-preparation",
        "plan": plan.model_dump(mode="json"), "slots": slots, "execution_evidence_max_age_s": 30,
        "automatic_delivery_authorized": False, "fault_injection_authorized": False, "execution_authorized": False,
        "provider_calls_authorized": 0, "reviewer_identity_attested": False,
        "protocol_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    return {"sha256": _digest(body), "protocol": body}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    envelope = freeze(_read_json(args.review_plan))
    _write_new(args.output, envelope)
    print(json.dumps({"protocol_digest": envelope["sha256"], "planned_slots": len(envelope["protocol"]["slots"]),
                      "fault_injection_authorized": False, "provider_calls_authorized": 0}))


if __name__ == "__main__":
    main()
