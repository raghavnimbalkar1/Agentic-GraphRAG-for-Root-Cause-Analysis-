"""Exercise the no-fault observation gate without a real collector or canary."""

import pytest

from eval import m6_healthy_soak as module


@pytest.fixture
def clocked(tmp_path, monkeypatch):
    t = [1000]
    directory = tmp_path / "audit"
    directory.mkdir()
    monkeypatch.setattr(module.settings, "audit_dir", directory)
    monkeypatch.setattr(module, "collector_status", lambda *_a, **_kw: {"state": "observe_only"})
    monkeypatch.setattr(module, "monotonic", lambda: t[0])
    monkeypatch.setattr(module, "time", lambda: t[0])
    monkeypatch.setattr(module, "sleep", lambda seconds: t.__setitem__(0, t[0] + seconds))
    monkeypatch.setattr(module, "_measure", lambda phase: {"phase": phase, "passed": True})
    monkeypatch.setattr(module, "_snapshot", lambda _: {"eligible": True, "run_id": "run-a", "cycle_completed_at": t[0]})
    return directory, t


def test_passing_synthetic_window_keeps_both_canaries(clocked, tmp_path):
    result = module.run(tmp_path / "window", 60)
    assert result["passed"] and result["observed_seconds"] == 60
    assert result["distinct_collector_cycles"] == 13 and result["local_canaries_passed"] == 2
    assert result["created_telemetry_incidents"] == result["new_model_calls"] == 0


def test_no_fault_event_is_counted_and_does_not_pass(clocked, tmp_path, monkeypatch):
    directory, _ = clocked
    module._write_new(directory / "collector_events.json", [{"alert_id": "INC-TEST", "detected_at": 1010, "source": "telemetry"}])
    monkeypatch.setattr(module, "read_report", lambda *_a, **_kw: None)
    result = module.run(tmp_path / "window", 60)
    assert not result["passed"] and result["complete_sampled_window"] and result["created_telemetry_incidents"] == 1


def test_restarted_collector_or_nonadvancing_samples_are_not_a_soak(clocked, tmp_path, monkeypatch):
    _, t = clocked
    monkeypatch.setattr(module, "_snapshot", lambda _: {"eligible": True, "run_id": "run-a" if t[0] < 1010 else "run-b",
                                                       "cycle_completed_at": t[0]})
    result = module.run(tmp_path / "restarted", 60)
    assert not result["complete_sampled_window"] and result["observed_seconds"] == 10
    monkeypatch.setattr(module, "_snapshot", lambda _: {"eligible": True, "run_id": "run-a", "cycle_completed_at": 1010})
    result = module.run(tmp_path / "frozen", 60)
    assert not result["complete_sampled_window"] and result["observed_seconds"] == 60
