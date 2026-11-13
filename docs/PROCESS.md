# Process

`uv sync` and `npm install` at the repo root install everything, including a git pre-commit hook. `npm run dev` explicitly loads `.env` and starts the backend, agent service and dashboard. Initialization and seeding are separate commands documented in `docs/STATUS.md`.

`npm run check` runs every check:

- Python: ruff (lint and format), pyright, and pytest with 80% coverage
- TypeScript: ESLint, Prettier, tsc, and vitest with 80% coverage
- Playwright end-to-end tests

The pre-commit hook runs the format, lint, type and unit test checks on every commit.

## Planning

When asked to plan, as in "Please plan the pilot", write the plan to `docs/PLAN.md` and write no code.

- Split the work into phases, usually 5 or 6, each building on the last.
- Give each phase detailed success criteria that you can verify yourself: tests that pass, commands and their output, API calls and their responses, and pages you check in the browser with the Playwright MCP server. Write each one as a checkbox.
- Then stop and wait until you are asked to implement the plan.

## Implementing

When asked to implement the plan, as in "Please implement the plan for the pilot", build every phase in order without stopping. For each phase:

1. Build it, with tests.
2. Check every success criterion and fix whatever fails.
3. Tick off its criteria in `docs/PLAN.md` and update `docs/STATUS.md`.
4. Commit. The pre-commit hook runs the checks; if it fails, fix the problem and commit again.

When the last phase is done, run `npm run check` and report the results.

## Rules

- Before editing, inspect nearby callers, configuration and import direction. State which module owns execution, transport, persistence and business rules; keep changes within those responsibilities.
- Before committing, review the diff for repeated service origins, entry-point imports, cycles and mixed responsibilities across agent, backend and dashboard. Document the resulting module boundaries in `docs/STATUS.md`.
- Keep the dependency checks in `backend/tests/test_architecture.py` and dashboard import lint rules passing. When moving a responsibility, move its test injection point and retain behavioral regression coverage; a clean dependency graph alone does not verify behavior.
- Add tests with each change. Tests never call a model; use a stub model. Use isolated temporary SQLite files, never load root `.env`, and never require a hosted database or a running Postgres server. Verify the production Postgres/checkpointer path separately.
- Outside a plan, commit each change once you have checked it.
- Run `npm run check` before you hand work over.
- Never use `git commit --no-verify`.
- Never lower a threshold, turn off a rule or exclude a file to get a green run. If a rule looks wrong, stop and ask.
- Keep `docs/STATUS.md` up to date.
- Never push.
- Don't open `data/evals/` unless you're asked to.
- Everything must work on Windows: write `package.json` scripts as `uv run` commands or `.mjs` files.

## Durable build verification

Run `npm run check` with `.env` moved aside and restore it afterwards. Python tests verify real graph pause/resume, process restart, replay safety and sign-off/payment rules with stub models. Playwright verifies dashboard delivery to the isolated stand-in agent service on port 8003; it must never contact the development service on port 8002.

Keep live acceptance separate from offline checks. Before any authorized real-model trial, reseed Supabase and cap the run at five claims. Verify payment within five seconds of dashboard sign-off, unchanged attempts after restart, no more than 12 `postgres` connections through Supabase MCP and pre/post-sign-off Langfuse traces in one claim/thread session. Do not treat stub behavior as evidence of model accuracy.
