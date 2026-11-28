# Helix — an autonomous on-call agent

Helix watches a small fleet of simulated microservices. When an alert fires, an LLM agent
investigates the way an on-call engineer would: it queries metrics and logs, checks recent
deploys and feature-flag changes, walks the dependency graph and searches the team's runbooks.
Then it submits a structured diagnosis and proposes remediations (rollback, restart, scale, flip
a flag, clear disk). Low-risk actions run automatically under a policy. Risky ones wait for a human
to approve them in the UI. Every investigation is persisted as a replayable trace and streamed live
to the browser.

> The microservices, their telemetry and the faults are **simulated** by a deterministic engine
> (`backend/helix/sim`). The agent, tool-use loop, job queue, persistence, streaming, approval
> gate, MCP server and evals are real.

![Helix console: an agent-diagnosed bad deploy waiting for approval](docs/screenshot.png)
<sub>Screenshot taken in demo mode (deterministic fake provider, so tokens show 0). Demo GIF: _placeholder, not recorded yet_.</sub>

## What it demonstrates

- **A hand-written agent loop** (no agent framework): typed Pydantic tools, several tool calls per turn,
  step and token budgets, retries with backoff that honour `retry-after`, invalid tool arguments
  and invalid diagnoses fed back to the model so it can correct itself, and a schema-validated
  `submit_diagnosis` as the only way a run can succeed.
- **Provider abstraction**: Anthropic Claude (`claude-opus-5-5`, the default), any
  OpenAI-compatible Chat Completions API (Groq by default), and a deterministic fake provider for
  tests, CI and a demo that needs no API key.
- **Human-in-the-loop safety**: a risk policy classifies every proposed action. The backend refuses
  to execute anything above the auto-execute threshold without a recorded human approval. The UI
  buttons are not the gate.
- **A Postgres job queue** (`FOR UPDATE SKIP LOCKED`) with leases, heartbeats, fenced completion and
  capped attempts, plus `LISTEN/NOTIFY` for live Server-Sent Events.
- **MCP server**: the same investigation tools are exposed to Claude Code or Claude Desktop, so an
  external agent can work an incident. Its tool calls show up live in the Helix UI, and its actions
  go through the same approval gate.
- **Evals**: 7 fault scenarios, each with a ground-truth root cause and lists of accepted and
  harmful remediations. A runner scores accuracy, action correctness, turns, tokens and latency.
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
        W[Worker x N<br/>agent loop]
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
    PG -- "LISTEN/NOTIFY doorbell" --> API
    EXT <-- "MCP tools" --> MCP
    MCP --> SIM
    MCP --> PG
```

**Incident lifecycle:** inject fault → alert fires → incident + `investigate` job committed
together → a worker claims the job → agent loop (LLM ⇄ tools; each step persisted and announced
over `NOTIFY`) → `submit_diagnosis` → policy classifies each action → low risk: an
`execute_action` job is queued; high risk: `pending_approval` → a human approves in the UI →
the action executes → the simulator clears the fault if the action actually fixes it → incident
`resolved`.

### Design decisions

| Decision | Why |
|---|---|
| Postgres as the job queue, not Redis | Enqueueing happens in the same transaction as the domain write, so a committed incident can't lose its job and a failed write can't leave an orphan job. One stateful dependency instead of two. `SKIP LOCKED` scales to many workers. |
| Leases + heartbeat + fencing | A crashed or hung worker's job is re-claimed after its lease lapses. Every write a worker makes checks `locked_by = me AND status = 'running'` in the same transaction, so a worker that lost its lease can't overwrite the new owner. Re-claims count toward `max_attempts`, so a poison job ends up `dead` instead of looping. |
| `NOTIFY` as a doorbell, Postgres as the source of truth | Notifications carry only `(run_id, seq)`. The SSE handler subscribes first, then reads `seq > last_seq` from the database, and re-polls on a timer. A dropped notification adds latency but never loses a step. |
| No DB transaction across network calls | LLM requests happen between short transactions. A slow model never holds a connection or a lock. |
| Tool output is compacted for the model | Metric series are rendered as `HH:MM=value` strings and logs as single lines, which keeps token use per call low. |
| Approval enforced server-side | `execute_action` re-derives the risk and refuses anything above the threshold that lacks a human decision, however it reached `queued` (covered by a test that bypasses the API). |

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
running worker to execute.

## Evals

Seven scenarios (`backend/helix/sim/scenarios.py`): bad deploy, memory leak,
DB-connection exhaustion triggered by a feature flag, third-party latency, disk full, traffic
spike, and a bad deploy hidden behind an unrelated deploy and flag change (red herring). A case
scores as correct when the agent names the right category **and** service. An action counts as
correct when at least one proposed action is an accepted fix and none is on the harmful list
(for example, restarting the primary database).

```bash
cd backend
python -m evals.runner --provider fake
python -m evals.runner --provider openai_compat          # needs GROQ_API_KEY
python -m evals.runner --provider anthropic --repeats 3  # needs ANTHROPIC_API_KEY
```

Results I actually ran (full reports are in `backend/evals/reports/`):

| Provider / model | Root cause | Action correct | Harmful | Resolves fault | Mean turns | Mean tokens |
|---|---|---|---|---|---|---|
| Groq `openai/gpt-oss-120b`, 1 run × 7 scenarios | **6/7 (85.7%)** | 5/7 (71.4%) | 0/7 | 5/7 | 8 | 23,000 |
| Fake provider (rule-based, **not an LLM**) | 7/7 | 7/7 | 0/7 | 7/7 | 4 | 0 |

How to read these numbers:
- The Groq run is a single pass on the free tier. Its latency (p50 118 s) is mostly waiting
  out rate limits (8k tokens per minute; 58 rate-limited retries during the run), so it doesn't
  reflect model speed. Its misses: it called the memory leak a `bad_deploy` (the leak did ship in a
  deploy, but the scenario's ground truth is `memory_leak`). On DB-connection exhaustion it
  proposed scaling the database instead of turning off the offending flag. On the payments
  vendor outage it diagnosed correctly but proposed no action.
- The fake provider's 7/7 only shows that the harness, tools and scoring work end to end. It is
  keyword heuristics I wrote against these scenarios, and CI uses it as a regression gate.
- **Claude has not been evaluated yet.** No Anthropic API key was available while building this.
  The Claude provider is covered by tests against hand-written, API-shaped HTTP responses (tool use,
  thinking-block replay, refusal, truncation, 429/529 + `retry-after`), but no live Claude numbers
  exist. Run the command above to produce them.

## Deploying (documented, not deployed)

A realistic low-cost path:

1. **Database:** managed Postgres (Neon, Supabase, Fly Postgres, or RDS). Run
   `alembic upgrade head` as a release step.
2. **API and worker:** the same `backend/Dockerfile` image on Fly.io, Railway or Render, as two
   processes: `uvicorn helix.api.main:create_app --factory` (HTTP service) and `helix-worker`
   (background worker; scale horizontally). Set `DATABASE_URL`, `ANTHROPIC_API_KEY` or
   `GROQ_API_KEY`, `CORS_ORIGINS=https://<your-vercel-domain>`, and optionally
   `OTEL_EXPORTER_OTLP_ENDPOINT` (Honeycomb, Grafana Cloud, etc.). The API needs a direct
   (non-pooled, session-mode) Postgres connection for `LISTEN`.
3. **Frontend:** `frontend/` on Vercel with `NEXT_PUBLIC_API_URL=https://<api-host>`.
4. **Before exposing it publicly:** add authentication. There is none today, so anyone who can
   reach the API can approve actions. Also add rate limiting on fault injection, since every
   injection costs LLM tokens.

## Limitations

- The fleet is simulated. "Executing" a rollback changes simulator state, not real infrastructure.
- There is no auth or multi-tenancy, and approvals record a free-text `decided_by`.
- Runbook retrieval is lexical (BM25), which suits short, identifier-heavy runbooks. There is no
  embedding search.
- The Anthropic request uses automatic prompt caching on a stable prefix (tools, system prompt,
  history appended in order, constant `effort`). Cache hit rates have not been measured, because
  no live Claude runs were made.
- Docker images and the GitHub Actions workflow were written but not run on this machine (no
  Docker during development). Everything else was run locally against PostgreSQL 14.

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
  helix/worker.py     job runner with heartbeats
  helix/mcp_server.py MCP server
  helix/policy.py     remediation risk policy
  evals/              runner + reports
  alembic/            migrations
  tests/              unit/ and integration/ (Postgres)
frontend/             Next.js console (app/, components/, lib/, test/)
docker-compose.yml    postgres + migrate + api + worker + web (+ jaeger profile)
```

## License

MIT
