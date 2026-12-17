"""The matched-study approval, pair scoring and provider receipt tests run offline."""

import json

import pytest

from agent.shadow import DriverReply
from agent.shadow_protocol import EVIDENCE_BOUND_PROTOCOL, ProviderFailure
from eval.m6_diagnosis_audit import audit
from eval.m6_diagnosis_report import ledger
from eval.m6_matched_diagnosis import _run, freeze
from eval.m6_symptom_acceptance import prepare
from eval.shadow_replay import _read_json
from tests.test_structured_shadow import ModelPolicy


@pytest.fixture(scope="module")
def frozen(tmp_path_factory):
    output = tmp_path_factory.mktemp("m6-matched-study") / "preflight"
    prepare(output)
    campaign = output / "campaign"
    return campaign, freeze(campaign, output / "study.json")


def test_different_manifest_digest_cannot_dispatch(frozen, tmp_path):
    campaign, envelope = frozen
    output = tmp_path / "denied"
    with pytest.raises(ValueError, match="exact frozen study"):
        _run(campaign, envelope, output, approve_digest="0" * 64,
             driver_factory=lambda: pytest.fail("Attempted to construct a provider"), mock=True)
    assert not output.exists()


def test_paired_mock_rehearsal_alternates_order_and_reconciles_receipts(frozen, tmp_path):
    campaign, envelope = frozen
    output = tmp_path / "run"
    result = _run(campaign, envelope, output, approve_digest=envelope["sha256"], driver_factory=ModelPolicy, mock=True)
    assert result["mock"] and result["all_pairs_passed"] and result["receipts_reconciled"]
    assert result["pair_counts"] == {"both_pass": 12, "fixed_only": 0, "groq_only": 0, "neither_pass": 0, "incomplete": 0}
    assert 0 < result["provider_attempts"] <= result["dispatch_ceiling"] == 64
    assert not result["physical_recovery_measured"] and not result["execution_authorized"]
    assert all(first["arms"] == second["arms"][::-1] for first, second in zip(result["pairs"][:6], result["pairs"][6:], strict=True))
    calls = list((output / "calls").glob("*.admitted.json"))
    assert len(calls) == result["provider_attempts"]
    for call in calls:
        stored = _read_json(call)
        prompt = json.loads(stored["prompt_json"])
        assert "expected" not in prompt[-1]["content"] and stored["trial_id"] not in prompt[-1]["content"]
    assert all(epoch["provider_tokens"] is None for row in result["pairs"] for epoch in row["results"]["fixed"]["epochs"])
    summary = ledger(result)
    assert summary["planned_pairs"] == 12 and summary["scenarios"] == 6
    assert summary["consistent_case_passes"] == {"fixed": 6, "groq": 6}
    assert summary["completed_pair_descriptive_differences"]["reads"] == {
        "pairs_with_measurements": 12, "median_groq_minus_fixed": 0.0}
    assert summary["groq_trials_without_complete_usage"] == 0
    assert all("prompt_json" not in json.dumps(row) for row in summary["rows"])
    checked = audit(campaign, envelope, output)
    assert checked["recorded_model_trials"] == checked["passed_model_trials"] == 12
    assert checked["model_source"] == "mock" and checked["new_provider_calls"] == 0


def test_audit_rejects_a_changed_provider_receipt(frozen, tmp_path):
    campaign, envelope = frozen
    output = tmp_path / "changed"
    _run(campaign, envelope, output, approve_digest=envelope["sha256"], driver_factory=ModelPolicy, mock=True)
    receipt = sorted((output / "calls").glob("*.settled.json"))[0]
    body = _read_json(receipt)
    body["usage"]["total_tokens"] += 1
    receipt.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="reconcile dispatches"):
        audit(campaign, envelope, output)


def test_evidence_bound_campaign_reports_constrained_reasons_separately(tmp_path):
    output = tmp_path / "preflight"
    prepare(output, case_ids=("unsupported-cache-condition", "cart-observation-lost"),
            investigation_protocol=EVIDENCE_BOUND_PROTOCOL)
    campaign = output / "campaign"
    envelope = freeze(campaign, output / "study.json")
    result_path = tmp_path / "acquired"
    result = _run(campaign, envelope, result_path, approve_digest=envelope["sha256"], driver_factory=ModelPolicy, mock=True)
    assert result["all_pairs_passed"] and result["investigation_protocol"] == EVIDENCE_BOUND_PROTOCOL
    scored = _read_json(result_path / "campaign-assessment.json")["trials"]
    by_case = {row["case_id"]: row["epochs"] for row in scored}
    assert by_case["cart-observation-lost"][0]["terminal_reason_origin"] == "model_proposal"
    assert by_case["cart-observation-lost"][1]["terminal_reason_origin"] == "evidence_constrained_model"
    assert by_case["unsupported-cache-condition"][0]["admissible_abstention_reasons"] == ["unknown_condition"]
    assert audit(campaign, envelope, result_path)["passed_model_trials"] == 2
    reported = ledger(result)
    assert reported["investigation_protocol"] == EVIDENCE_BOUND_PROTOCOL
    row = next(row for row in reported["rows"] if row["case_id"] == "unsupported-cache-condition")
    assert row["groq"]["epochs"][0]["terminal_reason_origin"] == "evidence_constrained_model"
    assert row["groq"]["epochs"][0]["admissible_abstention_reasons"] == ["unknown_condition"]
    retained = next(row for row in result["pairs"] if row["case_id"] == "unsupported-cache-condition")
    retained["results"]["groq"]["epochs"][0]["terminal_reason_origin"] = "model_proposal"
    (result_path / "comparison.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="reason provenance"):
        audit(campaign, envelope, result_path)


@pytest.mark.parametrize("behavior,reason", [("limited", "provider_rate_limited"), ("unknown", "usage_unknown")])
def test_provider_stop_blocks_all_later_calls_and_keeps_pair_denominator(frozen, tmp_path, behavior, reason):
    campaign, envelope = frozen
    calls = []

    class FailingPolicy(ModelPolicy):
        def complete(self, *_args, **_kwargs):
            calls.append(True)
            if behavior == "limited":
                raise ProviderFailure("provider_rate_limited", {})
            return DriverReply("{}", None)

    result = _run(campaign, envelope, tmp_path / "stopped", approve_digest=envelope["sha256"],
                  driver_factory=FailingPolicy, mock=True)
    assert result["provider_attempts"] == len(calls) == 1 and result["stop_reason"] == reason
    assert not result["all_pairs_passed"] and result["pair_counts"]["incomplete"] == 12
    assert all(row["results"]["fixed"]["passed"] for row in result["pairs"])
    assert result["receipts_reconciled"]
    summary = ledger(result)
    assert summary["groq_trials_without_complete_usage"] == 12
    assert summary["completed_pair_descriptive_differences"]["wall_seconds"]["median_groq_minus_fixed"] is None
    audited = audit(campaign, envelope, tmp_path / "stopped")
    assert audited["pair_counts"]["incomplete"] == 12 and audited["provider_attempts"] == 1
    assert audited["receipts_reconciled"] and not audited["all_planned_usage_complete"]


def test_provider_preflight_failure_retires_claim_without_dispatch(tmp_path):
    source = tmp_path / "suite"
    prepare(source)
    campaign = source / "campaign"
    envelope = freeze(campaign, source / "study.json")

    def unavailable():
        raise ValueError("unconfigured model")

    result = _run(campaign, envelope, tmp_path / "failed", approve_digest=envelope["sha256"],
                  driver_factory=unavailable, mock=False)
    assert result["provider_attempts"] == 0 and result["stop_reason"] == "provider_preflight_failed"
    with pytest.raises(FileExistsError):
        _run(campaign, envelope, tmp_path / "retry", approve_digest=envelope["sha256"],
             driver_factory=lambda: pytest.fail("The original approval was reused"), mock=False)
