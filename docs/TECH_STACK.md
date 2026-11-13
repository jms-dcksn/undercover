# Tech stack

- `backend/`: FastAPI and SQLAlchemy Core. Business queries are shared between Supabase Postgres (psycopg, session pooler) and offline SQLite. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. Payment is a separate operation taking the full approved amount; the backend enforces sign-off and replay safety.
- `agent/`: a synchronous hand-written LangGraph claim graph with typed state, HTTP tools, structured decisions, `interrupt()` and a payment node. Synchronous `PostgresSaver` persists every step with `durability="sync"` in the same Supabase database as business records. The queue stays on LangChain `create_agent`, selecting work from summary-only HTTP access and a stored to-do list. Claim helpers retrieve versioned policy/manual sections through HTTP; the backend saves exact read evidence.
- `agent/service.py`: independent FastAPI service, default port 8002, started by `npm run dev`. It resumes interrupted/signed-off work, runs the queue coordinator and serializes synchronous helper execution off its event loop. Backend notifications follow transaction commit; delivery failure leaves work recoverable.
- `dashboard/`: React, Vite and strict TypeScript. Relative `/api` requests go through Vite's configured proxy. Claim details poll signed-off work until automatic payment finishes.
- `e2e/`: Playwright, temporary SQLite and a stand-in agent service on port 8003. Python tests run real graphs with stub models and synchronous SQLite/in-memory savers; no test calls a model or hosted service.
- `data/`: allowed business seed files. `data/evals/` is never loaded into product storage or exposed to agents.

Python 3.12 with uv and a root lockfile; Node 26. OpenRouter uses `OPENROUTER_API_KEY`; the default model is `deepseek/deepseek-v4.1-flash` with low reasoning effort, overridden by `MODEL_NAME`. SDK retries are disabled; graph nodes allow one transient retry within a durable 30-call budget.

`DATABASE_URL` selects Supabase through its session pooler. All business/checkpoint tables live in the private `undercover` schema. Each app process uses at most four database connections, with no pool overflow. Tests never load `.env`; without `DATABASE_URL`, the backend uses SQLite. Development entry commands explicitly pass `.env` and never rewrite it. Existing local Postgres files are retained but are no longer required.
