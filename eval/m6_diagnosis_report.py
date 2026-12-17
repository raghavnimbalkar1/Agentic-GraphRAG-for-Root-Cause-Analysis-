"""Derive a publication ledger and figure from one matched diagnosis acquisition."""

import argparse
import json
from pathlib import Path
from statistics import median

from agent.shadow_protocol import EVIDENCE_BOUND_PROTOCOL
from eval.shadow_campaign import _digest
from eval.shadow_replay import _read_json, _write_new

ENDPOINTS = ("both_pass", "fixed_only", "groq_only", "neither_pass", "incomplete")
ARMS = ("fixed", "groq")


def _delta(rows, metric):
    differences = [pair["groq"][metric] - pair["fixed"][metric] for pair in rows
                   if all(pair[arm][metric] is not None for arm in ARMS)]
    return {"pairs_with_measurements": len(differences),
            "median_groq_minus_fixed": median(differences) if differences else None}


def ledger(result):
    if result["kind"] != "matched-synthetic-diagnosis-result" or result["execution_authorized"] is not False:
        raise ValueError("Expected one shadow diagnosis acquisition")
    trials = result["pairs"]
    protocol = result.get("investigation_protocol")
    evidence_bound = protocol == EVIDENCE_BOUND_PROTOCOL
    if len({row["trial_id"] for row in trials}) != len(trials) or len(trials) != result["scenarios"] * result["repetitions"]:
        raise ValueError("Incomplete or duplicate trial schedule")
    rows = []
    for trial in trials:
        row = {key: trial[key] for key in ("trial_id", "case_id", "repetition", "arms", "pair_outcome")}
        for arm in ARMS:
            run = trial["results"][arm]
            epochs = run.get("epochs", [])
            counters = {"wall_seconds": "wall_seconds", "reads": "component_and_other_reads", "tokens": "provider_tokens"}
            measurements = {label: sum(epoch[key] for epoch in epochs)
                if epochs and all(epoch[key] is not None for epoch in epochs) else None for label, key in counters.items()}
            row[arm] = {"passed": run.get("passed", False), "status": run["status"],
                "snapshot_sha256": run.get("snapshot_sha256"), **measurements,
                "epochs": [{key: epoch[key] for key in ("epoch", "expected_outcome", "recorded_outcome", "termination",
                    "abstention_reason", "proposed_service", "proposed_condition",
                    "wall_seconds", "component_and_other_reads", "provider_attempts", "provider_tokens")} for epoch in epochs]}
            if evidence_bound:
                for exported, epoch in zip(row[arm]["epochs"], epochs):
                    for key in ("terminal_reason_origin", "admissible_abstention_reasons"):
                        if key in epoch:
                            exported[key] = epoch[key]
        rows.append(row)
    counts = {name: sum(row["pair_outcome"] == name for row in rows) for name in ENDPOINTS}
    if sum(counts.values()) != len(rows) or counts != result["pair_counts"]:
        raise ValueError("Pair summary is inconsistent")
    complete = [row for row in rows if row["pair_outcome"] != "incomplete"]
    grouped = {name: [row for row in rows if row["case_id"] == name] for name in dict.fromkeys(row["case_id"] for row in rows)}
    if len(grouped) != result["scenarios"] or any(len(group) != result["repetitions"] for group in grouped.values()):
        raise ValueError("Case repetitions differ from the declared study")
    usage = [row["groq"]["tokens"] for row in rows]
    return {"schema_version": 1, "kind": "m6-diagnosis-figure-input", "scope": "synthetic-development",
        **({"investigation_protocol": protocol} if evidence_bound else {}),
        "source_sha256": _digest(result), "study_digest": result["study_digest"], "mock": result["mock"],
        "model": result["model"], "independent_holdout": False, "physical_recovery_measured": False,
        "scenarios": len(grouped), "planned_pairs": len(rows), "pair_counts": counts,
        "provider_attempts": result["provider_attempts"], "receipts_reconciled": result["receipts_reconciled"],
        "groq_tokens_with_complete_pair_usage": sum(value for value in usage if value is not None),
        "groq_trials_without_complete_usage": sum(value is None for value in usage),
        "completed_pair_descriptive_differences": {metric: _delta(complete, metric) for metric in ("wall_seconds", "reads")},
        "consistent_case_passes": {arm: sum(all(row[arm]["passed"] for row in group) for group in grouped.values()) for arm in ARMS},
        "rows": rows}


def render(data, output):
    import matplotlib.pyplot as plt

    labels = {"both_pass": ("Both pass", "#157568"), "fixed_only": ("Fixed only", "#315d8e"),
              "groq_only": ("Groq only", "#905126"), "neither_pass": ("Neither passes", "#a52e45"),
              "incomplete": ("Incomplete", "#687781")}
    fig, ax = plt.subplots(figsize=(9, 3.6), layout="constrained")
    rows = list(data["pair_counts"].items())
    widths = ax.barh([labels[key][0] for key, _ in rows], [value for _, value in rows],
                     color=[labels[key][1] for key, _ in rows], height=0.54)
    ax.bar_label(widths, padding=5)
    ax.set_xlim(0, data["planned_pairs"] + 1)
    ax.invert_yaxis()
    ax.set(xlabel=f"Paired trials (all {data['planned_pairs']} planned slots)")
    if data.get("investigation_protocol") == EVIDENCE_BOUND_PROTOCOL:
        title = ("Evidence-bound rehearsal: not a Groq result" if data["mock"]
                 else "Matched synthetic diagnosis: fixed policy versus evidence-bound Groq")
    else:
        title = "Mock rehearsal: not a Groq result" if data["mock"] else "Matched synthetic diagnosis: fixed policy versus Groq"
    ax.set_title(title, loc="left")
    ax.spines[["top", "right"]].set_visible(False)
    with output.open("xb") as stream:
        fig.savefig(stream, format="png", dpi=180, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plot", action="store_true")
    args = parser.parse_args()
    data = ledger(_read_json(args.comparison))
    args.output.mkdir(parents=True, mode=0o700, exist_ok=False)
    _write_new(args.output / "figure-manifest.json", data)
    if args.plot:
        render(data, args.output / "paired-diagnosis.png")
    print(json.dumps({key: data[key] for key in ("mock", "scenarios", "planned_pairs", "pair_counts")}))


if __name__ == "__main__":
    main()
