# Deploying Helix on the web

One Vercel project with two services, described in `vercel.json`: `web` (`frontend/`, Next.js) and
`api` (`backend/`, FastAPI, entry point `helix.api.asgi:app`). Requests to `/api/*` go to `api`.

The checking engine is in `watcher/`, next to `backend/`. Vercel ships only a service's own folder,
so the engine cannot be found as source there: `backend/pyproject.toml` lists it as the dependency
`helix-watcher` and `[tool.uv.sources]` points that name at `../watcher`. Vercel builds with uv and
installs it. With pip, install both in one command (`pip install ../watcher -e ".[dev]"`), so pip
never looks for that name on the public index.

A check can take 25 seconds, and 120 for a sleeping site on Render. The time limit of the function
must be at least 180 seconds.

## Settings of the API

Environment variables, read once at the start. With a wrong or missing value the service does not
start, and its error names the variable without repeating the value.

| Variable | Production | Meaning |
|---|---|---|
| `HELIX_CONTACT` | required | Full `https://` address of the page about the checks. Every checked site sees it in the User-Agent. |
| `HELIX_SALT` | required, secret | At least 32 random characters. Visitors and sites are counted by hashes made with it. A new one starts all counts again. |
| `HELIX_STORE` | `turso` | `turso`, `sqlite` or `memory`. Locally `sqlite` is the default. |
| `TURSO_DATABASE_URL` | required for `turso` | `libsql://…` or `https://…` |
| `TURSO_AUTH_TOKEN` | required for `turso`, secret | A token that may read and write. |
| `HELIX_ALLOW_STOPGAP_STORE` | `false` | `true` accepts `memory` or `sqlite` in production. Each server then counts for itself, so the limits can be passed several times over, and opt-outs can be forgotten. |
| `HELIX_OWN_HOSTS` | optional | More host names that lead to Helix, separated by commas. Helix refuses to check them. Vercel's names for the deployment, and the pattern of its names for all other deployments of the project, are added by themselves, if *Enable access to System Environment Variables* is ticked in the project's settings. The region in `/api/about` needs that too. |
| `HELIX_PAUSED` | `false` | The off switch: `true` answers every check with "Helix is paused" and does no work. A change needs a redeploy on Vercel. |
| `HELIX_ENV` | `production` | `local` asks for the local rules, with a default for everything. Ignored on Vercel. |
| `HELIX_SQLITE_PATH` | | File for `sqlite`. Locally a file in the temporary folder. |

Behind another platform than Vercel, first check `backend/helix/api/visitor.py`: it believes the
`X-Forwarded-For` header, which is only right when the platform replaces what visitors send.

## Before it faces the public

- `HELIX_STORE=turso`. With the stop-gap store every server counts for itself and opt-outs are lost.
- One firewall rule that limits how often one address may call anything below `/api/` (the free plan
  has one such rule). The limits in the code stop checks, but each refused request still costs a
  function call, and nothing in the code can prevent that.
- *Enable access to System Environment Variables* is ticked. Without it Helix does not know all of
  its own names.

## Working on the API

```bash
cd backend
python3.12 -m venv .venv && .venv/bin/pip install ../watcher -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest -q
```
