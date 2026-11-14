# Status

The durable build uses Supabase Postgres for business records and LangGraph checkpoints, SQLAlchemy Core for business queries, a synchronous claim graph, a separate agent service and the existing React dashboard. The queue agent remains on LangChain `create_agent`, with summary-only access and stored tasks. Claim tools use HTTP for business data; only the checkpointer connects directly to the database.

## Setup and commands

Install dependencies and put the Supabase **session pooler** connection string in `DATABASE_URL` in the ignored root `.env`. Then initialize and seed explicitly:

```text
uv sync
npm install
npm run db:init
npm run db:seed
npm run db:checkpoints
npm start
```

`npm start` and `npm run dev` launch backend (8000), agent service (8002) and dashboard (5173). Ctrl+C stops the app processes; stored work survives. Startup never reseeds or rewrites database settings. Existing `.local/postgres` files are retained but are no longer part of app/test startup.

`db:init` applies repeatable schema upgrades and refreshes document sections/instructions without replacing outcomes. `db:seed` loads the 25 allowed queue claims and reference records, preserving existing business rows. `db:checkpoints` creates/upgrades checkpoint tables. All application and checkpoint tables use the private `undercover` schema with RLS enabled; browser clients never receive database credentials.

```text
npm run claims:run -- --limit 5
npm run claims:run -- --claim CLM-1001
uv run --env-file .env -m agent --limit 5
```

Commands start or attach to a stored run and watch its progress; Ctrl+C stops watching. An active run retains its original snapshot and cap. Interrupted claims resume before new work is admitted. A completed parent can still have a helper waiting for sign-off.

`npm run db:rebuild` is destructive: stop app execution first. It clears application outcomes, attempts, tasks, budgets, ownership and owned checkpoints, then reloads allowed seed data. It never changes the `lab` schema or evaluation data. Postgres business/checkpoint deletion is transactional; offline SQLite checkpoint cleanup runs after the business transaction commits. New attempt thread IDs prevent stale checkpoint reuse if cleanup fails. Live model trials require a reseed first and a five-claim cap.

Configuration:

- `DATABASE_URL`: Supabase session pooler URL. Without it, the backend uses SQLite.
- `SQLITE_DATABASE_URL`: offline business storage, default `sqlite:///undercover.sqlite`.
- `CHECKPOINT_SQLITE_PATH`: offline checkpoint file, default `undercover-checkpoints.sqlite`.
- `BACKEND_URL`: agent/CLI backend, default `http://127.0.0.1:8000`.
- `UNDERCOVER_AGENT`: backend notification destination, default `http://127.0.0.1:8002`.
- `OPENROUTER_API_KEY`: needed only for real model calls.
- `MODEL_NAME`: optional override; default `deepseek/deepseek-v4.1-flash` with low reasoning effort.

Only development entry commands load `.env`. Imports and tests do not load it. Use one backend and one agent service process. Each process has a database pool of at most four connections with no overflow; CLI commands use HTTP. Do not overlap maintenance operations with active execution.

## Claim execution and recovery

The claim graph has explicit model, tools, decision, approval and payment nodes, using synchronous `PostgresSaver` with `durability="sync"`. It freezes instructions and messages in the attempt's unique thread, retrieves versioned wording/manual sections through HTTP, and uses a backend payout calculator for covered expenses. Coverage judgment remains with the model.

The graph waits with `interrupt()` when the backend requires sign-off. The handler action saves handler/time, shows the claim in progress and notifies the agent **after commit**. It never pays directly. The service resumes the saved graph and pays through the backend; an unavailable service cannot undo a saved sign-off. The next service scan/start recovers undelivered work. Unsigned resume signals leave the graph paused. The dashboard shows sign-off time and automatic payment progress, including after its parent run finishes.

Process interruptions preserve attempt/thread IDs, failure counts and admitted cap slots. A genuine pre-decision error starts a fresh attempt; the existing second-failure limit leaves the claim for a handler. A committed decision is never replaced after a later failure. Identical decision/payment replay returns the current claim without another business action. Payments remain unique per claim and reference the immutable saved sign-off.

Execution leases expire after five seconds and renew each second. Backend writes and checkpoint writes enforce the lease token; checkpoint transactions lock ownership while saving. A single claim executor serializes helper execution. Active-work budgets exclude human waiting and most offline time; lease expiry conservatively charges up to five seconds of uncertain execution. Each claim has at most 30 reserved provider calls, including structured decisions and transient retries, and 120 seconds of active work. The queue has a persisted scope-based budget and one fresh coordinator retry after errors. Provider SDK retries stay disabled.

## Code boundaries and APIs

Open [the queue execution walkthrough](queue-execution.html) in a browser for service and graph diagrams, example payloads, HTTP contracts and source excerpts. It is standalone HTML with queue, sign-off and restart walkthroughs; no running services are needed.

- `backend/tables.py` and `db.py` own portable tables/connections. `records.py`, `actions.py`, `runs.py`, `queue_runs.py`, `execution.py` and `ownership.py` own transactional business/run state, budgets and fencing. `checkpoint_cleanup.py` owns explicit reset cleanup. `backend/main.py` wires routes; `agent_client.py` sends notifications and imports no agent code.
- `agent/config.py` owns model/backend configuration; `http.py` owns transport and observable tool calls; `tools.py` defines claim tools. `graph.py` owns claim nodes/edges, `checkpoints.py` owns saver pools/fencing, and `runtime.py` owns execution/recovery. `service.py`, `main.py` and `__main__.py` compose entry points. The queue conversation remains in `queue.py` with HTTP-only tools in `queue_tools.py`.
- `payout_models.py` shares typed payout HTTP/tool contracts without importing either product package. `telemetry.py` owns optional tracing and masking without business state. Dashboard `api.ts` owns HTTP and `useResource.ts` owns polling; components render the workflow.

Existing queue, named-claim, document evidence and activity endpoints remain. Decision and payment operations now return full claim detail. Added operations provide payout calculation, pending work, execution leases, model-call reservation, attempt completion and coordinator failure. The service accepts `/runs/{id}/start`, `/claims/{id}/resume` and `/recover`, and exposes `/health`. Every operation has a unique operation ID, a one-line docstring and required inputs.

## Langfuse

Tracing remains opt-in with Langfuse Python 5.1.0 and native LangChain/LangGraph callbacks:

```text
LANGFUSE_TRACING_ENABLED=true
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_BASE_URL=https://us.cloud.langfuse.com
LANGFUSE_TRACING_ENVIRONMENT=development
LANGFUSE_CAPTURE_CONTENT=false
```

Use the project's actual regional base URL. Each claim/thread has a stable session across pauses and restarts; each active invocation is a trace, rather than a span kept open for hours. Queue tracing retains parent IDs. Default export masking excludes claim evidence, prompts, tool payloads, model replies and raw errors. Full content capture remains explicitly opt-in. Tests use in-memory exports; no automatic hosted export or model evaluation occurs.

## Verification

`npm run check` runs Python formatting/lint/types/tests, dashboard checks and Playwright. Tests create temporary SQLite business/checkpoint files, use stub models, disable external tracing and need no `.env`, hosted credentials, Postgres server or external network. Playwright starts its stand-in agent service on **8003**, separate from the development service. Run suites serially.

Verified with `npm run check`: 126 Python tests passed with 94.72% coverage; dashboard checks passed with 98.8% statement coverage; all nine Playwright scenarios passed. A real service subprocess was killed after a durable step and resumed the same attempt/thread with unchanged failures and one decision/payment. Replay tests cover lost commit responses; service tests cover duplicate notifications, sign-off after parent completion and coordinator failure bounds. The real Supabase session-pooler/PostgresSaver path also passed an isolated stub-model pause, service restart and sign-off/payment smoke check. Its temporary claim, actions, leases and checkpoints were removed; MCP confirmed 25 seeded claims and zero decisions, attempts or checkpoints afterwards, with RLS enabled and no anonymous schema access. Two samples during the hosted stub/polling check showed eight `postgres` connections and zero idle-in-transaction connections. Final full-suite results are recorded in `docs/PLAN_DURABLE.md`.

Paid default-model acceptance, live hosted restart/connection sampling and a hosted Langfuse session audit remain separate acceptance checks. No development reset or paid model run has been performed. The connected project's existing five `lab` tables have RLS disabled; this build leaves those course-lab tables unchanged.
