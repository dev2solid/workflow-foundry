# Workflow Foundry

**A model can propose a workflow. The runtime decides what can execute.**

Turn a bounded request into a validated DAG, run it against local ticket data,
recover from a failure, and stop at an approval boundary before creating the final
artifact. State survives process restarts; completed work is not repeated.

**Python 3.11+ · SQLite checkpoints · zero runtime dependencies · optional AI planner**

## Try the complete lifecycle

```bash
git clone https://github.com/dev2solid/workflow-foundry.git
cd workflow-foundry
python3 -m workflow_foundry demo --out runs/demo
python3 -m unittest discover -s tests -v
```

```text
Compiled → transient failure → reopened checkpoint → approval pause → one local artifact
```

The demo uses a virtual clock, a synthetic first-attempt outage, and explicitly
scripted approval of a fictional report. It closes and reopens the database to
exercise recovery. Open the numbered JSON checkpoints and `report.txt` in `runs/demo`.
There are no model calls, messages, external publishing, or real tickets in the demo.

## Plan, inspect, execute

```bash
python3 -m workflow_foundry compile \
  "summarize tickets with priority at least 3, draft a report, ask for approval, publish" \
  --out runs/plan.json

python3 -m workflow_foundry start --plan runs/plan.json --input examples/tickets.json
```

The first command creates an inspectable plan. The second prints a run ID and stops
with `waiting` status. Inspect the `draft` task's output, then approve that specific
run and task:

```bash
python3 -m workflow_foundry status RUN_ID
python3 -m workflow_foundry approve RUN_ID publish
python3 -m workflow_foundry resume RUN_ID
```

`publish` means inserting a report artifact into the local SQLite database. It does
not upload anything or send email. The demo exports that artifact to a text file.

## Optional AI planning

The offline compiler intentionally supports the exact sentence structure above,
case-insensitively, with priority 1–5. Unknown requests fail instead of being silently
mapped to an unrelated workflow. For freer wording within the same capabilities,
set `OPENAI_API_KEY` and choose a model your account supports:

```bash
python3 -m workflow_foundry compile \
  "Make a report of tickets at priority four or higher; have me approve before saving it" \
  --model YOUR_MODEL_ID --out runs/ai-plan.json
```

This makes one paid OpenAI Responses API call with `store: false`. The model can
propose only the bounded local operators below. Its output must pass the same
schema, type, capability, cycle, and approval validation as hand-written plans.
A valid plan may still misinterpret intent: inspect the JSON before starting it.
Live planning is adapter-tested with mocked responses; no live-model results are claimed.

## Capability contract

| Operator | Input | Output | Boundary |
|---|---|---|---|
| `load` | Run's frozen ticket list | Tickets | No arbitrary file access |
| `filter` | Tickets | Tickets | Priority threshold 1–5 |
| `summarize` | Tickets | Count, IDs, highest priority | Optional synthetic failure fixture |
| `draft` | Summary | Plain-text report | Deterministic template |
| `publish` | Draft | Artifact ID and digest | Approval always required |

The runtime does not execute model-generated Python, shell commands, arbitrary URLs,
or unregistered tools. Plans may contain up to 32 tasks, including independent branches.
Typed edges prevent structurally valid but unexecutable connections.

```mermaid
flowchart LR
    A[Request] --> B[Offline or AI compiler]
    B --> C[Validated DAG]
    C --> D[Load]
    D --> E[Filter]
    E --> F[Summarize + retry]
    F --> G[Draft checkpoint]
    G --> H{Approval for this input hash}
    H -->|Approved| I[Local artifact + checkpoint transaction]
    H -->|Missing or changed| J[Pause]
```

## Recovery semantics

- Each task stores status, attempts, output, last error, and its next eligible time.
- Transient errors retry with exponential backoff and an explicit 1–5 attempt budget.
- `resume` performs one scheduling tick. If a retry is not due yet, its timestamp is preserved; call again after it is due.
- Exhausted tasks enter `failed`; dependents remain pending and the run reports failure.
- After fixing the underlying problem, `retry RUN_ID TASK_ID` resets only that failed task's budget and resumes.
- Approval is bound to a hash of the task's dependency outputs. A changed draft requires fresh approval.
- Successful local artifact creation and its completed checkpoint share one SQLite transaction.

Run JSON includes task state, created artifacts, and an ordered audit trail. Plans
and inputs are frozen at run creation; a plan hash is checked when loading the run.

## What “exactly once” would overstate

The local database artifact and checkpoint commit atomically, and repeated ticks do
not create another artifact for that task. That property does **not** extend to an
external email, payment, or API call. Adding such operators requires idempotency keys,
an outbox, and a clearly defined delivery contract.

The runtime serializes ticks with SQLite `BEGIN IMMEDIATE` and only executes short,
local operators while holding the write transaction. It is a single-host prototype,
not a distributed scheduler. Approval is a local CLI action, not authenticated
multi-user authorization. A database administrator can modify state directly.

See [architecture](docs/architecture.md), [sample execution](docs/sample-execution.md),
and [the interview walkthrough](docs/walkthrough.md). Built with AI assistance. MIT licensed.
