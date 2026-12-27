"""Observe one bounded no-fault window on the already running local collector."""

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep, time

from core.audit import read_report
from core.config import settings
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from core.telemetry import collector_status
from core.timestamps import age_seconds
from eval.shadow_replay import _read_json, _write_new
from simulation.application_canary import check_application


def _snapshot(directory):
    payload = _read_json(directory / "collector_status.json")
    now = time()
    observations = payload.get("observations", {})
    ages = [age_seconds(row.get("measured_at"), now=now) for row in observations.values()]
    qualified = (payload.get("delivery_enabled") is False and payload.get("schema_version") == 2
        and payload.get("graph_synced") is True and payload.get("state") in {"ready", "polling"}
        and (heartbeat := age_seconds(payload.get("timestamp"), now=now)) is not None and heartbeat <= 30
        and (cycle_age := age_seconds(payload.get("cycle_completed_at"), now=now)) is not None and cycle_age <= 30
        and set(observations) == set(REGISTRY.by_name) and all(age is not None and age <= 30 for age in ages)
        and all(row.get("quality") == "observed" and row.get("status") == "HEALTHY" for row in observations.values()))
    return {"eligible": bool(qualified), "sampled_at": now, "cycle_completed_at": payload.get("cycle_completed_at"),
        "run_id": payload.get("run_id"), "services_healthy": sum(r.get("status") == "HEALTHY" for r in observations.values())}


def _measure(label):
    raw = check_application()
    return {"phase": label, "observed_at": datetime.now(timezone.utc).isoformat(), "passed": raw["success"],
        "steps": [{key: step[key] for key in ("step", "status_code", "success", "latency_s")} for step in raw["steps"]]}


def run(output, seconds):
    if type(seconds) is not int or not 60 <= seconds <= 600:
        raise ValueError("The no-fault pilot requires 60 to 600 seconds")
    directory = settings.audit_dir
    status = collector_status(directory, max_age=30)
    before = _snapshot(directory)
    if status["state"] != "observe_only" or not before["eligible"] or not before["run_id"]:
        raise ValueError("Refusing the no-fault pilot without a fresh, healthy observe-only collector")
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    first = _measure("before")
    _write_new(output / "before.json", {"collector": before, "canary": first})
    if not first["passed"]:
        raise ValueError("Baseline checkout did not pass")
    started, clock = time(), monotonic()
    samples = []
    while True:
        sample = _snapshot(directory)
        samples.append(sample)
        _write_new(output / "samples" / f"{len(samples):03}.json", sample)
        if not sample["eligible"] or sample["run_id"] != before["run_id"] or monotonic() - clock >= seconds:
            break
        sleep(5)
    ended, observed = time(), round(monotonic() - clock, 3)
    final = _measure("after")
    _write_new(output / "after.json", final)
    events_path = directory / "collector_events.json"
    events = _read_json(events_path) if events_path.is_file() else []
    created = [event for event in events if started <= event["detected_at"] <= ended and event["source"] == "telemetry"]
    event_times = [row["cycle_completed_at"] for row in samples if row["eligible"]]
    unique_cycles = len(set(event_times))
    covered = (observed >= seconds and len(event_times) == len(samples) and unique_cycles >= math.ceil(seconds / 10)
        and abs(observed - (ended - started)) < 5 and all(row["run_id"] == before["run_id"] for row in samples))
    summary = {"schema_version": 1, "kind": "m6-local-no-fault-pilot", "planned_seconds": seconds,
        "observed_seconds": observed, "distinct_collector_cycles": unique_cycles, "local_canaries_passed": int(first["passed"]) + int(final["passed"]),
        "complete_sampled_window": covered, "created_telemetry_incidents": len(created),
        "created_incidents_with_an_rca_report": sum(read_report(event["alert_id"], directory=directory) is not None for event in created),
        "physical_faults_injected": 0, "new_model_calls": 0, "automatic_delivery_enabled": False,
        "passed": covered and final["passed"] and not created,
        "scope": "sampled-local-baseline-not-a-production-false-alert-rate"}
    _write_new(output / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.output, args.seconds)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
