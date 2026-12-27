# Presenting Agentic GraphRAG

Use the **live dashboard for what is happening now** and the **archived
walkthrough for a complete incident with real Groq and recovery evidence**.
This is the recommended demo. Neither part needs a ChatGPT login or a Codex
session. The live portion needs Docker; the saved walkthrough needs only a
browser. No fault injection, automatic delivery, or repair is required on stage.

## Before The Presentation

From the project root, use the branch containing this guide. Check the branch
with `git status --short --branch`. Do not switch branches or update dependencies
right before your slot. Keep `.env`, the `audit` directory, and existing Docker
volumes intact. Do not share a terminal showing credentials or raw incident data.

### 1. Prepare Your Offline Backup First

```bash
python3 -m scripts.presentation replay --output output/presentation/rca-replay.html
open output/presentation/rca-replay.html
```

On a system without `open`, open the HTML from the file manager. The generator
uses Python's standard library and the repo's sanitized result files. After
generation, the HTML is self-contained: it displays without the repository,
internet, Docker, or an account. Its source links need internet only if clicked.
The generator refuses to overwrite an existing file; use a new filename when
regenerating. Save it somewhere accessible before screen sharing. It is an
archived evidence replay, not a new incident or a new model call.

### 2. Bring Up The Live Workspace

Start or resume Docker Desktop. If this machine already has the project running,
inspect the services first. Reuse them; do not recreate the deployment to demo.

```bash
docker compose ps
docker compose -f simulation/docker-compose.yml ps
```

For a fresh checkout of the repo, use the [setup steps](../README.md#quick-start)
first. For an existing configured checkout whose services are stopped, these
commands start Neo4j and the standard Boutique deployment:

```bash
docker compose up -d --wait --wait-timeout 180 neo4j
docker compose -f simulation/docker-compose.yml up -d --wait --wait-timeout 300
```

If you previously used the opt-in checkout image, use your existing Compose
invocation and [image configuration](../simulation/README.md#opt-in-checkout-reconnect)
instead. The replay records a trial on that opt-in image; the live healthy
baseline does not depend on reenacting that exact deployment. If the graph is
new and empty, initialize the maintained catalog once using `python -m
graph.scripts.init_graph` after activating the environment. For an existing
graph, use `python -m graph.scripts.init_graph --verify-only`.

In separate terminals from the project root, reuse existing processes or launch:

```bash
.venv/bin/python -m simulation.telemetry_collector --observe-only --record-evidence
```

```bash
.venv/bin/streamlit run dashboard/app.py --server.address 127.0.0.1
```

The API worker is **not required** for this observe-only demo. Do not click the
fault controls in Incident console, start a second collector, or remove the
`--observe-only` flag. The collector will keep Neo4j and the dashboard current.

### 3. Verify, Then Open The Tabs

```bash
.venv/bin/python -m scripts.presentation baseline \
  --output "output/presentation/baseline-$(date +%Y%m%d-%H%M%S)"
```

The command checks owned containers and Neo4j, requires an observe-only collector
with evidence retention, and then attempts one private mock checkout. A pass
shows `passed: true`, `matched_fresh_component_services: 12` and
`fresh_retained_healthy_checkout: true`. The checkout and component samples must
match SQLite and be **less than 30 seconds old**. The two JSON files record the
environment and readiness; they are local run artifacts. A pass is a snapshot,
so run it again just before the presentation with a new output directory.

If a continuous `simulation.symptom_monitor` is already running, add
`--use-monitor`. The check waits up to 45 seconds for its retained observations
without starting a second monitor or weakening the 30-second freshness check.

Open [storefront](http://127.0.0.1:8080), [Overview](http://127.0.0.1:8501),
[Transaction symptoms](http://127.0.0.1:8501/transactions),
[Dual graph](http://127.0.0.1:8501/graphs), and your local replay file. You can
show [Neo4j Browser](http://localhost:7474) as an optional fifth live view.
If your time is short, show Overview, Dual graph, and the archived walkthrough.

For an optional code-level rehearsal without Docker or Groq, run:

```bash
.venv/bin/python -m pytest -q \
  tests/test_controlled_workflow.py::test_completed_parent_through_fresh_child_effect_and_recovery
```

It runs the workflow, binding and verification code with mocked container and
checkout I/O. Present it as a regression test, not as a live fault or a model run.

## 10–15 Minute Run Of Show

| Time | Show | Say |
| --- | --- | --- |
| 0:00–1:00 | Title and live storefront | “A ready container is not the same as a working checkout. This project investigates and verifies these failures across a service graph.” |
| 1:00–3:00 | Overview and Transaction symptoms | Point to the current checkout, measurement age, and observe-only state. The collector observes; the fault injector does not provide the root answer. |
| 3:00–5:00 | Dual graph | One Neo4j database holds two logical graphs. `DEPENDS_ON` gives investigation paths and potential impact; `APPLIES_TO` limits which procedures are candidates. `NEXT_IF_FAIL` is an explicit catalog edge, not permission to retry a controlled effect. |
| 5:00–9:00 | Offline walkthrough, **Payment** | Call it an archive before showing it. Walk from healthy checkout to observed failures, Groq's screened proposal, fresher evidence, one operator-approved SOP, and four successful checkouts around the sampled window. |
| 9:00–11:00 | **Failed run** and **Evaluation** | Show that the earlier restart left checkout failing. Then show the fixed policy beating Groq on the matched synthetic controls. Say what the data does and does not prove. |
| 11:00–15:00 | Questions and next step | Explain why action permission is separate from diagnosis, what a timeout does, and why the independent physical pilot is still open. |

Optional graph queries (read-only):

```cypher
MATCH p=(a:Service {name:'frontend'})-[:DEPENDS_ON*1..4]->(b:Service {name:'redis-cart'})
RETURN p LIMIT 5;
```

```cypher
MATCH p=(:Skill)-[:APPLIES_TO]->(:Service {name:'paymentservice'}) RETURN p;
```

The modeled blast radius is **potential dependency exposure**. It is not the
count of users affected or evidence of service-to-service causality.

## Slides And Questions

Use five slides: problem and checkout symptom; dual-graph architecture and
trusted execution boundary; incident sequence with observations at each step;
matched outcomes and the failed checkout; limitations and next study. Keep the
review paper separate from the results: the review establishes the literature
gap and design; the implementation paper documents the methods, evidence and
negative results. The [journal study plan](JOURNAL_STUDY_PLAN.md) gives the
measurement definitions and figure requirements.

- **“Is it just if–else?”** Topology traversal, evidence screening, effect
  permissions and the verifier are deterministic. The model can request bounded
  evidence, propose a root, or abstain. In the archived M5 payment trial it
  proposed the target; the operator approved the SOP. Do not call that model SOP
  selection or unattended recovery. Earlier bounded legacy trials are separate.
- **“Did Groq improve accuracy?”** Not on these M6 synthetic controls. The first
  matched comparison recorded 12/12 fixed passes and 8/12 Groq passes, with one
  incomplete pair. The follow-up was 3/3 versus 2/3. Do not pool the two studies.
- **“What happens if the model is wrong?”** A proposal may be rejected or expire.
  It cannot write a command, pick a target outside authorization, or waive the
  independent 30-second check. A valid approved action can still fail; that is why
  the verifier tests checkout and retains the unsuccessful outcome.
- **“Is 121.8 seconds MTTR?”** No. It is sampled stability in one passing trial.
  Fault-to-detection, model time, first recovery and verification end are
  different endpoints. It does not establish that the defect cannot recur.
- **“Can this work on any application?”** The registry, dependency graph,
  evidence adapters, procedure catalog and transaction checks are onboarding
  seams. The live evidence is local Online Boutique. Transfer and scale need a
  second live deployment and controlled measurement.
- **“Does it need ChatGPT Plus?”** No. The local app and replay do not. An
  optional real model call uses your separately configured Groq account and
  quota. Model configuration displayed on the dashboard does not prove a call.

## If Something Fails

| Symptom | What to do |
| --- | --- |
| Docker paused, no disk space, images not ready | Resume Docker if possible. Do not prune data, pull a new stack, or troubleshoot on stage. Open the offline walkthrough and state which live step was unavailable. |
| Dashboard says unknown or stale | Check the collector terminal and Neo4j. A green home page alone is not a checkout result. Use the replay if the baseline will not pass. |
| Probe reports that a monitor already owns the audit directory | Re-run with `--use-monitor` and a new output directory. Don't stop a process you didn't start just to pass the check. |
| Dashboard port in use | Reuse the correct running dashboard or add `--server.port 8502` when starting your own process and use port 8502 in the tabs. |
| Mentor requests a new Groq call | Optional `python -m scripts.check_llm` runs one synthetic provider check. It is neither the recovery path nor needed for the presentation. Run it only if you approve the request and have a working key and quota. |
| Mentor requests a new live repair | Show the labeled archived trial unless a separate bounded rehearsal has been prepared. Use the [controlled workflow](CONTROLLED_WORKFLOW.md) for rehearsals. Don't turn on automatic delivery or repeat a refused repair on stage. |

Stop only the processes you started (Ctrl+C in their terminals). Leave shared
containers and volumes alone. Keeping the storefront open does not run repairs.

## Evidence And Current Scope

- [Passing Groq payment trial](../eval/results/verified/20261211/controlled_workflow_groq_005.json)
  and [failed checkout after restart](../eval/results/verified/20261211/controlled_workflow_groq_002.json).
- [Redis physical trial and payment repeat failure](../eval/results/verified/20261212/m5_payment_repeat_redis.json).
- [Frozen M6 diagnosis comparison](../eval/results/verified/20261213/m6_groq_diagnosis_v1.json),
  [follow-up](../eval/results/verified/20261217/m6_groq_abstention_regression_v1.json), and
  [independent physical-study gate](M6_STUDY_ACCEPTANCE.md).
- [SOP catalog](SOP_CATALOG.md), [architecture](ARCHITECTURE.md), and
  [what is agentic](AGENTIC_SCOPE.md).

The current prototype is ready for this live-baseline-plus-replay demonstration.
That is not a claim that M6 is complete, that a fresh fault always recovers, or
that the system is ready for production.
