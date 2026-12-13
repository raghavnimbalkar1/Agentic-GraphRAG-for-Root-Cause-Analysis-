"""Compare read-only Neo4j and SQLite retrieval over the exact same fixture facts."""

import argparse
import json
import platform
import sqlite3
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns
from urllib.parse import urlsplit

from eval import m6_representation_pilot as pilot
from eval.representation import GRAPH, RELATIONAL, open_arm, retrieve, validate_facts
from eval.shadow_replay import _write_new


def canonical_facts(facts):
    validate_facts(facts)
    return {"services": sorted(facts["services"]), "edges": sorted(list(edge) for edge in facts["edges"]),
            "skills": sorted([name, condition, risk, sorted(targets)] for name, condition, risk, targets in facts["skills"]),
            "fallbacks": sorted(list(edge) for edge in facts["fallbacks"])}


class Neo4jRetrieval:
    """Read only service names, declared edges and the catalog retrieval projection."""

    def __init__(self, transaction):
        self.transaction = transaction

    def _query(self, statement, **params):
        return [dict(record) for record in self.transaction.run(statement, **params)]

    def facts(self):
        services = self._query("MATCH (s:Service) RETURN s.name AS name LIMIT 13")
        edges = self._query("""MATCH (a:Service)-[:DEPENDS_ON]->(b:Service)
                            RETURN [a.name, b.name] AS edge LIMIT 17""")
        skills = self._query("""MATCH (k:Skill) OPTIONAL MATCH (k)-[:APPLIES_TO]->(s:Service)
                            RETURN k.name AS name, k.trigger_condition AS condition, k.risk_level AS risk,
                            collect(s.name) AS targets LIMIT 16""")
        fallbacks = self._query("""MATCH (a:Skill)-[:NEXT_IF_FAIL]->(b:Skill)
                               RETURN [a.name, b.name] AS edge LIMIT 2""")
        return canonical_facts({"services": [row["name"] for row in services], "edges": [row["edge"] for row in edges],
            "skills": [[row[key] for key in ("name", "condition", "risk", "targets")] for row in skills],
            "fallbacks": [row["edge"] for row in fallbacks]})

    def dependencies(self, service):
        return {row["name"] for row in self._query("""
            MATCH (start:Service {name:$service})-[:DEPENDS_ON*1..11]->(other:Service)
            WHERE start <> other RETURN DISTINCT other.name AS name""", service=service)}

    def dependents(self, service):
        return {row["name"] for row in self._query("""
            MATCH (start:Service {name:$service})<-[:DEPENDS_ON*1..11]-(other:Service)
            WHERE start <> other RETURN DISTINCT other.name AS name""", service=service)}

    def candidates(self, target, condition):
        return [(row["name"], row["risk"]) for row in self._query("""
            MATCH (k:Skill)-[:APPLIES_TO]->(:Service {name:$target})
            WHERE k.trigger_condition = $condition
            RETURN k.name AS name, k.risk_level AS risk""", target=target, condition=condition)]

    def fallbacks(self, name, target):
        return [(name, row["child"]) for row in self._query("""
            MATCH (:Skill {name:$name})-[:NEXT_IF_FAIL]->(next:Skill)-[:APPLIES_TO]->(:Service {name:$target})
            RETURN next.name AS child""", name=name, target=target)]


def compare(manifest, graph, destination, *, server_version):
    expected_facts = canonical_facts(manifest["facts"])
    destination.mkdir(parents=True, mode=0o700, exist_ok=False)
    binding = {"fixture_manifest_sha256": pilot.digest(manifest), "facts_sha256": pilot.digest(expected_facts),
        "backend_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(), "neo4j_version": server_version,
        "neo4j_driver": version("neo4j"), "sqlite_version": sqlite3.sqlite_version, "python": platform.python_version()}
    _write_new(destination / "study.json", binding)
    before = graph.facts()
    if before != expected_facts:
        _write_new(destination / "preflight-refusal.json", {"reason": "different_retrieval_facts",
            "neo4j_facts_sha256": pilot.digest(before), "completed_slots": 0})
        raise ValueError("Neo4j retrieval facts differ from the frozen reference; no trials ran")
    rows = []
    with open_arm(RELATIONAL, expected_facts) as relational:
        backends = {GRAPH: graph, RELATIONAL: relational}
        for slot in manifest["schedule"]:
            inputs = manifest["cases"][slot["case_id"]]["input"]
            try:
                start = perf_counter_ns()
                prediction = retrieve(backends[slot["arm"]], expected_facts["services"], inputs)
                row = {**slot, "status": "completed", "prediction": prediction, "query_latency_ns": perf_counter_ns() - start}
            except Exception as error:
                row = {**slot, "status": "failed", "error_kind": type(error).__name__}
            _write_new(destination / "trials" / f"{len(rows) + 1:03}.json", row)
            rows.append(row)
    after_matched = graph.facts() == expected_facts
    scored = pilot.assess(manifest, rows)
    kinds = {GRAPH: "neo4j-cypher", RELATIONAL: "sqlite-relational"}
    summary = {**binding, "schema_version": 1, "kind": "m6-live-neo4j-retrieval-pilot",
        "scope": "reviewed-live-catalog-and-synthetic-component-statuses", "facts_matched_before_and_after": after_matched,
        "distinct_cases": scored["distinct_cases"], "paired_slots": scored["paired_slots"], "repetitions": scored["repetitions"],
        "all_slots_completed": scored["all_slots_completed"], "paired": scored["paired"],
        "arm_counts": {kinds[arm]: values for arm, values in scored["arm_counts"].items()},
        "trial_ledger_sha256": pilot.digest(rows), "new_model_calls": 0, "live_component_health_used": False,
        "held_out": False, "writes_to_neo4j": False, "timing_comparability_established": False,
        "execution_authorized": False}
    _write_new(destination / "summary.json", summary)
    return summary


def run(output, *, seed, repetitions):
    from neo4j import READ_ACCESS, GraphDatabase

    from core.config import settings

    endpoint = urlsplit(settings.neo4j_uri)
    if endpoint.scheme != "bolt" or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("This study only opens a local direct Neo4j connection")
    manifest = pilot.freeze(seed, repetitions)
    with GraphDatabase.driver(settings.neo4j_uri, auth=settings.neo4j_auth, connection_timeout=5) as driver:
        server = driver.get_server_info().agent
        with driver.session(default_access_mode=READ_ACCESS, database="neo4j") as session:
            with session.begin_transaction(timeout=45) as transaction:
                return compare(manifest, Neo4jRetrieval(transaction), output, server_version=server)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--repetitions", type=int, default=2)
    args = parser.parse_args()
    result = run(args.output, seed=args.seed, repetitions=args.repetitions)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["all_slots_completed"] and result["facts_matched_before_and_after"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
