"""Freeze and score paired M6 retrieval trials without provider or runtime access."""

import argparse
import json
import platform
import random
import sqlite3
import time
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

from eval.controlled import FIXTURE
from eval.metrics import blast_f1
from eval.protocol import matched_fixture
from eval.representation import ARMS, open_arm, retrieve, validate_facts

CATALOG = Path(__file__).with_name("fixtures") / "representation_catalog.json"
SOURCE_FILES = (Path(__file__), CATALOG, FIXTURE, Path(__file__).with_name("representation.py"),
                Path(__file__).with_name("protocol.py"), Path(__file__).with_name("controlled.py"),
                Path(__file__).with_name("metrics.py"))


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return sha256(encoded(value)).hexdigest()


def write_new(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def freeze(seed, repetitions):
    if type(seed) is not int or not 0 <= seed <= 2**32 - 1 or type(repetitions) is not int or not 1 <= repetitions <= 10:
        raise ValueError("Invalid seed or repetition count")
    fixture = matched_fixture()
    catalog = json.loads(CATALOG.read_text())
    facts = {"services": sorted({name for edge in fixture["edges"] for name in edge}),
             "edges": fixture["edges"], "skills": catalog["skills"], "fallbacks": catalog["fallbacks"]}
    validate_facts(facts)
    if set(catalog["expected_by_case"]) != {case["id"] for case in fixture["scenarios"]}:
        raise ValueError("Catalog controls do not match localization cases")
    cases = {}
    for case in fixture["scenarios"]:
        expected = catalog["expected_by_case"][case["id"]]
        inputs = {"alert_service": case["alert"]["service"], "observations": case["observations"],
                  "age_seconds": case["observation_age_seconds"]}
        truth = {"outcome": case["truth_outcome"], "root": case["truth_root"],
                 "potential_blast": sorted(case["truth_potential_blast"]), "candidates": expected,
                 "fallbacks": [["Redis_Restart_SOP", "Redis_Flush_SOP"]] if "Redis_Restart_SOP" in expected else []}
        cases[case["id"]] = {"input": inputs, "truth": truth, "block": case["block"]}
    keys = list(cases)
    random.Random(seed).shuffle(keys)
    schedule = []
    for index, case_id in enumerate(keys):
        for rep in range(1, repetitions + 1):
            order = ARMS if (index + rep) % 2 else ARMS[::-1]
            for position, arm in enumerate(order, 1):
                schedule.append({"slot": f"{case_id}/{rep}/{arm}", "case_id": case_id, "repetition": rep,
                                 "arm": arm, "order": position,
                                 "input_sha256": digest({"facts": facts, "input": cases[case_id]["input"]})})
    return {"schema_version": 1, "comparison": "representation", "cohort": "public-development",
            "research_questions": {"revised_review": "RQ1", "journal_study_plan": "RQ4"},
            "seed": seed, "repetitions": repetitions, "facts": facts, "cases": cases, "schedule": schedule,
            "source_sha256": {f"eval/{p.relative_to(Path(__file__).parent)}": sha256(p.read_bytes()).hexdigest()
                              for p in SOURCE_FILES},
            "environment": {"python": platform.python_version(), "networkx": version("networkx"),
                            "sqlite": sqlite3.sqlite_version, "architecture": platform.machine()},
            "provider_calls_allowed": 0, "physical_effects_allowed": 0}


def load_frozen(path):
    envelope = json.loads(path.read_text())
    manifest = envelope["manifest"]
    if envelope["sha256"] != digest(manifest) or manifest != freeze(manifest["seed"], manifest["repetitions"]):
        raise ValueError("Frozen manifest, source, environment or fixture changed")
    return manifest


def run(manifest, directory):
    directory.mkdir(exist_ok=False)
    payload_hash = sha256()
    with (directory / "trials.jsonl").open("x", encoding="utf-8") as output:
        for row in manifest["schedule"]:
            inputs = manifest["cases"][row["case_id"]]["input"]
            try:
                with open_arm(row["arm"], manifest["facts"]) as backend:
                    start = time.perf_counter_ns()
                    prediction = retrieve(backend, manifest["facts"]["services"], inputs)
                    latency_ns = time.perf_counter_ns() - start
                result = {"status": "completed", "prediction": prediction, "query_latency_ns": latency_ns}
            except Exception as exc:
                result = {"status": "failed", "error_kind": type(exc).__name__}
            line = encoded({**row, **result}) + b"\n"
            payload_hash.update(line)
            output.write(line.decode())
            output.flush()
    write_new(directory / "receipt.json", {"manifest_sha256": digest(manifest), "planned": len(manifest["schedule"]),
                                           "trials_sha256": payload_hash.hexdigest()})


def assess(manifest, results):
    slots = {row["slot"]: row for row in manifest["schedule"]}
    indexed = {}
    for row in results:
        slot = row["slot"]
        if slot not in slots or slot in indexed or any(row.get(k) != v for k, v in slots[slot].items()):
            raise ValueError("Unknown, duplicated or changed trial slot")
        if row["status"] == "completed":
            latency = row.get("query_latency_ns")
            prediction = row.get("prediction")
            if (set(row) != set(slots[slot]) | {"status", "prediction", "query_latency_ns"}
                    or type(latency) is not int or latency < 0 or not valid_prediction(prediction, manifest["facts"])):
                raise ValueError("Invalid completed trial")
        elif (row["status"] != "failed" or set(row) != set(slots[slot]) | {"status", "error_kind"}
              or not isinstance(row["error_kind"], str) or not row["error_kind"].isidentifier()):
            raise ValueError("Invalid failed trial")
        indexed[slot] = row
    scored = []
    for slot, plan in slots.items():
        row = indexed.get(slot, {})
        case = manifest["cases"][plan["case_id"]]
        truth = case["truth"]
        prediction = row.get("prediction")
        root_case = truth["outcome"] == "root"
        component_matches = {key: bool(prediction and prediction[key] == truth[key]) for key in truth}
        blast_score = None
        if root_case:
            blast_score = blast_f1(prediction["potential_blast"], truth["potential_blast"]) if prediction else 0.0
        scored.append({**plan, "block": case["block"], "status": row.get("status", "missing"),
                       "error_kind": row.get("error_kind"), "prediction": prediction, "expected": truth,
                       "component_matches": component_matches,
                       "potential_blast_f1": blast_score,
                       "query_latency_ns": row.get("query_latency_ns"), "correct": prediction == truth})
    paired = {"both_correct": 0, "graph_only": 0, "relational_only": 0, "neither_correct": 0,
              "exact_output_agreement": 0}
    arm_counts = {arm: dict(planned=0, completed=0, failed=0, missing=0, correct=0) for arm in ARMS}
    for row in scored:
        counts = arm_counts[row["arm"]]
        counts["planned"] += 1
        counts[row["status"]] += 1
        counts["correct"] += int(row["correct"])
    for index in range(0, len(scored), 2):
        arms = {row["arm"]: row for row in scored[index:index + 2]}
        left, right = (arms[arm] for arm in ARMS)
        category = { (True, True): "both_correct", (True, False): "graph_only",
                     (False, True): "relational_only", (False, False): "neither_correct" }
        paired[category[left["correct"], right["correct"]]] += 1
        if left["status"] == right["status"] == "completed" and left["prediction"] == right["prediction"]:
            paired["exact_output_agreement"] += 1
    return {"manifest_sha256": digest(manifest), "distinct_cases": len(manifest["cases"]),
            "repetitions": manifest["repetitions"], "paired_slots": len(scored) // 2,
            "all_slots_completed": all(row["status"] == "completed" for row in scored),
            "arm_counts": arm_counts, "paired": paired, "trials": scored}


def valid_prediction(value, facts):
    if not isinstance(value, dict) or value.keys() != {"outcome", "root", "potential_blast", "candidates", "fallbacks"}:
        return False
    if value["outcome"] in ("none", "review"):
        return value["root"] is None and all(value[key] == [] for key in ("potential_blast", "candidates", "fallbacks"))
    if value["outcome"] != "root" or value["root"] not in facts["services"]:
        return False
    skills = [row[0] for row in facts["skills"]]
    for values, known in ((value["potential_blast"], facts["services"]), (value["candidates"], skills)):
        if (not isinstance(values, list) or not all(isinstance(name, str) and name in known for name in values)
                or len(values) != len(set(values))):
            return False
    fallbacks = value["fallbacks"]
    return (value["root"] not in value["potential_blast"] and isinstance(fallbacks, list)
            and all(isinstance(edge, list) and len(edge) == 2 and all(name in skills for name in edge)
                    for edge in fallbacks))


def assess_run(manifest, directory):
    path = directory / "trials.jsonl"
    raw = path.read_bytes() if path.exists() else b""
    receipt = directory / "receipt.json"
    if receipt.exists() and json.loads(receipt.read_text()) != {
        "manifest_sha256": digest(manifest), "planned": len(manifest["schedule"]),
        "trials_sha256": sha256(raw).hexdigest(),
    }:
        raise ValueError("Run receipt does not match the manifest or trial file")
    complete_lines = raw.splitlines()
    if raw and not raw.endswith(b"\n"):
        if receipt.exists():
            raise ValueError("Final trial line is incomplete")
        complete_lines = complete_lines[:-1]
    result = assess(manifest, (json.loads(line) for line in complete_lines))
    return {**result, "run_receipt_present": receipt.exists()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("freeze")
    prepare.add_argument("manifest", type=Path)
    prepare.add_argument("--seed", type=int, required=True)
    prepare.add_argument("--repetitions", type=int, default=2)
    execute = commands.add_parser("run")
    execute.add_argument("manifest", type=Path)
    execute.add_argument("directory", type=Path)
    score = commands.add_parser("assess")
    score.add_argument("manifest", type=Path)
    score.add_argument("directory", type=Path)
    score.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.command == "freeze":
        manifest = freeze(args.seed, args.repetitions)
        write_new(args.manifest, {"sha256": digest(manifest), "manifest": manifest})
        return
    manifest = load_frozen(args.manifest)
    if args.command == "run":
        run(manifest, args.directory)
        return
    report = assess_run(manifest, args.directory)
    if args.output:
        write_new(args.output, report)
    print(json.dumps({key: value for key, value in report.items() if key != "trials"}, indent=2))
    if not report["all_slots_completed"] or not report["run_receipt_present"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
