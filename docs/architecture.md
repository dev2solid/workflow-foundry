# Architecture and failure model

The planner and executor are separate. `plan.py` defines the intermediate
representation and validates capabilities, field shapes, typed dependencies, retry
budgets, mandatory publication approvals, unique IDs, and acyclicity. It emits a
stable topological order. `live.py` can ask a model to propose that same IR; it cannot
bypass validation. `runtime.py` executes only registered local operations.

## Persistence

Runs store a canonical plan, plan hash, and input snapshot. Tasks store state,
attempts, output, last error, and retry time. Approvals store a digest of dependency
outputs. Artifacts and audit events live in the same database.

A tick starts `BEGIN IMMEDIATE`, reads current state, executes ready tasks, and commits.
The single SQLite writer lock prevents concurrent ticks from observing a task as
pending and both publishing it. Each operation uses a savepoint: handled failures
roll back operation effects before persisting retry/failure state. An unexpected
exception rolls back the whole tick, including any local artifact and checkpoint.
This is intentionally suitable only for short local operations. Network calls must
not be added inside this transaction without redesigning the execution boundary.

## State machine

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> waiting: approval required
    waiting --> pending: matching input approved
    pending --> completed: operation succeeds
    pending --> retrying: transient error, budget remains
    retrying --> completed: due retry succeeds
    retrying --> failed: budget exhausted
    pending --> failed: permanent error
    failed --> pending: explicit manual retry
```

`waiting` is rechecked against the current dependency-input digest at execution. The
stored approval is not a blanket authorization for any future report. Completed
tasks are skipped. Failed ancestors leave dependents pending; run-level status
prioritizes failure so a stalled run is not mistaken for completion.

The demo closes its first runtime after the synthetic failure, advances an injected
clock by two seconds, and opens a new runtime connection. It then demonstrates an
approval pause, scripted demo approval, completion, and a no-op repeated tick.

## Tests and deliberate omissions

Tests cover approval before effects, idempotent completed ticks, backoff across a
reopened database, exhausted retries and manual recovery, rollback after an artifact
insert but before checkpoint, changed approval inputs, capability escapes, cycles,
wrong edge types, malformed inputs, plan-hash mismatch, and AI-output validation.

This prototype has no leases, distributed worker pool, cancellation, compensation,
external outbox, authentication, or automatic retry daemon. A next version should
add an outbox-backed external operator with fault-injection tests for every crash
window, then a lease-based worker system. Stronger persistence claims should follow
those tests rather than precede them.
