"""The controlled-operation view reads only sanitized SQLite projections."""

from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

from core.operation_journal import OperationJournal
from core.registry import DEFAULT_DEPLOYMENT
from tests.test_operation_journal import identity


def view(directory):
    return AppTest.from_string(
        "from pathlib import Path\nfrom dashboard.components.controlled_operations import render\n"
        f"render(Path({str(directory)!r}))\n"
    ).run(timeout=10)


def seed(directory, stages, **receipt):
    journal = OperationJournal(directory / "controlled_operations.sqlite")
    attempt = journal.reserve(identity(environment_id=DEFAULT_DEPLOYMENT.environment_id), {})
    for stage in stages:
        attempt.record(stage, receipt)
    attempt.close()
    return journal


@pytest.mark.parametrize("stages,label", [
    (["not_dispatched"], "Not dispatched"),
    (["effect_attempted"], "Effect unconfirmed"),
    (["effect_attempted", "effect_uncertain"], "Effect uncertain"),
    (["effect_attempted", "operation_confirmed"], "Operation confirmed"),
    (["effect_attempted", "operation_confirmed", "verifying", "verified_recovery_window"], "Recovery window verified"),
])
def test_operation_view_keeps_uncertainty_and_review_distinct(tmp_path, stages, label, monkeypatch):
    journal = seed(tmp_path, stages, payment_endpoint_failure="payment_address_in_use",
                   raw_docker_error="PRIVATE_DOCKER_RESPONSE", owner_secret="PRIVATE_OWNER")
    before = journal.inspect(receipt=True)
    for name in ("reserve", "acknowledge_terminal", "resume_verification"):
        monkeypatch.setattr(OperationJournal, name, Mock(side_effect=AssertionError("Journal mutation")))
    app = view(tmp_path)
    assert not app.exception and not app.button
    table = app.dataframe[0].value
    assert table["Stage"].tolist() == [label]
    assert table["Review"].tolist() == ["Barrier retained"]
    assert table["Payment preflight"].tolist() == ["Original payment address is occupied"]
    assert "PRIVATE" not in table.to_json() and before[0]["identity"]["instance_id"] not in table.to_json()
    assert journal.inspect(receipt=True) == before


def test_missing_and_corrupt_journals_do_not_create_or_expose_data(tmp_path):
    missing = view(tmp_path)
    assert not missing.exception and not missing.button and not missing.dataframe
    assert missing.info[0].value == "No controlled operation journal."
    assert not list(tmp_path.iterdir())
    path = tmp_path / "controlled_operations.sqlite"
    path.write_text("PRIVATE_CORRUPT_PAYLOAD")
    damaged = view(tmp_path)
    assert not damaged.exception and not damaged.dataframe
    assert damaged.warning[0].value == "Controlled operation journal unavailable. Review state unknown."


def test_unknown_receipt_category_does_not_become_visible_text(tmp_path):
    seed(tmp_path, ["not_dispatched"], payment_endpoint_failure="PRIVATE_UNKNOWN")
    app = view(tmp_path)
    assert not app.exception and app.dataframe[0].value["Payment preflight"].tolist() == ["Not recorded"]


def test_journal_with_other_environment_is_not_rendered(tmp_path):
    journal = OperationJournal(tmp_path / "controlled_operations.sqlite")
    journal.reserve(identity(environment_id="other-environment"), {}).close()
    app = view(tmp_path)
    assert not app.exception and not app.dataframe
    assert app.info[0].value == "No retained controlled attempts for this deployment."


def test_worker_hold_is_read_only_and_does_not_render_alert_id(tmp_path, monkeypatch):
    journal = OperationJournal(tmp_path / "controlled_operations.sqlite")
    env = DEFAULT_DEPLOYMENT.environment_id
    with journal.worker_guard(env, "INC-private-alert"):
        pass
    before = journal.pending_worker(env)
    monkeypatch.setattr(OperationJournal, "acknowledge_worker", Mock(side_effect=AssertionError("Journal mutation")))
    app = view(tmp_path)
    assert not app.exception and not app.button and not app.dataframe
    assert [issue.value for issue in app.warning] == ["Alert worker running or awaiting review."]
    assert journal.pending_worker(env) == before
