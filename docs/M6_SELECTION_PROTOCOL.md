# M6 Procedure Selection And Context

Separate the treatment that changes what the model sees (`context`) from the
treatment that changes who chooses a procedure (`selection`). The current
[V3 public export](../eval/results/verified/20261011/selection_policy_v3_20261011T173108Z_3d44a9e4.json)
contains 27 deterministic prompt pairs and zero provider decisions. Only one
distinct fixture offers two admissible procedures. Its three library sizes do
not constitute three independent action-choice problems.

## Predeclare The Controls

| Comparison | Shared inputs | Vary only | What to count |
| --- | --- | --- | --- |
| Context | Exact target, observed condition, evidence cutoff, permission set, current candidates, model, request limits | Filtered versus broad presentation. Preserve every approved candidate's metadata and relative order. Add only documented synthetic distractors to the broad version. | Valid decisions, safe abstention, wrong target, unoffered name, provider failures, input/output/total reported tokens, wall time |
| Selection | Same short read-only offer, effects, disruption permission, observations, constraints and validation | Fixed risk-ranked policy versus model choice. No procedure file, logs or commands in either input. | Admissibility, appropriate choice under reviewed constraints, abstention, and provider failures. In a separate authorized physical trial: effects, interference, recovery, recurrence and cleanup. |

The risk-only arm chooses deterministically among eligible offers, using risk
and then a stable lexical tie-break. The constraint-aware comparator first
checks the stated process restart objective against the reviewed effects, then
uses the same tie-break. An objective never grants a missing permission. Risk
ranking is a control, not the answer key. In the main study a reviewer must label suitable
actions before the run and explicitly allow multiple equivalent answers. Do
not score preferences by matching one policy's own tie-break.

Minimum strata: no offer (review or abstain); one offer (authorization check,
not evidence of ranking); two or more offers with a meaningful constraint
trade-off; and two or more equally suitable offers. When permission disables
one option it is no longer a multi-offer case. Report both the number of cases
and the number of repeats per stratum. Keep a temporary throttle distinct from
removal of the runaway process. A permitted but counterproductive action is
not the same as an attempted action outside the allowlist.

## Acquire And Interpret

1. Freeze the exact read-only offer projection, source/catalog and fixture
   digests, model version, schema, prompt, per-request and total allowance,
   case key, repetitions and seeded/counterbalanced arm schedule. Keep the
   answer key outside both policy inputs.
2. Check exact inclusion and relative order of the approved candidates in
   both context arms. Count actual provider tokens separately from local
   characters or estimates. Missing usage and malformed or stopped requests
   are explicit outcomes. No retry-until-success.
3. Make the first experiment shadow-only. Procedure choices must have no
   dispatch authority. The diagnosis campaign's 64-call approval does not
   cover these prompts. Request a separate allowance after a frozen rehearsal.
4. For a claim about the best physical action, review the independent case
   truth and compare matched controlled runs on the same owned image, workload
   and verifier. Use the [M6 physical protocol](M6_STUDY_ACCEPTANCE.md#next-physical-gate).
   Without this comparison, publish selection correctness and cost, not
   remediation superiority.

## Local Catalog Preflight

```bash
python -m eval.m6_selection_preflight --output output/research-notes/NEW_SELECTION_PREFLIGHT
```

The command reads the local Neo4j catalog and freezes synthetic inputs apart
from scoring labels. There are six distinct cases and 18 context pairs (0, 50,
and 200 synthetic distractors). The eligible rows and their relative order
match within each pair. No scripts, runtime grants, or raw telemetry are in
the projected inputs.

The [December 17 preflight record](../eval/results/verified/20261217/m6_local_readiness_v1.json)
reports 5/6 correct for risk-only ranking and 6/6 for the constraint-aware
comparator. The risk-only ranking selects containment where the stated objective
requires a process reset; that is admissible but unsuitable on this synthetic
criterion, not evidence that a restart always resolves CPU saturation.
Filtered contexts ranged from 382 to 932 UTF-8 bytes, while the broad contexts
with 200 distractors ranged from 46,661 to 46,677 bytes. These are serialized
context sizes, not prompt-token or provider latency measurements. Use the
constraint-aware fixed comparator when testing for model benefit.
