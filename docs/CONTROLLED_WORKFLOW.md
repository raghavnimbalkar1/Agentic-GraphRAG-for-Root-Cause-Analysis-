# Controlled Workflow Handoff

The operator can continue a completed diagnosis into one approved procedure and
one recovery check. Only the fresh child epoch can supply a candidate. The parent
candidate, old offer and any prior grant are never reactivated.

## Sequence

1. Load the completed parent against the original input, implementation and
   operation journal. Charge elapsed time and restore only known spent budgets.
2. Claim one child with fresh retained failure evidence and a declared Neo4j
   topology. Run the child diagnosis and commit its terminal checkpoint. The
   repair path deliberately does not attach a continuation receipt to that child.
3. Require a current screened candidate for the exact approved target and a
   current graph offer containing the exact approved skill. Inspect the selected
   owned runtime and obtain a separate, fresh observation. No model chooses a
   command or supplies operator permissions.
4. Issue a new process-local grant. Reacquire the same journal by file identity
   and commit the original trigger, parent/child thread IDs, parent receipt digest
   and child input digest before creating the request sandbox. The executor still
   requires sandbox cleanup and its own independent full-scope preflight before
   dispatching the fixed operation.
5. Only a confirmed, durably recorded operation proceeds to the separately
   approved verifier. The verifier checks fresh components, four private checkout
   confirmations around a sampled window of at least 120 seconds, and a final
   scoped graph view. It does not set graph health or infer durable defect repair.

The two stores do not share a transaction. A crash between child claim and
operation reservation consumes the claim but does not imply a repair occurred.
A crash after effect admission, including during verification, retains the
deployment barrier. There is no automatic retry, fallback or barrier release,
even after a passing recovery window. Inspection and explicit review use the
[workflow checkpoint](WORKFLOW_CHECKPOINTS.md) and [operation journal](OPERATION_JOURNAL.md)
commands. Outstanding uncertainty still requires [reconciliation](OPERATION_RECONCILIATION.md).

## Operator Invocation

Use only on the owned local simulation with automatic delivery disabled, a ready
collector, current topology/health and a current-source completed parent. Both
inputs are retained captures of observed failures. Use the journal in the
configured audit directory for the parent and the handoff. The operator must
review the approved target, skill, effect permission and transaction probe scope.

```bash
python -m simulation.controlled_workflow \
  --origin PRIVATE_ORIGIN.json --fresh PRIVATE_NEW_CAPTURE.json \
  --parent-thread PARENT_THREAD_ID --workflow-database audit/diagnostic_workflows.sqlite \
  --target APPROVED_SERVICE --skill APPROVED_SOP --permit disruption \
  --approve-continuation --approve-execution --approve-transaction-probes \
  --output NEW_PRIVATE_RESULT.json
```

This CLI uses the fixed diagnostic policy, with zero external model calls. The
library can take the existing model driver only under the existing transfer
approval checks; model use is not implied by execution or verification approval.
Neither entry point injects a fault, changes collector settings, or exposes a
repair command to the dashboard or webhook worker. The command keeps a private
result and a separate start marker. After interruption, inspect both stores
before attempting operator recovery; do not delete them to bypass review.

## Verification Scope

The integrated offline rehearsal runs real LangGraph nodes, evidence reads,
procedure binding, SQLite admission and recovery verification. It replaces the
Docker runtime, collector/graph responses, checkout I/O and elapsed clock with
local fixtures. Separate subprocess controls exit after effect admission and
during the first checkout verification. A synthetic model driver exercises the
current call ledger without any provider traffic. This is not a live recovery
trial or a new model result.

One later [live payment trial](../eval/results/verified/20261211/controlled_workflow_payment.json)
passed on `265b86f`: separate-process parent, fresh child, one approved restart,
four healthy checkout confirmations, 120.9 seconds of sampled stability and
an independent post-trial baseline check. It used the fixed policy and a
trial-specific operation journal. Broader physical and model coverage and
automatic worker/dashboard integration remain distinct acceptance gates.

The model branch also has offline integration controls through the actual
client adapter with a mocked HTTP transport. They cover a valid reply, a
provider rate limit, missing usage and a valid proposal that arrives after
its evidence expires. The last three cannot dispatch a repair. A completed
diagnostic checkpoint can therefore retain a supported historical proposal
without having a current candidate eligible for execution.

## Slow Model Responses

For an explicitly controlled model trial, the library accepts one trusted
`refresh_evidence` callback. It runs only after a completed, screened child
diagnosis with known usage that matches the exact approved target. It receives
a UTC time floor and returns one frozen retained capture. The graph export,
checkout start and every scoped component measurement must be newer than the
floor. The checkout must fail in the same way and topology, affected scope,
component state and instance identities must agree with the child diagnosis.

The callback can wait for new evidence within a 75-second cooperative bound;
this does not extend any observation's 30-second lifetime or reset any diagnostic
budget. The recheck has its existing separate read bound. It makes no model
call, cannot select a different target, and does not restore the old candidate.
Time spent writing and returning a capture counts against the lifetime of its
observations; the capture cutoff is not relabeled as the time the recheck starts.
If opted in, it is mandatory: missing, changed, unknown or expired evidence
stops the workflow with no fallback to the child bundle. The operation journal
links the child to the fresh capture and recheck report digests. The caller
must retain the sanitized capture and returned recheck receipt for audit.

The [corrected physical Groq trial](../eval/results/verified/20261211/controlled_workflow_groq_002.json)
passed this freshness gate and completed one approved restart. The independent
checkout timed out, so the result remains `not_recovered`; the successful
recheck is not end-to-end recovery acceptance.

## Payment Partition Rehearsal

Online Boutique's checkout readiness endpoint does not call payment, and checkout
holds a long-lived payment gRPC client. After the earlier trial, a separate
checkout-only restart restored a five-step mock checkout without changing the
payment process or its endpoint. This implicates the checkout client path but
does not establish that the changed address was the only cause.

The controlled Python workflow can accept a local, pre-fault
`capture_payment_endpoint(client)` snapshot for the exact
`paymentservice` / `Payment_Restart_SOP` approval. The controller checks the
owned instance, Compose bridge and address availability before it restarts
payment once and reconnects that same endpoint. An unexpected attachment,
occupied address or unconfirmed result stops the operation; no other endpoint
is detached and no automatic retry runs. The journal retains the snapshot
digest, not the address. The snapshot is not model input or a health reading;
the 30-second evidence limit and end-to-end checkout verification still apply.
This is an opt-in rehearsal path, not a change to the normal CLI or a general
network repair feature.

The [same-endpoint Groq trial](../eval/results/verified/20261211/controlled_workflow_groq_003.json)
confirmed the original address and passed the fresh-evidence gate. Checkout
still returned HTTP 500. The synchronized local error category identified a
payment gRPC lookup with no addresses. The [versioned gRPC resolver source](https://github.com/grpc/grpc-go/blob/v1.78.0/internal/resolver/dns/dns_resolver.go)
shows that a failed resolution uses exponential backoff. This is consistent
with the delayed successful checkout without another restart. The earlier
post-restart error was a timeout, so the two symptoms are not treated as
identical. The verification window remains failed, and the workflow does not
retry an already-failed checkout to manufacture recovery.

The opt-in [checkout reconnect image](../simulation/README.md#opt-in-checkout-reconnect)
treats the single-replica payment hostname as a transport dial target. The
[redial-only physical rehearsal](../eval/results/verified/20261211/checkout_reconnect_fixed_001.json)
still failed its first verification checkout: payment returned gRPC
`Unavailable` with a connection reset, rather than an empty DNS result. The
post-trial checkout succeeded without restarting checkout. The follow-up
image adds a bounded read-only check on checkout's own payment channel before
charging. It does not retry a submitted charge or change the verifier's
strict failure rule. The [provider-free follow-up](../eval/results/verified/20261211/checkout_reconnect_fixed_002.json)
passed all four verification checkouts, a 125.6-second sampled soak and a
separate post-trial checkout. Checkout was never restarted; the original
payment address was preserved. This is one physical pass on the opt-in image.
The [same-image Groq follow-up](../eval/results/verified/20261211/controlled_workflow_groq_004.json)
made one actual request. Its second request never reached Groq: offline
reconstruction measured a reservation of 8,052 tokens against the 8,000-token
local admission cap. Without a screened child proposal, the workflow did not
run the fresh recheck, dispatch a repair, or start recovery verification. The
guardian restored the original endpoint and a mock checkout passed afterward.
Shortening only the current-evidence system instructions reduced the offline
reservation below the unchanged cap without modifying the evidence or schema.
The [next bounded Groq trial](../eval/results/verified/20261211/controlled_workflow_groq_005.json)
passed on the exact same image: a screened payment proposal, fresh recheck,
one approved restart, four healthy checkout confirmations, and 121.8 seconds
of sampled stability. The 30-second evidence limit is unchanged. This is
one operator-controlled live scenario, not general model or worker acceptance.

## Broader Live Checks

The [December 12 two-case batch](../eval/results/verified/20261212/m5_payment_repeat_redis.json)
retained a payment repeat that stopped before the restart and a passing Redis
case. Redis used a real failed cart write and a measured temporary memory cap,
not an injector-provided alert. The model proposed Redis resource pressure;
the operator-approved graph choice was `Redis_Restart_SOP`. Four successful
checkouts and a 125.4-second sampled stability window followed the one restart.
No key flush, guardian configuration reset or automatic delivery occurred.

Payment's new diagnosis and recheck passed, but the controller refused its
payment endpoint preflight before dispatch. The recorded reason does not
identify the failing subcheck. The later checkout followed guardian
restoration and is not an agent recovery confirmation.

New pre-dispatch refusals keep the workflow reason
`payment_endpoint_preflight_failed` and add a fixed
`operation.payment_endpoint_failure` category to the handoff and the journal
receipt (available via `operation_review show --include-receipt`). This
distinguishes an occupied original address, a payment endpoint still attached,
an invalid network or inventory, and a failed Docker inspection. It retains no
raw Docker exception or address. The attempt remains `not_dispatched` and the
review barrier stays in place. The category applies only to new receipts; the
exact cause of the December 12 refusal is still unknown.

The [new diagnostic repeat](../eval/results/verified/20261212/m5_payment_diagnostic_repeat.json)
passed without triggering a refusal. The earlier failure stays in the batch
record. The read-only dashboard view summarizes the default journal, but
does not read isolated trial journals or initiate review, cleanup, or repair.

The updated legacy alert API and this controlled workflow now honor a shared
local deployment guard. A worker interruption blocks a controlled handoff;
an outstanding controlled attempt blocks a new worker run. This does not
route alerts into the adaptive workflow or enable automatic delivery. See
[alert worker integration](OPERATION_JOURNAL.md#alert-worker-integration) for
the hold and local review behavior.
