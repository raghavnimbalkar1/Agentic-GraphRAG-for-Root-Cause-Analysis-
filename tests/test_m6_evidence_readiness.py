"""Verify evidence readiness against a real local SQLite store with synthetic samples."""

from datetime import datetime, timedelta, timezone

import pytest

from core.evidence import EvidenceStore
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from core.schemas import ObservationRecord, SymptomObservation
from eval.m6_evidence_readiness import assess
from eval.shadow_replay import _write_new


@pytest.fixture
def baseline(tmp_path):
    instant = datetime.now(timezone.utc) - timedelta(seconds=2)
    metadata = {"environment_id": REGISTRY.environment_id, "registry_revision": REGISTRY.revision,
                "registry_digest": REGISTRY.digest}
    records = [ObservationRecord(schema_version=2, **metadata, service_id=name, status="HEALTHY",
                measured_at=instant, collected_at=instant, quality="observed", detail="Not exported",
                instance_id=f"{index:064x}") for index, name in enumerate(REGISTRY.by_name, 1)]
    symptom = SymptomObservation(**metadata, started_at=instant - timedelta(seconds=1), measured_at=instant,
        collected_at=instant, outcome="healthy", quality="observed", steps=[
            {"step": step, "success": True, "status_code": 200, "marker_found": True, "latency_s": 0.01}
            for step in ("home", "add_cart", "read_cart", "checkout", "cleanup_cart")])
    snapshot = {"schema_version": 2, "state": "ready", "delivery_enabled": False, "run_id": "collector-a",
        "graph_synced": True, "evidence_store": {"enabled": True, "state": "ready"},
        "timestamp": instant.timestamp(), "cycle_completed_at": instant.timestamp(),
        "dependencies": {name: {"state": "connected"} for name in ("docker", "neo4j")},
        "observations": {row.service_id: row.model_dump(mode="json") for row in records}}
    monitor = {"mode": "shadow", "delivery_enabled": False, "active_incident_id": None,
        "evidence_store": "ready", "last_observation": symptom.model_dump(mode="json")}
    store = EvidenceStore(tmp_path / "evidence.sqlite")
    return store, snapshot, records, monitor, symptom


@pytest.mark.parametrize("issue,reason", [(None, None),
    ("delivery", "observe_only_evidence_collector_not_ready"),
    ("unretained", "component_reads_do_not_match_fresh_collector_cycle"),
    ("old_episode", "fresh_retained_healthy_checkout_unavailable"),
    ("wrong_symptom", "fresh_retained_healthy_checkout_unavailable")])
def test_readiness_checks_exact_live_records_not_only_heartbeat(baseline, tmp_path, issue, reason):
    store, snapshot, records, monitor, symptom = baseline
    store.append_observations(records[:-1] if issue == "unretained" else records)
    store.record_symptom(symptom)
    if issue == "delivery":
        snapshot["delivery_enabled"] = True
    if issue == "old_episode":
        monitor["active_incident_id"] = "SYM-older"
    if issue == "wrong_symptom":
        monitor["last_observation"]["evidence_id"] = "SYMOBS-" + "f" * 32
    _write_new(tmp_path / "collector_status.json", snapshot)
    _write_new(tmp_path / "symptom_monitor_status.json", monitor)
    result = assess(tmp_path)
    assert result["passed"] is (issue is None)
    assert result["reason"] == reason
    assert not result["execution_authorized"]
    if issue is None:
        assert result["matched_fresh_component_services"] == 12 and result["fresh_retained_healthy_checkout"]
