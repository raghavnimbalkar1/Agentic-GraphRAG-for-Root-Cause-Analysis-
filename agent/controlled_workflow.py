"""Operator-owned checkpoint-to-recovery handoff. Never restores a saved grant."""

from contextlib import closing
import re
import time

from agent.diagnostic_continuation import _continue_diagnosis
from agent.procedure_execution import ExecutionDenied, WorkflowHandoff, WorkflowLink, WorkflowRecheck, evidence_digest, utc_now
from core.diagnostics import FRESHNESS_SECONDS
from core.payment_endpoint import PAYMENT, PAYMENT_RESTART, PaymentEndpoint
from core.procedure_contracts import PreflightPermissions, RuntimeIdentity
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from core.schemas import ObservationRecord
from eval.shadow_replay import FrozenInputs

REFRESH_TIMEOUT_SECONDS = 75


def _observe_target(target, expected_instance):
    from agent.tools.bound_executor import _docker_client, _observe_scope

    with closing(_docker_client()) as client:
        container = client.containers.get(expected_instance)
        container.reload()
        if (container.id != expected_instance or container.name != REGISTRY.by_name[target].container_name
                or (container.attrs.get("Config", {}).get("Labels") or {}).get(REGISTRY.ownership_label)
                   != REGISTRY.ownership_value):
            raise ExecutionDenied("target_identity_or_ownership_changed")
        reading = _observe_scope(client, [target])[target]
        container.reload()
        observed = utc_now()
        observation = ObservationRecord(schema_version=2, service_id=target, instance_id=reading.instance_id,
            measured_at=reading.measured_at, collected_at=observed, status=reading.status,
            detail=f"Built-in health probe: {reading.status}", measurements=reading.measurements,
            quality="unknown" if reading.status == "UNKNOWN" else "observed", environment_id=REGISTRY.environment_id,
            registry_revision=REGISTRY.revision, registry_digest=REGISTRY.digest)
        runtime = RuntimeIdentity(service_id=target, container_name=container.name, instance_id=container.id,
            ownership_label=REGISTRY.ownership_label, ownership_value=(container.attrs["Config"]["Labels"] or {}).get(
                REGISTRY.ownership_label), captured_at=observed, cpu_quota=container.attrs["HostConfig"].get("CpuQuota", 0))
    return observation, runtime


def _require_observe_only():
    from core.config import settings
    from core.telemetry import collector_status
    from eval.shadow_capture import _require_observe_only as check

    status = collector_status(settings.audit_dir)
    check(status)
    if status.get("sensing_ready") is not True or status.get("graph_synced") is not True:
        raise ExecutionDenied("collector_not_sensing_and_synced")


def continue_and_verify(origin, fresh, driver, graph, *, parent_thread_id, workflow_database, operation_journal,
                        expected_target, expected_skill, permissions, approve_continuation=False,
                        approve_execution=False, approve_transaction_probes=False, approve_external=False,
                        approve_trace_transfer=False, recovery_limits=None, refresh_evidence=None, payment_endpoint=None,
                        clock=time.monotonic):
    """One fresh epoch, exact operator-named graph choice, one effect and one verification window.

    The graph and driver are trusted local adapters. The operation journal is the
    source of truth after a crash or an uncertain acknowledgement. No auto-closure.
    If supplied, the trusted refresh callback receives the UTC completion floor
    and may provide one new retained capture. It never receives model authority.
    An optional pre-fault payment endpoint is local operator context, not evidence.
    """
    from agent.tools.bound_executor import execute_bound_procedure
    from agent.tools.recovery_verifier import RecoveryLimits, verify_bound_recovery

    outcome = {"outcome": "rejected", "reason": None, "diagnostic_thread_id": None, "attempt_id": None,
               "recovery_verified": False, "execution_authorized": False, "automatic_retry_allowed": False,
               "automatic_continuation_allowed": False, "evidence_recheck": None}
    if not all(flag is True for flag in (approve_continuation, approve_execution, approve_transaction_probes)):
        return {**outcome, "reason": "explicit_continuation_execution_and_verification_approvals_required"}
    if (not isinstance(expected_target, str) or expected_target not in REGISTRY.by_name
            or not isinstance(expected_skill, str) or re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,95}", expected_skill) is None
            or type(permissions) is not PreflightPermissions
            or recovery_limits is not None and type(recovery_limits) is not RecoveryLimits
            or refresh_evidence is not None and not callable(refresh_evidence)):
        return {**outcome, "reason": "exact_target_skill_and_typed_policy_required"}
    if any(getattr(inputs, "source_kind", None) != "retained-observation"
           or getattr(getattr(inputs, "topology", None), "source", None) != "neo4j-export" for inputs in (origin, fresh)):
        return {**outcome, "reason": "retained_observations_and_declared_graph_required"}
    try:
        permissions = PreflightPermissions.model_validate(permissions.model_dump())
        limits = RecoveryLimits.model_validate(recovery_limits.model_dump()) if recovery_limits is not None else RecoveryLimits()
        if payment_endpoint is not None:
            if type(payment_endpoint) is not PaymentEndpoint or (expected_target, expected_skill) != (PAYMENT, PAYMENT_RESTART):
                raise ValueError("Payment endpoint binding is specific to the reviewed restart")
            payment_endpoint = PaymentEndpoint.model_validate(payment_endpoint.model_dump())
            if not payment_endpoint.is_current(utc_now()):
                raise ValueError("Payment endpoint snapshot expired")
    except ValueError:
        return {**outcome, "reason": "invalid_workflow_policy"}

    def handoff(controller, diagnosis, parent_digest, child_input_digest, location):
        outcome["diagnostic_thread_id"] = diagnosis["thread_id"]
        snapshot = controller.snapshot()
        exchange = snapshot["epochs"][-1]
        latest = snapshot["candidates"][-1] if snapshot["candidates"] else None
        candidate = snapshot["current_candidate"] if refresh_evidence is None else latest
        if refresh_evidence is not None and (latest is None or latest["epoch"] != exchange["epoch"]
                or exchange["report"]["candidate_screened"] is not True or exchange["report"]["usage_complete"] is not True
                or controller.budget.blocked_reason()):
            return {**outcome, "reason": "completed_supported_child_required_for_recheck"}
        if candidate is None or candidate["proposal"]["service_id"] != expected_target:
            return {**outcome, "reason": "fresh_candidate_does_not_match_approved_target"}
        grant = None
        try:
            recheck = None
            if refresh_evidence is not None:
                _require_observe_only()
                floor, begin = utc_now(), clock()
                try:
                    inputs = refresh_evidence(floor)
                    if type(inputs) is not FrozenInputs:
                        raise ValueError("Frozen capture required")
                    inputs = FrozenInputs.model_validate(inputs.model_dump(mode="json"))
                    now = utc_now()
                    elapsed = clock() - begin
                    if (not 0 <= elapsed < REFRESH_TIMEOUT_SECONDS or abs((now - floor).total_seconds() - elapsed) > 2
                            or inputs.as_of <= floor or not 0 <= (now - inputs.as_of).total_seconds() < FRESHNESS_SECONDS):
                        raise ExecutionDenied("post_diagnosis_capture_stale_or_late")
                except ExecutionDenied:
                    raise
                except Exception:
                    raise ExecutionDenied("post_diagnosis_capture_unavailable") from None
                receipt = controller.recheck_candidate(inputs, candidate_revision=candidate["revision"], observed_after=floor,
                                                       checked_at=now)
                outcome["evidence_recheck"] = receipt
                if receipt["outcome"] != "consistent":
                    return {**outcome, "reason": receipt["reason"]}
                recheck = WorkflowRecheck(candidate_revision=candidate["revision"], input_digest=inputs.digest,
                    observed_after=floor, report_digest=evidence_digest(receipt["report"]))
            link = WorkflowLink(parent_thread_id=parent_thread_id, parent_receipt_digest=parent_digest,
                child_thread_id=diagnosis["thread_id"], child_input_digest=child_input_digest, recheck=recheck)
            binding = WorkflowHandoff(operation_journal, (location["device"], location["inode"]), link, payment_endpoint)
            offer = controller.prepare_procedures(graph, candidate_revision=candidate["revision"], permissions=permissions,
                                                   now=utc_now())
            if offer["outcome"] != "offered":
                return {**outcome, "reason": offer["reason"]}
            choices = [item["plan"] for item in offer["offer"]["choices"]
                       if (item["plan"]["target"], item["plan"]["skill_name"]) == (expected_target, expected_skill)]
            if len(choices) != 1:
                return {**outcome, "reason": "approved_procedure_not_offered"}
            if payment_endpoint is not None and choices[0]["instance_id"] != payment_endpoint.instance_id:
                return {**outcome, "reason": "payment_endpoint_instance_changed"}
            _require_observe_only()
            observation, runtime = _observe_target(expected_target, choices[0]["instance_id"])
            decision = {"action": "select", "offer_digest": offer["selection_context"]["offer_digest"],
                        "skill_name": expected_skill}
            selection = controller.select_procedure(decision, graph=graph, observation=observation, runtime=runtime,
                permissions=permissions, now=utc_now())
            if selection["outcome"] != "eligible":
                return {**outcome, "reason": selection["reason"]}
            grant = controller.authorize_execution(0, graph, approve_execution=True, permissions=permissions, _handoff=binding)
            execution = execute_bound_procedure(grant, graph)
            outcome.update(attempt_id=execution.get("durable_attempt_id"), operation=execution)
            if execution["state"] != "operation_confirmed" or execution.get("journal_persistence") != "confirmed":
                return {**outcome, "outcome": "operation_review_required", "reason": execution["reason"]}
            recovery = verify_bound_recovery(grant, graph, approve_transaction_probes=True, limits=limits)
            verified = recovery["outcome"] in {"verified_recovery_window", "verified_mitigation"}
            return {**outcome, "outcome": recovery["outcome"], "reason": recovery["reason"], "recovery": recovery,
                    "recovery_verified": verified}
        except ExecutionDenied as error:
            outcome["reason"] = str(error)
        except Exception:
            outcome["reason"] = "workflow_handoff_unavailable"
        if grant is not None:
            execution = grant.snapshot()
            outcome.update(outcome="operation_review_required", attempt_id=execution.get("durable_attempt_id"), operation=execution)
        return outcome

    return {**outcome, **_continue_diagnosis(origin, fresh, driver, parent_thread_id=parent_thread_id,
        workflow_database=workflow_database, operation_journal=operation_journal, approve_continuation=True,
        approve_external=approve_external, approve_trace_transfer=approve_trace_transfer, clock=clock, handoff=handoff)}
