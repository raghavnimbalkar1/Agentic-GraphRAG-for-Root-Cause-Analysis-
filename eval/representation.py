"""Read-only, equal-knowledge graph and relational retrieval arms."""

import sqlite3
from contextlib import closing, contextmanager

import networkx as nx

GRAPH = "property-graph"
RELATIONAL = "sqlite-relational"
ARMS = (GRAPH, RELATIONAL)
RISK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


def validate_facts(facts):
    services = set(facts["services"])
    names = {name for name, _, _, _ in facts["skills"]}
    if len(services) != len(facts["services"]) or len(names) != len(facts["skills"]) or services & names:
        raise ValueError("Duplicate or overlapping fact identities")
    for name, condition, risk, targets in facts["skills"]:
        if not name or not condition or risk not in RISK or not targets or set(targets) - services:
            raise ValueError("Invalid skill facts")
        if len(targets) != len(set(targets)):
            raise ValueError("Duplicate applicability")
    for edges, scope in ((facts["edges"], services), (facts["fallbacks"], names)):
        pairs = {tuple(edge) for edge in edges}
        if len(pairs) != len(edges) or any(left not in scope or right not in scope for left, right in pairs):
            raise ValueError("Invalid relation facts")


class PropertyGraph:
    def __init__(self, facts):
        self.topology = nx.DiGraph()
        self.topology.add_nodes_from(facts["services"])
        self.topology.add_edges_from(facts["edges"])
        self.catalog = nx.DiGraph()
        for name, condition, risk, targets in facts["skills"]:
            self.catalog.add_node(name, condition=condition, risk=risk)
            self.catalog.add_edges_from((name, target, {"relation": "applies"}) for target in targets)
        self.catalog.add_edges_from((a, b, {"relation": "fallback"}) for a, b in facts["fallbacks"])

    def dependencies(self, service):
        return nx.descendants(self.topology, service)

    def dependents(self, service):
        return nx.ancestors(self.topology, service)

    def candidates(self, target, condition):
        if target not in self.catalog:
            return []
        return [(name, self.catalog.nodes[name]["risk"]) for name in self.catalog.predecessors(target)
                if self.catalog.nodes[name].get("condition") == condition]

    def fallbacks(self, name, target):
        return [(name, child) for child, edge in self.catalog[name].items()
                if edge["relation"] == "fallback" and self.catalog.has_edge(child, target)]


class Relational:
    def __init__(self, connection, facts):
        self.connection = connection
        connection.executescript("""
            CREATE TABLE dependency (service TEXT, dependency TEXT, PRIMARY KEY(service, dependency));
            CREATE INDEX reverse_dependency ON dependency(dependency);
            CREATE TABLE skill (name TEXT PRIMARY KEY, condition TEXT, risk TEXT);
            CREATE TABLE applies (name TEXT, target TEXT, PRIMARY KEY(name, target));
            CREATE INDEX applies_target ON applies(target);
            CREATE TABLE fallback (name TEXT, next TEXT, PRIMARY KEY(name, next));
        """)
        connection.executemany("INSERT INTO dependency VALUES (?, ?)", facts["edges"])
        connection.executemany("INSERT INTO skill VALUES (?, ?, ?)",
                               ((name, condition, risk) for name, condition, risk, _ in facts["skills"]))
        connection.executemany("INSERT INTO applies VALUES (?, ?)",
                               ((name, target) for name, _, _, targets in facts["skills"] for target in targets))
        connection.executemany("INSERT INTO fallback VALUES (?, ?)", facts["fallbacks"])
        connection.execute("PRAGMA query_only = ON")

    def _reach(self, service, *, reverse=False):
        left, right = ("dependency", "service") if reverse else ("service", "dependency")
        rows = self.connection.execute(f"""
            WITH RECURSIVE reachable(name) AS (
                SELECT ?
                UNION
                SELECT edge.{right} FROM dependency AS edge JOIN reachable ON edge.{left} = reachable.name
            ) SELECT name FROM reachable WHERE name <> ?
        """, (service, service))
        return {row[0] for row in rows}

    def dependencies(self, service):
        return self._reach(service)

    def dependents(self, service):
        return self._reach(service, reverse=True)

    def candidates(self, target, condition):
        return self.connection.execute(
            "SELECT skill.name, skill.risk FROM applies JOIN skill USING (name)"
            " WHERE applies.target = ? AND skill.condition = ?", (target, condition)
        ).fetchall()

    def fallbacks(self, name, target):
        return self.connection.execute(
            "SELECT fallback.name, fallback.next FROM fallback JOIN applies ON fallback.next = applies.name"
            " WHERE fallback.name = ? AND applies.target = ?", (name, target)
        ).fetchall()


@contextmanager
def open_arm(arm, facts):
    validate_facts(facts)
    if arm == GRAPH:
        yield PropertyGraph(facts)
    elif arm == RELATIONAL:
        with closing(sqlite3.connect(":memory:")) as connection:
            yield Relational(connection, facts)
    else:
        raise ValueError("Unknown representation arm")


def retrieve(backend, services, case):
    """Shared decision contract, independent of storage and without authorization."""
    name, observations, ages = case["alert_service"], case["observations"], case["age_seconds"]
    if name not in services:
        raise ValueError("Unknown alert service")
    empty = {"root": None, "potential_blast": [], "candidates": [], "fallbacks": []}
    if any(service not in observations or observations[service] == "UNKNOWN"
           or service not in ages or not 0 <= ages[service] <= 30 for service in services):
        return {**empty, "outcome": "review"}
    unhealthy = {service for service in {name} | backend.dependencies(name) if observations[service] != "HEALTHY"}
    if not unhealthy:
        return {**empty, "outcome": "none"}
    roots = {service for service in unhealthy if not (backend.dependencies(service) & unhealthy)}
    if len(roots) != 1:
        return {**empty, "outcome": "review"}
    root = next(iter(roots))
    candidates = [name for name, risk in sorted(
        backend.candidates(root, observations[root]), key=lambda row: (RISK[row[1]], row[0])
    )]
    return {"outcome": "root", "root": root, "potential_blast": sorted(backend.dependents(root)),
            "candidates": candidates,
            "fallbacks": sorted([list(edge) for candidate in candidates for edge in backend.fallbacks(candidate, root)])}
