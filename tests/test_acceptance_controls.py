from unittest.mock import Mock
from types import SimpleNamespace

import httpx
import pytest

from eval.context_ablation import context_library, risk_ranked_choice, selection_fixture, summarize_pairs
from eval.live_acceptance import wait_detected
from simulation.application_canary import check_application
from eval.plot_controls import prompt_character_rows
from scripts.check_environment import api_reachability


def test_selection_fixture_includes_real_multiple_candidate_condition():
    cases = selection_fixture()["scenarios"]
    assert len(cases) == 9
    cpu = next(case for case in cases if case["id"] == "cpu-multiple-sops")
    assert cpu["observations"]["adservice"] == "HIGH_CPU"


def test_synthetic_library_never_creates_executable_candidates():
    rows = [{"name": "Restart", "description": "Restart", "risk_level": "MEDIUM",
             "applies_to": ["frontend"], "trigger_condition": "CRASH_LOOPING"}]
    library = context_library(rows, 50)
    assert len(library) == 51
    assert all(row.get("script_path") is None and row["applies_to"] == ["synthetic-unrelated-service"]
               for row in library[1:])
    assert "Applies to: frontend" in library[0]["description"]
    assert "Trigger: CRASH_LOOPING" in library[0]["description"]
    assert risk_ranked_choice([{"name": "Danger", "risk_level": "HIGH"}]) is None
    assert risk_ranked_choice([{"name": "Restart", "risk_level": "MEDIUM"},
                               {"name": "Flush", "risk_level": "LOW"}]) == "Flush"


def test_ablation_errors_stay_in_selection_denominator():
    pairs = [{"distractors": 0, "risk_ranked_choice": "Restart",
              "candidate_context": {"valid_selection": True, "prompt_characters": 100, "usage": None, "latency_s": 1}},
             {"distractors": 0, "risk_ranked_choice": "Restart",
              "candidate_context": {"error": "timeout", "prompt_characters": 100, "usage": None, "latency_s": 2}}]
    result = summarize_pairs(pairs)["0"]["treatments"]["candidate_context"]
    assert result["n_failed"] == 1
    assert result["valid_selection_rate"] == 0.5
    assert result["tokens"]["mean"] is None


def test_plot_cannot_relabel_paid_or_incomplete_results_as_no_model_controls():
    with pytest.raises(ValueError):
        prompt_character_rows({"metadata": {"kind": "paired_context_ablation"}})
    with pytest.raises(ValueError):
        prompt_character_rows({"metadata": {"kind": "selection_policy"},
                               "call_budget": {"attempted": 0}, "completed": False})


def test_preflight_checks_api_liveness_without_a_model_request(monkeypatch):
    response = SimpleNamespace(status_code=200, json=lambda: {"status": "ok"})
    get = Mock(return_value=response)
    monkeypatch.setattr("scripts.check_environment.httpx.get", get)
    assert api_reachability()
    assert get.call_args.args[0].endswith("/health")
    response.status_code = 503
    assert not api_reachability()


@pytest.mark.parametrize("payload,status,expected", [
    ({"worker_admission": "clear"}, 200, "clear"),
    ({"worker_admission": "worker_hold"}, 200, "worker_hold"),
    ({"worker_admission": "controlled_hold"}, 200, "controlled_hold"),
    ({"worker_admission": "capacity"}, 200, "capacity"),
    ({"worker_admission": "PRIVATE"}, 200, "unavailable"),
    ({"worker_admission": []}, 200, "unavailable"),
    ([], 200, "unavailable"),
    ({"worker_admission": "clear"}, 503, "unavailable"),
])
def test_worker_admission_uses_only_recognized_loopback_responses(monkeypatch, payload, status, expected):
    from core import agent_status

    get = Mock(return_value=SimpleNamespace(status_code=status, json=lambda: payload))
    monkeypatch.setattr(agent_status.httpx, "get", get)
    assert agent_status.worker_admission(8888) == expected
    get.assert_called_once_with("http://127.0.0.1:8888/admission", timeout=2, trust_env=False)


def test_live_preflight_refuses_admission_hold_even_when_all_other_checks_pass(monkeypatch, capsys):
    from scripts import check_environment

    monkeypatch.setattr("sys.argv", ["check_environment", "--live"])
    report = dict.fromkeys(("python_compatible", "env_file", "executor_definition", "docker", "neo4j",
        "all_services_healthy", "managed_targets", "restricted_control_reachable", "collector_fresh",
        "alert_delivery_enabled", "api_reachable"), True)
    report["worker_admission"] = "worker_hold"
    monkeypatch.setattr(check_environment, "check", lambda live: report)
    with pytest.raises(SystemExit) as exit:
        check_environment.main()
    assert exit.value.code == 1
    assert '"worker_admission": "worker_hold"' in capsys.readouterr().out


@pytest.mark.parametrize("change", ["none", "delivery", "collector_stale", "legacy", "graph_stale",
                                    "missing_service", "storefront_down", "old_agent", "worker_hold"])
def test_observe_only_preflight_requires_fresh_complete_baseline(monkeypatch, change):
    from core.registry import DEFAULT_DEPLOYMENT
    from scripts import check_environment

    telemetry = {"schema_version": 2, "state": "observe_only", "delivery_enabled": change == "delivery",
                 "sensing_ready": change != "collector_stale", "graph_synced": True}
    if change == "legacy":
        telemetry["schema_version"] = 1
    snapshot = {service: {"status": "HEALTHY", "age_seconds": 1} for service in DEFAULT_DEPLOYMENT.by_name}
    if change == "missing_service":
        del snapshot["redis-cart"]
    if change == "graph_stale":
        snapshot["redis-cart"]["age_seconds"] = 31
    graph = Mock()
    graph.get_service_snapshot.return_value = snapshot
    monkeypatch.setattr("core.telemetry.collector_status", lambda: telemetry)
    monkeypatch.setattr("graph.graph_client.GraphClient", lambda: graph)
    monkeypatch.setattr(check_environment, "api_reachability", lambda: True)
    monkeypatch.setattr("core.agent_status.worker_admission", lambda _: {
        "old_agent": "unavailable", "worker_hold": "worker_hold",
    }.get(change, "clear"))
    get = Mock(return_value=httpx.Response(503 if change == "storefront_down" else 200))
    monkeypatch.setattr(check_environment.httpx, "get", get)
    result = check_environment.observe_only_baseline()
    assert result["ready"] is (change == "none")
    assert result["checkout"] == "not_run"
    get.assert_called_once_with("http://127.0.0.1:8080/", timeout=3, trust_env=False)
    graph.close.assert_called_once()


def test_live_correlation_checks_actual_collector_condition_field(monkeypatch):
    monkeypatch.setattr("eval.live_acceptance.matching_incident", lambda *args: (
        {"condition": "OOM_KILLED", "alert_id": "INC-X"}, None))
    assert wait_detected("redis-cart", "OOM_KILLED", 0)["alert_id"] == "INC-X"
    with pytest.raises(RuntimeError, match="different condition"):
        wait_detected("redis-cart", "STALE_DATA", 0)


def test_canary_requires_cart_contents_and_checkout_marker():
    bodies = iter(["home", "0PUK6V6EV0", "Cart (1)", "Not an order confirmation", "home"])
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, text=next(bodies), headers={"set-cookie": "session=synthetic; Path=/"})

    result = check_application(transport=httpx.MockTransport(handle))
    assert not result["success"]
    assert result["steps"][3]["marker_found"] is False
    assert result["steps"][-1]["step"] == "cleanup_cart"
    assert all(str(request.url).startswith("http://127.0.0.1:8080/") for request in seen)
