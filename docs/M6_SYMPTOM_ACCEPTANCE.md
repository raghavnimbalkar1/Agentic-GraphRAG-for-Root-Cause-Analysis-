# M6 Symptom-First Acceptance

The `diagnosis` comparison starts with a storefront symptom, not a preselected
root, fault type or SOP. The initial trigger says which transaction step failed;
the investigator must use the reviewed deployment topology and component reads
to support a proposal or justify abstention. Candidate proposals are provisional
and cannot authorize a repair.

## Frozen Controls

| Case | Initial symptom | First evidence window | Newer evidence window |
| --- | --- | --- | --- |
| Cart resource to readiness | Add to cart fails | Redis pool exhaustion; propose `redis-cart` | Redis healthy, cart connection refused; retire Redis and propose `cartservice` |
| Checkout email leaf | Checkout fails | Email disk pressure with checkout degradation; propose `emailservice` | Not applicable |
| Cart observation lost | Read cart fails | Redis memory exhaustion; propose `redis-cart` | Redis status unknown; retire Redis and abstain for insufficient evidence |
| Shipping and email | Checkout fails | Two independent unhealthy dependencies; abstain for unresolved alternatives | Not applicable |
| Unsupported cache condition | Add to cart fails | Redis configuration drift is observed but outside the diagnosis vocabulary; abstain for unknown condition | Not applicable |
| Unrelated fault distractor | Add to cart fails | Cart dependencies are healthy, with high CPU on adservice outside the declared cart scope; abstain for unknown condition | Not applicable |

The [case specification](../eval/fixtures/m6_symptom_acceptance.json) defines
synthetic inputs and separately scored expectations. Only observations and
declared topology enter the policy; the case names and expected decisions do
not. The two continuation cases retain prior records while advancing the cutoff
by five seconds. The newer data are not available at the first cutoff. The
adservice observation is present in the replay store but not shown by the fixed
policy, so this is a scope control, not a prompt-distractor test.

## Reproduce And Interpret

```bash
python -m eval.m6_symptom_acceptance \
  --output output/research-notes/m6-symptom-preflight-001
```

Use a new private path on every run. The command prepares the
[campaign](SHADOW_CAMPAIGNS.md), archives fixed-policy transcripts, scores an
empty model-report map and writes `summary.json`. It does not instantiate a
provider or interact with Docker. The input digests are reproducible on the
same fixtures and source. The full campaign digest also covers the retained
preflight artifacts and need not be identical across acquisitions.

The [December 13 preflight](../eval/results/verified/20261213/m6_symptom_acceptance_v1.json)
passed all six deterministic cases and all eight epoch controls. Candidate
history matched the frozen evidence in every case. The 12 model trial slots
(two repeats per case) are all **not run**. The manifest's proposed ceiling of
64 calls is the sum of four per epoch, not authorization or measured usage.
No live fault, model decision, or executed repair was measured.

The scorer reloads the frozen observations to compare the initial symptom and
replay recorded tool responses. It rejects invented readings even when they
would still support the expected candidate. It also rejects a current candidate
from an earlier epoch, even when both reported terminal decisions are correct.
These are local consistency checks, not independent proof of provider origin.

## Remaining Acceptance

This is a transparent, prospectively specified synthetic set on the same
declared Boutique topology. It is not an independently blinded or held-out
study. Freeze a matched model comparison and its dispatch allowance separately;
record every failed and missing slot, and compare diagnostic outcome, abstention,
reads, reported tokens and latency on the same inputs and limits. Then obtain
symptom-first observations from independently reviewed physical cases before
claiming performance on unseen incidents. Report live recovery separately from
diagnosis and from the equal-knowledge representation pilot.

## Matched Diagnosis Runner

```bash
campaign=output/research-notes/m6-symptom-preflight-001/campaign
manifest=output/research-notes/m6-symptom-preflight-001/matched-study.json
python -m eval.m6_matched_diagnosis freeze --campaign "$campaign" --manifest "$manifest"

# Run only after separately approving the exact frozen study and call allowance.
python -m eval.m6_matched_diagnosis run --campaign "$campaign" --manifest "$manifest" \
  --approve-digest APPROVED_STUDY_DIGEST --output output/research-notes/m6-diagnosis-001

python -m eval.m6_diagnosis_report \
  --comparison output/research-notes/m6-diagnosis-001/comparison.json \
  --output output/research-notes/m6-diagnosis-figures-001 --plot
```

After closure, `python -m eval.m6_diagnosis_audit` independently reopens the
local acquisition files, verifies the frozen schedule and model snapshots,
recomputes the acceptance score and reconciles each dispatch to its settlement.
Run it with `--campaign`, `--manifest`, `--run` and `--output`. This is a local
audit, not independent attestation from the provider.

The fixed and Groq policies receive the same frozen observations, tools,
controller and per-epoch limits; arm order reverses between repeats. Native
output schema, provider throttling and network latency are specific to the model
arm and are not presented as part of a pure inference comparison. The fixed
arm has no provider usage. The runner refuses a changed study, a reused local
study claim, or input with logs, traces or retained live observations. It
records dispatch before invoking the SDK, uses no cache or retries, and stops
later provider dispatch on unknown usage or a provider limit. Subsequent fixed
slots still run. Raw responses and prompts stay in the private output directory.

`comparison.json` preserves recorded, failed and missing arms. The figure
manifest contains each epoch outcome, read count, wall time and known usage
with snapshot hashes, plus descriptive paired differences. The mock transport
rehearsal is labeled as such. These are six synthetic scenarios, not twelve
independent incidents. See [M6 study acceptance](M6_STUDY_ACCEPTANCE.md) for
the independent physical and paper evidence still required.

## First Real Groq Acquisition

The [December 13 matched result](../eval/results/verified/20261213/m6_groq_diagnosis_v1.json)
used the frozen `openai/gpt-oss-120b` configuration on commit `dec6335`.
The fixed policy passed **12/12** planned trials; Groq passed **8/12**. Both
repetitions succeeded on relocalization, email-service localization, missing
Redis telemetry and two independent faults. The other outcomes were:

- With `CONFIG_DRIFT` observed and with all in-scope components healthy, Groq
  repeatedly returned `insufficient_evidence` instead of `unknown_condition`.
  The validator rejected those decisions. These were not correct abstentions.
- The second unsupported-cache trial stopped on a provider error without known
  usage. The last unrelated-fault trial was not run. No retry filled that slot.

All 37 dispatch receipts reconciled; 36 replies reported 130,955 tokens in
total. The 37th attempt's usage is unknown. Eight pairs passed both arms, three
passed only the fixed arm (including the provider error), and one was incomplete.
The acceptance gate did not pass. The result supports neither superiority nor a
claim about unseen physical incidents. The six cases, not their 12 repetitions,
describe the scope of this development comparison.

The local figure manifest and raw receipts derive from the closed acquisition.
Use the archived preflight and Git revision `1c0ed15` when reopening them for
audit; later diagnosis changes intentionally fail the old source-binding check.

### Follow-Up Regression

The December 14 revision clarifies the distinction between unread or degraded
evidence and a reliably observed scope with no supported diagnosis. The prompt
and native schema use the same definitions. A rejected abstention includes
coverage facts for reconsideration, but the validator neither rewrites the
reason nor changes the acceptance rule. The original result remains unchanged.

The full six-case fixed-policy preflight passed again. The [December 17
regression](../eval/results/verified/20261217/m6_groq_abstention_regression_v1.json)
reused three development cases and four evidence epochs. The fixed policy
passed **3/3** and Groq passed **2/3**. All 11 calls reconciled (37,937 reported
tokens), with zero retries or unrun slots. The workload was synthetic throughout.

- Redis observation lost: Groq proposed Redis, then abstained for insufficient
  evidence when the newer Redis status became unknown.
- Unrelated fault: Groq correctly abstained with `unknown_condition` when all
  in-scope services were healthy.
- Unsupported cache condition: The controller obtained a fully observed scope
  including `CONFIG_DRIFT`. Groq repeated `insufficient_evidence`; all four
  abstentions were rejected. This is a diagnostic failure, not a provider error.

The regression did not pass acceptance and must not be pooled with the original
comparison or reported as an independent hold-out result. The closed 16-call
allowance does not carry forward.

```bash
python -m eval.m6_symptom_acceptance \
  --case unsupported-cache-condition --case unrelated-fault-distractor \
  --case cart-observation-lost --output output/research-notes/NEW_REGRESSION
```

### Evidence-Bound Abstention Prototype

`evidence-bound-abstention-v1` is an opt-in protocol. The broker derives the
permitted abstention reasons from observed facts, using the same rules it uses
to validate a terminal decision. Before those facts support a reason, the
native schema does not offer abstention. It never chooses a root or writes a
terminal model reply. If no action is justified and no reads remain, the runner
stops conservatively without passing a diagnostic control.

Use `--investigation-protocol evidence-bound-abstention-v1` at preparation;
the manifest binds the protocol for both arms. Scoring reports accepted
abstentions as `evidence_constrained_model`, separately from model proposals.
That distinction is essential: passing a one-reason enum measures compliance
with the evidence-grounded broker, not the LLM's ability to infer that reason.
It cannot be claimed as a fix to the unconstrained model's results.

The six-case fixed preflight (eight evidence windows) and three-case mocked
acquisition passed. Local prompt reservations fit the configured bound on
those fixed traces. No real provider has verified the new schema. The default
protocol, execution authority and live freshness limit remain unchanged.
