"""The console must not present a historical RCA report as a cleared hold."""

from unittest.mock import Mock

import httpx
import pytest

from core.audit import write_json_atomic, write_report
from core.config import settings
from core.operation_journal import OperationJournal
from core.registry import DEFAULT_DEPLOYMENT
from dashboard.components import agent_log
from tests.test_worker_journal import alert, report_for


SERVICE = "paymentservice"
ALERT_ID = "INC-outcome"
ENV = DEFAULT_DEPLOYMENT.environment_id


@pytest.fixture
def audit(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "audit_dir", tmp_path)
    write_json_atomic(tmp_path / "collector_events.json", [
        {"source": "telemetry", "service": SERVICE, "detected_at": 20, "alert_id": ALERT_ID},
    ])
    monkeypatch.setattr(agent_log.httpx, "get", Mock(side_effect=AssertionError("Unexpected network read")))
    return tmp_path


def mock_status(monkeypatch, body):
    get = Mock(return_value=httpx.Response(200, json=body))
    monkeypatch.setattr(agent_log.httpx, "get", get)
    return get


def test_report_is_not_required_to_surface_a_restarted_worker_hold(audit, monkeypatch):
    journal = OperationJournal(audit / "controlled_operations.sqlite")
    with journal.worker_guard(ENV, ALERT_ID):
        pass
    get = mock_status(monkeypatch, {"alert_id": ALERT_ID, "status": "REVIEW_REQUIRED"})
    assert agent_log.scenario_outcome(SERVICE, 10) == ("review_required", None)
    get.assert_called_once_with(f"http://127.0.0.1:{settings.alert_listen_port}/incidents/{ALERT_ID}",
                                timeout=2, trust_env=False)


def test_active_worker_waits_even_after_report_then_surfaces_review_on_exit(audit, monkeypatch):
    journal = OperationJournal(audit / "controlled_operations.sqlite")
    report = report_for(alert(ALERT_ID), "RESOLVED")
    with journal.worker_guard(ENV, ALERT_ID):
        write_report(report)
        get = mock_status(monkeypatch, {"alert_id": ALERT_ID, "status": "IN_PROGRESS"})
        assert agent_log.scenario_outcome(SERVICE, 10) == ("waiting", None)
    get.side_effect = httpx.ConnectError("offline")
    assert agent_log.scenario_outcome(SERVICE, 10) == ("review_required", report.model_dump(mode="json"))


def test_only_exact_collector_attention_matches_and_clean_reports_remain_visible(audit):
    path = audit / "collector_episodes.json"
    write_json_atomic(path, {SERVICE: {"payload": {"alert_id": "INC-different"}, "state": "attention_required"}})
    assert agent_log.scenario_outcome(SERVICE, 10) == ("waiting", None)
    report = report_for(alert(ALERT_ID), "RESOLVED")
    write_report(report)
    assert agent_log.scenario_outcome(SERVICE, 10) == ("reported", report.model_dump(mode="json"))
    write_json_atomic(path, {SERVICE: {"payload": {"alert_id": ALERT_ID}, "state": "attention_required"}})
    assert agent_log.scenario_outcome(SERVICE, 10) == ("delivery_attention", report.model_dump(mode="json"))


def test_no_stale_or_unrelated_hold_match(audit):
    journal = OperationJournal(audit / "controlled_operations.sqlite")
    with journal.worker_guard(ENV, "INC-other"):
        pass
    assert agent_log.scenario_outcome(SERVICE, 10) == ("waiting", None)
    assert agent_log.scenario_outcome(SERVICE, 21) == ("waiting", None)


@pytest.mark.parametrize("file", ["collector_episodes.json", "controlled_operations.sqlite"])
def test_unavailable_review_evidence_does_not_yield_success(audit, file):
    report = report_for(alert(ALERT_ID), "RESOLVED")
    write_report(report)
    (audit / file).write_text("corrupt")
    assert agent_log.scenario_outcome(SERVICE, 10) == ("review_unknown", report.model_dump(mode="json"))


def test_missing_journal_with_retained_lock_does_not_yield_success(audit):
    journal = OperationJournal(audit / "controlled_operations.sqlite")
    report = report_for(alert(ALERT_ID), "RESOLVED")
    with journal.worker_guard(ENV, ALERT_ID):
        write_report(report)
    journal.path.rename(audit / "moved.sqlite")
    assert agent_log.scenario_outcome(SERVICE, 10) == ("review_unknown", report.model_dump(mode="json"))
