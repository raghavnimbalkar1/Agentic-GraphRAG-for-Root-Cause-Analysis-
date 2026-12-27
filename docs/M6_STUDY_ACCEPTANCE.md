# M6 Study Acceptance

M6 closes when the planned evidence and figures are reproducible, not when
the model beats a baseline. Preserve valid negative findings, invalid setups,
provider stops and unrun slots. Do not promote a pilot to a main-study result.

| Gate | Evidence now | Closure evidence still needed |
| --- | --- | --- |
| `representation` | [Equal-knowledge retrieval pilots](M6_REPRESENTATION_PILOT.md): parity on 44 pairs both locally in memory and with the running Neo4j database | Independently reviewed snapshot changes and query semantics; deployment scale stays separate |
| `diagnosis` | [Frozen matched Groq result](M6_SYMPTOM_ACCEPTANCE.md#first-real-groq-acquisition): fixed policy 12/12, Groq 8/12. [Follow-up](M6_SYMPTOM_ACCEPTANCE.md#follow-up-regression): fixed 3/3, Groq 2/3. [Evidence-bound protocol](M6_SYMPTOM_ACCEPTANCE.md#evidence-bound-abstention-prototype) passed offline. | Keep unconstrained and broker-constrained results separate. Obtain independently reviewed physical cases before making unseen-incident claims. |
| `selection` and `context` | [Local catalog preflight](M6_SELECTION_PROTOCOL.md#local-catalog-preflight): six synthetic cases and 18 paired inputs; risk-only 5/6 and constraint-aware 6/6 | Independently reviewed choices, real model decisions and token usage on a separately approved comparison |
| `verification` | [Controlled payment trial](../eval/results/verified/20261211/controlled_workflow_groq_002.json): healthy scoped sample, then checkout timeout. [Offline slot comparison](#compare-the-recovery-rules) binds both verdicts to the same raw evidence. | Collect raw reports on the frozen, independently reviewed physical slots; retain inconclusive observations separately |
| `impact` | Structural reference and [recovery ledger](M5_DEVELOPMENT_EVIDENCE.md) exist | Independently reviewed dependent sets plus transaction/workload-level impact, reported as different endpoints |
| `recovery` and `safety` | [Single-host M5 acceptance](CONTROLLED_WORKFLOW.md) guards approved effects and records failure and cleanup | Freeze and collect matched, independently evaluated runs, negative controls, setup failures, censored times, recurrence and effect counts |
| `transfer` | Topology-only reference; no second live application represented here | Use held-out changes within M6; independently deployed second system and measured scaling belong to M7 |

## Next Physical Gate

Before collecting physical outcomes, record the deployed image digests, registry
and topology, procedure catalog, probe configuration, workload and measurement
window. Start from a clean observe-only baseline. A second reviewer should freeze
and retain the case key privately, including target/mechanism and eligibility;
the diagnostic policy receives the transaction symptom and observations only.
Use identical resets and sampling under both policies. Start with a bounded
instrumentation pilot, not the full experiment. Freeze the main sample size after
the pilot using coverage, achievable precision and the approved resource budget.

Capture the reviewed local runtime projection before requesting a physical trial:

```bash
python -m eval.m6_environment --workload-settings-id boutique-local-observed \
  --output output/research-notes/NEW_ENVIRONMENT_CAPTURE.json
```

The capture checks ownership, image identity, resource limits, graph and procedure
catalog digests, and allowlisted load-generator settings. It emits no credentials
or general container environment. It does not attest the workload independently
or grant trial authority. The December 13 checkout symptom observation passed,
but the active collector had component evidence retention disabled. Enable
`--observe-only --record-evidence` and verify both evidence sources before any
new reviewed physical run; do not change the automatic-delivery state.

This setup was verified on December 17. A real mock-checkout observation and
all 12 identified component records agreed with the rows read from SQLite at
the 30-second freshness limit. The failure-capture command refused the healthy
checkout with `latest_transaction_not_failed` and made no diagnostic bundle.
The [sanitized record](../eval/results/verified/20261217/m6_local_readiness_v1.json)
does not establish fault detection or live recovery. Use a fresh observation
before every trial; a previous pass is not a readiness lease.

```bash
python -m simulation.symptom_monitor --once
python -m eval.m6_evidence_readiness --output output/research-notes/NEW_READINESS.json
```

Run the one-shot monitor only when the normal monitor does not already own the
audit directory. If an earlier episode remains open, wait for the next healthy
observation at the normal cadence. Do not reset the episode database to pass.

Use supported fault families plus no-fault, unsupported, transient/recovered
and simultaneous/ambiguous controls. Predeclare perturbation bounds, target
ownership, independent cleanup and abort criteria for each approved case. A
fault controller cannot announce the selected root to the diagnostic process.
Automatic detection, not a supplied root alert, is required for an end-to-end
diagnosis claim. Keep the 30-second execution-evidence limit unchanged. An
operator-approved action is not unattended remediation; manually selecting its
SOP is not an evaluation of model selection.

### Reviewer Handoff

1. Freeze a private case sheet with random opaque slot IDs, arm order, schedule,
   eligible windows, detector/verification deadlines and predeclared exclusions.
   The independent reviewer holds the answer key and publishes only its digest
   before execution. Fix the endpoint definitions before revealing assignments.
2. For each run, retain baseline readiness and checkout evidence, the independent
   fault/runtime receipt, first eligible symptom observation, and operator actions.
   Run records sent to the investigator omit assignment, fault metadata and
   the answer key. Always record failed setup, missed symptom and aborted cleanup.
3. Close the acquisition ledger before joining the private key to predictions.
   The reviewer checks matching source/workload, first accepted diagnosis,
   component/checkout disagreement, whether dispatch occurred, and confirmed
   versus censored recovery. Do not use guardian cleanup as the policy outcome.

The reviewer can furnish a plan containing `case_key_digest`, `environment_digest`,
`workload_digest`, `source_revision`, `case_ids` (distinct random 32-character
hexadecimal values), `seed`, `repetitions`, `detection_deadline_s` and
`recovery_observation_s`. Do not put the case key, target identities or expected
answers into that file. Freeze the order and public scope separately:

```bash
python -m eval.m6_physical_protocol --review-plan PRIVATE_REVIEW_PLAN.json \
  --output output/research-notes/NEW_PHYSICAL_PROTOCOL.json
```

The tool counterbalances first policy across repeats and rejects extra input
fields. It does not attest reviewer independence or grant any effect or API
permission. Before the schedule is used, the study owner must verify the
environment and workload digests and separately approve each physical scope.

After acquisition, `eval.m6_physical_assessment --protocol FROZEN.json
--receipts REVIEWED_RECEIPTS.json --output NEW_ASSESSMENT.json` joins the reviewed
receipts back to those slots. It binds the environment, workload, source and
case-key hashes; retains setup failures, missed detections and missing slots;
and reports observed versus censored time from independent onset. Temporary
mitigation and guardian-assisted restoration are not counted as recovery.

#### Diagnosis Key And Closure

The reviewer makes a private JSON key with a random 64-hex-character `nonce`
and a `cases` object. Each case uses an opaque 32-hex-character ID and contains
`eligible_fault` and `verdict` fields. A verdict is either
`{"action":"proposal","service_id":"REGISTERED_SERVICE"}`,
`{"action":"abstain","reason":"insufficient_evidence"}`, or
`{"action":"no_alarm"}`. The other supported abstention reasons are
`unknown_condition` and `unresolved_alternatives`. The reviewer keeps the
private key and shares only the commitment and IDs for the public plan. A
predeclared transient case may expect no alarm without being labeled no-fault.

```bash
python -m eval.m6_physical_diagnosis seal --private-key PRIVATE_KEY.json \
  --output KEY_COMMITMENT.json
```

After sampling, the reviewer supplies a diagnosis list. Each record contains
`slot_id`, `review_evidence_digest` (shared with its reviewed physical receipt),
`diagnosis_sha256` (hash of the archived diagnosis record), and `verdict`
(or `null` when no verdict was produced). Seal the recorded evidence before
revealing the private key. Store the envelope and all receipts locally.

```bash
python -m eval.m6_physical_diagnosis close --protocol FROZEN.json \
  --receipts REVIEWED_RECEIPTS.json --diagnoses DIAGNOSES.json --output CLOSURE.json
python -m eval.m6_physical_diagnosis assess --protocol FROZEN.json \
  --receipts REVIEWED_RECEIPTS.json --diagnoses DIAGNOSES.json --closure CLOSURE.json \
  --private-key PRIVATE_KEY.json --output DIAGNOSIS_ASSESSMENT.json
```

The assessor checks the key and closure hashes, keeps unrun and failed setup
slots, and distinguishes late or missing detection, false alarms, missing
verdicts, and mismatches. A late correct diagnosis is not counted as an
on-time pass. It reports all scheduled pairs, with setup failures and unrun
slots separate from pairs in which a policy failed after an eligible setup.
The closure is a local integrity record, not a trusted timestamp
or independent attestation; the reviewer must witness what was frozen when.
The outputs do not include expected service identities or the private nonce.

For the first instrumentation pilot, the smallest schedule is two opaque cases
with one repeat each (four slots across the two arms). Ask the reviewer to
include a no-fault control and an eligible fault that exercises checkout; the
reviewer chooses the actual case and keeps its assignment private. Freeze the
configuration only after the reviewer confirms ownership, equivalent resets,
timing and endpoint semantics. Do not use those four slots as a main-study
sample or as evidence of cross-system transfer.

### No-Fault Baseline

```bash
python -m eval.m6_healthy_soak --seconds 120 --output output/research-notes/NEW_NO_FAULT_PILOT
```

The [December 13 pilot](../eval/results/verified/20261213/m6_no_fault_pilot_v1.json)
observed 23 distinct collector cycles across 120.159 seconds, with both private
checkout canaries successful and zero telemetry incidents created. It requires
an already-running observe-only collector; it does not modify configuration.
An interrupted or nonadvancing collector cannot pass. This is a sampled local
baseline, not a production false-alert-rate estimate or independent fault trial.

### Compare The Recovery Rules

```bash
python -m eval.m6_verification_replay --recovery-report PRIVATE_RECOVERY_REPORT.json \
  --output output/research-notes/NEW_VERIFICATION_COMPARISON.json
```

This replay accepts the full `recovery-window-v1` report, not the public
high-level receipts. It uses the first fresh, complete, healthy settling
round for the component-only comparator and checks support for the recorded
transaction-aware success using the retained four checkouts, soak and final
health snapshot. An observed failed transaction after component readiness is a
paired disagreement. An unknown or interrupted transaction is not a witnessed
failure. This comparison doesn't attest where the samples came from or estimate
a physical false-recovery rate. Offline controls exercise initial and recurrent
checkout failure, unknown evidence and missing success evidence.

For a frozen physical schedule, add `recovery_report_sha256` to each reviewed
receipt with an archived raw report. Use the replay output's `source_sha256`
(the canonical JSON digest, not a hash of file whitespace). Keep the reports in
a new private directory containing only `<slot_id>.json` files. A reviewed
recovery or mitigation claim needs its committed raw report; a dispatch with
no available report remains a missing report. Do not fill that slot from an
earlier trial. Supply the same receipts to diagnosis closure and replay.

```bash
python -m eval.m6_physical_verification --protocol FROZEN.json \
  --receipts REVIEWED_RECEIPTS.json --reports-dir PRIVATE_REPORTS \
  --output NEW_PAIRED_VERIFICATION.json
```

Use `initial_confirmation_at` for the receipt's `confirmed` when a full window
later verifies, and retain `finished_at` separately. The comparison reports
three times from independent onset: first component readiness, first recovery
confirmation, and the end of the sampled verification window. It does not credit
an unaccepted sampled window as policy recovery, even if raw checks passed after
guardian intervention. Unknown probes, missing reports, no-dispatch controls and
unrun slots remain distinguishable. The replay does not infer durability beyond
the observation window, issue a trial approval, or contact the application.

## Minimum Publication Bundle

- Frozen protocol, per-arm schedule and denominator, and the independent review record.
- Per-trial source hashes, collected evidence IDs, policy decisions, call usage,
  operation and cleanup receipts; distinct timestamps for detection and recovery.
- A worked incident trace before/during/after the action, matched outcomes and
  descriptive differences, plus a failure and censoring table.
- Figure manifests linking each plotted value to its sanitized source record.
  Uncertainty must respect scenario reuse. Small pilot counts are descriptive;
  do not claim significance or convert missing observations to zero.

This checklist applies to the [journal study](JOURNAL_STUDY_PLAN.md). Neither an
offline all-pass result nor one additional live rehearsal closes M6.
