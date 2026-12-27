"""No Neo4j socket is required to validate the frozen comparison contract."""

import pytest

from eval import m6_representation_pilot as pilot
from eval.m6_neo4j_representation import canonical_facts, compare
from eval.representation import PropertyGraph


class ReadOnlyFixture(PropertyGraph):
    def __init__(self, facts, *, drift=False):
        super().__init__(facts)
        self.snapshot = canonical_facts(facts)
        self.drift = drift
        self.reads = 0

    def facts(self):
        self.reads += 1
        return {**self.snapshot, "fallbacks": []} if self.drift and self.reads == 2 else self.snapshot


def test_neo4j_comparator_keeps_the_frozen_pairs(tmp_path):
    manifest = pilot.freeze(613, 2)
    graph = ReadOnlyFixture(manifest["facts"])
    output = tmp_path / "run"
    report = compare(manifest, graph, output, server_version="mock")
    assert report["paired"]["both_correct"] == 44 and report["facts_matched_before_and_after"]
    assert graph.reads == 2 and len(list((output / "trials").glob("*.json"))) == 88
    assert not report["writes_to_neo4j"] and not report["live_component_health_used"]


def test_catalog_differences_prevent_a_matched_comparison(tmp_path):
    manifest = pilot.freeze(613, 1)
    first = tmp_path / "before"
    graph = ReadOnlyFixture({**manifest["facts"], "fallbacks": []})
    with pytest.raises(ValueError, match="differ from the frozen reference"):
        compare(manifest, graph, first, server_version="mock")
    assert (first / "preflight-refusal.json").is_file() and not (first / "trials").exists()
    graph = ReadOnlyFixture(manifest["facts"], drift=True)
    second = compare(manifest, graph, tmp_path / "after", server_version="mock")
    assert not second["facts_matched_before_and_after"]
