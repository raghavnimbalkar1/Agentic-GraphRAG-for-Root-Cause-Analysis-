"""Read-only operator view of the default controlled operation journal."""

from pathlib import Path
import re

import streamlit as st

from core.config import settings
from core.operation_journal import JournalDenied, OperationJournal
from core.payment_endpoint import PaymentEndpointFailure
from core.registry import DEFAULT_DEPLOYMENT


STAGES = {
    "preparing": "Preparing",
    "not_dispatched": "Not dispatched",
    "effect_attempted": "Effect unconfirmed",
    "effect_uncertain": "Effect uncertain",
    "operation_confirmed": "Operation confirmed",
    "verifying": "Verifying recovery",
    "verified_recovery_window": "Recovery window verified",
    "verified_mitigation": "Temporary mitigation verified",
    "not_recovered": "Not recovered",
    "recurrence_observed": "Recurrence observed",
    "verification_inconclusive": "Verification inconclusive",
    "reconciling": "Reconciling",
    "reconciled_observed_healthy": "Current state observed healthy",
    "reconciliation_inconclusive": "Reconciliation inconclusive",
    "cleanup_inspecting": "Inspecting request sandbox",
    "cleanup_removal_admitted": "Sandbox removal unconfirmed",
    "cleanup_finished": "Sandbox review finished",
    "operator_closed": "Operator review closed",
}
REFUSALS = {
    PaymentEndpointFailure.OWNER_MISMATCH: "Payment instance or ownership changed",
    PaymentEndpointFailure.NETWORK_MISMATCH: "Original Compose bridge changed",
    PaymentEndpointFailure.ADDRESS_INVALID: "Original address failed subnet validation",
    PaymentEndpointFailure.NOT_DETACHED: "Payment endpoint is still attached",
    PaymentEndpointFailure.INVENTORY_UNAVAILABLE: "Bridge inventory unavailable",
    PaymentEndpointFailure.INVENTORY_INVALID: "Bridge inventory invalid",
    PaymentEndpointFailure.ADDRESS_IN_USE: "Original payment address is occupied",
    PaymentEndpointFailure.INSPECTION_FAILED: "Docker endpoint inspection failed",
}


def _project(attempt):
    identity = attempt["identity"]
    receipt = attempt.get("receipt")
    refusal = receipt.get("payment_endpoint_failure") if isinstance(receipt, dict) else None
    identifier = attempt["attempt_id"]
    if not re.fullmatch(r"ATT-[a-f0-9]{32}", identifier):
        raise ValueError("Invalid attempt identity")
    return {
        "Attempt": identifier,
        "Service": identity["target"],
        "Procedure": identity["skill_name"],
        "Stage": STAGES[attempt["stage"]],
        "Review": "Closed" if attempt["closed"] else "Barrier retained",
        "Payment preflight": REFUSALS.get(refusal, "Not recorded") if isinstance(refusal, str) else "Not recorded",
    }


@st.fragment(run_every=5)
def render(directory: Path | None = None) -> None:
    journal = OperationJournal((directory or settings.audit_dir) / "controlled_operations.sqlite")
    try:
        pending_worker = journal.pending_worker(DEFAULT_DEPLOYMENT.environment_id)
        attempts = journal.inspect(limit=20, receipt=True)
        rows = [_project(row) for row in attempts
                if row["identity"]["environment_id"] == DEFAULT_DEPLOYMENT.environment_id]
    except JournalDenied as error:
        if str(error) == "journal_missing_or_symlink" and not journal.path.exists() and not journal.path.is_symlink():
            st.info("No controlled operation journal.")
        else:
            st.warning("Controlled operation journal unavailable. Review state unknown.")
        return
    except (KeyError, TypeError, ValueError):
        st.warning("Controlled operation journal unavailable. Review state unknown.")
        return
    if pending_worker is not None:
        st.warning("Alert worker running or awaiting review.")
    if not rows:
        st.info("No retained controlled attempts for this deployment.")
        return
    if any(row["Review"] == "Barrier retained" for row in rows):
        st.warning("Operation review pending.")
    st.dataframe(rows, hide_index=True, width="stretch",
                 column_order=["Stage", "Service", "Procedure", "Review", "Payment preflight", "Attempt"])
