"""Prepare a local presentation baseline or export a self-contained archived walkthrough."""

import argparse
import base64
import json
import subprocess
import sys
from html import escape
from pathlib import Path
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
VERIFIED = ROOT / "eval" / "results" / "verified"
REPO = "https://github.com/raghavnimbalkar1/Agentic-GraphRAG-for-Root-Cause-Analysis-"
RECORD_REVISION = "d31959ada8dabfd3d602a0a5083cd24b8d657427"
PAYMENT = "20261211/controlled_workflow_groq_005.json"
NEGATIVE = "20261211/controlled_workflow_groq_002.json"
MATCHED = "20261213/m6_groq_diagnosis_v1.json"
REGRESSION = "20261217/m6_groq_abstention_regression_v1.json"


def _read(name, root=VERIFIED):
    return json.loads((root / name).read_text(encoding="utf-8"))


def _link(name):
    return f'<a href="{REPO}/blob/{RECORD_REVISION}/eval/results/verified/{name}">Archived JSON</a>'


def _row(title, detail):
    return f"<li><h3>{escape(title)}</h3><p>{escape(detail)}</p></li>"


def render_replay(root=VERIFIED):
    good, bad, study, follow = (_read(name, root) for name in (PAYMENT, NEGATIVE, MATCHED, REGRESSION))
    model, verification, evidence, execution = (good[field] for field in ("model", "verification", "fresh_recheck", "execution"))
    if not (good["passed"] is True and good["outcome"] == "verified_recovery_window"
            and good["automatic_delivery_enabled"] is False and model["actual_requests"] > 0
            and model["usage_complete"] is True and model["provider"] == "groq"
            and bad["passed"] is False and bad["outcome"] == "not_recovered"
            and good["baseline_checkout_http"] == good["follow_up"]["checkout_http"] == 200
            and all(code >= 400 for code in good["post_fault_checkout_http"]) and good["post_fault_checkout_http"]
            and verification["checkout_http"] == [200] * 4 and verification["soak_observed_seconds"] >= 120
            and execution["dispatches"] == 1 and execution["operation_confirmed"] is True
            and execution["request_sandbox_removed_before_effect"] is True
            and execution["guardian_reconnected_endpoint"] is False and evidence["outcome"] == "consistent"
            and 0 <= evidence["oldest_scope_observation_at_dispatch_seconds"] < evidence["freshness_limit_seconds"] == 30
            and bad["verification"]["healthy_scoped_component_sample_before_checkout"] is True
            and bad["verification"]["healthy_checkouts"] == 0 and bad["verification"]["recovery_verified"] is False
            and all(record["held_out"] is False and record["diagnostic_acceptance"] is False for record in (study, follow))):
        raise ValueError("The archived evidence no longer supports the presentation claims")
    steps = [
        ("Baseline", f"The mock storefront completed checkout (HTTP {good['baseline_checkout_http']})."),
        ("Observe the symptom", f"During the managed payment network fault, checkout returned HTTP "
         f"{', '.join(map(str, good['post_fault_checkout_http']))}."),
        ("Screen the diagnosis", f"Groq proposed {model['screened_target']}. {model['actual_requests']} actual requests used "
         f"{model['known_reported_tokens']:,} reported tokens. This was diagnosis, not SOP selection."),
        ("Recheck the evidence", f"The oldest scoped observation at dispatch was {evidence['oldest_scope_observation_at_dispatch_seconds']:.3f} s old. "
         f"The execution limit remained {evidence['freshness_limit_seconds']} s."),
        ("Apply one approved procedure", f"The operator approved the graph-bound {execution['skill']}. "
         "The request sandbox was removed before the fixed controller operation."),
        ("Verify the customer path", f"Four private checkouts succeeded; the sampled stability window was {verification['soak_observed_seconds']:.1f} s. "
         "No guardian reconnect was needed. The window is not MTTR or proof of permanent repair."),
    ]
    diagram = base64.b64encode((ROOT / "docs" / "images" / "workspace-overview.png").read_bytes()).decode("ascii")
    figures = "".join(
        f"<tr><th scope=\"row\">{label}</th><td>{rec['fixed_trials_passed']}/{rec['planned_pairs']}</td>"
        f"<td>{rec['groq_trials_passed']}/{rec['planned_pairs']}</td><td>{_link(path)}</td></tr>"
        for label, rec, path in (("Matched study", study, MATCHED), ("Follow-up", follow, REGRESSION))
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agentic GraphRAG | Payment recovery evidence</title>
<style>
:root {{color-scheme:light;--ink:#192722;--muted:#465a51;--line:#bac9c0;--paper:#f5f7f3;--green:#1e5945;--rust:#863b2c}}
* {{box-sizing:border-box}} body {{margin:0;background:var(--paper);color:var(--ink);font:16px/1.55 system-ui,sans-serif}}
header {{border-bottom:1px solid var(--line)}} .wrap {{width:min(100% - 32px, 920px);margin-inline:auto}}
header .wrap {{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;padding-block:14px}}
nav {{display:flex;gap:16px;flex-wrap:wrap}} a {{color:var(--green);text-underline-offset:3px}} a:focus-visible {{outline:2px solid var(--green);outline-offset:4px}}
section {{padding:26px 0;border-bottom:1px solid var(--line);scroll-margin-top:10px}} h1,h2,h3,p {{margin:0}} h1 {{font-size:38px;line-height:1.13}} h2 {{font-size:23px}} h3 {{font-size:17px}}
p {{margin-top:8px;max-width:70ch}} .status {{font-weight:700;text-transform:uppercase;font-size:12px;color:var(--rust)}} .meta,figcaption {{color:var(--muted);font-size:14px}}
ol {{padding-left:26px;margin:18px 0 12px}} li {{padding:10px 6px;border-top:1px solid var(--line)}} li::marker {{color:var(--green);font-weight:700}}
li p {{margin-top:3px}} figure {{margin:14px 0 0}} img {{width:100%;height:auto;display:block;border:1px solid var(--line);border-radius:5px}} figcaption {{margin-top:6px}}
table {{width:100%;border-collapse:collapse;margin-top:12px;table-layout:fixed}} th,td {{padding:8px 4px;text-align:left;border-bottom:1px solid var(--line);overflow-wrap:anywhere}} footer {{padding:20px 0}}
@media(max-width:500px) {{h1 {{font-size:30px}} nav {{gap:10px}} table {{font-size:14px}}}}
@media print {{header nav {{display:none}} section {{break-inside:avoid}}}}
</style></head><body>
<header><div class="wrap"><strong>Agentic GraphRAG</strong><nav aria-label="Sections"><a href="#payment">Payment</a><a href="#failure">Failed run</a><a href="#comparison">Evaluation</a></nav></div></header>
<main class="wrap">
<section id="payment"><p class="status">Archived evidence replay · not live</p><h1>Payment recovery</h1>
<p>Online Boutique / Operator-controlled development trial / {escape(good['date_utc'])} UTC</p>
<p class="meta">Checkout image: {escape(good['checkout_image'])} · Source revision: {escape(good['source_revision'][:7])}</p>
<ol>{''.join(_row(*step) for step in steps)}</ol><p>{_link(PAYMENT)}</p></section>
<section id="failure"><h2>Why a healthy service was not enough</h2>
<p>In an earlier real trial, the same named SOP dispatched and the component sample looked healthy. Checkout timed out. The recorded verdict stayed <code>not_recovered</code>.</p><p>{_link(NEGATIVE)}</p></section>
<section id="comparison"><h2>Matched synthetic diagnosis</h2>
<table><thead><tr><th scope="col">Study</th><th scope="col">Fixed policy</th><th scope="col">Groq</th><th scope="col">Source</th></tr></thead><tbody>{figures}</tbody></table>
<p>The fixed policy performed better here. The matched study includes one incomplete pair; the follow-up still failed the unsupported cache condition. These are development cases, not the independent physical study.</p></section>
<section><h2>Dashboard reference</h2><figure><img src="data:image/png;base64,{diagram}" alt="Archived Streamlit screenshot showing the service dependency map and component status">
<figcaption>Archived interface screenshot. Infrastructure was unavailable at capture; unknown service states are not a live result.</figcaption></figure></section>
</main><footer class="wrap meta">Local file · No API, model, Docker or repair operations</footer></body></html>"""


def _run(*args):
    result = subprocess.run([sys.executable, "-m", *map(str, args)], cwd=ROOT, check=False, text=True, capture_output=True)
    if result.returncode:
        if "already owns this audit directory" in result.stderr:
            print("A checkout monitor is already running. Use --use-monitor with a new output path.", file=sys.stderr)
        elif "Error while fetching server API version" in result.stderr:
            print("Docker is unreachable. Resume or start Docker Desktop, then check DOCKER_HOST in .env.", file=sys.stderr)
        else:
            print(f"{args[0]} could not complete. Check the project setup and collector terminal.", file=sys.stderr)
    return result.returncode


def baseline(output, *, use_monitor=False):
    # The environment command validates local endpoints and ownership before accessing the testbed.
    from core.config import settings
    from core.registry import DEFAULT_DEPLOYMENT
    from eval.m6_evidence_readiness import assess
    from eval.shadow_replay import _write_new

    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    path = output / "environment.json"
    if _run("eval.m6_environment", "--workload-settings-id", "boutique-local-observed", "--output", path):
        print("Baseline stopped before checkout. Use the archived walkthrough if the live stack is unavailable.", file=sys.stderr)
        return 2
    environment = json.loads(path.read_text(encoding="utf-8"))
    probes = environment["probe_readiness"]
    if (not probes["observe_only_ready"] or not probes["graph_synced"]
            or not probes["retains_component_evidence"] or probes["automatic_delivery_enabled"] is not False
            or environment["fresh_graph_healthy_services"] != len(DEFAULT_DEPLOYMENT.services)):
        print("Baseline stopped: owned services and an observe-only evidence collector must be healthy. No checkout was started.", file=sys.stderr)
        return 2
    if not use_monitor and _run("simulation.symptom_monitor", "--once"):
        print("Checkout probe did not complete. No live baseline pass was recorded.", file=sys.stderr)
        return 2
    deadline = monotonic() + (45 if use_monitor else 0)
    while True:
        result = assess(settings.audit_dir)
        if result["passed"] or monotonic() >= deadline:
            break
        sleep(1)
    _write_new(output / "readiness.json", result)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    live = commands.add_parser("baseline", help="Verify owned local infrastructure and a retained private checkout")
    live.add_argument("--use-monitor", action="store_true", help="Wait up to 45 seconds for an existing checkout monitor")
    live.add_argument("--output", type=Path, required=True, help="New private output directory")
    offline = commands.add_parser("replay", help="Export one static, offline HTML file from committed sanitized evidence")
    offline.add_argument("--output", type=Path, required=True, help="New HTML file")
    args = parser.parse_args()
    if args.mode == "baseline":
        return baseline(args.output.resolve(), use_monitor=args.use_monitor)
    content = render_replay()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(content)
    print(args.output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
