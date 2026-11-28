# Deploying Helix

Helix runs in two modes from one codebase:

| | **Worker mode** (local, Docker, any VM/PaaS) | **Serverless mode** (Vercel) |
|---|---|---|
| Background work | `helix-worker` processes drain the Postgres job queue | No long-lived process. `POST /api/tick` runs one bounded slice of queued work. The open UI calls it while a run is in progress, and a daily cron is the backstop. |
| Agent runs | Run start to finish in a worker | Persist the agent session after every LLM turn and resume on the next tick. A dropped chain resumes from the last saved turn. |
| Live updates | SSE woken by Postgres `LISTEN/NOTIFY` | SSE that polls Postgres every second and closes after `STREAM_MAX_S`. The browser reconnects with `Last-Event-ID`. |
| Set with | `EXECUTION_MODE=worker` (default) | `EXECUTION_MODE=serverless` |

## Free public demo on Vercel (Hobby) + Neon

### Limits that shape the design

These figures are from Vercel's and Neon's docs as of 2026-11:

- **Vercel Functions on Hobby:** 300 s maximum duration (the default with Fluid compute), 2 GB
  memory, 500 MB uncompressed bundle for Python. There are no long-running processes. Streamed
  responses count toward the duration.
- **Vercel Cron on Hobby:** once per day at most, with ±59 min precision, and delivery is best
  effort. It is only a backstop. The open UI is what drives runs forward.
- **Vercel Services:** Services is in Beta and available on all plans. It deploys the Next.js
  frontend and the FastAPI backend as one project on one domain, and a rewrite sends `/api/*` to
  the Python service. Because it's one domain, there's no CORS and the visitor cookie is
  first-party.
- **Neon via the Vercel Marketplace:** the integration sets `DATABASE_URL` (pooled through
  PgBouncer in transaction mode) and `DATABASE_URL_UNPOOLED` (direct). The pooled endpoint doesn't
  support `LISTEN/NOTIFY`, which is why serverless mode polls. Helix detects `-pooler` hosts and
  turns off asyncpg's prepared-statement cache and client-side pooling. On the free plan, compute
  scales to zero when idle and data persists.

**Time budget per invocation:** `SLICE_BUDGET_S` is checked between LLM turns, so the worst case
for one tick is the slice budget plus one turn. One turn can take up to
`LLM_TIMEOUT_S × (AGENT_LLM_RETRIES + 1)` plus the retry sleeps (each capped at
`AGENT_RETRY_MAX_DELAY_S`). With the values below that's 45 + 40×3 + 20×2 = 205 s, which fits
under the 300 s limit. Job leases are kept alive by a heartbeat while a slice runs.

### Steps

1. **Create the project.** In Vercel, choose *Add New → Project* and import this repository.
   Leave the root directory as the repository root. `vercel.json` defines two services: `web`
   (`frontend/`, Next.js) and `api` (`backend/`, FastAPI, entrypoint `helix.api.asgi:app`).
2. **Add Postgres.** Open the project's *Storage* tab, choose *Create → Neon* (Marketplace), pick
   the free plan, and connect it to the project. This sets `DATABASE_URL` and
   `DATABASE_URL_UNPOOLED`.
3. **Run the migrations once,** from your machine, against the *direct* URL. Run them again
   whenever a new migration is added.
   ```bash
   cd backend
   DATABASE_URL="<DATABASE_URL_UNPOOLED from Vercel>" .venv/bin/alembic upgrade head
   ```
4. **Set the environment variables** below (Project → Settings → Environment Variables, for the
   Production environment).
5. **Deploy** by pushing to the production branch or running `vercel --prod`. Then check
   `https://<your-domain>/api/readyz`. It should report `"mode": "serverless"` and
   `"public": "true"`.
6. **Check the cron job** in Project → Settings → Cron Jobs: `/api/cron/tick` should be listed,
   running daily. Vercel sends `Authorization: Bearer $CRON_SECRET`.

### Environment variables (Vercel, public demo)

| Variable | Value | Notes |
|---|---|---|
| `DATABASE_URL` | set by the Neon integration | Pooled URL. `postgres://…?sslmode=require` is normalised for asyncpg. |
| `EXECUTION_MODE` | `serverless` | No worker. Work advances through `/api/tick`. |
| `PUBLIC_MODE` | `true` | Visitor-scoped incidents, quotas, no provider overrides, MCP disabled. |
| `SESSION_SECRET` | 32+ random characters | Signs the visitor cookie and salts IP hashes. Required in public mode. |
| `CRON_SECRET` | 16+ random alphanumeric characters | Vercel sends it to `/api/cron/tick`. |
| `TRUST_PROXY_HEADERS` | `true` | Use `X-Forwarded-For` for per-IP quotas (Vercel sets it). |
| `LLM_PROVIDER` | `openai_compat` | The free demo uses Groq. Claude is the primary provider elsewhere. |
| `GROQ_API_KEY` | your Groq key | Or `OPENAI_COMPAT_API_KEY`. |
| `OPENAI_COMPAT_MODEL` | `openai/gpt-oss-120b` | Default. |
| `SLICE_BUDGET_S` | `45` | Work per tick before yielding. |
| `STREAM_MAX_S` | `60` | SSE connections close and reconnect within the function limit. |
| `LLM_TIMEOUT_S` | `40` | |
| `AGENT_LLM_RETRIES` | `2` | |
| `AGENT_RETRY_MAX_DELAY_S` | `20` | |
| `DAILY_RUN_BUDGET` | `150` | LLM runs per rolling 24 h, across all visitors. |
| `DAILY_TOKEN_BUDGET` | `2000000` | LLM tokens per rolling 24 h, across all visitors. |
| `LIMIT_INCIDENTS_PER_VISITOR_PER_HOUR` | `6` | |
| `LIMIT_INCIDENTS_PER_IP_PER_HOUR` | `12` | |
| `LIMIT_OPEN_INCIDENTS_PER_VISITOR` | `3` | |
| `LIMIT_RUNS_PER_INCIDENT` | `3` | |
| `MAX_AUTO_ACTIONS_PER_INCIDENT` | `1` | |
| `AUTO_EXECUTE_MAX_RISK` | `low` | |
| `LOG_JSON` | `true` | |

You don't need to set `NEXT_PUBLIC_API_URL`. On Vercel the frontend calls the API on the same
origin.

To use Claude instead of Groq, set `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY`. Keep the
daily budgets: Claude Opus 5.5 costs real money per run.

### Public-mode design choices

- **Per-visitor scoping rather than one shared fleet.** Each browser gets a random visitor ID in
  an HMAC-signed, HttpOnly, SameSite=Lax cookie. Visitors only see, stream and approve their own
  incidents. A shared fleet would let any anonymous visitor approve or reject someone else's
  actions, and would need a reset schedule. Scoping avoids both problems, and the fleet view is
  computed per visitor.
- **The approval gate still applies to anonymous visitors.** Risky actions only touch the
  simulator, but they still wait in `pending_approval` until the visitor who owns the incident
  approves them. The backend re-checks the risk before executing any action.
- **CSRF.** Every state-changing `/api` call needs an `X-Helix-Client` header and a JSON body
  where one applies. Browsers only send custom headers cross-origin after a CORS preflight, so
  another site can't trigger paid runs through a visitor's browser.
- **Cost caps.** There are per-visitor and per-IP hourly incident limits, a limit on open
  incidents, a runs-per-incident cap, and a global daily run and token budget checked when a run
  is queued and before each slice. Ticks only advance work that was already authorised, so
  calling `/api/tick` can't create cost by itself.

### What this deployment doesn't give you

- If no one has a page open, a run pauses until the next tick: the next visitor's UI or the
  daily cron. With Vercel Pro (per-minute cron) or a worker elsewhere, runs never pause.
- Vercel Services is in Beta. If it misbehaves, deploy `frontend/` and `backend/` as two Vercel
  projects instead: set `NEXT_PUBLIC_API_URL` on the frontend to the backend URL, and set
  `CORS_ORIGINS` on the backend to the frontend URL. In that setup the cookie becomes
  third-party, so a custom domain shared by both projects is strongly recommended.
- This setup hasn't been deployed or tested on Vercel. Serverless mode was tested locally: the
  API ran with `EXECUTION_MODE=serverless`, without a worker, and a browser drove ticks.

## Worker mode elsewhere (Docker, Fly.io, Railway, Render)

`docker compose up --build` runs Postgres, migrations, the API, two workers and the web UI. On a
PaaS, run the same backend image twice: once as `uvicorn helix.api.main:create_app --factory
--host 0.0.0.0` (the HTTP service) and once as `helix-worker` (the worker). Point the API at a
direct, non-pooled Postgres URL so `LISTEN` works. Leave `EXECUTION_MODE` and `PUBLIC_MODE` at
their defaults for a private deployment.

## Every setting

All settings are environment variables, case-insensitive, and also read from `backend/.env`.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://helix:helix@localhost:5432/helix` | Postgres URL (`postgres://`, `postgresql://` or `postgresql+asyncpg://`). |
| `DB_PGBOUNCER` | auto | Force PgBouncer-safe connections on or off (auto-detects `-pooler` hosts). |
| `LLM_PROVIDER` | `auto` | `anthropic` \| `openai_compat` \| `fake` \| `auto` (Anthropic key, then Groq/OpenAI-compatible key, then fake). |
| `ANTHROPIC_API_KEY` | – | |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | |
| `ANTHROPIC_EFFORT` | `medium` | Constant for a whole run (changing it would invalidate the prompt cache). |
| `GROQ_API_KEY` / `OPENAI_COMPAT_API_KEY` | – | |
| `OPENAI_COMPAT_BASE_URL` | `https://api.groq.com/openai/v1` | |
| `OPENAI_COMPAT_MODEL` | `openai/gpt-oss-120b` | |
| `LLM_TIMEOUT_S` | `180` | Per request. |
| `AGENT_MAX_STEPS` | `12` | LLM turns per run. |
| `AGENT_MAX_TOKENS_TOTAL` | `120000` | Checked before each call (estimate) and after. |
| `AGENT_MAX_RUN_S` | `600` | Active wall-clock time per run. |
| `AGENT_LLM_RETRIES` | `3` | Transient provider errors per turn. |
| `AGENT_RETRY_MAX_DELAY_S` | `60` | Cap on each backoff or `retry-after` sleep. |
| `AGENT_TOOL_TIMEOUT_S` | `10` | |
| `AUTO_EXECUTE_MAX_RISK` | `low` | Actions above this risk need human approval. |
| `MAX_AUTO_ACTIONS_PER_INCIDENT` | `1` | |
| `EXECUTION_MODE` | `worker` | `worker` \| `serverless`. |
| `SLICE_BUDGET_S` | `60` | Serverless: work per tick (0 = one LLM turn). |
| `STREAM_MAX_S` | `0` | Close SSE after N seconds (0 = never). Use about 60 on serverless. |
| `CRON_SECRET` | – | Required for `/api/cron/tick`. |
| `JOB_LEASE_S` | `60` | Heartbeat every lease/3. |
| `JOB_RETRY_BACKOFF_S` | `5` | |
| `WORKER_CONCURRENCY` | `2` | Job slots per worker process. |
| `WORKER_POLL_INTERVAL_S` | `1` | |
| `PUBLIC_MODE` | `false` | See above. |
| `SESSION_SECRET` | – | Required when `PUBLIC_MODE=true`. |
| `TRUST_PROXY_HEADERS` | `false` | |
| `LIMIT_*`, `DAILY_RUN_BUDGET`, `DAILY_TOKEN_BUDGET` | see above | Public-mode quotas. |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated. Not needed for same-origin Vercel. |
| `API_HOST` | `127.0.0.1` | Bind address for `helix-api`. Containers pass `--host 0.0.0.0`. |
| `LOG_LEVEL` / `LOG_JSON` | `INFO` / `true` | |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | – | OTLP/HTTP collector, e.g. `http://jaeger:4318`. |
| `OTEL_SERVICE_NAME` / `OTEL_CONSOLE` | `helix` / `false` | |
| `NEXT_PUBLIC_API_URL` (frontend, build time) | `http://localhost:8000`; empty on Vercel | API base URL for the browser. |
