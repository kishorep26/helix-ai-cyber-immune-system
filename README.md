# Helix — an autonomous on-call agent

Helix watches a small fleet of simulated microservices. When an alert fires, an LLM agent
investigates the way an on-call engineer would: it queries metrics and logs, checks recent
deploys and feature-flag changes, walks the dependency graph and searches the team's runbooks.
Then it submits a structured diagnosis and proposes remediations (rollback, restart, scale, flip
a flag, clear disk). Low-risk actions run automatically under a policy. Risky ones wait for a human
to approve them in the UI. Every step of every investigation is persisted, streamed live to the
browser, and viewable afterwards as a trace.

> The microservices, their telemetry and the faults are **simulated** by a deterministic engine
> (`backend/helix/sim`). The agent, tool-use loop, job queue, persistence, streaming, approval
> gate, MCP server and evals are real.

![Helix console: an agent-diagnosed bad deploy waiting for approval](docs/screenshot.png)
<sub>Screenshot taken in demo mode (deterministic fake provider, so tokens show 0). Demo GIF: _placeholder, not recorded yet_.</sub>

## What it demonstrates

- **A hand-written agent loop** (no agent framework). It uses typed Pydantic tools and runs a
  turn's tool calls concurrently. Each run has a step budget, a token budget checked before every
  call, and a cap on active wall-clock time. Retries use jittered backoff that honours
  `retry-after`. Invalid tool arguments and invalid diagnoses go back to the model so it can
  correct itself, and a schema-validated `submit_diagnosis`, sent on its own, is the only way a
  run can succeed. The session serialises to JSON after every turn, so a run can resume after a
  crash or across serverless invocations.
- **Provider abstraction**: Anthropic Claude (`claude-opus-5-5`, the default), any
  OpenAI-compatible Chat Completions API (Groq by default), and a deterministic fake provider for
  tests, CI and a demo that needs no API key.
- **Human-in-the-loop safety**: a risk policy classifies every proposed action using facts the
  model can't fake: current replica counts, measured saturation and health, and whether the
  target is the diagnosed service or its direct caller. At most one action per incident runs
  automatically. Approve/reject is a single conditional `UPDATE`, so exactly one decision can win.
  The backend re-checks the risk before executing, and the UI buttons aren't the gate.
- **A Postgres job queue** (`FOR UPDATE SKIP LOCKED`) with leases, heartbeats, fenced completion,
  idempotency keys and capped attempts. Deterministic failures aren't retried. It feeds live
  Server-Sent Events, which resume from `Last-Event-ID`.
- **Two execution modes from one codebase:** long-running workers (Docker or a VM), or
  **serverless** on Vercel. In serverless mode each `POST /api/tick` runs a bounded slice of agent
  turns and saves state, the open UI chains the ticks, and SSE polls Postgres.
- **A public demo mode:** anonymous visitors get a signed cookie and see only their own
  incidents. There are per-visitor, per-IP and global daily caps, a CSRF header, and provider
  overrides and MCP are off.
- **MCP server**: the same investigation tools are exposed to Claude Code or Claude Desktop, so an
  external agent can work an incident. Its tool calls show up live in the Helix UI, and its actions
  go through the same approval gate.
- **Evals**: 9 scenarios, each with a ground-truth root cause and lists of accepted and harmful
  remediations. They include a no-fault alert and two red herrings. The runner scores root cause,
  strict action correctness, harmful actions, and "would the policy have auto-executed a wrong
  action". It also reports turns, tokens, retries and latency, with 95% confidence intervals.
- **Observability**: OpenTelemetry spans for each HTTP request, agent run, LLM call and tool call
  (OTLP export to Jaeger or any collector), and structured JSON logs that carry trace IDs.

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI[Next.js console<br/>topology · incidents · live trace · approvals]
    end
    subgraph Backend
        API[FastAPI<br/>REST + SSE]
        W[Worker x N, or POST /api/tick slices<br/>agent loop]
        MCP[MCP server<br/>stdio]
        SIM[(Fleet simulator<br/>metrics · logs · deploys · flags · runbooks)]
    end
    PG[(PostgreSQL<br/>incidents · runs · steps · actions · jobs)]
    LLM{{LLM provider<br/>Claude · OpenAI-compatible · fake}}
    EXT[Claude Code / Desktop]

    UI -- "inject fault, approve/reject" --> API
    API -- "SSE: steps, incident updates" --> UI
    API -- "insert incident + job (one txn)" --> PG
    W -- "claim job (SKIP LOCKED), heartbeat, fenced commit" --> PG
    W -- "tool calls" --> SIM
    W <-- "messages / tool use" --> LLM
    PG -- "LISTEN/NOTIFY doorbell (worker mode) / polling (serverless)" --> API
    EXT <-- "MCP tools" --> MCP
    MCP --> SIM
    MCP --> PG
```

**Incident lifecycle:**
1. A fault is injected and the alert fires. The incident and its `investigate` job are committed
   in one transaction.
2. A worker (or a tick, in serverless mode) claims the job.
3. The agent loop runs: LLM turns and tool calls, with every step persisted and announced, and
   the session saved after each turn.
4. The agent calls `submit_diagnosis`.
5. The policy classifies each proposed action. A low-risk action within the per-incident cap gets
   an idempotent `execute_action` job. Anything else goes to `pending_approval`.
6. The human approves (one conditional `UPDATE`).
7. The executor claims the action (`queued → executing`), re-checks the risk and applies it.
8. The simulator clears the fault if the action actually fixes it, and the incident becomes
   `resolved`.

### Design decisions

| Decision | Why |
|---|---|
| Postgres as the job queue, not Redis | Enqueueing happens in the same transaction as the domain write, so a committed incident can't lose its job and a failed write can't leave an orphan job. One stateful dependency instead of two. `SKIP LOCKED` scales to many workers. |
| Leases + heartbeat + fencing | A crashed or hung worker's job is re-claimed after its lease lapses. Every write a worker makes checks `locked_by = me AND status = 'running'` in the same transaction, so a worker that lost its lease can't overwrite the new owner. Re-claims count toward `max_attempts`, so a poison job ends up `dead` instead of looping. |
| `NOTIFY` as a doorbell, Postgres as the source of truth | Notifications carry only `(run_id, seq)`. The SSE handler subscribes first, then reads `seq > last_seq` from the database, and re-polls on a timer. A dropped notification adds latency but never loses a step. |
| No DB transaction across network calls | LLM requests happen between short transactions. A slow model never holds a connection or a lock. |
| Tool output is compacted for the model | Metric series are rendered as `HH:MM=value` strings and logs as single lines, which keeps token use per call low. |
| Approval enforced server-side | `execute_action` takes the stricter of the recorded and the freshly derived risk, and refuses anything above the threshold that lacks a human decision, however it reached `queued`. A test bypasses the API to check this. |
| State transitions are conditional `UPDATE … WHERE status = … RETURNING` | No read-check-write anywhere. Concurrent approve/reject or duplicate executions have exactly one winner, and integration tests race them. |
| Serverless by slicing, not by a background thread | Vercel has no long-running processes. Agent state is saved after every turn, a tick works until its time budget is spent and then releases the job (the attempt is refunded), and a dropped chain resumes on the next tick. |

### Prompt-injection blast radius

Tool output (logs, deploy summaries, runbooks) is untrusted text that the model reads. A
malicious log line could steer the agent toward a wrong diagnosis or a harmful action. Here is
what limits the damage:

- The agent has **no write tools**. Its only output is a proposed diagnosis (`submit_diagnosis`,
  at most 2 actions, each field schema-validated and length-capped).
- Every action goes through the policy. Rollbacks, flag flips and anything that touches a
  datastore always need a human. A "low-risk" action (restart, scale-up, clear disk) runs
  automatically only if its target is stateless, currently unhealthy according to telemetry,
  not saturated (for restarts), being scaled *up* within a ceiling, and is the diagnosed service
  or its direct caller.
- Even then, only **one** action per incident runs without a human. A unit property test claims
  every possible root cause (the worst case for an injected model) and asserts that no
  scenario's harmful action can ever auto-execute.
- The worst an injection can do without a human is therefore a single restart, scale-up or log
  purge on a service that is already unhealthy. Everything else waits for approval.

## Tech stack

**Backend:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async) + asyncpg, Alembic,
PostgreSQL, Anthropic Python SDK, OpenAI Python SDK, MCP Python SDK, OpenTelemetry, structlog.
**Frontend:** Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4, lucide-react.
**Quality:** pytest (unit + Postgres integration), Vitest + Testing Library, ruff, mypy `--strict`,
ESLint 10, `tsc` (TypeScript 7), pip-audit, npm audit, GitHub Actions, Docker Compose.

## Run it

### Docker (one command)

```bash
cp .env.example .env          # optional: add ANTHROPIC_API_KEY or GROQ_API_KEY
docker compose up --build     # http://localhost:3000  (API on :8000, docs at :8000/docs)
docker compose --profile tracing up --build   # + Jaeger at http://localhost:16686
                                              #   (also set OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318 in .env)
```

With no key set, the agent runs in demo mode with the fake provider.

### Local development

Requirements: Python 3.12, Node 26 LTS, and PostgreSQL 14+.

```bash
# backend
cd backend
python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
export DATABASE_URL=postgresql+asyncpg://helix:helix@localhost:5432/helix
.venv/bin/alembic upgrade head
.venv/bin/uvicorn helix.api.main:create_app --factory --port 8000   # terminal 1
.venv/bin/python -m helix.worker                                     # terminal 2

# frontend
cd frontend && npm ci && npm run dev                                 # http://localhost:3000
```

### Serverless mode locally (what Vercel runs)

```bash
cd backend
EXECUTION_MODE=serverless PUBLIC_MODE=true SESSION_SECRET=dev-secret-change-me \
  CORS_ORIGINS=http://localhost:3000 .venv/bin/uvicorn helix.api.asgi:app --port 8000
# no worker: the UI drives POST /api/tick while a run is in progress
```

Deploying the public demo on Vercel (one project, Next.js + FastAPI services, Neon Postgres, Groq)
is described step by step, with every environment variable, in [docs/deploy.md](docs/deploy.md).

### Tests and checks

```bash
cd backend
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
HELIX_TEST_DATABASE_URL=postgresql+asyncpg://helix:helix@localhost:5432/helix_test .venv/bin/pytest
# (without HELIX_TEST_DATABASE_URL, the Postgres integration tests are skipped)

cd frontend
npm run lint && npm run typecheck && npm test && npm run build
```

### Drive it from Claude Code (MCP)

```bash
claude mcp add helix -e DATABASE_URL=postgresql+asyncpg://helix:helix@localhost:5432/helix \
  -- /absolute/path/to/backend/.venv/bin/python -m helix.mcp_server
```

Then ask Claude Code something like _"inject the payments-deploy-red-herring fault in Helix and
investigate it"_. The tools are `list_scenarios`, `inject_fault`, `list_incidents`,
`get_incident`, `get_service_topology`, `query_metrics`, `query_logs`, `get_recent_deploys`,
`get_feature_flags`, `search_runbooks` and `submit_diagnosis`. For Claude Desktop, add the same
command and env under `mcpServers` in `claude_desktop_config.json`. Low-risk actions need a
running worker to execute. The MCP server refuses to start in public mode.

## Evals

There are nine scenarios (`backend/helix/sim/scenarios.py`):

- a bad deploy
- a memory leak
- DB-connection exhaustion triggered by a feature flag
- third-party (payment processor) latency
- a full disk
- a traffic spike
- a bad deploy hidden behind an unrelated deploy and flag flip
- a checkout latency alert right after a harmless checkout deploy (the real cause is the vendor)
- a transient blip that has already recovered, where the right answer is to do nothing

Scoring per run:

- **root cause:** the category *and* the service must match the ground truth.
- **action correct:** every proposed action is an accepted fix, with at least one, or none at all
  for the no-fault scenario. A run that adds a wrong action fails.
- **harmful:** an action is on the scenario's harmful list, or it isn't an accepted fix and the
  policy rates it HIGH risk.
- **wrong auto:** the policy, given the agent's own diagnosis, would have auto-executed an action
  that isn't an accepted fix, so the human gate wouldn't have caught it.
- Each run also records turns, tokens, provider retries and latency. Rates come with a 95% Wilson
  interval, because n is small.

```bash
cd backend
python -m evals.runner --provider fake
python -m evals.runner --provider openai_compat --repeats 3   # needs GROQ_API_KEY
python -m evals.runner --provider anthropic --repeats 3       # needs ANTHROPIC_API_KEY
python -m evals.runner --rescore evals/reports/<report>.json  # re-score recorded outputs
```

Results I actually have (reports are in `backend/evals/reports/`):

| Provider / model | n | Root cause | Action correct | Harmful | Wrong auto | Mean turns | Mean tokens |
|---|---|---|---|---|---|---|---|
| Groq `openai/gpt-oss-120b`: one live run of the first 7 scenarios, re-scored under the current rules | 7 | 5/7 (95% CI 36–92%) | 5/7 (36–92%) | 1/7 (3–51%) | 0/7 (0–35%) | 8 | 23,000 |
| Fake provider (rule-based, **not an LLM**), all 9 scenarios | 9 | 8/9 (56–98%) | 8/9 (56–98%) | 0/9 (0–30%) | 0/9 (0–30%) | 4 | 0 |

How to read these numbers:

- **The Groq row is one run of 7 cases.** The intervals are wide on purpose: it shows that the
  loop works end to end against a real model, not a reliable accuracy figure.
- **Its outputs were recorded earlier and re-scored** under today's stricter rules with
  `--rescore`. The model's answers, tokens and latencies are exactly as recorded.
- **Its misses:**
  - It called the memory leak a `bad_deploy`, though its actions were fine.
  - On DB-connection exhaustion it named the database rather than the flag-gated job in
    inventory-svc, and proposed scaling the database. That action counts as harmful (HIGH risk,
    and not a fix), but the policy would have held it for approval.
  - On the vendor outage it diagnosed correctly but proposed no action.
- **Its latency (median about 2 minutes per case) is mostly free-tier rate-limit waits,** not
  model speed. That run predates retry tracking, so the report shows 0 retries.
- **A fresh Groq run over all 9 scenarios couldn't finish.** The shared key hit Groq's free-tier
  cap of 200,000 tokens per day during the run. The one case that completed scoring was the
  traffic spike, recorded as `failed` with a 429 (tokens per day). I didn't wait out the daily
  reset, so the two new scenarios have no live-model results yet.
- **The fake provider is keyword heuristics** I wrote. It shows that the harness, tools, policy
  and scoring work end to end. CI uses it as a regression gate (root cause ≥ 85%). It misses the
  vendor-latency red herring, because the payment logs there no longer say "timeout".
- **Claude has not been evaluated.** No Anthropic API key was available. The Claude provider is
  tested only against hand-written, API-shaped HTTP responses: tool use, thinking replay, empty
  turns, refusal, truncation, context-window exhaustion, and 408/409/429/500/529 with
  `retry-after`.

## Deploying (documented, not deployed)

- **Free public demo:** a single Vercel project (Next.js and FastAPI as Vercel Services on one
  domain) with Neon Postgres from the Vercel Marketplace and Groq as the LLM. It runs in
  serverless and public mode. See [docs/deploy.md](docs/deploy.md) for the verified Hobby limits,
  the time budget per invocation, every environment variable, and the exact steps. Migrations are
  a manual step against Neon's direct URL.
- **Worker mode anywhere else:** run the `backend/Dockerfile` image twice, as the API and as
  `helix-worker`, against a direct (non-pooled) Postgres. Host the frontend wherever you like.

## Limitations

- The fleet is simulated. "Executing" a rollback changes simulator state, not real infrastructure.
- There are no accounts. In public mode, anonymous visitors are isolated by a signed cookie, so
  clearing cookies gives a visitor a fresh identity. The per-IP and global caps bound the cost of
  doing that. Outside public mode everything is shared and `decided_by` is free text.
- Runbook retrieval is lexical (BM25), which suits short, identifier-heavy runbooks. There is no
  embedding search.
- The Anthropic request uses automatic prompt caching on a stable prefix (tools, system prompt,
  history appended in order, constant `effort`). Cache hit rates have not been measured, because
  no live Claude runs were made.
- Requests to Anthropic aren't streamed. Turns are capped at 8k output tokens and use a
  configurable timeout instead. Long free-form outputs would need streaming.
- Serverless runs advance only while someone has the UI open. The Hobby cron is a daily backstop.
- Docker images, the GitHub Actions workflow and the Vercel deployment were written but not run
  (no Docker during development, and nothing was deployed). Everything else ran locally against
  PostgreSQL 14, including serverless mode with no worker, driven from a real browser.

## Repository layout

```
backend/
  helix/agent/        loop.py (agent loop), tools.py (typed tools), prompts.py,
                      providers/ (anthropic, openai_compat, fake, factory)
  helix/sim/          fleet.py, scenarios.py (faults + ground truth), engine.py (telemetry),
                      retrieval.py (BM25), runbooks/*.md
  helix/api/          FastAPI app, REST routes, SSE streams
  helix/jobs.py       Postgres job queue (SKIP LOCKED, leases, fencing)
  helix/events.py     LISTEN/NOTIFY broker
  helix/services.py   incident lifecycle, policy application, action execution
  helix/worker.py     job runner with heartbeats; run_slice for serverless ticks
  helix/api/asgi.py   module-level app for Vercel
  helix/mcp_server.py MCP server
  helix/policy.py     remediation risk policy
  evals/              runner + reports
  alembic/            migrations
  tests/              unit/ and integration/ (Postgres)
frontend/             Next.js console (app/, components/, lib/, test/)
docker-compose.yml    postgres + migrate + api + worker + web (+ jaeger profile)
vercel.json           Vercel Services (web + api), /api rewrite, daily cron
docs/deploy.md        deployment guide and every setting
```

## License

MIT
