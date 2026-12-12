# December Development Evidence

This ledger is a reproducible input to study preparation, not the main study.
The [roadmap](IMPLEMENTATION_ROADMAP.md#m6-freeze-the-study-and-derive-results-step-by-step)
allows offline instrumentation while the remaining M5 physical checks are
open. The December 11–12 source records span multiple revisions, policies,
repair and verification endpoints. They are not matched arms or independent
held-out samples.

## Inspect And Reproduce

From the repository root with the project environment active:

```bash
python -m eval.m5_development_evidence
python -m eval.m5_development_evidence --output output/m5-evidence/ledger.json
python -m eval.plot_m5_development --output output/m5-evidence
```

The final command uses Matplotlib from the evaluation extra. It produces
`m5_development_outcomes.png` and `m5_development_figure_manifest.json`. The
manifest contains the input-ledger hash and full plotted rows. Each row
identifies a sanitized source under
[`eval/results/verified`](../eval/results/verified), its SHA-256, its source
revision and a JSON pointer identifying the specific trial. The empty
pointer means the whole document. CI audits the expected source inventory
and validates the ledger without installing plotting dependencies or
contacting live services.

## What The Rows Mean

| Recorded endpoint | Records | Interpretation |
| --- | ---: | --- |
| Stopped before fault | 1 | A setup refusal, not a fault trial |
| Stopped before effect | 4 | Diagnosis, admission or harness stopped dispatch |
| Recovery not verified | 3 | Dispatch occurred, but the required recovery endpoint did not pass |
| Sampled recovery verified | 5 | Successful operation, four recovery checkouts and at least 120 observed stable seconds |
| Physical no replay verified | 1 | The worker was interrupted after the Redis effect; replay was denied after restart |

The 14 rows come from 11 exports; some exports contain multiple cases, including
the parent batch that failed overall. The first Redis interruption attempt
remains a pre-effect refusal. The corrected Redis attempt contributes only
the no-replay endpoint. Later or guardian-assisted checkout restoration
does not turn a previous failure into verified recovery. Blank stability
values in the figure are not zeros. The plotted soak is not fault-to-recovery
latency, proof of durable repair, or MTTR. The counts describe this fixed
slice; do not divide them into a general recovery rate.

## Remaining Study Gates

1. Keep the [worker interruption evidence](OPERATION_JOURNAL.md#verification-scope)
   split by boundary and method. Before new physical trials, freeze their scope,
   cleanup procedure and acceptance endpoint; obtain bounded approval.
2. Freeze matched arms and their equal-input contracts, including failure
   accounting, held-out split, workload, versions and provider budget. Follow
   the [journal study plan](JOURNAL_STUDY_PLAN.md).
3. Dry-run each arm and scoring path against retained or synthetic records.
   Do not launch the main campaign until the previous gates pass.
