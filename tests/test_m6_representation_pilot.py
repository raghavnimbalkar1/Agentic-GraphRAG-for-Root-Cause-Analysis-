import json
from collections import Counter

import pytest

from eval.m6_representation_pilot import (
    assess,
    assess_run,
    digest,
    freeze,
    load_frozen,
    run,
    write_new,
)
from eval.representation import ARMS, open_arm


def test_frozen_pairing_hashes_and_arm_order():
    manifest = freeze(42, 2)
    assert manifest == freeze(42, 2)
    assert manifest["provider_calls_allowed"] == manifest["physical_effects_allowed"] == 0
    assert len(manifest["cases"]) == 22
    schedule = manifest["schedule"]
    assert len(schedule) == len({row["slot"] for row in schedule}) == 88
    for left, right in zip(schedule[::2], schedule[1::2], strict=True):
        assert left["case_id"] == right["case_id"]
        assert left["input_sha256"] == right["input_sha256"]
        assert {left["arm"], right["arm"]} == set(ARMS)
    for case_id in manifest["cases"]:
        assert {row["arm"] for row in schedule if row["case_id"] == case_id and row["order"] == 1} == set(ARMS)
    assert freeze(43, 2)["schedule"] != schedule


def test_offline_run_checks_all_slots_and_will_not_overwrite(tmp_path):
    manifest = freeze(7, 2)
    bundle = tmp_path / "manifest.json"
    write_new(bundle, {"sha256": digest(manifest), "manifest": manifest})
    output = tmp_path / "run"
    run(load_frozen(bundle), output)
    report = assess_run(manifest, output)
    assert report["paired"] == {
        "both_correct": 44, "graph_only": 0, "relational_only": 0,
        "neither_correct": 0, "exact_output_agreement": 44,
    }
    assert report["all_slots_completed"] and report["run_receipt_present"]
    assert Counter(row["expected"]["outcome"] for row in report["trials"]) == {"root": 68, "none": 8, "review": 12}
    assert all(count["correct"] == count["planned"] == 44 for count in report["arm_counts"].values())
    with pytest.raises(FileExistsError):
        run(manifest, output)


def test_failed_negative_and_missing_pair_never_count_as_correct():
    manifest = freeze(2, 1)
    negative = next(row for row in manifest["schedule"] if row["case_id"] == "negative-stale")
    result = assess(manifest, [{**negative, "status": "failed", "error_kind": "TimeoutError"}])
    assert result["paired"]["neither_correct"] == 22
    assert not result["all_slots_completed"]
    assert sum(count["missing"] for count in result["arm_counts"].values()) == 43
    assert sum(count["failed"] for count in result["arm_counts"].values()) == 1


@pytest.mark.parametrize("problem", ["duplicate", "unknown", "wrong-input", "boolean-latency"])
def test_assessment_rejects_changed_trial_slots(problem):
    manifest = freeze(2, 1)
    trial = {**manifest["schedule"][0], "status": "failed", "error_kind": "TimeoutError"}
    rows = [trial]
    if problem == "duplicate":
        rows.append(trial)
    elif problem == "unknown":
        trial["slot"] = "other"
    elif problem == "wrong-input":
        trial["input_sha256"] = "0" * 64
    else:
        trial.pop("error_kind")
        trial.update(status="completed", prediction={}, query_latency_ns=True)
    with pytest.raises(ValueError):
        assess(manifest, rows)


def test_frozen_manifest_detects_rehashed_changes(tmp_path):
    manifest = freeze(14, 1)
    manifest["cases"]["redis-d1"]["truth"]["candidates"] = []
    path = tmp_path / "manifest.json"
    write_new(path, {"sha256": digest(manifest), "manifest": manifest})
    with pytest.raises(ValueError, match="manifest"):
        load_frozen(path)


def test_interrupted_output_keeps_slots_and_receipt_detects_tampering(tmp_path):
    manifest = freeze(5, 1)
    output = tmp_path / "run"
    run(manifest, output)
    trials = output / "trials.jsonl"
    raw = trials.read_bytes()
    trials.write_bytes(raw + b"{")
    with pytest.raises(ValueError, match="receipt"):
        assess_run(manifest, output)
    (output / "receipt.json").unlink()
    trials.write_bytes(raw.splitlines(keepends=True)[0] + b"{")
    report = assess_run(manifest, output)
    assert not report["run_receipt_present"]
    assert sum(row["status"] == "missing" for row in report["trials"]) == 43


def test_equal_facts_include_fallback_and_multi_candidate_case():
    facts = freeze(2, 1)["facts"]
    expected = [("AdService_CPU_Throttle_SOP", "MEDIUM"), ("AdService_Restart_SOP", "MEDIUM")]
    for arm in ARMS:
        with open_arm(arm, facts) as backend:
            assert sorted(backend.candidates("adservice", "HIGH_CPU")) == expected
            assert backend.fallbacks("Redis_Restart_SOP", "redis-cart") == [("Redis_Restart_SOP", "Redis_Flush_SOP")]
            assert backend.fallbacks("Redis_Restart_SOP", "frontend") == []


def test_catalog_projection_does_not_serialize_executable_commands():
    manifest = freeze(27, 1)
    data = json.dumps(manifest["facts"])
    assert "/sops/" not in data
    assert "script_path" not in data and "execution_authorized" not in data
