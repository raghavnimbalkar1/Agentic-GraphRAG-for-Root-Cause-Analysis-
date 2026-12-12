"""Exercise the alert route and shared durable hold without live effects."""

import asyncio
import json
import subprocess
import sys
from unittest.mock import AsyncMock

import httpx
import pytest

from agent import main
from agent.incident_manager import IncidentManager
from core.audit import write_report
from core.config import settings
from core.health import Observation
from core.operation_journal import JournalDenied
from core.registry import DEFAULT_DEPLOYMENT
from core.schemas import AlertPayload, ExecutionResult, RCAReport
from simulation.incident_delivery import IncidentDelivery
from tests.test_operation_journal import identity


ENV = DEFAULT_DEPLOYMENT.environment_id


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "audit_dir", tmp_path)
    monkeypatch.setattr(main.app.state, "incidents", IncidentManager(tmp_path / "incidents.sqlite"), raising=False)
    return tmp_path


def alert(name):
    return AlertPayload(alert_id=name, service="paymentservice", error_type="CONNECTION_REFUSED", message="test")


def report_for(payload, status, *, clean=True):
    execution = [] if status == "ESCALATED" else [ExecutionResult(skill_name="Payment_Restart_SOP",
        script_path="/sops/container/restart.sh", exit_code=0 if clean else 1, success=clean, sandbox_cleaned=clean)]
    return RCAReport(alert_id=payload.alert_id, alert_service=payload.service, alert_error_type=payload.error_type,
        root_cause_node=payload.service, dependency_chain=[payload.service], skills_executed=[e.skill_name for e in execution],
        execution_history=execution, total_hops=len(execution), all_services_healthy=status == "RESOLVED",
        resolution_status=status)


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


async def send(http, payload):
    return await http.post("/alert", json=payload.model_dump(mode="json"))


@pytest.mark.asyncio
@pytest.mark.parametrize("status,clean,persist,safe", [
    ("RESOLVED", True, True, True), ("ESCALATED", True, True, True), ("FAILED", False, True, False),
    ("RESOLVED", False, True, False), ("RESOLVED", True, False, False), ("PARTIAL", True, True, False),
])
async def test_only_clean_retained_result_releases_worker_admission(worker, monkeypatch, status, clean, persist, safe):
    async def execute(payload):
        hold = main._operation_journal().pending_worker(ENV)
        assert hold["alert_id"] == payload.alert_id
        report = report_for(payload, status, clean=clean)
        if persist:
            write_report(report)
        return report

    runner = AsyncMock(side_effect=execute)
    monkeypatch.setattr(main, "_run_incident", runner)
    async with client() as http:
        first = await send(http, alert("INC-one"))
        assert first.status_code == 200
        assert first.json().get("worker_review_required", False) is (not safe)
        assert (main._operation_journal().pending_worker(ENV) is None) is safe
        main.app.state.incidents = IncidentManager(worker / "incidents.sqlite")
        duplicate = await send(http, alert("INC-one"))
        assert duplicate.status_code == (200 if persist else 409)
        if persist:
            assert duplicate.json().get("worker_review_required", False) is (not safe)
        different = await send(http, alert("INC-two"))
        assert different.status_code == (200 if safe else 409)
        if not safe:
            assert different.json()["detail"] == "worker_review_required"
    assert runner.await_count == (2 if safe else 1)


@pytest.mark.asyncio
async def test_controlled_attempt_blocks_worker_before_runner_and_report(worker, monkeypatch):
    store = main._operation_journal()
    lease = store.reserve(identity(environment_id=ENV), {})
    lease.record("effect_attempted", {})
    lease.close()
    runner = AsyncMock(side_effect=AssertionError("Graph or provider was invoked"))
    monkeypatch.setattr(main, "_run_incident", runner)
    async with client() as http:
        response = await send(http, alert("INC-new"))
    assert response.status_code == 409 and response.json()["detail"] == "deployment_review_required"
    assert not list(worker.glob("rca_*.json"))
    runner.assert_not_called()


@pytest.mark.asyncio
async def test_active_worker_excludes_controlled_and_duplicate_delivery_shares_task(worker, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def execute(payload):
        started.set()
        await release.wait()
        report = report_for(payload, "ESCALATED")
        write_report(report)
        return report

    runner = AsyncMock(side_effect=execute)
    monkeypatch.setattr(main, "_run_incident", runner)
    async with client() as http:
        request = asyncio.create_task(send(http, alert("INC-one")))
        await asyncio.wait_for(started.wait(), timeout=5)
        duplicate = asyncio.create_task(send(http, alert("INC-one")))
        try:
            with pytest.raises(JournalDenied, match="writer_active"):
                main._operation_journal().reserve(identity(environment_id=ENV), {})
            hold = main._operation_journal().pending_worker(ENV)
            with pytest.raises(JournalDenied, match="writer_active"):
                main._operation_journal().acknowledge_worker(ENV, "INC-one",
                    expected_started_at=hold["started_at"], approve_review=True)
        finally:
            release.set()
        left, right = await asyncio.gather(request, duplicate)
    assert left.status_code == right.status_code == 200 and left.json() == right.json()
    runner.assert_awaited_once()


@pytest.mark.asyncio
async def test_alert_http_queue_full_is_retryable_and_has_no_claim(worker, monkeypatch):
    manager = IncidentManager(worker / "incidents.sqlite", max_pending=1)
    monkeypatch.setattr(main.app.state, "incidents", manager)
    started, release = asyncio.Event(), asyncio.Event()

    async def execute(payload):
        started.set()
        await release.wait()
        report = report_for(payload, "ESCALATED")
        write_report(report)
        return report

    monkeypatch.setattr(main, "_run_incident", execute)
    async with client() as http:
        occupied = asyncio.create_task(send(http, alert("INC-active")))
        await asyncio.wait_for(started.wait(), timeout=5)
        try:
            refused = await send(http, alert("INC-retryable"))
            assert refused.status_code == 503
        finally:
            release.set()
        assert (await occupied).status_code == 200
        assert (await send(http, alert("INC-retryable"))).status_code == 200


CHILD = """
import asyncio, os, sys
from pathlib import Path
from agent import main
from agent.incident_manager import IncidentManager
from core.audit import write_report
from tests.test_worker_journal import alert, report_for
main.settings.audit_dir = root = Path(sys.argv[1])
phase = sys.argv[2]
async def execute(payload):
    if phase != "before_effect":
        (root / "simulated-effect").touch(exist_ok=False)
    if phase == "after_report":
        write_report(report_for(payload, "RESOLVED"))
    os._exit(86)
main._run_incident = execute
manager = IncidentManager(root / "incidents.sqlite")
asyncio.run(manager.submit(alert("INC-crashed"), main._run_guarded_incident))
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before_effect", "after_effect", "after_report"])
async def test_process_exit_blocks_new_work_until_exact_operator_review(worker, monkeypatch, phase):
    child = subprocess.run([sys.executable, "-c", CHILD, str(worker), phase], capture_output=True, timeout=20)
    assert child.returncode == 86, child.stderr.decode()
    main.app.state.incidents = IncidentManager(worker / "incidents.sqlite")
    runner = AsyncMock(side_effect=AssertionError("Old or competing repair repeated"))
    monkeypatch.setattr(main, "_run_incident", runner)
    store = main._operation_journal()
    pending = store.pending_worker(ENV)
    assert pending["alert_id"] == "INC-crashed"
    async with client() as http:
        duplicate = await send(http, alert("INC-crashed"))
        assert duplicate.status_code == (200 if phase == "after_report" else 409)
        assert (await send(http, alert("INC-other"))).json()["detail"] == "worker_review_required"
        status = (await http.get("/incidents/INC-crashed")).json()
        assert status["worker_review_required"] is True
        assert status["status"] == ("RESOLVED" if phase == "after_report" else "REVIEW_REQUIRED")
        assert (await http.get("/health")).json() == {"status": "ok"}
        assert (await http.get("/admission")).json() == {"worker_admission": "worker_hold"}
    runner.assert_not_called()
    assert (worker / "simulated-effect").exists() == (phase != "before_effect")
    with pytest.raises(JournalDenied, match="worker_review_required"):
        store.reserve(identity(environment_id=ENV), {})
    with pytest.raises(JournalDenied, match="worker_review_required"):
        with store.diagnostic_guard(ENV, "RPL-" + "d" * 64, original_trigger="SYMOBS-" + "a" * 32):
            raise AssertionError("Diagnostic guard admitted")
    with pytest.raises(JournalDenied, match="explicit_worker_review_required"):
        store.acknowledge_worker(ENV, "INC-crashed", expected_started_at=pending["started_at"])
    with pytest.raises(JournalDenied, match="worker_review_identity_changed"):
        store.acknowledge_worker(ENV, "INC-crashed", expected_started_at="wrong", approve_review=True)
    closed = store.acknowledge_worker(ENV, "INC-crashed", expected_started_at=pending["started_at"], approve_review=True)
    assert closed["execution_authorized"] is False and store.pending_worker(ENV) is None
    with pytest.raises(JournalDenied, match="worker_incident_already_admitted"):
        with store.worker_guard(ENV, "INC-crashed"):
            raise AssertionError("Old alert admitted after review")
    async def escalate(payload):
        report = report_for(payload, "ESCALATED")
        write_report(report)
        return report

    monkeypatch.setattr(main, "_run_incident", escalate)
    async with client() as http:
        assert (await send(http, alert("INC-other"))).status_code == 409
        assert (await send(http, alert("INC-subsequent"))).status_code == 200
    assert store.pending_worker(ENV) is None


def test_local_review_command_inspects_and_releases_only_exact_hold(worker, capsys):
    from simulation.operation_review import main as review

    store = main._operation_journal()
    with store.worker_guard(ENV, "INC-review"):
        pass
    args = ["--journal", str(store.path)]
    assert review([*args, "show"]) == 0
    seen = json.loads(capsys.readouterr().out)["worker_review"]
    acknowledge = [*args, "acknowledge-worker", "INC-review", "--started-at", seen["started_at"]]
    assert review(acknowledge) != 0
    assert store.pending_worker(ENV) == seen
    capsys.readouterr()
    assert review([*acknowledge, "--approve-review"]) == 0
    assert json.loads(capsys.readouterr().out)["automatic_retry_allowed"] is False
    assert store.pending_worker(ENV) is None


def test_delivery_retains_attention_state_for_unconfirmed_worker_result(worker, monkeypatch):
    async def execute(payload):
        report = report_for(payload, "FAILED", clean=False)
        write_report(report)
        return report

    runner = AsyncMock(side_effect=execute)
    monkeypatch.setattr(main, "_run_incident", runner)

    async def post_to_worker(payload):
        async with client() as http:
            return await http.post("/alert", json=payload)

    service = "paymentservice"
    delivery = IncidentDelivery(worker / "episodes.json", "http://test/alert")
    observation = Observation("CONNECTION_REFUSED", "synthetic")
    delivery.observe(service, observation)
    delivery.observe(service, observation)
    delivery.send_one(service, post=lambda _endpoint, *, json, timeout: asyncio.run(post_to_worker(json)))
    restored = IncidentDelivery(delivery.path, delivery.endpoint)
    assert restored.episodes[service]["state"] == "attention_required"
    assert restored.episodes[service]["error"] == "worker_review_required"
    assert restored.episodes[service]["outcome"] == "FAILED"
    restored.send_one(service, post=lambda *_args, **_kwargs: pytest.fail("Collector retried held alert"))
    runner.assert_awaited_once()


@pytest.mark.asyncio
async def test_langgraph_verification_and_report_release_hold_after_simulated_success(worker, monkeypatch):
    from agent import graph
    from agent.nodes import evaluator

    def retrieve(state):
        return {"root_cause_node": "paymentservice", "root_condition": state["alert_error_type"],
                "dependency_chain": ["paymentservice", "checkoutservice"], "current_skill": "Payment_Restart_SOP"}

    def execute(state):
        assert main._operation_journal().pending_worker(ENV)["alert_id"] == state["alert_id"]
        result = report_for(alert(state["alert_id"]), "RESOLVED").execution_history[0]
        return {"execution_history": [result.model_copy(update={"attempt": 1})]}

    def observe(services):
        assert set(services) == {"paymentservice", "checkoutservice"}
        assert main._operation_journal().pending_worker(ENV) is not None
        return {service: {"healthy": True} for service in services}

    class GraphUpdates:
        def update_service_status(self, service, status, _error):
            assert main._operation_journal().pending_worker(ENV) is not None
            updates.append((service, status))

    updates = []
    monkeypatch.setattr(graph, "retrieve_context", retrieve)
    monkeypatch.setattr(graph, "llm_decide", lambda _state: {"llm_decision": "execute"})
    monkeypatch.setattr(graph, "run_sop", execute)
    monkeypatch.setattr(evaluator, "verify_incident", observe)
    monkeypatch.setattr(evaluator, "GraphClient", GraphUpdates)
    monkeypatch.setattr(main, "agent_graph", graph.build_graph().compile())
    async with client() as http:
        result = await send(http, alert("INC-graph"))
        assert result.status_code == 200 and result.json()["status"] == "RESOLVED"
        assert "worker_review_required" not in result.json()
    assert main._operation_journal().pending_worker(ENV) is None
    assert updates == [("paymentservice", "HEALTHY"), ("checkoutservice", "HEALTHY")]
    assert main.read_report("INC-graph").all_services_healthy
