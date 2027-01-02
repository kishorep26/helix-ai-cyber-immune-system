# Helix

Paste a web address. Helix says whether the site is broken, why, and how it knows: the evidence,
the time each step took, and the step that failed.

- **On the web:** <https://helix-tau-taupe.vercel.app>. It checks a site once, or
  [keeps watching it](#watch-a-site) and sends you a message when it breaks. No account.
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
  site took the request and stayed silent, as a sleeping free app does. A watch can find out more:
  see [what counts as broken](#what-counts-as-broken).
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
  you can add `expect_text` or `expect_json`. The website has no such setting, also not for a watch.
- **What visitors elsewhere see.** Helix looks from one place, without signing in.

## Watch a site

A watch checks one address about every half hour. It tells you when the site breaks, when the cause
changes, and when the site works again.

1. Open [the page for a new watch](https://helix-tau-taupe.vercel.app/watch), or check a site and
   press **Watch this site** below the result. Helix checks the address once before it starts.
2. Save the private link.
3. Choose ntfy, Discord or Slack, and type the code that Helix sends there. You can also do this
   later, but until then you hear nothing.

### The two links

| Link | What it is for |
|---|---|
| Private, `/manage#…` | See the evidence, add and remove alerts, pause, renew and delete. Whoever has it can do all of that |
| Public, `/status/…` | The name of the site, its state, the times of recent checks, the last 90 days and the incidents. Each incident has a page of its own |

**A lost private link cannot be recovered.** Helix keeps only a hash of the key in it, and there is no
account or email to ask for a new one. Without the link nobody can change the watch. It runs until it
ends by itself. If the link got into the wrong hands, replace it on the private page: the old one
stops working at once.

The public page shows no evidence, no path of the address and nothing about alerts. Search engines
are asked not to list it.

### How often it looks

A schedule starts a round of checks every 30 minutes. The host may start a round up to 15 minutes
late, so two checks are usually 15 to 45 minutes apart. Helix can miss a short failure in between,
and the times of an incident are the times when Helix looked. If there was no check for an hour, the
page says "No data" and does not repeat the last result.

### What counts as broken

- **A failure must repeat.** As in a single check, Helix tries again 3 seconds after a failure. If
  both tries fail, it opens an incident and sends an alert.
- **Silence needs two rounds.** A site that takes the request and never answers may only be asleep. In
  the first round it counts as "could not check". In the next round it gets one try of up to 90
  seconds. If it answers, it works, and the private page says that it was slow to start. If it stays
  silent, it is broken. Names on onrender.com get the long wait in every check, so there one check is
  enough.
- **Two good answers in a row,** in the same round, close an incident.
- **"Could not check" opens and closes nothing.**

Each cause is told once in an incident. If the site goes back to an earlier cause, no new message
comes.

### Alerts

A watch can have 3 channels:

- **ntfy:** Helix makes up a topic that cannot be guessed, and shows it once. Subscribe to it in the
  app. Whoever knows the topic can read the alerts.
- **Discord and Slack:** make a webhook there and paste its address.

Helix sends a code of 6 digits to each new channel. It works for 15 minutes and 5 tries. No alert goes
to a channel before its code was typed, so nobody can send alerts to a stranger.

- Alerts go out at the end of a round. If a service does not take one, Helix tries again in later
  rounds, 8 times in all, and then drops it. The private page shows when a message did not get
  through.
- If Discord or Slack says that a webhook is gone, Helix switches the channel off. Add a new one.
- A channel that you add while the site is broken hears only about the next change.
- In rare cases an alert comes twice, when a round was cut off just after sending it.

### Pause, end and renewal

- **Pause** stops the checks and the alerts until you resume. Alerts that were not sent yet are
  dropped. A paused watch keeps its place, and it still ends on the same day.
- **A watch ends after 90 days.** In the last week a reminder goes to your confirmed channels, unless
  the watch is paused. Renewing starts the 90 days again. An ended watch can be renewed for 30 more
  days, if there is a free place. Then it is deleted.
- **Places are limited.** Helix watches 25 sites at a time, unless whoever runs it sets another number.
  When all places are taken, a new watch takes the place of one without a confirmed channel: the one
  that was started or renewed the longest time ago, but never one from the last 7 days. So confirm a
  channel, and the watch keeps its place. If no watch has to give way, Helix says that it is full.

### robots.txt

Helix reads the `robots.txt` of a site when a watch starts, and again in the first round after 24
hours. Only a group that names `helix-watcher` counts:

```
User-agent: helix-watcher
Disallow: /
```

If that forbids the page, the watch does not start, or it ends with a last message. Rules for all
robots (`User-agent: *`) do not count, because Helix opens one page that somebody asked for and
follows no links in it. Only the first 16 KB of the file are read, and a file that cannot be read
counts as no rule. A single check does not read it.

### Delete a watch

Press **Delete everything now** on the private page. It removes the address, the results, the
incidents, the channels and both links at once. The public page can stay in a cache for 30 more
seconds. Messages that were already sent stay in ntfy, Discord or Slack.
[What the website keeps](#what-the-website-keeps) lists the little that remains.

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
Watches of these names end at the next round, and their public pages no longer show any history. A
paused watch is not checked anyway, and it cannot be resumed.

- The file is the proof that you own the site. So Helix asks for it over https on that exact name,
  and does not follow redirects.
- To let Helix visit again, change the line to `opt-in` and have the file read once more.
- Helix reads the file only when somebody asks it to. Reading it counts as one check.
- The list lasts when it is kept in a database, which watching needs anyway. Somebody who runs the
  website with the stop-gap store in memory can lose it in a restart. `/api/about` and the page say
  which it is.
- To stop only watches, and not single checks, a rule in [`robots.txt`](#robotstxt) is enough.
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

For watching:

| What | Limit |
|---|---|
| Live watches, for everyone together | 25, set by `HELIX_MAX_WATCHES` |
| Live watches of one site | 3 |
| New watches of one visitor | 3 in 24 hours |
| Channels of one watch | 3 |
| Messages with a code | 10 for one visitor, 6 for one channel and 100 for everyone, in 24 hours |
| Checks at the same time in one round | 10, at most 2 of them long waits for a silent site |
| One round | starts no check after 120 seconds and stops at 240. What is left stays due |

Starting a watch counts as one of the visitor's checks. For the site it counts twice, once for the page
and once for `robots.txt`. The checks of a running watch do not count against the limits for single
checks.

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

For a watch there are two more, because Helix has to store its address:

| Refused | Why |
|---|---|
| Addresses with a question mark and something after it, or with a part that looks like a key | They may hold a secret |
| Pages that a rule for `helix-watcher` in [`robots.txt`](#robotstxt) forbids | The site said no |

Each rule is applied to the address that was typed and again to every redirect. Helix looks a name up
once, checks all the addresses it gets, and connects only to those. A name server that changes its
answer in between gains nothing. In a watch the rules apply again in every round. They are in
[`guard.py`](watcher/helix_watcher/guard.py), and the attempts to get around them are in
[`test_guard.py`](watcher/tests/test_guard.py), [`test_hosted.py`](watcher/tests/test_hosted.py) and
[`test_hostile.py`](watcher/tests/test_hostile.py).

Alerts go to three fixed hosts only: `ntfy.sh`, `discord.com` and `hooks.slack.com`. Helix never calls
an address that somebody pasted. It takes the id and the token out of a webhook and builds the request
itself, in [`channels.py`](backend/helix/channels.py).

Helix also cannot check a site that only has an IPv6 address. It then says "could not check".

## What the website keeps

For single checks:

- A result, for 60 seconds, to answer the same question again.
- Counts for the limits. Visitors, sites and servers are stored as salted hashes. Rows older than 48
  hours are deleted at the next check.
- The names of sites that opted out.

For a watch:

| What | How long |
|---|---|
| The address, the last result with its evidence, and the settings | until the watch is deleted |
| The result and the times of each check, and the counts for each day | 90 days |
| Incidents with their causes and evidence | a year after they closed |
| Channels: the ntfy topic, or the id and token of a webhook, encrypted | until you remove them |
| A channel whose code was never typed | about an hour after the code ran out |
| Alerts that wait to be sent | until they are sent or dropped |

All of this goes at once when you delete the watch, and otherwise 30 days after the watch ends. Helix
also notes when each round ran, for 30 days.

The service log has one line per check, with the name of the site, the outcome and, for a single
check, the time it took. Starting or deleting a watch, reading `robots.txt` or an opt-out file, and
each message leave a line too. The log does not say who asked. Deleting a watch does not remove its
lines from the host's log.

Never stored:

- The private link. Helix keeps a hash of its key.
- The code for a channel. Helix keeps a salted hash until it is used.
- A webhook or a topic in readable form.
- Who started a watch. The count for the limit is a salted hash, and it does not name the watch.
- The page itself, apart from the few words that a result quotes as evidence.

## How it is built

```
browser -> frontend/  Next.js pages: /, /watch, /manage, /status/..., /about-checks
              |
              | /api/*
              v
           backend/   FastAPI: limits, opt-outs, watches, rounds, alerts
              |  \  ^
              |   \  +-- POST /api/tick from a Vercel Schedule, every 30 minutes
              |    +---> Turso or a SQLite file: counters, opt-outs, watches, incidents
              |    +---> ntfy, Discord, Slack
              v
           watcher/   the engine: guard, probe, rules for causes, wording
              ^
              |
           `helix` command and GitHub Action (action.yml) -> GitHub issues
```

- **`watcher/`** is the Python package `helix_watcher`. Its only dependency is PyYAML. It speaks HTTP
  on plain sockets, because it has to know which step failed and hold all steps to one deadline.
- **`backend/`** counts first, then lets the engine look. Each limit is decided in one SQL statement,
  so two requests at the same moment cannot both take the last place. The verdict comes from the
  engine, with one exception: a watch remembers silence from one round to the next.
- **A round** ([`tick.py`](backend/helix/tick.py)) may be cut off, started twice, or run next to
  another one. So it takes a lease on each watch before it checks it, and it writes the result, the
  incident and the waiting alerts in one transaction. Alerts are sent afterwards. What a lost round
  leaves behind, a later one picks up.
- **`frontend/`** writes everything that comes from a checked site as text, never as markup.

| Route | What it does |
|---|---|
| `POST /api/check` | Checks `{"address": "..."}` |
| `POST /api/opt-out` | Reads the opt-out file of `{"host": "..."}` |
| `GET /api/about` | The limits, the User-Agent and the opt-out rule |
| `GET /api/health` | Whether the database can be read and written, and whether the rounds still come |
| `POST /api/watches` | Starts a watch of `{"address": "..."}`. The key of the private link is in this answer and never again |
| `GET`, `DELETE /api/watch` | Reads or deletes a watch |
| `POST /api/watch/renew`, `/pause`, `/resume`, `/token` | Renews, pauses or resumes it, or replaces the private link |
| `POST /api/watch/channels` | Adds a channel and sends a code to it |
| `POST /api/watch/channels/<id>/code`, `/confirm` | Sends a new code, or takes the one that was typed |
| `DELETE /api/watch/channels/<id>` | Removes a channel |
| `GET /api/status/<id>` | What the public page shows |
| `POST /api/tick` | One round of checks. Only for the timer, which sends `CRON_SECRET` |

`/api/check`, `/api/opt-out` and `/api/watches` need the header `X-Helix-Client`, with any value. It is
not a login. It stops other websites from spending a visitor's checks. Everything below `/api/watch`
needs the key of the private link in the header `X-Helix-Token`, so that it never stands in an address
or a log.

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

Watching is off unless you switch it on. This starts the server with it, and with a key and secrets
that last until you close the terminal:

```bash
export HELIX_ENV=local HELIX_WATCHING=true
export HELIX_SALT=$(openssl rand -hex 32) CRON_SECRET=$(openssl rand -hex 32)
export HELIX_CHANNEL_KEY=$(python3 -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())")
echo "export CRON_SECRET=$CRON_SECRET"   # run this line in the other terminal too
uv run --all-extras --with uvicorn uvicorn helix.api.asgi:app --port 8000
```

Nothing calls `/api/tick` on your computer, so start each round yourself. Every round needs a new
`ce-id`, and a watch is checked again 12 minutes after its last check at the earliest:

```bash
curl -s -X POST localhost:8000/api/tick -H "Authorization: Bearer $CRON_SECRET" -H "ce-id: $(date +%s)"
```

Alerts and codes from your computer really go to ntfy, Discord or Slack. The tests use stand-ins on
your own machine instead, also for the checked sites and for Turso.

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

- Alerts by browser push.
- A warning before a certificate expires. Helix names an expired one, and the result shows the date
  of a valid one.
- A report on the security headers of a site.
- Proof of ownership. Anyone can watch any public site. Its owner can
  [say no](#ask-helix-to-stay-away), but cannot claim the site or its status page.

## The earlier Helix

This repository used to hold something else: a language model agent that investigated simulated
incidents. None of it is left in the code. The tag
[`v2.0.0`](https://github.com/kishorep26/helix/tree/v2.0.0) still has it, next to the first version
of the engine.

## Licence

[MIT](LICENSE). The fonts in `frontend/public/fonts/` have their own licences next to them.
