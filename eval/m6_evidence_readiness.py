"""Check that local healthy baseline evidence was actually retained, read-only."""

import argparse
import json
import re
import sqlite3
from pathlib import Path
from time import time

from core.diagnostics import (
    FRESHNESS_SECONDS,
    ComponentReader,
    DiagnosticRequest,
    TransactionReader,
)
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from core.schemas import ObservationRecord
from core.telemetry import collector_status
from core.timestamps import age_seconds
from eval.shadow_replay import _read_json, _write_new


def _eligible_collector(snapshot, directory, now):
    status = collector_status(directory, max_age=FRESHNESS_SECONDS, now=now)
    return (status["state"] == "observe_only" and status["sensing_ready"] is True
        and snapshot.get("delivery_enabled") is False and snapshot.get("graph_synced") is True
        and snapshot.get("evidence_store") == {"enabled": True, "state": "ready"}
        and bool(snapshot.get("run_id")) and snapshot["schema_version"] == 2
        and (age := age_seconds(snapshot.get("cycle_completed_at"), now=now)) is not None
        and age < FRESHNESS_SECONDS)


def assess(directory: Path, *, clock=time):
    result = {"schema_version": 1, "kind": "m6-healthy-evidence-readiness", "passed": False,
        "matched_fresh_component_services": 0, "fresh_retained_healthy_checkout": False,
        "reason": "evidence_unavailable", "faults_injected": 0, "new_model_calls": 0,
        "live_fault_acceptance": False, "execution_authorized": False}
    try:
        collector_path = directory / "collector_status.json"
        snapshot = _read_json(collector_path)
        now = clock()
        if not _eligible_collector(snapshot, directory, now):
            return {**result, "reason": "observe_only_evidence_collector_not_ready"}
        observations = snapshot["observations"]
        db = directory / "evidence.sqlite"
        if set(observations) != set(REGISTRY.by_name):
            return {**result, "reason": "collector_scope_incomplete"}
        reader = ComponentReader(db)
        for name, payload in observations.items():
            item = ObservationRecord.model_validate(payload)
            window = reader.window(DiagnosticRequest(service_id=name, window_seconds=60), now=now)
            summary = window["summary"]
            matched = (item.status == "HEALTHY" and summary["fresh_now"]
                and summary["status_at_window_end"] == "HEALTHY"
                and summary["latest_age_seconds"] < FRESHNESS_SECONDS
                and re.fullmatch(r"[a-f0-9]{64}", item.instance_id or "")
                and age_seconds(window["samples"][-1]["measured_at"], now=now) == now - item.measured_at.timestamp()
                and any(row["evidence_id"] == item.evidence_id and row["instance_id"] == item.instance_id
                        and row["status"] == item.status for row in window["samples"]))
            result["matched_fresh_component_services"] += int(bool(matched))
        if result["matched_fresh_component_services"] != len(REGISTRY.services):
            return {**result, "reason": "component_reads_do_not_match_fresh_collector_cycle"}
        monitor = _read_json(directory / "symptom_monitor_status.json")
        retained = TransactionReader(db).window(DiagnosticRequest(service_id="frontend", window_seconds=60), now=now)["observations"]
        latest = retained[-1] if retained else None
        if (monitor.get("mode") != "shadow" or monitor.get("delivery_enabled") is not False
                or monitor.get("evidence_store") != "ready" or monitor.get("active_incident_id") is not None
                or not latest or latest != monitor.get("last_observation") or latest["outcome"] != "healthy"
                or (age := age_seconds(latest["measured_at"], now=now)) is None or age >= FRESHNESS_SECONDS
                or sum(row["measured_at"] == latest["measured_at"] for row in retained) != 1
                or not all(step["marker_found"] is True for step in latest["steps"]
                           if step["step"] in {"add_cart", "read_cart", "checkout"})):
            return {**result, "reason": "fresh_retained_healthy_checkout_unavailable"}
        result["fresh_retained_healthy_checkout"] = True
        after = _read_json(collector_path)
        finished = clock()
        if after.get("run_id") != snapshot["run_id"] or not _eligible_collector(after, directory, finished):
            return {**result, "reason": "collector_changed_during_check"}
        if not 0 <= finished - now < FRESHNESS_SECONDS or not all(
            (age := age_seconds(payload["measured_at"], now=finished)) is not None and age < FRESHNESS_SECONDS
            for payload in [*observations.values(), latest]
        ):
            return {**result, "reason": "checked_evidence_expired"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
        return result
    return {**result, "passed": True, "reason": None}


def main():
    from core.config import settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-dir", type=Path, default=settings.audit_dir)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = assess(args.audit_dir)
    _write_new(args.output, result)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
