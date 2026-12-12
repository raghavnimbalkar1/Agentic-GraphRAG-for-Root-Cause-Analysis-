# M5 Acceptance

Scope: restart-safe admission and explicit reconciliation on one trusted local
host. M5 does not require distributed locking, adaptive unattended repair,
repeatable model superiority, or an exactly-once claim. Those are separate
deployment and study questions.

| Gate | Evidence | Status |
| --- | --- | --- |
| Known diagnostic history can continue within the original budget; unknown provider use cannot be replayed | [Checkpoint](WORKFLOW_CHECKPOINTS.md) and [continuation](DIAGNOSTIC_CONTINUATION.md) controls | Offline verified |
| New work cannot bypass an active or uncertain writer; duplicate IDs cannot repeat repair | [Loopback worker process tests](OPERATION_JOURNAL.md#verification-scope) | Five process boundaries verified with simulated effects |
| Report, API and console distinguish an unresolved hold from a completed repair | [Worker integration](OPERATION_JOURNAL.md#alert-worker-integration) and console regressions | Offline verified |
| Legacy worker bounds waiting and admission of new work | Queue, model and SOP budget regressions | Offline verified |
| Restart after a real effect during verification cannot repeat the effect | [Physical Redis record](../eval/results/verified/20261212/m5_redis_worker_interruption.json) | One physical boundary verified |
| Restart after a real effect with no controller acknowledgement cannot repeat the effect | [Physical Redis pre-acknowledgement record](../eval/results/verified/20261212/m5-closure/redis_before_ack.json) | Passed: one restart, both alerts denied, review retained |
| Exact owned request orphan can be removed at most once while preserving the deployment barrier | [Operator cleanup](REQUEST_SANDBOX_CLEANUP.md) tests and [physical stopped fixture](../eval/results/verified/20261212/m5-closure/orphan_cleanup.json) | Passed: one removal, second request denied, barrier retained |

**Accepted for the documented single-host, operator-reviewed scope.** The two
closure trials used `8f31440` and made no provider calls. Automatic delivery
remained disabled. Checkout and the 12-service baseline passed independently
after replay was denied. Additional physical boundaries beyond these
rehearsals are not claimed.

## Worker Bounds

The legacy HTTP worker admits at most four distinct active or queued jobs per
process. Existing matching claims still deduplicate. HTTP 503 from a full queue
is retryable because the incoming ID has not been claimed. A claimed incident
that waits 30 seconds for the execution slot returns HTTP 409 and is not
automatically replayed. Direct scripted evaluations that bypass the HTTP worker
are outside this queue contract.

Once the worker starts handling an incident, a 180-second cooperative work
budget limits admission of model requests, retries and new SOP execution.
The budget does not shorten the 30-second controlled evidence freshness limit.
An external operation already underway is not remotely cancelled. The worker
keeps its local lock until the operation returns or the process stops; time
outs, partial reports and process loss do not turn uncertainty into permission.

Passing this matrix does not substitute for a separate release or study gate.
A failed harness is not a failed repair if nothing dispatched, but stays a failed trial.
Retain stage, effect count, restoration and provenance for each physical check.
