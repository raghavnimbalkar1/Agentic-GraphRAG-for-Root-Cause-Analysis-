# M6 Representation Pilot

This offline development pilot addresses the `representation` comparison:
RQ1 in the revised review paper and RQ4 in the journal study plan. It asks
whether two representations return the same answer when neither arm gets
additional domain knowledge or a different decision rule.

## Frozen Inputs And Arms

| Arm | Representation | Queries |
| --- | --- | --- |
| Property graph | Two local NetworkX directed graphs | Dependency reachability, reverse reachability, skill applicability and explicit fallback edges |
| Relational | In-memory SQLite tables and indexes | Recursive CTE reachability and indexed joins for applicability and fallback |

Both ingest the same 12 services, 16 dependencies, 15 skill names, trigger
conditions, legacy risk labels, 19 applicability bindings and one fallback
edge. The reviewed [retrieval projection](../eval/fixtures/representation_catalog.json)
comes from the [seed catalog](../graph/cypher/service_topology.cypher). It omits
script bodies, execution policies and permissions. A returned name or fallback
edge is a retrieval result, never approval to execute it.

Both arms apply the same rules to an alert service and a complete status/age
snapshot. Unknown or stale evidence requires review. Healthy or only unrelated
faults return no root. Multiple independent unhealthy roots require review.
For a unique root, the answer includes its reachable dependents, ranked exact
trigger matches and their direct applicable fallback edges. Potential blast is
structural, not measured application impact. Reachability is not a replica of
production Neo4j's bounded query semantics; this pilot covers the public fixture
topology, not arbitrary graph shapes.

## Freeze, Run And Score

```bash
mkdir -p output/m6
python -m eval.m6_representation_pilot freeze output/m6/manifest.json --seed 613 --repetitions 2
python -m eval.m6_representation_pilot run output/m6/manifest.json output/m6/run
python -m eval.m6_representation_pilot assess output/m6/manifest.json output/m6/run --output output/m6/assessment.json
```

Use the development dependencies. The manifest binds inputs, reviewed labels,
source hashes, versions, randomized case order and alternating arm order.
The runner supplies only the facts and observation inputs, not the answer
key, to the retrieval code. Each trial slot identifies the same input hash
for both arms. The runner will not overwrite an existing run. The assessor
checks the receipt and trial hash, rejects duplicate or changed slots, and
keeps failures and unrecorded slots in the planned denominator. A partial
run is not accepted as complete. Report timing excludes each backend's
construction and is retained for diagnostics only; no speed claim follows.

## First Development Result

The [sanitized summary](../eval/results/verified/20261213/m6_representation_pilot_v1.json)
covers 22 public fixtures (17 positive and five negative), each repeated twice.
Both arms matched the reviewed output in **44 of 44 pairs**. All 88 trial slots
completed; neither arm had a uniquely correct result. Repetitions check
repeatability and arm order, not 44 independent scenarios. No model call,
Neo4j connection, Docker operation or repair was needed.

The result establishes parity for the shared policy on these fixtures. It
does not show that graph storage improves accuracy or speed, and it says
nothing about planner behavior, actual blast, application recovery or runtime
scale. Do not promote this public development set into a held-out study.

## Read-Only Neo4j Follow-Up

The [December 13 Neo4j run](../eval/results/verified/20261213/m6_neo4j_representation_v1.json)
repeated the same 44 pairs against the running Neo4j 5.18.1 database and the
SQLite reference. Before any trial, it matched service names, declared edges,
trigger/risk metadata, applicability and fallback relations against the frozen
fixture. It checked the same projection again after the trials. All 44 pairs
agreed exactly; neither arm had a failure or a missing slot. No Cypher write,
model call, or live health status was used. The synthetic observations and
decision policy were shared; only the retrieval backend changed.

```bash
python -m eval.m6_neo4j_representation --seed 613 --repetitions 2 \
  --output output/research-notes/NEW_NEO4J_REPRESENTATION_RUN
```

The Cypher arm runs the comparison's reachability and catalog queries, not
the entire production RCA flow. Query timings include local Bolt overhead on
one arm and an in-process connection on the other; no speed claim follows.
This leaves matched updates and independently reviewed cases open. The larger
deployment and scaling study is tracked under M7.
