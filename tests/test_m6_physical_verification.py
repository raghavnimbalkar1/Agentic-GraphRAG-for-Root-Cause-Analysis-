"""Mocked paired verification evidence; no live faults, checkouts or provider calls."""

from datetime import datetime, timedelta
import json

import pytest

from eval.m6_physical_protocol import freeze
from eval.m6_physical_verification import compare_study, main
from eval.shadow_campaign import _digest
from tests.test_bound_execution import factory as factory
from tests.test_bound_recovery import application, prepared as prepared, verify
from tests.test_m6_physical_assessment import receipt
from tests.test_m6_physical_protocol import plan


def bind(slot, report, **changes):
    start, end = (datetime.fromisoformat(report[field]) for field in ("started_at", "finished_at"))
    observed = report["outcome"] in {"verified_recovery_window", "verified_mitigation"}
    outcome = {"verified_recovery_window": "verified_window", "verified_mitigation": "mitigation_only",
               "recurrence_observed": "recurrent"}.get(report["outcome"], "unresolved")
    return receipt(slot, **{"recovery_report_sha256": _digest(report), "outcome": outcome,
        "onset": (start - timedelta(seconds=12)).isoformat(), "detected": (start - timedelta(seconds=7)).isoformat(),
        "follow_up_until": end.isoformat(), "confirmed": report["initial_confirmation_at"] if observed else None,
        "sampled_stable_seconds": report["soak_observed_seconds"] if observed else None, **changes})


def test_paired_replay_retains_unrun_no_effect_and_three_distinct_endpoints(prepared):
    study = freeze(plan())
    a, b, c = [row["slot_id"] for row in study["protocol"]["slots"][:3]]
    recovered = verify(prepared())
    rows = [bind(a, recovered),
            receipt(b, outcome="abstained", repair_dispatches=0, confirmed=None, sampled_stable_seconds=None),
            receipt(c, outcome="unresolved", confirmed=None, sampled_stable_seconds=None)]
    result = compare_study(study, rows, {a: recovered})
    assert result["compared_slots"] == 1 and result["recorded_slots"] == 3 and result["planned_slots"] == 12
    passed, no_dispatch, missing, unrun = result["trials"][:4]
    assert passed["comparison"] == "both_report_ready"
    assert passed["component_ready_seconds_from_onset"] < passed["first_recovery_confirmation_seconds_from_onset"]
    assert passed["verified_window_finished_seconds_from_onset"] >= passed["first_recovery_confirmation_seconds_from_onset"] + 120
    assert no_dispatch["comparison"] == "not_applicable_no_dispatch"
    assert missing["comparison"] == "missing_after_dispatch"
    assert unrun["comparison"] == "not_run"
    assert not result["physical_false_recovery_rate_measured"] and not result["execution_authorized"]


@pytest.mark.parametrize("unknown, expected", [(False, "component_ready_transaction_failed"),
    (True, "component_ready_window_unverified")])
def test_application_failure_and_unknown_probe_stay_distinct(prepared, unknown, expected):
    study = freeze(plan())
    slot = study["protocol"]["slots"][0]["slot_id"]
    case = prepared()
    case.canary.side_effect = lambda _: application(unknown=True) if unknown else application(failed="checkout")
    report = verify(case)
    row = compare_study(study, [bind(slot, report)], {slot: report})["trials"][0]
    assert row["comparison"] == expected
    assert row["first_recovery_confirmation_seconds_from_onset"] is None
    assert row["verified_window_finished_seconds_from_onset"] is None


def test_mitigation_is_not_a_confirmed_recovery(prepared):
    study = freeze(plan())
    slot = study["protocol"]["slots"][0]["slot_id"]
    model = verify(prepared("adservice/throttle.sh"))
    result = compare_study(study, [bind(slot, model)], {slot: model})["trials"][0]
    assert result["comparison"] == "both_report_ready" and result["reviewed_outcome"] == "mitigation_only"
    assert result["first_recovery_confirmation_seconds_from_onset"] is None
    forged = bind(slot, model, outcome="verified_window")
    with pytest.raises(ValueError, match="do not support"):
        compare_study(study, [forged], {slot: model})


def test_samples_after_guardian_intervention_do_not_credit_the_policy(prepared):
    study = freeze(plan())
    slot = study["protocol"]["slots"][0]["slot_id"]
    report = verify(prepared())
    row = bind(slot, report, outcome="unresolved", confirmed=None, sampled_stable_seconds=None,
               guardian_changed_runtime=True)
    result = compare_study(study, [row], {slot: report})["trials"][0]
    assert result["comparison"] == "sampled_window_not_credited" and result["guardian_changed_runtime"]
    assert result["verified_window_finished_seconds_from_onset"] is None


def test_cli_only_reads_committed_slot_files_and_preserves_existing_outputs(prepared, monkeypatch, tmp_path):
    study = freeze(plan())
    slot = study["protocol"]["slots"][0]["slot_id"]
    report = verify(prepared())
    protocol, receipts, raw, output = (tmp_path / name for name in ("protocol.json", "receipts.json", "raw", "result.json"))
    protocol.write_text(json.dumps(study))
    receipts.write_text(json.dumps([bind(slot, report)]))
    raw.mkdir()
    (raw / f"{slot}.json").write_text(json.dumps(report))
    monkeypatch.setattr("sys.argv", ["verification", "--protocol", str(protocol), "--receipts", str(receipts),
                                   "--reports-dir", str(raw), "--output", str(output)])
    main()
    assert json.loads(output.read_text())["compared_slots"] == 1
    with pytest.raises(FileExistsError):
        main()
    (raw / f"{slot}.json").unlink()
    (raw / f"{slot}.json").symlink_to(protocol)
    with pytest.raises(ValueError, match="only committed"):
        main()


@pytest.mark.parametrize("change, reason", [("missing", "exactly"), ("unexpected", "exactly"), ("digest", "receipt digest"),
    ("unbound_success", "needs its committed"), ("reuse", "different slots"), ("before_detection", "outside"),
    ("confirmation", "do not support"), ("overstated_window", "do not support")])
def test_report_and_timeline_must_match_review(prepared, change, reason):
    study = freeze(plan())
    slot, other = [row["slot_id"] for row in study["protocol"]["slots"][:2]]
    report = verify(prepared())
    changes = {}
    reports = {slot: report}
    if change == "missing":
        reports = {}
    elif change == "unexpected":
        reports[other] = report
    elif change == "digest":
        changes["recovery_report_sha256"] = "e" * 64
    elif change == "unbound_success":
        reports = {}
        changes["recovery_report_sha256"] = None
    elif change == "before_detection":
        changes["detected"] = (datetime.fromisoformat(report["started_at"]) + timedelta(seconds=1)).isoformat()
    elif change == "confirmation":
        changes["confirmed"] = (datetime.fromisoformat(report["initial_confirmation_at"]) - timedelta(seconds=1)).isoformat()
    elif change == "overstated_window":
        changes["sampled_stable_seconds"] = 130
    rows = [bind(slot, report, **changes)]
    if change == "reuse":
        reports[other] = report
        rows.append(bind(other, report))
    with pytest.raises(ValueError, match=reason):
        compare_study(study, rows, reports)
