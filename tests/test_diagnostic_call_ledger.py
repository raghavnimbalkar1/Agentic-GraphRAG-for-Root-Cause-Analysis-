"""Real SQLite accounting and subprocess exits, with a local synthetic model driver."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import Mock

import pytest

from agent.diagnostic_continuation import continue_diagnosis, start_diagnosis
from agent.shadow import DriverReply, ShadowRunner
from core.diagnostic_call_ledger import DiagnosticCallLedger
from core.operation_journal import OperationJournal
from core.workflow_checkpoints import CheckpointDenied, DiagnosticCheckpoints
from eval.baselines.investigation import FixedProbePolicy
from tests.test_shadow_loop import ScriptedDriver, USAGE, read, session, source as source, suggest
from tests.test_shadow_replan import epoch

ABSTAIN = {"action": "abstain", "reason": "insufficient_evidence"}


class LocalModel(ScriptedDriver):
    kind = "model"


def run(source, path, driver):
    return ShadowRunner(session(source), source[2], driver).run(checkpoint_path=path)


def test_admission_precedes_driver_and_usage_precedes_retained_read(source, tmp_path, monkeypatch):
    path = tmp_path / "workflow.sqlite"
    store = DiagnosticCheckpoints(path)
    active = session(source)
    original = active.call

    def check_admission(messages):
        row = store.inspect()[0]
        ledger = row["provider_call_ledger"]
        assert row["pending_work_may_have_run"] and not row["usage_complete"]
        assert ledger["admissions"] == ledger["unresolved_admissions"] == 1
        assert ledger["calls"][0]["usage"] is None
        assert ledger["calls"][0]["prompt_sha256"] == sha256(json.dumps(messages).encode()).hexdigest()
        return read("paymentservice")

    def check_settlement(request):
        row = store.inspect()[0]
        assert row["checkpointed_decisions"] == 1
        assert row["provider_call_ledger"]["calls"][0]["usage"] == USAGE
        return original(request)

    monkeypatch.setattr(active, "call", check_settlement)
    report = ShadowRunner(active, source[2], LocalModel([check_admission, suggest])).run(checkpoint_path=path)
    row = store.inspect()[0]
    ledger = row["provider_call_ledger"]
    assert row["usage_complete"] and row["state"] == "completed_history"
    assert report["workflow_checkpoint"]["provider_ledger_version"] == ledger["mode"]
    assert ledger["admissions"] == report["provider_attempts"] == 2
    assert ledger["known_reported_tokens"] == report["known_reported_tokens"] == 240
    assert ledger["reserved_admission_units"] == report["admission_units"]
    assert ledger["unresolved_admissions"] == ledger["unknown_usage_calls"] == 0
    assert all(set(call) == {"number", "prompt_sha256", "prompt_bytes", "estimated_input_tokens", "reserved_admission_units",
        "max_output_tokens", "recorded_at", "disposition", "resolved_at", "usage"} for call in ledger["calls"])


@pytest.mark.parametrize("reply", [TimeoutError("PRIVATE SDK text"), DriverReply("PRIVATE response", None),
                                   DriverReply("PRIVATE response", {**USAGE, "total_tokens": 0})])
def test_unknown_usage_remains_null_and_stops_dispatch(source, tmp_path, reply):
    path = tmp_path / "workflow.sqlite"
    driver = LocalModel([read("paymentservice"), reply, ABSTAIN])
    report = run(source, path, driver)
    row = DiagnosticCheckpoints(path).inspect(include_state=True)[0]
    ledger = row["provider_call_ledger"]
    assert report["provider_attempts"] == len(driver.calls) == 2
    assert not row["usage_complete"] and not report["usage_complete"]
    assert ledger["unknown_usage_calls"] == 1 and ledger["unresolved_admissions"] == 0
    assert ledger["known_reported_tokens"] == 120 and ledger["calls"][1]["usage"] is None
    assert "PRIVATE" not in json.dumps(row)
    retry = LocalModel([ABSTAIN])
    with pytest.raises(CheckpointDenied, match="workflow_already_admitted_review_required"):
        run(source, path, retry)
    assert not retry.calls


def test_expiry_during_admission_does_not_send_the_request(source, tmp_path, monkeypatch):
    path = tmp_path / "workflow.sqlite"
    runner = ShadowRunner(session(source), source[2], driver := LocalModel([ABSTAIN]))
    admit = DiagnosticCallLedger.admit

    def delay(self, attempt):
        admit(self, attempt)
        monkeypatch.setattr(runner, "_remaining_seconds", lambda: 0)

    monkeypatch.setattr(DiagnosticCallLedger, "admit", delay)
    with pytest.raises(CheckpointDenied, match="provider_deadline_after_admission"):
        runner.run(checkpoint_path=path)
    ledger = DiagnosticCheckpoints(path).inspect()[0]["provider_call_ledger"]
    assert ledger["admissions"] == ledger["not_dispatched"] == 1
    assert ledger["unresolved_admissions"] == 0 and not driver.calls


def test_admission_time_is_charged_to_driver_timeout(source, tmp_path, monkeypatch):
    path = tmp_path / "workflow.sqlite"
    runner = ShadowRunner(session(source), source[2], driver := LocalModel([ABSTAIN]))
    admit = DiagnosticCallLedger.admit

    def delay(self, attempt):
        admit(self, attempt)
        monkeypatch.setattr(runner, "_remaining_seconds", lambda: 2.5)

    monkeypatch.setattr(DiagnosticCallLedger, "admit", delay)
    assert runner.run(checkpoint_path=path)["termination_reason"] == "abstained"
    assert driver.calls[0]["timeout_seconds"] == 2.5


@pytest.mark.parametrize("boundary", ["admitted", "usage_reported"])
@pytest.mark.parametrize("after_commit", [False, True])
def test_real_sqlite_commit_uncertainty_stops_next_dispatch(source, tmp_path, monkeypatch, boundary, after_commit):
    original = sqlite3.connect
    path = tmp_path / "workflow.sqlite"
    fired = []

    class LostAck(sqlite3.Connection):
        def __exit__(self, kind, *args):
            if kind is None and not fired and self.in_transaction:
                try:
                    row = self.execute("SELECT disposition FROM diagnostic_provider_calls").fetchone()
                except sqlite3.OperationalError:
                    row = None
                if row == (boundary,):
                    fired.append(True)
                    if after_commit:
                        super().__exit__(kind, *args)
                    else:
                        self.rollback()
                    raise OSError("PRIVATE test commit acknowledgement unavailable")
            return super().__exit__(kind, *args)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: original(*a, **k, factory=LostAck))
    active = session(source)
    monkeypatch.setattr(active, "call", evidence_read := Mock())
    driver = LocalModel([read("paymentservice"), ABSTAIN])
    with pytest.raises(CheckpointDenied, match="workflow_persistence_unconfirmed"):
        ShadowRunner(active, source[2], driver).run(checkpoint_path=path)
    assert fired and len(driver.calls) == (boundary == "usage_reported")
    evidence_read.assert_not_called()
    row = DiagnosticCheckpoints(path).inspect()[0]
    ledger = row["provider_call_ledger"]
    assert ledger["admissions"] == (boundary == "usage_reported" or after_commit)
    assert ledger["known_reported_tokens"] == (120 if boundary == "usage_reported" and after_commit else 0)
    assert row["checkpointed_decisions"] == 0 and not row["usage_complete"]
    with pytest.raises(CheckpointDenied, match="workflow_already_admitted_review_required"):
        run(source, path, LocalModel([ABSTAIN]))


CRASH = '''
from datetime import datetime, timezone
import os, sys
from pathlib import Path
from agent.shadow import ShadowRunner
from core.diagnostic_call_ledger import DiagnosticCallLedger
from eval.shadow_controls import seed_case, fixture_topology
from tests.test_diagnostic_call_ledger import LocalModel, ABSTAIN
from tests.test_shadow_loop import session
root, phase = Path(sys.argv[1]), sys.argv[2]
data = seed_case(root / 'evidence.sqlite', {'paymentservice': 'CONNECTION_REFUSED'})
cutoff = datetime.now(timezone.utc)
class Crash(LocalModel):
    def complete(self, *a, **k):
        (root / 'synthetic-dispatch').touch()
        if phase == 'in-driver':
            os._exit(41)
        return super().complete(*a, **k)
admit, settle = DiagnosticCallLedger.admit, DiagnosticCallLedger.settle
def after_admit(self, *args, **kwargs):
    admit(self, *args, **kwargs)
    if phase == 'after-admit':
        os._exit(41)
def after_settle(self, *args, **kwargs):
    settle(self, *args, **kwargs)
    os._exit(41)
DiagnosticCallLedger.admit = after_admit
DiagnosticCallLedger.settle = after_settle
topology = fixture_topology(cutoff)
ShadowRunner(session((data, cutoff, topology)), topology, Crash([ABSTAIN])).run(checkpoint_path=root / 'workflow.sqlite')
'''


@pytest.mark.parametrize("phase", ["after-admit", "in-driver", "after-settlement"])
def test_actual_process_exit_retains_admission_and_only_reported_usage(source, tmp_path, phase):
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    proc = subprocess.run([sys.executable, "-c", CRASH, str(child_dir), phase], cwd=Path.cwd(),
                          capture_output=True, timeout=20)
    assert proc.returncode == 41, proc.stderr.decode()
    assert (child_dir / "synthetic-dispatch").exists() == (phase != "after-admit")
    path = child_dir / "workflow.sqlite"
    row = DiagnosticCheckpoints(path).inspect()[0]
    ledger = row["provider_call_ledger"]
    assert row["checkpointed_decisions"] == 0 and row["checkpointed_reported_tokens"] == 0
    assert ledger["admissions"] == 1 and ledger["unresolved_admissions"] == (phase != "after-settlement")
    assert ledger["known_reported_tokens"] == (120 if phase == "after-settlement" else 0)
    assert not row["usage_complete"] and not row["automatic_resume_allowed"]
    driver = LocalModel([ABSTAIN])
    with pytest.raises(CheckpointDenied, match="workflow_already_admitted_review_required"):
        run(source, path, driver)
    assert not driver.calls


@pytest.mark.parametrize("sql", ["DELETE FROM diagnostic_provider_runs", "DELETE FROM diagnostic_provider_calls",
    "UPDATE diagnostic_provider_calls SET disposition='admitted'", "UPDATE diagnostic_provider_calls SET usage='{}'",
    "UPDATE diagnostic_provider_runs SET ledger_version='future'"])
def test_readonly_inspection_rejects_missing_or_inconsistent_accounting(source, tmp_path, sql):
    path = tmp_path / "workflow.sqlite"
    run(source, path, LocalModel([ABSTAIN]))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)
    with pytest.raises(CheckpointDenied):
        DiagnosticCheckpoints(path).inspect()


def test_legacy_model_history_remains_readable_but_not_continuable(source, tmp_path):
    path = tmp_path / "workflow.sqlite"
    run(source, path, ScriptedDriver([ABSTAIN]))
    store = DiagnosticCheckpoints(path)
    with closing(sqlite3.connect(path)) as db, db:
        identity = json.loads(db.execute("SELECT identity FROM diagnostic_runs").fetchone()[0])
        identity["driver_kind"] = "model"
        db.execute("UPDATE diagnostic_runs SET identity=?", (json.dumps(identity),))
    row = store.inspect()[0]
    assert row["provider_call_ledger"] == {"mode": "checkpoint-only-legacy"}
    with pytest.raises(CheckpointDenied, match="workflow_provider_ledger_missing"):
        store.load_controller(row["thread_id"])


def test_no_admission_for_pre_call_provider_denial(source, tmp_path):
    path = tmp_path / "workflow.sqlite"
    driver = LocalModel([])
    driver.wait_for_admission = Mock(return_value=False)
    report = run(source, path, driver)
    row = DiagnosticCheckpoints(path).inspect()[0]
    assert report["termination_reason"] == "provider_admission_exhausted"
    assert row["provider_call_ledger"]["admissions"] == 0 and not driver.calls


def test_known_model_usage_binds_to_continuation_receipt_and_later_mismatch_blocks_load(tmp_path):
    class StructuredModel:
        kind = "model"
        structured_decisions = True

        def estimate_input_tokens(self, _messages):
            return 1000

        def complete(self, messages, **_kwargs):
            decision = json.loads(policy.complete(messages).content)
            return DriverReply(json.dumps({"decision": decision}), USAGE, "stop")

    policy = FixedProbePolicy()
    first = epoch(statuses={"paymentservice": "DOWN"})
    path = tmp_path / "workflow.sqlite"
    result = start_diagnosis(first, StructuredModel(), workflow_database=path,
        operation_journal=OperationJournal(tmp_path / "operations.sqlite"), approve_start=True, approve_external=True)
    assert result["outcome"] == "checkpointed", result["reason"] if "reason" in result else result["outcome"]
    store = DiagnosticCheckpoints(path)
    assert store.load_controller(result["thread_id"])["claimed_child"] is None
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE diagnostic_provider_calls SET usage=? WHERE number=1",
                   (json.dumps({"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}),))
    with pytest.raises(CheckpointDenied, match="provider_ledger_checkpoint_mismatch"):
        store.load_controller(result["thread_id"])


def test_unknown_model_usage_blocks_new_epoch_even_with_fresh_approval(tmp_path):
    class UnknownModel(LocalModel):
        structured_decisions = True

        def estimate_input_tokens(self, _messages):
            return 1000

    path = tmp_path / "workflow.sqlite"
    first = epoch(statuses={"paymentservice": "DOWN"})
    fresh = epoch(1, statuses={"checkoutservice": "DEGRADED"}, previous=first)
    options = {"workflow_database": path, "operation_journal": OperationJournal(tmp_path / "operations.sqlite"),
               "approve_external": True}
    result = start_diagnosis(first, UnknownModel([DriverReply("", None)]), approve_start=True, **options)
    assert result["outcome"] == "rejected"
    row = DiagnosticCheckpoints(path).inspect()[0]
    assert row["provider_call_ledger"]["unknown_usage_calls"] == 1
    driver = UnknownModel([])
    response = continue_diagnosis(first, fresh, driver, parent_thread_id=row["thread_id"], approve_continuation=True, **options)
    assert response["reason"] == "completed_known_diagnostic_checkpoint_required" and not driver.calls
