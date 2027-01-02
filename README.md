# Helix

Paste a web address. Helix says whether the site is broken, why, and how it knows: the evidence,
the time each step took, and the step that failed.

- **On the web:** <https://helix-tau-taupe.vercel.app>. It checks a site once. No account.
- **In your own repository:** a GitHub Action that checks your sites on a timer and keeps one issue
  per outage. [Set it up in five minutes](#set-it-up-in-five-minutes).
- **On your own computer:** the command `helix check`, also for sites inside your own network.

All three use the same engine, in [`watcher/`](watcher). It follows fixed rules. There is no
language model in it.

## What it tells you

Opening a page takes five steps. Helix takes them one by one and times each:

| Step | What can go wrong there |
|---|---|
| Name lookup | The domain has expired, or its DNS records are gone |
| Connection | Nothing is listening, or the host turns visitors away |
| Security | The certificate has expired, or belongs to another name |
| Waiting | The app crashed, its host paused it, or its database is down |
| Reading | The answer starts but never finishes |

The website gives one of four verdicts:

- **Working.** The site answered with a status from 200 to 299.
- **Broken.** It failed twice, a few seconds apart. One bad moment is not an outage.
- **Could not check.** Helix cannot tell. For example, a firewall or a login turned it away, or the
  site took the request and stayed silent, as a sleeping free app does.
- **Not allowed.** Helix has [a rule against this address](#what-helix-refuses-to-check-and-why).

When no complete answer comes, Helix also asks a small page at Google or Cloudflare. If neither
answers, the trouble is in Helix's own network, and it says so instead of blaming the site.

### Causes it can name

Each cause comes with a confidence, and the confidence comes from how the rule was made:

| Cause | Confidence |
|---|---|
| Name not found. Certificate expired, self-signed or made for another name. Connection refused. No answer in time | high |
| Vercel: page or deployment missing. Render: no such service | high: this signal was seen on a real site |
| The database or another part is down, **if your health page says so** in JSON | high: your app says it |
| Vercel: project paused, function crashed or timed out. Supabase: paused or over quota. Neon: compute cannot be reached | medium: the host documents the signal, but we have not seen it live |
| Render: suspended or asleep. Neon: compute time used up | low: only other users have reported the signal |

The rules are in [`causes.py`](watcher/helix_watcher/causes.py), and recorded or documented answers
to test them are in [`watcher/tests/fixtures/`](watcher/tests/fixtures).

### What it cannot tell you

- **Why an app answers with a plain 500.** A bad release, a missing setting and a dead database look
  the same from outside. Helix then says "not known" and lists what it saw. A health page that names
  the broken part fixes that, such as `{"status": "degraded", "checks": {"database": false}}`.
- **Whether the page is right.** A page can load with the wrong words on it. In your own repository
  you can add `expect_text` or `expect_json`. The website has no such setting.
- **What visitors elsewhere see.** Helix looks from one place, without signing in.

## Set it up in five minutes

This runs Helix as a GitHub Action in a repository of yours. It needs no server, no database and no
secrets of yours. It uses the token that GitHub gives each run, to write issues.

1. Put a `helix.yml` in the top folder of the repository:

   ```yaml
   sites:
     - name: My shop
       checks:
         - https://my-shop.example.com/
   ```

   [`watcher/examples/helix.yml`](watcher/examples/helix.yml) shows every setting.
2. Copy [`watcher/examples/workflow.yml`](watcher/examples/workflow.yml) to
   `.github/workflows/helix.yml` in the same repository. The line that runs Helix is
   `uses: kishorep26/helix@v2`.
3. Push both files. Open the **Actions** tab, choose **Helix** and press **Run workflow**. The page
   of the run shows a table with the result of each check.

To see what would be posted without posting it, give the action the input `dry-run: true`.

To try it on your own computer first, with Python 3.12 or newer:

```bash
git clone https://github.com/kishorep26/helix
cd helix
pip install ./watcher
cp watcher/examples/helix.yml .   # then put your own sites in it
helix validate                    # is helix.yml correct?
helix check --dry-run             # check the sites, show the issues it would open
```

### When it opens and closes an issue

- **A failure must repeat.** A failing page is asked up to three times in the same run, with pauses
  of 10 and 20 seconds. On Render the pauses are 30 and 60 seconds, because a free app needs time to
  wake. If a later try works, no issue is opened.
- **One issue per site.** It holds the likely cause, the evidence and a next step. While the site
  stays broken, Helix keeps the description up to date and comments only when the cause is new.
- **An issue closes** when every page of the site works twice in a row in the same run. A comment
  says how long the outage lasted, as far as Helix could see between two runs.
- **"Could not check" is not an outage.** It opens no issue, and an open one stays as it is.
- **If you close an issue while the site is still down,** the next run opens a new one. To stop
  watching a site, remove it from `helix.yml`, then close its issue.

Helix looks for passwords, tokens, cookies and email addresses and removes them before it posts
anything. That is a safety net and not a guarantee, so use a private repository if your error pages
show private data.

### Exit codes

The action uses `--exit-zero`, so that a run fails only when Helix itself needs attention.

| What happened | `helix check` | with `--exit-zero` |
|---|---|---|
| Every site works | 0 | 0 |
| A site is failing | 1 | 0, and the issue tells you |
| A site turned Helix away or could not be read | 3 | 0, with a warning on the page of the run |
| Helix could not do its job: no network, an address that is not allowed, an error of its own, or an issue it could not read or write | 3 | 3 |
| `helix.yml`, the command line or the GitHub settings are wrong | 2 | 2 |

If more than one applies, the run ends with 3 rather than 1.

### Sites inside a private network

Helix refuses an address that leads into a private network, also when a public name leads there. A
settings file could otherwise be used to read from the network that Helix runs in. If you want such
a site checked, say so for that site:

```yaml
sites:
  - name: My intranet
    allow_private: true
    checks:
      - http://intranet.example.com/
```

- It covers only the hosts named in the site's `checks`. A redirect to another private host is still
  refused.
- It has to run where the site can be reached: on your own computer, or on a runner of your own.
  GitHub's runners cannot see your network.
- If that network has no internet, list addresses in it under `control_urls`, at the top level of
  `helix.yml`. Helix asks them to find out whether its own network works.
- This setting came with release 2.1.0. Release 2.0.0 does not know it and does not refuse private
  addresses. If `helix validate` says that `'allow_private' is not a setting here`, you have 2.0.0.
  The tag `v2` stands for the newest release 2, so `uses: kishorep26/helix@v2` gets the setting once
  `v2` points at 2.1.0 or later.

The website has no such setting. It never opens a private address.

### How often

The example runs every 30 minutes. Before you change that, consider what the sites and GitHub do.
These are other companies' rules, and they can change:

- GitHub's own runners are free for public repositories. Private ones have a monthly allowance, and
  every run counts as at least one minute.
- GitHub can start timed runs late. It turns them off in a public repository without activity for 60
  days.
- A check that reaches a sleeping free database, such as one on Neon, wakes it and uses up some of
  its allowance. Frequent checks can keep it awake all the time.
- A free Render app goes to sleep after 15 minutes without visitors. More frequent checks keep it
  awake.

## Ask Helix to stay away

If Helix visits your site from the website and you do not want that, you do not need to contact
anyone. Put a plain text file on the site:

```
https://your-site/.well-known/helix.txt
```

with this line in it:

```
opt-out
```

Then enter the name of the site on [About the checks](https://helix-tau-taupe.vercel.app/about-checks#opt-out).
Helix reads the file, and from then on refuses every check of that name and of all names below it.

- The file is the proof that you own the site. So Helix asks for it over https on that exact name,
  and does not follow redirects.
- To let Helix visit again, change the line to `opt-in` and have the file read once more.
- Helix reads the file only when somebody asks it to. Reading it counts as one check.
- Where the list is kept depends on how the service is deployed. With the stop-gap store it can be
  lost in a restart. `/api/about` and the page say whether it lasts.
- This is for the website. Somebody who runs Helix themselves chooses the sites in their own
  `helix.yml`, and that does not read the file.

## Limits

The website is free, and it sends requests to sites of other people. So each limit protects one of
the two. They are set in [`limits.py`](backend/helix/limits.py),
[`guard.py`](watcher/helix_watcher/guard.py) and [`probe.py`](watcher/helix_watcher/probe.py), and
`/api/about` reports the ones in force.

| What | Limit |
|---|---|
| One visitor | 10 checks in 10 minutes, 30 in 24 hours |
| One site | 6 checks in 10 minutes |
| One server address, for all sites on it | 30 checks in 10 minutes |
| Everyone together | 300 checks in 24 hours |
| At the same time | 5 checks, at most 2 of them for one visitor |
| At the same time, on onrender.com | 2 checks, at most 1 of them for one visitor |
| The same address again within 60 seconds | the earlier result is shown |
| One try | 10 seconds, or 90 on onrender.com |
| A whole check | 25 seconds, or 120 on onrender.com |
| Second try | once, 3 seconds after a failure |
| Redirects | 5 |
| Read from a page | the first 256 KB |

A visitor is an IPv4 address or an IPv6 `/48` network, so people on the same network count together.
A refused address counts as one of the visitor's checks too. If Helix cannot read or write its
counters, it makes no check at all.

In your own repository other numbers apply: up to 50 checks in one `helix.yml`, a time limit of 30
seconds per try (120 on Render, up to 180 if you set `timeout`), 20 redirects, and the first 1 MB of
a page.

## What Helix refuses to check, and why

Anyone can type an address into the website, and a redirect can lead anywhere. Without rules, a
stranger could use Helix to reach into the network it runs in, or to bother somebody else's server.

| Refused | Why |
|---|---|
| Names that lead to private, reserved or cloud-internal addresses | They could be a router, a database, or the place where cloud machines hand out their own keys |
| IP addresses instead of names, also in disguise, such as `2130706433` | Public sites have names, and a number is the usual way to aim at something internal |
| Names that only work inside a network, such as `localhost` or `printer.local` | Same reason |
| Any port but 443 for https and 80 for http | Helix looks at websites. It does not scan ports |
| Schemes other than `https://` and `http://`. If you type none, Helix adds `https://` | Same reason |
| Addresses with a user name or password in them | Helix should never receive one |
| Helix's own addresses | A check would start checks without end |
| Sites that opted out | Their owners said no |

Each rule is applied to the address that was typed and again to every redirect. Helix looks a name up
once, checks all the addresses it gets, and connects only to those. A name server that changes its
answer in between gains nothing. The rules are in [`guard.py`](watcher/helix_watcher/guard.py), and
the attempts to get around them are in
[`test_guard.py`](watcher/tests/test_guard.py), [`test_hosted.py`](watcher/tests/test_hosted.py) and
[`test_hostile.py`](watcher/tests/test_hostile.py).

Helix also cannot check a site that only has an IPv6 address. It then says "could not check".

## What the website keeps

- A result, for 60 seconds, to answer the same question again.
- Counts for the limits. Visitors, sites and servers are stored as salted hashes. Rows older than 48
  hours are deleted at the next check.
- The names of sites that opted out.
- One log line per check, with the name of the site, the outcome and the time it took. It does not
  say who asked.

## How it is built

```
browser -> frontend/  Next.js pages: /, /about-checks, and the error pages
              |
              | /api/*
              v
           backend/   FastAPI: limits, opt-outs, one shape for every error
              |  \
              |   +-> SQLite file, memory, or Turso: counters, opt-outs, recent results
              v
           watcher/   the engine: guard, probe, rules for causes, wording
              ^
              |
           `helix` command and GitHub Action (action.yml) -> GitHub issues
```

- **`watcher/`** is the Python package `helix_watcher`. Its only dependency is PyYAML. It speaks HTTP
  on plain sockets, because it has to know which step failed and hold all steps to one deadline.
- **`backend/`** never decides what is broken. It counts first, then lets the engine look. Each limit
  is decided in one SQL statement, so two requests at the same moment cannot both take the last
  place.
- **`frontend/`** writes everything that comes from a checked site as text, never as markup.

| Route | What it does |
|---|---|
| `POST /api/check` | Checks `{"address": "..."}` |
| `POST /api/opt-out` | Reads the opt-out file of `{"host": "..."}` |
| `GET /api/about` | The limits, the User-Agent and the opt-out rule |
| `GET /api/health` | Whether the counters can be read and written |

The two `POST` routes need the header `X-Helix-Client`, with any value. It is not a login. It stops
other websites from spending a visitor's checks.

## Run and test it locally

You need Python 3.12 or newer, [uv](https://docs.astral.sh/uv/) for the server, and Node 26.

### The engine

```bash
cd watcher
python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/pytest -q
```

### The server

```bash
cd backend
uv run --all-extras ruff check . && uv run --all-extras mypy
uv run --all-extras pytest -q
HELIX_ENV=local uv run --all-extras --with uvicorn uvicorn helix.api.asgi:app --port 8000
```

With `HELIX_ENV=local` every setting has a default, and the counters are in a SQLite file in the
temporary folder. [`.env.example`](.env.example) lists the settings. They are read from the
environment, and no file is loaded by itself.

```bash
curl -s localhost:8000/api/check -H 'X-Helix-Client: me' -d '{"address": "example.com"}'
```

### The pages

```bash
cd frontend
npm ci
npm run dev          # http://localhost:3000, sends /api/* to http://localhost:8000
npm run lint && npm run typecheck && npm test
npm run build && npm run size   # the home page may load at most 125 KB of JavaScript, compressed
```

Set `HELIX_API_URL` if the server runs somewhere else.

[CI](.github/workflows/ci.yml) runs all of these checks, looks for known faults in the dependencies,
and runs the GitHub Action itself once without posting.

## Deploy

Helix runs on Vercel as one project with two services, described in [`vercel.json`](vercel.json).
[`docs/deploy.md`](docs/deploy.md) has every setting, and what to do before it faces the public.

## Not built yet

- Watching a site from the website, with alerts by ntfy, Discord or Slack and a public status page.
  The server side is written and [switched off](docs/deploy.md#watching), and the pages are missing.
  Until then the website checks once, and only the Action checks on a timer. It opens GitHub issues,
  and GitHub sends its own notifications about those.
- Alerts by browser push.
- A warning before a certificate expires. Helix names an expired one, and the result shows the date
  of a valid one.

## The earlier Helix

This repository used to hold something else: a language model agent that investigated simulated
incidents. None of it is left in the code. The tag
[`v2.0.0`](https://github.com/kishorep26/helix/tree/v2.0.0) still has it, next to the first version
of the engine.

## Licence

[MIT](LICENSE). The fonts in `frontend/public/fonts/` have their own licences next to them.
