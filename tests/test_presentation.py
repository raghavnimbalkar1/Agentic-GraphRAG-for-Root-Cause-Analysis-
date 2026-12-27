"""Presentation defaults are read-only except for a private mock checkout."""

import json

from eval import m6_evidence_readiness
from scripts import presentation


def test_replay_uses_retained_evidence_without_runtime_sources(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(presentation, "_run", lambda *args: (_ for _ in ()).throw(AssertionError(args)))
    html = presentation.render_replay()
    for label in ("Archived evidence replay · not live", "121.8 s", "6.512 s", "9,025", "operator approved",
                  "not_recovered", "12/12", "8/12", "3/3", "2/3", "data:image/png;base64,"):
        assert label in html
    assert all(name in html for name in (presentation.PAYMENT, presentation.NEGATIVE, presentation.MATCHED, presentation.REGRESSION))
    assert "<script" not in html and 'src="http' not in html


def test_unhealthy_or_delivery_enabled_baseline_never_starts_checkout(monkeypatch, tmp_path):
    seen = []

    def process(module, *args):
        seen.append(module)
        args[-1].write_text(json.dumps({"fresh_graph_healthy_services": 12, "probe_readiness": {
            "observe_only_ready": True, "graph_synced": True, "retains_component_evidence": True,
            "automatic_delivery_enabled": True}}))
        return 0

    monkeypatch.setattr(presentation, "_run", process)
    assert presentation.baseline(tmp_path / "new") == 2
    assert seen == ["eval.m6_environment"]
    assert not (tmp_path / "new" / "readiness.json").exists()


def test_baseline_uses_retained_observations_and_no_second_monitor(monkeypatch, tmp_path):
    seen = []

    def process(module, *args):
        seen.append(module)
        if module == "eval.m6_environment":
            args[-1].write_text(json.dumps({"fresh_graph_healthy_services": 12, "probe_readiness": {
                "observe_only_ready": True, "graph_synced": True, "retains_component_evidence": True,
                "automatic_delivery_enabled": False}}))
        return 0

    result = {"passed": True, "matched_fresh_component_services": 12,
              "fresh_retained_healthy_checkout": True, "new_model_calls": 0}
    monkeypatch.setattr(presentation, "_run", process)
    monkeypatch.setattr(m6_evidence_readiness, "assess", lambda _: result)
    destination = tmp_path / "monitor"
    assert presentation.baseline(destination, use_monitor=True) == 0
    assert seen == ["eval.m6_environment"]
    assert json.loads((destination / "readiness.json").read_text()) == result
    assert presentation.baseline(tmp_path / "once") == 0
    assert seen[-2:] == ["eval.m6_environment", "simulation.symptom_monitor"]
