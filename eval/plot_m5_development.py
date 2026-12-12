"""Plot heterogeneous development outcomes without turning them into a rate."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from core.audit import write_json_atomic
from eval.m5_development_evidence import build_ledger

ENDPOINTS = (
    ("stopped_before_fault", "Pre-fault\nstop", "#59616a", "x"),
    ("stopped_before_effect", "No effect\ndispatched", "#916222", "s"),
    ("verification_not_passed", "Recovery not\nverified", "#a73946", "D"),
    ("sampled_recovery_verified", "Sampled recovery\nverified", "#1a6e5d", "o"),
    ("physical_no_replay_verified", "No replay\nverified", "#2b587e", "^"),
)


def figure_manifest(ledger):
    endpoints = {code for code, _, _, _ in ENDPOINTS}
    rows = []
    for row in ledger["records"]:
        if row["result"] not in endpoints:
            raise ValueError("Unexpected development endpoint")
        soak = row["observed_soak_seconds"] if row["result"] == "sampled_recovery_verified" else None
        rows.append({**row, "plotted_soak_seconds": soak})
    return {"schema_version": 1, "cohort": ledger["cohort"], "scope": ledger["scope"],
            "ledger_sha256": sha256(json.dumps(ledger, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "soak_metric": "Observed sampled stability after the effect, not MTTR",
            "figure": "m5_development_outcomes.png", "rows": rows}


def render(destination: Path) -> Path:
    manifest = figure_manifest(build_ledger())
    rows = manifest["rows"]
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="rca-m5-plot-") as cache:
        os.environ.setdefault("MPLCONFIGDIR", cache)
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, (outcomes, soak) = plt.subplots(1, 2, figsize=(12, 8), sharey=True,
                                             gridspec_kw={"width_ratios": [3, 2]})
        fig.suptitle("M5 development evidence", x=0.26, ha="left", fontsize=18, fontweight="bold")
        outcomes.set_title("Recorded endpoint", loc="left", fontsize=11)
        soak.set_title("Sampled stability window", loc="left", fontsize=11)
        for position, row in enumerate(rows):
            if position % 2 == 0:
                for axis in (outcomes, soak):
                    axis.axhspan(position - 0.5, position + 0.5, color="#f1f3f4", zorder=0)
            column, (_, _, color, marker) = next(
                (i, item) for i, item in enumerate(ENDPOINTS) if item[0] == row["result"]
            )
            outcomes.scatter(column, position, s=62, marker=marker, color=color, zorder=3)
            value = row["plotted_soak_seconds"]
            if value is not None:
                soak.barh(position, value, height=0.37, color=color, zorder=3)
                soak.text(value + 2, position, f"{value:.1f}", va="center", fontsize=9)
        outcomes.set_xticks(range(len(ENDPOINTS)), [item[1] for item in ENDPOINTS], fontsize=8)
        outcomes.set_yticks(range(len(rows)), [row["label"] for row in rows], fontsize=9)
        outcomes.set(xlim=(-0.5, len(ENDPOINTS) - 0.5), ylim=(len(rows) - 0.5, -0.5))
        limit = max(row["plotted_soak_seconds"] for row in rows if row["plotted_soak_seconds"] is not None)
        soak.set(xlim=(0, limit * 1.2), xlabel="Observed seconds")
        soak.grid(axis="x", color="#dadee1", linewidth=0.8)
        for axis in (outcomes, soak):
            axis.tick_params(axis="both", length=0)
            axis.spines[["top", "right", "left", "bottom"]].set_visible(False)
        fig.text(0.26, 0.047, "Dec 11–12, 2026. Different revisions and trial endpoints; not a matched comparison.",
                 fontsize=9)
        fig.text(0.26, 0.024, "Blank stability windows are not zero. The Redis no-replay check is not a recovery soak.",
                 fontsize=9)
        fig.subplots_adjust(left=0.26, right=0.97, top=0.88, bottom=0.12, wspace=0.15)
        image = destination / manifest["figure"]
        fig.savefig(image, dpi=180, facecolor="white")
        plt.close(fig)
    write_json_atomic(destination / "m5_development_figure_manifest.json", manifest)
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(render(args.output))


if __name__ == "__main__":
    main()
