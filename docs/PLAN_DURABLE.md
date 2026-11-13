# Durable state plan

Replace the claim helper with a synchronous, checkpointed LangGraph graph and move agent execution into its own service. Move business records and checkpoints to the same Supabase Postgres database. Keep the existing queue agent, HTTP business APIs and payment controls; use SQLite for offline tests.

The durable implementation is delivered. Offline checks and the hosted stub-model storage/recovery smoke check are verified below. Paid default-model and hosted Langfuse acceptance remain open.

## Scope and adaptations

Source of truth: `docs/DURABLE.md`. The user has approved Supabase for business records and checkpoints and removal of the former local-only restriction in `AGENTS.md`. Current local-storage descriptions in other product documents describe the pre-build implementation; update them as this build is delivered.

**Lab sidenote:** Read `labs/week2day3.ipynb` and build in the same style: explicit typed state, nodes and conditional edges, `PostgresSaver`, `interrupt()`, `Command(resume=...)` and synchronous invocation with `durability="sync"`. Where the lab and brief differ, follow the brief. The notebook has been read without executing its model calls or connecting to its database.

- Use the Supabase session pooler URL supplied through `DATABASE_URL` for business records and synchronous Postgres checkpoints. Put every product/checkpointer table in `undercover`, set through the Postgres connection search path. Use SQLAlchemy Core for shared business queries across Postgres and SQLite; psycopg remains the Postgres driver/checkpointer transport.
- Without `DATABASE_URL`, use isolated SQLite storage. Tests never load root `.env`, connect to Supabase or need a running Postgres server. Use a synchronous SQLite checkpointer for restart tests and an in-memory saver for unit tests; the production saver remains `PostgresSaver`.
- Bring in payout rules and tracing changes first. Tracing already exists in `telemetry.py`; extend it rather than installing a second integration. Retain Langfuse Python **5.1.0**, the existing tested locked version, to keep this change focused. Recheck current documentation before implementation.
- Preserve summary-only queue planning, stored tasks, distinct-claim caps, versioned section evidence, the two-failure limit and named-claim execution. A process interruption is not a failed attempt.
- The agent may access Postgres only for graph checkpoints and execution ownership. Claims, policies, instructions, decisions, sign-off and payments remain accessible to it only through backend HTTP operations.
- No rejection of held payouts, authentication, real payments, customer messages, evaluations, cloud deployment or later-day work. Do not open `data/evals/` or import the lab's answer-key experiments.
- Hosted initialization/reseeding, paid model runs and external tracing verification are acceptance operations, separate from writing this plan. Ordinary tests use synthetic data and stub models with tracing export disabled. This planning update does not change hosted records.

## Ownership and execution contract

| Responsibility | Owner after this change |
| --- | --- |
| Model/origin configuration | `agent/config.py`; shared service-origin configuration in a neutral module if both packages need it. |
| Business HTTP transport and activity | `agent/http.py`, with synchronous claim transport alongside queue transport. |
| Claim tool definitions | `agent/tools.py`; no payment or sign-off tool. |
| Claim state, nodes and edges | New `agent/graph.py`; `agent/main.py` remains a thin named-claim wrapper. |
| Checkpointer lifecycle | New `agent/checkpoints.py`; synchronous Supabase Postgres saver, with injected offline savers in tests. |
| Queue orchestration and execution | Agent service/runtime modules; queue conversation remains `create_agent` in `agent/queue.py`. |
| Service routes and lifecycle | New `agent/service.py`; composition only, no business SQL. |
| Business persistence and rules | `backend/actions.py`, `runs.py`, `queue_runs.py`, `recovery.py`, `records.py`, `db.py`; shared SQLAlchemy Core table/query definitions. |
| Backend-to-service notification | New backend HTTP client module; no import of agent entry points. |
| Optional telemetry | `telemetry.py`; imports neither product package. |
| Dashboard requests and polling | Existing `api.ts` and `useResource.ts`; components render workflow state. |

Move execution out of `backend/worker.py` and `backend/coordinator.py`; move their stub injection points and behavioral coverage with it. The backend reserves work and reports authoritative state, while the service runs it. Storage modules never import execution modules.

### Durable identities and states

Use the saved attempt's unique thread ID for its checkpoint. Preserve it, its attempt ID, parent ID, admitted cap slot and failure count on interruption or sign-off. A genuine failed undecided attempt gets a fresh attempt/thread, subject to the existing two-failure limit. Never reuse a checkpoint namespace from an earlier rebuild or another attempt.

Extend stored lifecycle states additively to distinguish executing, interrupted/recoverable, waiting for sign-off and terminal work. A paused helper releases the execution slot so the queue can continue; the claim still owns its saved attempt. Keep one service executor for queue work and serialize each claim's start/resume with database-backed ownership. Duplicate HTTP notifications and a simultaneous CLI request must attach or become no-ops, not invoke the same graph concurrently.

| Event | Claim behavior |
| --- | --- |
| Approval within the backend limit | Save decision, execute payment node, finish. |
| Approval requiring sign-off | Save decision, checkpoint an interrupt, show waiting for sign-off; no worker or connection remains occupied while waiting. |
| Handler signs off | Commit handler/time and set claim in progress; notify the service after commit. Sign-off itself never pays. |
| Service unavailable | Sign-off remains saved and in progress; the next service/run recovery resumes payment. |
| Process stops | Keep checkpoint, attempt and unfinished queue tasks; recover before admitting new work. |
| Agent errors before deciding | Record failure; retry from fresh state, then needs-handler after the existing second failure. |
| Error after a committed decision | Preserve the decision and recover its payment/finalization without deciding again. |

A queue can finish its eligible work while reporting held claims as awaiting handlers, as today. A stopped unfinished queue is reconstructed from its saved snapshot, tasks and outcomes on the next run; it retains its original ID and cap. A later sign-off can resume a held helper even if its parent has completed. The queue model's conversation itself need not be checkpointed.

## Phase 1: Backend payout calculation and claim tracing

First convert test storage/bootstrap and the business queries needed by this phase to SQLAlchemy Core so payout/tracing work can be verified offline. Complete the remaining query conversion in Phase 2; do not maintain two versions of a business query. Remove implicit `load_dotenv()` calls from imported database/model modules and load `.env` explicitly only in development entry points. Migrate fixtures to per-test SQLite storage before running affected checks.

Port `labs/week2day1_payout.py` into backend-owned payout logic. Read policy, plan, add-ons and company approval limit from stored business records; do not import notebook helpers or load seed files at runtime. Keep coverage judgment with the model. The calculator applies rules only to the covered lines it receives.

Add `POST /api/claims/{claim_id}/payout-calculation` with required benefit, covered lines and `paid_by_others` (explicit zero when none). Require every nested input, including quantity/nights/hours, with explicit neutral values. Return calculation lines, exact-cent payout and backend-derived `needs_sign_off`. Use Decimal arithmetic and explicit cent rounding. Preserve the lab's rule order: line limits and aggregate cash cap, other reimbursements, deductible, benefit/trip-cost cap, then zero floor.

Add the scoped HTTP calculation tool and update backend-owned instructions. Use one Langfuse session per claim/thread, derived from claim ID and unique attempt thread ID, stable across pause/restart. Keep parent-run IDs as metadata and retain queue tracing. A resumed execution can start a new trace within that same session; do not hold a span open while a person is away. Preserve opt-in content capture, masking, token/model reporting and shutdown flushing.

Success criteria:

- [x] Synthetic payout tests cover every benefit, item quantities/pairs, electronics add-on, aggregate $100 cash, hotel room/night limits, unreceipted meal day/traveler limits, reimbursement subtraction, deductibles, benefit/trip-cost caps, zero floor and exact cents.
- [x] An API test changes the stored approval limit and proves `needs_sign_off` changes without editing calculator code. Invalid benefit, negative/non-finite money and invalid quantities return `422`; unknown claim returns `404`.
- [x] Stub-model/tool tests prove calculation uses HTTP, scoped stored policy/plan data and required inputs. Instructions require calculation for approvals; no evaluation files are read.
- [x] In-memory telemetry tests group two claims separately and pre/post-resume invocations together, with correct nesting, model/token fields and default content masking. Disabled tracing initializes no exporting client.
- [x] `npm run check:python` passes with unchanged coverage thresholds.

## Phase 2: Replay-safe business operations and durable storage

Replace remaining raw psycopg business queries and Postgres-specific setup with SQLAlchemy Core tables and shared statements. Handle JSON, UUIDs, timestamps, exact money, upserts and identity columns through portable types/operations; keep schema/search-path and transaction setup in the database adapter. Remove the remote-host rejection for the configured Supabase connection. Enable SQLite foreign keys, use serialized write transactions there, and preserve Postgres row locking and uniqueness constraints for hosted concurrency. SQLite success does not prove Postgres locking behavior.

Upgrade schema and response models without rebuilding existing records. Add explicit recoverable/paused lifecycle data, ownership information and payment sign-off provenance. Keep locks, eligibility checks and writes in the same transaction through `records.py`. Initialize checkpoint tables explicitly alongside schema setup; normal service startup opens initialized storage rather than racing schema creation. Keep `undercover` private from the Supabase Data API and browser clients. Existing local development data stays untouched; initialize the hosted database from the allowed seed files rather than silently copying local outcomes.

Make an identical decision or payment replay return the current claim, as the brief requires, including after a lost response or a deadline change. Compare the originating attempt and all decision fields using normalized money; a changed decision or an unrelated/stale attempt still returns `409`. Update API response models, tools and dashboard callers consistently. Business actions remain unique per claim, with original activity, timestamps and provenance retained.

Sign-off records handler/time only and puts the claim in progress. Payment records or immutably references that saved sign-off, including its time. Remove `runs.recover_payment` as a hidden execution path: payment recovery belongs to the graph's payment node. Preserve direct payment API enforcement for existing callers, while the dashboard's durable flow uses agent payment.

Success criteria:

- [x] Running `uv run -m backend.manage init` twice against disposable SQLite preserves synthetic legacy decisions, payments, tasks and section reads. SQL compilation/configuration tests verify the Postgres schema/search-path contract; real checkpoint-table placement is verified during hosted acceptance.
- [x] The full business query layer runs on SQLite through SQLAlchemy Core with no Postgres service or root `.env`. Tests cover exact cents, JSON/UUID/time round trips, constraints and rollback. No separate SQLite/Postgres business query implementations remain.
- [x] Repeating the same decision/payment returns the current claim with exactly one stored business record and business-action activity event. Changed decision, amount, stale ownership and cross-attempt writes remain rejected.
- [x] Concurrent replay tests verify uniqueness and original handler/time. `$1,000.00` requires no sign-off; `$1,000.01` cannot be paid without one, including partial-payment attempts.
- [x] Sign-off commits in-progress state and provenance without creating a payment. Ineligible handler returns `403`; identical sign-off is idempotent and a different handler cannot replace it.
- [x] Initialization is non-destructive. Explicit reseeding/rebuild clears owned graph threads as well as business/run state so old checkpoints cannot resurrect cleared work; failure leaves a documented consistent reset state. Test cleanup affects only its temporary SQLite files and never reads hosted credentials.
- [x] `npm run check:python` passes, including storage isolation and architecture tests.

## Phase 3: Synchronous claim graph and checkpoints

Build the lab-style graph: `model -> tools -> model`, then `decide -> approval -> pay -> END`, with conditional edges for tool calls, non-approvals and the backend's sign-off requirement. Use typed state with message accumulation, claim/run identity, frozen instructions, decision fields and a persisted model-call budget. Keep scoped document retrieval and exact read evidence.

The decide node uses structured output and backend validation rather than a model payment tool. Validation refusals return to the model for correction within the budget. Remove model tools for both direct decision submission and payment once nodes own those actions. The approval node trusts only persisted backend sign-off; a resume payload is a wake-up signal, not authority to pay. Every approval reaches the payment node, which performs no payment for a zero payout. Declines/referrals end without payment.

Use synchronous model/tool calls and synchronous `PostgresSaver`, invoked with `durability="sync"`. Keep approval and payment in separate nodes. Resume interrupted execution with the existing config and `invoke(None, ...)`; resume a saved human interrupt with `Command(resume=...)`. Never append the initial user prompt again on resume or catch LangGraph's interrupt as an application failure.

Create the production saver with the lab's synchronous connection settings (`autocommit=True`, `prepare_threshold=0`, `dict_row`, `search_path=undercover`) through the session pooler. Add the synchronous SQLite saver as a locked test dependency using uv. Run the same graph against injected savers in tests; do not replace graph resume behavior with a mock.

Replace claim middleware with equivalent node behavior: ordered visible activity, HTTP refusals as model feedback, bounded transient retry and at most 30 actual model calls, counting structured decision calls and retries. Persist budget reservations before provider calls so a crash cannot reset the allowance. No transaction or checkpointer connection stays checked out during model HTTP work or human waiting. Exclude human/offline waiting from execution deadlines; preserve cumulative active-work budgets across resume.

Success criteria:

- [x] Stub graph tests cover approve, decline, refer, zero payout, calculation, section retrieval, tool refusal/correction and terminal model failure. The claim helper no longer calls `create_agent`; the queue still does.
- [x] Under-limit approval pays once; over-limit approval produces an actual persisted interrupt and no payment. Forged resume data cannot bypass the backend sign-off rule.
- [x] Closing/reopening a file-backed SQLite saver and graph retains messages, instructions, decision and next node. Resume uses the same attempt/thread and does not duplicate the initial prompt. Supabase `PostgresSaver` restart behavior remains a separate hosted acceptance check.
- [x] Model-call limits include retries/structured output and survive restart. Transient errors receive at most one retry; validation/auth errors are not retried as transient failures.
- [x] Inject crashes after the decision/payment commit but before checkpoint acknowledgement; replay returns original results and produces one decision/payment. Replaying the approval node has no duplicate business effect.
- [x] Ordered observable activity remains available; private reasoning is not displayed. `npm run check:python` passes.

## Phase 4: Agent service, notifications and queue recovery

Run a small service at `UNDERCOVER_AGENT`, default `http://127.0.0.1:8002`. Provide health, start/recover-run and resume-claim operations with explicit required identifiers, unique operation IDs and one-line docstrings. Accept work quickly with `202`; execute the synchronous graph off the service event loop. Keep one serialized executor, not a new swarm or external queue.

Backend start/delegation routes reserve state then notify the service. Sign-off schedules a bounded notification only after its transaction commits; notification failure never rolls back sign-off or waits for payment. Persisted incomplete work is the recovery source, so no separate message broker is needed. Handle sign-off arriving between decision commit and interrupt persistence by rereading authoritative sign-off and rechecking pending work after the graph yields.

Move queue execution into service runtime modules while retaining summary-only `create_agent` orchestration and backend reconciliation. Replace startup failure cleanup with recovery-aware ownership handling. Use database-backed executor ownership with expiry/fencing so a stale executor cannot write after recovery; do not depend on process memory alone. A bounded service scan retries committed undelivered work while running; service startup and each new run recover pending work before admission. Leave unsigned interrupted claims paused.

Add `agent/__main__.py` so `uv run -m agent` starts/watches work through the service; preserve existing `claims:run`, named and capped commands. Resume a stopped parent before creating another, without expanding its stored scope. A conflicting request receives its existing run/status instead of silently changing the cap. Held-claim payment resumes consume no new distinct-claim slots.

Use bounded synchronous connection pools: at most four database connections total in each process, including any SQLAlchemy and checkpoint/ownership pools combined, with no overflow. CLI uses HTTP and no database connections. Initialize/close pools once per process. The brief's session pooler budget is 15 overall; acceptance must show no more than 12 `postgres` connections across processes, including inspection/maintenance. Do not hold a backend transaction during a service HTTP request.

Success criteria:

- [x] Service health responds during a delayed stub graph; start/resume returns `202` before completion. Duplicate notifications, CLI starts and concurrent recovery yield one executor per claim.
- [x] A notification observer sees committed sign-off. With service down, sign-off succeeds and no payment occurs; restart resumes payment once without another sign-off or attempt.
- [x] Tests cover sign-off before interrupt persistence, notification loss, backend restart, agent restart and both processes restarting. Unsigned holds remain paused across old deadlines without adding failures.
- [x] Using temporary file-backed SQLite business/checkpoint databases, kill a real test service subprocess after a checkpoint, restart and recover through HTTP; IDs, attempt count, failures, admitted slots and cap remain unchanged, with one decision. Kill after payment commit as well and verify one payment.
- [x] A genuine pre-decision error starts a fresh attempt/thread, then needs-handler on the second failure. Post-decision failures recover payment without replacing the decision. Stale executors are fenced.
- [x] A stopped capped queue finishes its original snapshot/tasks and skips completed work; held claims do not block unrelated eligible claims. Recovery of an old parent never admits additional claims outside its cap.
- [x] Pool inspection under concurrent API/polling/stub execution confirms configured bounds and no connections held during interrupts. Architecture tests reject backend imports of agent execution and dependency cycles.
- [x] `npm run check:python` passes.

## Phase 5: Dashboard, launchers and isolated browser tests

Start backend, agent service and dashboard together using cross-platform `uv run` commands or `.mjs` helpers. `npm run dev` explicitly passes root `.env` to the app processes; `npm start` uses this same workflow without launching local Postgres or rewriting `DATABASE_URL`. Keep explicit initialization/reseeding commands separate from startup. Retire the local-Postgres launcher from required app/test startup; preserve its existing data files. Keep origins configured once and credentials server-side. Graceful shutdown preserves checkpoints and pending work rather than finalizing cancellation as failure.

Update claim/queue polling to distinguish waiting for sign-off from signed-off work in progress, even when its parent run has completed. Show saved handler and sign-off time with payment, and retain refresh recovery. Offer sign-off only for held payouts; remove the manual payment button from this workflow so the agent completes payment automatically. Preserve brand, keyboard access and error handling.

Use temporary SQLite storage and a dedicated stand-in agent service on port 8003 for Playwright, explicitly configured on the test backend; never contact the development service on 8002. The stand-in records requests and controls completion timing through real test-backend operations. Python integration tests verify the actual graph resume/payment behavior; browser tests verify UI-to-backend-to-service delivery. Neither test server nor fixtures load development `.env` or inherit a hosted `DATABASE_URL`.

Success criteria:

- [ ] Launcher tests verify startup order, ports, service-origin overrides, child exit handling and Ctrl+C preservation. Windows-compatible commands start all three app processes.
- [x] Vitest covers sign-off, in-progress polling after parent completion, handler/time rendering, failed notification with saved sign-off, refresh and errors. `npm run check:ts` passes.
- [x] Playwright verifies waiting for sign-off -> sign-off -> visible in progress -> payment with handler/time. A delayed stand-in makes the intermediate state observable; direct pre-sign-off payment remains blocked.
- [x] Browser tests prove sign-off reaches port 8003 only, duplicate clicks do not duplicate work and the saved view survives refresh. Existing queue/cap/evidence scenarios continue to pass.
- [x] Inspect desktop/mobile views and keyboard focus with Playwright MCP; verify readable labels, USD formatting and no application console errors. Report any unavailable interactive check honestly.

## Phase 6: Full verification, documentation and authorized acceptance

Update `docs/SPEC.md` to describe durable queue work while leaving its Rules unchanged. Update `TECH_STACK.md`, `CODE_STANDARDS.md`, `PROCESS.md` and `STATUS.md` with service boundaries, synchronous graph/checkpointer behavior, initialization/upgrades, resume semantics, test isolation, tracing sessions and recovery limitations. Keep the historical pilot/harness plans intact.

Success criteria:

- [x] With root `.env` temporarily moved aside and restored reliably, run `npm run check`: lint, format, types, Python/Vitest coverage and Playwright all pass using disposable SQLite without Postgres, OpenRouter, Langfuse or Supabase access. No `TEST_DATABASE_URL` or database service is required.
- [x] Run database-backed checks serially. Existing thresholds and dependency rules stay enabled; docs match actual delivered commands and verified limitations.
- [x] Verify normal seed is repeatable and non-destructive; verify explicit rebuild clears owned checkpoints and business outcomes together in a disposable database.
- [x] Record automated results separately from live acceptance. Tick criteria only after observing evidence; implementation alone does not satisfy them.

Hosted acceptance uses the Supabase session pooler in `DATABASE_URL` and the connected Supabase MCP project. Before executing, confirm the intended project and any separately required authorization for hosted reset, model credit and tracing export. Prepare all commands first:

- [x] Initialize and seed Supabase twice; allowed business-record counts stay stable, all business/checkpointer tables live in `undercover`, and repeat initialization preserves outcomes. Through Supabase MCP, verify tables are private and inspect actual Postgres uniqueness/transaction behavior with scoped synthetic replay requests.
- [ ] Stop app execution, run the documented Supabase reseed command (`npm run db:rebuild`), restart the app and run `npm run claims:run -- --limit 5` on the configured default model. Exactly five distinct claims are admitted; any held claim waits without payment.
- [ ] Through Playwright MCP, sign off a held claim and observe paid status within five seconds, with original handler/time. Through Supabase MCP, verify one decision, one sign-off and one payment.
- [ ] Rebuild before a separate live restart trial, cap it at five, kill the agent after a durable checkpoint and rerun. Verify the same thread/attempt, unchanged failures/cap and one decision/payment. Reuse automated crash tests when a paid trial would add no useful evidence.
- [ ] Through Supabase MCP, sample `pg_stat_activity` throughout the live trial, counting rows whose `usename = 'postgres'`, and demonstrate no more than 12 connections. Include the inspection connection and verify each app process stays within four connections.
- [ ] Flush and query the held claim's Langfuse session through `langfuse-cli` using the current Observations API. Verify pre/post-sign-off traces share the claim/thread session, with nested generations/tools, model/token reporting, lifecycle status and existing masking. Record the session link and audit result without exposing keys or enabling full content capture.

## Implementation discipline and references

After plan review and an implementation request, build phases in order, add behavioral tests, check each criterion, update this plan and `docs/STATUS.md`, and commit each verified phase with hooks enabled. Never push. If live acceptance is not authorized, leave those boxes open and report that limit separately.

Technical references checked while planning; recheck before implementing SDK details:

- [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) and [interrupt/replay rules](https://docs.langchain.com/oss/python/langgraph/interrupts).
- [Langfuse LangChain/LangGraph integration](https://langfuse.com/integrations/frameworks/langchain), [sessions](https://langfuse.com/docs/observability/features/sessions) and [trace audit guidance](https://langfuse.com/docs/observability/best-practices).
- [Langfuse documentation index and current API migration notice](https://langfuse.com/llms.txt). Use the current observations API for acceptance queries.
- [Supabase Postgres connections](https://supabase.com/docs/guides/database/connecting-to-postgres) and [changelog](https://supabase.com/changelog.md). Use the session pooler specified in the brief.


## Verification record — November 13, 2026

- The complete `npm run check` passed with isolated SQLite, stub models and hosted credentials removed: Python lint/format/types/tests, dashboard checks and all nine Playwright scenarios. The root `.env` was moved aside for the run and restored. A daemon restart interrupted the temporary wrapper's final restore; recovery restored the saved file manually. No application check failed in that run. A subsequent clean wrapper run completed successfully and restored `.env` automatically: 126 Python tests (94.72% coverage), 20 dashboard tests (98.84% statement coverage) and nine Playwright scenarios.
- Python regression coverage includes explicit unsigned resume, backend validation feedback, provider retry/call reservation, lost decision/payment responses, sign-off before interrupt persistence, fresh attempts after errors, saved capped-queue reconstruction, and physical process kills both during work and after payment commit. Restart scenarios cover the agent alone and both backend and agent.
- Supabase initialization and seeding were repeated without resetting records. A temporary synthetic claim exercised the real session pooler and fenced `PostgresSaver`: pause, service stopped, handler sign-off committed while offline, restart with the same attempt/thread, one payment, and identical decision/payment replay. Its records, ownership and checkpoints were removed afterwards. MCP confirmed the 25 seeded claims, zero decisions/attempts/checkpoints, RLS on all application tables and no anonymous/authenticated schema usage.
- Two MCP samples during the hosted stub/polling check showed eight `postgres` connections and zero idle-in-transaction connections. This establishes the stub smoke observation; the paid-run connection criterion remains open.
- Playwright MCP exercised synthetic sign-off with the keyboard, displayed saved handler/time and automatic payment, and inspected desktop (1440×1000) and mobile (390×844) layouts. Both fit horizontally; keyboard focus used a visible 3px outline and the console had no application errors.
- The remaining launcher checkbox is deliberately open: three-process startup and Ctrl+C were observed on macOS, but Windows execution and exhaustive child-exit/origin-override launcher tests were not run. Commands and synchronous database interfaces were reviewed for Windows compatibility.
- No paid model run, hosted reseed/reset or external Langfuse export was performed. Existing `lab` tables were left unchanged; Supabase reports RLS disabled on five lab tables.

The storage, graph and service changes were verified together because their API and lifecycle contracts changed together. The implementation is committed as one coherent change rather than exposing broken intermediate builds.
