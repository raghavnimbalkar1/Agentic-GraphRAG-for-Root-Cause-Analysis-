"""Explicit fixed-policy continuation, one approved SOP, and bounded recovery verification."""

import argparse
from contextlib import closing
import json
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", type=Path, required=True)
    parser.add_argument("--fresh", type=Path, required=True)
    parser.add_argument("--parent-thread", required=True)
    parser.add_argument("--workflow-database", type=Path, default=Path("audit/diagnostic_workflows.sqlite"))
    parser.add_argument("--target", required=True)
    parser.add_argument("--skill", required=True)
    parser.add_argument("--permit", required=True, choices=("disruption", "resource_change", "runtime_configuration", "fixed_cleanup"))
    parser.add_argument("--approve-continuation", action="store_true")
    parser.add_argument("--approve-execution", action="store_true")
    parser.add_argument("--approve-transaction-probes", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not (args.approve_continuation and args.approve_execution and args.approve_transaction_probes):
        parser.error("All three operator approvals are required")
    if args.output.exists() or args.output.is_symlink():
        parser.error("Use a new private output file")

    from agent.controlled_workflow import continue_and_verify
    from agent.procedure_execution import _operation_journal
    from core.procedure_contracts import PreflightPermissions
    from eval.baselines.investigation import FixedProbePolicy
    from eval.shadow_replay import _write_new, load_inputs
    from graph.graph_client import GraphClient

    try:
        origin, fresh = load_inputs(args.origin), load_inputs(args.fresh)
        _write_new(args.output.with_name(args.output.name + ".started.json"), {
            "kind": "controlled-workflow-started", "parent_thread_id": args.parent_thread, "real_model_calls": 0,
            "automatic_retry_allowed": False})
    except (OSError, ValueError):
        print(json.dumps({"outcome": "rejected", "reason": "input_or_output_unavailable"}))
        return 1
    result = None
    try:
        with closing(GraphClient()) as graph:
            result = continue_and_verify(origin, fresh, FixedProbePolicy(), graph, parent_thread_id=args.parent_thread,
                workflow_database=args.workflow_database, operation_journal=_operation_journal(), expected_target=args.target,
                expected_skill=args.skill, permissions=PreflightPermissions(**{args.permit: True}),
                approve_continuation=True, approve_execution=True, approve_transaction_probes=True)
    except KeyboardInterrupt:
        result = {"outcome": "interrupted", "reason": "inspect_durable_history_before_review"}
    except Exception:
        result = {**(result or {}), "outcome": "review_required", "reason": "workflow_or_graph_close_unconfirmed",
                  "recovery_verified": False}
    try:
        _write_new(args.output, {**result, "real_model_calls": 0, "automatic_retry_allowed": False})
    except OSError:
        result.update(outcome="review_required", reason="private_result_write_unconfirmed")
    print(json.dumps({key: result.get(key) for key in ("outcome", "reason", "diagnostic_thread_id", "attempt_id")}))
    return 0 if result["outcome"] in {"verified_recovery_window", "verified_mitigation"} else 130 if result["outcome"] == "interrupted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
