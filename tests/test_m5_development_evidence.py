"""Keep experimental endpoints and all retained outcomes identifiable."""

import hashlib
import json
import shutil
from collections import Counter
from pathlib import Path

import pytest

from eval.m5_development_evidence import ROOT, build_ledger
from eval.plot_m5_development import figure_manifest


def test_december_ledger_retains_inventory_and_disjoint_endpoints():
    ledger = build_ledger()
    rows = ledger["records"]
    assert ledger["source_files"] == 11
    assert len(rows) == 14
    assert Counter(row["result"] for row in rows) == {
        "sampled_recovery_verified": 5, "verification_not_passed": 3,
        "stopped_before_effect": 4, "stopped_before_fault": 1, "physical_no_replay_verified": 1,
    }
    for row in rows:
        source = row["source"]
        raw = (ROOT / source["file"]).read_bytes()
        assert source["sha256"] == hashlib.sha256(raw).hexdigest()
        assert len(source["revision"]) == 40
        record = json.loads(raw)
        for part in source["pointer"].split("/")[1:]:
            record = record[int(part)] if isinstance(record, list) else record[part]
        assert record["outcome"] == row["recorded_outcome"]
    by_id = {row["id"]: row for row in rows}
    assert by_id["redis-interruption-2"]["observed_soak_seconds"] is None
    assert by_id["redis-interruption-2"]["detection_seconds"] == 10.96
    assert by_id["payment-repeat"]["procedure_dispatches"] == 0
    assert by_id["m5_payment_diagnostic_repeat"]["observed_soak_seconds"] == 125.268


@pytest.fixture
def replica(tmp_path):
    for block in ("20261211", "20261212"):
        shutil.copytree(ROOT / block, tmp_path / block)
    return tmp_path


def rewrite(root: Path, relative, change):
    path = root / relative
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


@pytest.mark.parametrize("action", ["drop", "add"])
def test_ledger_requires_expected_slice_files(replica, action):
    if action == "drop":
        (replica / "20261211/controlled_workflow_groq_001.json").unlink()
    else:
        (replica / "20261212/unreviewed.json").touch()
    with pytest.raises(ValueError, match="source inventory changed"):
        build_ledger(replica)


def test_ledger_rejects_changed_parent_batch_classification(replica):
    rewrite(replica, "20261212/m5_payment_repeat_redis.json", lambda data: data.update(passed=True))
    with pytest.raises(ValueError, match="batch summary"):
        build_ledger(replica)


def test_ledger_rejects_counting_later_checkout_as_verified_window(replica):
    rewrite(replica, "20261212/m5_payment_diagnostic_repeat.json",
            lambda data: data["verification"].update(checkout_http=[200, 500, 200, 200]))
    with pytest.raises(ValueError, match="checkout evidence"):
        build_ledger(replica)


def test_ledger_rejects_missing_replay_denial(replica):
    rewrite(replica, "20261212/m5_redis_worker_interruption.json",
            lambda data: data["trials"][1].update(duplicate_alert_http=200))
    with pytest.raises(ValueError, match="no-replay evidence"):
        build_ledger(replica)


def test_ledger_rejects_boolean_counts(replica):
    rewrite(replica, "20261211/controlled_workflow_groq_005.json",
            lambda data: data["model"].update(actual_requests=True))
    with pytest.raises(ValueError, match="accounting"):
        build_ledger(replica)


def test_figure_keeps_all_outcomes_but_plots_only_verified_soaks():
    ledger = build_ledger()
    manifest = figure_manifest(ledger)
    assert manifest == figure_manifest(build_ledger())
    assert [row["id"] for row in manifest["rows"]] == [row["id"] for row in ledger["records"]]
    assert len(manifest["ledger_sha256"]) == 64
    assert sum(row["plotted_soak_seconds"] is not None for row in manifest["rows"]) == 5
    assert all(row["plotted_soak_seconds"] is None for row in manifest["rows"]
               if row["result"] != "sampled_recovery_verified")
