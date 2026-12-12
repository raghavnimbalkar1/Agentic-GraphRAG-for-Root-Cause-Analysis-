"""Full checkpoint-to-recovery workflow with real journals and offline adapters."""

import json
import subprocess
import sys
from datetime import timedelta
from unittest.mock import Mock

import httpx
import pytest

from agent import controlled_workflow as workflow, diagnostic_continuation as continuation, procedure_execution
from agent.procedure_execution import evidence_digest
from agent.shadow import DriverReply
from agent.shadow_provider import GroqShadowDriver
from agent.shadow_rate import RollingTokenAdmission
from agent.tools import bound_executor, recovery_verifier
from core.config import settings
from core.health import Observation
from core import workflow_checkpoints
from core.operation_journal import JournalDenied, OperationJournal
from core.payment_endpoint import PAYMENT_RESTART, PaymentEndpoint
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from core.workflow_checkpoints import CheckpointDenied, DiagnosticCheckpoints
from eval.baselines.investigation import FixedProbePolicy
from eval.shadow_capture import declared_topology
from eval.shadow_replay import FrozenInputs, materialize, save_inputs
from simulation.controlled_workflow import main
from tests.test_bound_execution import EXECUTION_CONTEXT, factory as factory
from tests.test_bound_recovery import application, CONTEXT, READ_COMPONENTS
from tests.test_procedure_binding import inputs


def _rehearsal(factory, monkeypatch, tmp_path, *, redis=False):
    case = factory("redis/restart.sh", binding=("redis-cart", "OOM_KILLED"), failed_step="add_cart") if redis else (
        factory(binding=("paymentservice", "CONNECTION_REFUSED")))
    case.condition = "OOM_KILLED" if redis else "CONNECTION_REFUSED"
    case.failed_step = "add_cart" if redis else "checkout"
    case.measurements = {case.target: next(row.payload["measurements"] for row in case.origin.records
        if row.kind == "component" and row.payload["service_id"] == case.target)} if redis else {}
    origin = case.origin
    case.clock.value += 5
    export = case.graph.get_dependency_topology.return_value
    fresh = inputs(index=1, previous=origin, statuses={case.target: case.condition},
                   measurements=case.measurements, failed_step=case.failed_step)
    fresh = FrozenInputs.model_validate({**fresh.model_dump(mode="json"), "source_kind": "retained-observation",
        "topology": declared_topology(export, captured_at=fresh.as_of).model_dump(mode="json")})
    monkeypatch.setattr(continuation, "utc_now", case.wall)
    class WorkflowClock(workflow_checkpoints.datetime):
        @classmethod
        def now(cls, tz=None):
            return case.wall()

    monkeypatch.setattr(workflow_checkpoints, "datetime", WorkflowClock)
    case.clock.value -= 5
    case.journal = OperationJournal(tmp_path / "operations.sqlite")
    case.path = tmp_path / "workflow.sqlite"
    case.store = DiagnosticCheckpoints(case.path)
    started = continuation.start_diagnosis(origin, FixedProbePolicy(), workflow_database=case.path,
        operation_journal=case.journal, approve_start=True, clock=case.clock)
    assert started["outcome"] == "checkpointed", started
    case.clock.value += 5.01
    case.fresh = fresh
    case.parent = started["thread_id"]
    case.parent_digest = case.store.load_controller(case.parent)["digest"]
    case.options = dict(parent_thread_id=case.parent, workflow_database=case.path, operation_journal=case.journal,
        expected_target=case.target, expected_skill="Reviewed_SOP", permissions=case.permissions, clock=case.clock,
        approve_continuation=True, approve_execution=True, approve_transaction_probes=True)
    monkeypatch.setattr(procedure_execution, "_operation_journal", Mock(side_effect=AssertionError("Wrong journal")))
    monkeypatch.setattr(workflow, "utc_now", case.wall)
    monkeypatch.setattr(bound_executor, "_execution_context", EXECUTION_CONTEXT)
    monkeypatch.setattr(recovery_verifier, "utc_now", case.wall)
    monkeypatch.setattr(recovery_verifier, "monotonic", case.clock)
    monkeypatch.setattr(recovery_verifier, "sleep", lambda seconds: setattr(case.clock, "value", case.clock.value + seconds))
    monkeypatch.setattr(recovery_verifier, "_read_components", READ_COMPONENTS)
    monkeypatch.setattr(recovery_verifier, "_context", CONTEXT)
    monkeypatch.setattr(recovery_verifier, "_docker_client", lambda: case.client)
    monkeypatch.setattr("core.telemetry.collector_status", lambda *a, **k: {"schema_version": 2, "delivery_enabled": False,
        "heartbeat_fresh": True, "state": "observe_only", "sensing_ready": True, "graph_synced": True,
        "evidence_store": {"enabled": True, "state": "ready"}})
    case.graph.get_service_snapshot.return_value = {name: {"status": "HEALTHY", "age_seconds": 1} for name in REGISTRY.by_name}
    case.canary = Mock(return_value=application())
    monkeypatch.setattr(recovery_verifier, "_transaction", case.canary)
    by_instance = {row.payload["instance_id"]: row.payload["service_id"] for row in fresh.records if row.kind == "component"}
    old_get = case.client.containers.get.side_effect

    def container(key):
        if key != case.container.id and key in by_instance:
            item = Mock(id=key, attrs={"Config": {"Labels": {REGISTRY.ownership_label: REGISTRY.ownership_value}}})
            item.name = by_instance[key]
            return item
        return old_get(key)

    # A separate probe adapter observes recovery only after the controlled effect.
    case.client.containers.get.side_effect = container

    def observations(client, services):
        rows = case.readings(client, services)
        if case.container.restart.called:
            return {name: Observation("HEALTHY", "Ready", measured_at=case.wall().isoformat(), instance_id=row.instance_id)
                    for name, row in rows.items()}
        return rows

    monkeypatch.setattr(bound_executor, "_observe_scope", observations)
    monkeypatch.setattr("core.health.observe_many", observations)
    with materialize(fresh) as path:
        monkeypatch.setattr(settings, "audit_dir", path.parent)
        yield case


@pytest.fixture
def rehearsal(factory, monkeypatch, tmp_path, request):
    yield from _rehearsal(factory, monkeypatch, tmp_path, redis=getattr(request, "param", "payment") == "redis")


def run(case, **overrides):
    return workflow.continue_and_verify(case.origin, case.fresh, FixedProbePolicy(), case.graph,
                                         **(case.options | overrides))


def test_completed_parent_through_fresh_child_effect_and_recovery(rehearsal):
    case = rehearsal

    def at_effect(**_):
        attempt = case.journal.inspect(receipt=True)[0]
        assert attempt["stage"] == "effect_attempted"
        child = case.store.load_controller(case.parent)["claimed_child"]
        assert attempt["receipt"]["workflow_link"] == {"parent_thread_id": case.parent,
            "parent_receipt_digest": case.parent_digest, "child_thread_id": child, "child_input_digest": case.fresh.digest}
        assert attempt["identity"]["trigger_evidence_id"] == case.origin.symptom_evidence_id
        assert case.box.remove.called

    case.container.restart.side_effect = at_effect
    result = run(case)
    assert result["outcome"] == "verified_recovery_window", result["reason"]
    assert result["recovery_verified"] and not result["execution_authorized"] and not result["automatic_retry_allowed"]
    assert case.canary.call_count == 4 and 120 <= result["recovery"]["soak_observed_seconds"] <= 125
    assert set(result["recovery"]["context_checks"][-1]["graph"]) == {"checkoutservice", "paymentservice"}
    attempt = case.journal.inspect(receipt=True)[0]
    assert attempt["attempt_id"] == result["attempt_id"] and not attempt["closed"]
    assert attempt["stage"] == "verified_recovery_window"
    child = result["diagnostic_thread_id"]
    with pytest.raises(CheckpointDenied, match="controller_receipt_missing_or_inconsistent"):
        case.store.load_controller(child)
    assert run(case)["reason"] == "continuation_already_claimed"
    case.container.restart.assert_called_once_with(timeout=5)
    case.graph.update_service_observations.assert_not_called()


@pytest.mark.parametrize("condition,category", [
    ("current", None),
    ("occupied", "payment_address_in_use"),
    ("target_in_inventory", "payment_is_not_detached"),
    ("attached", "payment_is_not_detached"),
    ("wrong_network", "payment_endpoint_network_mismatch"),
    ("invalid_subnet", "payment_endpoint_address_invalid"),
    ("missing_inventory", "payment_endpoint_inventory_unavailable"),
    ("malformed_inventory", "payment_endpoint_inventory_invalid"),
    ("engine_unavailable", "payment_endpoint_inspection_failed"),
    ("expired", None),
])
def test_payment_endpoint_binding_through_controlled_handoff(rehearsal, condition, category):
    case = rehearsal
    case.graph._run.return_value[0]["skill"]["name"] = PAYMENT_RESTART
    target = case.container
    network_id = "b" * 64
    target.attrs["State"] = {"Running": True, "Paused": False}
    links = target.attrs["NetworkSettings"]["Networks"] = {"another-network": {}} if condition == "attached" else {}
    network = case.client.networks.get.return_value
    network.id, network.name = network_id, REGISTRY.network
    network.attrs = {"Driver": "bridge", "EnableIPv6": False,
        "Labels": {"com.docker.compose.network": REGISTRY.network},
        "IPAM": {"Config": [{"Subnet": "172.21.0.0/16", "Gateway": "172.21.0.1"}]},
        "Containers": {"c" * 64: {"IPv4Address": "172.21.0.3/16"}} if condition == "occupied" else {}}
    private_detail = "DOCKER_PRIVATE_RESPONSE_10.0.0.44"
    if condition == "target_in_inventory":
        network.attrs["Containers"][target.id] = {}
    if condition == "wrong_network":
        network.id = "d" * 64
    if condition == "invalid_subnet":
        network.attrs["IPAM"]["Config"][0]["Subnet"] = private_detail
    if condition == "missing_inventory":
        network.attrs.pop("Containers")
    if condition == "malformed_inventory":
        network.attrs["Containers"] = {"c" * 64: {"IPv4Address": private_detail}}
    if condition == "engine_unavailable":
        network.reload.side_effect = TimeoutError(private_detail)
    saved = PaymentEndpoint(instance_id=target.id, network_id=network_id, ipv4="172.21.0.3",
                           captured_at=case.wall() - timedelta(seconds=600 if condition == "expired" else 1))

    def at_effect(**_):
        entry, = case.journal.inspect(receipt=True)
        assert entry["stage"] == "effect_attempted"
        assert entry["receipt"]["payment_endpoint_digest"] == evidence_digest(saved.model_dump(mode="json"))
        assert "172.21.0.3" not in json.dumps(entry)
        assert case.box.remove.called

    def attach(container, *, ipv4_address, aliases):
        assert container is target and target.restart.call_count == 1
        links[network.name] = {"NetworkID": network_id, "IPAddress": ipv4_address, "Aliases": aliases}

    target.restart.side_effect = at_effect
    network.connect.side_effect = attach
    result = run(case, expected_skill=PAYMENT_RESTART, payment_endpoint=saved)
    if condition == "current":
        assert result["outcome"] == "verified_recovery_window", result
        target.restart.assert_called_once()
        network.connect.assert_called_once_with(target, aliases=["paymentservice"], ipv4_address="172.21.0.3")
        assert case.canary.call_count == 4
        assert "payment_endpoint_failure" not in result["operation"]
    else:
        assert result["reason"] == ("invalid_workflow_policy" if condition == "expired"
                                     else "payment_endpoint_preflight_failed"), result
        target.restart.assert_not_called()
        network.connect.assert_not_called()
        network.disconnect.assert_not_called()
        case.canary.assert_not_called()
        if category is None:
            assert not case.journal.inspect()
        else:
            operation = result["operation"]
            attempt, = case.journal.inspect(receipt=True)
            assert result["outcome"] == "operation_review_required"
            assert attempt["stage"] == "not_dispatched" and not attempt["closed"]
            assert attempt["receipt"]["payment_endpoint_failure"] == operation["payment_endpoint_failure"] == category
            assert operation["sandbox_cleaned"] and not operation["action_dispatched"]
            assert private_detail not in json.dumps([result, attempt])
            assert run(case, expected_skill=PAYMENT_RESTART, payment_endpoint=saved)["reason"] == "continuation_already_claimed"


@pytest.mark.parametrize("flag", ["approve_continuation", "approve_execution", "approve_transaction_probes"])
def test_approval_denial_does_not_consume_parent(rehearsal, flag):
    case = rehearsal
    result = run(case, **{flag: 1})
    assert result["outcome"] == "rejected" and case.store.load_controller(case.parent)["claimed_child"] is None
    assert not case.journal.inspect() and not case.client.mock_calls


@pytest.mark.parametrize("change,reason", [({"expected_target": "checkoutservice"}, "fresh_candidate_does_not_match_approved_target"),
    ({"expected_skill": "Other_SOP"}, "approved_procedure_not_offered")])
def test_approval_cannot_follow_model_target_or_catalog_drift(rehearsal, change, reason):
    case = rehearsal
    assert run(case, **change)["reason"] == reason
    assert case.store.load_controller(case.parent)["claimed_child"] is not None
    assert not case.journal.inspect() and not case.client.mock_calls


def test_uncertain_operation_blocks_probes_and_repeated_effect(rehearsal):
    case = rehearsal
    case.container.restart.side_effect = TimeoutError("private runtime detail")
    result = run(case)
    assert result["outcome"] == "operation_review_required" and result["operation"]["state"] == "effect_uncertain"
    assert "private runtime detail" not in str(result)
    assert not case.canary.called and not result["recovery_verified"]
    assert case.journal.inspect()[0]["stage"] == "effect_uncertain"
    with pytest.raises(JournalDenied, match="terminal_review_not_eligible"):
        case.journal.acknowledge_terminal(result["attempt_id"], expected_version=case.journal.inspect()[0]["version"], approve_review=True)
    assert run(case)["reason"] == "continuation_already_claimed"
    case.container.restart.assert_called_once()


def test_failed_checkout_keeps_barrier_and_does_not_try_another_sop(rehearsal):
    case = rehearsal
    case.canary.return_value = application(failed="checkout")
    result = run(case)
    assert not result["recovery_verified"] and result["outcome"] == "not_recovered", result
    assert not case.journal.inspect()[0]["closed"]
    case.container.restart.assert_called_once()
    case.canary.assert_called_once()


def test_replacement_after_diagnostic_lock_release_blocks_grant(rehearsal, monkeypatch):
    case = rehearsal
    observe = workflow._observe_target

    def replace(*args):
        value = observe(*args)
        from tests.test_operation_journal import identity

        replacement = type(case.journal)(case.journal.path.with_suffix(".replacement"))
        replacement.reserve(identity(environment_id="unrelated"), {}).close()
        replacement.path.replace(case.journal.path)
        return value

    monkeypatch.setattr(workflow, "_observe_target", replace)
    result = run(case)
    assert result["outcome"] == "operation_review_required"
    assert result["operation"]["journal_denial"] == "operation_journal_identity_changed"
    case.client.containers.create.assert_not_called()
    case.container.restart.assert_not_called()


def test_existing_barrier_blocks_child_and_all_selection_probes(rehearsal):
    from tests.test_operation_journal import identity

    case = rehearsal
    case.journal.reserve(identity(environment_id=REGISTRY.environment_id), {}).close()
    assert run(case)["reason"] == "deployment_review_required"
    assert case.store.load_controller(case.parent)["claimed_child"] is None and not case.client.mock_calls


def test_fresh_model_epoch_preserves_ledger_before_dispatch(rehearsal):
    class Model:
        kind = "model"
        structured_decisions = True

        def estimate_input_tokens(self, messages):
            return 1000

        def complete(self, messages, **limits):
            choice = json.loads(FixedProbePolicy().complete(messages).content)
            return DriverReply(json.dumps({"decision": choice}), {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}, "stop")

    case = rehearsal
    call = lambda **flags: workflow.continue_and_verify(case.origin, case.fresh, Model(), case.graph, **case.options, **flags)
    assert call()["reason"] == "external_transfer_not_approved"
    assert case.store.load_controller(case.parent)["claimed_child"] is None
    result = call(approve_external=True)
    assert result["outcome"] == "verified_recovery_window", result["reason"]
    child = next(row for row in case.store.inspect() if row["thread_id"] == result["diagnostic_thread_id"])
    assert child["provider_call_ledger"]["known_reported_tokens"] == 240
    assert child["usage_complete"] and child["provider_call_ledger"]["unresolved_admissions"] == 0


@pytest.mark.usefixtures("mock_harmony_tokenizer")
@pytest.mark.parametrize("rehearsal,scenario", [
    ("payment", "success"), ("payment", "rate_limited"), ("payment", "usage_unknown"), ("payment", "expired"),
    ("payment", "expired_then_refreshed"), ("redis", "expired_then_refreshed"), ("redis", "expired"),
], indirect=["rehearsal"])
def test_provider_sdk_and_checkpointed_handoff_with_no_wire_access(rehearsal, scenario):
    from langchain_openai import ChatOpenAI

    case = rehearsal
    if case.target == "redis-cart":
        case.graph._run.return_value[0]["skill"]["name"] = "Redis_Restart_SOP"
        case.options["expected_skill"] = "Redis_Restart_SOP"
    dispatched = []

    def handle(request):
        # The network is fully substituted. The real client still builds the
        # strict request, maps returned usage and applies its no-retry policy.
        body = json.loads(request.content)
        assert request.url.host == "api.groq.com"
        assert body["response_format"]["json_schema"]["strict"] is True
        child = next(row for row in case.store.inspect() if row["thread_id"] != case.parent)
        ledger = child["provider_call_ledger"]
        assert ledger["admissions"] == len(dispatched) + 1
        assert ledger["unresolved_admissions"] == 1
        assert not case.client.mock_calls and not case.journal.inspect()
        dispatched.append(request)
        if scenario == "rate_limited":
            return httpx.Response(429, headers={"retry-after": "60"}, json={"error": {
                "code": "rate_limit_exceeded", "message": "PRIVATE-VENDOR-TEXT"}})
        decision = json.loads(FixedProbePolicy().complete(body["messages"]).content)
        if scenario == "expired" and decision["action"] == "propose":
            case.clock.value += 31
        response = {"id": "offline", "object": "chat.completion", "created": 0, "model": "openai/gpt-oss-120b",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant",
                "content": json.dumps({"decision": decision})}}]}
        if scenario != "usage_unknown":
            response["usage"] = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        return httpx.Response(200, json=response)

    with httpx.Client(transport=httpx.MockTransport(handle), trust_env=False) as http:
        model = ChatOpenAI(model="openai/gpt-oss-120b", api_key="synthetic-test", max_retries=0,
            base_url="https://api.groq.com/openai/v1", http_client=http, cache=False)
        sleeps = []

        def wait(seconds):
            assert scenario == "expired_then_refreshed"
            sleeps.append(seconds)
            case.clock.value += seconds

        rate = RollingTokenAdmission(tokens=8000, minimum_interval=61 if scenario == "expired_then_refreshed" else 0,
                                     clock=case.clock, sleep=wait)
        driver = GroqShadowDriver(model, structured=True, rate_limiter=rate)
        refresh = Mock(side_effect=lambda floor: refresh_capture(case, floor))
        result = workflow.continue_and_verify(case.origin, case.fresh, driver, case.graph, **case.options, approve_external=True,
            refresh_evidence=refresh if scenario in {"expired_then_refreshed", "rate_limited", "usage_unknown"} else None)

    child = next((row for row in case.store.inspect(include_state=True) if row["thread_id"] != case.parent), None)
    assert child is not None, result["reason"]
    ledger = child["provider_call_ledger"]
    assert ledger["unresolved_admissions"] == 0
    if scenario in {"success", "expired_then_refreshed"}:
        assert result["outcome"] == "verified_recovery_window", result["reason"]
        assert len(dispatched) == ledger["admissions"] == 2
        assert child["usage_complete"] and ledger["known_reported_tokens"] == 240
        case.container.restart.assert_called_once()
        assert case.canary.call_count == 4
        if scenario == "expired_then_refreshed":
            assert sleeps == pytest.approx([61])
            refresh.assert_called_once()
            recheck = result["evidence_recheck"]
            receipt = case.journal.inspect(receipt=True)[0]["receipt"]
            assert recheck["outcome"] == "consistent"
            assert receipt["workflow_link"]["child_input_digest"] == case.fresh.digest
            assert receipt["workflow_link"]["recheck"]["input_digest"] == recheck["input_digest"]
            assert receipt["workflow_link"]["recheck"]["report_digest"] == evidence_digest(recheck["report"])
            if case.target == "redis-cart":
                assert result["recovery"]["scope"] == ["cartservice", "redis-cart"]
                assert result["recovery"]["skill_name"] == "Redis_Restart_SOP"
    else:
        refresh.assert_not_called()
        assert result["outcome"] == "rejected" and not result["recovery_verified"]
        assert not case.journal.inspect() and not case.client.mock_calls and not case.canary.called
        assert run(case)["reason"] == "continuation_already_claimed"
        if scenario == "expired":
            assert len(dispatched) == 2 and child["usage_complete"]
            assert ledger["known_reported_tokens"] == 240
            assert child["saved_state"]["result"]["proposal"]["service_id"] == case.target
        else:
            assert len(dispatched) == ledger["admissions"] == ledger["unknown_usage_calls"] == 1
            assert not child["usage_complete"] and ledger["calls"][0]["usage"] is None
            assert child["saved_state"]["reason"] == ("provider_rate_limited" if scenario == "rate_limited" else "usage_unknown")
    assert "PRIVATE-VENDOR-TEXT" not in json.dumps(child)


def refresh_capture(case, floor, *, change=None):
    case.clock.value += 5
    cutoff = case.wall()
    item = inputs(index=2, offset=(cutoff - case.origin.as_of).total_seconds(), previous=case.fresh,
                  statuses={case.target: case.condition}, measurements=case.measurements, failed_step=case.failed_step)
    data = item.model_dump(mode="json")
    data["source_kind"] = "retained-observation"
    export = case.graph.get_dependency_topology.return_value
    data["topology"] = declared_topology(export, captured_at=cutoff).model_dump(mode="json")
    new = [row for row in data["records"] if row["payload"]["evidence_id"] not in
           {v.payload["evidence_id"] for v in case.fresh.records}]
    if change == "old_checkout":
        next(v for v in new if v["kind"] == "symptom")["payload"]["started_at"] = floor.isoformat().replace("+00:00", "Z")
    elif change == "old_topology":
        data["topology"]["captured_at"] = floor.isoformat()
    elif change in {"changed_state", "unknown", "replaced", "old_component", "missing_component"}:
        row = next(v for v in new if v["payload"]["service_id"] == "paymentservice")
        if change == "changed_state":
            row["payload"].update(status="HEALTHY", detail="Built-in health probe: HEALTHY")
        elif change == "unknown":
            row["payload"].update(status="UNKNOWN", quality="unknown", detail="Built-in health probe: UNKNOWN")
        elif change == "replaced":
            row["payload"]["instance_id"] = "f" * 64
        elif change == "old_component":
            row["payload"]["measured_at"] = floor.isoformat().replace("+00:00", "Z")
        else:
            data["records"].remove(row)
    result = FrozenInputs.model_validate(data)
    with materialize(result) as path:
        # Make only this newer captured transaction visible to the executor's
        # independent live-context query in the offline test.
        (settings.audit_dir / "evidence.sqlite").write_bytes(path.read_bytes())
    if change == "capture_io_lag":
        case.clock.value += 1.2
    if change == "expired_capture":
        case.clock.value += 31
    if change == "callback_timeout":
        case.clock.value += 76
    return result


@pytest.mark.parametrize("change,reason", [
    ("old_checkout", "post_diagnosis_topology_and_checkout_required"),
    ("old_topology", "post_diagnosis_topology_and_checkout_required"),
    ("old_component", "post_diagnosis_component_observations_required"),
    ("changed_state", "scope_state_changed"),
    ("unknown", "incomplete_or_uncertain_scope"),
    ("replaced", "runtime_instance_changed"),
    ("missing_component", "new_component_observations_required"),
    ("expired_capture", "post_diagnosis_capture_stale_or_late"),
    ("callback_timeout", "post_diagnosis_capture_stale_or_late"),
    ("duplicate", "post_diagnosis_capture_stale_or_late"),
    ("unavailable", "post_diagnosis_capture_unavailable"),
])
def test_failed_post_diagnosis_capture_never_falls_back_to_child_evidence(rehearsal, change, reason):
    case = rehearsal

    def capture(floor):
        if change == "duplicate":
            return case.fresh
        if change == "unavailable":
            raise OSError("PRIVATE capture detail")
        return refresh_capture(case, floor, change=change)

    refresh = Mock(side_effect=capture)
    result = run(case, refresh_evidence=refresh)
    assert result["reason"] == reason and result["outcome"] == "rejected"
    refresh.assert_called_once()
    assert not case.journal.inspect() and not case.client.mock_calls and not case.canary.called
    assert run(case, refresh_evidence=refresh)["reason"] == "continuation_already_claimed"
    refresh.assert_called_once()


def test_refreshed_evidence_cannot_extend_the_thirty_second_effect_limit(rehearsal, monkeypatch):
    case = rehearsal
    observe = workflow._observe_target

    def expired(*args):
        case.clock.value += 28
        return observe(*args)

    monkeypatch.setattr(workflow, "_observe_target", expired)
    result = run(case, refresh_evidence=lambda floor: refresh_capture(case, floor, change="capture_io_lag"))
    assert result["evidence_recheck"]["outcome"] == "consistent" and result["outcome"] == "rejected"
    assert not case.journal.inspect() and not case.container.restart.called and not case.canary.called


def test_recheck_accepts_a_current_capture_cutoff_recorded_before_disk_write_returns(rehearsal):
    case = rehearsal
    result = run(case, refresh_evidence=lambda floor: refresh_capture(case, floor, change="capture_io_lag"))
    assert result["outcome"] == "verified_recovery_window", result["reason"]
    case.container.restart.assert_called_once()


CRASH = """
import os, sys
from pathlib import Path
from pytest import MonkeyPatch
from tests.test_controlled_workflow import _rehearsal, factory, run
root, phase = Path(sys.argv[1]), sys.argv[2]
mp = MonkeyPatch()
fixture = _rehearsal(factory.__wrapped__(mp, root), mp, root)
case = next(fixture)
if phase == 'effect':
    case.container.restart.side_effect = lambda **kwargs: os._exit(61)
else:
    case.canary.side_effect = lambda *args: os._exit(61)
run(case)
"""


@pytest.mark.parametrize("phase,stage", [("effect", "effect_attempted"), ("verification", "verifying")])
def test_abrupt_exit_keeps_durable_claim_and_barrier_for_review(tmp_path, phase, stage):
    child = subprocess.run([sys.executable, "-c", CRASH, str(tmp_path), phase], capture_output=True, timeout=20)
    assert child.returncode == 61, child.stderr.decode()
    journal = OperationJournal(tmp_path / "operations.sqlite")
    attempt = journal.inspect(receipt=True)[0]
    assert attempt["stage"] == stage and not attempt["closed"]
    link = attempt["receipt"]["workflow_link"]
    threads = {row["thread_id"]: row for row in DiagnosticCheckpoints(tmp_path / "workflow.sqlite").inspect()}
    assert threads[link["child_thread_id"]]["state"] == "completed_history"
    assert threads[link["parent_thread_id"]]["continuation_record"]["claimed_child"] == link["child_thread_id"]
    with pytest.raises(JournalDenied, match="deployment_review_required"):
        with journal.diagnostic_guard(REGISTRY.environment_id, attempt["identity"]["incident_id"],
                                      original_trigger=attempt["identity"]["trigger_evidence_id"]):
            pytest.fail("Outstanding operation admitted another diagnostic run")


def test_cli_runs_handoff_and_writes_exclusive_private_receipt(rehearsal, tmp_path, monkeypatch, capsys):
    case = rehearsal
    origin, fresh, output = (tmp_path / name for name in ("origin.json", "fresh.json", "result.json"))
    save_inputs(origin, case.origin)
    save_inputs(fresh, case.fresh)
    monkeypatch.setattr(workflow.continue_and_verify, "__kwdefaults__",
                         {**workflow.continue_and_verify.__kwdefaults__, "clock": case.clock})
    monkeypatch.setattr(procedure_execution, "_operation_journal", lambda: case.journal)
    graph_factory = Mock(return_value=case.graph)
    monkeypatch.setattr("graph.graph_client.GraphClient", graph_factory)
    args = ["--origin", str(origin), "--fresh", str(fresh), "--output", str(output),
            "--parent-thread", case.parent, "--workflow-database", str(case.path), "--target", "paymentservice",
            "--skill", "Reviewed_SOP", "--permit", "disruption"]
    with pytest.raises(SystemExit, match="2"):
        main(args)
    graph_factory.assert_not_called()
    approvals = ["--approve-continuation", "--approve-execution", "--approve-transaction-probes"]
    assert main(args + approvals) == 0
    receipt = json.loads(output.read_text())
    assert receipt["real_model_calls"] == 0 and receipt["recovery_verified"]
    assert output.stat().st_mode & 0o777 == 0o600
    assert json.loads(capsys.readouterr().out)["attempt_id"] == receipt["attempt_id"]
    with pytest.raises(SystemExit, match="2"):
        main(args + approvals)
    case.container.restart.assert_called_once()
