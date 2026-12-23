"""Reads the loop catalogue from a GitHub repository: ``loops/<slug>/prompt.md``. Only the
``Name:``, ``Schedule:`` and ``Purpose:`` lines are taken; the prompt itself is never stored or shown.
Nothing here writes. Every function raises on a failed read."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from fieldkit import net, scheduler

API = "https://api.github.com"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{1,40}")
_LINE = r"^[ \t>*_#-]*{}:[*_]*[ \t]*(.+?)[ \t]*$"
# Anywhere in a line, the cron in backticks or bare, prose allowed after it.
_SCHEDULE = re.compile(r"Schedule:[*_]*[ \t]*(?:`([^`\n]+)`|((?:\S+[ \t]+){4}\S+))", re.I)
# The paragraph under the title says what the loop is for when no Purpose line does.
_LEAD = re.compile(r"\A\s*#[^\n]*\n+([^\n#>|`-][^\n]*)")
_PURPOSE = re.compile(_LINE.format("Purpose"), re.I | re.M)
_NAME = re.compile(_LINE.format("Name"), re.I | re.M)
PURPOSE_MAX = 300
NAME_MAX = 60


def spoken(slug: str) -> str:
    """The name of a loop whose prompt gives none: ``disk-health`` is "Disk health"."""
    return slug.replace("-", " ").capitalize()


def _get(path: str, token: str) -> Any:
    r = net.request(
        "GET",
        f"{API}/{path}",
        bearer=token,
        redirects=3,  # a renamed repository answers with a redirect on the same host
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    )
    return json.loads(r.body)


def facts(prompt: str) -> dict[str, str]:
    """The display name, the schedule (a five-field cron line, UTC) and the purpose in a prompt
    file; "" for one that is absent or, for the schedule, not a cron line."""
    found = _SCHEDULE.search(prompt)
    cron = " ".join((found.group(1) or found.group(2)).split()) if found else ""
    try:
        if len(cron.split()) != 5:
            raise ValueError(cron)
        scheduler.next_time(cron, "UTC")
    except Exception:  # pylint: disable=broad-exception-caught
        cron = ""  # shown as a loop with no schedule, never as a wrong one
    found = _PURPOSE.search(prompt)
    purpose = found.group(1).strip() if found else ""
    if not found and (lead := _LEAD.search(_NAME.sub("", prompt, count=1))):
        # The first sentence only: the lead paragraph runs on into detail.
        purpose = re.split(r"(?<=[.!?])\s", lead.group(1).strip(), maxsplit=1)[0]
    purpose = purpose[:PURPOSE_MAX]
    # Before the first section only: further down, a Name line is part of what the loop writes.
    named = _NAME.search(prompt.split("\n## ", 1)[0])
    name = named.group(1).strip()[:NAME_MAX] if named else ""
    return {"name": name, "schedule": cron, "purpose": purpose}


def read(repo: str, token: str) -> dict[str, dict[str, str]]:
    """Every loop in the catalogue: ``{slug: {"name": ..., "schedule": ..., "purpose": ...}}``."""
    listing = _get(f"repos/{repo}/contents/loops", token)
    if not isinstance(listing, list):
        raise ValueError("the catalogue has no loops directory")
    out = {}
    for entry in listing:
        slug = entry.get("name", "")
        if entry.get("type") != "dir" or not SLUG.fullmatch(slug):
            continue
        try:
            got = _get(f"repos/{repo}/contents/loops/{slug}/prompt.md", token)
        except net.StatusError as e:
            if e.status != 404:
                raise
            continue  # a directory with no prompt is not a loop
        out[slug] = facts(base64.b64decode(got["content"]).decode("utf-8", "replace"))
    return out


def prompt_url(repo: str, slug: str) -> str:
    """The prompt's page on GitHub, on the default branch."""
    return f"https://github.com/{repo}/blob/HEAD/loops/{slug}/prompt.md"
