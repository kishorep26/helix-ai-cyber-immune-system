"""The words people read: issue texts and the result table.

Responses are written by whoever controls the site, so nothing from one is used as Markdown. It
goes into code spans or code blocks, where links, mentions and HTML do nothing.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import datetime, timedelta

from helix_watcher.causes import Cause, CauseName
from helix_watcher.check import CheckResult, SiteResult, Status
from helix_watcher.config import Host
from helix_watcher.probe import Observation
from helix_watcher.redact import redact

#: Between the site's name and the cause in a title.
TITLE_MIDDLE = " is failing: "
EXCERPT_CHARS = 600
MAX_EVIDENCE = 10
MAX_PLAIN_CHARS = 4000
#: GitHub refuses a description above 65,536 characters. Checks beyond this are only counted.
MAX_CHECKS_CHARS = 45_000
#: A pass slower than this is worth a remark.
SLOW_SECONDS = 15.0
_HOST_NAMES = {Host.VERCEL: "Vercel", Host.RENDER: "Render", Host.GENERIC: "other"}


def issue_title(result: SiteResult) -> str:
    cause = result.main_cause
    if cause is None or cause.name is CauseName.UNKNOWN:
        return f"{result.site.name}{TITLE_MIDDLE}cause not known yet"
    return f"{result.site.name}{TITLE_MIDDLE}{_lower_first(cause.summary)}"


def issue_body(result: SiteResult, since: datetime, now: datetime) -> str:
    site = result.site
    count = f"{len(result.failing)} of {len(result.checks)} checks"
    lines = [
        f"{_code(site.name)} is failing {count}.",
        "",
        f"- First seen failing: {_time(since)}",
        f"- Last checked: {_time(now)} (failing for about {duration(now - since)})",
        f"- Host: {_HOST_NAMES[site.host]}",
    ]
    if site.repo:
        lines.append(f"- Repository: https://github.com/{site.repo}")
    if cause := result.main_cause:
        lines += ["", "## Likely cause", "", *_cause_lines(cause)]
    lines += ["", "## Failing checks"]
    used = 0
    for index, check in enumerate(result.failing):
        section = _check_lines(check, result.main_cause)
        used += sum(len(line) + 1 for line in section)
        if used > MAX_CHECKS_CHARS:
            left = len(result.failing) - index
            lines += ["", f"And {left} more failing checks. The table of the run lists them all."]
            break
        lines += ["", *section]
    lines += [
        "",
        "---",
        "Helix rewrites this description on every run and closes the issue when the site works "
        "again. Write your own notes as comments.",
    ]
    return "\n".join(lines)


def change_comment(result: SiteResult) -> str:
    lines = ["The site is still failing, but in a different way than before."]
    if cause := result.main_cause:
        lines += ["", *_cause_lines(cause)]
    return "\n".join(lines)


def recovery_comment(since: datetime, now: datetime) -> str:
    return (
        f"The site works again. It was failing for about **{duration(now - since)}**, from "
        f"{_time(since)} to {_time(now)}.\n\n"
        "Both times are when Helix looked, so the real outage can be longer or shorter by up to "
        "one pause between runs."
    )


def _cause_lines(cause: Cause) -> list[str]:
    if cause.name is CauseName.UNKNOWN:
        lines = [f"**Not known.** {cause.summary}."]
    else:
        lines = [
            f"**{cause.summary}** (`{cause.name}`, {cause.confidence} confidence: "
            f"{cause.basis.value})."
        ]
    lines += ["", "Evidence:", ""]
    lines += [f"- {_code(line)}" for line in cause.evidence[:MAX_EVIDENCE]]
    if (more := len(cause.evidence) - MAX_EVIDENCE) > 0:
        lines.append(f"- and {more} more")
    return [*lines, "", f"Next step: {cause.next_step}"]


def _check_lines(check: CheckResult, main_cause: Cause | None) -> list[str]:
    seen = check.failure
    if seen is None:
        return []
    lines = [f"### {_code(check.check.name)}", "", f"{_code(f'{seen.method} {seen.url}')}", ""]
    lines += [f"- {_code(problem)}" for problem in seen.problems]
    lines.append(f"- Failed on {check.failed_tries} of {len(check.tries)} tries in this run")
    if check.note:
        lines.append(f"- Note: {check.note}")
    if check.cause and check.cause != main_cause and check.cause.name is not CauseName.UNKNOWN:
        lines.append(f"- Cause: {check.cause.summary} ({check.cause.confidence} confidence)")
    return [
        *lines,
        "",
        "<details><summary>What Helix saw</summary>",
        "",
        _facts(seen),
        "",
        "</details>",
    ]


def _facts(seen: Observation) -> str:
    facts = [
        f"time      {_time(seen.started_at)}, took {seen.seconds:.1f} s",
        f"status    {seen.status if seen.status is not None else 'no response'}",
        f"addresses {', '.join(seen.addresses) or 'none found'}",
    ]
    if seen.final_url != seen.url:
        facts.insert(1, f"ended at  {seen.final_url}")
    if seen.tls_version:
        expires = f"{seen.certificate_expires:%Y-%m-%d}" if seen.certificate_expires else "unknown"
        issuer = seen.certificate_issuer or "unknown"
        facts.append(
            f"security  {seen.tls_version}, certificate from {issuer}, valid until {expires}"
        )
    facts += [f"{name}: {value}" for name, value in sorted(seen.headers.items())]
    facts = [_clip(fact) for fact in facts]
    if excerpt := seen.body.strip()[:EXCERPT_CHARS]:
        facts += ["", excerpt + ("..." if len(seen.body.strip()) > EXCERPT_CHARS else "")]
    return _code_block("\n".join(facts))


def table(results: Sequence[SiteResult]) -> list[tuple[str, str, str, str, str]]:
    """Rows of site, check, result, time and details, the header first."""
    rows = [("Site", "Check", "Result", "Time", "Details")]
    for result in results:
        for check in result.checks:
            last = check.failure or check.last
            took = f"{last.seconds:.1f} s" if last else "-"
            row = (result.site.name, check.check.name, check.status.value, took, _details(check))
            rows.append(row)
    return rows


def text_table(rows: Sequence[Sequence[str]]) -> str:
    clean = [[one_line(cell) for cell in row] for row in rows]
    widths = [max(len(row[i]) for row in clean) for i in range(len(clean[0]) - 1)]
    return "\n".join(
        "  ".join([*(c.ljust(w) for c, w in zip(row, widths, strict=False)), row[-1]]).rstrip()
        for row in clean
    )


def markdown_table(rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * len(rows[0])]
    for row in rows[1:]:
        lines.append(
            "| " + " | ".join(_code(c).replace("|", "\\|") if c else "" for c in row) + " |"
        )
    return "\n".join(lines)


def _details(check: CheckResult) -> str:
    if check.cause is not None:
        cause = check.cause
        evidence = _clip(cause.evidence[0]) if cause.evidence else ""
        return f"{cause.name} ({cause.confidence}): {cause.summary} [{evidence}]"
    if check.note:
        return check.note
    if check.status is Status.OK and check.last and check.last.seconds > SLOW_SECONDS:
        return "slow, but it answered; free hosts need time to wake a sleeping app"
    return ""


def duration(length: timedelta) -> str:
    minutes = max(0, round(length.total_seconds() / 60))
    if minutes < 1:
        return "less than a minute"
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    parts = [(days, "day"), (hours, "hour"), (minutes, "minute")]
    return " ".join(f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts if n)


def printable(line: str) -> str:
    """A line without control characters or the marker that GitHub Actions obeys anywhere in it."""
    return "".join(c for c in line if c.isprintable()).replace("##[", "## [")


def one_line(text: str) -> str:
    """One harmless line for a terminal or an Actions log.

    Actions also obeys "::" at the start of a line, so that is broken up too.
    """
    return printable(" ".join(text.split())).replace("::", ": :")


def _clean(text: str) -> str:
    """Remove secrets, and characters that are invisible or that cannot be written as UTF-8.

    The start of Helix's own hidden line goes too, so that no page can plant one in an issue.
    """
    text = "".join(
        c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs")
    )
    return redact(text).replace("<!-- helix-incident", "<! helix-incident")


def plain(text: str, limit: int = 300) -> str:
    """One short line without secrets, control characters or invisible ones."""
    # Cut first as well, because a long text is slow to search for secrets.
    return _clip(" ".join(_clean(text[:MAX_PLAIN_CHARS]).split()), limit)


def _code(text: str) -> str:
    return f"`{plain(text).replace('`', chr(39))}`"


def _code_block(text: str) -> str:
    text = _clean(text)
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _clip(text: str, limit: int = 300) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _time(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d %H:%M} UTC"


def _lower_first(text: str) -> str:
    first = text.split(" ", 1)[0]
    keep = first in ("Vercel", "Render", "Supabase")
    return text if keep else text[:1].lower() + text[1:]
