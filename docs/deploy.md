# Deploying Helix on the web

One Vercel project with two services, described in `vercel.json`: `web` (`frontend/`, Next.js) and
`api` (`backend/`, FastAPI, entry point `helix.api.asgi:app`). Requests to `/api/*` go to `api`.

The checking engine is in `watcher/`, next to `backend/`. Vercel ships only a service's own folder,
so the engine cannot be found as source there: `backend/pyproject.toml` lists it as the dependency
`helix-watcher` and `[tool.uv.sources]` points that name at `../watcher`. Vercel builds with uv and
installs it. With pip, install both in one command (`pip install ../watcher -e ".[dev]"`), so pip
never looks for that name on the public index.

A check can take 25 seconds, and 120 for a sleeping site on Render. A round of watching stops after
240 seconds. So `vercel.json` gives the function 300 seconds, the most that the free plan allows.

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

For watching, which is off unless `HELIX_WATCHING` is `true`:

| Variable | Production | Meaning |
|---|---|---|
| `HELIX_WATCHING` | `true` | Switches watching on. Without it watching is off. It needs `HELIX_STORE=turso`, or `sqlite` on your own computer, and refuses `memory`. |
| `CRON_SECRET` | required for watching, secret | At least 32 random characters. Vercel sends it with every run of the schedule, and `/api/tick` refuses everybody else. |
| `HELIX_CHANNEL_KEY` | required for watching, secret | Encrypts where alerts go. Make one with the command below. To change it, put the new key in front of the old one, separated by a comma. A channel whose key is gone is turned off. |
| `HELIX_MAX_WATCHES` | `25` | How many watches can be live at once, from 0 to 500. `0` takes no new ones and keeps the others. |

```bash
python3 -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Behind another platform than Vercel, first check `backend/helix/api/visitor.py`: it believes the
`X-Forwarded-For` header, which is only right when the platform replaces what visitors send.

## Before it faces the public

- `HELIX_STORE=turso`. With the stop-gap store every server counts for itself and opt-outs are lost.
- One firewall rule that limits how often one address may call anything below `/api/` (the free plan
  has one such rule). The limits in the code stop checks, but each refused request still costs a
  function call, and nothing in the code can prevent that.
- *Enable access to System Environment Variables* is ticked. Without it Helix does not know all of
  its own names.

## Watching

`vercel.json` has a schedule that calls `POST /api/tick` every 30 minutes. While watching is off, a
run checks nothing and asks no database: it ends with `{"status": "off"}`, or with 401 if there is
no `CRON_SECRET` yet, which Vercel then lists as a failed run. Each run still starts the function.

- Runs come up to 15 minutes late, so checks are 15 to 45 minutes apart. Vercel drops a run that it
  cannot deliver within 45 minutes and repeats none. The next one takes what is due.
- To start a round by hand, send the secret and an execution id that was not used before:
  `curl -X POST …/api/tick -H "Authorization: Bearer …" -H "ce-id: by-hand-1"`. Another timer can do
  the same.
- A site that kept silent in one round gets a single try of 90 seconds in the next, because it may
  only have been asleep. At most two such waits run at once, and none starts after 120 seconds. What
  does not fit stays due for the next round.
- When all places are taken, a new watch ends the one that has gone longest without a confirmed
  channel, but never within 7 days after its start or its last renewal. So watches that somebody
  only tried out, or whose private link got lost, do not hold a place for 90 days. Whoever confirms
  a channel keeps the place, also if that is one visitor who starts 3 watches every day.
- Once a day a round also reads the `robots.txt` of each watched site. Only a group that names
  `helix-watcher` counts, and only what stands in the first 16 KB. If it forbids the page, the watch
  ends with one last alert.
- `/api/health` answers 503 with `watching_late` when no round has finished for 75 minutes and there
  is a live watch that its visitor has not paused.
- `HELIX_PAUSED=true` is for all of Helix, unlike the pause of a single watch. It stops checks and
  alerts. Visitors can still look at their watches, renew them and delete them.
  `HELIX_WATCHING=false` closes those pages too. Old rows of watches are deleted at the end of a
  round, so in both cases **nothing deletes them**. To end watching for good, empty the tables in the
  database.
- A new `HELIX_SALT` makes codes that are on their way useless. Watches and channels stay.

### Before watching faces the public

Set up, before the deployment that switches watching on:

- `HELIX_STORE=turso`, with its address and token. In production watching does not start with another
  store.
- `CRON_SECRET` is set **before** the deployment that has the schedule. Otherwise the runs come
  without it.
- `HELIX_CHANNEL_KEY` is set, and a copy is kept in a safe place. Without it every channel is lost.
- One firewall rule limits how often one address may call **all of `/api/`**. Looking up a wrong link
  costs a question to the database, and nothing in the code limits that.
- *Enable access to System Environment Variables* is ticked. Without it Helix does not know all of
  its own names.

Seen with your own eyes, after that deployment:

- One real round on Vercel has ended with `{"status": "done"}`, and `/api/health` is fine an hour
  later.
- A page of your own, broken on purpose, has sent one real alert through each of ntfy, Discord and
  Slack, and another one when it worked again.
- After a week, the Usage page on Vercel shows how much processor time is left for all projects
  together. Read it before you raise `HELIX_MAX_WATCHES`.

## Working on the API

```bash
cd backend
python3.12 -m venv .venv && .venv/bin/pip install ../watcher -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest -q
```
